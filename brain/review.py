"""定期回顾：把最近 N 天入库的对话/笔记/文件汇总成一份可读报告，用来捞回没沉淀的想法。"""
from __future__ import annotations

from datetime import datetime, timedelta

from .db import Store
from .textutil import truncate


def build_review(store: Store, days: int = 7) -> tuple[str, str]:
    """返回 (文件名, 报告内容)。"""
    now = datetime.now().astimezone()
    since = (now - timedelta(days=days)).isoformat(timespec="seconds")
    c = store.conn

    convs = c.execute(
        """SELECT c.id, c.title, c.source, c.platform, c.started_at, c.message_count, c.markdown_path
           FROM conversations c
           WHERE (c.started_at >= ? OR c.ingested_at >= ?)
           ORDER BY COALESCE(NULLIF(c.started_at,''), c.ingested_at) DESC LIMIT 200""",
        (since, since)).fetchall()
    notes = c.execute(
        """SELECT id, title, source, created_at, markdown_path FROM notes
           WHERE created_at >= ? OR ingested_at >= ? ORDER BY created_at DESC LIMIT 100""",
        (since, since)).fetchall()
    files = c.execute(
        """SELECT name, path, summary, mtime FROM files WHERE ingested_at >= ? ORDER BY mtime DESC LIMIT 50""",
        (since,)).fetchall()

    lines = [f"# 知识回顾（近 {days} 天）", "", f"> 生成时间：{now.isoformat(timespec='seconds')}　起始：{since}", ""]
    lines.append(f"- AI 对话：{len(convs)} 条　笔记：{len(notes)} 条　新入库文件：{len(files)} 个")
    lines.append("")

    if convs:
        lines += ["## 本期对话（按来源）", ""]
        by_source: dict[str, list] = {}
        for r in convs:
            by_source.setdefault(r["platform"] or r["source"], []).append(r)
        for platform, rows in by_source.items():
            lines.append(f"### {platform}（{len(rows)}）")
            lines.append("")
            for r in rows:
                first = c.execute(
                    "SELECT content FROM messages WHERE conversation_id=? AND role='user' ORDER BY seq LIMIT 1",
                    (r["id"],)).fetchone()
                hint = truncate((first["content"] if first else "").replace("\n", " "), 70)
                date = (r["started_at"] or "")[:10]
                md = f"　[[{r['markdown_path']}]]" if r["markdown_path"] else ""
                lines.append(f"- **{r['title'] or '(无标题)'}**（{date}，{r['message_count']} 条）：{hint}{md}")
            lines.append("")

    if notes:
        lines += ["## 本期笔记", ""]
        for r in notes:
            lines.append(f"- **{r['title'] or '(无标题)'}**（{(r['created_at'] or '')[:10]}）{r['markdown_path'] or ''}")
        lines.append("")

    if files:
        lines += ["## 新入库文件", ""]
        for r in files:
            lines.append(f"- `{r['path']}` — {truncate(r['summary'] or '', 60)}")
        lines.append("")

    if not (convs or notes or files):
        lines.append("本期没有新入库的内容。")

    lines += ["", "---", "", "检索：`python run.py search \"关键词\"`　导出上下文：`python run.py export \"关键词\"`", ""]
    fname = f"review-{now.strftime('%Y-%m-%d')}.md"
    return fname, "\n".join(lines)
