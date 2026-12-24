"""全量过一遍（阶段 2：确定性派生层）。

输入：data/full_run_20261222/windows.jsonl（阶段 1 产物）
输出：data/full_run_20261222/derived.db（派生、可重建，不入 Git）

做三件事，全部确定性、可回源、不做语义判断：
  1. windows 表：23,002 个窗口的元数据与 topics_hint 建索引
  2. window_refs 表：窗口 -> 消息 ref 的规范化映射（775,661 行）
  3. candidates 表：对全部 614,538 条微信消息 + 1,705 条 AI 消息跑可解释规则，
     抽出「待判定」的原话候选（完整正文、带 ref、带所在窗口），供后续 LLM 语义抽取消费
  4. thread_candidates 表：按 session + date + topics_hint 做确定性主线候选分组

重要：candidates 只是规则召回，不是 Assertion。绝不写 epistemic / adoption_level / 结论。
真相源仍是 data/wechat/wechat.db 与 data/brain.db。
"""
import json, sqlite3, re, collections, time, hashlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'data' / 'full_run_20261222'
WIN = OUT / 'windows.jsonl'
DB = OUT / 'derived.db'
if DB.exists(): DB.unlink()

wx = sqlite3.connect(ROOT / 'data/wechat/wechat.db'); wx.row_factory = sqlite3.Row
br = sqlite3.connect(ROOT / 'data/brain.db'); br.row_factory = sqlite3.Row
db = sqlite3.connect(DB)
db.executescript('''
PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF;
CREATE TABLE windows (
  window_id TEXT PRIMARY KEY, session_id TEXT, source_type TEXT, chat TEXT,
  wxid TEXT, conv_id TEXT, title TEXT, date TEXT, window_index INTEGER,
  n INTEGER, chars INTEGER, start_ref TEXT, end_ref TEXT, start TEXT, end TEXT,
  topics_hint TEXT, text_chars INTEGER
);
CREATE INDEX ix_w_source ON windows(source_type);
CREATE INDEX ix_w_date ON windows(date);
CREATE INDEX ix_w_session ON windows(session_id);
CREATE INDEX ix_w_chat ON windows(chat);
CREATE TABLE window_refs (
  window_id TEXT, ref TEXT, source TEXT, msg_id INTEGER, conv_id TEXT, seq INTEGER,
  PRIMARY KEY(window_id, ref)
) WITHOUT ROWID;
CREATE INDEX ix_wr_ref ON window_refs(ref);
CREATE TABLE candidates (
  id INTEGER PRIMARY KEY AUTOINCREMENT, source TEXT, ref TEXT, session_id TEXT,
  chat TEXT, date TEXT, who TEXT, signal TEXT, assertion_type_hint TEXT,
  text TEXT, window_ids TEXT
);
CREATE INDEX ix_c_source ON candidates(source);
CREATE INDEX ix_c_signal ON candidates(signal);
CREATE INDEX ix_c_date ON candidates(date);
CREATE VIRTUAL TABLE candidate_fts USING fts5(text, signal UNINDEXED, ref UNINDEXED, tokenize='trigram');
CREATE TABLE thread_candidates (
  thread_id TEXT PRIMARY KEY, session_id TEXT, source_type TEXT, chat TEXT,
  date TEXT, topics_hint TEXT, windows TEXT, n_windows INTEGER,
  n_msgs INTEGER, start TEXT, end TEXT
);
CREATE INDEX ix_t_date ON thread_candidates(date);
CREATE INDEX ix_t_session ON thread_candidates(session_id);
''')

