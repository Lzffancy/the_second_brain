# 可信度基线 v1（P0）

> 2026-12-23 · 阶段目标：先知道「哪里错、漏在哪」，不先用评测结果辩解，也不先重抽。
> 本页只放聚合数字；私有题目、原文与逐条 AI 预审在 `data/eval/`（gitignored）。

## 1. 这轮做了什么

| 产物 | 位置 | 说明 |
|---|---|---|
| golden set v1 | `data/eval/golden_v1.jsonl` | **44 题**：38 个可回答 + 6 个无答案候选；85 条期望证据 |
| 现有词法检索基线 | `data/eval/baseline_v1.json` | `ContextService.search`（FTS / RRF，未接本体、未 embedding） |
| 语义审计样本 | `data/eval/audit_v1.jsonl` | 100 条 Assertion：60 主样本 + 20 全部 implicit_adopted + 20 无 self 证据补样 |
| AI 预审 | `data/eval/audit_v1_preaudit.jsonl` | deepseek-v4-pro，thinking=high；**不是人工终裁** |
| 汇总 | `data/eval/audit_v1_summary.json` | verdict、分层、错误标签、Wilson 区间 |
| 人工复核表（待填） | `data/eval/audit_v1_review.csv` | 100 条 + 证据 + AI 预审结论；`human_verdict` / `human_note` 留空 |
| 复现脚本 | `pipeline/eval_baseline.py`、`build_audit_sample.py`、`preaudit_assertions.py`、`report_audit.py` | — |

### 抽样与边界

- **golden 的 38 个可回答题**来自已抽出的实例，覆盖 event / claim / open_loop / decision / preference / relation / profile_fact / AI 对话；6 个负例是「库里应无答案」的候选（题目和 absence 说明只在私有文件里）。
- golden 的 85 条期望证据全部是 `self` 说话人 quote 的 `source_ref`；题目不是从原始资料独立另取的一套，所以「本体覆盖率 100%」是构建来源决定的，**不能当准确率**。
- 没有「观点变化 / 历史快照」金标题；没有真实 Agent 回答质量题。这两类留到时间线和回答层。
- **审计样本不是全量随机抽样**：60 条 main 按 source 比例随机（AI 约 1 条）；风险补样单独放。不能把 100 条的混合通过率当总体点估计。
- 审计是 **AI 预审**；正式门槛前需要人工复核 `main` 的 60 条和所有 fail。预审的价值是给方向和错误模式，不是给人审定性。

## 2. 检索基线：现有词法检索很弱

`ContextService.search(question, limit=20)`，按 `evidence_id` 精确命中期望证据：

| 指标 | 结果 |
|---|---:|
| 可回答题 | 38 |
| **hit@5** | **7 / 38 = 18.4%** |
| hit@10 | 8 / 38 = 21.1% |
| hit@20 | 9 / 38 = 23.7% |
| MRR | 0.1446 |
| thread hit@5（辅助，命中同一 source thread 即算） | 9 / 38 = 23.7% |
| 平均候选数 | 175.3 |
| 零结果题 | 1 |

分来源：`wechat` 期望证据 5/33 = 15.2%（hit@5）；`brain` 2/5 = 40%。  
平均每题 175 个候选，但 top5 只命中 18.4%，不是「召回池太小」，而是 **heuristic 查询词切分 + 纯 FTS 排序不好**：大量长问句被切成不合理片段；同一条自然语言问法也无法利用同一件事的不同说法。这个数字就是之后「本体检索 / 查询改写 / embedding」要超过的基线。

**负例（6 题）**：3 题零命中，3 题返回了无关结果；当前纯词法检索没有「证据不足」判定能力，所以负例不纳入 hit@k，只留给回答层评测。

**第一版本体覆盖（不是准确率）**：38/38 题的期望证据（85/85 条 `source_ref`）都能在 `final_v1` 的 evidence 表中找到，并且都挂在至少一条 Assertion 上；因为 golden 正是从 v1 实例选的。它说明「该在的证据都在库里」，不说明「抽取的语义正确」。

## 3. 语义审计基线：validator 100% 通过，但严格可信只有约 68%

AI 预审（`deepseek-v4-pro`，thinking=high）判定标准：

- **pass**：核心事实/观点有证据支持，归属、类型、时间合理；
- **minor**：方向对，但过度概括 / 上下文不完整 / 类型略偏 / 需补证；
- **fail**：核心错误——他人观点冒充我、assistant 观点当我、无证据、归属错误等。

| 抽样层 | n | pass | minor | fail | 严格 pass | pass+minor | fatal |
|---|---:|---:|---:|---:|---:|---:|---:|
| **main（source 比例随机）** | 60 | 41 | 15 | 4 | **68.3%** | 93.3% | **6.7%** |
| 风险补样：全部 implicit_adopted | 20 | 15 | 2 | 3 | 75.0% | 85.0% | 15.0% |
| 风险补样：无 self 证据 | 20 | 1 | 1 | 18 | 5.0% | 10.0% | **90.0%** |

