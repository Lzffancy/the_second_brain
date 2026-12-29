#!/usr/bin/env python
"""Ontology v0.1 语义抽取（窗口 → TopicThread / Assertion / Evidence）。

设计：
  * 只读 data/full_run_20261222/windows.jsonl 与原始库；不改 raw / brain.db / wechat.db。
  * 每个窗口 → DeepSeek chat/completions（JSON mode）→ 解析 → 本地 id 映射 → 回源校验。
  * 输出的 Markdown 与手标样例同构，可直接交给 ontology/validate.py 的 validate_file 校验。
  * 支持断点续跑：每个窗口缓存为 <out>/windows/<window_id>.json，已有 ok 则跳过。

API key：优先环境变量 DEEPSEEK_API_KEY，否则读取 DSH 配置的 ~/.dsh/.credentials.yaml 中
refs.DEEPSEEK_API_KEY。key 不会被打印或写入输出文件。
"""
from __future__ import annotations

import argparse
import concurrent.futures
import datetime as dt
import hashlib
import json
import os
import re
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Iterable

ROOT = Path(__file__).resolve().parents[1]
WINDOWS_PATH = ROOT / "data" / "full_run_20261222" / "windows.jsonl"
DERIVED_DB = ROOT / "data" / "full_run_20261222" / "derived.db"
WECHAT_DB = ROOT / "data" / "wechat" / "wechat.db"
BRAIN_DB = ROOT / "data" / "brain.db"
PROMPT_PATH = ROOT / "pipeline" / "prompts" / "ontology_extract_v0.1.txt"
PROMPT_VERSION = "ontology_extract_v0.1.2"
API_URL = "https://api.deepseek.com/chat/completions"
DEFAULT_MODEL = "deepseek-flash"
SCHEMA_VERSION = "0.1"

SOURCE_TYPE = {"direct": "wechat_direct", "group": "wechat_group", "ai_chat": "ai_chat"}
ASSERTION_TYPES = {"event", "preference", "open_loop", "relation", "claim", "decision", "question", "profile_fact"}
THREAD_KINDS = {"experience", "thought", "mixed"}
EPISTEMICS = {"self_stated", "implicit_adopted"}
ADOPTION_LEVELS = {"context", "endorsed"}
STATUSES = {"occurred", "planned", "current", "cancelled", "hypothetical"}
CONFIDENCES = {"high", "medium", "low"}
STABILITIES = {"volatile", "contextual", "recurring", "settled"}
BRANCH_TYPES = {"anecdote", "evidence", "aside", "joke", "objection", "elaboration", "example"}
BRANCH_OWNERS = {"self", "other"}
AI_NAMES = {"assistant", "ai", "model", "deepseek", "gemini", "chatgpt", "workbuddy"}


class ExtractionError(Exception):
    pass


class NormalizeError(ExtractionError):
    pass


def _now() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def _sha(text: str, n: int = 10) -> str:
    return hashlib.sha1(text.encode("utf-8", errors="replace")).hexdigest()[:n]


def _norm_ws(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


def _as_str_list(value: Any, field: str, max_n: int = 12) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        raise NormalizeError(f"{field} 必须是字符串数组")
    out: list[str] = []
    for x in value:
        if not isinstance(x, str):
            raise NormalizeError(f"{field} 的成员必须是字符串")
        x = x.strip()
        if x and x not in out:
            out.append(x)
        if len(out) >= max_n:
            break
    return out


def _date_or_none(value: Any, field: str) -> str | None:
    if value in (None, "", "null", "None"):
        return None
    if not isinstance(value, str):
        return None
    s = value.strip()
    # 接受 ISO datetime，统一取日期部分
    try:
        dt.date.fromisoformat(s[:10])
    except ValueError:
        # 模型偶尔给出 "2023-05" 这种非完整日期；不编造，按未知（null）处理
        return None
    if len(s) > 10:
        try:
            dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            return None
    return s[:10]


def _enum(value: Any, allowed: set[str], field: str, default: str | None = None) -> str:
    if value in (None, ""):
        if default is not None:
            return default
        raise NormalizeError(f"缺少枚举字段 {field}")
    if value not in allowed:
        raise NormalizeError(f"{field} 非法：{str(value)[:50]!r}")
    return value


# ---------------------------------------------------------------------------
# API key 与 HTTP
# ---------------------------------------------------------------------------


def load_api_key() -> str:
    env = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if env:
        return env
    cred = Path.home() / ".dsh" / ".credentials.yaml"
    if cred.exists():
        for line in cred.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.strip().startswith("DEEPSEEK_API_KEY:"):
                value = line.split(":", 1)[1].strip().strip("\"'")
                if value:
                    return value
    raise ExtractionError("找不到 DEEPSEEK_API_KEY（也未在 ~/.dsh/.credentials.yaml 找到 refs.DEEPSEEK_API_KEY）")


def _redact(text: str, key: str) -> str:
    if key and key in text:
        text = text.replace(key, "<redacted>")
    return text


def call_deepseek(
    system_prompt: str,
    user_prompt: str,
    *,
    api_key: str,
    model: str,
    max_tokens: int,
    timeout: int = 240,
    max_attempts: int = 3,
    thinking: str = "disabled",
) -> dict[str, Any]:
    body = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.1,
        "max_tokens": max_tokens,
        "response_format": {"type": "json_object"},
    }
    if thinking == "disabled":
        body["thinking"] = {"type": "disabled"}
    elif thinking in ("low", "high", "max"):
        body["reasoning_effort"] = thinking
    else:
        raise ExtractionError(f"未知 thinking 模式：{thinking}")
    raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
    last_err: Exception | None = None
    for attempt in range(1, max_attempts + 1):
        req = urllib.request.Request(
            API_URL, data=raw, method="POST",
            headers={"Authorization": "Bearer " + api_key, "Content-Type": "application/json"},
        )
        t0 = time.time()
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            if not data.get("choices"):
                raise ExtractionError("API 返回没有 choices")
            return {"response": data, "seconds": round(time.time() - t0, 3), "attempts": attempt}
        except urllib.error.HTTPError as exc:
            payload = exc.read().decode("utf-8", errors="replace")
            last_err = ExtractionError(_redact(f"HTTP {exc.code}: {payload[:600]}", api_key))
            if exc.code not in (429, 500, 502, 503, 504) or attempt == max_attempts:
                raise last_err
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
            last_err = ExtractionError(_redact(f"{type(exc).__name__}: {exc}", api_key))
            if attempt == max_attempts:
                raise last_err
        time.sleep(min(20, 2 ** attempt))
    raise last_err or ExtractionError("unknown API error")


