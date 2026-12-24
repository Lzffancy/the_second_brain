"""SQLite 存储 + FTS5 全文索引。这是唯一的检索真相源；Markdown 是它的人类可读视图。"""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable, Iterator

from .models import Conversation, FileRef, Note, now_iso

SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    platform TEXT,
    title TEXT,
    started_at TEXT,
    updated_at TEXT,
    url TEXT,
    participants TEXT,
    message_count INTEGER DEFAULT 0,
    raw_ref TEXT,
    markdown_path TEXT,
    hash TEXT,
    ingested_at TEXT
);
CREATE TABLE IF NOT EXISTS messages (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL,
    seq INTEGER,
    role TEXT,
    content TEXT,
    created_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_messages_conv ON messages(conversation_id, seq);
CREATE TABLE IF NOT EXISTS notes (
    id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    platform TEXT,
    title TEXT,
    content TEXT,
    created_at TEXT,
    url TEXT,
    tags TEXT,
    raw_ref TEXT,
    markdown_path TEXT,
    hash TEXT,
    ingested_at TEXT
);
CREATE TABLE IF NOT EXISTS files (
    id TEXT PRIMARY KEY,
    path TEXT UNIQUE,
    name TEXT,
    ext TEXT,
    size INTEGER,
    mtime TEXT,
    sha256 TEXT,
    summary TEXT,
    excerpt TEXT,
    markdown_path TEXT,
    raw_ref TEXT,
    ingested_at TEXT
);
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
    text,
    title,
    entity_type UNINDEXED,
    entity_id UNINDEXED,
    conversation_id UNINDEXED,
    source UNINDEXED,
    created_at UNINDEXED,
    ordinal UNINDEXED,
    tokenize='trigram'
);
CREATE TABLE IF NOT EXISTS ingest_state (
    kind TEXT NOT NULL,
    key TEXT NOT NULL,
    fingerprint TEXT,
    updated_at TEXT,
    PRIMARY KEY (kind, key)
);
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);

