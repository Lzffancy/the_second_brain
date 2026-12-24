"""Claude Code 本地会话：~/.claude/projects/<项目>/<sessionId>.jsonl（标准转录格式）。"""
from __future__ import annotations

import glob
import json
from pathlib import Path
from typing import Iterator

from ..models import Conversation, Message
from .base import Adapter


def _text(content) -> str:
    if isinstance(content, str):
        return content
    parts = []
    if isinstance(content, list):
        for c in content:
            if isinstance(c, dict) and c.get("type") == "text" and c.get("text"):
                parts.append(str(c["text"]))
    return "\n".join(parts)


class ClaudeCodeAdapter(Adapter):
    name = "claude_code"

    def collect(self) -> Iterator[Conversation]:
        base = self.config.path(self.config.adapter("claude_code").get("path", "~/.claude/projects"))
        if not base.exists():
            self.warn(f"Claude Code 会话目录不存在：{base}")
            return
        files = sorted(glob.glob(str(base / "**" / "*.jsonl"), recursive=True))
        for fp in files:
            path = Path(fp)
            try:
                conv = self._parse(path)
            except Exception as e:
                self.warn(f"读取失败 {path.name}: {e}")
                continue
            if conv:
                yield conv

    def _parse(self, path: Path) -> Conversation | None:
        sid = path.stem
        started, updated = "", ""
        summary = ""
        messages: list[Message] = []
        seen_ids: set[str] = set()
        cwd = ""
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                o = json.loads(line)
            except Exception:
                continue
            if o.get("type") == "summary" and o.get("summary"):
                summary = o["summary"]
                continue
            sid = o.get("sessionId") or sid
            cwd = cwd or o.get("cwd") or ""
            ts = o.get("timestamp") or ""
            if ts:
                started = started or ts
                updated = ts
            msg = o.get("message") if isinstance(o.get("message"), dict) else o
            role = msg.get("role")
            if o.get("type") not in ("user", "assistant") and role not in ("user", "assistant"):
                continue
            if role not in ("user", "assistant"):
                continue
            mid = o.get("uuid") or msg.get("id") or ""
            if mid and mid in seen_ids:
                continue
            if mid:
                seen_ids.add(mid)
            text = _text(msg.get("content")).strip()
            if not text or text.startswith("<"):
                continue
            messages.append(Message(role=role, content=text, created_at=ts))
        if not messages:
            return None
        first_user = next((m.content for m in messages if m.role == "user"), "")
        title = summary or (first_user.splitlines()[0][:50] if first_user else sid)
        return Conversation(
            source="claude_code", platform="Claude Code", source_id=sid, title=title.strip(),
            started_at=started, updated_at=updated, url=f"claude://session/{sid}",
            messages=messages, raw={"file": str(path), "cwd": cwd},
        )
