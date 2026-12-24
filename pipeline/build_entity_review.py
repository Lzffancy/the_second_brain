#!/usr/bin/env python
"""生成「实体层小批审查」数据与 HTML（entity_review_v1）。

范围：2026-12-15 全部 TopicThread + 2026-12-14..21 带 Project 的线程，去重后 64 条。
产物在 data/ontology/entity_review_v1/：review_data.json、review.html、sample_threads.jsonl。

实体映射都是候选，不是最终规范化实体库。用户通过 review.html 标记后导出 JSON 反馈。
"""
from __future__ import annotations

import collections
import datetime as dt
import json
import shutil
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
FULL = ROOT / "data" / "ontology" / "full_v1" / "threads.jsonl"
SRC = ROOT / "data" / "entity_review_pilot"
OUT = ROOT / "data" / "ontology" / "entity_review_v1"
TEMPLATE = ROOT / "pipeline" / "templates" / "entity_review.html"
BATCH_ID = "entity_review_pilot_v1"

# 从模型原始 topic 提案里，人工筛出 14 组「建议合并」候选（高 + 少量中置信）。
TOPIC_KEEP = [
    "华工AI研习社", "自我介绍", "初次结识", "分享会", "分享会准备",
    "MEM联合会活动", "飞机驾驶体验", "空客A320", "飞行员复飞", "飞行员复训",
    "深圳天气", "裁员补偿", "INS计划", "职业方向",
]
# 模型提出、但建议先不直接合并的边界题，留给用户拍板。
TOPIC_BOUNDARY = {
    "AI工具": "边界题：Codex 是 AI 工具的一个具体产品，属上下位关系，建议不合并。",
    "AI模型": "边界题：DeepSeek 是 AI 模型之一，属上下位关系，建议不合并。",
    "PPT准备": "边界题：同一分享会的不同阶段（准备 vs 分享），建议不合并。",
    "离职": "边界题：上位话题与子话题（离职时间），建议不合并。",
    "个人知识库": "边界题：概念名 vs 项目名「第二大脑」，可能跨类型，建议先不合并。",
    "AI智能中台分享": "边界题：相关但不等同（分享主题 vs 中台名称），建议不合并。",
    "跑步打卡": "边界题：活动 vs 活动报告，建议不合并。",
}


def _clean_quote(s: str, n: int = 240) -> str:
    s = " ".join((s or "").split())
    return s if len(s) <= n else s[:n - 1] + "…"


def _date(t: dict[str, Any]) -> str:
    return (t.get("spans") or [{}])[0].get("start", "")[:10]


def _cluster_list(raw: dict[str, Any]) -> list[dict[str, Any]]:
    return list(raw.get("clusters") or [])