main 的严格 pass 率 68.3%（95% Wilson CI 55.8–78.7%），样本 n=60，区间很宽；这是初版基线，不是精确测量。

敏感性：main 中有自己证据的 57 条，pass 41 / minor 15 / fail 1（**71.9% 严格通过，fatal 1.8%**）；无 self 证据的 3 条全部 fail。总体 33,832 条里有 **2,342 条（6.9%）speaker=self 但没有任何 self 证据**（群聊 2,076、私聊 266）。

### 主要错误标签

| 抽样层 | 主要标签 |
|---|---|
| main | context_missing 11、overgeneralized 4、misattribution_other 3、unsupported 2、wrong_type 1 |
| implicit_adopted | adoption_overclaim 4、assistant_view_as_self 1、wrong_type 1、overgeneralized 1 |
| 无 self 证据 | misattribution_other 18、unsupported 6 |

**最重要的发现**：当前规范化规则允许「他人消息佐证我的事实」，但模型把其他群友第一人称的自述（“我会…”“我觉得…”“我去…”）大量当成了我的 Assertion。无 self 证据这一层只有 1/20 pass（90% fail），且占全量 Assertion 的 6.9%，这是一个系统性来源，不是零星噪声。  
main 中 25% minor 多数是 `context_missing`：引文有动作/态度，但 Assertion 补了引文里没有的名字、对象或细节；还有 `overgeneralized` 把局部表达外推。  
`implicit_adopted` 20 条中 3 条 fail、2 条 minor：用户「继续追问」有时被当成接受前提，甚至把 assistant 的偏好当作用户决定。

## 4. 结论与建议门槛（讨论用）

| 维度 | 现状 | 建议门槛方向 |
|---|---:|---|
| 证据逐字回源 | 100% validator | 保持 100% |
| 语义严格 pass（main，AI 预审） | 68.3% | 先以 ≥90% 为讨论目标；至少把 fatal 降到 ≤2% |
| `implicit_adopted` 严格 pass | 75.0% | 未确认前只作候选，不作长期信念 |
| 无 self 证据 Assertion | 2,342 条（6.9%）；风险补样 fail 90% | 不应直接当 `self_stated`；隔离/重标或要求用户确认 |
| golden hit@5（纯词法） | 18.4% | ≥90% 是需求里的努力目标；本体检索应显著超过这个基线 |

**在进入「跨窗去重 / 时间线 / 接检索」之前，先修语义可信度的地基**：

1. **隔离无 self 证据的 2,342 条**：不要删除原始证据；在派生层标成 `needs_confirmation` / `other_account`，不参与「我的断言」检索与画像。
2. **收紧 context_missing / overgeneralized**：断言不要补引文里没有的名字、对象、因果；要么扩展引用上下文，要么降级为候选。
3. **人工复核 audit_v1 的 main 60 条（尤其 fail/minor）**，确认 AI 预审是否过严/过松，并定正式 gate；未确认前不把 68.3% 当最终质量结论。
4. 之后才修 prompt/归一化并 rebuild；**pipeline 重建成本远低于重跑全量 API**（`full_v1` raw 都已保存）。

## 5. 还没覆盖的评测

- 无 `supersedes / contradicts` 时间线题与旧观点快照题；
- 无答案生成质量（诚实边界、引用格式、是否编造）评测；
- 无真实 Agent MCP 端到端验收；
- 无 embedding / rerank 对比；没有把 `final_v1` 接进 ContextService 的本体检索评测；
- 没有 2026-12-22 之后的新数据；
- 审计只做 AI 预审，不是人审；这是最重要的一条待补。

## 6. AI 对话专项抽查（2026-12-23 下午）

详见 [AI_ONTOLOGY_AUDIT.md](AI_ONTOLOGY_AUDIT.md)。抽样：40 条 `self_stated` 随机 + 全部 20 条 `implicit_adopted`，`deepseek-v4-pro` 预审（非人工终裁）。

- ai_main：26 pass / 13 minor / 1 fail（严格 65.0%）；implicit_adopted：16 / 3 / 1（80.0%）。
- 主要错误：overgeneralized 7、context_missing 4、unsupported 3；about_me 39/40 yes。
- 覆盖：248 条主线 / 175 个对话（共 299 个）；166 个窗口零产出（149 个用户字数 <300），12 个 >12k 大窗（307,283 字符）未抽。
- 语料缺陷：58/404 个 AI 窗口含 WorkBuddy 压缩残留（`/compact`、续跑提示、Summary 摘要块）；已在 `generic_chat.py` 过滤，待重采 WorkBuddy 后生效。
