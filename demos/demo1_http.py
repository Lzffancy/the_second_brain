#!/usr/bin/env python
"""Demo 1 · 直接调 HTTP API 取一个带证据的上下文包。

先启动服务：
    python run.py serve
再运行：
    python demos/demo1_http.py "我之前关于第二大脑的想法是什么？" --budget 1500
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description="通过 HTTP API 调第二大脑上下文层（Demo 1）")
    ap.add_argument("query", nargs="+")
    ap.add_argument("--url", default=os.environ.get("SECOND_BRAIN_API_URL", "http://127.0.0.1:8765"))
    ap.add_argument("--token", help="默认读 SECOND_BRAIN_API_TOKEN 或 data/api_token")
    ap.add_argument("--token-file", default=str(ROOT / "data" / "api_token"))
    ap.add_argument("--budget", type=int, default=1500)
    ap.add_argument("--limit", type=int, default=8)
    ap.add_argument("--json", action="store_true", help="打印完整 JSON 响应")
    args = ap.parse_args()

    token = args.token or os.environ.get("SECOND_BRAIN_API_TOKEN", "").strip()
    if not token:
        p = Path(args.token_file)
        if not p.exists():
            print(f"找不到 token：{p}。请先启动 `python run.py serve`。", file=sys.stderr)
            return 2
        token = p.read_text(encoding="utf-8").strip()

    body = json.dumps({
        "query": " ".join(args.query), "token_budget": args.budget, "limit": args.limit,
    }, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        args.url.rstrip("/") + "/v1/context", data=body, method="POST",
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + token},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            result = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        print(f"HTTP {exc.code}: {exc.read().decode('utf-8', errors='replace')}", file=sys.stderr)
        return 1
    except urllib.error.URLError as exc:
        print(f"连接不上 {args.url}：{exc.reason}。请先在另一个窗口运行 `python run.py serve`。", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(result["context"], end="")
        print(
            f"\n[检索词：{', '.join(result['terms'])}｜证据 {result['evidence_count']} 条"
            f"｜估算 {result['estimated_tokens']}/{result['token_budget']} tokens"
            f"｜截断：{result['truncated']}]"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
