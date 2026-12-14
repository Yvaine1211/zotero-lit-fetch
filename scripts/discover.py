#!/usr/bin/env python3
"""Discover bounded CNKI and Crossref metadata without PDF or Zotero access."""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import random
import sys
import time
import uuid
from urllib.parse import quote

from _runtime import RUNS_DIR, configure_utf8_stdio, run_id as parse_run_id
from init import load_rules
from collect import browser_session
from manifest import write_json_atomic
from bibliography import crossref_fields
from zotcore import require_httpx, ROWS_JS, norm, _CROSSREF_H, httpx

CNKI_NEXT_JS = r"""() => {
  const selectors = [
    '#PageNext', 'a.next', 'li.next a',
    '.pages a[title="下一页"]', 'a[title="下一页"]'
  ];
  for (const selector of selectors) {
    const element = document.querySelector(selector);
    if (!element) continue;
    const container = element.closest('li');
    const disabled = element.getAttribute('aria-disabled') === 'true'
      || element.classList.contains('disabled')
      || (container && container.classList.contains('disabled'));
    if (disabled) continue;
    element.click();
    return selector;
  }
  return null;
}"""

CNKI_RESULTS_READY_JS = r"""() => {
  const bodyText = document.body ? (document.body.innerText || '') : '';
  return location.pathname.includes('/verify/')
    || document.querySelectorAll('table.result-table-list tbody tr').length > 0
    || /未检索到|暂无数据|无检索结果/.test(bodyText);
}"""


def wait_for_cnki_results(page, timeout=30000):
    """Wait for CNKI's asynchronously rendered result state."""
    try:
        page.wait_for_function(CNKI_RESULTS_READY_JS, timeout=timeout)
        return True
    except Exception:
        return False


def discovery_key(row):
    basis = "|".join([
        norm(row.get("title")), norm(row.get("authors")), norm(row.get("source")),
        str(row.get("date") or "")[:4],
    ])
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()


def discovery_record(row, page_number, page_rank, global_rank, search_url):
    fingerprint = discovery_key(row)
    return {
        "id": f"cnki-discovery-{global_rank:04d}-{fingerprint[:10]}",
        "source": "CNKI",
        "title": str(row.get("title") or "").strip(),
        "authors": str(row.get("authors") or "").strip(),
        "publication": str(row.get("source") or "").strip(),
        "date": str(row.get("date") or "").strip(),
        "document_type": str(row.get("dtype") or "").strip(),
        "cited": str(row.get("cited") or "").strip(),
        "downloads": str(row.get("downloads") or "").strip(),
        "url": str(row.get("href") or "").strip(),
        "fingerprint": fingerprint,
        "selection": {"status": "pending", "reason": ""},
        "provenance": {
            "search_mode": "CNKI subject",
            "search_url": search_url,
            "page": page_number,
            "rank_on_page": page_rank,
            "global_rank": global_rank,
        },
    }


