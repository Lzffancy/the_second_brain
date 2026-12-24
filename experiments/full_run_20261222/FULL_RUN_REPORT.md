# 全量运行报告（2026-12-22）

## 口径

| 项 | 值 |
|---|---|
| 微信会话 | 1,144（direct 785 / group 359） |
| 微信消息 | 614,538 |
| AI 对话 | 299 条会话 / 1,705 条消息 / 1,358,645 字符 |
| 会话总数 | 1,443 |
| 真相源 | `data/wechat/wechat.db`、`data/brain.db` |
| 本次写入范围 | 仅 `data/full_run_20261222/` 下的派生文件 |

原有 `wechat.db`、`brain.db`、`vault/`、`data/raw/`、`inbox/web/` 未改动。

## 阶段 1：确定性切窗

`pipeline/build_windows_all.py` → `windows.jsonl`（69.0 MB）+ `meta.json`

按 1A2A 规则：

| 来源 | 窗口 | 规则 |
|---|---|---|
| direct | 6,748 | 同人同日大窗；6,000 字 / 350 条；步长 315（10% 重叠） |
| group | 15,850 | 100 条 / 2,500 字；步长 60（40% 重叠） |
| ai_chat | 404 | ≤10 用户回合且 ≤8,000 字一窗；否则 10-block 窗、重叠 2 block |
| 合计 | 23,002 | 消息槽位 775,661 |

本次修复两处：

1. AI 字数上限截断后，下一窗仍按固定 8 个 block 起步，跳过中间消息，导致 195 条 `(conversation_id, seq)` 不出现在任何窗口。改为「下一窗起点 ≤ 上一窗终点」，单 block 内截断时退化为行级重叠。
2. AI 窗口正文原有 `[:1500]` 截断，丢 553,632 字符（占 AI 全文 40.7%），与「整段正文入库」冲突。改为全文入窗，超长单条消息自身成窗（最大窗口 60,323 字符）。

窗口新增 `msg_ids`（微信）/ `seqs`（AI）字段，用于精确对账。加字段向后兼容，不改已有字段含义。

### 覆盖验证

`pipeline/verify_windows.py` → `data/full_run_20261222/verify.json`，`pass: true`

| 项 | 结果 |
|---|---|
| 微信 source / covered / missing / extra | 614,538 / 614,538 / 0 / 0 |
| AI source / covered / missing / extra | 1,705 / 1,705 / 0 / 0 |
| 重叠槽位 | 微信 159,117；AI 301 |
| 重复 window_id / n 不一致 / 无效 ref | 0 / 0 / 0 |

验证过程中的两个排查结论：

- 微信正文里存在 `[666]` 等文本，不能靠行首 `[数字]` 反推消息 ID。
- `wechat.messages.id` 是入库顺序（按分库遍历分配），同一会话按时间排序后 ID 不保证递增，不能用「严格递增」过滤。

因此验证改为按窗口自带的 `msg_ids` / `seqs` 精确对账。之前 `wx covered 614538 of 521307 missing 0 extra 93231` 的口径：`allwx` 只统计 `kind in ('text','link','app')` 共 521,307 条，另 93,231 条是非文本占位消息，窗口里也全部包含。

## 阶段 2：确定性派生层

`pipeline/build_derived_index.py` → `derived.db`（150.0 MB）+ `derived_meta.json`

| 表 | 行数 | 用途 |
|---|---|---|
| `windows` | 23,002 | 窗口元数据、topics_hint、时间、会话，可按来源/日期/会话/聊天对象查 |
| `window_refs` | 775,661 | 窗口 → 消息 ref 规范化映射，双向可查 |
| `candidates` | 70,618 | 全量规则召回的原话候选，带 ref、所在窗口、日期、说话人 |
| `candidate_fts` | 70,618 | FTS5 trigram 全文检索 |
| `thread_candidates` | 22,092 | session + date + topics_hint 的确定性分组 |

规则信号分布（一条消息可命中多条，所以是「候选」计数，不是消息数）：

| signal | 候选数 | 对应 assertion_type_hint |
|---|---|---|
| open_loop | 22,520 | open_loop |
| question | 15,275 | question |
| time_anchor | 12,922 | event |
| self_stated_marker | 7,441 | claim |
| relation_anchor | 7,194 | relation |
| emotion_state | 3,018 | claim |
| decision | 1,134 | decision |
| self_turn | 657 | claim_or_question |
| preference | 457 | preference |

按来源：微信 69,779；AI 839（其中 657 条是所有 user 回合全收，assistant 输出不进候选，按本体规定只作 `ReferencePassage`）。

全表扫描 614,538 条微信消息 + 1,705 条 AI 消息，无抽样。

### 派生层验证

`pipeline/verify_derived.py` → `verify_derived.json`，`pass: true`

- windows / window_refs 与阶段 1 对账一致（23,002 / 775,661）
- candidates 与 FTS 行数一致（70,618）
- 孤立候选 ref：0
- 主线候选窗口引用异常：0
- 原话回源抽检 57 条（每种 signal 3 条 + 随机 30 条），与 `wechat.db` / `brain.db` 原文前缀比对，不一致 0

## 发现

`thread_candidates` 22,092 个，接近窗口总数 23,002。按 session + date + topics_hint 的确定性分组几乎没有压缩效果，因为同一天同一会话的 topics_hint 组合会随窗口变化。这说明主线识别（`TopicThread` / `branches`）无法用关键词规则替代，需要语义判断。试点里「领导谈话主线 + 对方举例 branch」的切法，规则复现不了。

`candidates` 只是召回队列，没有赋 `epistemic`、`adoption_level`、结论。`implicit_adopted` 的 L1 信号（不反对、不反问、后续话语接受）也需要语义判断。

## 未完成与约束

| 项 | 状态 |
|---|---|
| 23,002 窗口的 LLM 语义抽取（TopicThread / Assertion / branches） | 未跑。没有配置好的批量 LLM 调用通道；窗口文本合计 31,685,795 字符（含重叠），需明确 API 与预算 |
| Golden set 评测集 | 未建 |
| 统一检索入口（brain.db + 微信 FTS + 窗口索引 + 候选 + 图片清单） | 未建 |
| 语音转写、49,687 张缩略图逐张 OCR | 未做 |
| 本体样例校验 | `ontology/validate.py` 10 examples / 10 passed（沿用） |

## 回滚

代码与报告经 Git 跟踪，派生数据不跟踪、可由脚本重建。

```
git tag                              # 查看回滚点
git checkout <tag> -- pipeline/      # 回滚代码
python pipeline/build_windows_all.py # 重建阶段 1
python pipeline/verify_windows.py
python pipeline/build_derived_index.py
python pipeline/verify_derived.py
```
