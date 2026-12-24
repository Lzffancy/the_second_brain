"""统一上下文服务（Demo 1 的数据出口）。

把 ``brain.db``（AI 对话 / 笔记 / 本地文件）和 ``wechat_search.db``（微信）
放在同一个只读检索入口后面，返回的每条证据都带稳定的 evidence_id、来源和时间。
这里只做检索与上下文组装，不生成答案，也不写任何原始数据。

检索当前是确定性的词法检索：
  * 把自然语言问题切成少量检索词；
  * 每个词在 FTS5 trigram（短词回退 LIKE/instr）里取候选；
  * 用 Reciprocal Rank Fusion 合并多词、多来源的排名；
  * 按 token 预算组装带编号的上下文。
embedding / 向量检索后续接在同一服务的 ``_ranked_hits`` 之后即可。
"""
from __future__ import annotations

import datetime as dt
import hashlib
import math
import re
import sqlite3
import unicodedata
from pathlib import Path
from typing import Any, Iterable, Sequence

from .config import Config

KINDS = ("ai_chat", "wechat", "file", "note")
RRF_K = 60
DEFAULT_TOKEN_BUDGET = 4000
MAX_QUERY_CHARS = 2000
_ENTITY_BY_KIND = {"ai_chat": "conversation", "file": "file", "note": "note"}
_KIND_LABEL = {"ai_chat": "AI对话", "wechat": "微信", "file": "本地文件", "note": "笔记"}


class ContextError(Exception):
    """上下文服务的可预期错误。"""


class BadRequest(ContextError):
    """参数不合法。"""


class NotFound(ContextError):
    """证据或会话不存在。"""


# ---------------------------------------------------------------------------
# 文本与参数工具
# ---------------------------------------------------------------------------


def estimate_tokens(text: str) -> int:
    """对中英混合文本做保守的 token 估算（不依赖具体模型的 tokenizer）。

    中日韩字符按 1 字符约 1 token，其余字符按 4 字符约 1 token。
    这是预算守门，不用于计费。
    """
    if not text:
        return 0
    wide = sum(1 for ch in text if ord(ch) >= 0x2E80)
    other = len(text) - wide
    return max(1, wide + (other + 3) // 4)


def _truncate_to_tokens(text: str, max_tokens: int) -> str:
    if max_tokens <= 0 or not text:
        return ""
    if estimate_tokens(text) <= max_tokens:
        return text
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if estimate_tokens(text[:mid]) <= max_tokens:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo].rstrip()


# 这些是问句里的结构词，不承载检索意图。按长度倒序移除，避免"为什么"被"什么"截断。
_ZH_STOP = (
    "请问一下", "麻烦帮我", "请帮我", "帮我找一下", "帮我查一下", "帮我回忆",
    "我想知道", "我想问", "我想找", "想知道", "还记得吗", "记不记得", "还记不记得",
    "还记得", "回忆一下", "回忆", "找一下", "查一下", "搜一下", "搜索一下", "总结一下", "总结",
    "梳理一下", "梳理", "告诉我", "之前", "以前", "上次", "刚才", "曾经", "先前", "当时", "那天",
    "聊过", "聊到", "聊了", "说过", "提到过", "提到", "提过", "讨论过", "讨论",
    "关于", "有关", "对于", "是什么", "有什么", "有哪些", "是怎么", "什么时候", "怎么样",
    "怎么办", "为什么", "什么", "哪些", "哪个", "哪里", "哪儿", "如何", "怎么", "是否",
    "是不是", "有没有", "能不能", "可不可以", "可以", "一下", "一些", "我们", "你们", "他们",
    "这个", "那个", "这些", "那些", "这样的", "那样的", "的话", "时候", "方面", "以及",
    "或者", "而且", "但是", "因为", "所以", "如果", "然后", "就是", "在吗", "在不在",
)
_ZH_STOP_SORTED = tuple(sorted(_ZH_STOP, key=len, reverse=True))
_EN_STOP = set(
    "a an the is are was were be been being am to of in on at for from with about as by "
    "this that these those it its i me my we our you your they their he she his her them "
    "what which who whom whose when where why how do does did done have has had can could "
    "should would will shall may might must tell remember show find search give please help "
    "chat chats chatted talking talk talked earlier previous previously before recently".split()
)
_ZH_EXTRA_STOP = {
    "我在", "我想", "我要", "你说", "我们", "你们", "他们", "就是", "然后", "所以", "但是",
    "因为", "如果", "这个", "那个", "一个", "一些", "可以", "能不能", "是不是", "有没有",
}
_PARTICLE_SPLIT = re.compile(r"[的了吗呢吧呀啊嘛哦]+")
_CONJ_SPLIT = re.compile(r"(?:以及|或者|而且|但是|因为|所以|如果|然后|就是|和|与|跟|及|或|而|但)")
_PREFIX = re.compile(r"^(?:请问|请|帮我|帮忙|我想|我要|想|要|找|查|帮|把|被|给|让|和|与|跟|里|我们|你们|他们|我|你|他|她|它|咱)+\s*")
_SUFFIX = re.compile(r"(?:呢|吗|啊|吧|呀|嘛|哦|我|你|他|她|它|在|是|有|要|想|的|了)+\s*$")
_ASCII_RE = re.compile(r"[A-Za-z][A-Za-z0-9_.+\-/]*")