def search_crossref(query, limit, rules):
    filters = ["type:journal-article"]
    for name, field, suffix in (("year_min", "from", "-01-01"), ("year_max", "until", "-12-31")):
        if rules.get(name):
            filters.append(f"{field}-pub-date:{rules[name]}{suffix}")
    response = httpx.get(
        "https://api.crossref.org/works", headers=_CROSSREF_H, timeout=40, trust_env=False,
        params={"query.bibliographic": query, "filter": ",".join(filters), "rows": limit,
                "select": "DOI,title,author,container-title,issued,abstract,is-referenced-by-count,type,reference"},
    )
    response.raise_for_status()
    items = response.json()["message"]["items"]
    if not isinstance(items, list):
        raise ValueError("Crossref 未返回候选列表")
    seen, rows = set(), []
    for rank, raw in enumerate(items[:limit], 1):
        meta = crossref_fields(raw)
        doi = meta["doi"]
        if not doi or doi in seen or not meta["title"] or meta["type"] != "journal-article":
            continue
        seen.add(doi)
        authors = [a["name"] or (a["given"] + " " + a["family"]).strip() for a in meta["authors"]]
        rows.append({
            "id": f"crossref-{rank:04d}", "source": "Crossref", "doi": doi,
            "title": meta["title"], "authors": ", ".join(filter(None, authors)),
            "publication": meta["journal"], "date": str(meta["year"] or ""),
            "url": "https://doi.org/" + doi, "document_type": "journalArticle",
            "cited": meta["cited"], "selection": {"status": "pending", "reason": ""},
            "evidence": {"abstract": meta["abstract"]},
            "references": sorted({ref["DOI"].strip().lower() for ref in raw.get("reference") or []
                                  if isinstance(ref, dict) and isinstance(ref.get("DOI"), str)}),
            "provenance": {"search_mode": "Crossref query.bibliographic", "global_rank": rank},
        })
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="按主题检索知网或 Crossref，不下载 PDF 或写入 Zotero"
    )
    parser.add_argument("mode", choices=["cn", "en"], help="cn 知网，en Crossref 期刊论文")
    parser.add_argument("--query", required=True, help="主题检索词")
    parser.add_argument("--brief", help="本次使用的完整项目简报，不更改当前项目")
    parser.add_argument("--max-pages", type=int, default=3, help="最多读取页数，默认 3")
    parser.add_argument("--max-results", type=int, default=50, help="最多保留结果数，默认 50")
    parser.add_argument("--run-id", type=parse_run_id, help="自定义发现批次标识")
    args = parser.parse_args(argv)

    query = args.query.strip()
    if not query:
        parser.error("--query 不能为空")
    if not 1 <= args.max_pages <= 20:
        parser.error("--max-pages 必须在 1 到 20 之间")
    if not 1 <= args.max_results <= 500:
        parser.error("--max-results 必须在 1 到 500 之间")
    if args.mode == "en" and args.max_results > 50:
        parser.error("Crossref 单次检索最多 50 条，建议先精炼检索词")
    run_id = args.run_id or (
        "discovery-" + dt.datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
    )

    require_httpx(parser, browser=args.mode == "cn")
    try:
        brief = load_rules(args.brief)
    except RuntimeError as exc:
        parser.error(str(exc))
    run_dir = RUNS_DIR / run_id
    if run_dir.exists():
        parser.error(f"运行目录已存在：{run_dir}")
    run_dir.mkdir(parents=True)
    output_path = run_dir / "discovered.json"
    search_url = (
        "https://kns.cnki.net/kns8s/search?classid=WD0FTY92"
        f"&kw={quote(query)}&korder=SU&language=CHS&uniplatform=NZKPT"
    )
    output = {
        "schema_version": 1,
        "kind": "litfetch_discovery",
        "run_id": run_id,
        "created_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "project_brief": brief,
        "query": {"source": "CNKI", "mode": "subject", "text": query},
        "limits": {"max_pages": args.max_pages, "max_results": args.max_results},
        "pages_read": 0,
        "stop_reason": None,
        "records": [],
    }
    if args.mode == "en":
        output["query"] = {"source": "Crossref", "mode": "bibliographic", "text": query}
        output["limits"]["max_pages"] = 1
        try:
            output["records"] = search_crossref(query, args.max_results, brief["script_guardrails"])
            output["pages_read"] = 1
            output["stop_reason"] = "bounded_query" if output["records"] else "no_results"
        except (httpx.HTTPError, KeyError, TypeError, AttributeError, IndexError, ValueError) as exc:
            code = getattr(getattr(exc, "response", None), "status_code", "")
            output["stop_reason"] = f"Crossref 查询失败 {type(exc).__name__} {code}".strip()
            print(output["stop_reason"] + "，无法判断是否有结果。", file=sys.stderr)
        write_json_atomic(output_path, output)
        print(f"保留 {len(output['records'])} 条期刊论文线索，清单 {output_path}")
        return 0 if output["pages_read"] else 1
    write_json_atomic(output_path, output)

    try:
        playwright, _context, page = browser_session()
    except RuntimeError as exc:
        output["stop_reason"] = f"browser_unavailable:{exc}"
        write_json_atomic(output_path, output)
        print(f"[错误] {exc}", file=sys.stderr)
        print(f"已保留发现清单：{output_path}")
        return 2
    seen_records = set()
    seen_pages = set()
    failed = False
    try:
        page.goto(search_url, wait_until="domcontentloaded", timeout=60000)
        for page_number in range(1, args.max_pages + 1):
            results_ready = wait_for_cnki_results(page)
            if "/verify/" in page.url:
                output["stop_reason"] = "captcha"
                failed = True
                print("触发验证码；已停止发现，请人工处理后重新运行。")
                break
            rows = page.evaluate(ROWS_JS)
            page_signature = tuple(discovery_key(row) for row in rows)
            if not rows:
                output["stop_reason"] = (
                    "no_results" if results_ready else "results_timeout"
                )
                break
            if page_signature in seen_pages:
                output["stop_reason"] = "repeated_page"
                break
            seen_pages.add(page_signature)
            output["pages_read"] = page_number

            for page_rank, row in enumerate(rows, 1):
                key = discovery_key(row)
                if key in seen_records or not str(row.get("title") or "").strip():
                    continue
                seen_records.add(key)
                output["records"].append(discovery_record(
                    row, page_number, page_rank, len(output["records"]) + 1, page.url
                ))
                if len(output["records"]) >= args.max_results:
                    output["stop_reason"] = "max_results"
                    break
            write_json_atomic(output_path, output)
            print(
                f"第 {page_number} 页：累计 {len(output['records'])} 条去重结果",
                flush=True,
            )
            if output["stop_reason"] == "max_results":
                break
            if page_number >= args.max_pages:
                output["stop_reason"] = "max_pages"
                break
            clicked = page.evaluate(CNKI_NEXT_JS)
            if not clicked:
                output["stop_reason"] = "last_page"
                break
            time.sleep(random.uniform(2.5, 4.0))
            page.wait_for_timeout(1500)
    except KeyboardInterrupt:
        output["stop_reason"] = "user_interrupted"
        failed = True
    except Exception as exc:
        output["stop_reason"] = f"error:{type(exc).__name__}:{exc}"
        failed = True
    finally:
        write_json_atomic(output_path, output)
        playwright.stop()

    print(f"\n发现清单：{output_path}")
    if not failed:
        print("下一步可用 shortlist.py 合并发现清单，核对研究对象、主题和出处后再选择要采集的篇名。")
    return 1 if failed else 0


if __name__ == "__main__":
    configure_utf8_stdio()
    raise SystemExit(main())
