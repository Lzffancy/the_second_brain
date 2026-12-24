#!/usr/bin/env python
"""Demo 1 · 模拟一个 MCP Agent 客户端：启动 `run.py mcp`，调用 get_context 拿证据。

这就是任何支持 MCP 的 Agent 产品接入第二大脑时做的同一组 JSON-RPC 调用。

    python demos/demo1_mcp.py "我之前关于第二大脑的想法是什么？" --budget 1500
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class MCPClient:
    def __init__(self) -> None:
        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        self.proc = subprocess.Popen(
            [sys.executable, str(ROOT / "run.py"), "mcp"],
            cwd=str(ROOT), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, encoding="utf-8", env=env,
        )
        self._id = 0

    def request(self, method: str, params: dict | None = None) -> dict:
        self._id += 1
        msg = {"jsonrpc": "2.0", "id": self._id, "method": method}
        if params is not None:
            msg["params"] = params
        assert self.proc.stdin and self.proc.stdout
        self.proc.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
        self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        if not line:
            err = self.proc.stderr.read() if self.proc.stderr else ""
            raise RuntimeError("MCP server 提前退出：" + err[-2000:])
        response = json.loads(line)
        if "error" in response:
            raise RuntimeError(f"MCP error: {response['error']}")
        return response["result"]

    def notify(self, method: str) -> None:
        assert self.proc.stdin
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": method}) + "\n")
        self.proc.stdin.flush()

    def close(self) -> None:
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
            self.proc.wait(timeout=5)
        except Exception:
            self.proc.kill()


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description="MCP stdio 客户端演示（Demo 1）")
    ap.add_argument("query", nargs="+")
    ap.add_argument("--budget", type=int, default=1500)
    ap.add_argument("--limit", type=int, default=8)
    args = ap.parse_args()

    client = MCPClient()
    try:
        init = client.request("initialize", {
            "protocolVersion": "2025-06-18", "capabilities": {},
            "clientInfo": {"name": "second-brain-demo", "version": "0.1"},
        })
        client.notify("notifications/initialized")
        tools = client.request("tools/list")["tools"]
        print(f"MCP server: {init['serverInfo']['name']} {init['serverInfo']['version']}"
              f"（协议 {init['protocolVersion']}）", file=sys.stderr)
        print("可用工具: " + ", ".join(t["name"] for t in tools), file=sys.stderr)
        result = client.request("tools/call", {
            "name": "get_context",
            "arguments": {
                "query": " ".join(args.query), "token_budget": args.budget, "limit": args.limit,
            },
        })
        if result.get("isError"):
            print("工具调用失败：" + result["content"][0]["text"], file=sys.stderr)
            return 1
        payload = result.get("structuredContent") or json.loads(result["content"][0]["text"])
        print(payload["context"], end="")
        print(
            f"\n[MCP get_context｜检索词：{', '.join(payload['terms'])}"
            f"｜证据 {payload['evidence_count']} 条｜估算 {payload['estimated_tokens']}"
            f"/{payload['token_budget']} tokens｜截断：{payload['truncated']}]"
        )
        return 0
    except Exception as exc:  # noqa: BLE001
        print(f"Demo 失败：{exc}", file=sys.stderr)
        return 1
    finally:
        client.close()


if __name__ == "__main__":
    raise SystemExit(main())