# ---------------------------------------------------------------------------
# 窗口 → 紧凑消息输入
# ---------------------------------------------------------------------------


def _wechat_messages(w: dict[str, Any], *, db: Path | None = None,
                     utc: bool = False) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    ids = [int(x) for x in (w.get("msg_ids") or [])]
    conn = sqlite3.connect((db or WECHAT_DB).resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            f"SELECT id, ts, sender_name, kind, text FROM messages WHERE id IN ({','.join('?' * len(ids))})",
            ids,
        ).fetchall() if ids else []
    finally:
        conn.close()
    by_id = {int(r["id"]): r for r in rows}
    msgs: list[dict[str, Any]] = []
    meta: dict[str, dict[str, Any]] = {}
    for i, mid in enumerate(ids):
        r = by_id.get(mid)
        if r is None:
            raise ExtractionError(f"wechat message 不存在：{mid}")
        ts = int(r["ts"] or 0)
        zone = dt.timezone.utc if utc else None
        stamp = (dt.datetime.fromtimestamp(ts, zone).astimezone(zone).isoformat(timespec="seconds")
                 if ts else (w.get("start") or ""))
        sender = r["sender_name"] or ""
        is_self = sender == "我"
        who = "me" if is_self else "other"
        m = f"m{i}"
        text = r["text"] or ""
        item: dict[str, Any] = {"m": m, "who": who, "text": text}
        if not is_self and sender:
            item["name"] = sender
        msgs.append(item)
        meta[m] = {
            "ref": f"wechat:{mid}", "who": who, "speaker": "self" if is_self else "other_human",
            "time": stamp, "text": text, "kind": r["kind"] or "", "name": sender,
        }
    return msgs, meta


def _ai_messages(w: dict[str, Any], *, db: Path | None = None) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    cid = w.get("conv_id") or ""
    seqs = [int(x) for x in (w.get("seqs") or [])]
    if not cid or not seqs:
        raise ExtractionError("AI 窗口缺 conv_id 或 seqs")
    conn = sqlite3.connect((db or BRAIN_DB).resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            f"SELECT seq, role, content, created_at FROM messages WHERE conversation_id=? AND seq IN ({','.join('?' * len(seqs))})",
            [cid, *seqs],
        ).fetchall()
    finally:
        conn.close()
    by_seq = {int(r["seq"]): r for r in rows}
    msgs: list[dict[str, Any]] = []
    meta: dict[str, dict[str, Any]] = {}
    for i, seq in enumerate(seqs):
        r = by_seq.get(seq)
        if r is None:
            raise ExtractionError(f"brain message 不存在：{cid}#{seq}")
        raw_role = r["role"] or "unknown"
        if raw_role == "user":
            who = "me"
        elif raw_role == "assistant":
            who = "assistant"
        else:
            who = "assistant" if raw_role not in ("system",) else "other"
        m = f"m{i}"
        text = r["content"] or ""
        msgs.append({"m": m, "who": who, "text": text})
        stamp = r["created_at"] or (w.get("start") or "")
        meta[m] = {
            "ref": f"brain:{cid}#{seq}", "who": who,
            "speaker": "self" if who == "me" else "other_human",
            "time": stamp, "text": text, "role": raw_role,
        }
    return msgs, meta


def build_window_input(w: dict[str, Any], *, source_root: Path | None = None,
                       utc: bool = False) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    if w.get("source_type") in ("direct", "group"):
        return _wechat_messages(w, db=source_root / "data/wechat/wechat.db" if source_root else None, utc=utc)
    if w.get("source_type") == "ai_chat":
        return _ai_messages(w, db=source_root / "data/brain.db" if source_root else None)
    raise ExtractionError(f"未知 source_type：{w.get('source_type')}")


