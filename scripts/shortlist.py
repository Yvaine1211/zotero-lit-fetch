#!/usr/bin/env python3
"""Merge topic searches and expose evidence for human/agent screening."""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import re
import sys
import time
from urllib.parse import urlsplit
import uuid

from _runtime import RUNS_DIR as RUNS, configure_utf8_stdio
from manifest import normalized_text as key, write_json_atomic

LABELS = {"inspect": "优先核对", "uncertain": "待补证据", "outside": "范围外"}


def year(row):
    return str(row.get("date") or "")[:4]


def merge(batches):
    if not batches:
        raise ValueError("请提供发现清单")
    brief = batches[0].get("project_brief")
    if not isinstance(brief, dict) or not brief.get("project"):
        raise ValueError("发现清单缺少项目简报")
    combined = {}
    for batch in batches:
        if batch.get("kind") != "litfetch_discovery" or batch.get("screening_plan"):
            raise ValueError("请使用 discover.py 生成的原始 discovered.json")
        if batch.get("project_brief") != brief:
            raise ValueError("这些批次的项目标准不同，请分别筛选")
        if not isinstance(batch.get("records"), list):
            raise ValueError("发现清单的 records 应为数组")
        for row in batch["records"]:
            if not isinstance(row, dict) or not key(row.get("title")):
                continue
            if (row.get("selection") or {}).get("status") != "pending":
                raise ValueError("已有选取决定，请保留原决定，使用尚未审核的发现批次生成备选清单")
            fields = (row["title"], row.get("authors"), row.get("publication"), year(row))
            identity = tuple(key(value) for value in fields)
            doi = str(row.get("doi") or "").strip().casefold()
            if doi:
                identity = ("doi", doi)
            elif not all(identity):
                identity += (row.get("url") or (batch["run_id"], row["id"]),)
            if identity not in combined:
                combined[identity] = {
                    **row, "id": f"paper-{len(combined)+1:04d}",
                    "selection": {"status": "pending", "reason": ""},
                    "hits": [], "evidence": dict(row.get("evidence") or {}),
                }
            combined[identity]["hits"].append({
                "batch": batch["run_id"], "original_id": row["id"],
                "query": batch["query"]["text"], "provenance": row.get("provenance"),
            })
    return list(combined.values())


def mentions(term, text):
    # Keep short English abbreviations (e.g. DMS) from matching pieces of words.
    if re.fullmatch("[a-zA-Z]{1,5}", term.strip()):
        return bool(re.search(r"(?<![a-zA-Z])" + re.escape(term.strip()) + r"(?![a-zA-Z])",
                              str(text or ""), flags=re.I))
    return key(term) in key(text)


def assess(row, plan, rules):
    title = row["title"]
    evidence = row.get("evidence", {})
    keywords = evidence.get("keywords")
    abstract = evidence.get("abstract")
    hits, missing = {}, []
    for group in plan["concepts"]:
        for label, text in [("题名", title), ("关键词", keywords), ("摘要", abstract)]:
            match = next((t for t in group if mentions(t, text)), None)
            if match:
                hits[" / ".join(group)] = {"field": label, "term": match}
                break
        else:
            missing.append(" / ".join(group))

    outside, doubts = [], []
    for term in plan["exclude"]:
        if mentions(term, title):
            doubts.append(f"题名含排除词「{term}」，请核实语境")
    publication = key(row.get("publication"))
    preferred = publication in {key(j) for j in plan["prefer_journals"]}
    allow = {key(j) for j in rules.get("journal_allowlist", []) if key(j)}
    deny = {key(j) for j in rules.get("journal_denylist", []) if key(j)}
    if not publication:
        doubts.append("缺少来源")
    elif any(d in publication for d in deny) or (allow and publication not in allow):
        outside.append("与项目的明确刊名清单不符")
    if not key(row.get("authors")):
        doubts.append("缺少作者")
    date = year(row)
    lo, hi = rules.get("year_min"), rules.get("year_max")
    if not re.fullmatch("[0-9]{4}", date):
        doubts.append("年份待核实")
    elif (lo is not None and int(date) < lo) or (hi is not None and int(date) > hi):
        outside.append("超出项目年份范围")
    dtype = key(row.get("document_type"))
    allowed = rules.get("document_types", [])
    known = {"期刊": "journalArticle", "期刊论文": "journalArticle", "硕士": "thesis", "博士": "thesis",
             "journalarticle": "journalArticle"}
    if allowed:
        if dtype not in known:
            doubts.append("文献类型待核实")
        elif known[dtype] not in allowed:
            outside.append("文献类型不符合要求")
    if evidence.get("error"):
        doubts.append(evidence["error"])
    if missing:
        doubts.append("尚未找到对应概念的文字证据")
    bucket = "outside" if outside else "uncertain" if doubts else "inspect"
    return {
        "bucket": bucket, "hits": hits, "missing": missing, "notes": outside + doubts,
        "preferred_journal": preferred,
    }


