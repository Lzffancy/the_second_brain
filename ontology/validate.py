"""校验 data/ontology/examples/*.md（本体 v0.1 定稿：TopicThread + 时间版本 + 采纳分级）：
必填字段/枚举、spans、断言必须有证据、quote 回源 wechat.db/brain.db、user: 确认记录、
AI 对话不出现 AI 作为 Person、assistant 只能 ReferencePassage、implicit_adopted 必须有信号与 informed_by。
"""
from __future__ import annotations
import argparse, datetime, json, re, sqlite3, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = json.loads((ROOT / "ontology" / "v0.1.json").read_text(encoding="utf-8"))
EX_DIR = ROOT / "data" / "ontology" / "examples"
ENUM = SCHEMA["enums"]
ATYPES = set(SCHEMA["assertion_types"])
AI_NAMES = {"assistant", "ai", "model", "deepseek", "gemini", "chatgpt", "workbuddy"}


def norm(s): return re.sub(r"\s+", " ", s or "").strip()

def is_iso(s):
    if not isinstance(s, str) or not s: return False
    try:
        datetime.datetime.fromisoformat(s.replace("Z", "+00:00")); return True
    except Exception:
        return False

def is_date(s):
    if not isinstance(s, str) or not s: return False
    try:
        datetime.date.fromisoformat(s[:10]); return len(s) == 10 or is_iso(s)
    except Exception:
        return False

def read_md(path):
    lines = path.read_text(encoding="utf-8").splitlines()
    if not lines or lines[0].strip() != "---":
        raise ValueError("缺少 frontmatter 起始 ---")
    try:
        end = next(i for i in range(1, len(lines)) if lines[i].strip() == "---")
    except StopIteration:
        raise ValueError("frontmatter 未闭合 ---")
    fm = {}
    for ln in lines[1:end]:
        if not ln.strip() or ln.lstrip().startswith("#"): continue
        if ":" not in ln: raise ValueError(f"frontmatter 行无法解析: {ln[:50]}")
        k, v = ln.split(":", 1)
        try: fm[k.strip()] = json.loads(v.strip())
        except Exception: raise ValueError(f"frontmatter 值需 JSON 兼容（字符串请加引号）: {k.strip()}")
    m = re.search(r"```json\s*\n(.*?)\n```", "\n".join(lines[end:]), re.S)
    if not m: raise ValueError("找不到 ```json 机器数据块")
    return fm, json.loads(m.group(1))

def db_lookup(ref, *, source_root=None):
    root = source_root or ROOT
    if ref.startswith("wechat:"):
        mid = ref.split(":", 1)[1]
        con = sqlite3.connect((root / "data/wechat/wechat.db").resolve().as_uri() + "?mode=ro", uri=True)
        r = con.execute("SELECT text FROM messages WHERE id=?", (mid,)).fetchone(); con.close()
        return (r[0] if r else None), "human"
    if ref.startswith("brain:"):
        rest = ref.split(":", 1)[1]
        if "#" not in rest: return None, "bad"
        cid, seq = rest.rsplit("#", 1)
        con = sqlite3.connect((root / "data/brain.db").resolve().as_uri() + "?mode=ro", uri=True)
        r = con.execute("SELECT role, content FROM messages WHERE conversation_id=? AND seq=?", (cid, int(seq))).fetchone(); con.close()
        if not r: return None, "bad"
        return r[1], r[0]
    return None, "bad"

def check_ref_exists(ref, *, source_root=None):
    if ref.startswith("user:"): return bool(re.match(r"^user:\d{4}-\d{2}-\d{2}T", ref))
    txt, meta = db_lookup(ref, source_root=source_root)
    return txt is not None

