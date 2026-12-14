#!/usr/bin/env python3
"""Collect candidate metadata and PDFs without writing to Zotero."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import pathlib
import random
import sys
import time
import uuid
from urllib.parse import quote

from _runtime import browser_port, RUNS_DIR, configure_utf8_stdio, run_id as parse_run_id
from init import load_rules, validate_brief
from manifest import SCHEMA_VERSION, creator_label, write_json_atomic, file_digest
from bibliography import comparable, matches_title
from zotcore import (
    CrossrefLookupError,
    require_httpx,
    DETAIL_JS,
    ROWS_JS,
    build_cn_item,
    build_en_item,
    crossref,
    norm,
    normalize_doi,
    pdf_urls,
    record_fingerprint,
)


class VerificationRequired(RuntimeError):
    """Stop the current batch so the user can handle verification."""


CNKI_DOWNLOAD_JS = r"""() => {
  for (const id of ['pdfDown', 'cajDown']) {
    const element = document.getElementById(id);
    if (element && !element.hasAttribute('disabled')) {
      element.click();
      return `#${id}`;
    }
  }
  const element = Array.from(document.querySelectorAll('a, button')).find(candidate =>
    (candidate.innerText || candidate.textContent || '').replace(/\s+/g, '').trim() === 'PDF下载'
  );
  if (!element) return null;
  element.click();
  return element.id ? `#${element.id}` : 'text:PDF下载';
}"""


def pause(low=1.0, high=2.0):
    time.sleep(random.uniform(low, high))


def trigger_cnki_download(page):
    """Click the CNKI PDF control even when Playwright considers it off-screen."""
    clicked = page.evaluate(CNKI_DOWNLOAD_JS)
    if not clicked:
        raise RuntimeError("页面没有找到 PDF 下载按钮（#pdfDown / #cajDown）")
    return clicked


def browser_session():
    try:
        from playwright.sync_api import sync_playwright
        port = browser_port()
    except ImportError as exc:
        raise RuntimeError("缺少浏览器依赖，请运行 python scripts/setup.py") from exc
    except ValueError as exc:
        raise RuntimeError(str(exc)) from exc

    playwright = sync_playwright().start()
    try:
        browser = playwright.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
    except Exception as exc:
        playwright.stop()
        raise RuntimeError(
            f"连不上调试浏览器（端口 {port}），请先运行 python scripts/browser.py"
        ) from exc
    if not browser.contexts:
        playwright.stop()
        raise RuntimeError("浏览器没有可用上下文")
    context = browser.contexts[0]
    page = context.pages[0] if context.pages else context.new_page()
    return playwright, context, page


def select_cn_hit(rows, title, expected=None):
    """For a chosen discovery record, retain identity across a fresh title search."""
    matches = [row for row in rows if norm(row.get("title")) == norm(title)]
    if not expected:
        return matches[0] if len(matches) == 1 else None
    from shortlist import key, year

    if expected.get("publication"):
        matches = [r for r in matches if key(r.get("source")) == key(expected["publication"])]
    if year(expected).isdigit() and len(year(expected)) == 4:
        matches = [r for r in matches if year(r) == year(expected)]
    if expected.get("authors"):
        matches = [r for r in matches if norm(r.get("authors")) == norm(expected["authors"])]
    if len(matches) > 1:
        matches = [r for r in matches if r.get("href") and r["href"] == expected.get("url")]
    return matches[0] if len(matches) == 1 else None


def search_cn(page, title, expected=None):
    url = (
        "https://kns.cnki.net/kns8s/search?classid=WD0FTY92"
        f"&kw={quote(title)}&korder=TI&language=CHS&uniplatform=NZKPT"
    )
    page.goto(url, wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(3500)
    if "/verify/" in page.url:
        raise VerificationRequired()
    rows = page.evaluate(ROWS_JS)
    return select_cn_hit(rows, title, expected)


def item_metadata(item):
    return {
        "title": item.get("title", ""),
        "authors": [creator_label(c) for c in item.get("creators", [])],
        "journal": item.get("publicationTitle", ""),
        "university": item.get("university", ""),
        "year": str(item.get("date", ""))[:4],
        "document_type": item.get("itemType", ""),
        "doi": item.get("DOI", ""),
        "url": item.get("url", ""),
        "abstract": item.get("abstractNote", ""),
    }


def new_record(run_id, index, source, query, item, pdf, proposed_collection=None, errors=None):
    record_id = f"{source.lower()}-{index:04d}-{record_fingerprint(item, source)[:10]}"
    return {
        "id": record_id,
        "source": source,
        "query": query,
        "fingerprint": record_fingerprint(item, source),
        "metadata": item_metadata(item),
        "zotero_item": item,
        "pdf": pdf,
        "decision": {
            "status": "pending",
            "collection": proposed_collection,
            "reason": "",
        },
        "errors": list(errors or []),
    }


def empty_record(run_id, index, source, query, message, proposed_collection=None):
    item = {"title": query, "itemType": "journalArticle", "creators": []}
    record = new_record(
        run_id, index, source, query, item,
        {"status": "not_downloaded", "path": None, "error": message},
        proposed_collection, [message],
    )
    record["decision"]["status"] = "needs_review"
    return record


def collect_cn(names, run_id, run_dir, proposed_collection, skip_pdf, save, selected=None):
    playwright, _context, page = browser_session()
    records = []
    try:
        for index, title in enumerate(names, 1):
            print(f"[{index}/{len(names)}] {title[:60]}", flush=True)
            try:
                expected = (selected or {}).get(title)
                result = search_cn(page, title, expected)
            except Exception as exc:
                if isinstance(exc, VerificationRequired) or "/verify/" in page.url:
                    raise VerificationRequired() from exc
                records.append(empty_record(
                    run_id, index, "CNKI", title, f"检索失败：{type(exc).__name__}: {exc}",
                    proposed_collection,
                ))
                save(records)
                continue
            if not result or not result.get("href"):
                records.append(empty_record(
                    run_id, index, "CNKI", title,
                    "无法唯一核对题名、作者、来源和年份" if expected else "精确题名未命中或存在同名记录，请核对作者与来源",
                    proposed_collection
                ))
                save(records)
                continue
            try:
                page.goto(result["href"], wait_until="domcontentloaded", timeout=60000)
                page.wait_for_timeout(2500)
                if "/verify/" in page.url:
                    raise VerificationRequired()
                detail = page.evaluate(DETAIL_JS)
                if detail.get("title") and norm(detail["title"]) != norm(title):
                    raise ValueError("详情页题名与检索篇名不符，请人工复核")
                item = build_cn_item(detail, result)
            except Exception as exc:
                if isinstance(exc, VerificationRequired) or "/verify/" in page.url:
                    raise VerificationRequired() from exc
                records.append(empty_record(
                    run_id, index, "CNKI", title, f"详情页失败：{type(exc).__name__}: {exc}",
                    proposed_collection,
                ))
                save(records)
                continue

            pdf = {"status": "not_requested" if skip_pdf else "not_downloaded",
                   "path": None, "error": None}
            if not skip_pdf:
                relative = pathlib.Path("pdfs") / f"cn-{index:04d}.pdf"
                destination = run_dir / relative
                try:
                    with page.expect_download(timeout=90000) as download:
                        trigger_cnki_download(page)
                    download.value.save_as(str(destination))
                    with destination.open("rb") as stream:
                        header = stream.read(5)
                    if header == b"%PDF-":
                        pdf = {"status": "downloaded", "path": relative.as_posix(), "error": None,
                               "sha256": file_digest(destination), "source": "CNKI"}
                    else:
                        pdf["error"] = "下载内容不是 PDF"
                        destination.unlink(missing_ok=True)
                except Exception as exc:
                    pdf["error"] = f"{type(exc).__name__}: {exc}"
                if "/verify/" in page.url:
                    raise VerificationRequired()

            records.append(new_record(
                run_id, index, "CNKI", title, item, pdf, proposed_collection
            ))
            save(records)
            pause(6, 10)
    except VerificationRequired:
        records.append(empty_record(
            run_id, index, "CNKI", title, "触发验证码，采集已停止", proposed_collection
        ))
        save(records)
        raise VerificationRequired("触发验证码，请在浏览器中人工完成验证，再采集未完成的篇名") from None
    finally:
        # Stopping Playwright disconnects from the externally launched browser
        # without intentionally closing the user's window.
        playwright.stop()
    return records


def collect_en(names, run_id, run_dir, proposed_collection, skip_pdf, save,
               sources=None, oa=None, open_only=False):
    from open_access import fetch, Mismatch
    records = []
    browser = None
    context = None
    try:
        for index, doi in enumerate(names, 1):
            hint = (sources or {}).get(doi, {})
            print(f"[{index}/{len(names)}] {doi}", flush=True)
            problem = "Crossref 没有找到该 DOI 的记录（HTTP 404），请核对输入或其他注册机构"
            try:
                metadata = crossref(doi)
                if metadata:
                    if hint.get("title") and not matches_title(metadata, hint["title"]):
                        raise CrossrefLookupError("DOI 对应的题名与已选论文不符")
                    if metadata.get("type") not in ("", None, "journal-article"):
                        raise CrossrefLookupError("该 DOI 不是期刊论文，请核对文献类型后单独处理")
            except CrossrefLookupError as exc:
                problem = str(exc)
                metadata = None
            if not metadata:
                records.append(empty_record(
                    run_id, index, "Crossref", doi, problem,
                    proposed_collection,
                ))
                save(records)
                pause(0.5, 1.0)
                continue
            item = build_en_item(metadata)
            if hint.get("authors") and comparable(hint["authors"]) != comparable(
                    ", ".join(item_metadata(item)["authors"])):
                records.append(empty_record(run_id, index, "Crossref", doi,
                                            "所选论文作者与 DOI 信息不符", proposed_collection))
                save(records)
                continue
            pdf = {"status": "not_requested" if skip_pdf else "not_downloaded",
                   "path": None, "error": None}
            relative = pathlib.Path("pdfs") / f"en-{index:04d}.pdf"
            issues = []
            if not skip_pdf and (oa or hint.get("arxiv")):
                try:
                    pdf = fetch(metadata, run_dir / relative, hint.get("arxiv"), oa or "auto")
                    if pdf["status"] == "downloaded":
                        pdf["path"] = relative.as_posix()
                        item["extra"] += "\n附件来源: " + pdf["source_url"]
                except Mismatch as exc:
                    issues.append(str(exc))
                    pdf["error"] = str(exc)
                except OSError:
                    pdf["error"] = "附件保存失败，请检查磁盘和文件权限"
            urls = [] if (skip_pdf or open_only or issues or pdf["status"] == "downloaded") else pdf_urls(doi)
            if urls:
                if context is None:
                    try:
                        browser, context, _page = browser_session()
                    except (RuntimeError, ImportError) as exc:
                        pdf["error"] = f"出版商浏览器不可用（{type(exc).__name__}），请检查 browser.py"
                if context is not None:
                    for url in urls:
                        try:
                            response = context.request.get(url, timeout=90000, max_redirects=10)
                            body = response.body()
                            if response.status == 200 and body[:5] == b"%PDF-":
                                (run_dir / relative).parent.mkdir(exist_ok=True)
                                (run_dir / relative).write_bytes(body)
                                pdf.update(status="downloaded", path=relative.as_posix(), error=None,
                                           source="publisher", sha256=file_digest(run_dir / relative))
                                break
                            pdf["error"] = f"HTTP {response.status}，响应不是 PDF"
                        except Exception as exc:
                            pdf["error"] = f"{type(exc).__name__}: {exc}"
                        pause()
            elif not skip_pdf and pdf["status"] != "downloaded" and not pdf["error"]:
                pdf["error"] = "该 DOI 前缀没有已配置的 PDF 地址模式"
            record = new_record(run_id, index, "Crossref", doi, item, pdf,
                                hint.get("collection") or proposed_collection, issues)
            if hint:
                record["selection_evidence"] = {k: hint[k] for k in ("reason", "title", "arxiv") if hint.get(k)}
            if issues:
                record["decision"]["status"] = "needs_review"
            records.append(record)
            if not skip_pdf:
                print("  PDF", pdf.get("source") or pdf["error"])
            save(records)
            pause(0.5, 1.0)
    finally:
        if browser is not None:
            browser.stop()
    return records


def read_discovery(path):
    try:
        discovery = json.loads(pathlib.Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"发现清单无法读取：{exc}") from exc
    if not isinstance(discovery, dict) or discovery.get("kind") != "litfetch_discovery":
        raise RuntimeError("--discovery 必须指向 LitFetch 发现或筛选清单")
    if not isinstance(discovery.get("records"), list):
        raise RuntimeError("发现清单 records 必须是数组")
    return discovery


def selected_cn_records(records):
    selected = {}
    for record in records:
        if not isinstance(record, dict):
            continue
        selection = record.get("selection")
        if isinstance(selection, dict) and selection.get("status") == "selected":
            if record.get("source") == "Crossref":
                raise RuntimeError("Crossref 发现清单请使用 en 模式")
            title = str(record.get("title") or "").strip()
            if title:
                if title in selected:
                    raise RuntimeError("选中了多条同名文献，请分批核对和采集，避免混用来源")
                selected[title] = record
    return selected


def selected_discovery_titles(path):
    return list(selected_cn_records(read_discovery(path)["records"]))


def read_sources(path, discovery=False):
    if discovery:
        return index_sources(read_discovery(path)["records"], discovery=True)
    try:
        data = json.loads(pathlib.Path(path).read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict) or not isinstance(data.get("papers"), list):
            raise ValueError("缺少正确的 papers 数组")
        return index_sources(data["papers"])
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"英文采集清单无法读取：{exc}") from exc


def index_sources(rows, discovery=False):
    from open_access import arxiv_id
    try:
        indexed = {}
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError("论文信息必须为对象")
            if discovery and row.get("selection", {}).get("status") != "selected":
                continue
            if discovery and row.get("source") != "Crossref":
                raise ValueError("en 模式只接受 Crossref 发现清单中的选中项")
            doi = normalize_doi(row.get("doi"))
            if not doi.startswith("10.") or "/" not in doi or doi in indexed or any(c.isspace() for c in doi):
                raise ValueError("DOI 缺失、重复或格式错误")
            hint = {k: row.get(k) or "" for k in ("title", "reason", "collection", "arxiv", "authors")}
            if discovery:
                hint["reason"] = row["selection"].get("reason") or ""
                if not hint["title"]:
                    raise ValueError("选中的论文缺少题名")
            if not all(isinstance(text, str) for text in hint.values()):
                raise ValueError("题名、作者、分类、理由和 arXiv 编号需为字符串")
            if hint["arxiv"]:
                hint["arxiv"] = arxiv_id(hint["arxiv"])
            indexed[doi] = hint
        if not indexed:
            raise ValueError("没有指定或选中任何 DOI")
        return indexed
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        raise RuntimeError(f"英文采集清单无法读取：{exc}") from exc


def read_names(args):
    names = list(args.titles if args.mode == "cn" else args.dois)
    if args.discovery:
        if args.file or names or args.sources or args.brief:
            raise RuntimeError("--discovery 采用清单中保存的项目，不能与其他输入或 --brief 混用")
        batch = read_discovery(args.discovery)
        args.batch_brief = batch.get("project_brief")
        errors = validate_brief(args.batch_brief)
        if errors:
            raise RuntimeError("发现清单项目简报无效，请核对原始项目。" + "，".join(errors))
        rows = batch["records"]
        args.selected_records = (index_sources(rows, discovery=True) if args.mode == "en"
                                 else selected_cn_records(rows))
        return list(args.selected_records)
    if args.mode == "en" and args.sources:
        if args.file or names:
            raise RuntimeError("英文清单不能与其他输入混用")
        args.selected_records = read_sources(args.sources)
        return list(args.selected_records)
    if args.file:
        try:
            lines = pathlib.Path(args.file).read_text(encoding="utf-8-sig").splitlines()
        except UnicodeDecodeError as exc:
            raise RuntimeError("名单文件必须保存为 UTF-8；当前文件无法解码") from exc
        names.extend(
            line.strip() for line in lines
            if line.strip() and not line.lstrip().startswith("#")
        )
    return list(dict.fromkeys((normalize_doi(name) if args.mode == "en" else name.strip())
                              for name in names if name.strip()))


def main(argv=None):
    parser = argparse.ArgumentParser(description="采集候选文献；不会写入 Zotero")
    parser.add_argument("mode", choices=["cn", "en"])
    parser.add_argument("--titles", nargs="*", default=[], help="中文篇名")
    parser.add_argument("--dois", nargs="*", default=[], help="英文 DOI")
    parser.add_argument("--file", help="UTF-8 名单文件，每行一条")
    parser.add_argument("--brief", help="指定书单本次使用的完整项目简报，不更改当前项目")
    parser.add_argument(
        "--discovery", help="按来源采集用户已选中的题名或 DOI"
    )
    parser.add_argument("--sources", help="英文精确清单 JSON，含 DOI 和可选的 arXiv 编号")
    parser.add_argument("--oa", choices=("arxiv", "pmc", "auto"),
                        help="先查开放版本，auto 顺序查询 arXiv、Europe PMC")
    parser.add_argument("--open-only", action="store_true", help="仅查开放版本，不访问出版商浏览器")
    parser.add_argument("--col", help="建议分类；记录为 pending，不会自动批准")
    parser.add_argument("--skip-pdf", action="store_true", help="只采元数据，不尝试 PDF")
    parser.add_argument("--run-id", type=parse_run_id, help="自定义本次运行标识")
    args = parser.parse_args(argv)
    if args.mode == "en" and args.titles:
        parser.error("en 模式需要期刊 DOI。仅有英文题名时先核实 DOI，再用 --dois")
    if args.mode == "cn" and args.dois:
        parser.error("cn 模式使用 --titles 或 --file 提供篇名。按 DOI 采集请使用 en --dois")
    if args.mode == "cn" and (args.sources or args.oa or args.open_only):
        parser.error("--sources、--oa 和 --open-only 只支持 en")
    if args.open_only and not args.oa:
        args.oa = "auto"

    try:
        names = read_names(args)
    except (RuntimeError, OSError) as exc:
        parser.error(str(exc))
    if args.oa == "pmc" and any(h.get("arxiv") for h in getattr(args, "selected_records", {}).values()):
        parser.error("清单指定了 arXiv 编号，请勿同时指定 --oa pmc")
    if not names:
        parser.error("请提供有效的题名、DOI 或已选清单")
    require_httpx(parser, browser=args.mode == "cn")
    try:
        brief = args.batch_brief if args.discovery else load_rules(args.brief)
    except RuntimeError as exc:
        parser.error(str(exc))
    run_id = args.run_id or dt.datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
    run_dir = RUNS_DIR / run_id
    if run_dir.exists():
        parser.error(f"运行目录已存在：{run_dir}")
    (run_dir / "pdfs").mkdir(parents=True)
    manifest_path = run_dir / "candidates.json"
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "run_id": run_id,
        "created_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "project_brief": brief,
        "records": [],
    }

    def save(records):
        manifest["records"] = records
        write_json_atomic(manifest_path, manifest)

    save([])
    try:
        if args.mode == "cn":
            records = collect_cn(
                names, run_id, run_dir, args.col, args.skip_pdf, save,
                selected=getattr(args, "selected_records", None)
            )
        else:
            records = collect_en(
                names, run_id, run_dir, args.col, args.skip_pdf, save,
                sources=getattr(args, "selected_records", None), oa=args.oa, open_only=args.open_only
            )
    except RuntimeError as exc:
        print(f"\n采集停止：{exc}\n已保留候选清单：{manifest_path}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\n用户中止；已保留当前候选清单", file=sys.stderr)
        return 130
    save(records)
    print(f"\n候选清单：{manifest_path}")
    print("需要入库时先按 references/workflow.md 审核、预览分类和查重。")
    return 0


if __name__ == "__main__":
    configure_utf8_stdio()
    raise SystemExit(main())