def main() -> int:
    threads = [json.loads(l) for l in FULL.open(encoding="utf-8") if l.strip()]
    sample_a = {t["id"] for t in threads if _date(t) == "2026-12-15"}
    sample_b = {t["id"] for t in threads if "2026-12-14" <= _date(t) <= "2026-12-21" and t.get("projects")}
    sample_ids = sample_a | sample_b
    sample = [t for t in threads if t["id"] in sample_ids]
    sample.sort(key=lambda t: (t["spans"][0]["start"], t["id"]))
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "sample_threads.jsonl").write_text(
        "\n".join(json.dumps(t, ensure_ascii=False) for t in sample) + "\n", encoding="utf-8")

    topic_raw = json.loads((SRC / "topic_clusters_raw.json").read_text(encoding="utf-8"))
    project_raw = json.loads((SRC / "project_clusters_raw.json").read_text(encoding="utf-8"))
    (OUT / "topic_clusters_raw.json").write_text(json.dumps(topic_raw, ensure_ascii=False, indent=2), encoding="utf-8")
    (OUT / "project_clusters_raw.json").write_text(json.dumps(project_raw, ensure_ascii=False, indent=2), encoding="utf-8")

    topic_counts = collections.Counter(x for t in sample for x in t.get("topics", []))
    project_counts = collections.Counter(x for t in sample for x in t.get("projects", []))
    all_topic_labels = [k for k, _ in topic_counts.most_common()]
    all_project_labels = [k for k, _ in project_counts.most_common()]

    raw_topic_by_canon = {c["canonical"]: c for c in _cluster_list(topic_raw)}
    topics = []
    raw_topic_map: dict[str, dict[str, Any]] = {}
    used_topic_labels: set[str] = set()
    for i, canonical in enumerate(TOPIC_KEEP, 1):
        raw = raw_topic_by_canon.get(canonical)
        if raw is None:
            raise SystemExit(f"topic 候选不存在：{canonical}")
        members = [m for m in raw["members"] if m in topic_counts]
        rid = f"topic_{i:02d}"
        tids = [t["id"] for t in sample if any(m in t.get("topics", []) for m in members)]
        topics.append({
            "rid": rid, "canonical": canonical, "members": [
                {"label": m, "count": topic_counts[m]} for m in members
            ], "confidence": raw["confidence"], "rationale": raw["rationale"],
            "thread_ids": tids,
        })
        for m in members:
            raw_topic_map[m] = {"rid": rid, "canonical": canonical, "status": "candidate"}
            used_topic_labels.add(m)

    boundaries = []
    for i, (canonical, recommendation) in enumerate(TOPIC_BOUNDARY.items(), 1):
        raw = raw_topic_by_canon.get(canonical)
        if raw is None:
            raise SystemExit(f"边界 topic 不存在：{canonical}")
        members = [m for m in raw["members"] if m in topic_counts]
        rid = f"topic_b_{i:02d}"
        tids = [t["id"] for t in sample if any(m in t.get("topics", []) for m in members)]
        boundaries.append({
            "rid": rid, "canonical": canonical, "members": [
                {"label": m, "count": topic_counts[m]} for m in members
            ], "confidence": raw["confidence"], "rationale": raw["rationale"],
            "recommendation": recommendation, "thread_ids": tids,
        })
        for m in members:
            if m not in raw_topic_map:
                raw_topic_map[m] = {"rid": rid, "canonical": canonical, "status": "boundary"}

    all_labels = [{
        "label": k, "count": topic_counts[k],
        "rid": raw_topic_map.get(k, {}).get("rid"),
        "status": raw_topic_map.get(k, {}).get("status", "pending"),
        "canonical": raw_topic_map.get(k, {}).get("canonical", k),
    } for k in all_topic_labels]
    topic_mapped_count = sum(1 for x in all_labels if x["status"] in ("candidate", "boundary"))
    topics_after = len(all_topic_labels) - sum(len(c["members"]) - 1 for c in topics)

    # Projects: 直接用模型给出的 4 组候选（其中高/中置信），并附 suspects。
    project_candidates = []
    raw_project_map: dict[str, dict[str, Any]] = {}
    for i, c in enumerate(_cluster_list(project_raw), 1):
        members = [m for m in c["members"] if m in project_counts]
        rid = f"project_{i:02d}"
        tids = [t["id"] for t in sample if any(m in t.get("projects", []) for m in members)]
        project_candidates.append({
            "rid": rid, "canonical": c["canonical"],
            "members": [{"label": m, "count": project_counts[m]} for m in members],
            "confidence": c["confidence"], "rationale": c["rationale"], "thread_ids": tids,
        })
        for m in members:
            raw_project_map[m] = {"rid": rid, "canonical": c["canonical"], "status": "candidate"}
    project_labels = [{
        "label": k, "count": project_counts[k],
        "rid": raw_project_map.get(k, {}).get("rid"),
        "status": raw_project_map.get(k, {}).get("status", "pending"),
        "canonical": raw_project_map.get(k, {}).get("canonical", k),
    } for k in all_project_labels]
    projects_after = len(all_project_labels) - sum(len(c["members"]) - 1 for c in project_candidates)

    # 人员候选：只用微信一对一会话，wxid 分组；filehelper / @chatroom 不是 Person。
    direct = collections.defaultdict(lambda: {"wxid": "", "display_names": [], "thread_ids": [], "titles": []})
    for t in sample:
        if t.get("source_type") != "wechat_direct":
            continue
        for p in t.get("participants", []):
            if p == "self":
                continue
            item = direct[p]
            item["wxid"] = p
            if t.get("source_name") and t["source_name"] not in item["display_names"]:
                item["display_names"].append(t["source_name"])
            if t["id"] not in item["thread_ids"]:
                item["thread_ids"].append(t["id"])
                item["titles"].append(t["title"])
    non_person = []
    person_candidates = []
    for wxid, item in direct.items():
        if wxid == "filehelper" or "文件传输助手" in item["display_names"]:
            non_person.append({"id": "wxid:" + wxid, "name": " / ".join(item["display_names"]),
                               "reason": "文件传输助手（系统工具），不是自然人"})
            continue
        person_candidates.append({
            "id": "person:" + wxid, "wxid": wxid,
            "display_name": " / ".join(item["display_names"]),
            "aliases": [], "thread_count": len(item["thread_ids"]),
            "thread_ids": item["thread_ids"], "titles": item["titles"],
        })
    person_candidates.sort(key=lambda x: (-x["thread_count"], x["display_name"]))
    group_sessions = []
    seen_groups: set[str] = set()
    for t in sample:
        if t.get("source_type") == "wechat_group" and t.get("session_id") not in seen_groups:
            seen_groups.add(t["session_id"])
            group_sessions.append({"id": t["session_id"], "name": t.get("source_name", ""),
                                   "reason": "群聊房间是 Session，不是 Person"})

    # 一个真实的别名候选：Invisible（微信备注） ↔ 林浩鹏（来自一条 relation 断言）
    alias_candidates = []
    relation_assertions = []
    for t in sample:
        for a in t.get("assertions", []):
            if a.get("assertion_type") == "relation":
                relation_assertions.append({"thread_id": t["id"], "title": t["title"], "assertion": a})
        if any("林浩鹏" in a.get("text", "") for a in t.get("assertions", [])):
            p = next((x for x in t.get("participants", []) if x != "self"), None)
            if p and p in direct:
                alias_candidates.append({
                    "rid": "alias_01", "person_id": "person:" + p, "wxid": p,
                    "display_name": "/".join(direct[p]["display_names"]),
                    "proposed_name": "林浩鹏",
                    "basis": "一条 self_stated 的 relation 断言写明「Invisible（林浩鹏）」",
                    "thread_id": t["id"], "thread_title": t["title"],
                    "assertion_id": next(a["id"] for a in t["assertions"] if "林浩鹏" in a.get("text", "")),
                    "assertion_text": next(a["text"] for a in t["assertions"] if "林浩鹏" in a.get("text", "")),
                    "quote": "幸会",
                })

    # 关系层统计与例子（基于候选映射）
    def topic_display(t: dict[str, Any]) -> list[dict[str, Any]]:
        out = []
        for raw in t.get("topics", []):
            m = raw_topic_map.get(raw)
            out.append({"raw": raw, "canonical": m["canonical"] if m and m["status"] == "candidate" else raw,
                        "rid": m["rid"] if m else None, "status": m["status"] if m else "pending"})
        return out

    def project_display(t: dict[str, Any]) -> list[dict[str, Any]]:
        out = []
        for raw in t.get("projects", []):
            m = raw_project_map.get(raw)
            out.append({"raw": raw, "canonical": m["canonical"] if m else raw,
                        "rid": m["rid"] if m else None, "status": m["status"] if m else "pending"})
        return out

    thread_out = []
    evidence_by_thread = {t["id"]: {e["id"]: e for e in t["evidence"]} for t in sample}
    link_counts = {"thread_topic": 0, "thread_project": 0, "thread_person": 0, "assertion_evidence": 0}
    for t in sample:
        ev = evidence_by_thread[t["id"]]
        asserts = []
        for a in t.get("assertions", []):
            link_counts["assertion_evidence"] += len(a.get("evidence_ids") or [])
            quotes = [
                {"quote": _clean_quote(ev[eid]["quote"]), "speaker": ev[eid]["speaker"],
                 "time": ev[eid]["time"]}
                for eid in (a.get("evidence_ids") or []) if eid in ev
            ]
            asserts.append({
                "id": a["id"], "type": a["assertion_type"], "text": a["text"],
                "epistemic": a["epistemic"], "confidence": a["confidence"],
                "status": a["status"], "quotes": quotes[:3],
                "has_informed_by": bool(a.get("informed_by")),
            })
        topics_d = topic_display(t)
        projects_d = project_display(t)
        link_counts["thread_topic"] += len(topics_d)
        link_counts["thread_project"] += len(projects_d)
        person_id = None
        if t.get("source_type") == "wechat_direct":
            ps = [p for p in t.get("participants", []) if p != "self"]
            if ps and ps[0] in direct and not any(x["id"] == "wxid:" + ps[0] for x in non_person):
                person_id = "person:" + ps[0]
                link_counts["thread_person"] += 1
        thread_out.append({
            "id": t["id"], "title": t["title"], "date": _date(t),
            "source_type": t["source_type"], "source_name": t.get("source_name") or "",
            "person_id": person_id, "topics": topics_d, "projects": projects_d,
            "assertion_count": len(asserts), "evidence_count": len(t.get("evidence", [])),
            "branch_count": len(t.get("branches", [])),
            "assertions": asserts,
        })

    # 关系边示例：挑少量清晰的结构边 + 1 条 person→person 候选
    examples = []
    for t in sample:
        if t["id"] in ("auto_ep_a37d9fe23e", "auto_ep_3d3c799380", "auto_ep_973edb28da"):
            examples.append(t)
    if not examples:
        examples = sample[:3]
    example_edges = []
    for t in examples:
        for tp in topic_display(t)[:3]:
            example_edges.append({"subject": "thread:" + t["id"], "predicate": "about_topic",
                                  "object": tp["canonical"], "evidence": "来自 thread.topics"})
        for pr in project_display(t):
            example_edges.append({"subject": "thread:" + t["id"], "predicate": "about_project",
                                  "object": pr["canonical"], "evidence": "来自 thread.projects"})
        if t.get("source_type") == "wechat_direct":
            example_edges.append({"subject": "person:" + t["participants"][-1], "predicate": "participates_in",
                                  "object": "thread:" + t["id"], "evidence": "来自 thread.participants"})

    cross_type = sorted(set(topic_counts) & set(project_counts))
    batch = {
        "id": BATCH_ID,
        "generated_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "scope": "2026-12-15 全部 TopicThread（38）+ 2026-12-14..21 带 Project 的 TopicThread（28），并集 64 条",
        "selection": {"dec_15_all": len(sample_a), "recent_with_projects": len(sample_b), "union": len(sample_ids)},
        "thread_count": len(sample),
        "source_counts": dict(collections.Counter(t["source_type"] for t in sample)),
        "assertion_count": sum(len(t["assertions"]) for t in sample),
        "evidence_count": sum(len(t["evidence"]) for t in sample),
        "branch_count": sum(len(t["branches"]) for t in sample),
        "raw_topic_count": len(all_topic_labels),
        "raw_project_count": len(all_project_labels),
        "topic_candidate_count": len(topics),
        "topic_boundary_count": len(boundaries),
        "topics_after_candidate_merges": topics_after,
        "project_candidate_count": len(project_candidates),
        "projects_after_candidate_merges": projects_after,
        "topic_mapped_count": topic_mapped_count,
        "person_candidates": len(person_candidates),
        "direct_wxids": len(direct),
        "non_person_direct": len(non_person),
        "group_sessions": len(group_sessions),
        "relation_assertion_count": len(relation_assertions),
        "cross_type_overlap": cross_type,
        "link_counts": link_counts,
    }
    data = {
        "batch": batch,
        "topics": {"candidates": topics, "boundaries": boundaries, "all_labels": all_labels},
        "projects": {
            "candidates": project_candidates, "all_labels": project_labels,
            "suspects": project_raw.get("suspects", []),
        },
        "persons": {
            "self": {"id": "person:self", "display_name": "我", "note": "固定为 self，不是真人表里的联系人"},
            "candidates": person_candidates, "non_person": non_person,
            "group_sessions": group_sessions, "alias_candidates": alias_candidates,
        },
        "threads": thread_out,
        "relations": {
            "key_counts": link_counts,
            "examples": example_edges[:20],
            "relation_assertions": [
                {"thread_id": r["thread_id"], "title": r["title"],
                 "assertion_id": r["assertion"]["id"], "text": r["assertion"]["text"],
                 "confidence": r["assertion"]["confidence"]}
                for r in relation_assertions
            ],
        },
    }
    (OUT / "review_data.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    html = TEMPLATE.read_text(encoding="utf-8")
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    (OUT / "review.html").write_text(html.replace("__REVIEW_DATA__", payload), encoding="utf-8")
    print(json.dumps(batch, ensure_ascii=False, indent=2))
    print("written:", OUT / "review.html")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
