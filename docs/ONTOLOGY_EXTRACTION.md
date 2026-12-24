# Ontology 语义抽取 · 第一版全量结果

> 2026-12-22 · 输入为 `data/full_run_20261222/windows.jsonl`，模型为 DSH 配置的 DeepSeek API 的 `deepseek-flash`。
> 这是一份**自动抽取、待人工复核**的本体实例库，不是最终人格结论。

## 已跑出的结果

| 项目 | 数值 |
|---|---:|
| 总窗口 | 23,002 |
| 含可引用自我文本的窗口（eligible） | 10,726 |
| 本批已处理（文本 ≤12,000 字符） | 10,713 |
| 待单独处理的大窗口（>12,000 字符） | 13 |
| 状态 ok | 10,639 |
| 状态 partial（个别断言/分支被丢弃，其余有效） | 73 |
| 状态 error（模型 content_filter） | 1 |
| TopicThread | 12,550 |
| Assertion | 33,832 |
| Evidence | 90,128 |
| Branch | 15,612 |
| 通过 `ontology/validate.py` 校验的实例 | **12,550 / 12,550** |

来源分布：微信私聊 5,269 条 topic thread、微信群 7,033 条、AI 对话 248 条。
断言类型：claim 13,459 / event 12,312 / open_loop 2,428 / profile_fact 1,618 / question 1,473 / decision 1,283 / preference 944 / relation 315。
知识来源：`self_stated` 33,812、`implicit_adopted` 20（L1 上下文采纳只出现在 AI 对话，门槛高）。
Token：总 38.15M（prompt 29.43M，其中缓存命中 17.91M；completion 8.73M；reasoning 0.57M）。

> 上述统计来自 `data/ontology/full_v1/final_summary.json`；原始数据在 `data/ontology/full_v1/`（`threads.jsonl` 约 55.6MB，`instances/` 12,550 个 Markdown，`raw/` 每窗口模型原始响应，`windows/` 每窗口状态与用量）。

## 抽取设计

- 输入窗口：`windows.jsonl` 的局部消息顺序。只处理「至少有一条自我文本（非占位符）」的窗口；没有自我文本的窗口不可能生成 `speaker=self` 的 Assertion，按本体规则直接跳过（12,276 个）。这不是抽样，是确定性规则过滤，清单为 `data/ontology/eligible_ids.txt`。
- 模型：`deepseek-flash`，JSON mode。`--thinking auto`：AI 对话用 low（识别 implicit_adopted L1 更稳），微信对话用 disabled（省 token 且抽取效果足够）。
- Prompt：`pipeline/prompts/ontology_extract_v0.1.txt`，生成版本 `ontology_extract_v0.1.2`；输入为紧凑的 `[mN] 身份: 正文` 行，模型只能看到窗口局部消息。
- 模型输出经 `normalize_window()` 归一化：
  - 局部 `m` id 映射为真实 `brain:<conv>#<seq>` / `wechat:<message_id>`；
  - 每条 Evidence 的 quote 必须是对应消息原文的逐字子串（空白归一化后），否则丢弃该断言并记录 issue；
  - AI 对话：assistant 永不做 Evidence，只可被 `implicit_adopted` 断言通过 `informed_by` 引用为 `ReferencePassage`；AI 对话不产生 relation 断言；
  - 微信：其他人类的消息可为关于我的断言提供辅助 Evidence，但对方自己的故事只进 `branches`；
  - 自动补日期快照（`as_of`，claim/preference/decision 的 `valid_from` 默认窗口日期），不编造精确事件日期；
  - 容错：裸数字 m、单字段 span、stability/status 混淆、缺失 spans、未知日期等会修正或降级而不是让整窗丢失。
- 二次校验：生成 `instances/*.md` 后调用现有 `ontology/validate.py` 的 `validate_file()`，要求 quote 回源数据库、枚举/必填字段齐全、跨文件 id 唯一。

## 可复现命令

```bash
# 1) 生成 eligible 清单（按 sender_name='我' 且去掉 [image] 等占位符后非空）
python pipeline/build_eligible_windows.py
# 2) 试点：16 个代表性窗口（pilot_v1 的复现清单）
python pipeline/extract_ontology.py --ids-file data/ontology/pilot_ids.txt --out data/ontology/pilot_v1 --limit 100

# 3) 全量（≤12000 字符的 eligible 窗口）；可中断重跑，ok 的窗口走缓存
python pipeline/extract_ontology.py --ids-file data/ontology/eligible_ids.txt \
  --out data/ontology/full_v1 --max-chars 12000 --limit 20000 \
  --thinking auto --concurrency 48 --max-total-tokens 45000000

# 4) 改了归一化规则但不想重新调模型：用已保存 raw 重放
python pipeline/rebuild_ontology_from_raw.py --out data/ontology/full_v1

# 5) 复核校验结果
python -c "import json; from pathlib import Path; print(json.loads(Path('data/ontology/full_v1/validation.json').read_text(encoding='utf-8'))['failed'])"
```

密钥：优先 `DEEPSEEK_API_KEY` 环境变量，否则读取 `~/.dsh/.credentials.yaml` 的 `refs.DEEPSEEK_API_KEY`（DSH 已配置凭据）。**key 不打印、不写进输出文件。** 本轮使用前余额约 ¥91.94，结束后可用 `/user/balance` 查看；余额不是评估成功的指标。

## 这轮解决的失败模式

1. 最初把微信断言限制为「仅 self 的原文可作证据」，过严 → 约 939 条断言被丢弃，225 窗 partial。放宽为允许他人消息作为关于我的辅助证据后，重放 raw 恢复到 10,580 ok / 72 partial / 61 error（0 新增 API 调用）。
2. 模型偶发 `m` 写裸数字、单条 span 只有 m、stability 写 current、event_time 只有年月 → 在 normalize 容错，不是捏造：缺日期置 null，status 降级 current。
3. 模型偶发 JSON 截断/多余内容 → 对 61 个 error 窗单独用 `thinking=low` 重试，59 成功，1 partial，1 仍 content_filter。
4. 2 条 AI 对话出现 relation 断言 → 规则禁止并重放 raw，消除最后的 validator failure。

## 仍要做的（不要把这版当终点）

- **73 个 partial**：每条有 1 个左右断言/分支因 quote 不严格、缺 informed_by 等被跳过；窗口其余内容仍有效并通过 validator。可后续专门重试或人工核对。
- **1 个 error**：`wx_7e6af89db3_20260922_2`，模型 `content_filter`；未抽取。
- **13 个 >12000 字符的大窗口**（多为超长上下文/助手压缩摘要）：尚未处理，已单独记录；不能宣称 23,002 全量都完成语义抽取。
- **跨窗口去重/合并没做**：重叠滑窗会抽出重复的断言（同文本重复 281 组，最高 13 次）；不同时间的新旧观点尚未自动 `supersedes` / 合并为一条 TopicThread 时间线。
- **实例还没接进检索**：`ContextService` 仍只搜原始全文；下一步要建本体实例索引（线程/断言/证据/分支），提供 `get_thread` / `neighbors` / `timeline` 等工具并接入 REST/MCP。
- **没有任何语义质量评测**：validator 只保证格式和 quote 回源，不保证「这个断言真的成立、主语是用户、类型正确」。需要 golden set（真实问题+期望证据）和人工抽检。
- **本体 v0.1 仍未覆盖跨断言关系**：`supersedes`/`contradicts` 目前基本没填，是下一轮（时间线/合并）的工作。
