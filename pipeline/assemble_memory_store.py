"""Join normalized sources, native ontology SQLite and explicit L3 candidates for export."""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from hashlib import sha256
from pathlib import Path

from pipeline.export_memory_repo import VIEWS, confirm_quote, require

# Keep these columns compatible with export_memory_repo's SQLite build input.
SOURCE_DDL = """
CREATE TABLE raw_messages (
 ref TEXT PRIMARY KEY, dataset TEXT NOT NULL, source TEXT NOT NULL, session_id TEXT NOT NULL,
 sender TEXT, role TEXT, sent_at TEXT NOT NULL, text TEXT NOT NULL, kind TEXT,
 source_path TEXT, source_line_from INTEGER, source_line_to INTEGER, source_seq INTEGER);
CREATE TABLE windows (
 window_id TEXT PRIMARY KEY, dataset TEXT NOT NULL, session_id TEXT NOT NULL, day TEXT NOT NULL,
 start_at TEXT, end_at TEXT, message_count INTEGER NOT NULL, chars INTEGER NOT NULL,
 message_refs_json TEXT NOT NULL, preview TEXT NOT NULL, used_in_demo INTEGER NOT NULL);
CREATE TABLE entries (id TEXT PRIMARY KEY, kind TEXT, title TEXT, summary TEXT, dataset TEXT, generated_by TEXT, status TEXT);
CREATE TABLE entry_views (entry_id TEXT, view_name TEXT, PRIMARY KEY (entry_id, view_name));
CREATE TABLE entry_blocks (id TEXT PRIMARY KEY, entry_id TEXT, ordinal INTEGER, heading TEXT, body TEXT, attribution TEXT);
CREATE TABLE entry_citations (id INTEGER PRIMARY KEY, block_id TEXT, target_kind TEXT, target_id TEXT);
CREATE TABLE entity_citations (id INTEGER PRIMARY KEY, entity_id TEXT, target_kind TEXT, target_id TEXT);
CREATE TABLE profile_states (id TEXT PRIMARY KEY, subject_id TEXT, attribute TEXT, value TEXT, scope TEXT,
 observed_at TEXT, valid_from TEXT, valid_to TEXT, confirmation TEXT, note TEXT, basis_kind TEXT, basis_id TEXT, quote TEXT);
CREATE TABLE evolution_steps (id TEXT PRIMARY KEY, entry_id TEXT, ordinal INTEGER, at TEXT, label TEXT, value TEXT, assertion_id TEXT);
CREATE TABLE evolution_changes (id TEXT PRIMARY KEY, entry_id TEXT, subject TEXT, aspect TEXT,
 from_step_id TEXT, to_step_id TEXT, at TEXT, reason TEXT, basis_assertion_id TEXT);
CREATE TABLE speaker_observations (person_id TEXT PRIMARY KEY, display_name TEXT, identity_status TEXT, note TEXT);
CREATE TABLE speaker_participations (person_id TEXT, thread_id TEXT, dataset TEXT, evidence_ref TEXT,
 quote TEXT, observed_at TEXT, PRIMARY KEY (person_id, thread_id, evidence_ref));
"""

ONTOLOGY_TABLES = ("entities", "entity_aliases", "threads", "thread_topics", "thread_projects",
                   "thread_participants", "assertions", "assertion_topics", "evidence", "branches", "reference_passages")
RAW_FIELDS = ("ref", "dataset", "source", "session_id", "sender", "role", "sent_at", "text", "kind",
              "source_path", "source_line_from", "source_line_to", "source_seq")


def insert(conn, table, fields, values):
    conn.execute(f"INSERT INTO {table} ({', '.join(fields)}) VALUES ({', '.join('?' for _ in fields)})", values)