def _clean_term(term: str) -> str:
    return (term or "").strip().strip(" \"'“”‘’()（）[]【】<>《》,，.。;；:：!！?？…、\t\r\n")


def _usable_term(term: str) -> bool:
    t = _clean_term(term)
    if not t:
        return False
    if t.lower() in _EN_STOP or t in _ZH_EXTRA_STOP:
        return False
    return len(t) >= 2 or (len(t) == 1 and ord(t) >= 0x3400)


def extract_terms(query: str, max_terms: int = 8) -> list[str]:
    """把自然语言问题切成少量检索词。

    不依赖分词器：保留英文/技术词，移除中文问句结构词，再按助词和连词切开。
    这是启发式，调用方可用显式 ``terms`` 覆盖。
    """
    text = unicodedata.normalize("NFKC", query or "").strip()
    if not text:
        return []
    terms: list[str] = []
    seen: set[str] = set()

    def add(raw: str) -> None:
        t = _clean_term(raw)
        if not _usable_term(t):
            return
        key = t.lower()
        if key in seen:
            return
        seen.add(key)
        terms.append(t)

    for m in _ASCII_RE.finditer(text):
        add(m.group(0).strip("._-+/"))

    cn = _ASCII_RE.sub(" ", text)
    for word in _ZH_STOP_SORTED:
        cn = cn.replace(word, " ")
    cn = _PARTICLE_SPLIT.sub(" ", cn)
    chunks = re.split(r"[^\u4e00-\u9fff]+", cn)
    for raw_chunk in chunks:
        for part in _CONJ_SPLIT.split(raw_chunk):
            original = part.strip()
            c = _SUFFIX.sub("", _PREFIX.sub("", original))
            if len(c) < 2:
                # 不要把"上下文"这类词的开头误当结构词剥掉
                c = original
            if len(c) < 2:
                continue
            if len(c) <= 8:
                add(c)
            else:
                # 没有标点的长片段：用 4 字滑窗召回（FTS trigram 会继续切成 trigram）
                for i in range(0, len(c) - 3, 2):
                    add(c[i:i + 4])
                    if len(terms) >= max_terms:
                        break
            if len(terms) >= max_terms:
                break
        if len(terms) >= max_terms:
            break
    return terms[:max_terms]


def _normalise_terms(terms: Sequence[str] | None) -> list[str] | None:
    if terms is None:
        return None
    if isinstance(terms, str) or not isinstance(terms, (list, tuple)):
        raise BadRequest("terms 必须是字符串数组")
    out: list[str] = []
    seen: set[str] = set()
    for raw in terms:
        if not isinstance(raw, str):
            raise BadRequest("terms 中的每一项必须是字符串")
        t = _clean_term(raw)
        if len(t) > 100:
            raise BadRequest("单个检索词不能超过 100 字符")
        if not t:
            continue
        key = t.lower()
        if key not in seen:
            seen.add(key)
            out.append(t)
        if len(out) >= 12:
            break
    return out


def _parse_date(value: str | None, field: str) -> dt.date | None:
    if value in (None, ""):
        return None
    if not isinstance(value, str):
        raise BadRequest(f"{field} 必须是 YYYY-MM-DD")
    try:
        return dt.date.fromisoformat(value)
    except ValueError as exc:
        raise BadRequest(f"{field} 必须是 YYYY-MM-DD") from exc


def _local_date_from_iso(value: str | None) -> str:
    """把 ISO 时间转成本地日期；解析失败时退回字符串前 10 位。"""
    if not value:
        return ""
    raw = value.strip()
    try:
        parsed = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone()
        return parsed.date().isoformat()
    except ValueError:
        return raw[:10]


def _normalise_source(raw: str | None) -> str:
    r = (raw or "").strip().lower()
    for prefix in ("webchat.", "web."):
        if r.startswith(prefix):
            return r[len(prefix):]
    return r


def _fts_quote(term: str) -> str:
    return '"' + term.replace('"', '""') + '"'


def _placeholders(n: int) -> str:
    return ",".join("?" for _ in range(n))