def rank(rows, plan, rules):
    by_doi = {r["doi"].casefold(): r for r in rows if r.get("doi")}
    for row in rows:
        row["screen"] = assess(row, plan, rules)
        row["screen"].update(cites=[], cited_by=[])
    for row in rows:
        for doi in sorted(set(row.get("references") or [])):
            other = by_doi.get(doi.casefold())
            if other and other is not row:
                row["screen"]["cites"].append(other["id"])
                other["screen"]["cited_by"].append(row["id"])
    relevant = {r["id"] for r in rows if r["screen"]["bucket"] == "inspect"}
    for row in rows:
        screen = row["screen"]
        screen["related_to_inspect"] = sorted(relevant.intersection(screen["cites"] + screen["cited_by"]))

    def order(row):
        screen = row["screen"]
        matches = list(screen["hits"].values())
        linked = screen["related_to_inspect"]
        return (list(LABELS).index(screen["bucket"]), -len(matches),
                -int(screen["preferred_journal"]), -len(linked),
                -len({h["query"] for h in row["hits"]}),
                -sum(h["field"] == "题名" for h in matches),
                row["id"])
    rows.sort(key=order)


def trusted_detail(url):
    try:
        parsed = urlsplit(url)
        return (parsed.scheme == "https" and parsed.hostname in
                {"kns.cnki.net", "kns8.cnki.net", "kns.cnki.com.cn"} and
                parsed.port in (None, 443) and not parsed.username and
                ("/detail/" in parsed.path.lower() or
                 parsed.path.lower().endswith(("/article/abstract", "/detail.aspx"))))
    except (ValueError, TypeError):
        return False


def verify_metadata(page, row, detail_script):
    url = row.get("url", "")
    if not trusted_detail(url):
        return {"error": "详情地址需人工核对"}
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=45000)
        if "/verify/" in page.url:
            return {"error": "遇到验证码", "stop": True}
        if not trusted_detail(page.url):
            return {"error": "详情重定向，需核实登录或访问权限", "stop": True}
        page.wait_for_selector(".wx-tit h1", timeout=10000)
        if "/verify/" in page.url:
            return {"error": "遇到验证码", "stop": True}
        detail = page.evaluate(detail_script)
        if key(detail.get("title")) != key(row["title"]):
            return {"error": "详情题名不一致，不采用该页内容"}
        abstract = str(detail.get("abstract") or "").strip()
        keywords = str(detail.get("keywords") or "").strip()
        if not abstract and not keywords:
            return {"error": "未取得摘要或关键词"}
        return {"abstract": abstract, "keywords": keywords, "doi": detail.get("doi")}
    except Exception as exc:
        if "/verify/" in page.url:
            return {"error": "遇到验证码", "stop": True}
        return {"error": f"详情页读取失败（{type(exc).__name__}）"}


def enrich(rows, count):
    """Read bounded metadata only. Do not visit PDF links or contact Zotero."""
    targets = [r for r in rows if r.get("source") != "Crossref" and
               r["screen"]["bucket"] != "outside"][:count]
    if not targets:
        return None
    from collect import browser_session
    from zotcore import DETAIL_JS
    driver, context, _ = browser_session()
    try:
        page = context.new_page()
        try:
            for index, row in enumerate(targets):
                if index:
                    time.sleep(2)
                row["evidence"] = verify_metadata(page, row, DETAIL_JS)
                if row["evidence"].get("stop"):
                    return row["evidence"]["error"]
        finally:
            page.close()
    finally:
        driver.stop()
    return None


def show(data, top):
    rows = data["records"]
    counts = Counter(r["screen"]["bucket"] for r in rows)
    print("合并去重后共", len(rows), "条    ", "    ".join(
        f"{label} {counts[k]}" for k, label in LABELS.items()))
    for row in [r for r in rows if r["screen"]["bucket"] == "inspect"][:top]:
        print(f"\n{row['id']}  {row['title']}")
        print("  ", row.get("authors"), "·", row.get("publication"), "·", year(row))
        info = row["screen"]
        print("  " + "，".join(h["field"] + "含「" + h["term"] + "」" for h in info["hits"].values()))
        if info["preferred_journal"]:
            print("  刊名与个人偏好相符")
        if row.get("doi"):
            print("  https://doi.org/" + row["doi"])
        if not (row.get("evidence") or {}).get("abstract"):
            print("  缺少摘要，请在原始出处核对研究设计与结论")
        for field, label in (("cites", "引用本批"), ("cited_by", "本批引用它的论文")):
            if info[field]:
                print("  " + label, ", ".join(info[field]))
    nearby = [row for row in rows if row["screen"]["bucket"] == "uncertain"
              and row["screen"]["related_to_inspect"]]
    if nearby:
        print("\n可能使用其他术语的相关研究，仍需核实")
        for row in nearby[:min(3, top)]:
            info = row["screen"]
            print(" ", row["id"], row["title"])
            print("   关联", ", ".join(info["related_to_inspect"]), "待核对",
                  "；".join(info["missing"] or info["notes"]))
    if not counts["inspect"]:
        print("暂时没有证据足够的候选，可查看待补证据组或改换检索词。")
    print("\n以上为核对顺序。尚未判断论文质量，未选中、下载或入库。")


