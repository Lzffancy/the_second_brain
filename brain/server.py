"""本地 HTTP 服务：把 ContextService 开放成任何 Agent / 程序都能调用的 JSON API。

只监听本机回环地址（命令行默认），使用 Bearer token。接口只读，不修改原始数据。
"""
from __future__ import annotations

import hmac
import json
import os
import secrets
import sqlite3
import sys
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from .config import Config
from .context import BadRequest, ContextError, ContextService, NotFound

SERVICE_NAME = "second-brain-context"
VERSION = "0.3.0"
MAX_BODY_BYTES = 1_000_000
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765


def _json_response(handler: BaseHTTPRequestHandler, status: int, payload: Any) -> None:
    body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("X-Content-Type-Options", "nosniff")
    handler.end_headers()
    handler.wfile.write(body)


def _error(code: str, message: str) -> dict[str, Any]:
    return {"error": {"code": code, "message": message}}


def make_handler(service: ContextService, token: str | None = None):
    """生成 HTTP handler。token 为 None 时不鉴权（只建议测试/纯回环使用）。"""

    class Handler(BaseHTTPRequestHandler):
        server_version = "SecondBrain/0.3"
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
            # 不记录查询串、证据 id 等个人数据
            return

        def _send(self, status: int, payload: Any) -> None:
            try:
                _json_response(self, status, payload)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def _authorized(self) -> bool:
            if token is None:
                return True
            auth = self.headers.get("Authorization", "")
            return hmac.compare_digest(auth, f"Bearer {token}")

        def _require_auth(self) -> bool:
            if self._authorized():
                return True
            body = json.dumps(_error("unauthorized", "需要 Authorization: Bearer <token>")).encode("utf-8")
            self.send_response(401)
            self.send_header("WWW-Authenticate", "Bearer")
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return False

        def _body(self) -> dict[str, Any]:
            try:
                length = int(self.headers.get("Content-Length", "0") or 0)
            except ValueError as exc:
                raise BadRequest("Content-Length 不合法") from exc
            if length < 0 or length > MAX_BODY_BYTES:
                raise BadRequest("请求体超过大小限制")
            raw = self.rfile.read(length) if length else b""
            if not raw:
                return {}
            try:
                value = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise BadRequest("请求体必须是 UTF-8 JSON") from exc
            if not isinstance(value, dict):
                raise BadRequest("请求体必须是 JSON 对象")
            return value

        def _handle_exception(self, exc: Exception) -> None:
            if isinstance(exc, BadRequest):
                self._send(400, _error("bad_request", str(exc)))
            elif isinstance(exc, NotFound):
                self._send(404, _error("not_found", str(exc)))
            elif isinstance(exc, ContextError):
                self._send(400, _error("context_error", str(exc)))
            else:
                traceback.print_exc(file=sys.stderr)
                self._send(500, _error("internal_error", "服务内部错误，请查看服务端 stderr 日志"))

        def do_GET(self) -> None:  # noqa: N802
            try:
                parsed = urlparse(self.path)
                path = parsed.path.rstrip("/") or "/"
                if path == "/health":
                    self._send(200, {
                        "ok": True, "service": SERVICE_NAME, "version": VERSION,
                        "auth_required": token is not None,
                    })
                    return
                if not self._require_auth():
                    return
                if path == "/v1/status":
                    self._send(200, service.status())
                    return
                if path == "/v1/sources":
                    self._send(200, service.list_sources())
                    return
                if path == "/v1/evidence":
                    qs = parse_qs(parsed.query, keep_blank_values=True)
                    evidence_id = (qs.get("id") or [""])[0]
                    self._send(200, service.get_evidence(evidence_id))
                    return
                if path == "/v1/conversation":
                    qs = parse_qs(parsed.query, keep_blank_values=True)
                    cid = (qs.get("id") or [""])[0]
                    self._send(200, service.get_conversation(cid))
                    return
                self._send(404, _error("not_found", "未知路径：" + path))
            except Exception as exc:  # noqa: BLE001
                self._handle_exception(exc)

        def do_POST(self) -> None:  # noqa: N802
            try:
                parsed = urlparse(self.path)
                path = parsed.path.rstrip("/") or "/"
                if not self._require_auth():
                    return
                if path not in ("/v1/search", "/v1/context"):
                    self._send(404, _error("not_found", "未知路径：" + path))
                    return
                body = self._body()
                if path == "/v1/search":
                    args = _search_args(body)
                    self._send(200, service.search(**args))
                else:
                    args = _search_args(
                        body, extra_allowed=("token_budget", "max_item_tokens"),
                    )
                    budget = body.get("token_budget", 4000)
                    max_item = body.get("max_item_tokens")
                    self._send(200, service.get_context(
                        token_budget=budget, max_item_tokens=max_item, **args,
                    ))
            except Exception as exc:  # noqa: BLE001
                self._handle_exception(exc)

    return Handler


def _search_args(body: dict[str, Any], extra_allowed: tuple[str, ...] = ()) -> dict[str, Any]:
    allowed = {"query", "limit", "sources", "kinds", "date_from", "date_to", "chat", "sender", "terms"}
    extra = sorted(set(body) - allowed - set(extra_allowed))
    if extra:
        raise BadRequest("未知参数：" + ", ".join(extra))
    if "query" not in body:
        raise BadRequest("缺少 query")
    return {k: body[k] for k in allowed if k in body}


def make_server(
    service: ContextService,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    token: str | None = None,
) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer((host, int(port)), make_handler(service, token))
    server.daemon_threads = True
    return server


def resolve_token(config: Config, explicit: str | None = None) -> tuple[str, str]:
    """返回 (token, 来源说明)。优先 --token / 环境变量，否则读取或生成 data/api_token。"""
    if explicit:
        return explicit, "命令行 --token"
    env = os.environ.get("SECOND_BRAIN_API_TOKEN", "").strip()
    if env:
        return env, "环境变量 SECOND_BRAIN_API_TOKEN"
    path = config.data_dir / "api_token"
    if path.exists():
        existing = path.read_text(encoding="utf-8").strip()
        if existing:
            return existing, str(path)
    token = secrets.token_urlsafe(32)
    path.write_text(token, encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return token, str(path)


def serve_forever(service: ContextService, host: str, port: int, token: str) -> None:
    server = make_server(service, host, port, token)
    actual_host, actual_port = server.server_address[:2]
    print(f"第二大脑 API：http://{actual_host}:{actual_port}", flush=True)
    print("鉴权：Authorization: Bearer <token>（token 在 data/api_token，或由 --token / SECOND_BRAIN_API_TOKEN 指定）", flush=True)
    print("接口：POST /v1/search, POST /v1/context, GET /v1/evidence?id=..., GET /v1/conversation?id=..., GET /v1/sources；Ctrl+C 停止", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
