#!/usr/bin/env python
"""生成 eligible 窗口清单：至少含一条用户自己发的、非纯占位符的文本消息。

没有自我文本的窗口不可能产出 speaker=self 的 Assertion，因此不调用模型。
这不是抽样，是本体规则下的确定性过滤；清单之外仍保留在 windows.jsonl 里。
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WINDOWS = ROOT / "data" / "full_run_20261222" / "windows.jsonl"
WECHAT = ROOT / "data" / "wechat" / "wechat.db"
PLACEHOLDER = re.compile(r"\[[^\]]{1,20}\]")


def meaningful(text: str) -> bool:
    return bool(re.search(r"[\w\u4e00-\u9fff]", PLACEHOLDER.sub("", text or "").strip()))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "data" / "ontology" / "eligible_ids.txt"))
    args = ap.parse_args()
    con = sqlite3.connect(WECHAT.resolve().as_uri() + "?mode=ro", uri=True)
    self_rows = {int(r[0]): r[1] or "" for r in con.execute(
        "SELECT id, text FROM messages WHERE sender_name='我'")}
    con.close()
    ids: list[str] = []
    stat: Counter[str] = Counter()
    with WINDOWS.open(encoding="utf-8") as fh:
        for line in fh:
            w = json.loads(line)
            st = w.get("source_type", "")
            if st == "ai_chat":
                # 404 个 AI 窗口都含用户消息（建立窗口时已验证）；让语义模型用 prompt 决定是否值得抽
                ok = True
            else:
                ok = any(meaningful(self_rows.get(int(mid), "")) for mid in w.get("msg_ids", []))
            if ok:
                ids.append(w["window_id"])
                stat[st] += 1
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(ids) + "\n", encoding="utf-8")
    print(f"eligible {len(ids)}：{dict(stat)} -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
