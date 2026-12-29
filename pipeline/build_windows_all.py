"""全量过一遍（阶段 1：滑窗）：对全部微信 1,144 会话 + 299 AI 对话按 1A2A 规则生成全部窗口。
输出（派生、可重建，不入 Git）：data/full_run_20261222/windows.jsonl + meta.json + 汇总 md。
不调用 LLM；只做确定性切窗与基础线索，后续抽取阶段再消费这些窗口。
"""
import argparse, hashlib, json, sqlite3, time, datetime, re, collections, bisect
from pathlib import Path

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[1],
                    help='Directory containing data/brain.db and data/wechat/wechat.db')
parser.add_argument('--utc', action='store_true', help='Use UTC for WeChat dates and timestamps')
args = parser.parse_args()
ROOT = args.root.resolve()


def open_source(path):
    con = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)
    con.row_factory = sqlite3.Row
    return con


WX = open_source(ROOT / 'data/wechat/wechat.db')
BR = open_source(ROOT / 'data/brain.db')
OUT = ROOT / 'data' / 'full_run_20261222'; OUT.mkdir(parents=True, exist_ok=True)
WIN = OUT / 'windows.jsonl'

DOM = {
    'work': r'领导|同事|加班|绩效|调薪|裁员|简历|面试|需求|项目|上线|工资|年终|离职|汇报|晋升|工作',
    'study': r'论文|导师|开题|文献|答辩|MEM|课程|考试|复习|作业|管理学|考研|上课|华工管院|华南理工',
    'sport': r'羽毛球|打球|球馆|抢场|双打|单打|跑步|马拉松|越野|拉练|徒步|爬山|配速|半马|全马|沙赛',
    'family': r'妈|爸|家里|回家|衡阳|过年|红包|亲戚|外公|外婆|叔叔|爷爷|奶奶',
    'romance': r'宝宝|宝|想你|喜欢你|爱你|晚安|约会|见你|女朋友|男朋友|相亲|对象|结婚|分手|断联',
    'finance': r'基金|股票|A股|美股|收益|持仓|行情|黄金|理财|定投|亏损',
    'ai': r'大模型|模型|agent|prompt|token|api|代码|开发|算法|AI|LLM|智能体|上下文|微调|skill|workflow',
    'emotion': r'内耗|焦虑|情绪|难过|开心|难受|压力|迷茫|孤独|意义|自我|心理|累|失眠',
    'health': r'体检|手术|近视|晶体|飞秒|发烧|感冒|咳嗽|献血|医院|健身|体重',
    'travel': r'旅游|旅行|出去玩|出去逛逛|跨年|元旦|春节|机票|酒店|高铁|自驾|看雪|下雪|签证',
}
RX = {k: re.compile(v, re.I) for k, v in DOM.items()}

def source_time(ts):
    return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc if args.utc else None)


def fmt(ts):
    return source_time(ts).astimezone(datetime.timezone.utc if args.utc else None).isoformat(timespec='seconds')

def hints(text):
    c = {}
    for k, rx in RX.items():
        m = len(rx.findall(text or ''))
        if m: c[k] = m
    return [k for k, _ in sorted(c.items(), key=lambda x: -x[1])[:3]]

def make_windows(msgs, source_type):
    """msgs: list of dict(id/ref, ts, time, who, text, role)."""
    if source_type == 'wechat_direct':
        win_msgs, stride, max_chars = 350, 315, 6000
    elif source_type == 'wechat_group':
        win_msgs, stride, max_chars = 100, 60, 2500
    else:  # ai handled separately
        win_msgs, stride, max_chars = 10, 8, 8000
    out = []
    i = 0
    n = len(msgs)
    while i < n:
        chunk = []; chars = 0; j = i
        while j < n and len(chunk) < win_msgs:
            ln = len(msgs[j]['text'])
            if chunk and chars + ln > max_chars:
                break
            chunk.append(msgs[j]); chars += ln; j += 1
        if not chunk: break
        out.append((chunk, chars, i, j))
        if j >= n: break
        # 若窗本身比步长还短（字数先到上限），直接跳到 j，避免跳过中间消息
        i = i + stride if (j - i) > stride else j
    return out

