"""Demo 1 纵向切片测试：统一检索 → 证据回源 → 上下文包 → HTTP / MCP 接口。

全部在临时目录里构造最小的 brain.db + wechat 库，不碰真实数据。
"""
from __future__ import annotations

import datetime as dt
import json
import sqlite3
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from brain.config import Config
from brain.context import (
    BadRequest, ContextService, NotFound, estimate_tokens, extract_terms,
)
from brain.db import Store
from brain.mcp_server import handle_message
from brain.models import Conversation, FileRef, Message, Note
from brain.pipeline import Pipeline
from brain.server import make_server


def make_config(root: Path) -> Config:
    return Config({
        "project": {"data_dir": "data", "vault_dir": "vault", "inbox_dir": "inbox"},
        "files": {"roots": [], "doc_extensions": ["md", "txt"], "media_extensions": [],
                  "exclude_dirs": [], "exclude_names": []},
        "adapters": {k: {"enabled": False} for k in (
            "codex", "claude_code", "workbuddy", "inbox", "local_files",
            "webingest", "webchat", "wechat",
        )},
        "browser": {}, "search": {"limit": 10}, "review": {"days": 7},
    }, root)


class ContextApiTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.config = make_config(self.root)
        self.store = Store(self.config.db_path)
        self.pipe = Pipeline(self.config, self.store)

        self.pipe.handle_conversation(Conversation(
            source="codex", platform="Codex", source_id="c1", title="知识库想法",
            started_at="2026-08-01T10:00:00+08:00", updated_at="2026-08-01T10:05:00+08:00",
            messages=[
                Message(role="user", content="我想做一个个人知识库，把散落在各处的 AI 对话收集起来，统一成一个可以开放 API 的上下文层。"),
                Message(role="assistant", content="可以先从原始证据的归一化和检索做起，再给 Agent 提供工具。"),
            ],
        ))
        self.pipe.handle_conversation(Conversation(
            source="webchat.deepseek", platform="DeepSeek", source_id="d1", title="第二大脑讨论",
            started_at="2026-08-02T11:00:00+08:00", updated_at="2026-08-02T11:05:00+08:00",
            url="https://chat.deepseek.com/a/chat/s/test",
            messages=[
                Message(role="user", content="我准备做第二大脑，让任何 Agent 都能使用我的个人上下文。"),
                Message(role="assistant", content="关键是数据要能找得到、带出处、随时可调用。"),
            ],
        ))
        self.pipe.handle_note(Note(
            source="inbox", platform="手动投递", source_id="phone-note.md", title="手机笔记：想去徒步",
            content="国庆想去五台山徒步，两天强度。也想试试南太行。",
            created_at="2026-08-18T09:00:00+08:00",
        ))
        self.pipe.handle_file(FileRef(
            source="local_files", platform="本地文件", source_id="f1", path=r"C:\tmp\学习计划.md",
            name="学习计划.md", ext="md", size=100, mtime="2026-09-01T10:00:00+08:00",
            sha256="abc", summary="上下文工程学习计划", text="今年系统学习上下文工程与 RAG 评测方法。",
        ))
        self.store.close()

        self._make_wechat()
        self.service = ContextService(self.root)

    def tearDown(self):
        try:
            self.store.close()
        except Exception:
            pass
        self._tmp.cleanup()

    def _make_wechat(self):
        out = self.root / "data" / "wechat"
        out.mkdir(parents=True, exist_ok=True)
        local_noon = dt.datetime(2026, 8, 20, 12, 0).astimezone()
        ts = int(local_noon.timestamp())
        w = sqlite3.connect(out / "wechat.db")
        w.executescript("""
            CREATE TABLE chats (wxid TEXT PRIMARY KEY, name TEXT, kind TEXT, alias TEXT,
                                msg_count INTEGER, text_count INTEGER, first_ts INTEGER, last_ts INTEGER);
            CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, wxid TEXT, ts INTEGER,
                sender_wxid TEXT, sender_name TEXT, local_type INTEGER, kind TEXT, text TEXT,
                db_file TEXT, local_id INTEGER, server_id INTEGER);
        """)
        w.execute("INSERT INTO chats VALUES ('wx_a','朋友甲','direct','a',2,2,?,?)", (ts, ts))
        w.execute("INSERT INTO messages(id,wxid,ts,sender_wxid,sender_name,local_type,kind,text) "
                  "VALUES (101,'wx_a',?, 'me','我',1,'text',?)",
                  (ts, "我上次去五台山徒步是国庆，走了两天。"))
        w.execute("INSERT INTO messages(id,wxid,ts,sender_wxid,sender_name,local_type,kind,text) "
                  "VALUES (102,'wx_a',?, 'wx_b','朋友甲',1,'text',?)",
                  (ts, "第二大脑这个项目，可以先用微信里的原话做评测。"))
        w.commit()
        w.close()

        s = sqlite3.connect(out / "wechat_search.db")
        s.executescript("""
            CREATE TABLE chats_idx (wxid TEXT PRIMARY KEY, name TEXT, kind TEXT, msg_count INT,
                                    first_ts INT, last_ts INT);
            CREATE VIRTUAL TABLE msg_fts USING fts5(
                text, chat, wxid UNINDEXED, kind UNINDEXED, ts UNINDEXED,
                sender UNINDEXED, role UNINDEXED, tokenize='trigram');
        """)
        s.execute("INSERT INTO chats_idx VALUES ('wx_a','朋友甲','direct',2,?,?)", (ts, ts))
        s.execute("INSERT INTO msg_fts(rowid,text,chat,wxid,kind,ts,sender,role) VALUES "
                  "(101,?, '朋友甲','wx_a','text',?,'我','me')",
                  ("我上次去五台山徒步是国庆，走了两天。", ts))
        s.execute("INSERT INTO msg_fts(rowid,text,chat,wxid,kind,ts,sender,role) VALUES "
                  "(102,?, '朋友甲','wx_a','text',?, '朋友甲','other')",
                  ("第二大脑这个项目，可以先用微信里的原话做评测。", ts))
        s.commit()
        s.close()
        self.wx_ts = ts
        self.wx_date = local_noon.date().isoformat()

    # ---- 检索 ---------------------------------------------------------
    def test_unified_search_and_filters(self):
        r = self.service.search("第二大脑", limit=10)
        self.assertEqual(r["terms"], ["第二大脑"])
        self.assertIn("brain", r["backends"])
        self.assertIn("wechat", r["backends"])
        kinds = {h["kind"] for h in r["hits"]}
        self.assertEqual({"ai_chat", "wechat"}, kinds)
        self.assertTrue(any(h["source"] == "deepseek" for h in r["hits"]))

        only_wx = self.service.search("第二大脑", kinds=["wechat"])
        self.assertTrue(only_wx["hits"])
        self.assertTrue(all(h["kind"] == "wechat" for h in only_wx["hits"]))
        self.assertEqual(only_wx["hits"][0]["evidence_id"], "wechat:102")

        only_ds = self.service.search("第二大脑", sources=["deepseek"])
        self.assertTrue(only_ds["hits"])
        self.assertTrue(all(h["source"] == "deepseek" for h in only_ds["hits"]))
        self.assertEqual(only_ds["hits"][0]["kind"], "ai_chat")
        self.assertTrue(only_ds["hits"][0]["evidence_id"].startswith("brain:"))
        self.assertEqual(only_ds["backends"], ["brain"])

        wx_date = self.service.search("五台山", kinds=["wechat"], date_from=self.wx_date, date_to=self.wx_date)
        self.assertEqual([h["evidence_id"] for h in wx_date["hits"]], ["wechat:101"])
        self.assertFalse(self.service.search("五台山", kinds=["wechat"], date_from="2026-08-21")["hits"])
        self.assertEqual(
            [h["evidence_id"] for h in self.service.search("五台山", kinds=["wechat"], chat="朋友")["hits"]],
            ["wechat:101"],
        )
        self.assertFalse(self.service.search("五台山", kinds=["wechat"], sender="朋友甲")["hits"])

        note = self.service.search("五台山", kinds=["note"])
        self.assertEqual(note["hits"][0]["kind"], "note")
        file_hit = self.service.search("上下文工程", kinds=["file"])
        self.assertEqual(file_hit["hits"][0]["kind"], "file")
        self.assertTrue(file_hit["hits"][0]["path"].endswith("学习计划.md"))

    def test_terms_natural_language_and_short_query(self):
        terms = extract_terms("我之前在 ChatGPT 里关于第二大脑的想法是什么？")
        self.assertIn("第二大脑", terms)
        self.assertIn("ChatGPT", terms)
        self.assertIn("想法", terms)
        self.assertIn("上下文", extract_terms("上下文"))
        self.assertEqual(extract_terms("   "), [])
        r = self.service.search("我之前在 ChatGPT 里关于第二大脑的想法是什么？", limit=10)
        self.assertTrue(any(h["kind"] == "wechat" for h in r["hits"]))
        self.assertTrue(any(h["kind"] == "ai_chat" for h in r["hits"]))
        # 2 字词 ≤2 字走 LIKE/instr 回退
        short = self.service.search("徒步", limit=10)
        self.assertTrue(short["hits"])
        self.assertTrue(any(h["kind"] == "wechat" for h in short["hits"]))
        with self.assertRaises(BadRequest):
            self.service.search("   ")
        with self.assertRaises(BadRequest):
            self.service.search("x", kinds=["bogus"])
        with self.assertRaises(BadRequest):
            self.service.search("x", date_from="2026-13-01")

    # ---- 上下文与证据 --------------------------------------------------
    def test_context_budget_and_get_evidence(self):
        ctx = self.service.get_context("第二大脑", token_budget=600, limit=10)
        self.assertTrue(ctx["evidence"])
        self.assertLessEqual(ctx["estimated_tokens"], 600)
        self.assertEqual(ctx["estimated_tokens"], estimate_tokens(ctx["context"]))
        self.assertIn("[1]", ctx["context"])
        self.assertIn(ctx["evidence"][0]["evidence_id"], ctx["context"])
        self.assertIn("不是结论", ctx["context"])
        first = ctx["evidence"][0]
        full = self.service.get_evidence(first["evidence_id"])
        self.assertEqual(full["kind"], first["kind"])
        self.assertGreaterEqual(len(full["text"]), len(first["text"]))

        tiny = self.service.get_context("第二大脑", token_budget=200, limit=10, max_item_tokens=20)
        self.assertLessEqual(tiny["estimated_tokens"], 200)
        self.assertTrue(tiny["truncated"])
        with self.assertRaises(BadRequest):
            self.service.get_context("第二大脑", token_budget=50)

        for kind_query, kind in (("五台山", "wechat"), ("上下文工程", "file"),
                                 ("国庆想去五台山", "note")):
            hits = self.service.search(kind_query, kinds=[kind])["hits"]
            ev = self.service.get_evidence(hits[0]["evidence_id"])
            self.assertEqual(ev["kind"], kind)
            self.assertEqual(ev["evidence_id"], hits[0]["evidence_id"])
        brain_hit = self.service.search("个人知识库", kinds=["ai_chat"])["hits"][0]
        ev = self.service.get_evidence(brain_hit["evidence_id"])
        self.assertEqual(ev["kind"], "ai_chat")
        self.assertIn("个人知识库", ev["text"])
        self.assertEqual(ev["role"], "user")
        conv = self.service.get_conversation(ev["locator"]["conversation_id"])
        self.assertEqual(len(conv["messages"]), 2)
        self.assertEqual(conv["messages"][0]["role"], "user")
        with self.assertRaises(NotFound):
            self.service.get_evidence("wechat:99999")
        with self.assertRaises(BadRequest):
            self.service.get_evidence("nope:1")

    def test_status_reports_all_sources(self):
        st = self.service.status()
        self.assertTrue(st["brain"]["available"])
        self.assertEqual(st["brain"]["conversations"], 2)
        self.assertTrue(st["wechat"]["available"])
        self.assertEqual(st["wechat"]["chats"], 1)
        self.assertEqual(st["wechat"]["messages_indexed"], 2)
        self.assertFalse(st["derived"]["available"])
        self.assertEqual({x["source"] for x in st["sources"]}, {"codex", "deepseek", "local_files", "inbox", "wechat"})