# ---------- 规则：只做召回，逐条可解释 ----------
RULES = [
    ('self_stated_marker', 'claim',       r'我(觉得|认为|想|打算|准备|希望|其实|可能|应该|一直|从来|以前|现在|最近|真的|不太|比较|更|还是)'),
    ('preference',        'preference',  r'(我喜欢|我不喜欢|我讨厌|我更倾向|我偏好|我最想|我比较想|我不太想|我受不了|我偏爱)'),
    ('open_loop',         'open_loop',   r'(回头|待会|到时候|下次|过几天|以后再|等.{0,6}再|还没|得去|要去|打算|准备|计划|报名|约了|订了)'),
    ('decision',          'decision',    r'(决定了|就按|不去了|定了|选了|放弃|改成|还是算了吧|我决定)'),
    ('time_anchor',       'event',       r'(20\d{2}年|\d{1,2}月\d{1,2}日|上周|下周|昨天|明天|去年|今年|跨年|元旦|春节|国庆)'),
    ('relation_anchor',   'relation',    r'(领导|导师|同事|同学|表姐|表妹|我妈|我爸|家里人|前同事|师兄|师姐)'),
    ('emotion_state',     'claim',       r'(内耗|焦虑|难受|开心|压力|迷茫|孤独|意义感|失眠|崩溃|情绪|心累|纠结|不甘)'),
    ('question',          'question',    r'[?？]\s*$'),
]
COMPILED = [(n, t, re.compile(p)) for n, t, p in RULES]

def match_signals(text):
    out = []
    for name, typ, rx in COMPILED:
        if rx.search(text): out.append((name, typ))
    return out

t0 = time.time()
# ---------- 1 & 2：窗口与 window_refs ----------
win_meta = {}
ref_windows = collections.defaultdict(list)
n_windows = 0
buf_w = []; buf_r = []
with open(WIN, encoding='utf-8') as f:
    for line in f:
        w = json.loads(line)
        wid = w['window_id']; n_windows += 1
        buf_w.append((wid, w['session_id'], w['source_type'], w.get('chat'), w.get('wxid'),
                      w.get('conv_id'), w.get('title'), w['date'], w['window_index'], w['n'],
                      w['chars'], w['start_ref'], w['end_ref'], w['start'], w['end'],
                      json.dumps(w['topics_hint'], ensure_ascii=False), len(w['text'])))
        win_meta[wid] = w
        if w['source_type'] in ('direct', 'group'):
            refs = [f'wechat:{i}' for i in w['msg_ids']]
            for i in w['msg_ids']:
                r = f'wechat:{i}'
                buf_r.append((wid, r, 'wechat', i, None, None))
                ref_windows[r].append(wid)
        else:
            for s in w['seqs']:
                r = f'brain:{w["conv_id"]}#{s}'
                buf_r.append((wid, r, 'ai_chat', None, w['conv_id'], s))
                ref_windows[r].append(wid)
        if len(buf_r) >= 50000:
            db.executemany('insert or ignore into window_refs values (?,?,?,?,?,?)', buf_r); buf_r.clear()
db.executemany('insert into windows values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)', buf_w)
db.executemany('insert or ignore into window_refs values (?,?,?,?,?,?)', buf_r)
db.commit()
print('windows', n_windows, 'refs', db.execute('select count(*) from window_refs').fetchone()[0],
      f'{time.time()-t0:.0f}s', flush=True)

# ---------- 3：全量候选 ----------
cand_buf = []; fts_buf = []; cand_id = 0
stat = collections.Counter(); by_source = collections.Counter()

def add_cand(source, ref, session_id, chat, date, who, signal, typ, text, windows):
    global cand_id
    cand_id += 1
    wj = json.dumps(windows, ensure_ascii=False)
    cand_buf.append((cand_id, source, ref, session_id, chat, date, who, signal, typ, text, wj))
    fts_buf.append((text, signal, ref))
    stat[signal] += 1; by_source[source] += 1
    if len(cand_buf) >= 20000:
        db.executemany('insert into candidates values (?,?,?,?,?,?,?,?,?,?,?)', cand_buf)
        db.executemany('insert into candidate_fts(text,signal,ref) values (?,?,?)', fts_buf)
        cand_buf.clear(); fts_buf.clear()

# 微信：全表扫描，逐条跑规则（不做抽样）
wx_sid = {}
for ch in wx.execute('select wxid,name,kind from chats'):
    wx_sid[ch['wxid']] = hashlib.md5(ch['wxid'].encode()).hexdigest()[:10]
