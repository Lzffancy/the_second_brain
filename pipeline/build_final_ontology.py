#!/usr/bin/env python
"""把 full_v1 的窗口级本体实例 + 小批审阅通过的实体归并，固化为最终 ontology v1。

输出 data/ontology/final_v1/：
  - ontology.db          规范化 SQLite（entities / aliases / threads / assertions / evidence / 关系表）
  - entities.jsonl       规范实体：Person / Topic / Project
  - threads_normalized.jsonl  每线程的实体引用（便于程序消费）
  - summary.json         数量、映射与完整性检查

不修改 data/ontology/full_v1 的任何原始抽取结果；证据仍以原 quote 为准。
"""
from __future__ import annotations

import collections
import datetime as dt
import hashlib
import json
import re
import sqlite3
import unicodedata
from pathlib import Path
from typing import Any, Iterable

ROOT = Path(__file__).resolve().parents[1]
FULL = ROOT / "data" / "ontology" / "full_v1" / "threads.jsonl"
REVIEW = ROOT / "data" / "ontology" / "entity_review_v1" / "review_data.json"
FEEDBACK = ROOT / "data" / "ontology" / "entity_review_v1" / "feedback_auto.json"
OUT = ROOT / "data" / "ontology" / "final_v1"


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    with path.open(encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def norm_label(s: str) -> str:
    s = unicodedata.normalize("NFKC", s or "").strip().lower()
    return re.sub(r"\s+", " ", s)


class DSU:
    def __init__(self, keys: Iterable[str]):
        self.p = {k: k for k in keys}

    def find(self, x: str) -> str:
        while self.p[x] != x:
            self.p[x] = self.p[self.p[x]]
            x = self.p[x]
        return x

    def union(self, a: str, b: str) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[rb] = ra


def _eid(kind: str, name: str) -> str:
    h = hashlib.sha1(f"{kind}:{name}".encode("utf-8")).hexdigest()[:12]
    return f"{kind}_{h}"


def build_label_registry(
    counts: collections.Counter[str],
    kind: str,
    reviewed_clusters: list[dict[str, Any]],
    skip_norm_keys: set[str] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, str], dict[str, str], dict[str, Any]]:
    """把 raw label 归并成规范实体。

    只合并两类：审阅通过的候选组；NFKC/大小写/空白归一化后完全相同的标签。
    不靠 LLM 在正式层再做语义扩写。
    """
    labels = list(counts)
    dsu = DSU(labels)
    by_norm: dict[str, list[str]] = collections.defaultdict(list)
    for label in labels:
        by_norm[norm_label(label)].append(label)
    for group in by_norm.values():
        if skip_norm_keys and norm_label(group[0]) in skip_norm_keys:
            continue
        for other in group[1:]:
            dsu.union(group[0], other)

    accepted_members: dict[str, str] = {}
    for c in reviewed_clusters:
        raw_members = [m["label"] if isinstance(m, dict) else m for m in c["members"]]
        members = [m for m in raw_members if m in counts]
        if len(members) >= 2:
            for m in members[1:]:
                dsu.union(members[0], m)
            for m in members:
                accepted_members[m] = c["canonical"]

    groups: dict[str, list[str]] = collections.defaultdict(list)
    for label in labels:
        groups[dsu.find(label)].append(label)

    entities: list[dict[str, Any]] = []
    raw_to_id: dict[str, str] = {}
    raw_to_canonical: dict[str, str] = {}
    merged_groups = 0
    normalized_only_groups = 0
    for members in groups.values():
        members = sorted(members, key=lambda x: (-counts[x], x))
        accepted_here = [m for m in members if m in accepted_members]
        if accepted_here:
            # 选 canonical 本身在组内、且组内被接受成员最多的那个 canonical。
            cand_counts = collections.Counter(accepted_members[m] for m in accepted_here)
            canonical = max(cand_counts, key=lambda x: (cand_counts[x], counts.get(x, 0), x))
            mapping_type = "reviewed_merge" if len(members) > 1 else "raw"
        elif len(members) > 1:
            canonical = members[0]
            mapping_type = "normalized_merge"
        else:
            canonical = members[0]
            mapping_type = "raw"
        if mapping_type == "reviewed_merge":
            merged_groups += 1
        elif mapping_type == "normalized_merge":
            normalized_only_groups += 1
        ent_id = _eid(kind, canonical)
        aliases = [m for m in members if m != canonical]
        entities.append({
            "id": ent_id, "kind": kind, "canonical_name": canonical,
            "aliases": aliases, "status": mapping_type,
            "meta": {
                "raw_labels": members, "raw_label_count": len(members),
                "usage_count": sum(counts[m] for m in members),
            },
        })
        for m in members:
            raw_to_id[m] = ent_id
            raw_to_canonical[m] = canonical

    entities.sort(key=lambda x: (-x["meta"]["usage_count"], x["canonical_name"]))
    info = {
        "raw_labels": len(labels),
        "canonical_entities": len(entities),
        "reviewed_merge_groups": merged_groups,
        "normalized_merge_groups": normalized_only_groups,
        "labels_merged_by_review": sum(1 for m in labels if m in accepted_members),
    }
    return entities, raw_to_id, raw_to_canonical, info


