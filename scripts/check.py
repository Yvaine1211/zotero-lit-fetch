#!/usr/bin/env python3
"""Validate prerequisites for collection or approved-manifest import."""
from __future__ import annotations

import argparse
from importlib.util import find_spec
import sys

from _runtime import browser_port, configure_utf8_stdio, use_local_packages
import init
from manifest import project_root


def onboarding():
    """Read local project hints only, without logging in or connecting to services."""
    use_local_packages()
    print("首次使用检查 · 本机只读")
    print("Python", sys.version.split()[0])
    if sys.version_info < (3, 9):
        print("需要 Python 3.9 或更新版本")
        return 1
    for name in ("httpx", "playwright"):
        print(name, "已找到" if find_spec(name) else "未找到")
    if not init.RULES.exists():
        print("尚未建立项目。先了解研究主题和任务目标。")
        return 0
    try:
        brief = init.load_rules()
    except RuntimeError as exc:
        print(f"已有项目无法读取，请先核对原文件。{exc}", file=sys.stderr)
        return 1
    print(init.project_summary(brief))
    return 0


class Report:
    def __init__(self):
        self.failures = 0

    def ok(self, message):
        print(f"  [OK] {message}")

    def fail(self, message, hint=""):
        self.failures += 1
        print(f"  [!!] {message}")
        if hint:
            print(f"       → {hint}")


def load_brief(report, path=None):
    try:
        brief = init.load_rules(path)
    except RuntimeError as exc:
        report.fail(str(exc))
        return None
    project = brief["project"]
    root = "待确认" if project.get("root_confirmed") is False else project["zotero_root_collection"]
    report.ok("项目简报有效，根分类 " + root)
    return brief


def check_browser(report, httpx):
    try:
        port = browser_port()
        response = httpx.get(
            f"http://127.0.0.1:{port}/json/list", timeout=5, trust_env=False
        )
        response.raise_for_status()
        pages = response.json()
        report.ok(f"调试浏览器端口 {port} 可连接，共 {len(pages)} 个页面")
        if not any("cnki.net" in str(page.get("url", "")) for page in pages):
            report.fail("浏览器中没有知网页面", "打开知网并确认已经登录；脚本无法证明账号有效")
    except Exception as exc:
        report.fail(f"调试浏览器不可用：{exc}", "运行 python scripts/browser.py")


def check_zotero(report, httpx, brief, manifest=None):
    from zotcore import Zotero

    if not brief:
        return
    try:
        root = project_root(brief)
        zotero = Zotero()
        zotero.all_collections()
        report.ok("本机有授权文件，分类可读取。只读检查无法证明写入授权仍有效")
    except (RuntimeError, ValueError, httpx.HTTPError) as exc:
        report.fail(f"Zotero 环境检查失败，{exc}")
        return

    if root:
        try:
            zotero.resolve_root(root)
            report.ok(f"找到唯一根分类：{root}")
        except ValueError as exc:
            report.fail(str(exc))

    if manifest is not None:
        approved = [
            record for record in manifest["records"]
            if record.get("decision", {}).get("status") == "approved"
        ]
        if not approved:
            report.fail("清单中没有 approved 记录")
        else:
            report.ok(f"清单中有 {len(approved)} 条 approved 记录")
        for name in sorted({r["decision"]["collection"].strip() for r in approved}):
            try:
                zotero.resolve_collection(name, root_name=root)
                report.ok(f"目标分类存在且唯一：{name}")
            except ValueError as exc:
                report.fail(str(exc))


def main(argv=None):
    parser = argparse.ArgumentParser(description="LitFetch 环境检查")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--onboarding", action="store_true", help="离线检查首次使用环境和项目，不接触浏览器或 Zotero")
    group.add_argument("--for-collect", action="store_true", help="检查知网采集环境")
    group.add_argument("--for-doi", action="store_true", help="只检查 DOI 元数据采集所需的本地条件")
    group.add_argument("--for-import", action="store_true", help="检查 Zotero 入库环境")
    parser.add_argument("--manifest", help="入库检查时验证 candidates.json")
    parser.add_argument("--brief", help="采集环境检查时使用临时项目简报")
    args = parser.parse_args(argv)
    if args.brief and not (args.for_collect or args.for_doi):
        parser.error("--brief 需要和 --for-collect 或 --for-doi 一起使用")
    if args.manifest and not args.for_import:
        parser.error("--manifest 需要和 --for-import 一起使用")
    if args.onboarding:
        return onboarding()

    report = Report()
    print("=" * 52)
    print("  Zotero LitFetch 环境检查")
    print("=" * 52)
    if sys.version_info >= (3, 9):
        report.ok(f"Python {sys.version.split()[0]}")
    else:
        report.fail(f"Python {sys.version.split()[0]} 太旧，需要 3.9+")

    needs_browser = not (args.for_import or args.for_doi)
    needs_zotero = not (args.for_collect or args.for_doi)
    try:
        use_local_packages()
        import httpx
        report.ok("httpx 可导入")
        if needs_browser:
            from playwright.sync_api import sync_playwright  # noqa: F401
            report.ok("Playwright 可导入")
    except ImportError as exc:
        command = "python scripts/setup.py" if needs_browser else "python scripts/setup.py --doi-only"
        report.fail(f"依赖缺失：{exc}", f"运行 {command}")
        httpx = None

    manifest = None
    if args.manifest:
        from manifest import load_manifest
        try:
            manifest = load_manifest(args.manifest)
        except ValueError as exc:
            report.fail(str(exc))
            return 1
        brief = manifest["project_brief"]
        report.ok("按清单内保存的项目规则和根分类检查，不读取当前 rules.json")
    else:
        brief = load_brief(report, args.brief)
    if httpx is not None and needs_browser:
        check_browser(report, httpx)
    if httpx is not None and needs_zotero:
        check_zotero(report, httpx, brief, manifest)

    print("=" * 52)
    if report.failures:
        print(f"检查失败：{report.failures} 项")
        return 1
    if args.for_doi:
        print("本地检查通过。未连接外部服务。en 模式可用 --skip-pdf 查书目，或用 --open-only 取开放 PDF。")
    elif needs_browser:
        print("检查通过。浏览器端口可用不代表账号有全文权限。")
    else:
        print("检查通过。正式入库前请用 --dry-run 校验候选并查重。")
    return 0


if __name__ == "__main__":
    configure_utf8_stdio()
    raise SystemExit(main())
