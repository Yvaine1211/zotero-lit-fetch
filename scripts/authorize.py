#!/usr/bin/env python3
"""Request persistent write access explicitly, only on the local machine."""
from __future__ import annotations

import argparse
import os
import sys
import tempfile

from _runtime import KEY_FILE, configure_utf8_stdio
from zotcore import require_httpx, API, CONN, httpx


def main(argv=None):
    parser = argparse.ArgumentParser(description="向本机 Zotero 请求持久写入授权，不写文献")
    parser.add_argument("--renew", action="store_true", help="在原有授权失效时重新申请")
    args = parser.parse_args(argv)
    require_httpx(parser)
    try:
        if not args.renew and KEY_FILE.exists() and KEY_FILE.read_text("utf-8").strip():
            print("已有本机授权文件，未重复申请。只读检查无法证明写权限有效，失效后可加 --renew。")
            return 0
        response = httpx.get(API + "/collections", params={"limit": 1}, timeout=8, trust_env=False)
        sid = response.headers.get("zotero-server-id")
        if response.status_code != 200 or not sid:
            print("请打开 Zotero 10+，在高级设置允许本机应用通信后重试。")
            return 1
        headers = {"Content-Type": "application/json", "Zotero-API-Version": "3", "Zotero-Server-ID": sid}
        print("请在 Zotero 窗口确认。仅在愿意保留本机写权限时选择「始终允许」。", flush=True)
        response = httpx.post(CONN + "/api/local/authorize", headers=headers,
                              json={"appName": "Zotero LitFetch"}, timeout=180, trust_env=False)
        response.raise_for_status()
        result = response.json()
        if not isinstance(result, dict) or result.get("remember") is not True:
            print("未收到持久授权，不保存一次性密钥。仍可预览分类和只读查重。")
            return 1
        key = result.get("key")
        if not isinstance(key, str) or not key.strip() or any(c.isspace() for c in key):
            print("授权响应格式异常，未保存。")
            return 1
        KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(dir=KEY_FILE.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                stream.write(key)
            os.replace(name, KEY_FILE)
        finally:
            if os.path.exists(name):
                os.unlink(name)
        print("已保存本机写入授权到 scripts/data/api_key.txt，未写入文献。")
        return 0
    except httpx.HTTPStatusError as exc:
        print(f"授权失败，HTTP {exc.response.status_code}。原文件未改动。", file=sys.stderr)
    except (httpx.HTTPError, OSError, ValueError) as exc:
        print(f"授权未完成（{type(exc).__name__}），请检查本机接口和目录权限。", file=sys.stderr)
    return 1


if __name__ == "__main__":
    configure_utf8_stdio()
    raise SystemExit(main())
