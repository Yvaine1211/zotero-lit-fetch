"""Shared paths and configuration. Importing this module does not create files."""
from __future__ import annotations

import os
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
DATA = HERE / "data"
RUNS_DIR = DATA / "runs"
KEY_FILE = DATA / "api_key.txt"
RULES = ROOT / "rules.json"
LIBS = HERE / "libs"


def use_local_packages():
    for path in (ROOT / "libs", LIBS):
        if path.is_dir() and str(path) not in sys.path:
            sys.path.insert(0, str(path))


def browser_port():
    port = os.environ.get("ZOT_CDP_PORT", "9333")
    if not (port.isascii() and port.isdigit() and len(port) <= 5 and 1 <= int(port) <= 65535):
        raise ValueError("ZOT_CDP_PORT 必须是 1 到 65535 之间的端口号")
    return int(port)


def run_id(value):
    if not value or not all(ch.isalnum() or ch in "-_" for ch in value):
        raise ValueError("批次名只允许字母、数字、连字符和下划线")
    return value


def configure_utf8_stdio(stdout=None, stderr=None):
    """Use UTF-8 for captured Windows output without failing on wrapped streams."""
    streams = (
        sys.stdout if stdout is None else stdout,
        sys.stderr if stderr is None else stderr,
    )
    for stream in streams:
        reconfigure = getattr(stream, "reconfigure", None)
        if not callable(reconfigure):
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            # Some IDE/test wrappers expose reconfigure but reject changes.
            pass
