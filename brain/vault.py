"""Markdown 输出（Obsidian 兼容）。DB 是检索真相源，vault 是给人看、给人改、可 git 的视图。"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from .models import Conversation, FileRef, Note
from .textutil import human_size, slugify, truncate

ROLE_LABEL = {"user": "用户", "assistant": "助手", "contact": "对方", "system": "系统", "unknown": "原文"}


def _yaml_value(v: Any) -> str:
    # JSON 字符串/数组同时是合法的 YAML 标量/流式序列，避免手写转义出错
    return json.dumps(v, ensure_ascii=False)


def frontmatter(data: dict[str, Any]) -> str:
    lines = ["---"]
    for k, v in data.items():
        if v is None or v == "":
            continue
        lines.append(f"{k}: {_yaml_value(v)}")
    lines.append("---")
    return "\n".join(lines)


def short_id(entity_id: str) -> str:
    return hashlib.sha1(entity_id.encode("utf-8")).hexdigest()[:6]


def date_part(iso: str) -> str:
    m = re.match(r"(\d{4}-\d{2}-\d{2})", iso or "")
    return m.group(1) if m else "undated"


def source_dir(source: str) -> str:
    return re.sub(r"[^\w.-]+", "-", source).strip("-")


def conv_relpath(conv: Conversation) -> str:
    return f"AI对话/{source_dir(conv.source)}/{date_part(conv.started_at)}-{slugify(conv.title)}-{short_id(conv.id)}.md"


def note_relpath(note: Note) -> str:
    return f"笔记/{source_dir(note.source)}/{date_part(note.created_at)}-{slugify(note.title)}-{short_id(note.id)}.md"


def file_relpath(f: FileRef) -> str:
    return f"文件索引/{slugify(f.name, 50)}-{short_id(f.id)}.md"


def render_conversation(conv: Conversation, raw_ref: str) -> str:
    fm = frontmatter({
        "id": conv.id,
        "source": conv.source,
        "platform": conv.platform,
        "title": conv.title,
        "date": conv.started_at,
        "updated": conv.updated_at,
        "url": conv.url,
        "participants": conv.participants,
        "messages": len(conv.messages),
        "raw_ref": raw_ref,
        "tags": ["ai-chat", conv.source],
    })
    out = [fm, "", f"# {conv.title}", ""]
    out.append(f"- 来源：{conv.platform}")
    if conv.started_at:
        out.append(f"- 时间：{conv.started_at}")
    if conv.url:
        out.append(f"- 链接：{conv.url}")
    out.append(f"- 消息数：{len(conv.messages)}")
    out.append(f"- 原始记录：`{raw_ref}`")
    out.append("")
    for m in conv.messages:
        label = ROLE_LABEL.get(m.role, m.role)
        out.append(f"## {label}")
        out.append("")
        out.append(m.content.strip())
        out.append("")
    return "\n".join(out).rstrip() + "\n"


def render_note(note: Note, raw_ref: str) -> str:
    fm = frontmatter({
        "id": note.id,
        "source": note.source,
        "platform": note.platform,
        "title": note.title,
        "date": note.created_at,
        "url": note.url,
        "tags": ["note", note.source, *note.tags],
        "raw_ref": raw_ref,
    })
    out = [fm, "", f"# {note.title}", ""]
    if note.url:
        out.append(f"- 链接：{note.url}")
    if note.created_at:
        out.append(f"- 时间：{note.created_at}")
    out.append("")
    out.append(note.content.strip())
    out.append("")
    return "\n".join(out)


def render_file(f: FileRef, raw_ref: str, excerpt: str) -> str:
    fm = frontmatter({
        "id": f.id,
        "path": f.path,
        "ext": f.ext,
        "size": f.size,
        "mtime": f.mtime,
        "sha256": f.sha256,
        "tags": ["file-index", f.ext or "other"],
        "raw_ref": raw_ref,
    })
    out = [fm, "", f"# {f.name}", ""]
    out.append(f"- 位置：`{f.path}`")
    out.append(f"- 类型：{f.ext or '无扩展名'}　大小：{human_size(f.size)}　修改：{f.mtime}")
    if f.summary:
        out.append(f"- 摘要：{f.summary}")
    out.append("")
    if excerpt:
        out.append("## 文本摘录")
        out.append("")
        out.append(excerpt)
        out.append("")
    return "\n".join(out)


def write_text(vault_dir: Path, relpath: str, content: str) -> None:
    target = vault_dir / relpath
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
