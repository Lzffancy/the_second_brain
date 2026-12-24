"""Codex CLI/桌面端本地会话：~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl.zst"""
from __future__ import annotations

import glob
import json
import os
import re
from pathlib import Path
from typing import Iterator

from ..models import Conversation, Message
from .base import Adapter

try:  # 本机已安装，用于解压 .zst 会话
    import zstandard
except ImportError:  # pragma: no cover
    zstandard = None  # type: ignore

_ENV_BLOCK = re.compile(r"<(environment_context|app-context|permissions|collaboration_mode)>.*?</\1>", re.S)


def _open_lines(path: Path) -> list[str]:
    if path.suffix == ".zst":
        if zstandard is None:
            raise RuntimeError("缺少 zstandard 包，无法解压 .jsonl.zst")
        with open(path, "rb") as fh:
            data = zstandard.ZstdDecompressor().stream_reader(fh).read()
        return data.decode("utf-8", errors="replace").splitlines()
    return path.read_text(encoding="utf-8", errors="replace").splitlines()


def _content_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for c in content:
            if isinstance(c, dict) and c.get("text"):
                parts.append(str(c["text"]))
            elif isinstance(c, str):
                parts.append(c)
        return "\n".join(parts)
    return ""


class CodexAdapter(Adapter):
    name = "codex"

    def collect(self) -> Iterator[Conversation]:
        base = self.config.path(self.config.adapter("codex").get("path", "~/.codex/sessions"))
        if not base.exists():
            self.warn(f"Codex 会话目录不存在：{base}")
            return
        titles = self._thread_titles(base.parent)
        files = sorted(glob.glob(str(base / "**" / "*.jsonl*"), recursive=True))
        for fp in files:
            path = Path(fp)
            try:
                lines = _open_lines(path)
            except Exception as e:
                self.warn(f"读取失败 {path.name}: {e}")
                continue
            conv = self._parse(lines, path, titles)
            if conv:
                yield conv

    @staticmethod
    def _thread_titles(codex_home: Path) -> dict[str, str]:
        titles: dict[str, str] = {}
        idx = codex_home / "session_index.jsonl"
        if idx.exists():
            for line in idx.read_text(encoding="utf-8", errors="replace").splitlines():
                try:
                    o = json.loads(line)
                    if o.get("id") and o.get("thread_name"):
                        titles[o["id"]] = o["thread_name"]
                except Exception:
                    continue
        return titles

    def _parse(self, lines: list[str], path: Path, titles: dict[str, str]) -> Conversation | None:
        sid = path.stem.replace(".jsonl", "")
        started = ""
        messages: list[Message] = []
        for line in lines:
            try:
                o = json.loads(line)
            except Exception:
                continue
            ts = o.get("timestamp") or ""
            payload = o.get("payload") or {}
            typ = o.get("type")
            if typ == "session_meta":
                sid = payload.get("id") or sid
                started = payload.get("timestamp") or ts or started
            if typ != "response_item" or payload.get("type") != "message":
                continue
            role = payload.get("role")
            if role not in ("user", "assistant"):
                continue
            text = _content_text(payload.get("content"))
            text = _ENV_BLOCK.sub("", text).strip()
            if not text:
                continue
            if role == "user" and text.startswith("<"):
                # 其余 XML 包裹的注入块（如 <user_instructions>）整体跳过
                if re.match(r"^<[a-z_]+>.*</[a-z_]+>$", text, re.S):
                    continue
            if started == "" and ts:
                started = ts
            messages.append(Message(role=role, content=text, created_at=ts))
        if not messages:
            return None
        first_user = next((m.content for m in messages if m.role == "user"), "")
        title = titles.get(sid) or (first_user.splitlines()[0][:50] if first_user else sid)
        return Conversation(
            source="codex", platform="Codex", source_id=sid, title=title.strip(),
            started_at=started, updated_at=messages[-1].created_at or started,
            url=f"codex://session/{sid}", messages=messages,
            raw={"file": str(path)},
        )