def demo():
    samples = [
        ("高校学生使用电子书的行为研究", "甲", "示例刊甲", "2024", "12"),
        ("数字阅读平台的商业推广", "乙", "示例刊乙", "2024", "1800"),
        ("大学生数字阅读的影响因素", "丙", "示例刊丙", "2015", "260"),
        ("移动设备与数字阅读", "丁", "示例刊丁", "2023", "7"),
    ]
    rows = [dict(id=str(i), title=t, authors=a, publication=p, date=y, cited=c,
                 selection={"status": "pending"}) for i, (t,a,p,y,c) in enumerate(samples)]
    batch = {"kind": "litfetch_discovery", "run_id": "demo1", "query": {"text": "数字阅读"},
             "project_brief": {"project": {"topic": "大学生数字阅读"},
                               "script_guardrails": {"year_min": 2020}}, "records": rows}
    merged = merge([batch, {**batch, "run_id": "demo2", "query": {"text": "电子书"},
                            "records": rows[:1]}])
    merged[-1]["evidence"] = {"abstract": "采用访谈法，考察大学生在移动设备上的阅读行为。"}
    plan = {"concepts": [["大学生", "高校学生"], ["数字阅读", "电子书"]],
            "prefer_journals": [], "exclude": []}
    rank(merged, plan, batch["project_brief"]["script_guardrails"])
    print("离线示例 · 题名、期刊和被引量均为虚构。研究范围为 2020 年以来的大学生数字阅读。")
    show({"records": merged}, 5)
    for row in merged:
        s = row["screen"]
        if s["bucket"] != "inspect":
            print(f"  {LABELS[s['bucket']]} · {row['title']}（被引 {row['cited']}）",
                  "，".join(s["notes"] + s["missing"]))


def main(argv=None):
    parser = argparse.ArgumentParser(description="合并主题发现清单，按概念证据安排核对顺序")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--demo", action="store_true")
    source.add_argument("--input", nargs="+", type=Path, help="一个或多个原始 discovered.json")
    parser.add_argument("--concept", action="append", default=[], help="每组一个概念，同义表达用 | 分隔")
    parser.add_argument("--prefer-journal", action="append", default=[], help="同等相关时优先核对的期刊全名")
    parser.add_argument("--exclude", action="append", default=[], help="命中后转待核对的题名词")
    parser.add_argument("--check-abstracts", type=int, default=0, help="最多打开 0–20 个知网详情页，默认离线")
    parser.add_argument("--top", type=int, default=5, help="终端最多显示几条优先核对记录")
    args = parser.parse_args(argv)
    if args.demo:
        demo()
        return 0
    groups = [[x.strip() for x in group.split("|") if x.strip()] for group in args.concept]
    if not groups or not all(groups):
        parser.error("至少需要一组非空 --concept")
    if not 0 <= args.check_abstracts <= 20 or args.top < 1:
        parser.error("--check-abstracts 范围 0–20，--top 必须大于 0")
    plan = {"concepts": groups, "prefer_journals": [v for v in args.prefer_journal if key(v)],
            "exclude": [v for v in args.exclude if key(v)], "metadata_limit": args.check_abstracts}
    try:
        batches = [json.loads(p.read_text(encoding="utf-8-sig")) for p in args.input]
        if not all(isinstance(b, dict) for b in batches):
            raise ValueError("发现清单必须是对象")
        rows = merge(batches)
        brief = batches[0]["project_brief"]
        rules = brief.get("script_guardrails", {})
        rank(rows, plan, rules)
        run_id = "shortlist-" + uuid.uuid4().hex[:12]
        path = RUNS / run_id / "shortlist.json"
        data = {"schema_version": 1, "kind": "litfetch_discovery", "run_id": run_id,
                "project_brief": brief, "screening_plan": plan, "records": rows,
                "sources": [{"run_id": b["run_id"], "query": b["query"],
                             "stop_reason": b.get("stop_reason")} for b in batches]}
        stop = None
        try:
            if args.check_abstracts:
                stop = enrich(rows, args.check_abstracts)
        except KeyboardInterrupt:
            stop = "用户中止"
        except Exception as exc:
            stop = f"详情核对不可用（{type(exc).__name__}），请检查本机浏览器与依赖"
        finally:
            rank(rows, plan, rules)
            data["stop_reason"] = stop
            write_json_atomic(path, data)
        show(data, args.top)
        print("完整备选清单", path)
        if stop:
            print("详情核对已停止，保留当前结果。", stop, file=sys.stderr)
            return 1
        return 0
    except (ValueError, OSError, KeyError, TypeError) as exc:
        print(f"无法整理清单，{exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    configure_utf8_stdio()
    raise SystemExit(main())
