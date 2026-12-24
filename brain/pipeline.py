"""采集 → 归一化 → 存储 → 索引 的串联。这一层不感知任何具体来源。"""
from __future__ import annotations

import hashlib
import json
import re
import time
from typing import Any

from . import vault
from .adapters import ADAPTERS
from .config import Config
from .db import Store
from .models import Conversation, FileRef, Note, now_iso
from .textutil import truncate

EXCERPT_CHARS = 1200


def _digest(payload: dict[str, Any]) -> str:
    blob = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


class RawArchive:
    """append-only 的原始记录归档：data/raw/<source>.jsonl。同一条记录只落一次盘。"""

    def __init__(self, raw_dir):
        self.raw_dir = raw_dir
        self._seen: dict[str, set[str]] = {}

    def _load(self, path) -> set[str]:
        seen: set[str] = set()
        if path.exists():
            with open(path, "r", encoding="utf-8") as f:
                for line in f:
                    try:
                        seen.add(json.loads(line)["rid"])
                    except Exception:
                        continue
        return seen

    def append(self, source: str, rid: str, record: dict[str, Any]) -> str:
        fname = re.sub(r"[^\w.-]+", "-", source) + ".jsonl"
        path = self.raw_dir / fname
        if fname not in self._seen:
            self._seen[fname] = self._load(path)
        if rid not in self._seen[fname]:
            rec = {"rid": rid, "captured_at": now_iso(), **record}
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
            self._seen[fname].add(rid)
        return f"data/raw/{fname}#{rid}"


class Pipeline:
    def __init__(self, config: Config, store: Store):
        self.config = config
        self.store = store
        self.archive = RawArchive(config.raw_dir)

    # ---------- 三类实体的落库 ----------
    def handle_conversation(self, conv: Conversation) -> bool:
        payload = {
            "source": conv.source, "platform": conv.platform, "source_id": conv.source_id,
            "title": conv.title, "started_at": conv.started_at, "updated_at": conv.updated_at,
            "url": conv.url, "participants": conv.participants,
            "messages": [{"role": m.role, "content": m.content, "created_at": m.created_at} for m in conv.messages],
        }
        if not payload["messages"]:
            return False
        digest = _digest(payload)
        raw_ref = self.archive.append(conv.source, f"{conv.id}#{digest}", {"id": conv.id, "type": "conversation", "data": payload})
        rel = self.store.get_markdown_path("conversation", conv.id) or vault.conv_relpath(conv)
        vault.write_text(self.config.vault_dir, rel, vault.render_conversation(conv, raw_ref))
        self.store.upsert_conversation(conv, raw_ref, rel, digest)
        return True

    def handle_note(self, note: Note) -> bool:
        if not note.content.strip():
            return False
        payload = {"source": note.source, "platform": note.platform, "source_id": note.source_id,
                   "title": note.title, "content": note.content, "created_at": note.created_at,
                   "url": note.url, "tags": note.tags}
        digest = _digest(payload)
        raw_ref = self.archive.append(note.source, f"{note.id}#{digest}", {"id": note.id, "type": "note", "data": payload})
        rel = self.store.get_markdown_path("note", note.id) or vault.note_relpath(note)
        vault.write_text(self.config.vault_dir, rel, vault.render_note(note, raw_ref))
        self.store.upsert_note(note, raw_ref, rel, digest)
        return True

    def handle_file(self, f: FileRef) -> bool:
        excerpt = truncate(f.text.strip(), EXCERPT_CHARS) if f.text.strip() else ""
        payload = {"source": f.source, "platform": f.platform, "path": f.path, "name": f.name,
                   "ext": f.ext, "size": f.size, "mtime": f.mtime, "sha256": f.sha256,
                   "summary": f.summary}
        digest = _digest(payload)
        raw_ref = self.archive.append(f.source, f"{f.id}#{digest}", {"id": f.id, "type": "file", "data": payload})
        rel = self.store.get_markdown_path("file", f.id) or vault.file_relpath(f)
        vault.write_text(self.config.vault_dir, rel, vault.render_file(f, raw_ref, excerpt))
        self.store.upsert_file(f, raw_ref, rel, excerpt)
        return True

    # ---------- 运行 ----------
    def run(self, only: list[str] | None = None, skip: list[str] | None = None) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        for name, cls in ADAPTERS.items():
            if only and name not in only:
                continue
            if skip and name in skip:
                continue
            if not self.config.adapter_enabled(name):
                continue
            t0 = time.time()
            adapter = cls(self.config, self.store)
            counts = {"conversations": 0, "notes": 0, "files": 0}
            error = ""
            try:
                for item in adapter.collect():
                    adapter.items += 1
                    if isinstance(item, Conversation):
                        counts["conversations"] += self.handle_conversation(item)
                    elif isinstance(item, Note):
                        counts["notes"] += self.handle_note(item)
                    elif isinstance(item, FileRef):
                        counts["files"] += self.handle_file(item)
            except Exception as e:  # 一个源失败不影响其他源
                error = f"{type(e).__name__}: {e}"
            results.append({
                "adapter": name, **counts, "seconds": round(time.time() - t0, 1),
                "warnings": adapter.warnings, "error": error,
            })
        return results
