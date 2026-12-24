"""统一数据模型。所有适配器都产出这里的三种归一化对象，后面的存储/检索不感知来源。"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


@dataclass
class Message:
    role: str  # user | assistant | unknown | system
    content: str
    created_at: str = ""
    seq: int = 0


@dataclass
class Conversation:
    source: str  # 适配器名：codex / web.deepseek ...
    platform: str  # 展示名：Codex / DeepSeek
    source_id: str  # 来源内稳定 id
    title: str
    started_at: str = ""
    updated_at: str = ""
    url: str = ""
    participants: list[str] = field(default_factory=list)
    messages: list[Message] = field(default_factory=list)
    raw: dict = field(default_factory=dict)

    @property
    def id(self) -> str:
        return f"{self.source}:{self.source_id}"


@dataclass
class Note:
    source: str
    platform: str
    source_id: str
    title: str
    content: str
    created_at: str = ""
    url: str = ""
    tags: list[str] = field(default_factory=list)
    raw: dict = field(default_factory=dict)

    @property
    def id(self) -> str:
        return f"{self.source}:{self.source_id}"


@dataclass
class FileRef:
    source: str
    platform: str
    source_id: str  # 通常为路径
    path: str
    name: str
    ext: str
    size: int
    mtime: str
    sha256: str = ""
    summary: str = ""
    text: str = ""  # 仅入库用于检索，不落到 Markdown 全文（只落摘录）
    raw: dict = field(default_factory=dict)

    @property
    def id(self) -> str:
        return f"{self.source}:{self.source_id}"
