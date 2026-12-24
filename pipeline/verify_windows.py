"""全量窗口覆盖验证：把 windows.jsonl 里出现的每条消息 ref 与真相源逐条对账。

真相源：
  微信 -> data/wechat/wechat.db  messages.id           （含非文本占位消息）
  AI   -> data/brain.db         messages(conversation_id, seq)

对账依据是窗口自带的 msg_ids / seqs 字段（精确），不从 text 反推：
聊天正文里可能出现 [666] 等文本，且 wechat messages.id 是入库顺序、按时间排序后不保证递增。

输出 data/full_run_20261222/verify.json；有缺口时退出码 1。
"""
import json, sqlite3, collections, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'data' / 'full_run_20261222'
WIN = OUT / 'windows.jsonl'

wx = sqlite3.connect(ROOT / 'data/wechat/wechat.db')
br = sqlite3.connect(ROOT / 'data/brain.db')
wx_ids = {r[0] for r in wx.execute('select id from messages')}
ai_keys = {(r[0], r[1]) for r in br.execute('select conversation_id, seq from messages')}
ai_role = {(r[0], r[1]): r[2] for r in br.execute('select conversation_id, seq, role from messages')}

seen_wx = set(); seen_ai = set(); dup_wx = 0; dup_ai = 0
counts = collections.Counter(); n_mismatch = []; win_ids = set(); dup_win = []
bad_ref = []; missing_ref_field = []
max_chars = 0; total_text_chars = 0; total_slots = 0

with open(WIN, encoding='utf-8') as f:
    for line in f:
        w = json.loads(line)
        if w['window_id'] in win_ids: dup_win.append(w['window_id'])
        win_ids.add(w['window_id'])
        counts[w['source_type']] += 1
        max_chars = max(max_chars, len(w['text']))
        total_text_chars += len(w['text'])
        if w['source_type'] in ('direct', 'group'):
            ids = w.get('msg_ids')
            if ids is None:
                missing_ref_field.append(w['window_id']); continue
            total_slots += len(ids)
            if len(ids) != w['n']: n_mismatch.append((w['window_id'], len(ids), w['n']))
            for num in ids:
                if num not in wx_ids: bad_ref.append((w['window_id'], num))
                if num in seen_wx: dup_wx += 1
                seen_wx.add(num)
        elif w['source_type'] == 'ai_chat':
            seqs = w.get('seqs')
            if seqs is None:
                missing_ref_field.append(w['window_id']); continue
            total_slots += len(seqs)
            if len(seqs) != w['n']: n_mismatch.append((w['window_id'], len(seqs), w['n']))
            for seq in seqs:
                k = (w['conv_id'], seq)
                if k not in ai_keys: bad_ref.append((w['window_id'], seq))
                if k in seen_ai: dup_ai += 1
                seen_ai.add(k)

missing_wx = wx_ids - seen_wx
extra_wx = seen_wx - wx_ids
missing_ai = ai_keys - seen_ai
extra_ai = seen_ai - ai_keys

report = dict(
    windows=sum(counts.values()), counts=dict(counts),
    file_mb=round(WIN.stat().st_size / 1048576, 1),
    max_window_text_chars=max_chars, total_window_text_chars=total_text_chars,
    msg_slots=total_slots,
    duplicate_window_ids=dup_win[:10],
    n_mismatch=n_mismatch[:10], n_mismatch_total=len(n_mismatch),
    bad_ref=bad_ref[:10], bad_ref_total=len(bad_ref),
    missing_ref_field=missing_ref_field[:10], missing_ref_field_total=len(missing_ref_field),
    wechat=dict(source_total=len(wx_ids), covered=len(seen_wx & wx_ids),
                missing=len(missing_wx), extra=len(extra_wx),
                overlap_slots=dup_wx, missing_sample=sorted(missing_wx)[:10]),
    ai=dict(source_total=len(ai_keys), covered=len(seen_ai & ai_keys),
            missing=len(missing_ai), extra=len(extra_ai),
            overlap_slots=dup_ai,
            missing_roles=dict(collections.Counter(ai_role.get(k, '?') for k in missing_ai)),
            missing_by_conv=collections.Counter(k[0] for k in missing_ai).most_common(10),
            missing_sample=sorted(missing_ai, key=lambda x: (x[0], x[1]))[:10]),
)
report['pass'] = (report['wechat']['missing'] == 0 and report['ai']['missing'] == 0
                  and not dup_win and not n_mismatch and not bad_ref
                  and not extra_wx and not extra_ai and not missing_ref_field)
(OUT / 'verify.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
print(json.dumps(report, ensure_ascii=False, indent=2))
sys.exit(0 if report['pass'] else 1)