def build_user_prompt(w: dict[str, Any], msgs: list[dict[str, Any]]) -> str:
    meta = {
        "source_type": w.get("source_type"),
        "chat": w.get("chat") or w.get("title") or "",
        "date": w.get("date") or "",
        "start": w.get("start") or "",
        "end": w.get("end") or "",
        # 窗口/会话名只是上下文，不应写进 evidence.quote
    }
    lines = [
        "窗口元数据：" + json.dumps(meta, ensure_ascii=False),
        "消息（每条以 [mN] 开头；身份「我」= me，assistant = AI，其他人名 = other）：",
    ]
    for item in msgs:
        if item.get("who") == "me":
            label = "我"
        elif item.get("who") == "assistant":
            label = "assistant"
        else:
            label = item.get("name") or "其他人"
        lines.append(f"[{item['m']}] {label}: {item.get('text') or ''}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 输出解析与规范化
# ---------------------------------------------------------------------------


def parse_json_output(text: str) -> dict[str, Any]:
    s = (text or "").strip()
    if s.startswith("```"):
        s = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", s)
        s = re.sub(r"\s*```$", "", s)
    start = s.find("{")
    end = s.rfind("}")
    if start < 0 or end <= start:
        raise NormalizeError("响应里找不到 JSON 对象")
    try:
        obj = json.loads(s[start:end + 1])
    except json.JSONDecodeError as exc:
        raise NormalizeError(f"JSON 解析失败：{exc}") from exc
    if not isinstance(obj, dict) or not isinstance(obj.get("threads"), list):
        raise NormalizeError("JSON 顶层必须是 {\"threads\": [...]}")
    return obj


def _resolve_m(value: Any, meta: dict[str, dict[str, Any]]) -> str | None:
    """把模型可能写出的 m12 / 12 / "m12" 统一成 meta 里的局部 m id。"""
    if isinstance(value, int):
        value = str(value)
    if not isinstance(value, str):
        return None
    s = value.strip()
    if s in meta:
        return s
    if s.isdigit() and f"m{s}" in meta:
        return f"m{s}"
    if s.startswith("m") and s[1:].isdigit() and s in meta:
        return s
    return None


def _validate_spans(
    spans: Any, meta: dict[str, dict[str, Any]], field: str
) -> list[dict[str, str]]:
    if not isinstance(spans, list) or not spans:
        raise NormalizeError(f"{field} 必须是非空 spans 数组")
    out: list[dict[str, str]] = []
    for i, sp in enumerate(spans):
        if not isinstance(sp, dict):
            raise NormalizeError(f"{field}[{i}] 必须是对象")
        s = _resolve_m(sp.get("start"), meta)
        e = _resolve_m(sp.get("end"), meta)
        # 模型偶尔用单条 {"m":"m68"} 或只填一个端点：从 m 补，另一端的缺失用同一消息兜底
        single = _resolve_m(sp.get("m"), meta)
        if s is None:
            s = single or e
        if e is None:
            e = single or s
        if s is None or e is None:
            raise NormalizeError(f"{field}[{i}] start/end 必须是输入里的 m id：{sp.get('start')!r}..{sp.get('end')!r}")
        if s not in meta or e not in meta:
            raise NormalizeError(f"{field}[{i}] start/end 不在 meta：{s!r}..{e!r}")
        si, ei = int(s[1:]), int(e[1:])
        if si > ei:
            raise NormalizeError(f"{field}[{i}] start 晚于 end：{s}..{e}")
        out.append({
            "start_ref": meta[s]["ref"], "end_ref": meta[e]["ref"],
            "start": meta[s]["time"], "end": meta[e]["time"],
        })
    return out


def normalize_window(
    w: dict[str, Any],
    raw_output: dict[str, Any],
    meta: dict[str, dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[str]]:
    """把模型 JSON 规范成 ontology 实例（TopicThread dict + embedded data）。

    返回 (threads, issues)。有结构问题的 thread 跳过并计入 issues；证据回源在后续 validate_file 里二次验证。
    """
    threads_out: list[dict[str, Any]] = []
    issues: list[str] = []
    source_type = SOURCE_TYPE[w["source_type"]]
    is_ai = w["source_type"] == "ai_chat"
    wdate = w.get("date") or (w.get("start") or "")[:10]
    if is_ai:
        participants = ["self"]
        session_id = w.get("conv_id") or ""
        source_name = w.get("chat") or w.get("title") or ""
    else:
        participants = ["self", w.get("wxid") or w.get("session_id") or ""]
        session_id = w.get("wxid") or w.get("session_id") or ""
        source_name = w.get("chat") or ""
    if "" in participants:
        participants = [p for p in participants if p]
    if is_ai and any(str(p).lower() in AI_NAMES for p in participants):
        raise NormalizeError("AI 对话 participants 只能有 self")

    for ti, t in enumerate(raw_output.get("threads", [])):
        if not isinstance(t, dict):
            issues.append(f"threads[{ti}] 不是对象")
            continue
        try:
            title = str(t.get("title") or "").strip()
            if not title:
                title = "未命名主题线"
            thread_kind = _enum(t.get("thread_kind"), THREAD_KINDS, "thread_kind", "mixed")
            topics = _as_str_list(t.get("topics"), "topics", 8)
            if not topics:
                topics = [title[:40]]
            projects = _as_str_list(t.get("projects"), "projects", 8)
            confidence = _enum(t.get("confidence"), CONFIDENCES, "confidence", "medium")
            raw_spans = t.get("spans")
            if not raw_spans and meta:
                # 模型偶尔漏 spans：整窗作为兜底跨度，不丢断言
                last_m = f"m{len(meta) - 1}"
                spans = _validate_spans([{"start": "m0", "end": last_m}], meta, "thread.spans(fallback)")
            else:
                spans = _validate_spans(raw_spans, meta, "thread.spans")
            thread_hash = _sha(f"{w['window_id']}|{ti}|{title}", 10)
            thread_id = f"auto_ep_{thread_hash}"
            evidence_map: dict[tuple[str, str], dict[str, Any]] = {}
            evidence_by_id: dict[str, dict[str, Any]] = {}
            evidence_order: list[str] = []
            references: dict[str, dict[str, Any]] = {}

            def add_evidence(item: Any, *, allow_other: bool, where: str) -> str:
                if not isinstance(item, dict):
                    raise NormalizeError(f"{where} evidence 必须是对象")
                raw_m = item.get("m")
                m = _resolve_m(raw_m, meta)
                if m is None:
                    raise NormalizeError(f"{where} evidence.m 不是输入里的 m id：{raw_m!r}")
                who = meta[m]["who"]
                if who == "assistant" or (who == "other" and not allow_other):
                    raise NormalizeError(f"{where} evidence 不得引用 {who} 消息：{m}")
                quote = item.get("quote")
                if not isinstance(quote, str) or not quote.strip():
                    raise NormalizeError(f"{where} evidence.quote 为空：{m}")
                if _norm_ws(quote) not in _norm_ws(meta[m]["text"]):
                    raise NormalizeError(f"{where} quote 不是原消息子串：{m} | {quote[:80]!r}")
                key = (m, _norm_ws(quote))
                if key in evidence_map:
                    return evidence_map[key]["id"]
                evid = "ev_" + _sha(f"{thread_id}|{m}|{key[1]}", 12)
                ev = {
                    "id": evid,
                    "source_ref": meta[m]["ref"],
                    "speaker": meta[m]["speaker"],
                    "time": meta[m]["time"],
                    "quote": quote.strip(),
                }
                evidence_map[key] = ev
                evidence_by_id[evid] = ev
                evidence_order.append(evid)
                return evid

            def add_reference(m: str, where: str) -> str:
                if not is_ai:
                    raise NormalizeError(f"{where} 非 AI 对话不应有 informed_by")
                resolved = _resolve_m(m, meta)
                if resolved is None or meta[resolved]["who"] != "assistant":
                    raise NormalizeError(f"{where} informed_by 必须是 assistant 的 m id：{m!r}")
                if resolved in references:
                    return references[resolved]["id"]
                text = meta[resolved]["text"] or ""
                rid = "ref_" + _sha(f"{thread_id}|{resolved}", 12)
                references[resolved] = {
                    "id": rid, "source_kind": "assistant", "model": source_name,
                    "source_ref": meta[resolved]["ref"], "title": _norm_ws(text)[:80],
                    "excerpt": text[:1200] + ("…" if len(text) > 1200 else ""),
                    "time": meta[resolved]["time"],
                }
                return rid

            branches: list[dict[str, Any]] = []
            for bi, b in enumerate(t.get("branches") or []):
                try:
                    if not isinstance(b, dict):
                        raise NormalizeError(f"branches[{bi}] 不是对象")
                    btitle = str(b.get("title") or "").strip()
                    if not btitle:
                        raise NormalizeError(f"branches[{bi}] 缺 title")
                    branch_type = _enum(b.get("branch_type"), BRANCH_TYPES, f"branches[{bi}].branch_type")
                    owner = _enum(b.get("owner"), BRANCH_OWNERS, f"branches[{bi}].owner")
                    if is_ai and owner == "other":
                        raise NormalizeError(f"branches[{bi}] AI 对话的助手回复不能建 branch（只作 ReferencePassage）")
                    bspans = _validate_spans(b.get("spans"), meta, f"branches[{bi}].spans")
                    bevid: list[str] = []
                    for ev in b.get("evidence") or []:
                        bevid.append(add_evidence(ev, allow_other=True, where=f"branches[{bi}]"))
                    if not bevid:
                        raise NormalizeError(f"branches[{bi}] 缺 evidence")
                    branches.append({
                        "id": f"br_{thread_hash}_{bi}",
                        "title": btitle,
                        "branch_type": branch_type,
                        "owner": owner,
                        "summary": str(b.get("summary") or "").strip(),
                        "relation_to_main": str(b.get("relation_to_main") or "").strip(),
                        "spans": bspans,
                        "evidence_ids": bevid,
                    })
                except NormalizeError as exc:
                    issues.append(f"branches[{bi}] 已跳过：{exc}")

            assertions: list[dict[str, Any]] = []
            for ai, a in enumerate(t.get("assertions") or []):
                try:
                    if not isinstance(a, dict):
                        raise NormalizeError(f"assertions[{ai}] 不是对象")
                    atype = _enum(a.get("assertion_type"), ASSERTION_TYPES, f"assertions[{ai}].assertion_type")
                    if is_ai and atype == "relation":
                        raise NormalizeError("AI 对话不直接产生关系断言（关系判断只来自微信/用户确认）")
                    text = str(a.get("text") or "").strip()
                    if not text:
                        raise NormalizeError(f"assertions[{ai}] text 为空")
                    epistemic = _enum(a.get("epistemic"), EPISTEMICS, f"assertions[{ai}].epistemic")
                    adoption_level = _enum(a.get("adoption_level"), ADOPTION_LEVELS, f"assertions[{ai}].adoption_level")
                    signals = _as_str_list(a.get("adoption_signals"), f"assertions[{ai}].adoption_signals", 8)
                    raw_status = a.get("status")
                    raw_stability = a.get("stability")
                    if raw_status in STABILITIES and raw_status not in STATUSES:
                        # 模型偶尔把 stability 写进 status（如 recurring）；纠正而不是丢断言
                        if raw_stability not in STABILITIES:
                            raw_stability = raw_status
                        raw_status = "current"
                    if raw_stability in STATUSES and raw_stability not in STABILITIES:
                        # 模型偶尔把 status 写进 stability（如 current）
                        raw_stability = "contextual"
                    status = _enum(raw_status, STATUSES, f"assertions[{ai}].status", "current")
                    stability = _enum(raw_stability, STABILITIES, f"assertions[{ai}].stability", "contextual")
                    aconf = _enum(a.get("confidence"), CONFIDENCES, f"assertions[{ai}].confidence", "medium")
                    if not is_ai and epistemic == "implicit_adopted":
                        # L1 采纳只适用于 AI 对话；微信里是自己的话，按 self_stated 处理
                        epistemic = "self_stated"
                        adoption_level = "endorsed"
                        signals = []
                    ev_items = a.get("evidence") or []
                    if not ev_items:
                        raise NormalizeError(f"assertions[{ai}] 缺 evidence")
                    # 微信断言可由我的话或他人佐证（ontoiogy 校验器允许）；AI 对话只能引用 user 自己的话
                    aevid = [add_evidence(ev, allow_other=not is_ai, where=f"assertions[{ai}]") for ev in ev_items]
                    inf_raw = a.get("informed_by") or []
                    inf = [add_reference(m, f"assertions[{ai}].informed_by") for m in inf_raw] if is_ai else []
                    if epistemic == "implicit_adopted":
                        if adoption_level != "context":
                            raise NormalizeError(f"assertions[{ai}] implicit_adopted 必须 adoption_level=context")
                        if not signals:
                            raise NormalizeError(f"assertions[{ai}] implicit_adopted 缺 adoption_signals")
                        if not inf:
                            raise NormalizeError(f"assertions[{ai}] implicit_adopted 缺 informed_by")
                    if epistemic == "self_stated" and adoption_level != "endorsed":
                        raise NormalizeError(f"assertions[{ai}] self_stated 应为 adoption_level=endorsed")
                    event_time = _date_or_none(a.get("event_time"), f"assertions[{ai}].event_time")
                    valid_from = _date_or_none(a.get("valid_from"), f"assertions[{ai}].valid_from")
                    valid_to = _date_or_none(a.get("valid_to"), f"assertions[{ai}].valid_to")
                    as_of = _date_or_none(a.get("as_of"), f"assertions[{ai}].as_of")
                    if not as_of:
                        as_of = wdate
                    if valid_from is None and atype in ("claim", "preference", "decision"):
                        valid_from = wdate
                    atops = _as_str_list(a.get("topics"), f"assertions[{ai}].topics", 5) or topics
                    assertions.append({
                        "id": f"asrt_{atype}_{_sha(f'{thread_id}|{ai}|{text}', 8)}",
                        "assertion_type": atype,
                        "text": text,
                        "speaker": "self",
                        "epistemic": epistemic,
                        "adoption_level": adoption_level,
                        "adoption_signals": signals,
                        "status": status,
                        "event_time": event_time,
                        "valid_from": valid_from,
                        "valid_to": valid_to,
                        "as_of": as_of,
                        "stability": stability,
                        "confidence": aconf,
                        "topics": atops,
                        "evidence_ids": aevid,
                        "informed_by": inf,
                        "notes": str(a.get("notes") or "").strip(),
                    })
                except NormalizeError as exc:
                    issues.append(f"assertions[{ai}] 已跳过：{exc}")
            if not assertions:
                continue
            all_refs = list(references.values())
            evidence = [evidence_by_id[k] for k in evidence_order]
            thread = {
                "schema_version": SCHEMA_VERSION,
                "id": thread_id,
                "type": "TopicThread",
                "thread_kind": thread_kind,
                "source_type": source_type,
                "session_id": session_id,
                "source_name": source_name,
                "title": title,
                "spans": spans,
                "time_confidence": "inferred" if is_ai else "exact",
                "participants": participants,
                "topics": topics,
                "projects": projects,
                "branch_ids": [b["id"] for b in branches],
                "assertion_ids": [a["id"] for a in assertions],
                "evidence_ids": [e["id"] for e in evidence],
                "reference_ids": [r["id"] for r in all_refs],
                "confidence": confidence,
                "window_id": w["window_id"],
                "branches": branches,
                "assertions": assertions,
                "evidence": evidence,
                "reference_passages": all_refs,
                "_extractor": {"model": None, "prompt_version": PROMPT_VERSION},
            }
            threads_out.append(thread)
        except (NormalizeError, ExtractionError) as exc:
            issues.append(f"threads[{ti}]: {exc}")
    return threads_out, issues


# ---------------------------------------------------------------------------
# Markdown（同构手标样例，可直接 validate_file）
# ---------------------------------------------------------------------------


def thread_to_markdown(thread: dict[str, Any]) -> str:
    fm_keys = [
        "schema_version", "id", "type", "thread_kind", "source_type", "session_id", "source_name",
        "title", "spans", "time_confidence", "participants", "topics", "projects", "branch_ids",
        "assertion_ids", "evidence_ids", "reference_ids", "confidence", "window_id",
    ]
    lines = ["---"]
    for k in fm_keys:
        if k in thread:
            lines.append(f"{k}: {json.dumps(thread[k], ensure_ascii=False)}")
    lines += ["---", "", f"# {thread.get('title') or '(无标题)'}", "",
              "> 自动抽取 · 待复核 · ontology v0.1", "",
              "## 机器可读数据（供 validate.py 校验）", "", "```json",
              json.dumps({
                  "evidence": thread["evidence"],
                  "branches": thread["branches"],
                  "assertions": thread["assertions"],
                  "reference_passages": thread["reference_passages"],
              }, ensure_ascii=False, indent=2), "```", ""]
    return "\n".join(lines)


def validate_output_dir(out_dir: Path) -> dict[str, Any]:
    """用 ontology/validate.py 的 validate_file 校验生成的 .md。"""
    sys.path.insert(0, str(ROOT))
    from ontology.validate import validate_file  # noqa: E402

    files = sorted((out_dir / "instances").glob("*.md"))
    seen_ep: set[str] = set()
    seen_asrt: set[str] = set()
    seen_ev: set[str] = set()
    rows = []
    bad = 0
    for p in files:
        iss = validate_file(p, seen_ep, seen_asrt, seen_ev)
        rows.append({"file": p.name, "ok": not iss, "issues": iss})
        if iss:
            bad += 1
    report = {"total": len(rows), "passed": len(rows) - bad, "failed": bad, "files": rows}
    (out_dir / "validation.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


# ---------------------------------------------------------------------------
# 单窗口处理与批跑
# ---------------------------------------------------------------------------


class Budget:
    def __init__(self, max_tokens: int | None):
        self.max_tokens = max_tokens
        self.used = 0
        self.lock = threading.Lock()

    def allow(self) -> bool:
        with self.lock:
            return self.max_tokens is None or self.used < self.max_tokens

    def add(self, n: int) -> None:
        with self.lock:
            self.used += n


def _output_usage(resp: dict[str, Any]) -> dict[str, Any]:
    d = resp.get("response") or {}
    return d.get("usage") or {}


def _sum_usage(usages: list[dict[str, Any]]) -> dict[str, Any]:
    def n(u: dict[str, Any], *path: str) -> int:
        cur: Any = u
        for k in path:
            cur = (cur or {}).get(k) if isinstance(cur, dict) else None
        try:
            return int(cur or 0)
        except (TypeError, ValueError):
            return 0

    return {
        "prompt_tokens": sum(n(u, "prompt_tokens") for u in usages),
        "completion_tokens": sum(n(u, "completion_tokens") for u in usages),
        "total_tokens": sum(n(u, "total_tokens") for u in usages),
        "prompt_tokens_details": {
            "cached_tokens": sum(n(u, "prompt_tokens_details", "cached_tokens") for u in usages),
        },
        "completion_tokens_details": {
            "reasoning_tokens": sum(n(u, "completion_tokens_details", "reasoning_tokens") for u in usages),
        },
    }


def process_window(
    w: dict[str, Any], *, api_key: str, model: str, system_prompt: str,
    out_dir: Path, max_tokens: int, budget: Budget, max_window_chars: int,
    thinking: str = "disabled",
) -> dict[str, Any]:
    wid = w["window_id"]
    cache = out_dir / "windows" / f"{wid}.json"
    if cache.exists():
        try:
            old = json.loads(cache.read_text(encoding="utf-8"))
            if old.get("status") == "ok":
                return old
        except Exception:
            pass
    base = {"window_id": wid, "source_type": w.get("source_type"), "date": w.get("date")}
    if max_window_chars and int(w.get("text_chars") or len(w.get("text") or "")) > max_window_chars:
        rec = {**base, "status": "skipped", "error": f"text_chars>{max_window_chars}"}
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
        return rec
    if not budget.allow():
        return {**base, "status": "budget_exhausted"}
    effective_thinking = (
        ("low" if w.get("source_type") == "ai_chat" else "disabled")
        if thinking == "auto" else thinking
    )
    try:
        msgs, meta = build_window_input(w)
        user_prompt = build_user_prompt(w, msgs)
        result = call_deepseek(
            system_prompt, user_prompt, api_key=api_key, model=model,
            max_tokens=max_tokens, thinking=effective_thinking,
        )
        resp = result["response"]
        usage = resp.get("usage") or {}
        budget.add(int(usage.get("total_tokens") or 0))
        choice = resp["choices"][0]
        content = (choice.get("message") or {}).get("content") or ""
        finish = choice.get("finish_reason")
        usages = [usage]
        if finish != "stop" and effective_thinking != "disabled":
            # 思考模式可能把额度耗在 reasoning 上；用非思考模式重试一次，避免整窗丢失
            retry = call_deepseek(
                system_prompt, user_prompt, api_key=api_key, model=model,
                max_tokens=max_tokens, thinking="disabled",
            )
            retry_resp = retry["response"]
            retry_usage = retry_resp.get("usage") or {}
            budget.add(int(retry_usage.get("total_tokens") or 0))
            usages.append(retry_usage)
            choice = retry_resp["choices"][0]
            content = (choice.get("message") or {}).get("content") or ""
            finish = choice.get("finish_reason")
            result["seconds"] = round(result["seconds"] + retry["seconds"], 3)
            result["attempts"] += retry["attempts"]
            effective_thinking = "disabled"
        usage = _sum_usage(usages)
        raw_dir = out_dir / "raw"
        raw_dir.mkdir(parents=True, exist_ok=True)
        (raw_dir / f"{wid}.json").write_text(json.dumps({
            "window_id": wid, "model": model, "prompt_version": PROMPT_VERSION,
            "content": content, "usage": usage, "usages": usages, "finish_reason": finish,
            "seconds": result["seconds"], "attempts": result["attempts"],
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        rec: dict[str, Any] = {
            **base, "status": "ok", "model": model, "prompt_version": PROMPT_VERSION,
            "thinking": effective_thinking, "usage": usage, "seconds": result["seconds"], "finish_reason": finish,
            "thread_count": 0, "assertion_count": 0, "evidence_count": 0, "issues": [],
        }
        if finish != "stop":
            rec["status"] = "error"
            rec["issues"] = [f"finish_reason={finish}"]
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
            return rec
        try:
            obj = parse_json_output(content)
        except NormalizeError as exc:
            rec["status"] = "error"
            rec["issues"] = [str(exc)]
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
            return rec
        threads, issues = normalize_window(w, obj, meta)
        rec["issues"] = issues
        rec["thread_count"] = len(threads)
        rec["assertion_count"] = sum(len(t["assertions"]) for t in threads)
        rec["evidence_count"] = sum(len(t["evidence"]) for t in threads)
        # 写每个 thread markdown（仅通过结构规范化的）
        inst_dir = out_dir / "instances"
        inst_dir.mkdir(parents=True, exist_ok=True)
        for th in threads:
            th["_extractor"] = {"model": model, "prompt_version": PROMPT_VERSION, "window_id": wid}
            p = inst_dir / f"{th['id']}.md"
            p.write_text(thread_to_markdown(th), encoding="utf-8")
        # JSONL 汇总：每个 thread 一行
        jsonl = out_dir / "threads.jsonl"
        with jsonl.open("a", encoding="utf-8") as fh:
            for th in threads:
                fh.write(json.dumps(th, ensure_ascii=False) + "\n")
        rec["thread_ids"] = [t["id"] for t in threads]
        rec["status"] = "ok" if not issues else "partial"
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
        return rec
    except Exception as exc:  # noqa: BLE001
        rec = {**base, "status": "error", "error": f"{type(exc).__name__}: {exc}"}
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
        return rec


def select_windows(
    windows: Iterable[dict[str, Any]], *, ids: set[str] | None,
    source_types: set[str] | None, min_chars: int, max_chars: int, limit: int | None,
) -> list[dict[str, Any]]:
    out = []
    for w in windows:
        if ids is not None and w.get("window_id") not in ids:
            continue
        if source_types and w.get("source_type") not in source_types:
            continue
        tc = int(w.get("text_chars") or len(w.get("text") or ""))
        if tc < min_chars or (max_chars and tc > max_chars):
            continue
        out.append(w)
        if limit and len(out) >= limit:
            break
    return out


def load_windows(ids: set[str] | None = None) -> list[dict[str, Any]]:
    wanted = ids
    out: list[dict[str, Any]] = []
    with WINDOWS_PATH.open(encoding="utf-8") as fh:
        for line in fh:
            try:
                w = json.loads(line)
            except Exception:
                continue
            if wanted is not None and w.get("window_id") not in wanted:
                continue
            out.append(w)
            if wanted is not None and len(out) == len(wanted):
                break
    return out


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description="Ontology v0.1 语义抽取（DeepSeek）")
    ap.add_argument("--ids", help="逗号分隔的 window_id（不传则按其它条件选）")
    ap.add_argument("--ids-file", help="每行一个 window_id")
    ap.add_argument("--source-types", help="direct,group,ai_chat 的子集")
    ap.add_argument("--min-chars", type=int, default=0)
    ap.add_argument("--max-chars", type=int, default=12000, help="只处理文本不超过此长度的窗口（默认 12000）")
    ap.add_argument("--max-window-chars", type=int, default=12000, help="运行时硬限制；超过记 skipped")
    ap.add_argument("--limit", type=int, default=10)
    ap.add_argument("--out", default="data/ontology/pilot_v1")
    ap.add_argument("--model", default=DEFAULT_MODEL)
    ap.add_argument("--max-tokens", type=int, default=8000, help="单次 completion max_tokens")
    ap.add_argument("--max-total-tokens", type=int, default=300000, help="本轮总 token 预算（含 prompt + completion）")
    ap.add_argument("--thinking", choices=["auto", "disabled", "low", "high", "max"], default="auto",
                    help="思考模式；默认 auto（AI 对话 low，微信 disabled），质量不够可试 high")
    ap.add_argument("--concurrency", type=int, default=1)
    ap.add_argument("--no-validate", action="store_true")
    args = ap.parse_args(argv)

    out_dir = (ROOT / args.out).resolve() if not Path(args.out).is_absolute() else Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    ids: set[str] | None = None
    if args.ids:
        ids = {x.strip() for x in args.ids.split(",") if x.strip()}
    if args.ids_file:
        from_file = {x.strip() for x in Path(args.ids_file).read_text(encoding="utf-8").splitlines() if x.strip()}
        ids = from_file if ids is None else (ids | from_file)
    sources = {x.strip() for x in args.source_types.split(",") if x.strip()} if args.source_types else None

    windows = load_windows(ids)
    if ids is None:
        # 流式过滤（load_windows 全量到内存会占 ~70MB JSON；可接受）
        windows = select_windows(windows, ids=None, source_types=sources,
                                 min_chars=args.min_chars, max_chars=args.max_chars, limit=args.limit)
    else:
        # 显式 ids：保持文件顺序，不额外套 limit/max-chars 之外的条件
        wanted = ids
        windows = [w for w in windows if w["window_id"] in wanted]
        windows = select_windows(windows, ids=wanted, source_types=sources,
                                 min_chars=args.min_chars, max_chars=args.max_chars, limit=args.limit)
    print(f"待处理窗口：{len(windows)}；输出：{out_dir}")
    if not windows:
        print("没有符合条件的窗口。")
        return 1
    api_key = load_api_key()
    system_prompt = PROMPT_PATH.read_text(encoding="utf-8")
    budget = Budget(args.max_total_tokens)
    args_run = {
        "model": args.model, "prompt_version": PROMPT_VERSION,
        "started_at": _now(), "window_ids": [w["window_id"] for w in windows],
        "max_tokens": args.max_tokens, "max_total_tokens": args.max_total_tokens,
        "thinking": args.thinking,
    }
    (out_dir / "run.json").write_text(json.dumps(args_run, ensure_ascii=False, indent=2), encoding="utf-8")
    results = []

    def work(w: dict[str, Any]) -> dict[str, Any]:
        return process_window(
            w, api_key=api_key, model=args.model, system_prompt=system_prompt,
            out_dir=out_dir, max_tokens=args.max_tokens, budget=budget,
            max_window_chars=args.max_window_chars, thinking=args.thinking,
        )

    if args.concurrency > 1:
        with concurrent.futures.ThreadPoolExecutor(max_workers=args.concurrency) as ex:
            futures = {ex.submit(work, w): w for w in windows}
            for fut in concurrent.futures.as_completed(futures):
                try:
                    rec = fut.result()
                except Exception as exc:  # noqa: BLE001
                    rec = {"window_id": futures[fut]["window_id"], "status": "error", "error": repr(exc)}
                results.append(rec)
                print(f"  {rec.get('status'):8s} {rec.get('window_id')} threads={rec.get('thread_count', '-')} "
                      f"assertions={rec.get('assertion_count', '-')} issues={len(rec.get('issues') or [])}")
    else:
        for w in windows:
            rec = work(w)
            results.append(rec)
            print(f"  {rec.get('status'):8s} {rec.get('window_id')} threads={rec.get('thread_count', '-')} "
                  f"assertions={rec.get('assertion_count', '-')} issues={len(rec.get('issues') or [])}")
            for iss in rec.get("issues") or []:
                print("     -", iss[:300])

    # 汇总结果：只统计本次 windows
    wanted_ids = {w["window_id"] for w in windows}
    results = [r for r in results if r.get("window_id") in wanted_ids]
    total_tokens = sum(int((r.get("usage") or {}).get("total_tokens") or 0) for r in results)
    summary = {
        "completed_at": _now(), "model": args.model, "prompt_version": PROMPT_VERSION,
        "thinking": args.thinking,
        "windows": len(windows), "status_counts": {},
        "threads": sum(r.get("thread_count", 0) or 0 for r in results),
        "assertions": sum(r.get("assertion_count", 0) or 0 for r in results),
        "evidence": sum(r.get("evidence_count", 0) or 0 for r in results),
        "tokens": total_tokens,
        "usage": {
            "prompt": sum(int((r.get("usage") or {}).get("prompt_tokens") or 0) for r in results),
            "completion": sum(int((r.get("usage") or {}).get("completion_tokens") or 0) for r in results),
            "reasoning": sum(int(((r.get("usage") or {}).get("completion_tokens_details") or {}).get("reasoning_tokens") or 0) for r in results),
        },
        "results": results,
    }
    for r in results:
        s = r.get("status") or "unknown"
        summary["status_counts"][s] = summary["status_counts"].get(s, 0) + 1
    if not args.no_validate:
        v = validate_output_dir(out_dir)
        summary["validation"] = {"total": v["total"], "passed": v["passed"], "failed": v["failed"]}
    (out_dir / "report.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n窗口 {summary['windows']}：{summary['status_counts']}；threads {summary['threads']}；"
          f"assertions {summary['assertions']}；tokens {total_tokens}；"
          f"validation {summary.get('validation')}")
    print(f"报告：{out_dir / 'report.json'}")
    return 0 if summary["status_counts"].get("error", 0) == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
