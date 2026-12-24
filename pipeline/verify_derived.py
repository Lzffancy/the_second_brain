"""阶段 2 派生层验证：与阶段 1 对账 + 候选原话回源抽检。

检查项：
  1. derived.windows / window_refs 与 verify.json 一致
  2. 每条 candidate.ref 都能在 window_refs 找到（可回溯到窗口）
  3. 每条 candidate.text 能在真相源原文里找到（前缀匹配，允许 4000 字展示上限）
  4. thread_candidates.windows 全部指向存在的窗口
  5. FTS 条数与 candidates 一致
输出 data/full_run_20261222/verify_derived.json；失败退出码 1。
"""
import json, sqlite3, collections, random, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'data' / 'full_run_20261222'
d = sqlite3.connect(OUT / 'derived.db')
wx = sqlite3.connect(ROOT / 'data/wechat/wechat.db')
br = sqlite3.connect(ROOT / 'data/brain.db')
v = json.loads((OUT / 'verify.json').read_text(encoding='utf-8'))

n_win = d.execute('select count(*) from windows').fetchone()[0]
n_refs = d.execute('select count(*) from window_refs').fetchone()[0]
n_cand = d.execute('select count(*) from candidates').fetchone()[0]
n_fts = d.execute('select count(*) from candidate_fts').fetchone()[0]
n_th = d.execute('select count(*) from thread_candidates').fetchone()[0]

orphan_cand = d.execute('''select count(*) from candidates c
    where not exists (select 1 from window_refs r where r.ref = c.ref)''').fetchone()[0]

# 主线候选窗口引用完整性
bad_th = 0
for (wj,) in d.execute('select windows from thread_candidates'):
    ids = json.loads(wj)
    q = 'select count(*) from windows where window_id in (%s)' % ','.join('?' * len(ids))
    if d.execute(q, ids).fetchone()[0] != len(ids): bad_th += 1

# 候选原话回源抽检：分层抽样，每种 signal 抽 3 条 + 随机 30 条
random.seed(42)
sigs = [r[0] for r in d.execute('select distinct signal from candidates')]
picks = []
for s in sigs:
    picks += [r[0] for r in d.execute('select id from candidates where signal=? order by id limit 3', (s,))]
picks += [r[0] for r in d.execute('select id from candidates order by random() limit 30')]
picks = list(dict.fromkeys(picks))

checked = 0; mismatch = []
for cid in picks:
    r = d.execute('select source, ref, text from candidates where id=?', (cid,)).fetchone()
    src, ref, text = r
    if src == 'wechat':
        mid = int(ref.split(':')[1])
        orig = wx.execute('select text from messages where id=?', (mid,)).fetchone()
        orig = (orig[0] or '').strip() if orig else None
    else:
        conv, seq = ref[6:].rsplit('#', 1)
        orig = br.execute('select content from messages where conversation_id=? and seq=?', (conv, int(seq))).fetchone()
        orig = (orig[0] or '').strip() if orig else None
    checked += 1
    if orig is None or not (orig.startswith(text) or text == orig[:4000]):
        mismatch.append(dict(id=cid, ref=ref, text=text[:120], orig=(orig or '')[:120]))

report = dict(
    windows=n_win, expected_windows=v['windows'],
    window_refs=n_refs, expected_window_refs=v['msg_slots'],
    candidates=n_cand, fts_rows=n_fts, thread_candidates=n_th,
    candidate_orphan_refs=orphan_cand,
    thread_bad_window_refs=bad_th,
    quote_check_sample=checked, quote_check_mismatch=mismatch,
    signals=dict(d.execute('select signal, count(*) from candidates group by signal order by count(*) desc').fetchall()),
)
report['pass'] = (n_win == v['windows'] and n_refs == v['msg_slots'] and n_cand == n_fts
                  and orphan_cand == 0 and bad_th == 0 and not mismatch)
(OUT / 'verify_derived.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
print(json.dumps(report, ensure_ascii=False, indent=2))
sys.exit(0 if report['pass'] else 1)
