# AI 对话本体 · 抽查与覆盖审计

> 2026-12-23 · 对象：`data/ontology/final_v1/ontology.db` 中 `threads.source_type='ai_chat'` 的 248 条 TopicThread / 674 条 Assertion。
> 只读审计 + 语料侧过滤修复；未重跑模型。数据：`data/ontology/final_v1/ai_window_coverage.jsonl`、`ai_coverage_summary.json`、`data/eval/ai_audit_v1*`。

## 1. 结论

- **结构正确，覆盖不全**：248 条主线来自 175/299 个 AI 对话；674 条断言中 654 条 self_stated、20 条 implicit_adopted。助手内容只进 38 条 ReferencePassage，857 条 Evidence 全部是用户消息。
- **124 个对话（41%）0 条主线**：166 个窗口零产出，其中 149 个用户总字数 <300（多为一次性问答、报错求助、工具操作）；真正需要人工判断的只有 17 个（用户字数 ≥300）。
- **12 个大窗口（307,283 字符）完全没抽**：超过 12,000 字符硬上限，9 个来自 WorkBuddy，3 个来自 DeepSeek，最长 60,307 字符。
- **WorkBuddy 压缩残留污染了 58/404 个 AI 窗口**（占 WorkBuddy 窗口 58/96 = 60%）：`/compact`、续跑提示、`Summary: 1. **Primary Request and Intent:**` 摘要块被当成用户消息写入 `brain.db`，造成大量 8–20 字符的碎片窗口，并推高零产出。
- **语义抽检：AI 侧严格通过率约 65%**（40 条随机，AI 预审：26 pass / 13 minor / 1 fail）。主要错误不是“归属给谁”（about_me 39/40 yes），而是**过度概括**：断言补了引文里没有的数字、地点、人物、因果。根因之一是提示词里写着「引用尽量短，只截取支撑该结论的半句或一句」——AI 证据引文平均 23 字，70/857 条 ≤6 字，引文本身撑不起断言。

## 2. 覆盖账本

| 状态 | 窗口 | 说明 |
|---|---:|---|
| thread_extracted | 226 | 产出 248 条主线、674 条断言 |
| zero_threads | 166 | 模型返回 `{"threads": []}`，346,951 字符未形成本体 |
| deferred_large | 12 | >12,000 字符未调用模型，307,283 字符 |
| **合计** | **404** | 299 个对话 |

| 平台 | 窗口 | 有主线 | 零产出 | 大窗未抽 | 含压缩残留 |
|---|---:|---:|---:|---:|---:|
| DeepSeek | 185 | 111 | 71 | 3 | 0 |
| Gemini | 95 | 57 | 38 | 0 | 0 |
| WorkBuddy | 96 | 42 | 45 | 9 | **58** |
| ChatGPT | 26 | 14 | 12 | 0 | 0 |
| Codex | 2 | 2 | 0 | 0 | 0 |

零产出窗口的用户字数分布：`<30` 121 个、`30-100` 23 个、`100-300` 5 个、`300-1000` 4 个、`>=1000` 13 个。121 个不足 30 字的基本是单次查询（问候、算术、名词解释），不产出个人记忆属于预期行为。

**124 个未入本体的对话**全部是「所有窗口都零产出」，没有「有窗口但没跑到」；12 个大窗所在对话在别的窗口有产出，所以不计入这 124 个。

## 3. 17 个长零产出窗口（用户字数 ≥300）

抽查内容后分三类：

| 类型 | 例子 | 判断 |
|---|---|---|
| Agent 任务指令（12 个） | 工作区只读调研、指定目录代码检查、截图视觉评审打分、生成项目方案海报 | 祈使句任务，通常不含「我的观点/偏好」；是否要沉淀为 project/open_loop 需要产品判断，目前按「无个人记忆」放过 |
| 被压缩污染（5 个） | `Please continue based on the summarized context above…`、`/compact`、`Summary: 1. Primary Request and Intent…` | **不应进入窗口**，属采集噪声 |
| 粘贴的长内容（2 个） | 助手口吻的整段复习资料（role 被记为 user）、XML/脚本粘贴 | 第一条实际是助手产出被错标为 user，属 WorkBuddy 解析缺陷；其余为纯粘贴，无自我陈述 |

## 4. 语料缺陷：WorkBuddy 压缩残留

在 `brain.db` 的 WorkBuddy 用户消息中检出：

- `/compact` 19 条；
- `Please continue based on the summarized context above…` 2 条；
- `Summary:\n\n1. **Primary Request and Intent:**…` 3 条（最长 7,670 字符，把整段压缩摘要当用户消息）。

另有 1 条助手最终交付文本被记为 user（一条 WorkBuddy 会话的首条消息），未单独处理。

这些消息进入切窗后形成 24 个 <100 字符的碎片窗口（最短 8 字符），并使 58/96 个 WorkBuddy 窗口带压缩残留。它们没有被任何 Evidence 引用（引用检查 0 命中），但影响了 window 边界与上下文，是 WorkBuddy 52 条主线 / 15 个对话覆盖率偏低的主要原因之一。

## 5. 语义抽检

### 5.1 人工快读 16 条（随机，非正式统计）

