#!/usr/bin/env python3
"""Preview local candidates or a synthetic example without using external services."""
from __future__ import annotations

import argparse
from collections import Counter
import pathlib
import sys

from _runtime import configure_utf8_stdio
from manifest import creator_label, check_candidate, load_manifest, validate_manifest

LABELS = {
    "pending": "待审核", "needs_review": "待复核", "rejected": "已排除",
    "approved": "可查重", "blocked": "已拦截",
}
PDF_LABELS = {
    "downloaded": "本地已下载", "not_downloaded": "未下载", "not_requested": "仅元数据"
}


def demo_manifest():
    records = []
    for number, (title, year, status, reason) in enumerate([
        ("共享批注如何影响大学生的深度阅读", "2024", "approved", "研究对象和方法符合要求"),
        ("电子阅读中的注意力分配", "2023", "needs_review", "摘要未说明受试者年龄，需查全文"),
        ("大学生使用电子书的阅读策略", "2017", "approved", "主题符合，演示误批旧文献"),
    ], 1):
        records.append({
            "id": f"demo-{number}",
            "zotero_item": {"title": title, "date": year, "itemType": "journalArticle"},
            "pdf": {"status": "not_requested"},
            "decision": {
                "status": status, "reason": reason,
                "collection": "阅读行为" if status == "approved" else None,
            },
        })
    return {
        "schema_version": 1, "run_id": "demo",
        "project_brief": {
            "schema_version": 1,
            "project": {"topic": "大学生数字阅读", "zotero_root_collection": "阅读研究"},
            "agent_constraints": {},
            "script_guardrails": {"year_min": 2020, "require_pdf": False},
        },
        "records": records,
    }


def review(manifest, path):
    brief = manifest["project_brief"]
    project = brief["project"]
    counts = Counter()
    root = "待确认" if project.get("root_confirmed") is False else project["zotero_root_collection"]
    print(f"研究主题  {project['topic']}    根分类  {root}")
    for record in manifest["records"]:
        item, decision = record["zotero_item"], record["decision"]
        status = decision["status"]
        errors, _ = check_candidate(path, record, brief)
        if status == "approved" and errors:
            status = "blocked"
        counts[status] += 1
        pdf = record.get("pdf", {})
        year = str(item.get("date") or "")[:4] or "年份未知"
        print(f"\n[{LABELS[status]}] {record['id']}  {year}  {item.get('title') or '题名缺失'}")
        authors = [creator_label(c) for c in item.get("creators", []) if isinstance(c, dict)]
        source = item.get("publicationTitle") or item.get("university")
        details = ["、".join(filter(None, authors)), source, item.get("DOI")]
        if any(details):
            print("  书目 ", " · ".join(str(value) for value in details if value))
        print(f"  分类  {decision.get('collection') or '待定'}    PDF  "
              f"{PDF_LABELS.get(pdf.get('status'), '未知')}")
        if pdf.get("source"):
            print("  附件来源 ", pdf["source"], pdf.get("source_url", ""), pdf.get("matched_by", ""))
        selection = record.get("selection_evidence") or {}
        if selection.get("reason"):
            print("  选文依据 ", selection["reason"])
        if decision.get("reason"):
            print(f"  审核意见  {decision['reason']}")
        if pdf.get("error") and not record.get("errors"):
            print(f"  附件提示  {pdf['error']}")
        for message in errors:
            print(f"  问题  {message}")
    print("\n共 {} 条    {}".format(
        len(manifest["records"]),
        "    ".join(f"{label} {counts[key]}" for key, label in LABELS.items() if counts[key]),
    ))
    print("仅核对本地清单。尚未连接 Zotero、核实分类或查重，没有写入任何条目。")
    return counts


def main(argv=None):
    parser = argparse.ArgumentParser(description="离线预览候选文献和导入限制")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--demo", action="store_true", help="使用三条虚构文献，无需项目配置")
    group.add_argument("--manifest", type=pathlib.Path, help="本机 candidates.json 路径")
    args = parser.parse_args(argv)
    try:
        if args.demo:
            print("离线演示 · 以下文献均为虚构，示例只收录 2020 年及以后的研究。")
            manifest = demo_manifest()
            errors = validate_manifest(manifest)
            if errors:
                raise ValueError("，".join(errors))
        else:
            manifest = load_manifest(args.manifest)
        review(manifest, args.manifest)
    except ValueError as exc:
        print(f"[错误] {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    configure_utf8_stdio()
    raise SystemExit(main())
