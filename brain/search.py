"""检索：FTS5 trigram 全文 + 短词 LIKE 兜底；结果按实体去重并补全上下文。"""
from __future__ import annotations

from typing import Any

from .db import Store
from .models import now_iso

SEARCH_COLS = ("entity_type, entity_id, conversation_id, title, source, created_at, "
               "snippet(chunks_fts, 0, '【', '】', '…', 24) AS snip")


def _like_snippet(text: str, needle: str, width: int = 30) -> str:
    i = text.lower().find(needle.lower())
    if i < 0:
        return text[:60]
    a = max(0, i - width)
    b = min(len(text), i + len(needle) + width)
    return ("…" if a else "") + text[a:i] + "【" + text[i:i + len(needle)] + "】" + text[i + len(needle):b] + ("…" if b < len(text) else "")


def _fts_query(q: str) -> str:
    # 双引号短语查询，转义内部引号
    return '"' + q.replace('"', '""') + '"'


def search(store: Store, query: str, limit: int = 10, entity_type: str = "",
           source: str = "") -> list[dict[str, Any]]:
    q = (query or "").strip()
    if not q:
        return []
    filters = ""
    args: list[Any] = []
    if entity_type:
        filters += " AND entity_type = ?"
        args.append(entity_type)
    if source:
        filters += " AND source = ?"
        args.append(source)

    if len(q) >= 3:
        sql = (f"SELECT {SEARCH_COLS} FROM chunks_fts WHERE chunks_fts MATCH ?{filters} "
               "ORDER BY rank LIMIT 400")
        rows = store.conn.execute(sql, [_fts_query(q), *args]).fetchall()
    else:
        like = f"%{q}%"
        sql = (f"SELECT {SEARCH_COLS} FROM chunks_fts WHERE (text LIKE ? OR title LIKE ?){filters} "
               "LIMIT 400")
        rows = store.conn.execute(sql, [like, like, *args]).fetchall()

    # 同一对话/笔记/文件只保留最相关的一条
    seen: set[str] = set()
    picked: list[dict[str, Any]] = []
    for r in rows:
        key = r["conversation_id"] or r["entity_id"]
        if key in seen:
            continue
        seen.add(key)
        item = {
            "type": r["entity_type"], "id": r["entity_id"], "dedupe_key": key,
            "title": r["title"] or "", "source": r["source"], "date": r["created_at"] or "",
            "snippet": r["snip"] if len(q) >= 3 else _like_snippet(r["snip"] or "", q),
        }
        _enrich(store, item)
        picked.append(item)
        if len(picked) >= limit:
            break
    return picked


def _enrich(store: Store, item: dict[str, Any]) -> None:
    t, eid = item["type"], item["id"]
    if t == "conversation":
        row = store.conn.execute(
            "SELECT title, platform, source, started_at, url, markdown_path, message_count FROM conversations WHERE id=?",
            (eid,)).fetchone()
        if row:
            item.update(title=row["title"], platform=row["platform"], date=row["started_at"] or item["date"],
                        url=row["url"] or "", markdown=row["markdown_path"] or "",
                        meta=f"{row['message_count']} 条消息")
    elif t == "note":
        row = store.conn.execute(
            "SELECT title, platform, created_at, url, markdown_path FROM notes WHERE id=?", (eid,)).fetchone()
        if row:
            item.update(title=row["title"], platform=row["platform"], date=row["created_at"] or item["date"],
                        url=row["url"] or "", markdown=row["markdown_path"] or "", meta="笔记")
    elif t == "file":
        row = store.conn.execute(
            "SELECT name, path, summary, markdown_path, size, mtime FROM files WHERE id=?", (eid,)).fetchone()
        if row:
            item.update(title=row["name"], platform="本地文件", path=row["path"],
                        markdown=row["markdown_path"] or "", summary=row["summary"] or "",
                        date=row["mtime"] or item["date"], meta="文件")


def export_context(store: Store, query: str, limit: int = 12) -> str:
    """把某个主题的命中片段拼成一段可直接喂给 AI 的 Markdown 上下文。"""
    hits = search(store, query, limit=limit)
    lines = [
        f"# 个人知识库上下文：{query}", "",
        f"> 导出时间：{now_iso()}　命中：{len(hits)} 条　查询：`{query}`", "",
    ]
    for i, h in enumerate(hits, 1):
        lines.append(f"## {i}. {h.get('title') or '(无标题)'}")
        meta = [f"类型：{h['type']}", f"来源：{h.get('platform') or h['source']}"]
        if h.get("date"):
            meta.append(f"时间：{h['date']}")
        if h.get("url"):
            meta.append(f"链接：{h['url']}")
        if h.get("path"):
            meta.append(f"位置：{h['path']}")
        if h.get("markdown"):
            meta.append(f"笔记：{h['markdown']}")
        lines.append("- " + "　".join(meta))
        if h.get("summary"):
            lines.append(f"- 摘要：{h['summary']}")
        lines.append("")
        lines.append(h.get("snippet", "").strip())
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"
