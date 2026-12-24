"""微信全量检索：FTS5 trigram（微信消息）+ 可选会话/时间/发送者过滤。
用法：
  python -m brain.wxsearch "跨年" -n 5
  python -m brain.wxsearch "领导" --chat 某联系人 --from 2026-08-01 --to 2026-08-31
  python -m brain.wxsearch "出去玩" --json
"""
from __future__ import annotations

import argparse
import datetime
import json
import re
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "data" / "wechat" / "wechat_search.db"


def _snippet(text: str, q: str, width: int = 80) -> str:
    t = re.sub(r"\s+", " ", text or "").strip()
    i = t.find(q)
    if i < 0:
        return t[: width * 2]
    a = max(0, i - width // 2)
    b = min(len(t), i + len(q) + width)
    return ("…" if a else "") + t[a:b] + ("…" if b < len(t) else "")


def _vault_path(chat: str, kind: str, ts: int) -> str:
    # 与 export_wechat_md 对应的目录结构（简单安全化，够用）
    safe = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", chat or "未命名").strip().rstrip(".")[:60] or "未命名"
    sub = "群聊" if kind == "group" else ("私聊" if kind == "direct" else "其他")
    return f"微信/{sub}/{safe}.md"


def search(q: str, n: int = 10, chat: str | None = None, date_from: str | None = None,
           date_to: str | None = None, sender: str | None = None, as_json: bool = False):
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    chat_kinds = {r['name']: r['kind'] for r in con.execute('select name, kind from chats_idx')}
    q = (q or "").strip()
    where = []
    params: list = []
    if chat:
        where.append("chat LIKE ?")
        params.append(f"%{chat}%")
    if sender:
        where.append("sender LIKE ?")
        params.append(f"%{sender}%")
    if date_from:
        ts0 = int(datetime.datetime.strptime(date_from, "%Y-%m-%d").timestamp())
        where.append("CAST(ts AS INTEGER) >= ?")
        params.append(ts0)
    if date_to:
        ts1 = int((datetime.datetime.strptime(date_to, "%Y-%m-%d") + datetime.timedelta(days=1)).timestamp())
        where.append("CAST(ts AS INTEGER) < ?")
        params.append(ts1)
    use_fts = len(q) >= 3
    if use_fts:
        # trigram 短语匹配
        where_sql = " AND ".join(["msg_fts MATCH ?"] + where)
        sql = f"SELECT rowid, text, chat, wxid, kind, ts, sender, role FROM msg_fts WHERE {where_sql} ORDER BY CAST(ts AS INTEGER) DESC LIMIT ?"
        rows = con.execute(sql, [f'"{q}"'] + params + [n]).fetchall()
    else:
        # 短词用 wechat.db 的 LIKE 兜底（保持结果与 FTS 相同结构）
        where2 = ["text LIKE ?"] + where
        sql = f"SELECT rowid, text, chat, wxid, kind, ts, sender, role FROM msg_fts WHERE {(' AND '.join(where2))} ORDER BY CAST(ts AS INTEGER) DESC LIMIT ?"
        rows = con.execute(sql, [f"%{q}%"] + params + [n]).fetchall()
    out = []
    for r in rows:
        ts = int(r["ts"] or 0)
        out.append({
            "date": datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M") if ts else "",
            "chat": r["chat"], "sender": r["sender"], "role": r["role"],
            "text": _snippet(r["text"], q), "vault": _vault_path(r["chat"], chat_kinds.get(r["chat"], "direct"), ts),
            "rowid": r["rowid"],
        })
    con.close()
    if as_json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        print(f"query={q!r} hits={len(out)} (showing {len(out)})")
        for i, x in enumerate(out, 1):
            who = "我" if x["role"] == "me" else x["sender"]
            print(f"{i}. {x['date']} | {x['chat']} | {who}: {x['text']}")
            print(f"   -> {x['vault']}")
    return out


def main():
    ap = argparse.ArgumentParser(description="微信全量检索（FTS5 trigram）")
    ap.add_argument("query")
    ap.add_argument("-n", type=int, default=10)
    ap.add_argument("--chat", help="会话名过滤（包含匹配）")
    ap.add_argument("--from", dest="date_from", help="YYYY-MM-DD")
    ap.add_argument("--to", dest="date_to", help="YYYY-MM-DD")
    ap.add_argument("--sender", help="发送者过滤")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    search(a.query, a.n, a.chat, a.date_from, a.date_to, a.sender, a.json)


if __name__ == "__main__":
    main()