-- 以下为标注层（派生视图，可整层重建；不改动上面的既有表）
CREATE TABLE IF NOT EXISTS topics (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT,
    boundary TEXT,
    kind TEXT DEFAULT 'domain',
    version TEXT
);
CREATE TABLE IF NOT EXISTS segments (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL,
    seq_start INTEGER NOT NULL,
    seq_end INTEGER NOT NULL,
    text_hash TEXT,
    rule_noise INTEGER DEFAULT 0,
    rule_note TEXT,
    created_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_segments_conv ON segments(conversation_id, seq_start);
CREATE TABLE IF NOT EXISTS annotations (
    seg_id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL,
    noise INTEGER DEFAULT 0,
    domains TEXT,
    intent TEXT,
    summary TEXT,
    unsure INTEGER DEFAULT 0,
    unsure_reason TEXT,
    candidate_new TEXT,
    model TEXT,
    prompt_ver TEXT,
    created_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_annotations_conv ON annotations(conversation_id);
CREATE TABLE IF NOT EXISTS annotation_evidence (
    seg_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    quote TEXT NOT NULL,
    PRIMARY KEY (seg_id, seq, quote)
);
CREATE TABLE IF NOT EXISTS review_queue (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    ref_id TEXT NOT NULL,
    reason TEXT,
    status TEXT DEFAULT 'open',
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS conclusions (    id TEXT PRIMARY KEY,
    domain_id TEXT NOT NULL,
    claim TEXT NOT NULL,
    theory_ref TEXT NOT NULL,
    kind TEXT,
    confidence TEXT,
    counter_examples TEXT,
    valid_until TEXT,
    status TEXT DEFAULT 'pending',
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS conclusion_evidence (
    conclusion_id TEXT NOT NULL,
    seg_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    quote TEXT NOT NULL,
    polarity TEXT DEFAULT 'support',
    PRIMARY KEY (conclusion_id, seg_id, seq, quote)
);
CREATE TABLE IF NOT EXISTS conv_cards (
    conversation_id TEXT PRIMARY KEY,
    what TEXT NOT NULL,
    topics TEXT,
    insight TEXT,
    quotes TEXT,
    notable INTEGER DEFAULT 0,
    model TEXT,
    created_at TEXT
);
"""

CHUNK_SIZE = 3000


def split_chunks(text: str, size: int = CHUNK_SIZE) -> list[str]:
    """按段落切成不超过 size 的块，保证 FTS 片段命中更精确。"""
    text = (text or "").strip()
    if not text:
        return []
    if len(text) <= size:
        return [text]
    chunks: list[str] = []
    buf = ""
    for para in text.split("\n"):
        while len(para) > size:  # 超长单行硬切
            if buf:
                chunks.append(buf)
                buf = ""
            chunks.append(para[:size])
            para = para[size:]
        if len(buf) + len(para) + 1 > size:
            if buf:
                chunks.append(buf)
            buf = para
        else:
            buf = f"{buf}\n{para}" if buf else para
    if buf:
        chunks.append(buf)
    return [c.strip() for c in chunks if c.strip()]


class Store:
    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path))
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self.init_schema()

    def close(self) -> None:
        self.conn.close()

    def init_schema(self) -> None:
        self.conn.executescript(SCHEMA)
        cols = {r[1] for r in self.conn.execute("PRAGMA table_info(conv_cards)")}
        for col, ddl in (("time_note", "TEXT"), ("time_conf", "TEXT DEFAULT 'unknown'")):
            if col not in cols:
                self.conn.execute(f"ALTER TABLE conv_cards ADD COLUMN {col} {ddl}")
        self.conn.commit()

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        try:
            yield self.conn
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise

    # ---------- 写入 ----------
    def _replace_chunks(self, entity_type: str, entity_id: str, title: str,
                        conversation_id: str, source: str, created_at: str,
                        texts: Iterable[str]) -> None:
        self.conn.execute("DELETE FROM chunks_fts WHERE entity_id = ?", (entity_id,))
        for i, text in enumerate(texts):
            for piece in split_chunks(text):
                self.conn.execute(
                    "INSERT INTO chunks_fts(text, title, entity_type, entity_id, conversation_id, source, created_at, ordinal)"
                    " VALUES (?,?,?,?,?,?,?,?)",
                    (piece, title or "", entity_type, entity_id, conversation_id, source, created_at, i),
                )

    def upsert_conversation(self, conv: Conversation, raw_ref: str, markdown_path: str, digest: str) -> None:
        with self.tx():
            self.conn.execute(
                """INSERT INTO conversations(id, source, platform, title, started_at, updated_at, url,
                       participants, message_count, raw_ref, markdown_path, hash, ingested_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(id) DO UPDATE SET
                       platform=excluded.platform, title=excluded.title, started_at=excluded.started_at,
                       updated_at=excluded.updated_at, url=excluded.url, participants=excluded.participants,
                       message_count=excluded.message_count, raw_ref=excluded.raw_ref,
                       markdown_path=excluded.markdown_path, hash=excluded.hash, ingested_at=excluded.ingested_at""",
                (conv.id, conv.source, conv.platform, conv.title, conv.started_at, conv.updated_at, conv.url,
                 json.dumps(conv.participants, ensure_ascii=False), len(conv.messages), raw_ref,
                 markdown_path, digest, now_iso()),
            )
            self.conn.execute("DELETE FROM messages WHERE conversation_id = ?", (conv.id,))
            for i, m in enumerate(conv.messages):
                self.conn.execute(
                    "INSERT OR REPLACE INTO messages(id, conversation_id, seq, role, content, created_at) VALUES (?,?,?,?,?,?)",
                    (f"{conv.id}#{i}", conv.id, i, m.role, m.content, m.created_at or conv.started_at),
                )
            self._replace_chunks("conversation", conv.id, conv.title, conv.id, conv.source,
                                 conv.started_at, [m.content for m in conv.messages])

    def upsert_note(self, note: Note, raw_ref: str, markdown_path: str, digest: str) -> None:
        with self.tx():
            self.conn.execute(
                """INSERT INTO notes(id, source, platform, title, content, created_at, url, tags, raw_ref, markdown_path, hash, ingested_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(id) DO UPDATE SET
                       platform=excluded.platform, title=excluded.title, content=excluded.content,
                       created_at=excluded.created_at, url=excluded.url, tags=excluded.tags,
                       raw_ref=excluded.raw_ref, markdown_path=excluded.markdown_path, hash=excluded.hash,
                       ingested_at=excluded.ingested_at""",
                (note.id, note.source, note.platform, note.title, note.content, note.created_at, note.url,
                 json.dumps(note.tags, ensure_ascii=False), raw_ref, markdown_path, digest, now_iso()),
            )
            self._replace_chunks("note", note.id, note.title, "", note.source, note.created_at, [note.content])

    def upsert_file(self, f: FileRef, raw_ref: str, markdown_path: str, excerpt: str) -> None:
        with self.tx():
            self.conn.execute(
                """INSERT INTO files(id, path, name, ext, size, mtime, sha256, summary, excerpt, markdown_path, raw_ref, ingested_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(id) DO UPDATE SET
                       path=excluded.path, name=excluded.name, ext=excluded.ext, size=excluded.size,
                       mtime=excluded.mtime, sha256=excluded.sha256, summary=excluded.summary,
                       excerpt=excluded.excerpt, markdown_path=excluded.markdown_path,
                       raw_ref=excluded.raw_ref, ingested_at=excluded.ingested_at""",
                (f.id, f.path, f.name, f.ext, f.size, f.mtime, f.sha256, f.summary, excerpt, markdown_path,
                 raw_ref, now_iso()),
            )
            searchable = f.text if f.text.strip() else f"{f.name} {f.summary}"
            self._replace_chunks("file", f.id, f.name, "", "local_files", f.mtime, [searchable])

    # ---------- 采集状态 ----------
    def state_get(self, kind: str, key: str) -> str | None:
        row = self.conn.execute("SELECT fingerprint FROM ingest_state WHERE kind=? AND key=?", (kind, key)).fetchone()
        return row["fingerprint"] if row else None

    def state_set(self, kind: str, key: str, fingerprint: str) -> None:
        with self.tx():
            self.conn.execute(
                "INSERT INTO ingest_state(kind, key, fingerprint, updated_at) VALUES (?,?,?,?) "
                "ON CONFLICT(kind, key) DO UPDATE SET fingerprint=excluded.fingerprint, updated_at=excluded.updated_at",
                (kind, key, fingerprint, now_iso()),
            )

    # ---------- 删除某个来源的派生数据（raw 归档保留） ----------
    def delete_source(self, source: str) -> dict:
        c = self.conn
        convs = c.execute("SELECT id, markdown_path FROM conversations WHERE source=?", (source,)).fetchall()
        notes = c.execute("SELECT id, markdown_path FROM notes WHERE source=?", (source,)).fetchall()
        files = c.execute("SELECT id, markdown_path FROM files").fetchall() if source == "local_files" else []
        paths = [r["markdown_path"] for r in list(convs) + list(notes) + list(files) if r["markdown_path"]]
        with self.tx():
            c.execute("DELETE FROM chunks_fts WHERE source=?", (source,))
            for r in convs:
                c.execute("DELETE FROM messages WHERE conversation_id=?", (r["id"],))
            c.execute("DELETE FROM conversations WHERE source=?", (source,))
            c.execute("DELETE FROM notes WHERE source=?", (source,))
            if source == "local_files":
                c.execute("DELETE FROM files")
            kind = {"local_files": "local_files", "inbox": "inbox", "wechat": "wechat_db"}.get(source)
            if kind:
                c.execute("DELETE FROM ingest_state WHERE kind=?", (kind,))
            if source.startswith("web."):
                # 网页交接文件：清掉状态让下次 collect 重新入库（upsert 幂等，其他站点不受影响）
                c.execute("DELETE FROM ingest_state WHERE kind='webingest'")
        return {"conversations": len(convs), "notes": len(notes), "files": len(files), "markdown_paths": paths}

    # ---------- 重建索引（不动原数据） ----------
    def rebuild_index(self) -> dict[str, int]:
        with self.tx():
            self.conn.execute("DELETE FROM chunks_fts")
            n = 0
            for row in self.conn.execute("SELECT id, source, title, started_at FROM conversations"):
                texts = [r["content"] for r in self.conn.execute(
                    "SELECT content FROM messages WHERE conversation_id=? ORDER BY seq", (row["id"],))]
                self._replace_chunks("conversation", row["id"], row["title"] or "", row["id"],
                                     row["source"], row["started_at"] or "", texts)
                n += 1
            for row in self.conn.execute("SELECT id, source, title, content, created_at FROM notes"):
                self._replace_chunks("note", row["id"], row["title"] or "", "", row["source"],
                                     row["created_at"] or "", [row["content"] or ""])
                n += 1
            for row in self.conn.execute("SELECT id, name, summary, excerpt, mtime FROM files"):
                text = row["excerpt"] or ""
                if not text.strip():
                    text = f"{row['name']} {row['summary'] or ''}"
                self._replace_chunks("file", row["id"], row["name"] or "", "", "local_files",
                                     row["mtime"] or "", [text])
                n += 1
        return {"entities": n}

    # ---------- 读取 ----------
    def stats(self) -> dict[str, Any]:
        c = self.conn
        by_source = [dict(r) for r in c.execute(
            "SELECT source, COUNT(*) AS n FROM conversations GROUP BY source ORDER BY n DESC")]
        return {
            "conversations": c.execute("SELECT COUNT(*) FROM conversations").fetchone()[0],
            "messages": c.execute("SELECT COUNT(*) FROM messages").fetchone()[0],
            "notes": c.execute("SELECT COUNT(*) FROM notes").fetchone()[0],
            "files": c.execute("SELECT COUNT(*) FROM files").fetchone()[0],
            "chunks": c.execute("SELECT COUNT(*) FROM chunks_fts").fetchone()[0],
            "conversations_by_source": by_source,
        }

    def get_conversation(self, cid: str) -> dict | None:
        row = self.conn.execute("SELECT * FROM conversations WHERE id=?", (cid,)).fetchone()
        return dict(row) if row else None

    def get_conversation_messages(self, cid: str) -> list[dict]:
        rows = self.conn.execute("SELECT * FROM messages WHERE conversation_id=? ORDER BY seq", (cid,))
        return [dict(r) for r in rows]

    _TABLE_BY_TYPE = {"conversation": "conversations", "note": "notes", "file": "files"}

    def get_markdown_path(self, entity_type: str, entity_id: str) -> str | None:
        table = self._TABLE_BY_TYPE[entity_type]
        row = self.conn.execute(f"SELECT markdown_path FROM {table} WHERE id=?", (entity_id,)).fetchone()
        return row["markdown_path"] if row else None