def main(*, full=None, review_path=None, feedback_path=None, out=None) -> int:
    out = OUT if out is None else out
    out.mkdir(parents=True, exist_ok=True)
    threads = read_jsonl(FULL if full is None else full)
    review = json.loads((REVIEW if review_path is None else review_path).read_text(encoding="utf-8"))
    feedback = json.loads((FEEDBACK if feedback_path is None else feedback_path).read_text(encoding="utf-8"))
    decisions = feedback.get("decisions", {})

    def is_accept(rid: str) -> bool:
        return (decisions.get(rid) or {}).get("decision") == "accept"

    topic_clusters = [c for c in review["topics"]["candidates"] if is_accept(c["rid"])]
    project_clusters = [c for c in review["projects"]["candidates"] if is_accept(c["rid"])]

    # ---- label inventories：topic 同时来自 thread 与 assertion；project 来自 thread ----
    topic_counts: collections.Counter[str] = collections.Counter()
    project_counts: collections.Counter[str] = collections.Counter()
    for t in threads:
        topic_counts.update(t.get("topics") or [])
        project_counts.update(t.get("projects") or [])
        for a in t.get("assertions") or []:
            topic_counts.update(a.get("topics") or [])

    topic_entities, topic_raw_to_id, topic_raw_to_canonical, topic_info = build_label_registry(
        topic_counts, "topic", topic_clusters,
        # 大小写归一化会把 ReAct(推理范式) 和 React(框架)、KM/Km 误并；这两个 key 不做机械合并。
        skip_norm_keys={"react", "km"})
    project_entities, project_raw_to_id, project_raw_to_canonical, project_info = build_label_registry(
        project_counts, "project", project_clusters)

    # ---- Person：来自一对一微信参与者（wxid）。群聊房间不是 Person，filehelper 不是人。 ----
    person_names: dict[str, collections.Counter[str]] = collections.defaultdict(collections.Counter)
    person_threads: dict[str, list[str]] = collections.defaultdict(list)
    non_person: dict[str, str] = {}
    sessions: dict[str, dict[str, Any]] = {}
    for t in threads:
        sid = t.get("session_id")
        if sid:
            rec = sessions.setdefault(sid, {
                "session_id": sid, "source_type": t.get("source_type"),
                "name": t.get("source_name") or "", "thread_count": 0,
            })
            rec["thread_count"] += 1
        if t.get("source_type") != "wechat_direct":
            continue
        for p in t.get("participants") or []:
            if p == "self":
                continue
            if p == "filehelper" or p.endswith("@chatroom"):
                non_person[p] = "文件传输助手（系统工具），不是自然人" if p == "filehelper" else "群聊房间 ID，不是自然人"
                continue
            person_names[p][t.get("source_name") or p] += 1
            if t["id"] not in person_threads[p]:
                person_threads[p].append(t["id"])

    person_entities: list[dict[str, Any]] = [{
        "id": "person:self", "kind": "person", "canonical_name": "我", "aliases": [],
        "status": "fixed", "meta": {"role": "self"},
    }]
    for wxid, names in sorted(person_names.items(), key=lambda kv: (-sum(kv[1].values()), kv[0])):
        canonical = names.most_common(1)[0][0]
        aliases = [n for n, _ in names.most_common()[1:]]
        person_entities.append({
            "id": "person:" + wxid, "kind": "person", "canonical_name": canonical,
            "aliases": aliases, "status": "wxid_grouped",
            "meta": {"wxid": wxid, "thread_count": len(person_threads.get(wxid, [])),
                     "display_names": [n for n, _ in names.most_common()]},
        })
    # 审阅通过的别名候选（Invisible ↔ 林浩鹏）
    for a in review["persons"]["alias_candidates"]:
        if a["rid"] in decisions and decisions[a["rid"]].get("decision") == "accept":
            for pe in person_entities:
                if pe["id"] == a["person_id"] and a["proposed_name"] not in pe["aliases"]:
                    pe["aliases"].append(a["proposed_name"])
                    pe["meta"]["alias_evidence"] = {
                        "thread_id": a["thread_id"], "assertion_id": a["assertion_id"],
                        "quote": a.get("quote"),
                    }
                    break

    # ---- write normalized JSONL ----
    entities = person_entities + topic_entities + project_entities
    topic_by_id = {e["id"]: e for e in topic_entities}
    project_by_id = {e["id"]: e for e in project_entities}
    person_by_id = {e["id"]: e for e in person_entities}
    with (out / "entities.jsonl").open("w", encoding="utf-8") as fh:
        for e in entities:
            fh.write(json.dumps(e, ensure_ascii=False) + "\n")

    # ---- SQLite ----
    db_path = out / "ontology.db"
    if db_path.exists():
        db_path.unlink()
    con = sqlite3.connect(db_path)
    con.executescript("""
    PRAGMA journal_mode=WAL;
    CREATE TABLE entities (
      id TEXT PRIMARY KEY, kind TEXT NOT NULL, canonical_name TEXT NOT NULL,
      aliases_json TEXT NOT NULL, status TEXT NOT NULL, meta_json TEXT NOT NULL
    );
    CREATE TABLE entity_aliases (
      kind TEXT NOT NULL, raw_label TEXT NOT NULL, entity_id TEXT NOT NULL,
      mapping_type TEXT NOT NULL, PRIMARY KEY (kind, raw_label)
    );
    CREATE TABLE threads (
      thread_id TEXT PRIMARY KEY, window_id TEXT, source_type TEXT, session_id TEXT,
      source_name TEXT, title TEXT, date TEXT, assertion_count INTEGER,
      evidence_count INTEGER, branch_count INTEGER, spans_json TEXT,
      confidence TEXT, time_confidence TEXT, thread_kind TEXT,
      topic_ids_json TEXT, project_ids_json TEXT, person_ids_json TEXT
    );
    CREATE TABLE thread_topics (
      thread_id TEXT NOT NULL, entity_id TEXT NOT NULL, raw_labels_json TEXT NOT NULL,
      PRIMARY KEY (thread_id, entity_id)
    );
    CREATE TABLE thread_projects (
      thread_id TEXT NOT NULL, entity_id TEXT NOT NULL, raw_labels_json TEXT NOT NULL,
      PRIMARY KEY (thread_id, entity_id)
    );
    CREATE TABLE thread_participants (
      thread_id TEXT NOT NULL, entity_id TEXT NOT NULL, raw_names_json TEXT NOT NULL,
      PRIMARY KEY (thread_id, entity_id)
    );
    CREATE TABLE assertions (
      id TEXT PRIMARY KEY, thread_id TEXT NOT NULL, assertion_type TEXT, text TEXT,
      speaker TEXT, epistemic TEXT, adoption_level TEXT, status TEXT,
      event_time TEXT, valid_from TEXT, valid_to TEXT, as_of TEXT,
      stability TEXT, confidence TEXT, topics_json TEXT, evidence_ids_json TEXT,
      informed_by_json TEXT
    );
    CREATE TABLE assertion_topics (
      assertion_id TEXT NOT NULL, entity_id TEXT NOT NULL,
      PRIMARY KEY (assertion_id, entity_id)
    );
    CREATE TABLE evidence (
      id TEXT PRIMARY KEY, thread_id TEXT NOT NULL, source_ref TEXT, speaker TEXT,
      time TEXT, quote TEXT
    );
    CREATE TABLE assertion_evidence (
      assertion_id TEXT NOT NULL, evidence_id TEXT NOT NULL,
      PRIMARY KEY (assertion_id, evidence_id)
    );
    CREATE TABLE branches (
      id TEXT PRIMARY KEY, thread_id TEXT NOT NULL, title TEXT, branch_type TEXT,
      owner TEXT, summary TEXT, relation_to_main TEXT,
      spans_json TEXT, evidence_ids_json TEXT
    );
    CREATE TABLE reference_passages (
      id TEXT PRIMARY KEY, thread_id TEXT NOT NULL, source_kind TEXT, model TEXT,
      source_ref TEXT, title TEXT, excerpt TEXT, time TEXT
    );
    CREATE TABLE sessions (
      session_id TEXT PRIMARY KEY, source_type TEXT, name TEXT, thread_count INTEGER
    );
    CREATE TABLE exclusions (
      raw_participant TEXT PRIMARY KEY, reason TEXT
    );
    CREATE INDEX idx_entities_kind ON entities(kind);
    CREATE INDEX idx_aliases_entity ON entity_aliases(entity_id);
    CREATE INDEX idx_thread_topics_entity ON thread_topics(entity_id);
    CREATE INDEX idx_thread_projects_entity ON thread_projects(entity_id);
    CREATE INDEX idx_thread_participants_entity ON thread_participants(entity_id);
    CREATE VIEW relation_edges AS
      SELECT 'thread:' || thread_id AS subject, 'about_topic' AS predicate,
             entity_id AS object, thread_id AS source_thread_id
        FROM thread_topics
      UNION ALL
      SELECT 'thread:' || thread_id, 'about_project', entity_id, thread_id FROM thread_projects
      UNION ALL
      SELECT entity_id, 'participates_in', 'thread:' || thread_id, thread_id FROM thread_participants
      UNION ALL
      SELECT 'assertion:' || assertion_id, 'supported_by', 'evidence:' || evidence_id,
             NULL FROM assertion_evidence;
    """)
    con.executemany("INSERT INTO entities VALUES (?,?,?,?,?,?)", [
        (e["id"], e["kind"], e["canonical_name"], json.dumps(e["aliases"], ensure_ascii=False),
         e["status"], json.dumps(e["meta"], ensure_ascii=False)) for e in entities
    ])
    alias_rows = []
    for kind, raw_to_id in (("topic", topic_raw_to_id), ("project", project_raw_to_id)):
        for raw, eid in raw_to_id.items():
            alias_rows.append((kind, raw, eid, "mapped"))
    con.executemany("INSERT INTO entity_aliases VALUES (?,?,?,?)", alias_rows)
    con.executemany("INSERT INTO sessions VALUES (?,?,?,?)", [
        (r["session_id"], r["source_type"], r["name"], r["thread_count"]) for r in sessions.values()
    ])
    con.executemany("INSERT INTO exclusions VALUES (?,?)", list(non_person.items()))

    # ---- thread-level normalized references, and relational rows ----
    counts = collections.Counter()
    normalized_rows = []
    thread_rows = []
    assertion_rows = []
    assertion_topic_rows = []
    evidence_rows = []
    assertion_evidence_rows = []
    branch_rows = []
    reference_rows = []
    thread_topic_rows = []
    thread_project_rows = []
    thread_participant_rows = []
    for t in threads:
        tid = t["id"]
        # topics: group raw labels by canonical entity id
        tgroups: dict[str, set[str]] = collections.defaultdict(set)
        for raw in t.get("topics") or []:
            tgroups[topic_raw_to_id[raw]].add(raw)
        pgroups: dict[str, set[str]] = collections.defaultdict(set)
        for raw in t.get("projects") or []:
            pgroups[project_raw_to_id[raw]].add(raw)
        # persons: self + direct other participant(s); group room IDs excluded
        participants: dict[str, set[str]] = {"person:self": {"我"}}
        if t.get("source_type") == "wechat_direct":
            for p in t.get("participants") or []:
                if p == "self":
                    continue
                pid = "person:" + p
                if pid not in person_by_id:
                    continue
                participants.setdefault(pid, set()).add(t.get("source_name") or p)
        topic_ids = sorted(tgroups)
        project_ids = sorted(pgroups)
        person_ids = sorted(participants)
        date = (t.get("spans") or [{}])[0].get("start", "")[:10]
        thread_rows.append((
            tid, t.get("window_id"), t.get("source_type"), t.get("session_id"),
            t.get("source_name"), t.get("title"), date,
            len(t.get("assertions") or []), len(t.get("evidence") or []), len(t.get("branches") or []),
            json.dumps(t.get("spans") or [], ensure_ascii=False), t.get("confidence"),
            t.get("time_confidence"), t.get("thread_kind"),
            json.dumps(topic_ids), json.dumps(project_ids), json.dumps(person_ids),
        ))
        for eid, raws in tgroups.items():
            thread_topic_rows.append((tid, eid, json.dumps(sorted(raws), ensure_ascii=False)))
        for eid, raws in pgroups.items():
            thread_project_rows.append((tid, eid, json.dumps(sorted(raws), ensure_ascii=False)))
        for pid, names in participants.items():
            thread_participant_rows.append((tid, pid, json.dumps(sorted(names), ensure_ascii=False)))
        # assertions and evidence
        for e in t.get("evidence") or []:
            evidence_rows.append((e["id"], tid, e.get("source_ref"), e.get("speaker"), e.get("time"), e.get("quote")))
        for b in t.get("branches") or []:
            branch_rows.append((
                b["id"], tid, b.get("title"), b.get("branch_type"), b.get("owner"),
                b.get("summary"), b.get("relation_to_main"),
                json.dumps(b.get("spans") or [], ensure_ascii=False),
                json.dumps(b.get("evidence_ids") or [], ensure_ascii=False),
            ))
        for r in t.get("reference_passages") or []:
            reference_rows.append((
                r["id"], tid, r.get("source_kind"), r.get("model"), r.get("source_ref"),
                r.get("title"), r.get("excerpt"), r.get("time"),
            ))
        for a in t.get("assertions") or []:
            aid = a["id"]
            assertion_rows.append((
                aid, tid, a.get("assertion_type"), a.get("text"), a.get("speaker"),
                a.get("epistemic"), a.get("adoption_level"), a.get("status"),
                a.get("event_time"), a.get("valid_from"), a.get("valid_to"), a.get("as_of"),
                a.get("stability"), a.get("confidence"),
                json.dumps(a.get("topics") or [], ensure_ascii=False),
                json.dumps(a.get("evidence_ids") or [], ensure_ascii=False),
                json.dumps(a.get("informed_by") or [], ensure_ascii=False),
            ))
            for raw in a.get("topics") or []:
                assertion_topic_rows.append((aid, topic_raw_to_id[raw]))
            for eid in a.get("evidence_ids") or []:
                assertion_evidence_rows.append((aid, eid))
        normalized_rows.append({
            "id": tid, "title": t.get("title"), "date": date,
            "source_type": t.get("source_type"), "source_name": t.get("source_name"),
            "persons": [{"id": pid, "name": person_by_id[pid]["canonical_name"],
                         "raw_names": sorted(participants[pid])} for pid in person_ids],
            "topics": [{"id": eid, "name": topic_by_id[eid]["canonical_name"],
                        "raw_labels": sorted(tgroups[eid])} for eid in topic_ids],
            "projects": [{"id": eid, "name": project_by_id[eid]["canonical_name"],
                          "raw_labels": sorted(pgroups[eid])} for eid in project_ids],
        })
        counts["thread_topic_links"] += len(tgroups)
        counts["thread_project_links"] += len(pgroups)
        counts["thread_person_links"] += len(participants)

    # assertion_topics dedupe (same assertion can list duplicate topic labels -> same entity)
    assertion_topic_rows = list(dict.fromkeys(assertion_topic_rows))
    assertion_evidence_rows = list(dict.fromkeys(assertion_evidence_rows))
    con.executemany("INSERT INTO threads VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", thread_rows)
    con.executemany("INSERT INTO thread_topics VALUES (?,?,?)", thread_topic_rows)
    con.executemany("INSERT INTO thread_projects VALUES (?,?,?)", thread_project_rows)
    con.executemany("INSERT INTO thread_participants VALUES (?,?,?)", thread_participant_rows)
    con.executemany("INSERT INTO assertions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", assertion_rows)
    con.executemany("INSERT INTO assertion_topics VALUES (?,?)", assertion_topic_rows)
    con.executemany("INSERT INTO evidence VALUES (?,?,?,?,?,?)", evidence_rows)
    con.executemany("INSERT INTO assertion_evidence VALUES (?,?)", assertion_evidence_rows)
    con.executemany("INSERT INTO branches VALUES (?,?,?,?,?,?,?,?,?)", branch_rows)
    con.executemany("INSERT INTO reference_passages VALUES (?,?,?,?,?,?,?,?)", reference_rows)
    con.commit()
    with (out / "threads_normalized.jsonl").open("w", encoding="utf-8") as fh:
        for row in normalized_rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    # ---- integrity checks ----
    q = lambda sql: con.execute(sql).fetchone()[0]
    checks = {
        "threads": q("SELECT COUNT(*) FROM threads"),
        "entities_total": q("SELECT COUNT(*) FROM entities"),
        "topic_entities": q("SELECT COUNT(*) FROM entities WHERE kind='topic'"),
        "project_entities": q("SELECT COUNT(*) FROM entities WHERE kind='project'"),
        "person_entities": q("SELECT COUNT(*) FROM entities WHERE kind='person'"),
        "assertions": q("SELECT COUNT(*) FROM assertions"),
        "evidence": q("SELECT COUNT(*) FROM evidence"),
        "thread_topics": q("SELECT COUNT(*) FROM thread_topics"),
        "thread_projects": q("SELECT COUNT(*) FROM thread_projects"),
        "thread_participants": q("SELECT COUNT(*) FROM thread_participants"),
        "assertion_topics": q("SELECT COUNT(*) FROM assertion_topics"),
        "assertion_evidence": q("SELECT COUNT(*) FROM assertion_evidence"),
        "sessions": q("SELECT COUNT(*) FROM sessions"),
        "alias_rows": q("SELECT COUNT(*) FROM entity_aliases"),
        "branches": q("SELECT COUNT(*) FROM branches"),
        "reference_passages": q("SELECT COUNT(*) FROM reference_passages"),
    }
    orphan = {
        "thread_topics_no_entity": q("SELECT COUNT(*) FROM thread_topics x LEFT JOIN entities e ON x.entity_id=e.id WHERE e.id IS NULL"),
        "thread_projects_no_entity": q("SELECT COUNT(*) FROM thread_projects x LEFT JOIN entities e ON x.entity_id=e.id WHERE e.id IS NULL"),
        "thread_participants_no_entity": q("SELECT COUNT(*) FROM thread_participants x LEFT JOIN entities e ON x.entity_id=e.id WHERE e.id IS NULL"),
        "assertion_topics_no_entity": q("SELECT COUNT(*) FROM assertion_topics x LEFT JOIN entities e ON x.entity_id=e.id WHERE e.id IS NULL"),
        "assertion_evidence_no_evidence": q("SELECT COUNT(*) FROM assertion_evidence x LEFT JOIN evidence e ON x.evidence_id=e.id WHERE e.id IS NULL"),
    }
    summary = {
        "schema": "sb.ontology.final.v1",
        "generated_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "source": "data/ontology/full_v1/threads.jsonl" if full is None else full.name,
        "review_feedback": "data/ontology/entity_review_v1/feedback_auto.json" if feedback_path is None else feedback_path.name,
        "counts": counts,
        "checks": checks,
        "orphans": orphan,
        "topic_mapping": topic_info,
        "project_mapping": project_info,
        "persons": {
            "candidate_person_entities": len(person_entities) - 1,
            "self": 1,
            "excluded_raw_participants": non_person,
            "alias_candidates_accepted": sum(1 for a in review["persons"]["alias_candidates"] if is_accept(a["rid"])),
        },
        "review_decisions": {
            "accepted": sum(1 for d in decisions.values() if d.get("decision") == "accept"),
            "rejected": sum(1 for d in decisions.values() if d.get("decision") == "reject"),
        },
    }
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    con.close()
    print(json.dumps({"counts": counts, "checks": checks, "orphans": orphan,
                      "topic_mapping": topic_info, "project_mapping": project_info,
                      "persons": {"candidate": len(person_entities) - 1, "excluded": list(non_person)}},
                     ensure_ascii=False, indent=2))
    print("final ontology written:", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