class TransportTest(unittest.TestCase):
    def setUp(self):
        self.api = ContextApiTest("test_unified_search_and_filters")
        self.api.setUp()
        self.token = "test-secret-token"
        self.server = make_server(self.api.service, "127.0.0.1", 0, self.token)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.api.tearDown()

    def _call(self, method, path, body=None, token=True):
        headers = {}
        data = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if token:
            headers["Authorization"] = "Bearer " + self.token
        req = urllib.request.Request(self.base + path, data=data, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def test_http_routes_auth_search_context_evidence(self):
        with urllib.request.urlopen(self.base + "/health", timeout=10) as resp:
            health = json.loads(resp.read().decode("utf-8"))
        self.assertTrue(health["ok"])
        self.assertTrue(health["auth_required"])
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(urllib.request.Request(
                self.base + "/v1/search", data=json.dumps({"query": "第二大脑"}).encode(),
                headers={"Content-Type": "application/json"}, method="POST"), timeout=10)
        self.assertEqual(cm.exception.code, 401)

        status, data = self._call("POST", "/v1/search", {"query": "第二大脑", "limit": 5})
        self.assertEqual(status, 200)
        self.assertTrue(data["hits"])
        self.assertIn("evidence_id", data["hits"][0])
        status, ctx = self._call("POST", "/v1/context", {
            "query": "第二大脑", "token_budget": 500, "limit": 4,
        })
        self.assertEqual(status, 200)
        self.assertIn("context", ctx)
        self.assertLessEqual(ctx["estimated_tokens"], 500)
        eid = ctx["evidence"][0]["evidence_id"]
        status, ev = self._call("GET", "/v1/evidence?id=" + urllib.parse.quote(eid, safe=""))
        self.assertEqual(status, 200)
        self.assertEqual(ev["evidence_id"], eid)
        status, sources = self._call("GET", "/v1/sources")
        self.assertEqual(status, 200)
        self.assertIn("wechat", {x["source"] for x in sources["sources"]})
        with self.assertRaises(urllib.error.HTTPError) as bad:
            self._call("POST", "/v1/search", {"query": "第二大脑", "limit": 999})
        self.assertEqual(bad.exception.code, 400)

    def test_mcp_protocol_smoke(self):
        init = handle_message(self.api.service, {
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                       "clientInfo": {"name": "test", "version": "1"}},
        })
        self.assertEqual(init["result"]["protocolVersion"], "2025-06-18")
        self.assertIn("tools", init["result"]["capabilities"])
        self.assertIsNone(handle_message(self.api.service, {
            "jsonrpc": "2.0", "method": "notifications/initialized",
        }))
        listed = handle_message(self.api.service, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        names = {t["name"] for t in listed["result"]["tools"]}
        self.assertEqual(names, {"search", "get_context", "get_evidence", "get_conversation", "list_sources"})

        called = handle_message(self.api.service, {
            "jsonrpc": "2.0", "id": 3, "method": "tools/call",
            "params": {"name": "get_context", "arguments": {"query": "第二大脑", "token_budget": 500}},
        })
        result = called["result"]
        self.assertFalse(result["isError"])
        self.assertEqual(result["structuredContent"]["query"], "第二大脑")
        self.assertIn("第二大脑", result["content"][0]["text"])
        eid = result["structuredContent"]["evidence"][0]["evidence_id"]

        ev = handle_message(self.api.service, {
            "jsonrpc": "2.0", "id": 4, "method": "tools/call",
            "params": {"name": "get_evidence", "arguments": {"evidence_id": eid}},
        })
        self.assertFalse(ev["result"]["isError"])
        self.assertEqual(ev["result"]["structuredContent"]["evidence_id"], eid)
        bad_tool = handle_message(self.api.service, {
            "jsonrpc": "2.0", "id": 5, "method": "tools/call",
            "params": {"name": "get_context", "arguments": {"query": "第二大脑", "limit": 999}},
        })
        self.assertTrue(bad_tool["result"]["isError"])
        missing = handle_message(self.api.service, {"jsonrpc": "2.0", "id": 6, "method": "bogus"})
        self.assertEqual(missing["error"]["code"], -32601)
        self.assertIsNone(handle_message(self.api.service, {"jsonrpc": "2.0", "method": "notifications/anything"}))


if __name__ == "__main__":
    unittest.main()