def assemble(db, ontology, messages, windows, curation):
    """Build a new assembly DB. The ontology input is never written."""
    db, ontology = Path(db), Path(ontology)
    with db.open("xb"):
        pass
    with closing(sqlite3.connect(db.resolve().as_uri(), uri=True)) as conn, conn:
        conn.row_factory = sqlite3.Row
        conn.executescript(SOURCE_DDL)
        conn.execute("ATTACH DATABASE ? AS native", (ontology.resolve().as_uri() + "?mode=ro",))
        datasets = {w["window_id"]: w["dataset"] for w in windows}
        conn.create_function("window_dataset", 1, datasets.__getitem__, deterministic=True)
        for table in ONTOLOGY_TABLES:
            if table == "threads":
                query = "SELECT t.*, window_dataset(t.window_id) AS dataset FROM native.threads t"
            elif table.startswith("thread_") or table in {"assertions", "evidence", "branches", "reference_passages"}:
                query = f"SELECT r.*, window_dataset(t.window_id) AS dataset FROM native.{table} r JOIN native.threads t USING(thread_id)"
            elif table == "assertion_topics":
                query = "SELECT r.*, window_dataset(t.window_id) AS dataset FROM native.assertion_topics r JOIN native.assertions a ON r.assertion_id=a.id JOIN native.threads t ON a.thread_id=t.thread_id"
            else:
                query = f"SELECT r.*, 'ontology' AS dataset FROM native.{table} r"
            conn.execute(f"CREATE TABLE {table} AS {query}")
        for message in messages:
            insert(conn, "raw_messages", RAW_FIELDS, [message.get(k) for k in RAW_FIELDS])
        used = {r[0] for r in conn.execute("SELECT window_id FROM threads")}
        window_fields = ("window_id", "dataset", "session_id", "day", "start_at", "end_at", "message_count", "chars")
        for w in windows:
            insert(conn, "windows", (*window_fields, "message_refs_json", "preview", "used_in_demo"),
                   [*(w[k] for k in window_fields), json.dumps(w["message_refs"]), "", int(w["window_id"] in used)])
        load_curation(conn, curation)
        load_observations(conn)
        require(conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok", "assembly integrity check failed")


def load_curation(conn, curation):
    target_keys = {"message": ("raw_messages", "ref"), "assertion": ("assertions", "id"),
                   "evidence": ("evidence", "id"), "reference": ("reference_passages", "id"), "branch": ("branches", "id")}
    for entry in curation.get("entries", []):
        conn.execute("INSERT INTO entries VALUES (?,?,?,?,?,?,?)", (
            entry["id"], entry["kind"], entry["title"], entry["summary"], entry["dataset"], "explicit_curation", "candidate"))
        for view in entry["views"]:
            require(view in VIEWS, f"unknown view: {view}")
            conn.execute("INSERT INTO entry_views VALUES (?,?)", (entry["id"], view))
        for i, block in enumerate(entry["blocks"], 1):
            bid = f"{entry['id']}:b{i}"
            conn.execute("INSERT INTO entry_blocks VALUES (?,?,?,?,?,?)", (
                bid, entry["id"], i, block["heading"], block["body"], block["attribution"]))
            for cite in block["citations"]:
                table, key = target_keys[cite["kind"]]
                require(conn.execute(f"SELECT 1 FROM {table} WHERE {key}=?", (cite["id"],)).fetchone(),
                        f"{bid}: missing citation {cite['id']}")
                conn.execute("INSERT INTO entry_citations(block_id,target_kind,target_id) VALUES (?,?,?)",
                             (bid, cite["kind"], cite["id"]))
    for s in curation.get("profile_states", []):
        row = conn.execute("SELECT ref,role,text FROM raw_messages WHERE ref=?", (s["basis_id"],)).fetchone()
        require(row is not None and row["role"] == "user" and s["subject_id"] == "person:self",
                f"{s['id']}: profile state must cite the subject's own message")
        confirm_quote(s["quote"], row, s["id"])
        conn.execute("INSERT INTO profile_states VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", (
            s["id"], s["subject_id"], s["attribute"], s["value"], s["scope"], s["observed_at"],
            s.get("valid_from"), s.get("valid_to"), "explicit_curation", s["note"], "message", s["basis_id"], s["quote"]))
    for step in curation.get("evolution", {}).get("steps", []):
        fields = ("id", "entry_id", "ordinal", "at", "label", "value", "assertion_id")
        insert(conn, "evolution_steps", fields, [step[k] for k in fields])
    for change in curation.get("evolution", {}).get("changes", []):
        fields = ("id", "entry_id", "subject", "aspect", "from_step_id", "to_step_id", "at", "reason", "basis_assertion_id")
        insert(conn, "evolution_changes", fields, [change[k] for k in fields])


def load_observations(conn):
    for r in conn.execute("""SELECT b.thread_id, b.dataset, e.source_ref, e.quote, e.time, m.sender, m.session_id
                             FROM branches b JOIN json_each(b.evidence_ids_json) j JOIN evidence e ON e.id=j.value
                             JOIN raw_messages m ON m.ref=e.source_ref
                             WHERE b.owner='other' AND e.speaker='other_human' AND m.role='contact' AND m.sender<>''
                             ORDER BY b.thread_id, e.source_ref"""):
        # Same display name in different chats is not an identity merge.
        scope = json.dumps([r["dataset"], r["session_id"], r["sender"]], ensure_ascii=False)
        pid = "observed:" + sha256(scope.encode("utf-8")).hexdigest()[:20]
        conn.execute("INSERT OR IGNORE INTO speaker_observations VALUES (?,?,?,?)", (
            pid, r["sender"], "display_name_only", "仅记录该会话中的发言显示名，未确认身份或长期关系。"))
        conn.execute("INSERT OR IGNORE INTO speaker_participations VALUES (?,?,?,?,?,?)", (
            pid, r["thread_id"], r["dataset"], r["source_ref"], r["quote"], r["time"]))
