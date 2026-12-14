#!/usr/bin/env python3
"""Preview or create missing approved collections in the personal library."""
from __future__ import annotations

import argparse
from pathlib import Path
import sys

from _runtime import configure_utf8_stdio
from manifest import check_candidate, load_manifest, project_root
from zotcore import require_httpx, Zotero, httpx


def targets(path):
    data = load_manifest(path)
    brief = data["project_brief"]
    root = project_root(brief)
    names = []
    for row in data["records"]:
        decision = row["decision"]
        if decision["status"] != "approved":
            continue
        errors, _ = check_candidate(path, row, brief)
        if errors:
            raise ValueError(row["id"] + " " + "；".join(errors))
        names.append(decision["collection"].strip())
    if not names:
        raise ValueError("没有已批准的记录")
    for value in [root] + names:
        if (not isinstance(value, str) or not value.strip() or value.strip() != value or
                any(c in value for c in "/\\\r\n\t") or value in (".", "..")):
            raise ValueError("仅支持单独的分类名称，请分别核对根分类与目标分类")
    return root, sorted(set(names))


def plan(collections, root, names):
    """Resolve the whole scope before the first mutation, including nested matches."""
    roots = [c for c in collections if c["data"]["name"] == root and not c["data"].get("parentCollection")]
    if len(roots) > 1:
        raise ValueError(f"存在多个顶层分类「{root}」")
    if not roots:
        return {name: None for name in [root] + names}
    scoped = {roots[0]["key"]}
    while True:
        children = {c["key"] for c in collections if c["data"].get("parentCollection") in scoped}
        if not children - scoped:
            break
        scoped.update(children)
    target = {}
    for name in [root] + names:
        matches = [c["key"] for c in collections if c["key"] in scoped and c["data"]["name"] == name]
        if len(matches) > 1:
            raise ValueError(f"根分类「{root}」内存在多个「{name}」，请先消除歧义")
        target[name] = next(iter(matches), None)
    return target


def prepare(zotero, root, names, apply=False):
    initial = plan(zotero.all_collections(), root, names)
    print("个人文献库 · 根分类", root)
    for name, key in initial.items():
        print("  ", name, f"沿用 {key}" if key else ("计划新建根分类" if name == root else "计划新建直接子分类"))
    if not apply:
        print("仅预览，未写入 Zotero。")
        return []
    created = []
    for name, key in initial.items():
        if key:
            continue
        current = plan(zotero.all_collections(), root, names)
        if any(current[n] != k for n, k in initial.items() if k):
            raise ValueError("原有分类已变化，请重新预览")
        if current[name]:
            raise ValueError("有其他操作创建了同名分类，请重新预览")
        parent = False if name == root else current[root]
        if name != root and not parent:
            raise ValueError("根分类不可用，已停止")
        response = zotero._request("POST", "/collections", json=[{"name": name, "parentCollection": parent}])
        body = response.json()
        if not isinstance(body, dict) or body.get("failed"):
            raise ValueError(f"创建「{name}」未获确认，请核对 Zotero")
        expected = (body.get("successful") or {}).get("0", {}).get("key") or (body.get("success") or {}).get("0")
        records = zotero.all_collections()
        found = plan(records, root, names)[name]
        if not found or found != expected or not any(
            c["key"] == found and (c["data"].get("parentCollection") or False) == parent for c in records
        ):
            raise ValueError(f"无法核对「{name}」键值与父分类，请检查后重新预览")
        initial[name] = found
        created.append(found)
        print("  已创建并核对", name, found)
    return created


def main(argv=None):
    parser = argparse.ArgumentParser(description="预览个人库分类，只处理通过本地检查的 approved 记录")
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--apply", action="store_true", help="已确认分类范围，允许真实新建缺失分类")
    args = parser.parse_args(argv)
    require_httpx(parser)
    started = False
    try:
        root, names = targets(args.manifest)
        client = Zotero(read_only=not args.apply)
        started = True
        prepare(client, root, names, args.apply)
        return 0
    except (ValueError, RuntimeError, httpx.HTTPError, OSError, KeyError, TypeError, AttributeError) as exc:
        print(f"分类处理停止，{exc}", file=sys.stderr)
        if started and args.apply:
            print("可能已新建部分分类，请先重新预览。不会自动删除分类。", file=sys.stderr)
        return 1


if __name__ == "__main__":
    configure_utf8_stdio()
    raise SystemExit(main())
