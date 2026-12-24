"""手动投递入口：把网页另存的 .md/.txt（或手机笔记导出）丢进 inbox/ 即可入库。"""
from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Iterator

from ..models import Note
from ..textutil import clean_text, slugify
from .base import Adapter


def _split_frontmatter(raw: str) -> tuple[dict[str, str], str]:
    meta: dict[str, str] = {}
    if raw.startswith("---"):
        end = raw.find("\n---", 3)
        if end > 0:
            head = raw[3:end]
            body = raw[end + 4:]
            for line in head.splitlines():
                if ":" in line:
                    k, v = line.split(":", 1)
                    meta[k.strip().lower()] = v.strip().strip("\"'")
            return meta, body.lstrip("\n")
    return meta, raw


class InboxAdapter(Adapter):
    name = "inbox"

    def collect(self) -> Iterator[Note]:
        inbox = self.config.inbox_dir
        for path in sorted(inbox.rglob("*")):
            if not path.is_file() or path.suffix.lower() not in {".md", ".txt"}:
                continue
            st = path.stat()
            key = str(path)
            fingerprint = f"{st.st_mtime_ns}:{st.st_size}"
            if self.store.state_get("inbox", key) == fingerprint:
                continue
            raw = path.read_text(encoding="utf-8-sig", errors="replace")
            if not raw.strip():
                continue
            meta, body = _split_frontmatter(raw)
            body = clean_text(body)
            title = meta.get("title", "")
            if not title:
                m = re.search(r"^#\s+(.+)$", body, re.M)
                title = m.group(1).strip() if m else path.stem
            tags = [t.strip() for t in re.split(r"[,，]", meta.get("tags", "")) if t.strip()]
            created = meta.get("date") or datetime.fromtimestamp(st.st_mtime).astimezone().isoformat(timespec="seconds")
            rel = path.relative_to(inbox).as_posix()
            self.store.state_set("inbox", key, fingerprint)
            yield Note(
                source="inbox", platform="手动投递", source_id=rel, title=title, content=body,
                created_at=created, url=meta.get("url", ""), tags=tags, raw={"file": str(path)},
            )
