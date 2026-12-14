#!/usr/bin/env python3
"""Export a recursive Zotero project collection to JSON, CSV, and Markdown."""
from __future__ import annotations

import argparse
import csv
import json

from manifest import creator_label
from _runtime import DATA, configure_utf8_stdio
from zotcore import require_httpx, project_scope, collection_scope, httpx

EXPORT = DATA / "export"


def csv_safe(value):
    text = str(value or "")
    return "'" + text if text.startswith(("=", "+", "-", "@")) else text


def main(argv=None):
    parser = argparse.ArgumentParser(description="将整个根分类导出到本地 JSON、CSV 和 Markdown")
    parser.parse_args(argv)
    require_httpx(parser)
    try:
        zotero, root_name, root = project_scope()
    except (RuntimeError, ValueError, httpx.HTTPError) as exc:
        print(f"[错误] {exc}")
        return 2

    collections = collection_scope(zotero, root_name, root)
    records_by_key = {}
    for path, collection in collections:
        for item in zotero.items_in(collection["key"]):
            key = item["key"]
            if key not in records_by_key:
                data = item["data"]
                records_by_key[key] = {
                    "key": key,
                    "collections": [],
                    "type": data.get("itemType", ""),
                    "title": data.get("title", ""),
                    "creators": [creator_label(c) for c in data.get("creators", [])],
                    "date": data.get("date", ""),
                    "journal": data.get("publicationTitle", ""),
                    "university": data.get("university", ""),
                    "volume": data.get("volume", ""),
                    "issue": data.get("issue", ""),
                    "pages": data.get("pages", ""),
                    "DOI": data.get("DOI", ""),
                    "abstract": data.get("abstractNote", ""),
                    "extra": data.get("extra", ""),
                    "tags": [tag.get("tag", "") for tag in data.get("tags", [])],
                    "catalog": data.get("libraryCatalog", ""),
                    "hasPdf": zotero.has_pdf(key),
                }
            records_by_key[key]["collections"].append(path)
    records = list(records_by_key.values())
    if not records:
        print("没有数据可导出")
        return 0

    EXPORT.mkdir(parents=True, exist_ok=True)
    (EXPORT / "library.json").write_text(
        json.dumps(records, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    with (EXPORT / "library.csv").open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.writer(handle)
        writer.writerow([
            "分类", "类型", "题名", "作者", "年份", "期刊/单位",
            "卷", "期", "页码", "DOI", "有PDF", "来源",
        ])
        for record in records:
            writer.writerow([
                csv_safe("; ".join(record["collections"])),
                csv_safe(record["type"]), csv_safe(record["title"]),
                csv_safe("; ".join(record["creators"])), csv_safe(record["date"]),
                csv_safe(record["journal"] or record["university"]),
                csv_safe(record["volume"]), csv_safe(record["issue"]),
                csv_safe(record["pages"]), csv_safe(record["DOI"]),
                "是" if record["hasPdf"] else "否", csv_safe(record["catalog"]),
            ])

    markdown = [
        f"# {root_name} 文献库总览", "",
        f"- 去重条目：{len(records)}",
        f"- 有全文 PDF：{sum(record['hasPdf'] for record in records)}", "",
    ]
    for record in sorted(records, key=lambda value: (value["collections"], value["date"], value["title"])):
        mark = "📄" if record["hasPdf"] else "—"
        markdown.extend([
            f"## {mark} {record['title']}",
            f"- 分类：{'; '.join(record['collections'])}",
            f"- 作者：{'; '.join(record['creators'])}",
            f"- 年份：{record['date'] or '?'}",
            f"- 出处：{record['journal'] or record['university']}",
        ])
        if record["DOI"]:
            markdown.append(f"- DOI：{record['DOI']}")
        markdown.append("")
    (EXPORT / "library.md").write_text("\n".join(markdown), encoding="utf-8")
    print(f"导出 {len(records)} 条到：{EXPORT}")
    return 0


if __name__ == "__main__":
    configure_utf8_stdio()
    raise SystemExit(main())
