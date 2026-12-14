#!/usr/bin/env python3
"""Safely preview or roll back items created by one LitFetch run."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys

from _runtime import RUNS_DIR, configure_utf8_stdio, run_id
from manifest import write_json_atomic
from zotcore import require_httpx, Zotero, has_exact_tag

ITEM_KEY_RE = re.compile(r"^[A-Za-z0-9]{8}$")


def created_records(results):
    return [
        record for record in results.get("records", [])
        if isinstance(record, dict)
        and record.get("item_created") is True
        and record.get("status") in {"complete", "partial"}
        and record.get("item_key")
    ]


def load_result_history(run_dir, run_id):
    paths = sorted(run_dir.glob("import-results*.json"))
    if not paths:
        raise ValueError("找不到 import-results.json 或历史结果")
    records = []
    seen = set()
    for path in paths:
        try:
            result = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"无法读取 {path.name}：{exc}") from exc
        if not isinstance(result, dict):
            raise ValueError(f"{path.name} 顶层必须是对象")
        if result.get("run_id") != run_id:
            raise ValueError(f"{path.name} 的 run_id 与参数不一致")
        for record in created_records(result):
            identity = (record.get("id"), record.get("item_key"))
            if identity not in seen:
                seen.add(identity)
                records.append(record)
    return paths, records


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="预览或撤回某次 LitFetch 新建的条目；默认不删除"
    )
    parser.add_argument("--run-id", type=run_id, required=True, help="要撤回的运行批次")
    parser.add_argument("--item-key", action="append", help="仅处理此条目，可多次指定")
    parser.add_argument(
        "--yes", action="store_true",
        help="确认执行；不加此参数时只预览",
    )
    args = parser.parse_args(argv)
    require_httpx(parser)

    run_dir = RUNS_DIR / args.run_id
    try:
        result_paths, records = load_result_history(run_dir, args.run_id)
    except ValueError as exc:
        print(f"[错误] {exc}", file=sys.stderr)
        return 2
    if args.item_key:
        selected = set(args.item_key)
        missing = selected - {r["item_key"] for r in records}
        if missing or not all(ITEM_KEY_RE.fullmatch(k) for k in selected):
            print("[错误] 指定的 key 无效或不属于本批新建记录，未执行撤回", file=sys.stderr)
            return 2
        records = [r for r in records if r["item_key"] in selected]
    if not records:
        print("没有找到本批次由 LitFetch 新建且可撤回的条目。")
        return 0

    try:
        zotero = Zotero(read_only=not args.yes)
    except RuntimeError as exc:
        print(f"[错误] {exc}", file=sys.stderr)
        return 2

    output = {
        "schema_version": 1,
        "run_id": args.run_id,
        "processed_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "dry_run": not args.yes,
        "source_results": [path.name for path in result_paths],
        "records": [],
    }
    failures = 0
    action = "撤回" if args.yes else "预览"
    print(f"{action}批次 {args.run_id}：共 {len(records)} 个候选条目")

    for index, record in enumerate(records, 1):
        record_id = record.get("id")
        item_key = str(record.get("item_key") or "")
        marker = f"litfetch:{args.run_id}:{record_id}"
        outcome = {
            "id": record_id,
            "item_key": item_key,
            "marker": marker,
            "status": "blocked",
            "error": None,
        }
        print(f"[{index}/{len(records)}] {record_id} / {item_key}")

        if not ITEM_KEY_RE.fullmatch(item_key):
            outcome["error"] = "item_key 格式无效"
        else:
            try:
                item = zotero.get(f"/items/{item_key}")
                matches = zotero.find_by_tag(marker)
            except Exception as exc:
                outcome["error"] = f"读取 Zotero 条目失败：{type(exc).__name__}: {exc}"
            else:
                title = item.get("data", {}).get("title") or "无题名"
                outcome["title"] = title
                print(f"  题名  {title}")
                exact_match = (
                    item.get("key") == item_key
                    and has_exact_tag(item, marker)
                    and len(matches) == 1
                    and matches[0].get("key") == item_key
                )
                if not exact_match:
                    outcome["error"] = "条目 key 与唯一运行标签未能双重核验"
                elif not args.yes:
                    outcome["status"] = "planned"
                    print("  将移动到 Zotero 回收站（本次仅预览）")
                else:
                    try:
                        deleted, message = zotero.trash_item(item)
                    except Exception as exc:
                        deleted, message = False, f"{type(exc).__name__}: {exc}"
                    if deleted:
                        outcome["status"] = "trashed"
                        print("  已移动到 Zotero 回收站")
                    else:
                        outcome["error"] = f"撤回未确认：{message}"

        if outcome["error"]:
            failures += 1
            print(f"  需核对：{outcome['error']}")
        output["records"].append(outcome)
        if args.yes and outcome["error"]:
            print("已停止后续撤回，请先核对当前条目和未处理记录。")
            break

    output_path = run_dir / ("rollback-results.json" if args.yes else "rollback-preview.json")
    write_json_atomic(output_path, output)
    print(f"\n结果：{output_path}")
    if not args.yes and not failures:
        print("当前只是预览。请核对题名和 key。仅撤回部分条目时用 --item-key 限定范围并重新预览。")
    return 1 if failures else 0


if __name__ == "__main__":
    configure_utf8_stdio()
    raise SystemExit(main())