- 9 条扎实：断言与引文一致，类型合理（偏好类断言直接引用用户原话，没有加码）。
- 4 条 minor：引文过短导致补了上下文（用一句「看看某片区」作证据，断言却补出具体住处、噪音、房源、通勤等引文没有的信息）；把一次性任务要求写成 preference；「尚未选定」等推断写成事实。
- 3 条问题：时间与引文矛盾（引文改口说不是最近两天，断言仍写「这两天」）；把对某个框架的随口追问标成 implicit_adopted，但引文没有接受该框架。

### 5.2 AI 预审 60 条（`deepseek-v4-pro`，thinking=high；**AI 预审，非人工终裁**）

样本：40 条 `self_stated` 随机（seed 20261223）+ 全部 20 条 `implicit_adopted`。

| 层 | n | pass | minor | fail | 严格 pass |
|---|---:|---:|---:|---:|---:|
| ai_main（随机） | 40 | 26 | 13 | 1 | **65.0%** |
| ai_implicit_adopted（全量） | 20 | 16 | 3 | 1 | **80.0%** |
| 合计 | 60 | 42 | 16 | 2 | 70.0% |

错误标签（ai_main）：overgeneralized 6、context_missing 4、unsupported 3、wrong_type 1、time_error 1、assistant_view_as_self 1；implicit_adopted：adoption_overclaim 1、overgeneralized 1。
about_me：39/40 yes；evidence_support：27 yes / 12 partial / 1 no。

两条 fail：

1. `ai_main`：把 AI 给出的优先级排序写成「我的固定优先级」，引文里明说是 AI 的判断——把 AI 归纳当成我的稳定观点。
2. `ai_implicit_adopted`：把顺着 AI 框架继续追问写成「相当于接受了该框架」——采纳过度。

校准提示：同一批 20 条 implicit_adopted 在 12-23 凌晨整库预审里是 15 pass / 2 minor / 3 fail，这次是 16 / 3 / 1。同一模型两次判定差 2 条，说明**预审有噪声，只能看错误模式和量级，不能当精确通过率**。

## 6. 根因与对应修理

| 根因 | 证据 | 修法 | 状态 |
|---|---|---|---|
| 提示词要求「引用尽量短」 | AI 证据平均 23 字，70/857 ≤6 字；minor 标签中 overgeneralized 7 + context_missing 4 | 提示词改：引文必须自包含、能独立支撑断言；禁止补引文里没有的数字、地点、人物、时间；任务指令不得写成 preference | 待重跑（prompt v0.1.3） |
| WorkBuddy 压缩残留被当作消息 | 58 个窗口带残留，24 个碎片窗口 | `generic_chat.py` 过滤 `/compact`、续跑提示、压缩摘要块 | **已修，测试通过；需重采 WorkBuddy 生效** |
| 12 个大窗超 12k 硬上限未抽 | 307,283 字符未处理 | 按用户回合切块（≤12k、1 回合重叠）后抽取并合并 thread | 未做 |
| AI 全部标记 `time_confidence=inferred` | `extract_ontology.py` 对 `ai_chat` 写死 inferred；实际 212 个会话有精确时间 | 按会话时间来源写入 exact / inferred | 未做 |
| 未入本体无记录 | 124 个对话 0 产出不可见 | 新增覆盖账本，每窗口记录状态、原因、字数、是否含残留 | **已做** |
| 长任务指令的归类不稳定 | 有的成 open_loop/preference，有的 0 产出 | 提示词明确：一次性任务要求不算偏好；最多记「我请 AI 做…」的 event | 待重跑 |

## 7. 已落地的改动（本轮）

- `brain/adapters/generic_chat.py`：`_NOISE_EXACT` 加 `/compact`，`_NOISE_PREFIX` 加 `Please continue based on the summarized context above`，新增 `_COMPACTION_SUMMARY_RE` 丢弃 `Summary: 1. **Primary Request and Intent:**` 压缩摘要块。`tests/test_adapters.py` 增补 3 条用例，12 个测试通过。
- `pipeline/audit_ai_coverage.py`：可复现覆盖账本，输出 `data/ontology/final_v1/ai_window_coverage.jsonl` 与 `ai_coverage_summary.json`。
- `pipeline/build_ai_audit_sample.py` + `pipeline/preaudit_assertions.py`：AI 专用抽样与预审，数据在 `data/eval/ai_audit_v1.jsonl`、`ai_audit_v1_preaudit.jsonl`（gitignored）。

## 8. 待执行（需要重跑模型与重建派生层）

顺序固定，前一步验证再进下一步：

1. 重采 WorkBuddy：`python run.py reset --source workbuddy --yes && python run.py prune && python run.py collect --only workbuddy`，确认 `/compact` 等不再入库。
2. 重建窗口与派生索引（`pipeline/build_windows_all.py`、`pipeline/build_derived_index.py`），核对 AI 窗口数从 404 下降、missing/extra 仍为 0。
3. 提示词升 v0.1.3（自包含引文、禁止补细节、任务指令不写偏好、时间不矛盾），只重抽受影响的 WorkBuddy 窗口（约 50 个），并对其余 166 个零产出窗口不做全量重跑。
4. 大窗分块抽取：12 个大窗、307,283 字符，按用户回合切 ≤12k 块，约 30–40 次调用；合并同对话 thread。
5. 用 `rebuild_ontology_from_raw.py` 重放，再 `build_final_ontology.py` 生成 `final_v1`；重跑 `build_ai_audit_sample.py` + 预审，对比 65% 基线。
6. 成本量级：估计 0.5–1.5M tokens，不到上一轮全量 38.15M 的 5%。
