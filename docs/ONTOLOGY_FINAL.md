# 最终 Ontology · v1（规范化实体与关系层）

> 2026-12-22 深夜 · 数据在 `data/ontology/final_v1/`（gitignored）。
> 在 `data/ontology/full_v1/threads.jsonl` 的 12,550 条 TopicThread 实例之上，完成 Person / Topic / Project 规范化与关系落库。
> **原始抽取没有被修改**；本层是可重建的派生层。

## 清单一览

| 实体 | 数量 | 说明 |
|---|---:|---|
| TopicThread | 12,550 | 窗口级主记忆单元 |
| Assertion | 33,832 | 带时间/采纳/证据引用 |
| Evidence | 90,128 | 原文 quote，全部已通过 validator 回源校验 |
| Branch | 15,612 | 主线下的分支 |
| ReferencePassage | 38 | assistant 参考段落（AI 不是 Person / 不是 Evidence） |
| **Person** | **561** | `person:self` + 560 个微信 wxid；群聊房间不进入 Person |
| **Topic** | **25,796** | 来自 25,862 个 thread/assertion 原始标签；13 组审阅合并 + 48 组机械归一化 |
| **Project** | **559** | 来自 571 个原始标签；4 组审阅合并 + 6 组机械归一化 |
| **规范实体合计** | **26,916** | Person + Topic + Project |
| Session | 956 | 本批实例覆盖的会话（群聊是 Session，不是 Person） |

关系边（`relation_edges` view，共 113,747 条）：

| 关系 | 数量 |
|---|---:|
| Thread —about_topic→ Topic | 36,504 |
| Thread —about_project→ Project | 953 |
| Person —participates_in→ Thread | 17,690（self 12,550 + 其他 5,140） |
| Assertion —supported_by→ Evidence | 58,600 |

另外：Assertion↔Topic 59,697 条；`assertion_evidence` 与 `evidence` 表分开存；branch 的 evidence_ids 保留在 branches 行。

## 文件

| 文件 | 内容 |
|---|---|
| `data/ontology/final_v1/ontology.db` | **主交付**：SQLite 规范库（约 65MB） |
| `data/ontology/final_v1/entities.jsonl` | 26,916 个规范实体（Kind / canonical_name / aliases / raw labels / usage） |
| `data/ontology/final_v1/threads_normalized.jsonl` | 12,550 条线程的 Person / Topic / Project 规范化引用（含 raw_labels） |
| `data/ontology/final_v1/summary.json` | 数量、映射、完整性检查 |
| `data/ontology/full_v1/` | 原始窗口级实例 + raw + 状态（未修改） |

### SQLite 表

- `entities`（id, kind, canonical_name, aliases_json, status, meta_json）
- `entity_aliases`（kind, raw_label, entity_id, mapping_type）
- `threads`（thread_id, window_id, source_type, session_id, source_name, title, date, spans_json, …）
- `thread_topics`、`thread_projects`、`thread_participants`（关系表，含原始 raw_labels_json）
- `assertions`、`assertion_topics`、`evidence`、`assertion_evidence`
- `branches`、`reference_passages`、`sessions`、`exclusions`
- `relation_edges`（只读 view：把上面几类关系并成 subject / predicate / object / source_thread_id）

## 实体归并怎么定的

1. **Person**：一对一微信以 `wxid` 为稳定主键，`source_name` 作显示名（若要改备注，不会换 ID）。`self` 固定。`filehelper` 和 `@chatroom` 群聊 ID 明确排除。560 个候选均来自本批线程参与者；不是全部微信联系人。
2. **Topic**：
   - 审阅通过的 13 组归并（原「14 组候选」中的 `天气 → 深圳天气` 在全量复核后撤回：全量中天气还指五台山、泉州及其他城市，不全是深圳）；
   - 48 组机械归一化（NFKC / 大小写 / 空白）；`ReAct` vs `React`、`KM` vs `Km` 两处大小写碰撞被显式跳过；
   - 其余 25,735 个原始标签保留为 `status=raw`（长尾），没有伪造语义合并。
   - 注意：Topic 原始标签同时来自 thread.topics 和 assertion.topics，因此总量 25,862 而非只看 thread 时的 18,158。
3. **Project**：
   - 接受 4 组审阅候选（分享会标题空格/全称、Aistack 长标题、INS 计划不同写法、沙16评估报告英文名）；
   - 6 组机械归一化（如 WorkBuddy/workbuddy、OpenClaw/openclaw）；
   - 其余 549 个保持 raw；项目类型存疑项不强行归入正式项目，下一步可再整理。
4. **Person 别名**：唯一接受 1 个别名候选：微信显示名 `Invisible`（wxid `Invisible-HP`）→ 林浩鹏，依据一条 self_stated 的 relation 断言；保留 evidence 记录。
5. **自动代审**：用户未逐项点选审查页；lead 按页面建议和保守原则给出 `feedback_auto.json`（18 accept / 8 reject；其中包含上述 1 组撤回）。之后可以按用户反馈覆盖。

## 可以直接查的例子

```sql
-- 各类实体
SELECT kind, COUNT(*) FROM entities GROUP BY kind;

-- 最常用的 Topic
SELECT canonical_name, json_extract(meta_json, '$.usage_count') AS uses
FROM entities WHERE kind='topic'
ORDER BY uses DESC LIMIT 20;

-- 查「第二大脑」相关线程
SELECT t.title, tt.raw_labels_json
FROM thread_topics tt
JOIN threads t ON t.thread_id = tt.thread_id
JOIN entities e ON e.id = tt.entity_id
WHERE e.canonical_name = '第二大脑';

-- 实体别名回退
SELECT raw_label, entity_id FROM entity_aliases WHERE raw_label = 'AI研习社';

-- 关系边
SELECT predicate, COUNT(*) FROM relation_edges GROUP BY predicate;
```

## 完整性

- SQLite `PRAGMA integrity_check` → `ok`
- 5 类关系孤儿检查：thread_topics / thread_projects / thread_participants / assertion_topics / assertion_evidence 均为 **0**
- `relation_edges` 113,747 条；`entities` 26,916 条；`alias_rows` 26,433 条。
- 与 `full_v1` 对账：12,550 threads / 33,832 assertions / 90,128 evidence / 15,612 branches / 38 reference passages 均在库中。

## 还没做的（别把 v1 当最终结论）

- 25,735 个 Topic 标签仍是 `raw`：只做了种子归并和机械归一化，长尾受控词表还没建完。
- 没有跨窗口去重/合并：overlap 窗口会重复抽到同一断言；没有 `supersedes / contradicts` 时间线关系。
- 73 个 partial 窗有个别断言/分支被跳过；1 个 content_filter 窗未抽；13 个 >12,000 字符的大窗未处理。
- 没有人工/golden set 语义质量评测：validator 通过 ≠ 断言语义正确。
- `ContextService` / REST / MCP 还没读 `ontology.db`；检索仍以原文 FTS 为主。

复现：`python pipeline/build_final_ontology.py`；上游：`pipeline/extract_ontology.py` → `full_v1` → `pipeline/build_entity_review.py` → `feedback_auto.json` → `build_final_ontology.py`。
