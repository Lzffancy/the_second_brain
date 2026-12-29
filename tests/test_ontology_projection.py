"""购车样本：模拟抽取结果 -> 回源校验 -> 真实建库 -> 五种只读投影。

这里验证的是本体实例如何被消费，不验证 LLM 如何从原文产生实例。
测试内附加的状态表代表 v1 尚未提供的正式语义字段，不写生产库。
"""
from __future__ import annotations

import contextlib
import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from ontology import validate
from pipeline import build_final_ontology as final
from pipeline.extract_ontology import normalize_window, thread_to_markdown

OLD, MID, NOW = "2025-12-20", "2026-11-20", "2026-12-24"
TOPIC = "换车决策"
SELF, FRIEND = "person:self", "person:fixture_zhang"
SCOPE, FUND = "本次购车", "reserve:fixture"
DEFER = "我先不换车，因为要给买房留60万元。"
HOUSE = "我要给买房留60万元，这笔钱不用于换车。"
PROJECT = "房子暂缓，那60万元改留给项目，还是不能用于购车。"
ASK = "100万元的车现在适合买了吗？"
ADVICE = "长途选车先看座椅，动力排在后面。"
RESPONSE = "我同意舒适性重要，动力怎么排我还没决定。"


def assertion(index, text, kind, *, start=None, end=None, status="current"):
    return {
        "assertion_type": kind, "text": text, "topics": [TOPIC], "status": status,
        "epistemic": "self_stated", "adoption_level": "endorsed", "confidence": "high",
        "valid_from": start, "valid_to": end,
        "evidence": [{"m": f"m{index}", "quote": text}],
    }


class PurchaseFixture:
    def __init__(self, root):
        self.root = root
        self.threads = []
        (root / "data" / "wechat").mkdir(parents=True)
        with closing(sqlite3.connect(root / "data" / "brain.db")) as db, db:
            db.execute("CREATE TABLE messages(conversation_id TEXT, seq INTEGER, role TEXT, content TEXT, PRIMARY KEY(conversation_id, seq))")
        with closing(sqlite3.connect(root / "data" / "wechat" / "wechat.db")) as db, db:
            db.execute("CREATE TABLE messages(id INTEGER PRIMARY KEY, text TEXT)")

    def add(self, name, date, texts, assertions, *, with_friend=False):
        metas = {}
        for i, text in enumerate(texts):
            stamp = f"{date}T10:{i:02}:00+08:00"
            other = with_friend and i == 0
            if with_friend:
                ref = f"wechat:{701 + i}"
                with closing(sqlite3.connect(self.root / "data" / "wechat" / "wechat.db")) as db, db:
                    db.execute("INSERT INTO messages VALUES (?,?)", (701 + i, text))
            else:
                ref = f"brain:{name}#{i}"
                with closing(sqlite3.connect(self.root / "data" / "brain.db")) as db, db:
                    db.execute("INSERT INTO messages VALUES (?,?,?,?)", (name, i, "user", text))
            metas[f"m{i}"] = {
                "ref": ref, "who": "other" if other else "me",
                "speaker": "other_human" if other else "self", "time": stamp, "text": text,
            }
        window = {
            "window_id": name, "date": date, "source_type": "direct" if with_friend else "ai_chat",
            "conv_id": name, "wxid": "fixture_zhang" if with_friend else None,
            "chat": "张三" if with_friend else "AI 对话（虚构）",
        }
        branches = [{
            "title": "张三的建议", "branch_type": "elaboration", "owner": "other",
            "summary": "张三建议长途选车先看座椅", "relation_to_main": "同一次选车讨论",
            "spans": [{"start": "m0", "end": "m0"}],
            "evidence": [{"m": "m0", "quote": texts[0]}],
        }] if with_friend else []
        data = {"threads": [{
            "title": name, "thread_kind": "thought", "topics": ["购车" if with_friend else TOPIC],
            "projects": [], "confidence": "high", "spans": [{"start": "m0", "end": f"m{len(texts)-1}"}],
            "branches": branches, "assertions": assertions,
        }]}
        threads, issues = normalize_window(window, data, metas)
        if issues or len(threads) != 1:
            raise AssertionError((name, issues))
        self.threads.extend(threads)
        return [a["id"] for a in threads[0]["assertions"]]

    def build(self):
        seen = set(), set(), set()
        for i, thread in enumerate(self.threads):
            md = self.root / f"thread-{i}.md"
            md.write_text(thread_to_markdown(thread), encoding="utf-8")
            with patch.object(validate, "ROOT", self.root):
                issues = validate.validate_file(md, *seen)
            if issues:
                raise AssertionError(issues)
        full, review, feedback, out = (self.root / x for x in ("threads.jsonl", "review.json", "feedback.json", "out"))
        full.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in self.threads), encoding="utf-8")
        review.write_text(json.dumps({
            "topics": {"candidates": [{"rid": "fixture", "canonical": TOPIC, "members": [TOPIC, "购车"]}]},
            "projects": {"candidates": []}, "persons": {"alias_candidates": []},
        }), encoding="utf-8")
        feedback.write_text(json.dumps({"decisions": {"fixture": {"decision": "accept"}}}), encoding="utf-8")
        with patch.multiple(final, FULL=full, REVIEW=review, FEEDBACK=feedback, OUT=out), contextlib.redirect_stdout(io.StringIO()):
            if final.main() != 0:
                raise AssertionError("本体构建失败")
        return out / "ontology.db"


