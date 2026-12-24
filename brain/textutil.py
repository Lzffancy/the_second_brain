"""文本工具：清洗、截断、可读摘要、文件名 slug。"""
from __future__ import annotations

import re
import unicodedata
from pathlib import Path

_WS_RE = re.compile(r"[ \t\u3000]+")
_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_SLUG_BAD_RE = re.compile(r"[^\w\u4e00-\u9fff-]+", re.UNICODE)
_SURROGATE_RE = re.compile(r"[\ud800-\udfff]")


def sanitize_text(text: str) -> str:
    """去掉孤立的代理字符（坏 PDF/异常编码会产生，写文件/入库时会炸 UTF-8）。"""
    return _SURROGATE_RE.sub("", text) if text else ""


def clean_text(text: str) -> str:
    if not text:
        return ""
    text = sanitize_text(text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = _CTRL_RE.sub("", text)
    text = _WS_RE.sub(" ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def slugify(text: str, maxlen: int = 40) -> str:
    text = unicodedata.normalize("NFKC", text or "").strip()
    text = _SLUG_BAD_RE.sub("-", text).strip("-_")
    text = re.sub(r"-{2,}", "-", text)
    if len(text) > maxlen:
        text = text[:maxlen].rstrip("-_")
    return text or "untitled"


def human_size(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    for unit in ("KB", "MB", "GB"):
        n = n / 1024.0
        if n < 1024 or unit == "GB":
            return f"{n:.1f} {unit}"
    return f"{n} B"


def read_text_auto(path: Path, limit_chars: int = 0) -> str:
    """按常见编码尝试读纯文本。limit_chars>0 时最多读这么多字符。"""
    raw = path.read_bytes()
    if limit_chars:
        raw = raw[: limit_chars * 4]
    for enc in ("utf-8-sig", "utf-8", "gb18030", "utf-16"):
        try:
            text = raw.decode(enc)
            return text[:limit_chars] if limit_chars else text
        except (UnicodeDecodeError, UnicodeError):
            continue
    return raw.decode("utf-8", errors="replace")[:limit_chars] if limit_chars else raw.decode("utf-8", errors="replace")


def extractive_summary(text: str, max_chars: int = 160) -> str:
    """不依赖模型的摘要：取前几段有信息量的正文首句拼接。"""
    text = clean_text(text)
    if not text:
        return ""
    lines = [ln.strip() for ln in text.split("\n") if len(ln.strip()) >= 6]
    if not lines:
        return truncate(text, max_chars)
    picked: list[str] = []
    total = 0
    for ln in lines:
        if ln.startswith(("#", "```", "|", "---")):
            continue
        first = re.split(r"(?<=[。！？.!?])\s*", ln)[0]
        if len(first) < 6:
            continue
        if first in picked:
            continue
        picked.append(first)
        total += len(first)
        if total >= max_chars or len(picked) >= 3:
            break
    summary = " ".join(picked) if picked else lines[0]
    return truncate(summary, max_chars)
