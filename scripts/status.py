#!/usr/bin/env python3
"""Show recursive Zotero collection status with paginated reads."""
from __future__ import annotations

import argparse

from _runtime import configure_utf8_stdio, run_id
from zotcore import require_httpx, project_scope, collection_scope, httpx


def item_has_run_tag(item, run_id):
    prefix = f"litfetch:{run_id}:"
    return any(
        isinstance(tag, dict) and str(tag.get("tag", "")).startswith(prefix)
        for tag in item.get("data", {}).get("tags", [])
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description="查看 Zotero 分类中的文献状态")
    parser.add_argument("--run-id", help="只统计带有本次 LitFetch 运行标记的条目")
    args = parser.parse_args(argv)
    require_httpx(parser)
    try:
        if args.run_id:
            run_id(args.run_id)
        zotero, root_name, root = project_scope(args.run_id)
        collections = collection_scope(zotero, root_name, root)
    except (RuntimeError, ValueError, httpx.HTTPError) as exc:
        print(f"[错误] {exc}")
        return 2

    failed = False
    unique_items = {}
    scope = f"LitFetch 批次 {args.run_id}" if args.run_id else "全部现有条目"
    print(f"\n「{root_name}」文献库状态（{scope}）\n")
    print(f"{'分类路径':<38} {'总数':>5} {'中文':>5} {'外文':>5} {'PDF':>5}")
    print("-" * 68)
    for path, collection in collections:
        try:
            items = zotero.items_in(collection["key"])
            if args.run_id:
                items = [item for item in items if item_has_run_tag(item, args.run_id)]
            pdf_count = 0
            for item in items:
                unique_items[item["key"]] = item
                if zotero.has_pdf(item["key"]):
                    pdf_count += 1
            cn = sum(item["data"].get("libraryCatalog") == "CNKI" for item in items)
            en = sum(item["data"].get("libraryCatalog") == "Crossref" for item in items)
            print(f"{path:<38} {len(items):>5} {cn:>5} {en:>5} {pdf_count:>5}")
        except Exception as exc:
            failed = True
            print(f"{path:<38} 读取失败：{exc}")
    print("-" * 68)
    print(f"去重后的分类内条目：{len(unique_items)}")
    return 1 if failed else 0


if __name__ == "__main__":
    configure_utf8_stdio()
    raise SystemExit(main())
