# 本体 v0.1 验证指南（已按 2026-12-22 定稿）

## 文件

- 机器定义：`ontology/v0.1.json`（frozen_at 2026-12-22T19:45+08:00）
- 说明：`ontology/ONTOLOGY.md`
- 手标样例：本地 `data/ontology/examples/`（5 微信 + 5 AI 对话；含个人原文，不入库）
- 校验器：`ontology/validate.py`

## 自动校验

```bash
python ontology/validate.py
```

当前：**10 examples, 10 passed, 0 failed**。

校验内容：
1. frontmatter 必填字段/枚举/ISO 时间；TopicThread 的 `spans` 引用存在。
2. 每条 Assertion ≥1 条 Evidence；无悬空 evidence/informed_by/reference。
3. **证据回源**：`wechat:<message_id>`、`brain:<conv>#<seq>` 的 quote 必须是原消息子串；`user:<ISO>#slug` 为本人确认证据。
4. AI 对话：`participants=["self"]`；evidence 只取 user 消息；assistant 只作 `ReferencePassage`。
5. `implicit_adopted` 必须有 `adoption_level=context`、`adoption_signals`、`informed_by`；`user_confirmed` 必须带 `user:` evidence。
6. 跨文件 ID 不重复。

## 这版已经落地的定稿决定

1. **时间版本观点**：Assertion 带 `valid_from/valid_to/as_of` 与 `supersedes` 字段；不做永久标签。
2. **采纳分级**：`implicit_adopted`（未反驳+继续推进=L1 上下文接受，默认 confidence≤medium；不直接当长期信念）；`self_stated`（L2）；跨场景重复/行动后再升 `internalized`。
3. **滑窗定稿（1A2A）**：私聊同人同日整日大窗（6,000 字 / 350 条，超出步长 315=10% 重叠）；AI 整段；群聊 100 条 / 2,500 字、步长 60=40% 重叠；条数与时间间隔都不是主题硬边界；TopicThread 存多个 spans、可重叠。

## 样例重点 Check

1. `ep_ai_deepseek_20261218_middle_layer.md`
   - 新增 L1 断言 `asrt_claim_*`（implicit_adopted, context）：我把 AI 的“中间层/标准化协调层被挤压”当工作前提，继续追问“缺哪些知识”；带 signals 与 informed_by。
2. `ep_wx_zhou_20260820_leadership.md`（v2：34 条证据、1 thread、1 anecdote branch、6 条断言，含“我也有点赌气”）
3. `ep_wx_zhou_20261029_end.md`
   - 关系断言 `asrt_relation_*` 用 `user_confirmed`，证据含 `ev_user_20261222_zhou_ambiguous`（user: 确认记录）+ 当天消息。
3. `ep_ai_gemini_20261215_nz.md`
   - AI 只取我的 4 句 user 发言作 Evidence；assistant 在 ReferencePassage；`1人/1.15后/预算2w` 为 open_loop planned。
4. `ep_wx_zhou_20260820_leadership.md`
   - TopicThread 单一 span，4 条断言；`open_loop` 与 `event` 分开。

## 下一步（定稿后）

1. 写两个切分器（WeChat / AI）+ 大窗/小窗配置；先跑 10–20 个会话人工检查 TopicThread 质量。
2. 写断言抽取（含采纳信号计算、时间版本、user_confirmed 合并）。
3. 抽完第一版后，用 golden set 评测检索与采纳判断；再调窗口与信号阈值。
