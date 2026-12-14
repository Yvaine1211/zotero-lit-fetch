#!/usr/bin/env python3
"""Build a clean, shareable ZIP from an explicit release allowlist."""
from __future__ import annotations

import argparse
import datetime as dt
import pathlib
import zipfile

from _runtime import configure_utf8_stdio


ROOT = pathlib.Path(__file__).resolve().parents[1]
INSTALL_FILES = (
    ".gitignore",
    "README.md",
    "requirements.txt",
    "SKILL.md",
    "references/litfetch.svg",
    "references/collect.md",
    "references/discovery.md",
    "references/setup.md",
    "references/workflow.md",
    "scripts/_runtime.py",
    "scripts/authorize.py",
    "scripts/bibliography.py",
    "scripts/browser.py",
    "scripts/check.py",
    "scripts/collect.py",
    "scripts/discover.py",
    "scripts/export.py",
    "scripts/import_manifest.py",
    "scripts/init.py",
    "scripts/manifest.py",
    "scripts/open_access.py",
    "scripts/prepare_collections.py",
    "scripts/review.py",
    "scripts/rollback.py",
    "scripts/setup.py",
    "scripts/shortlist.py",
    "scripts/status.py",
    "scripts/zotcore.py",
)
RELEASE_FILES = INSTALL_FILES + (
    "scripts/package_release.py",
    "tests/test_workflow.py",
    "tests/test_sharing.py",
    "tests/test_shortlist.py",
    "tests/test_integration.py",
)
FORBIDDEN_PARTS = {
    "data", "libs", "__pycache__", "rules.json", "api_key.txt",
    "browser_profile", "runs",
}


def release_files(root=ROOT, install=False):
    root = pathlib.Path(root).resolve()
    files = [root / name for name in (INSTALL_FILES if install else RELEASE_FILES)]
    for path in files:
        validate_release_path(path.relative_to(root))
        if path.resolve() != path:
            raise ValueError(f"发行文件不能通过链接重定向：{path.relative_to(root)}")
    missing = [str(path.relative_to(root)) for path in files if not path.is_file()]
    if missing:
        raise FileNotFoundError("发行文件缺失：" + ", ".join(missing))
    return sorted(set(files), key=lambda path: path.as_posix().lower())


def validate_release_path(relative_path):
    lowered = {part.lower() for part in relative_path.parts}
    if lowered & FORBIDDEN_PARTS or relative_path.as_posix() not in RELEASE_FILES:
        raise ValueError(f"禁止加入发行包：{relative_path}")


def main(argv=None):
    parser = argparse.ArgumentParser(description="生成不含本机数据的分享 ZIP")
    parser.add_argument("--output", type=pathlib.Path, help="ZIP 输出路径")
    parser.add_argument("--install", action="store_true", help="生成不含测试和打包工具的安装包")
    args = parser.parse_args(argv)
    kind = "install" if args.install else "source"
    output = (args.output or ROOT.parent / (
        f"zotero-lit-fetch-{kind}-{dt.date.today().strftime('%Y%m%d')}.zip"
    )).resolve()
    if output.suffix.lower() != ".zip":
        parser.error("--output 请指定 .zip 文件")
    output.parent.mkdir(parents=True, exist_ok=True)

    files = release_files(install=args.install)
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in files:
            relative = path.relative_to(ROOT)
            validate_release_path(relative)
            entry = "zotero-lit-fetch/" + relative.as_posix()
            if args.install and relative.as_posix() == "README.md":
                user_guide = path.read_text(encoding="utf-8").partition("\n## 维护者\n")[0]
                archive.writestr(entry, user_guide.rstrip() + "\n")
            else:
                archive.write(path, entry)

    print(f"已生成干净分享包：{output}")
    print(f"已按清单打包 {len(files)} 个文件。公开前请检查文件内容。")
    return 0


if __name__ == "__main__":
    configure_utf8_stdio()
    raise SystemExit(main())

