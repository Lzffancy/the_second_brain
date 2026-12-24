"""Agent 交接入库：读取 inbox/web/*.jsonl 里 agent 用真实浏览器抓来的对话，校验后入库。

协议见 docs/AGENT_INGEST.md。每条记录一个 JSON 对象（每行一个，或 {"conversations":[...]}）。
只负责稳定的簿记：校验、补默认值、生成稳定 id、交给 pipeline 去重/落库/建索引。
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Iterator

from ..models import Conversation, Message
from ..textutil import truncate
from .base import Adapter

SCHEMA_VERSION = "sb.conversation.v1"
PLATFORMS = {
    "deepseek": "DeepSeek",
    "doubao": "豆包",
    "gemini": "Gemini",
    "chatgpt": "ChatGPT",
    "kimi": "Kimi",
    "yuanbao": "腾讯元宝",
    "claude": "Claude",
    "qwen": "通义千问",
}
_ROLE_MAP = {
    "user": "user", "human": "user", "me": "user", "提问者": "user",
    "assistant": "assistant", "ai": "assistant", "bot": "assistant", "model": "assistant", "助手": "assistant",
    "system": "system", "contact": "contact", "other": "contact", "对方": "contact",
}


def platform_name(source: str) -> str:
    return PLATFORMS.get(source, source)


def load_records(path: Path) -> list[tuple[dict | None, str]]:
    """返回 [(记录, 错误)]；文件读不了时返回一条错误。"""
    try:
        raw = path.read_text(encoding="utf-8-sig", errors="replace")
    except Exception as e:  # noqa: BLE001
        return [(None, f"读取失败：{e}")]
    if path.suffix.lower() == ".jsonl":
        out: list[tuple[dict | None, str]] = []
        for no, line in enumerate(raw.splitlines(), 1):
            line = line.strip()
            if not line:
                continue
            try:
                out.append((json.loads(line), ""))
            except json.JSONDecodeError as e:
                out.append((None, f"第 {no} 行不是合法 JSON：{e.msg}"))
        return out
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        return [(None, f"不是合法 JSON：{e.msg}")]
    if isinstance(data, dict) and isinstance(data.get("conversations"), list):
        return [(x, "") for x in data["conversations"]]
    if isinstance(data, list):
        return [(x, "") for x in data]
    return [(data, "")]


def _derive_source_id(rec: dict[str, Any], url: str, title: str, first_user: str) -> str:
    sid = str(rec.get("source_id") or "").strip()
    if sid:
        return sid
    if url:
        tail = url.rstrip("/").split("?")[0].split("#")[0].rsplit("/", 1)[-1].strip()
        if 6 <= len(tail) <= 80:
            return tail
        return hashlib.sha1(url.encode("utf-8")).hexdigest()[:12]
    return hashlib.sha1(f"{title}|{first_user}".encode("utf-8")).hexdigest()[:12]


def record_to_conversation(rec: Any) -> tuple[Conversation | None, str]:
    """校验并转换单条记录。返回 (Conversation, 错误信息)。"""
    if not isinstance(rec, dict):
        return None, "记录必须是 JSON 对象"
    source = str(rec.get("source") or "").strip().lower()
    if not source:
        return None, "缺少 source（如 deepseek / doubao / gemini / chatgpt）"
    if any(c in source for c in " \t/:：\n"):
        return None, f"source 只能是短的站点标识，收到：{source!r}"
    msgs_raw = rec.get("messages")
    if not isinstance(msgs_raw, list) or not msgs_raw:
        return None, "缺少 messages 或为空"
    messages: list[Message] = []
    for i, m in enumerate(msgs_raw):
        if not isinstance(m, dict):
            return None, f"messages[{i}] 必须是对象"
        role = _ROLE_MAP.get(str(m.get("role") or "").strip().lower(), "unknown")
        content = m.get("content")
        if content is None:
            content = m.get("text")
        if not isinstance(content, str) or not content.strip():
            return None, f"messages[{i}].content 缺失或为空"
        messages.append(Message(role=role, content=content.strip(), created_at=str(m.get("created_at") or "")))
    if not any(m.role in ("user", "assistant") for m in messages):
        return None, "messages 里至少要有一条 role 为 user 或 assistant 的消息"
    url = str(rec.get("url") or "").strip()
    first_user = next((m.content for m in messages if m.role == "user"), "")
    title = str(rec.get("title") or "").strip()
    if not title:
        title = (first_user.splitlines()[0] if first_user else "")[:50].strip() or "未命名对话"
    sid = _derive_source_id(rec, url, title, first_user)
    started = str(rec.get("started_at") or rec.get("collected_at") or "").strip()
    updated = str(rec.get("updated_at") or started)
    parts = rec.get("participants")
    participants = [str(p) for p in parts] if isinstance(parts, list) else []
    return Conversation(
        source=f"web.{source}", platform=platform_name(source), source_id=sid,
        title=truncate(title, 160), started_at=started, updated_at=updated, url=url,
        participants=participants, messages=messages,
        raw={"schema": str(rec.get("schema") or ""), "collected_at": str(rec.get("collected_at") or ""),
             "collected_by": str(rec.get("collected_by") or "agent")},
    ), ""


class WebIngestAdapter(Adapter):
    """扫描 inbox/web/ 下 agent 投递的 JSONL/JSON 对话文件。"""

    name = "webingest"

    def collect(self) -> Iterator[Conversation]:
        web_dir = self.config.inbox_dir / "web"
        if not web_dir.exists():
            return
        files = sorted(p for p in web_dir.rglob("*") if p.is_file() and p.suffix.lower() in (".jsonl", ".json"))
        for path in files:
            st = path.stat()
            fingerprint = f"{st.st_mtime_ns}:{st.st_size}"
            if self.store.state_get("webingest", str(path)) == fingerprint:
                continue
            for no, (rec, err) in enumerate(load_records(path), 1):
                if err:
                    self.warn(f"{path.name} 第{no}条：{err}")
                    continue
                conv, err = record_to_conversation(rec)
                if err:
                    self.warn(f"{path.name} 第{no}条：{err}")
                    continue
                yield conv
            self.store.state_set("webingest", str(path), fingerprint)
