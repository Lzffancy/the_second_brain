"""通用的对话文件解析：对未知结构的 JSONL/JSON 做启发式提取。

用于结构不固定或无法提前确认的来源（如 WorkBuddy 本地会话）。
只认真正的文本消息：tool_result / tool_use / 图片块、任务通知、子代理消息、摘要注入一律丢弃。
提取不出任何消息时返回 None，不产生脏数据。
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from ..models import Conversation, Message

_TEXT_BLOCK_TYPES = {"text", "input_text", "output_text", "markdown"}
_TITLE_KEYS = ("thread_name", "conversation_title", "chat_title", "title")
_TIME_KEYS = ("started_at", "created_at", "createdAt", "timestamp", "created_time", "time", "ts", "updated_at")
_ID_KEYS = ("session_id", "sessionId", "conversation_id", "conversationId", "thread_id", "chat_id")

# 这些是系统/多代理协作注入的伪用户消息，不是人说的话
_NOISE_PREFIX = (
    "<task-notification", "<teammate-message", "<cb_summary", "<environment_context", "<app-context",
    "<system", "<user_instructions", "<permissions", "<collaboration_mode", "<subagent",
    "<conversation_history_summary",
    "Please continue with the conversation based on the summarized context above",
    "Please continue based on the summarized context above",
    "<task_result", "<tool_response", "<function_results",
    "Use the TaskOutput tool", "The user cancelled this task", "Tool loaded",
    "The user doesn't want to proceed", "Your task is to", "TaskCreate",
)
_NOISE_EXACT = {"[User Cancelled]", "/compact"}
# 上下文压缩命令与压缩摘要块：客户端/工具注入的伪用户消息，不是人说的话
_COMPACTION_SUMMARY_RE = re.compile(r"^Summary:\s*\n+\s*1\.\s+\*\*Primary Request and Intent:\*\*", re.I)
# 上下文压缩后拼进用户消息的整块摘要/通知
_INLINE_NOISE_RE = re.compile(
    r"<(conversation_history_summary|task-notification|teammate-message|cb_summary)[^>]*>.*?</\1>", re.S)


def _content_text(content: Any) -> str:
    """只取文本类内容块；工具调用/工具结果/图片等一律忽略。"""
    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        if content.get("type") == "text" and content.get("text"):
            return str(content["text"])
        return ""
    if isinstance(content, list):
        parts: list[str] = []
        for c in content:
            if isinstance(c, str):
                parts.append(c)
            elif isinstance(c, dict):
                t = c.get("type")
                if t in _TEXT_BLOCK_TYPES and c.get("text"):
                    parts.append(str(c["text"]))
                elif t is None and c.get("text"):
                    parts.append(str(c["text"]))
        return "\n".join(p for p in parts if p)
    return ""


def _msg_from(obj: Any) -> tuple[str, str, str] | None:
    """从任意对象里识别 {role, content, time}。"""
    if not isinstance(obj, dict):
        return None
    candidates: list[dict] = [obj]
    for k in ("message", "payload", "data", "response_item"):
        if isinstance(obj.get(k), dict):
            candidates.append(obj[k])
    for d in candidates:
        role = d.get("role") or d.get("sender") or d.get("author")
        if isinstance(role, dict):
            role = role.get("role") or role.get("type")
        typ = d.get("type")
        if role not in ("user", "assistant") and typ in ("user", "assistant"):
            role = typ
        if role not in ("user", "assistant"):
            continue
        if "content" in d:
            text = _content_text(d.get("content"))
        elif "text" in d:
            text = _content_text(d.get("text"))
        else:
            continue
        text = (text or "").strip()
        if not text:
            return None
        if role == "user":
            text = _INLINE_NOISE_RE.sub("", text).strip()
            if not text:
                return None
            if text.startswith(_NOISE_PREFIX) or text in _NOISE_EXACT:
                return None
            if _COMPACTION_SUMMARY_RE.match(text):
                return None
            if text.startswith("<") and text.endswith(">") and len(text) < 400 and "\n" not in text:
                return None
        ts = ""
        for k in _TIME_KEYS:
            v = d.get(k) or obj.get(k)
            if isinstance(v, (int, float)) and v > 10**12:  # 毫秒时间戳
                v = v / 1000
            if isinstance(v, (int, float)):
                v = datetime.fromtimestamp(v).astimezone().isoformat(timespec="seconds")
            if isinstance(v, str) and len(v) >= 10:
                ts = v
                break
        return role, text, ts
    return None


def _iter_records(path: Path) -> list[Any]:
    raw = path.read_text(encoding="utf-8-sig", errors="replace")
    records: list[Any] = []
    if path.suffix.lower() == ".jsonl":
        for line in raw.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except Exception:
                continue
    else:
        try:
            data = json.loads(raw)
        except Exception:
            return []
        if isinstance(data, list):
            records.extend(data)
        elif isinstance(data, dict):
            nested_key = None
            for k in ("messages", "conversation", "items", "turns", "records", "events"):
                if isinstance(data.get(k), list):
                    nested_key = k
                    break
            if nested_key:
                records.append({kk: vv for kk, vv in data.items() if kk != nested_key})
                records.extend(data[nested_key])
            else:
                records.append(data)
    return records


def parse_generic_chat(path: Path, source: str, platform: str) -> Conversation | None:
    records = _iter_records(path)
    if not records:
        return None
    title = ""
    sid = path.stem
    started = updated = ""
    messages: list[Message] = []
    for rec in records:
        if not isinstance(rec, dict):
            continue
        m = _msg_from(rec)
        if m is None and isinstance(rec.get("message"), dict):
            m = _msg_from(rec["message"])
        for k in _TIME_KEYS:
            v = rec.get(k)
            if isinstance(v, str) and len(v) >= 10 and "T" in v or (isinstance(v, str) and len(v) >= 10 and "-" in v):
                started = started or v
                updated = v
        for k in _ID_KEYS:
            v = rec.get(k)
            if isinstance(v, str) and 6 <= len(v) <= 80 and sid == path.stem:
                sid = v
                break
        if m:
            role, text, ts = m
            if messages and messages[-1].role == role and messages[-1].content == text:
                continue
            if started == "" and ts:
                started = ts
            messages.append(Message(role=role, content=text, created_at=ts))
        else:
            # 对话级的标题字段只从非消息记录里取，避免把工具名当成标题
            for k in _TITLE_KEYS:
                v = rec.get(k)
                if isinstance(v, str) and v.strip() and len(v.strip()) <= 120 and not title and not v.strip().startswith("<"):
                    title = v.strip()
    # 至少有一条真实用户输入，才认为是一段对话（过滤纯子代理/工具日志）
    if not any(m.role == "user" for m in messages):
        return None
    first_user = next((m.content for m in messages if m.role == "user"), "")
    if not title:
        title = (first_user.splitlines()[0][:50] if first_user else sid).strip()
    return Conversation(
        source=source, platform=platform, source_id=sid, title=title,
        started_at=started, updated_at=updated or started, url="",
        messages=messages, raw={"file": str(path)},
    )
