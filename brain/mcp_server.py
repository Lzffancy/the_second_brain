"""第二大脑 MCP server（stdio，JSON-RPC 2.0，一行一条 JSON）。

任何支持 MCP 的 Agent 产品都可以把下面这些工具接进自己的工具列表：
  search / get_context / get_evidence / get_conversation / list_sources

stdout 只输出协议消息；调试信息写 stderr。
"""
from __future__ import annotations

import json
import sys
from typing import Any, TextIO

from .context import BadRequest, ContextError, ContextService, NotFound

SERVER_NAME = "second-brain-context"
VERSION = "0.3.0"
SUPPORTED_PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")

_FILTER_PROPS = {
    "sources": {
        "type": "array", "items": {"type": "string"},
        "description": "限定来源（可选）。逻辑源名如 deepseek、chatgpt、gemini、claude、workbuddy、codex、wechat、local_files；先调 list_sources 查看。",
    },
    "kinds": {
        "type": "array", "items": {"type": "string", "enum": ["ai_chat", "wechat", "file", "note"]},
        "description": "限定数据类型（可选）。",
    },
    "date_from": {"type": "string", "description": "起始日期（含），YYYY-MM-DD。"},
    "date_to": {"type": "string", "description": "结束日期（含），YYYY-MM-DD。"},
}

_TOOLS: list[dict[str, Any]] = [
    {
        "name": "search",
        "description": (
            "检索本地个人上下文库（AI 对话、本地文件索引、微信消息）。"
            "返回带 evidence_id、来源、时间、摘要的原始证据片段，不生成回答。"
            "适合先看有哪些相关证据；需要可直接放进提示词的上下文时用 get_context。"
            "query 用自然语言或关键词均可，会自动切词；也可显式传 terms。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "要检索的问题或关键词。"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 10},
                "terms": {
                    "type": "array", "items": {"type": "string"},
                    "description": "可选。显式检索词；提供时覆盖自动切词。",
                },
                **_FILTER_PROPS,
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_context",
        "description": (
            "检索本地个人上下文并按 token 预算组装成可直接放入提示词的上下文包。"
            "每条证据带 [编号]、evidence_id、来源和时间；返回内容只是证据，不是结论。"
            "适合回答关于用户个人经历、想法、计划、偏好或工作的问题之前调用。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "要检索的问题或主题。"},
                "token_budget": {"type": "integer", "minimum": 200, "maximum": 50000, "default": 4000},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 20},
                "max_item_tokens": {"type": "integer", "minimum": 20, "maximum": 20000},
                "terms": {"type": "array", "items": {"type": "string"}},
                **_FILTER_PROPS,
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_evidence",
        "description": "按 evidence_id 取回完整原文证据（用于展开引用、核对上下文）。",
        "inputSchema": {
            "type": "object",
            "properties": {"evidence_id": {"type": "string"}},
            "required": ["evidence_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_conversation",
        "description": "按 conversation_id 取回 AI 对话的完整元数据与全部消息。",
        "inputSchema": {
            "type": "object",
            "properties": {"conversation_id": {"type": "string"}},
            "required": ["conversation_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "list_sources",
        "description": "查看当前上下文库的来源、条目数、最近覆盖和可检索后端状态。",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
]


def _rpc_result(msg_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _rpc_error(msg_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def _tool_result(payload: Any, is_error: bool = False) -> dict[str, Any]:
    text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False, indent=2)
    out: dict[str, Any] = {
        "content": [{"type": "text", "text": text}],
        "isError": is_error,
    }
    if not is_error and isinstance(payload, dict):
        out["structuredContent"] = payload
    return out


def _call_tool(service: ContextService, name: str, args: dict[str, Any]) -> dict[str, Any]:
    if name == "search":
        payload = service.search(**args)
    elif name == "get_context":
        payload = service.get_context(**args)
    elif name == "get_evidence":
        payload = service.get_evidence(**args)
    elif name == "get_conversation":
        payload = service.get_conversation(**args)
    elif name == "list_sources":
        payload = service.list_sources()
    else:
        return _tool_result(f"未知工具：{name}", is_error=True)
    return _tool_result(payload)


def handle_message(service: ContextService, message: Any) -> dict[str, Any] | None:
    """处理一条 JSON-RPC 消息。通知（无 id）返回 None。"""
    if not isinstance(message, dict):
        return _rpc_error(None, -32600, "Invalid Request")
    msg_id = message.get("id")
    method = message.get("method")
    if not isinstance(method, str):
        if "id" not in message:
            return None
        return _rpc_error(msg_id, -32600, "Invalid Request")
    is_notification = "id" not in message

    if method == "initialize":
        params = message.get("params") or {}
        requested = params.get("protocolVersion") if isinstance(params, dict) else None
        version = requested if requested in SUPPORTED_PROTOCOL_VERSIONS else SUPPORTED_PROTOCOL_VERSIONS[0]
        result = {
            "protocolVersion": version,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "version": VERSION},
            "instructions": (
                "这是用户本机个人上下文库的只读检索层。需要了解用户自己的对话、想法、项目或历史时，"
                "先调用 get_context（或 search）获取带出处的证据；引用时保留 [编号] 和 evidence_id。"
                "证据只是原始片段，不是结论；不要编造没有检索到的个人事实。"
            ),
        }
        return None if is_notification else _rpc_result(msg_id, result)
    if is_notification:
        return None
    if method == "ping":
        return _rpc_result(msg_id, {})
    if method == "tools/list":
        return _rpc_result(msg_id, {"tools": _TOOLS})
    if method == "tools/call":
        params = message.get("params")
        if not isinstance(params, dict) or not isinstance(params.get("name"), str):
            return _rpc_error(msg_id, -32602, "Invalid params: tools/call 需要 name 和 arguments")
        name = params["name"]
        args = params.get("arguments") or {}
        if not isinstance(args, dict):
            return _rpc_result(msg_id, _tool_result("arguments 必须是对象", is_error=True))
        try:
            result = _call_tool(service, name, args)
        except (BadRequest, NotFound, ContextError) as exc:
            result = _tool_result(str(exc), is_error=True)
        except TypeError as exc:
            result = _tool_result(f"工具参数不合法：{exc}", is_error=True)
        except Exception as exc:  # noqa: BLE001
            print(f"MCP tool error: {exc!r}", file=sys.stderr)
            result = _tool_result("工具执行失败，请查看 MCP server 的 stderr 日志", is_error=True)
        return _rpc_result(msg_id, result)
    return _rpc_error(msg_id, -32601, f"Method not found: {method}")


def serve_stdio(service: ContextService, stdin: TextIO | None = None, stdout: TextIO | None = None) -> None:
    """MCP stdio 主循环。使用文本流（UTF-8）。"""
    if stdin is None:
        try:
            sys.stdin.reconfigure(encoding="utf-8", errors="replace")
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
        stdin = sys.stdin
    if stdout is None:
        stdout = sys.stdout
    for line in stdin:
        if not line.strip():
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            response = _rpc_error(None, -32700, "Parse error")
        else:
            response = handle_message(service, message)
        if response is not None:
            stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            stdout.flush()