t0 = time.time()
total_msgs = 0
sessions = 0
counts = collections.Counter()
win_count = 0
with open(WIN, 'w', encoding='utf-8') as fo:
    # ---------- WeChat: 按会话逐日 ----------
    chats = WX.execute("select wxid,name,kind,msg_count from chats order by msg_count desc").fetchall()
    for ch in chats:
        wxid, name, kind = ch['wxid'], ch['name'], ch['kind']
        rows = WX.execute("select id,ts,sender_name,kind,text from messages where wxid=? order by ts,id", (wxid,)).fetchall()
        if not rows: continue
        sessions += 1
        days = {}
        for r in rows:
            d = source_time(r['ts']).strftime('%Y-%m-%d')
            days.setdefault(d, []).append(r)
        sid = hashlib.md5(wxid.encode()).hexdigest()[:10]
        for day, rs in days.items():
            ms = []
            for r in rs:
                k = r['kind']; t = (r['text'] or '').strip()
                if k not in ('text', 'link', 'app'): t = f'[{k}]'
                ms.append(dict(ref=f'wechat:{r["id"]}', id=r['id'], ts=r['ts'], time=fmt(r['ts']),
                               who='我' if r['sender_name'] == '我' else (r['sender_name'] or '?'), text=t))
            wins = make_windows(ms, 'wechat_direct' if kind == 'direct' else 'wechat_group')
            for wi, (chunk, chars, a, b) in enumerate(wins, 1):
                wid = f'wx_{sid}_{day.replace("-","")}_{wi}'
                text = '\n'.join(f'[{m["id"]}] {m["time"][11:16]} {m["who"]}: {m["text"]}' for m in chunk)
                rec = dict(window_id=wid, session_id=f'wx_{sid}', source_type=kind, chat=name, wxid=wxid, date=day,
                           window_index=wi, n=len(chunk), chars=chars, start_ref=chunk[0]['ref'], end_ref=chunk[-1]['ref'],
                           msg_ids=[m['id'] for m in chunk],
                           start=chunk[0]['time'], end=chunk[-1]['time'], topics_hint=hints(text), text=text)
                fo.write(json.dumps(rec, ensure_ascii=False) + '\n')
                win_count += 1; counts[kind] += 1; total_msgs += len(chunk)
        if sessions % 200 == 0:
            print('wx sessions', sessions, 'windows', win_count, f'{time.time()-t0:.0f}s', flush=True)
    # ---------- AI 对话 ----------
    convs = BR.execute("select id,platform,title,started_at,source from conversations order by started_at").fetchall()
    for conv in convs:
        sessions += 1
        rows = BR.execute("select seq,role,content,created_at from messages where conversation_id=? order by seq", (conv['id'],)).fetchall()
        if not rows: continue
        # 按用户回合（一条 user + 其后 assistant）组成 block；整段若 <=10 user turns 且 <=8k 字则一窗
        blocks = []
        cur = []
        for r in rows:
            if r['role'] == 'user' and cur:
                blocks.append(cur); cur = []
            cur.append(r)
        if cur: blocks.append(cur)
        ms = []
        for r in rows:
            t = (r['content'] or '').strip()
            ms.append(dict(ref=f'brain:{conv["id"]}#{r["seq"]}', seq=r['seq'], time=conv['started_at'],
                           who=r['role'], text=t))
        # 按 block 滑窗：最多 10 个 block / 8000 字，重叠 2 个 block。
        # 下一窗起点必须 <= 上一窗终点，保证行区间连续覆盖，字数截断不会造成跳行。
        ranges = []
        idx = 0
        for blk in blocks:
            ranges.append((idx, idx + len(blk))); idx += len(blk)
        starts = [r[0] for r in ranges]
        windows = []
        if len(blocks) <= 10 and sum(len(m['text']) for m in ms) <= 8000:
            windows = [(0, len(rows))]
        else:
            a = 0
            while a < len(rows):
                bi = bisect.bisect_right(starts, a) - 1
                j = min(len(ranges), bi + 10)
                b_end = ranges[j - 1][1]
                chars = 0; k = a
                while k < b_end:
                    l = len(ms[k]['text'])
                    if k > a and chars + l > 8000: break
                    chars += l; k += 1
                windows.append((a, k))
                if k >= len(rows): break
                bk = bisect.bisect_right(starts, k - 1) - 1
                ni = max(bi + 1, bk - 2)
                a_next = ranges[ni][0] if ni < len(ranges) else k
                if a_next > k:  # 单 block 内被字数上限截断：退化为行级重叠，仍不跳行
                    a_next = max(a + 1, k - max(1, (k - a) // 4))
                a = a_next
        sid = hashlib.md5(conv['id'].encode()).hexdigest()[:10]
        for wi, (a, b) in enumerate(windows, 1):
            chunk = ms[a:b]
            if not chunk: continue
            # 整段正文入窗，不截断、不摘要；超长单条消息自身独占一个窗口
            text = '\n'.join(f'[{m["ref"].split("#")[-1]}] {m["who"]}: {m["text"]}' for m in chunk)
            wid = f'ai_{sid}_w{wi}'
            rec = dict(window_id=wid, session_id=f'ai_{sid}', source_type='ai_chat', chat=conv['platform'], conv_id=conv['id'],
                       title=conv['title'], date=(conv['started_at'] or '')[:10], window_index=wi, n=len(chunk),
                       chars=sum(len(m['text']) for m in chunk), start_ref=chunk[0]['ref'], end_ref=chunk[-1]['ref'],
                       seqs=[m['seq'] for m in chunk],
                       start=conv['started_at'], end=conv['started_at'], topics_hint=hints(text), text=text)
            fo.write(json.dumps(rec, ensure_ascii=False) + '\n')
            win_count += 1; counts['ai_chat'] += 1; total_msgs += len(chunk)

meta = dict(built_at=time.strftime('%Y-%m-%dT%H:%M:%S'), sessions=sessions, windows=win_count, counts=counts,
            msg_slot_total=total_msgs, rules={
                'wechat_direct': 'same-day big window; 6000 chars / 350 msgs; stride 315 (10% overlap)',
                'wechat_group': '100 msgs / 2500 chars; stride 60 (40% overlap)',
                'ai_chat': '<=10 user turns & <=8000 chars single window; else 10-turn blocks overlap 2 turns, 8000 char cap; next start <= prev end (no gap)'},
            notes=['stage 1 only: deterministic windowing + topic keyword hints; no LLM TopicThread/Assertion extraction yet',
                   'full verbatim text in every window (no 1500-char truncation); truth source remains wechat.db / brain.db via ref',
                   'verify with pipeline/verify_windows.py'])
(OUT / 'meta.json').write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding='utf-8')
print('DONE', meta, f'{time.time()-t0:.0f}s')
