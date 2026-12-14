#!/usr/bin/env python3
"""Import only approved manifest records into Zotero."""
from __future__ import annotations

import argparse
import copy
import datetime as dt
import json
import pathlib
import sys

from _runtime import configure_utf8_stdio
from manifest import check_candidate, load_manifest, project_root, ROOT_PENDING, write_json_atomic
from zotcore import require_httpx, Zotero, httpx


def archive_previous_results(path):
    path = pathlib.Path(path)
    if not path.exists():
        return None
    try:
        previous = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"已有 import-results.json 无法归档：{exc}") from exc
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    archive = path.with_name(f"import-results-history-{stamp}.json")
    write_json_atomic(archive, previous)
    return archive


def main(argv=None):
    parser = argparse.ArgumentParser(description="将已批准的候选记录安全写入 Zotero")
    parser.add_argument("--manifest", required=True, help="candidates.json 路径")
    parser.add_argument("--limit", type=int, help="最多处理几条；试跑建议 2-3")
    parser.add_argument("--dry-run", action="store_true", help="执行校验和查重，但不写 Zotero")
    args = parser.parse_args(argv)
    require_httpx(parser)

    manifest_path = pathlib.Path(args.manifest)
    try:
        manifest = load_manifest(manifest_path)
    except ValueError as exc:
        print(f"[错误] {exc}", file=sys.stderr)
        return 2
    brief = manifest.get("project_brief") or {}
    try:
        root = project_root(brief)
    except ValueError as exc:
        if not args.dry_run:
            print(f"[错误] {exc}", file=sys.stderr)
            return 2
        root = None  # Allow read-only duplicate checks without assuming a destination.

    approved = [
        record for record in manifest["records"]
        if record.get("decision", {}).get("status") == "approved"
    ]
    if args.limit is not None:
        if args.limit < 1:
            parser.error("--limit 必须大于 0")
        approved = approved[:args.limit]
    if not approved:
        print("[错误] 清单中没有可处理的 approved 记录", file=sys.stderr)
        return 2

    output_path = manifest_path.parent / ("dry-run-results.json" if args.dry_run else "import-results.json")
    try:
        archived_path = None if args.dry_run else archive_previous_results(output_path)
    except ValueError as exc:
        print(f"[错误] {exc}；为避免覆盖证据，本次未写 Zotero", file=sys.stderr)
        return 2
    if archived_path:
        print(f"已保存上一次入库结果：{archived_path}")

    try:
        zotero = Zotero(read_only=args.dry_run)
    except RuntimeError as exc:
        print(f"[错误] {exc}", file=sys.stderr)
        return 2

    results = {
        "schema_version": 1,
        "run_id": manifest["run_id"],
        "processed_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "dry_run": args.dry_run,
        "records": [],
    }
    collection_cache = {}
    failures = 0

    for index, record in enumerate(approved, 1):
        record_id = record["id"]
        title = record.get("metadata", {}).get("title") or record.get("query") or record_id
        print(f"[{index}/{len(approved)}] {title[:60]}")
        outcome = {
            "id": record_id,
            "status": "blocked",
            "item_key": None,
            "errors": [],
        }

        outcome["errors"], pdf_path = check_candidate(manifest_path, record, brief)
        if outcome["errors"]:
            failures += 1
            results["records"].append(outcome)
            print("  阻止入库：" + "；".join(outcome["errors"]))
            continue

        try:
            duplicate, reason = zotero.find_duplicate(record["zotero_item"])
        except Exception as exc:
            outcome["errors"].append(f"查重失败：{type(exc).__name__}: {exc}")
            failures += 1
            results["records"].append(outcome)
            print("  查重失败，未写入")
            continue
        if duplicate:
            outcome.update({
                "status": "duplicate",
                "item_key": duplicate.get("key"),
                "duplicate_reason": reason,
            })
            results["records"].append(outcome)
            print(f"  跳过重复：{reason}，现有条目 {duplicate.get('key')}")
            continue

        outcome["duplicate_checked"] = True
        collection_name = record["decision"]["collection"].strip()
        try:
            if root is None:
                raise ValueError(ROOT_PENDING)
            if collection_name not in collection_cache:
                collection_cache[collection_name] = zotero.resolve_collection(
                    collection_name, root_name=root
                )
            collection = collection_cache[collection_name]
        except (ValueError, RuntimeError, httpx.HTTPError) as exc:
            outcome["errors"].append(str(exc))
            failures += 1
            results["records"].append(outcome)
            print(f"  阻止入库：{exc}")
            continue

        if args.dry_run:
            outcome["status"] = "validated"
            results["records"].append(outcome)
            print("  校验通过（dry-run 未写入）")
            continue

        item = copy.deepcopy(record["zotero_item"])
        tags = list(item.get("tags") or [])
        if not any(tag.get("tag") == collection_name for tag in tags if isinstance(tag, dict)):
            tags.append({"tag": collection_name})
        item["tags"] = tags

        marker = f"litfetch:{manifest['run_id']}:{record_id}"
        operation = zotero.push_approved(
            item, collection["key"], marker=marker, pdf_path=pdf_path
        )
        outcome.update(operation)
        complete = (
            operation["item_created"]
            and operation["collection_assigned"]
            and operation["collection_clean"]
            and (
                not operation["attachment_requested"]
                or (operation["attachment_created"] and operation.get("attachment_verified"))
            )
        )
        outcome["status"] = "complete" if complete else "partial"
        if not complete:
            failures += 1
            print("  部分完成：" + "；".join(operation["errors"]))
        else:
            print(f"  完成：条目 {operation['item_key']}")
        results["records"].append(outcome)
        # Keep the keys of completed writes available for rollback after interruption.
        write_json_atomic(output_path, results)

    write_json_atomic(output_path, results)
    complete_count = sum(r["status"] == "complete" for r in results["records"])
    validated_count = sum(r["status"] == "validated" for r in results["records"])
    duplicate_count = sum(r["status"] == "duplicate" for r in results["records"])
    print(
        f"\n完成 {complete_count}，校验 {validated_count}，重复 {duplicate_count}，失败/部分 {failures}"
    )
    print(f"结果：{output_path}")
    return 1 if failures else 0


if __name__ == "__main__":
    configure_utf8_stdio()
    raise SystemExit(main())
