#!/usr/bin/env python3
"""Open an isolated local browser for interactive sign-in."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import subprocess
import time
from urllib.parse import urlsplit

from _runtime import DATA, browser_port, configure_utf8_stdio, use_local_packages


def find_browser():
    candidates = [
        Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
        Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
        Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
        Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
        Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
        Path("/usr/bin/google-chrome"), Path("/usr/bin/chromium"),
    ]
    if os.environ.get("LOCALAPPDATA"):
        candidates.insert(0, Path(os.environ["LOCALAPPDATA"]) / "Google/Chrome/Application/chrome.exe")
    return next((p for p in candidates if p.is_file()), None)


def main(argv=None):
    parser = argparse.ArgumentParser(description="在独立的本机浏览器窗口中登录知网或图书馆")
    parser.parse_args(argv)
    start = os.environ.get("ZOT_START_URL", "https://kns.cnki.net/kns8s/")
    try:
        port = browser_port()
        url = urlsplit(start)
        if url.scheme not in {"http", "https"} or not url.hostname or url.username or url.password:
            raise ValueError("ZOT_START_URL 需为不含账号信息的网页地址")
    except ValueError as exc:
        parser.error(str(exc))
    use_local_packages()
    try:
        import httpx
    except ImportError:
        parser.error("请先用 python scripts/setup.py 安装依赖")
    exe = find_browser()
    if not exe:
        parser.error("未找到 Edge、Chrome 或 Chromium")
    profile = DATA / "browser_profile"
    profile.mkdir(parents=True, exist_ok=True)
    try:
        subprocess.Popen([
            str(exe), f"--user-data-dir={profile}", f"--remote-debugging-port={port}",
            "--remote-debugging-address=127.0.0.1", "--no-first-run", "--no-default-browser-check",
            "--disable-background-timer-throttling", "--disable-renderer-backgrounding",
            "--disable-backgrounding-occluded-windows", start,
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as exc:
        parser.error(f"浏览器启动失败（{type(exc).__name__}）")
    for _ in range(20):
        time.sleep(1)
        try:
            response = httpx.get(f"http://127.0.0.1:{port}/json/version", timeout=2, trust_env=False)
            if response.status_code == 200 and response.json().get("webSocketDebuggerUrl"):
                print(f"浏览器已就绪（本机端口 {port}）。请在窗口中登录，采集结束前保持窗口打开。")
                return 0
        except (httpx.HTTPError, ValueError, AttributeError):
            continue
    print("调试端口未就绪，请检查浏览器与端口设置。")
    return 1


if __name__ == "__main__":
    configure_utf8_stdio()
    raise SystemExit(main())
