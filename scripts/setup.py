#!/usr/bin/env python3
"""Install package-local dependencies and optionally initialize a project."""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys

from _runtime import LIBS, ROOT, configure_utf8_stdio, use_local_packages
from init import add_project_options, quick_brief, save_brief

REQUIREMENTS = ROOT / "requirements.txt"


def main(argv=None):
    parser = argparse.ArgumentParser(description="安装依赖，可同时快速初始化项目")
    add_project_options(parser)
    parser.add_argument("--doi-only", action="store_true", help="仅安装 httpx，跳过浏览器依赖")
    args = parser.parse_args(argv)
    brief = quick_brief(parser, args)
    print("=" * 52)
    print("  Zotero LitFetch 安装")
    print("=" * 52)
    if sys.version_info < (3, 9):
        print(f"[错误] Python {sys.version.split()[0]} 太旧，需要 3.9+")
        return 1
    if not REQUIREMENTS.exists():
        print(f"[错误] 缺少 {REQUIREMENTS}")
        return 1

    LIBS.mkdir(exist_ok=True)
    command = [
        sys.executable, "-m", "pip", "install", "--target", str(LIBS),
        "--disable-pip-version-check",
    ]
    if args.doi_only:
        command += [next(x for x in REQUIREMENTS.read_text(encoding="utf-8").splitlines()
                         if x.startswith("httpx"))]
    else:
        command += ["-r", str(REQUIREMENTS)]
    custom_index = os.environ.get("ZOT_PIP_INDEX")
    if custom_index:
        command += ["--index-url", custom_index]
        print("使用 ZOT_PIP_INDEX 指定的软件源。")
    else:
        print("使用当前 pip 配置的软件源。如需指定镜像，请设置 ZOT_PIP_INDEX。")
    completed = subprocess.run(command, text=True, capture_output=True)
    if completed.returncode:
        print("[错误] 依赖安装失败。最后的输出：")
        details = (completed.stderr or completed.stdout or "无详细信息").strip().splitlines()
        for line in details[-20:]:
            print("  " + re.sub(r"https?://\S+", "[链接已隐藏]", line, flags=re.I))
        return 1

    use_local_packages()
    for module in (("httpx",) if args.doi_only else ("httpx", "playwright")):
        try:
            __import__(module)
        except ImportError as exc:
            print(f"[错误] 安装后仍无法导入 {module}: {exc}")
            return 1

    if brief is not None:
        return save_brief(brief)
    print("依赖已就绪。若未建立项目，请运行 python scripts/init.py。")
    return 0


if __name__ == "__main__":
    configure_utf8_stdio()
    raise SystemExit(main())