scanned = 0
for r in wx.execute('select id,wxid,ts,sender_name,kind,text from messages order by id'):
    scanned += 1
    t = (r['text'] or '').strip()
    if not t or r['kind'] not in ('text', 'link', 'app'): continue
    if len(t) > 4000: t_show = t[:4000]   # 仅展示层限长，ref 可回源取全文
    else: t_show = t
    for sig, typ in match_signals(t_show):
        ref = f'wechat:{r["id"]}'
        import datetime as _dt
        d = _dt.datetime.fromtimestamp(r['ts']).strftime('%Y-%m-%d')
        add_cand('wechat', ref, f'wx_{wx_sid.get(r["wxid"],"?")}', None, d, r['sender_name'] or '?',
                 sig, typ, t_show, ref_windows.get(ref, []))
    if scanned % 200000 == 0: print('wx scanned', scanned, f'{time.time()-t0:.0f}s', flush=True)

# AI 对话：所有 user 回合都是「我的思想」候选（self_turn），assistant 只作参考段落不进候选
ai_scanned = 0
for r in br.execute('select conversation_id,seq,role,content,created_at from messages order by conversation_id,seq'):
    ai_scanned += 1
    if r['role'] != 'user': continue
    t = (r['content'] or '').strip()
    if not t: continue
    t_show = t[:4000] if len(t) > 4000 else t
    ref = f'brain:{r["conversation_id"]}#{r["seq"]}'
    c = br.execute('select platform,started_at from conversations where id=?', (r['conversation_id'],)).fetchone()
    d = (c['started_at'] or '')[:10] if c else ''
    sid = 'ai_' + hashlib.md5(r['conversation_id'].encode()).hexdigest()[:10]
    add_cand('ai_chat', ref, sid, c['platform'] if c else None, d, '我',
             'self_turn', 'claim_or_question', t_show, ref_windows.get(ref, []))
    for sig, typ in match_signals(t_show):
        add_cand('ai_chat', ref, sid, c['platform'] if c else None, d, '我',
                 sig, typ, t_show, ref_windows.get(ref, []))
if cand_buf:
    db.executemany('insert into candidates values (?,?,?,?,?,?,?,?,?,?,?)', cand_buf)
    db.executemany('insert into candidate_fts(text,signal,ref) values (?,?,?)', fts_buf)
db.commit()
print('candidates', cand_id, 'wx scanned', scanned, 'ai scanned', ai_scanned, f'{time.time()-t0:.0f}s', flush=True)

# ---------- 4：确定性主线候选（session + date + topics_hint） ----------
groups = collections.defaultdict(list)
for wid, sess, src, chat, wxid, conv, title, date, wi, n, chars, sr, er, st, en, th, tc in buf_w:
    groups[(sess, date, th)].append(wid)
tb = []
for (sess, date, th), wids in groups.items():
    w0 = win_meta[wids[0]]
    key = f'{sess}|{date}|{th}'
    tid = 'tc_' + hashlib.md5(key.encode()).hexdigest()[:14]
    tb.append((tid, sess, w0['source_type'], w0.get('chat'), date, th,
               json.dumps(sorted(wids), ensure_ascii=False), len(wids),
               sum(win_meta[x]['n'] for x in wids),
               min(win_meta[x]['start'] or '' for x in wids),
               max(win_meta[x]['end'] or '' for x in wids)))
db.executemany('insert into thread_candidates values (?,?,?,?,?,?,?,?,?,?,?)', tb)
db.commit()
db.execute('ANALYZE'); db.commit()

summary = dict(built_at=time.strftime('%Y-%m-%dT%H:%M:%S'),
               windows=n_windows,
               window_refs=db.execute('select count(*) from window_refs').fetchone()[0],
               wx_messages_scanned=scanned, ai_messages_scanned=ai_scanned,
               candidates=cand_id, candidates_by_source=dict(by_source),
               candidates_by_signal=dict(stat.most_common()),
               thread_candidates=len(tb),
               db_mb=round(DB.stat().st_size / 1048576, 1),
               notes=['rule-based recall only; candidates are NOT Assertions',
                      'no epistemic / adoption_level / conclusion assigned',
                      'truth sources untouched: data/wechat/wechat.db, data/brain.db, vault/',
                      'derived only; rebuild with pipeline/build_derived_index.py'])
(OUT / 'derived_meta.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
print('DONE', json.dumps(summary, ensure_ascii=False, indent=2), f'{time.time()-t0:.0f}s')