def validate_file(path, seen_ep, seen_asrt, seen_ev, *, source_root=None):
    issues = []
    try: fm, data = read_md(path)
    except Exception as e: return [f"解析失败: {e}"]
    req = ["schema_version","id","type","thread_kind","source_type","session_id","source_name","spans","time_confidence",
           "participants","topics","assertion_ids","evidence_ids","confidence"]
    for k in req:
        if k not in fm: issues.append(f"frontmatter 缺字段 {k}")
    if fm.get("schema_version") != SCHEMA["version"]: issues.append(f"schema_version 应为 {SCHEMA['version']}")
    if fm.get("type") != "TopicThread": issues.append("type 必须为 TopicThread")
    for f, e in [("thread_kind","thread_kind"),("source_type","source_type"),("time_confidence","time_confidence"),("confidence","confidence")]:
        if fm.get(f) not in ENUM[e]: issues.append(f"{f} 非法: {fm.get(f)!r}")
    if not isinstance(fm.get("topics"), list) or not fm.get("topics"): issues.append("topics 必须为非空列表")
    eid = fm.get("id","")
    if eid in seen_ep: issues.append(f"重复 episode id: {eid}")
    seen_ep.add(eid)
    # participants
    parts = fm.get("participants") or []
    if fm.get("source_type") == "ai_chat":
        if parts != ["self"]: issues.append('AI 对话 participants 必须是 ["self"]（AI 不进入本体）')
    else:
        if "self" not in parts: issues.append("participants 必须包含 self")
    if any(isinstance(p,str) and p.lower() in AI_NAMES for p in parts):
        issues.append("participants 不能出现 AI/模型")
    # spans
    spans = fm.get("spans")
    if not isinstance(spans, list) or not spans: issues.append("spans 必须为非空列表")
    else:
        for i, sp in enumerate(spans):
            for k in ("start_ref","end_ref","start","end"):
                if not sp.get(k): issues.append(f"spans[{i}] 缺 {k}")
            for k in ("start_ref","end_ref"):
                r = sp.get(k,"")
                if fm.get("source_type") == "ai_chat" and not r.startswith("brain:"): issues.append(f"AI spans {k} 必须是 brain:")
                if fm.get("source_type") != "ai_chat" and not r.startswith(("wechat:","user:")): issues.append(f"微信 spans {k} 必须是 wechat:")
                if r and not check_ref_exists(r, source_root=source_root): issues.append(f"spans[{i}].{k} 引用不存在: {r}")
            if not is_iso(sp.get("start","")) or not is_iso(sp.get("end","")): issues.append(f"spans[{i}] 时间非 ISO")
            if sp.get("start") and sp.get("end") and is_iso(sp["start"]) and is_iso(sp["end"]) and sp["start"] > sp["end"]:
                issues.append(f"spans[{i}] start > end")
    # evidence
    evmap = {}
    for e in data.get("evidence") or []:
        for k in ("id","source_ref","speaker","time","quote"):
            if k not in e or e[k] in ("", None): issues.append(f"evidence 缺字段 {k}: {e.get('id','?')}")
        e_id = e.get("id","")
        if e_id in evmap: issues.append(f"evidence id 重复: {e_id}")
        if e_id in seen_ev: issues.append(f"evidence id 跨文件重复: {e_id}")
        seen_ev.add(e_id); evmap[e_id] = e
        if e.get("speaker") not in ENUM["speaker"]: issues.append(f"evidence speaker 非法: {e.get('speaker')!r}")
        if not is_iso(e.get("time","")): issues.append(f"evidence time 非 ISO: {e_id}")
        sr = e.get("source_ref","")
        if sr.startswith("user:"):
            if fm.get("source_type") == "ai_chat": issues.append(f"AI 对话不能使用 user: 确认证据: {e_id}")
            if not re.match(r"^user:\d{4}-\d{2}-\d{2}T", sr): issues.append(f"user source_ref 格式应为 user:<ISO时间>#<slug>: {sr}")
        elif sr.startswith("wechat:"):
            if fm.get("source_type") == "ai_chat": issues.append(f"AI 对话 evidence 必须来自 brain: {e_id}")
            txt, meta = db_lookup(sr, source_root=source_root)
            if txt is None: issues.append(f"微信消息不存在: {sr}")
            elif norm(e.get("quote")) not in norm(txt): issues.append(f"quote 非原文子串: {e_id}")
        elif sr.startswith("brain:"):
            if fm.get("source_type") != "ai_chat": issues.append(f"微信样例 evidence 应来自 wechat: {e_id}")
            if e.get("speaker") != "self": issues.append(f"AI 对话 evidence 只能来自自我(user): {e_id}")
            txt, meta = db_lookup(sr, source_root=source_root)
            if txt is None: issues.append(f"AI 消息不存在: {sr}")
            elif meta != "user": issues.append(f"AI 对话 evidence 必须取 user 消息，不能取 assistant: {e_id}")
            elif norm(e.get("quote")) not in norm(txt): issues.append(f"quote 非原文子串: {e_id}")
        else: issues.append(f"未知 source_ref 前缀: {e_id}")
    if set(fm.get("evidence_ids") or []) != set(evmap): issues.append("frontmatter.evidence_ids 与 JSON evidence 不一致")
    # references
    refmap = {}
    for r in data.get("reference_passages") or []:
        rid = r.get("id",""); refmap[rid] = r
        if r.get("source_kind") not in ENUM["reference_source_kind"]: issues.append(f"reference source_kind 非法: {rid}")
        if r.get("source_kind") == "assistant":
            sr = r.get("source_ref","")
            if not sr.startswith("brain:"): issues.append(f"assistant reference 必须来自 brain: {rid}")
            else:
                txt, meta = db_lookup(sr, source_root=source_root)
                if txt is None: issues.append(f"reference 消息不存在: {rid}")
                elif meta != "assistant": issues.append(f"assistant reference 指向的不是 assistant 消息: {rid}")
    if set(fm.get("reference_ids") or []) != set(refmap): issues.append("frontmatter.reference_ids 与 JSON reference_passages 不一致")
    if fm.get("source_type") != "ai_chat" and refmap: issues.append("非 AI 对话样例暂不包含 reference_passages")
    # branches（可选）
    brmap = {}
    for b in data.get('branches') or []:
        bid = b.get('id', '')
        if bid in brmap: issues.append(f"branch id 重复: {bid}")
        brmap[bid] = b
        for k in ('id','title','branch_type','owner','spans','evidence_ids'):
            if k not in b or b[k] in ('', None, []): issues.append(f"branch 缺字段 {k}: {bid}")
        if b.get('branch_type') not in ENUM.get('branch_type', []): issues.append(f"branch_type 非法: {b.get('branch_type')!r} ({bid})")
        if b.get('owner') not in ENUM.get('branch_owner', []): issues.append(f"branch owner 非法: {b.get('owner')!r} ({bid})")
        for x in b.get('evidence_ids') or []:
            if x not in evmap: issues.append(f"branch {bid} 引用不存在 evidence: {x}")
        if not isinstance(b.get('spans'), list) or not b.get('spans'): issues.append(f"branch {bid} spans 为空")
        if b.get('branch_type') == 'anecdote' and b.get('owner') == 'other':
            # 对方举例分支不应包含 self 的独立断言（只允许 self 的回应留在主线 assertions）
            pass
    if set(fm.get('branch_ids') or []) != set(brmap): issues.append("frontmatter.branch_ids 与 JSON branches 不一致")

    # assertions
    amap = {}
    for a in data.get("assertions") or []:
        aid = a.get("id",""); amap[aid] = a
        if aid in seen_asrt: issues.append(f"assertion id 跨文件重复: {aid}")
        seen_asrt.add(aid)
        if a.get("assertion_type") not in ATYPES: issues.append(f"assertion_type 非法: {a.get('assertion_type')!r} ({aid})")
        if not norm(a.get("text","")): issues.append(f"assertion text 为空: {aid}")
        if a.get("speaker") not in ENUM["speaker"]: issues.append(f"assertion speaker 非法: {aid}")
        if a.get("epistemic") not in ENUM["epistemic"]: issues.append(f"assertion epistemic 非法: {a.get('epistemic')!r} ({aid})")
        if a.get("status") not in ENUM["status"]: issues.append(f"assertion status 非法: {aid}")
        if a.get("confidence") not in ENUM["confidence"]: issues.append(f"assertion confidence 非法: {aid}")
        if a.get("adoption_level") not in ENUM["adoption_level"]: issues.append(f"adoption_level 非法: {a.get('adoption_level')!r} ({aid})")
        if not isinstance(a.get("adoption_signals", []), list): issues.append(f"adoption_signals 必须列表: {aid}")
        for k in ("event_time","valid_from","valid_to","as_of"):
            if a.get(k) and not is_date(a[k]): issues.append(f"{k} 非日期/ISO: {aid}")
        evids = a.get("evidence_ids") or []
        if not isinstance(evids, list) or not evids: issues.append(f"assertion 必须有 evidence_ids: {aid}")
        for x in evids:
            if x not in evmap: issues.append(f"assertion {aid} 引用不存在 evidence: {x}")
        for r in a.get("informed_by") or []:
            if r not in refmap: issues.append(f"assertion {aid} informed_by 不存在 reference: {r}")
        if a.get("epistemic") == "implicit_adopted":
            if a.get("adoption_level") != "context": issues.append(f"implicit_adopted 应为 adoption_level=context: {aid}")
            if not a.get("adoption_signals"): issues.append(f"implicit_adopted 必须有 adoption_signals: {aid}")
            if not a.get("informed_by"): issues.append(f"implicit_adopted 必须指向 informed_by ReferencePassage: {aid}")
        if a.get("epistemic") == "user_confirmed":
            if not any(str(evmap.get(x,{}).get("source_ref","")).startswith("user:") for x in evids):
                issues.append(f"user_confirmed 断言必须带 user: 证据: {aid}")
        if a.get("assertion_type") == "relation" and fm.get("source_type") == "ai_chat":
            issues.append(f"AI 对话样例不应直接产生关系断言: {aid}")
    if set(fm.get("assertion_ids") or []) != set(amap): issues.append("frontmatter.assertion_ids 与 JSON assertions 不一致")
    return issues

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--json", action="store_true"); args = ap.parse_args()
    files = sorted(EX_DIR.glob("*.md")); seen_ep, seen_asrt, seen_ev = set(), set(), set(); out = []; bad = 0
    for p in files:
        iss = validate_file(p, seen_ep, seen_asrt, seen_ev)
        out.append({"file": p.name, "ok": not iss, "issues": iss})
        if iss: bad += 1
    if args.json: print(json.dumps({"files": out, "total": len(files), "failed": bad}, ensure_ascii=False, indent=2))
    else:
        for o in out:
            print(("PASS " if o["ok"] else "FAIL ") + o["file"])
            for i in o["issues"]: print("   - " + i)
        print(f"\n{len(files)} examples, {len(files)-bad} passed, {bad} failed")
    sys.exit(0 if bad == 0 else 1)

if __name__ == "__main__":
    main()