def _sha8(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8", errors="replace")).hexdigest()[:8]


def _snippet(text: str, term: str, width: int = 48) -> str:
    t = re.sub(r"\s+", " ", text or "").strip()
    if not t:
        return ""
    i = t.lower().find((term or "").lower())
    if i < 0:
        return t[: width * 2] + ("…" if len(t) > width * 2 else "")
    a = max(0, i - width)
    b = min(len(t), i + len(term) + width)
    return (
        ("…" if a else "") + t[a:i] + "【" + t[i:i + len(term)] + "】"
        + t[i + len(term):b] + ("…" if b < len(t) else "")
    )


def _ts_local(ts: Any) -> tuple[str, str]:
    try:
        value = int(ts)
    except (TypeError, ValueError):
        return "", ""
    if value <= 0:
        return "", ""
    local = dt.datetime.fromtimestamp(value).astimezone()
    return local.isoformat(timespec="seconds"), local.date().isoformat()


def _wx_vault_path(chat: str, kind: str, ts: int) -> str:
    """与 wxsearch 的 vault 路径保持一致。"""
    safe = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", chat or "未命名").strip().rstrip(".")[:60] or "未命名"
    sub = "群聊" if kind == "group" else ("私聊" if kind == "direct" else "其他")
    return f"微信/{sub}/{safe}.md"


def _connect_ro(path: Path) -> sqlite3.Connection | None:
    path = Path(path)
    if not path.exists():
        return None
    uri = path.resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    return conn


# ---------------------------------------------------------------------------
# 服务
# ---------------------------------------------------------------------------


class ContextService:
    """只读的统一检索 / 上下文组装 / 证据回源服务。"""

    def __init__(
        self,
        root: str | Path | None = None,
        *,
        brain_db: str | Path | None = None,
        wechat_db: str | Path | None = None,
        wechat_search_db: str | Path | None = None,
        derived_db: str | Path | None = None,
    ):
        self.root = Path(root) if root else Path(__file__).resolve().parent.parent
        data = self.root / "data"
        self.brain_db = Path(brain_db) if brain_db else data / "brain.db"
        self.wechat_db = Path(wechat_db) if wechat_db else data / "wechat" / "wechat.db"
        self.wechat_search_db = (
            Path(wechat_search_db) if wechat_search_db else data / "wechat" / "wechat_search.db"
        )
        self.derived_db = (
            Path(derived_db) if derived_db else data / "full_run_20261222" / "derived.db"
        )

    @classmethod
    def from_config(cls, config: Config) -> "ContextService":
        data = config.data_dir
        return cls(
            config.root,
            brain_db=config.db_path,
            wechat_db=data / "wechat" / "wechat.db",
            wechat_search_db=data / "wechat" / "wechat_search.db",
            derived_db=data / "full_run_20261222" / "derived.db",
        )

    # ------------------------------------------------------------------
    # 公共读接口
    # ------------------------------------------------------------------
    def search(
        self,
        query: str,
        *,
        limit: int = 10,
        sources: Sequence[str] | None = None,
        kinds: Sequence[str] | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        chat: str | None = None,
        sender: str | None = None,
        terms: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        """返回带 evidence_id 的证据摘要，不把完整原文塞进搜索列表。"""
        hits, used_terms, backends, total = self._ranked_hits(
            query, limit=limit, sources=sources, kinds=kinds, date_from=date_from,
            date_to=date_to, chat=chat, sender=sender, terms=terms,
        )
        public = [self._public_hit(h) for h in hits]
        return {
            "query": query,
            "terms": used_terms,
            "count": len(public),
            "candidate_count": total,
            "backends": backends,
            "hits": public,
        }

    def get_context(
        self,
        query: str,
        *,
        token_budget: int = DEFAULT_TOKEN_BUDGET,
        limit: int = 20,
        max_item_tokens: int | None = None,
        sources: Sequence[str] | None = None,
        kinds: Sequence[str] | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        chat: str | None = None,
        sender: str | None = None,
        terms: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        """检索并组装成可直接注入模型提示词的上下文包。"""
        token_budget = _as_int(token_budget, "token_budget", DEFAULT_TOKEN_BUDGET)
        if not 200 <= token_budget <= 50000:
            raise BadRequest("token_budget 必须在 200 到 50000 之间")
        if max_item_tokens is None:
            max_item_tokens = max(200, min(2000, token_budget // 2))
        else:
            max_item_tokens = _as_int(max_item_tokens, "max_item_tokens", max_item_tokens)
            if not 20 <= max_item_tokens <= 20000:
                raise BadRequest("max_item_tokens 必须在 20 到 20000 之间")

        hits, used_terms, backends, total = self._ranked_hits(
            query, limit=limit, sources=sources, kinds=kinds, date_from=date_from,
            date_to=date_to, chat=chat, sender=sender, terms=terms,
        )
        header = (
            "# 个人上下文证据\n"
            f"查询：{query.strip()}\n"
            "说明：以下是从本地原始数据检索到的片段，不是结论。"
            "引用时请保留 [编号] 与 evidence_id；需要核对原文可调用 get_evidence。\n"
        )
        used = estimate_tokens(header)
        if used > token_budget:
            raise BadRequest("token_budget 太小，放不下上下文标题")
        parts: list[str] = [header.rstrip("\n")]
        evidence: list[dict[str, Any]] = []
        truncated = False
        for hit in hits:
            citation = len(evidence) + 1
            title = hit.get("title") or "(无标题)"
            who = hit.get("who") or ""
            stamp = hit.get("timestamp") or ""
            label = _KIND_LABEL.get(hit.get("kind", ""), hit.get("kind", ""))
            meta = " ｜ ".join(x for x in (label, who, stamp) if x)
            item_header = f"\n[{citation}] {title} ｜ {meta}\n证据ID：{hit['evidence_id']}"
            overhead = estimate_tokens(item_header) + 2
            remaining = token_budget - used - overhead
            if remaining < 24:
                truncated = True
                break
            full = (hit.get("text") or "").strip()
            clipped = _truncate_to_tokens(full, min(remaining, max_item_tokens))
            if not clipped:
                truncated = True
                continue
            block = item_header + "\n" + clipped
            # token 估算在拼接处可能差 1，保证总预算不超
            while used + estimate_tokens(block) > token_budget and len(clipped) > 1:
                clipped = _truncate_to_tokens(clipped, max(1, estimate_tokens(clipped) - 1))
                block = item_header + "\n" + clipped
            clipped_flag = clipped != full
            if clipped_flag:
                truncated = True
            parts.append(block)
            used += estimate_tokens(block)
            item = self._public_hit(hit)
            item.update({"citation": citation, "text": clipped, "truncated": clipped_flag})
            evidence.append(item)
        context = "\n".join(parts).rstrip() + "\n"
        if not evidence:
            context += "\n（没有找到相关证据。可以换用更具体的关键词，或先调用 list_sources 查看可用来源。）\n"
        return {
            "query": query,
            "terms": used_terms,
            "context": context,
            "evidence": evidence,
            "evidence_count": len(evidence),
            "candidate_count": total,
            "token_budget": token_budget,
            "estimated_tokens": estimate_tokens(context),
            "truncated": truncated,
            "backends": backends,
        }

    def get_evidence(self, evidence_id: str) -> dict[str, Any]:
        """按 evidence_id 取回完整原文证据。"""
        eid = (evidence_id or "").strip()
        if not eid:
            raise BadRequest("evidence_id 不能为空")
        if eid.startswith("wechat:"):
            return self._get_wechat_evidence(eid)
        if eid.startswith("brain:"):
            return self._get_brain_evidence(eid)
        if eid.startswith("file:") or eid.startswith("note:"):
            return self._get_chunk_evidence(eid)
        raise BadRequest("无法识别的 evidence_id：应以 wechat: / brain: / file: / note: 开头")

    def get_conversation(self, conversation_id: str) -> dict[str, Any]:
        """取回一个 AI 对话的完整元数据与消息列表。"""
        cid = (conversation_id or "").strip()
        if not cid:
            raise BadRequest("conversation_id 不能为空")
        conn = _connect_ro(self.brain_db)
        if conn is None:
            raise NotFound("brain.db 不可用")
        try:
            row = conn.execute(
                "SELECT id, source, platform, title, started_at, updated_at, url, "
                "message_count, markdown_path FROM conversations WHERE id=?", (cid,)
            ).fetchone()
            if not row:
                raise NotFound(f"找不到会话：{cid}")
            msgs = conn.execute(
                "SELECT seq, role, content, created_at FROM messages "
                "WHERE conversation_id=? ORDER BY seq", (cid,)
            ).fetchall()
        finally:
            conn.close()
        conv = dict(row)
        conv["source"] = _normalise_source(conv.get("source"))
        return {
            "conversation": conv,
            "messages": [dict(m) for m in msgs],
        }

    def status(self) -> dict[str, Any]:
        """数据源、覆盖量和可检索性。"""
        out: dict[str, Any] = {
            "generated_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
            "brain": {"available": False},
            "wechat": {"available": False},
            "derived": {"available": False},
            "sources": [],
        }
        conn = _connect_ro(self.brain_db)
        if conn is not None:
            try:
                counts = {
                    "conversations": _scalar(conn, "SELECT COUNT(*) FROM conversations"),
                    "messages": _scalar(conn, "SELECT COUNT(*) FROM messages"),
                    "notes": _scalar(conn, "SELECT COUNT(*) FROM notes"),
                    "files": _scalar(conn, "SELECT COUNT(*) FROM files"),
                    "chunks": _scalar(conn, "SELECT COUNT(*) FROM chunks_fts"),
                }
                out["brain"] = {"available": True, **counts}
                for r in conn.execute(
                    "SELECT source, COUNT(*) AS conversations, COALESCE(SUM(message_count),0) AS messages "
                    "FROM conversations GROUP BY source ORDER BY conversations DESC"
                ):
                    payload = {
                        "source": _normalise_source(r["source"]),
                        "raw_source": r["source"],
                        "kind": "ai_chat",
                        "items": r["conversations"],
                        "messages": r["messages"],
                    }
                    out["sources"].append(payload)
                if counts["notes"]:
                    for r in conn.execute(
                        "SELECT source, COUNT(*) AS n FROM notes GROUP BY source ORDER BY n DESC"
                    ):
                        out["sources"].append({
                            "source": _normalise_source(r["source"]),
                            "kind": "note", "items": r["n"],
                        })
                if counts["files"]:
                    out["sources"].append({
                        "source": "local_files", "kind": "file", "items": counts["files"],
                    })
            finally:
                conn.close()
        wconn = _connect_ro(self.wechat_search_db)
        if wconn is not None:
            try:
                chats = _scalar(wconn, "SELECT COUNT(*) FROM chats_idx") if _has_table(wconn, "chats_idx") else 0
                indexed = _scalar(wconn, "SELECT COUNT(*) FROM msg_fts")
                first_ts, last_ts = "", ""
                if _has_table(wconn, "chats_idx"):
                    row = wconn.execute("SELECT MIN(first_ts), MAX(last_ts) FROM chats_idx").fetchone()
                    if row and row[0] is not None:
                        first_ts, _ = _ts_local(row[0])
                        last_ts, _ = _ts_local(row[1])
                out["wechat"] = {
                    "available": True, "chats": chats, "messages_indexed": indexed,
                    "first": first_ts, "last": last_ts,
                }
                out["sources"].append({
                    "source": "wechat", "kind": "wechat", "items": chats,
                    "messages_indexed": indexed,
                })
            finally:
                wconn.close()
        dconn = _connect_ro(self.derived_db)
        if dconn is not None:
            try:
                out["derived"] = {
                    "available": True,
                    "windows": _scalar(dconn, "SELECT COUNT(*) FROM windows") if _has_table(dconn, "windows") else None,
                    "candidates": _scalar(dconn, "SELECT COUNT(*) FROM candidates") if _has_table(dconn, "candidates") else None,
                }
            finally:
                dconn.close()
        return out

    def list_sources(self) -> dict[str, Any]:
        return self.status()

    # ------------------------------------------------------------------
    # 检索核心
    # ------------------------------------------------------------------
    def _ranked_hits(
        self,
        query: str,
        *,
        limit: int = 10,
        sources: Sequence[str] | None = None,
        kinds: Sequence[str] | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        chat: str | None = None,
        sender: str | None = None,
        terms: Sequence[str] | None = None,
    ) -> tuple[list[dict[str, Any]], list[str], list[str], int]:
        if not isinstance(query, str):
            raise BadRequest("query 必须是字符串")
        query = query.strip()
        if not query:
            raise BadRequest("query 不能为空")
        if len(query) > MAX_QUERY_CHARS:
            raise BadRequest(f"query 不能超过 {MAX_QUERY_CHARS} 字符")
        limit = _as_int(limit, "limit", 10)
        if not 1 <= limit <= 50:
            raise BadRequest("limit 必须在 1 到 50 之间")
        dfrom = _parse_date(date_from, "date_from")
        dto = _parse_date(date_to, "date_to")
        if dfrom and dto and dfrom > dto:
            raise BadRequest("date_from 不能晚于 date_to")
        kinds_n = _norm_filter(kinds, "kinds")
        if kinds_n:
            bad = [k for k in kinds_n if k not in KINDS]
            if bad:
                raise BadRequest("kinds 只能是 ai_chat / wechat / file / note：" + ", ".join(bad))
        sources_n = _norm_filter(sources, "sources")
        if chat is not None and not isinstance(chat, str):
            raise BadRequest("chat 必须是字符串")
        if sender is not None and not isinstance(sender, str):
            raise BadRequest("sender 必须是字符串")
        given_terms = _normalise_terms(terms)
        used_terms = [t for t in (given_terms if given_terms is not None else extract_terms(query))]
        if not used_terms:
            raise BadRequest("无法从查询中提取检索词，请换更具体的关键词或显式传入 terms")
        for t in used_terms:
            if len(t) > 100:
                raise BadRequest("单个检索词不能超过 100 字符")

        kinds_set = set(kinds_n) if kinds_n else set(KINDS)
        sources_set = set(sources_n) if sources_n else None
        want_wechat = "wechat" in kinds_set and (sources_set is None or "wechat" in sources_set)
        brain_kinds = [k for k in _ENTITY_BY_KIND if k in kinds_set]
        if sources_set is not None:
            brain_allowed_raw = self._allowed_brain_sources(sources_set)
        else:
            brain_allowed_raw = None
        want_brain = bool(brain_kinds) and (brain_allowed_raw is None or bool(brain_allowed_raw))

        per_term = min(60, max(20, limit * 3))
        scores: dict[str, float] = {}
        best: dict[str, dict[str, Any]] = {}
        backends: list[str] = []
        # 每个检索词 → 各后端的候选列表；后面按该词的候选规模做稀有词加权
        term_lists: dict[str, list[list[dict[str, Any]]]] = {t: [] for t in used_terms}

        if want_brain:
            conn = _connect_ro(self.brain_db)
            if conn is not None:
                try:
                    backends.append("brain")
                    for term in used_terms:
                        term_lists[term].append(self._search_brain(
                            conn, term, per_term, set(brain_kinds), brain_allowed_raw,
                            dfrom, dto,
                        ))
                finally:
                    conn.close()
        if want_wechat:
            conn = _connect_ro(self.wechat_search_db)
            if conn is not None:
                try:
                    backends.append("wechat")
                    for term in used_terms:
                        term_lists[term].append(
                            self._search_wechat(conn, term, per_term, dfrom, dto, chat, sender)
                        )
                finally:
                    conn.close()

        for term in used_terms:
            lists = [lst for lst in term_lists[term] if lst]
            if not lists:
                continue
            distinct = {h["evidence_id"] for lst in lists for h in lst}
            # 常见词（候选多）权重低，稀有词权重高；避免 ChatGPT 这类泛词淹没具体话题
            weight = 1.0 / math.sqrt(max(1, len(distinct)))
            for rows in lists:
                for rank, h in enumerate(rows, 1):
                    eid = h["evidence_id"]
                    scores[eid] = (
                        scores.get(eid, 0.0)
                        + weight * _author_weight(h) / (RRF_K + rank)
                    )
                    if eid not in best:
                        best[eid] = h

        ordered = sorted(
            best.values(),
            key=lambda h: (h.get("timestamp") or "", h.get("evidence_id") or ""),
            reverse=True,
        )
        ordered.sort(key=lambda h: scores[h["evidence_id"]], reverse=True)
        total = len(ordered)
        selected = ordered[:limit]
        for i, h in enumerate(selected, 1):
            h["rank"] = i
            h["score"] = round(scores[h["evidence_id"]], 6)
        return selected, used_terms, backends, total

    def _allowed_brain_sources(self, sources: set[str]) -> set[str]:
        out: set[str] = set()
        for s in sources:
            if s == "wechat":
                continue
            if s in ("deepseek", "chatgpt", "gemini", "claude"):
                out.add(f"webchat.{s}")
                if s == "claude":
                    out.add("claude_code")
            elif s.startswith("webchat.") or s.startswith("web."):
                out.add(s)
            else:
                out.add(s)
        return out

    def _search_brain(
        self,
        conn: sqlite3.Connection,
        term: str,
        limit: int,
        kinds: set[str],
        allowed_raw_sources: set[str] | None,
        dfrom: dt.date | None,
        dto: dt.date | None,
    ) -> list[dict[str, Any]]:
        entities = [_ENTITY_BY_KIND[k] for k in kinds if k in _ENTITY_BY_KIND]
        if not entities:
            return []
        where = ["entity_type IN (" + _placeholders(len(entities)) + ")"]
        args: list[Any] = list(entities)
        if allowed_raw_sources is not None:
            where.append("source IN (" + _placeholders(len(allowed_raw_sources)) + ")")
            args.extend(sorted(allowed_raw_sources))
        if dfrom:
            where.append("substr(created_at,1,10) >= ?")
            args.append(dfrom.isoformat())
        if dto:
            where.append("substr(created_at,1,10) <= ?")
            args.append(dto.isoformat())
        base_cols = "rowid, entity_type, entity_id, title, source, created_at, ordinal, text"
        if len(term) >= 3:
            sql = (
                f"SELECT {base_cols} FROM chunks_fts WHERE chunks_fts MATCH ? AND "
                + " AND ".join(where) + " ORDER BY rank LIMIT ?"
            )
            rows = conn.execute(sql, [_fts_quote(term), *args, limit]).fetchall()
        else:
            sql = (
                f"SELECT {base_cols}, "
                "(length(text)-length(replace(lower(text), lower(?), ''))) AS occ "
                "FROM chunks_fts WHERE (instr(lower(text), lower(?)) > 0 OR instr(lower(title), lower(?)) > 0) AND "
                + " AND ".join(where) + " ORDER BY occ DESC, rowid DESC LIMIT ?"
            )
            rows = conn.execute(sql, [term, term, term, *args, limit]).fetchall()
        out: list[dict[str, Any]] = []
        for row in rows:
            hit = self._brain_hit(conn, row, term)
            if hit is not None:
                out.append(hit)
        return out

    def _brain_hit(self, conn: sqlite3.Connection, row: sqlite3.Row, term: str) -> dict[str, Any] | None:
        etype = row["entity_type"]
        eid = row["entity_id"]
        ordinal = _int_or_none(row["ordinal"])
        text = row["text"] or ""
        source = _normalise_source(row["source"])
        common: dict[str, Any] = {
            "snippet": _snippet(text, term),
            "text": text,
            "chars": len(text),
            "source": source,
            "origin_source": row["source"] or "",
            "timestamp": row["created_at"] or "",
            "title": row["title"] or "",
        }
        if etype == "conversation":
            conv = conn.execute(
                "SELECT platform, source, title, started_at, url, markdown_path FROM conversations WHERE id=?",
                (eid,),
            ).fetchone()
            msg = None
            if ordinal is not None:
                msg = conn.execute(
                    "SELECT role, created_at FROM messages WHERE conversation_id=? AND seq=?",
                    (eid, ordinal),
                ).fetchone()
            role = msg["role"] if msg else "unknown"
            timestamp = (msg["created_at"] if msg else None) or (conv["started_at"] if conv else None) or row["created_at"] or ""
            common.update({
                "evidence_id": f"brain:{eid}#{ordinal if ordinal is not None else 0}",
                "kind": "ai_chat",
                "source": _normalise_source(conv["source"] if conv else row["source"]),
                "origin_source": conv["source"] if conv else row["source"],
                "title": (conv["title"] if conv else None) or row["title"] or "",
                "platform": conv["platform"] if conv else source,
                "timestamp": timestamp,
                "date": _local_date_from_iso(timestamp),
                "who": _role_label(role),
                "role": role,
                "url": conv["url"] if conv else "",
                "markdown": conv["markdown_path"] if conv else "",
                "locator": {"conversation_id": eid, "seq": ordinal},
            })
            return common
        if etype == "file":
            f = conn.execute("SELECT name, path, mtime FROM files WHERE id=?", (eid,)).fetchone()
            timestamp = (f["mtime"] if f else None) or row["created_at"] or ""
            common.update({
                "evidence_id": f"file:{eid}#{ordinal or 0}:{_sha8(text)}",
                "kind": "file",
                "title": (f["name"] if f else None) or row["title"] or "",
                "path": f["path"] if f else "",
                "timestamp": timestamp,
                "date": _local_date_from_iso(timestamp),
                "who": "",
                "role": "",
                "locator": {"file_id": eid, "ordinal": ordinal},
            })
            return common
        if etype == "note":
            n = conn.execute("SELECT title, created_at, url, markdown_path FROM notes WHERE id=?", (eid,)).fetchone()
            timestamp = row["created_at"] or (n["created_at"] if n else "") or ""
            common.update({
                "evidence_id": f"note:{eid}#{ordinal or 0}:{_sha8(text)}",
                "kind": "note",
                "title": (n["title"] if n else None) or row["title"] or "",
                "timestamp": timestamp,
                "date": _local_date_from_iso(timestamp),
                "who": "",
                "role": "",
                "url": n["url"] if n else "",
                "markdown": n["markdown_path"] if n else "",
                "locator": {"note_id": eid, "ordinal": ordinal},
            })
            return common
        return None

    def _search_wechat(
        self,
        conn: sqlite3.Connection,
        term: str,
        limit: int,
        dfrom: dt.date | None,
        dto: dt.date | None,
        chat: str | None,
        sender: str | None,
    ) -> list[dict[str, Any]]:
        where: list[str] = []
        args: list[Any] = []
        if len(term) >= 3:
            where.append("msg_fts MATCH ?")
            args.append(_fts_quote(term))
        else:
            where.append("instr(lower(text), lower(?)) > 0")
            args.append(term)
        if dfrom:
            start = dt.datetime.combine(dfrom, dt.time.min).astimezone()
            where.append("CAST(ts AS INTEGER) >= ?")
            args.append(int(start.timestamp()))
        if dto:
            end = dt.datetime.combine(dto + dt.timedelta(days=1), dt.time.min).astimezone()
            where.append("CAST(ts AS INTEGER) < ?")
            args.append(int(end.timestamp()))
        if chat:
            where.append("chat LIKE ? ESCAPE '\\'")
            args.append("%" + _escape_like(chat) + "%")
        if sender:
            where.append("sender LIKE ? ESCAPE '\\'")
            args.append("%" + _escape_like(sender) + "%")
        cols = "rowid, text, chat, kind, ts, sender, role"
        order = "ORDER BY rank" if len(term) >= 3 else "ORDER BY CAST(ts AS INTEGER) DESC"
        sql = f"SELECT {cols} FROM msg_fts WHERE " + " AND ".join(where) + f" {order} LIMIT ?"
        rows = conn.execute(sql, [*args, limit]).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            ts = _int_or_none(r["ts"]) or 0
            stamp, date = _ts_local(ts)
            role = r["role"] or ""
            chatname = r["chat"] or ""
            out.append({
                "evidence_id": f"wechat:{r['rowid']}",
                "kind": "wechat",
                "source": "wechat",
                "origin_source": "wechat",
                "title": chatname,
                "text": r["text"] or "",
                "chars": len(r["text"] or ""),
                "snippet": _snippet(r["text"] or "", term),
                "timestamp": stamp,
                "date": date,
                "who": "我" if role == "me" else (r["sender"] or ""),
                "role": role,
                "sender": r["sender"] or "",
                "vault": _wx_vault_path(chatname, "group" if r["kind"] == "group" else "direct", ts),
                "locator": {"message_id": r["rowid"], "chat": chatname, "sender": r["sender"] or ""},
            })
        return out

    # ------------------------------------------------------------------
    # 证据回源
    # ------------------------------------------------------------------
    def _get_wechat_evidence(self, eid: str) -> dict[str, Any]:
        try:
            msg_id = int(eid.split(":", 1)[1])
        except (ValueError, IndexError) as exc:
            raise BadRequest("wechat evidence_id 格式应为 wechat:<数字 message_id>") from exc
        wconn = _connect_ro(self.wechat_search_db)
        rconn = _connect_ro(self.wechat_db)
        try:
            meta = None
            if wconn is not None:
                meta = wconn.execute(
                    "SELECT rowid, chat, kind, ts, sender, role FROM msg_fts WHERE rowid=?", (msg_id,)
                ).fetchone()
            raw = None
            if rconn is not None:
                raw = rconn.execute(
                    "SELECT id, wxid, ts, sender_name, kind, text FROM messages WHERE id=?", (msg_id,)
                ).fetchone()
            chat = (meta["chat"] if meta else None) or ""
            kind = (meta["kind"] if meta else None) or (raw["kind"] if raw else "")
            ts_val = (meta["ts"] if meta else None) or (raw["ts"] if raw else 0)
            stamp, date = _ts_local(ts_val)
            if raw is None and meta is None:
                raise NotFound(f"找不到微信消息：{msg_id}")
            text = (raw["text"] if raw else None)
            if text is None:
                text = ""
            role = meta["role"] if meta else ""
            sender = (meta["sender"] if meta else None) or (raw["sender_name"] if raw else "") or ""
            chat_kind = ""
            if wconn is not None:
                cr = wconn.execute("SELECT kind FROM chats_idx WHERE name=?", (chat,)).fetchone() if chat else None
                if cr:
                    chat_kind = cr["kind"] or ""
            return {
                "evidence_id": f"wechat:{msg_id}",
                "kind": "wechat",
                "source": "wechat",
                "title": chat,
                "text": text,
                "chars": len(text),
                "timestamp": stamp,
                "date": date,
                "who": "我" if role == "me" else sender,
                "role": role,
                "sender": sender,
                "vault": _wx_vault_path(chat, chat_kind or kind, int(ts_val or 0)),
                "locator": {"message_id": msg_id, "chat": chat, "sender": sender},
            }
        finally:
            if wconn is not None:
                wconn.close()
            if rconn is not None:
                rconn.close()

    def _get_brain_evidence(self, eid: str) -> dict[str, Any]:
        rest = eid[len("brain:"):]
        if "#" not in rest:
            raise BadRequest("brain evidence_id 格式应为 brain:<conversation_id>#<seq>")
        cid, seq_raw = rest.rsplit("#", 1)
        try:
            seq = int(seq_raw)
        except ValueError as exc:
            raise BadRequest("brain evidence_id 的 # 后必须是消息序号") from exc
        conn = _connect_ro(self.brain_db)
        if conn is None:
            raise NotFound("brain.db 不可用")
        try:
            m = conn.execute(
                "SELECT id, conversation_id, seq, role, content, created_at FROM messages "
                "WHERE conversation_id=? AND seq=?", (cid, seq)
            ).fetchone()
            if not m:
                raise NotFound(f"找不到消息：{eid}")
            c = conn.execute(
                "SELECT id, source, platform, title, started_at, url, markdown_path FROM conversations WHERE id=?",
                (cid,),
            ).fetchone()
        finally:
            conn.close()
        role = m["role"] or "unknown"
        timestamp = m["created_at"] or (c["started_at"] if c else "") or ""
        return {
            "evidence_id": eid,
            "kind": "ai_chat",
            "source": _normalise_source(c["source"] if c else ""),
            "origin_source": c["source"] if c else "",
            "title": (c["title"] if c else "") or "",
            "platform": c["platform"] if c else "",
            "text": m["content"] or "",
            "chars": len(m["content"] or ""),
            "timestamp": timestamp,
            "date": _local_date_from_iso(timestamp),
            "who": _role_label(role),
            "role": role,
            "url": c["url"] if c else "",
            "markdown": c["markdown_path"] if c else "",
            "locator": {"conversation_id": cid, "seq": seq},
        }

    def _get_chunk_evidence(self, eid: str) -> dict[str, Any]:
        prefix, rest = eid.split(":", 1)
        if prefix not in ("file", "note") or "#" not in rest:
            raise BadRequest("chunk evidence_id 格式应为 file:<id>#<ordinal>:<hash> 或 note:...")
        entity_id, tail = rest.rsplit("#", 1)
        if ":" not in tail:
            raise BadRequest("chunk evidence_id 缺少片段哈希")
        ordinal_raw, hash8 = tail.rsplit(":", 1)
        try:
            ordinal = int(ordinal_raw)
        except ValueError as exc:
            raise BadRequest("chunk evidence_id 的 ordinal 必须是整数") from exc
        conn = _connect_ro(self.brain_db)
        if conn is None:
            raise NotFound("brain.db 不可用")
        try:
            etype = "file" if prefix == "file" else "note"
            rows = conn.execute(
                "SELECT rowid, entity_type, entity_id, title, source, created_at, ordinal, text "
                "FROM chunks_fts WHERE entity_type=? AND entity_id=? AND CAST(ordinal AS INTEGER)=?",
                (etype, entity_id, ordinal),
            ).fetchall()
            match = None
            for row in rows:
                if _sha8(row["text"] or "").startswith(hash8):
                    match = row
                    break
            if match is None:
                raise NotFound(f"找不到证据片段：{eid}")
            if etype == "file":
                f = conn.execute("SELECT name, path, mtime FROM files WHERE id=?", (entity_id,)).fetchone()
                timestamp = (f["mtime"] if f else None) or match["created_at"] or ""
                return {
                    "evidence_id": eid, "kind": "file", "source": _normalise_source(match["source"]),
                    "title": (f["name"] if f else None) or match["title"] or "",
                    "text": match["text"] or "", "chars": len(match["text"] or ""),
                    "path": f["path"] if f else "", "timestamp": timestamp,
                    "date": _local_date_from_iso(timestamp), "who": "", "role": "",
                    "locator": {"file_id": entity_id, "ordinal": ordinal},
                }
            n = conn.execute("SELECT title, created_at, url, markdown_path FROM notes WHERE id=?", (entity_id,)).fetchone()
            timestamp = match["created_at"] or (n["created_at"] if n else "") or ""
            return {
                "evidence_id": eid, "kind": "note", "source": _normalise_source(match["source"]),
                "title": (n["title"] if n else None) or match["title"] or "",
                "text": match["text"] or "", "chars": len(match["text"] or ""),
                "timestamp": timestamp, "date": _local_date_from_iso(timestamp),
                "who": "", "role": "", "url": n["url"] if n else "",
                "markdown": n["markdown_path"] if n else "",
                "locator": {"note_id": entity_id, "ordinal": ordinal},
            }
        finally:
            conn.close()

    @staticmethod
    def _public_hit(hit: dict[str, Any]) -> dict[str, Any]:
        out = {k: v for k, v in hit.items() if k != "text"}
        out["chars"] = hit.get("chars") or len(hit.get("text") or "")
        return out


def _role_label(role: str | None) -> str:
    return {"user": "我", "assistant": "AI", "system": "系统", "contact": "对方"}.get(role or "", role or "")


def _author_weight(hit: dict[str, Any]) -> float:
    """个人上下文里优先用户本人的话；其他人的消息仍保留，但权重略低。"""
    kind = hit.get("kind")
    if kind == "ai_chat":
        return 1.0 if hit.get("role") == "user" else 0.8
    if kind == "wechat":
        return 1.0 if hit.get("role") == "me" else 0.75
    return 1.0


def _as_int(value: Any, field: str, default: int) -> int:
    if value is None:
        return default
    if isinstance(value, bool):
        raise BadRequest(f"{field} 必须是整数")
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise BadRequest(f"{field} 必须是整数") from exc


def _int_or_none(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _norm_filter(value: Sequence[str] | str | None, field: str) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple)):
        raise BadRequest(f"{field} 必须是字符串数组")
    out: list[str] = []
    for v in value:
        if not isinstance(v, str):
            raise BadRequest(f"{field} 的每一项必须是字符串")
        v = v.strip().lower()
        if v and v not in out:
            out.append(v)
    if len(out) > 30:
        raise BadRequest(f"{field} 最多 30 项")
    return out


def _escape_like(s: str) -> str:
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _scalar(conn: sqlite3.Connection, sql: str) -> int:
    row = conn.execute(sql).fetchone()
    return int(row[0]) if row and row[0] is not None else 0


def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type IN ('table','view') AND name=? LIMIT 1", (name,)
    ).fetchone() is not None