class PurchaseViews:
    """本体 SQL 查询样式：无原文关键词猜测，无 LLM。"""
    def __init__(self, db):
        self.db = db
        self.topic_id = db.execute("SELECT entity_id FROM entity_aliases WHERE kind='topic' AND raw_label=?", (TOPIC,)).fetchone()[0]

    def memory(self):
        return list(self.db.execute("""
          SELECT a.assertion_type, t.date, e.source_ref, e.quote
            FROM thread_topics tt JOIN threads t USING(thread_id) JOIN assertions a USING(thread_id)
            JOIN assertion_evidence ae ON ae.assertion_id=a.id JOIN evidence e ON e.id=ae.evidence_id
           WHERE tt.entity_id=? AND a.assertion_type IN ('decision','question') AND a.speaker='self' AND e.speaker='self'
           ORDER BY t.date, e.source_ref
        """, (self.topic_id,)))

    def knowledge(self):
        own = list(self.db.execute("""
          SELECT a.assertion_type, a.epistemic, e.source_ref, e.quote FROM assertion_topics ats
            JOIN assertions a ON a.id=ats.assertion_id JOIN assertion_evidence ae ON ae.assertion_id=a.id
            JOIN evidence e ON e.id=ae.evidence_id
           WHERE ats.entity_id=? AND a.assertion_type IN ('decision','preference') AND a.speaker='self' AND e.speaker='self'
           ORDER BY a.as_of
        """, (self.topic_id,)))
        other = list(self.db.execute("""
          SELECT e.source_ref, e.quote FROM thread_topics tt JOIN branches b USING(thread_id)
            JOIN json_each(b.evidence_ids_json) j JOIN evidence e ON e.id=j.value
           WHERE tt.entity_id=? AND b.owner='other' AND e.speaker='other_human'
        """, (self.topic_id,)))
        return own, other

    def social(self, person):
        return list(self.db.execute("""
          SELECT p.id, p.canonical_name, e.source_ref, e.quote FROM thread_topics tt
            JOIN thread_participants tp USING(thread_id) JOIN entities p ON p.id=tp.entity_id
            JOIN branches b USING(thread_id) JOIN json_each(b.evidence_ids_json) j JOIN evidence e ON e.id=j.value
           WHERE tt.entity_id=? AND p.id=? AND p.id<>? AND p.kind='person'
             AND b.owner='other' AND e.speaker='other_human'
             AND (SELECT COUNT(*) FROM thread_participants sibling WHERE sibling.thread_id=tt.thread_id AND sibling.entity_id<>?)=1
        """, (self.topic_id, person, SELF, SELF)))

    def states(self, date, *, subject=SELF, scope=SCOPE, object_id=FUND):
        rows = self.db.execute("""
          SELECT s.property, s.value, e.source_ref FROM fixture_states s
            JOIN assertions a ON a.id=s.assertion_id JOIN assertion_evidence ae ON ae.assertion_id=a.id
            JOIN evidence e ON e.id=ae.evidence_id
           WHERE s.subject=? AND s.scope=? AND s.object_id=?
             AND a.valid_from<=? AND a.as_of<=? AND (a.valid_to IS NULL OR a.valid_to>?)
             AND a.status='current' AND a.speaker='self' AND a.epistemic='self_stated' AND e.speaker='self'
           ORDER BY s.property, s.value, e.source_ref
        """, (subject, scope, object_id, date, date, date))
        grouped = {}
        for prop, value, ref in rows:
            grouped.setdefault(prop, {}).setdefault(json.loads(value), []).append(ref)
        return grouped

    def evolution(self, before, after):
        previous, latest = self.states(before), self.states(after)
        result = {}
        for prop in sorted(previous.keys() & latest.keys()):
            if len(previous[prop]) == len(latest[prop]) == 1:
                old, new = next(iter(previous[prop])), next(iter(latest[prop]))
                result[prop] = (old, new, previous[prop][old], latest[prop][new])
        return result


class OntologyProjectionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.fixture = PurchaseFixture(Path(tmp.name))
        self.fixture.add("old", OLD, [DEFER, HOUSE], [
            assertion(0, DEFER, "decision", status="occurred"),
            assertion(1, HOUSE, "profile_fact", start=OLD, end=NOW),
        ])
        self.fixture.add("today", NOW, [PROJECT, ASK], [
            assertion(0, PROJECT, "profile_fact", start=NOW), assertion(1, ASK, "question"),
        ])

    def query(self):
        db = sqlite3.connect(self.fixture.build())
        self.addCleanup(db.close)
        self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        return db, PurchaseViews(db)

    def add_chat(self):
        self.fixture.add("chat", MID, [ADVICE, RESPONSE], [assertion(1, RESPONSE, "preference")], with_friend=True)

    def bind_states(self, db):
        # 这是明确给定的类型化测试输入，不用从“那笔”猜同一性。
        db.execute("CREATE TEMP TABLE fixture_states(assertion_id, subject, scope, object_id, property, value)")
        for thread, purpose in zip(self.fixture.threads[:2], ("买房", "项目"), strict=True):
            aid = next(a["id"] for a in thread["assertions"] if a["assertion_type"] == "profile_fact")
            self.bind(db, aid, {"purpose": purpose, "amount_cny": 600000, "usable_for_purchase": False})

    @staticmethod
    def bind(db, aid, values, *, subject=SELF, scope=SCOPE, object_id=FUND):
        db.executemany("INSERT INTO fixture_states VALUES (?,?,?,?,?,?)", [
            (aid, subject, scope, object_id, key, json.dumps(value, ensure_ascii=False)) for key, value in values.items()
        ])

    def test_memory_orders_decision_and_question_with_source_refs(self):
        _, views = self.query()
        self.assertEqual(views.memory(), [("decision", OLD, "brain:old#0", DEFER), ("question", NOW, "brain:today#1", ASK)])

    def test_knowledge_separates_my_decision_and_response_from_advice(self):
        self.add_chat()
        _, views = self.query()
        self.assertEqual(views.knowledge(), ([
            ("decision", "self_stated", "brain:old#0", DEFER),
            ("preference", "self_stated", "wechat:702", RESPONSE),
        ], [("wechat:701", ADVICE)]))

    def test_profile_respects_date_scope_subject_and_resource_while_budget_is_unknown(self):
        db, views = self.query()
        self.bind_states(db)
        self.assertEqual(views.states(OLD)["purpose"], {"买房": ["brain:old#1"]})
        self.assertEqual(views.states(NOW), {
            "purpose": {"项目": ["brain:today#0"]}, "amount_cny": {600000: ["brain:today#0"]},
            "usable_for_purchase": {False: ["brain:today#0"]},
        })
        self.assertEqual(views.states(NOW, subject=FRIEND), {})
        self.assertEqual(views.states(NOW, scope="其他购车"), {})
        self.assertEqual(views.states(NOW, object_id="reserve:other"), {})
        self.assertNotIn("purchase_budget_cny", views.states(NOW))

    def test_profile_keeps_overlapping_conflict_instead_of_last_write_wins(self):
        quote = "这60万元可以拿来买车。"
        date = "2026-12-25"
        aid, = self.fixture.add("conflict", date, [quote], [assertion(0, quote, "profile_fact", start=date)])
        db, views = self.query()
        self.bind_states(db)
        self.bind(db, aid, {"usable_for_purchase": True})
        self.assertEqual(views.states(NOW)["usable_for_purchase"], {False: ["brain:today#0"]})
        self.assertEqual(views.states(date)["usable_for_purchase"], {
            False: ["brain:today#0"], True: ["brain:conflict#0"],
        })
        self.assertNotIn("usable_for_purchase", views.evolution(OLD, date))

    def test_evolution_compares_only_same_resource_and_preserves_unchanged_fields(self):
        db, views = self.query()
        self.bind_states(db)
        self.assertEqual(views.evolution(OLD, NOW), {
            "purpose": ("买房", "项目", ["brain:old#1"], ["brain:today#0"]),
            "amount_cny": (600000, 600000, ["brain:old#1"], ["brain:today#0"]),
            "usable_for_purchase": (False, False, ["brain:old#1"], ["brain:today#0"]),
        })
        db.execute("UPDATE fixture_states SET object_id='reserve:separate' WHERE assertion_id IN "
                   "(SELECT id FROM assertions WHERE as_of=?)", (NOW,))
        self.assertEqual(views.evolution(OLD, NOW), {})

    def test_social_does_not_invent_person_without_chat(self):
        db, views = self.query()
        self.assertEqual(views.social(FRIEND), [])
        self.assertEqual(list(db.execute("SELECT id FROM entities WHERE kind='person'")), [(SELF,)])

    def test_social_finds_contact_and_original_advice_not_ai_or_self(self):
        self.add_chat()
        db, views = self.query()
        self.assertEqual(views.social(FRIEND), [(FRIEND, "张三", "wechat:701", ADVICE)])
        self.assertEqual(views.social(SELF), [])
        self.assertEqual(views.social("person:assistant"), [])
        self.assertEqual(list(db.execute("SELECT DISTINCT predicate FROM relation_edges WHERE subject=?", (FRIEND,))), [("participates_in",)])


if __name__ == "__main__":
    unittest.main()
