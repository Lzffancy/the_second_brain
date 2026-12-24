# 个人记忆本体 v0.1（定稿 · 2026-12-22）

> 机器定义：`ontology/v0.1.json`　校验：`python ontology/validate.py`　手标样例：本地 `data/ontology/examples/`（个人数据，不入库）
> 冻结决定：① 观点按时间快照存，不做永久人格标签；② 滑窗按会话类型自适应（私聊大窗、AI 整段、群聊小窗）；③ AI 观点采纳按反应信号分级（未反驳+继续推进=L1 上下文接受）。

## 1. 核心规则

1. **Person 只建真实的人**（我、家人、朋友、同事、群成员）。AI 模型不进本体，不建“我和模型的关系”。
2. **AI 对话抽的是“我的思想”**：提问、判断、概念、决策、未决问题。assistant 回答只作 `ReferencePassage`，永不自动成为 `Assertion`。
3. **观点是带时间的快照**：`valid_from / valid_to / as_of`；新观点与旧观点冲突时新条 `supersedes` 旧条，旧条保留、不删除；查询默认取 `current`，也可查任意日期。`stability` 只是复用权重，不是永久标签。
4. **每条 Assertion 至少 1 条 Evidence**；证据可来自 `wechat:`、`brain:` 或 `user:`（本人后续确认的关系变化、自我判断等，`user:<ISO>#<slug>` 记录）。
5. **主记忆单元是 `TopicThread`**（旧称 Episode）：由多段 `spans` 组成、可重叠、可跨时间间隔；窗口大小只是抽取参数，不是主题边界。

## 2. 采纳分级（AI 对话）

| 等级 | 判定 | store |
|---|---|---|
| L0 参考 | AI 说完，我无后续发言或换话题 | 仅 `ReferencePassage`，不抽 Assertion |
| L1 上下文接受 | 我没反驳，并顺着前提继续问/推进（“那这一部分…”“缺哪些知识”） | `epistemic=implicit_adopted`，`adoption_level=context`，`confidence≤medium`，`informed_by` 指向参考文；**不直接当长期信念** |
| L2 明确认领 | 第一人称复述/下结论/决定：“我觉得…”“我决定…” | `self_stated`，`adoption_level=endorsed`，confidence high |
| L3 跨场景沉淀 | 同观点在别的会话/微信/笔记再次出现，或落到行动 | 多条证据合并，`adoption_level=internalized`，仍保留时间版本 |

**信号**：肯定词（对/是的/确实）；延续词（那/所以/然后/按这个）；深化请求（怎么落地/缺哪些）；第一人称认领；跨会话重复；行动。
**不采纳**：反驳（不是/不对/我觉得相反/但是）；退出（算了/先这样/换话题/只回表情）；**沉默不算认同**（必须存在我的后续回合）。
**关于我本人的评价性观点**：仅“嗯/好/表情”不足以升 L2；需第一人称复述、跨场景重复或行动。

## 3. 类（9 个）

| 类 | 说明 | 关键字段 |
|---|---|---|
| `Session` | 原始会话容器（微信私聊/群、AI 对话、文件、笔记） | id、source_type、platform、raw_ref |
| `Person` | 真实的人（我、联系人、群成员） | id、name、role、aliases |
| `TopicThread` | 主记忆单元（主题线；旧称 Episode） | id、thread_kind、source_type、session_id、spans[{start_ref,end_ref,start,end}]、time_confidence、participants、topics、projects、assertion_ids、evidence_ids、reference_ids |
| `Assertion` | 原子记忆（带时间版本） | id、assertion_type、text、speaker、epistemic、adoption_level、adoption_signals、status、event_time/valid_from/valid_to/as_of、stability、confidence、evidence_ids、informed_by |
| `Evidence` | 原文证据或确认记录 | id、source_ref（wechat:/brain:/user:）、speaker、time、quote |
| `ReferencePassage` | AI 助手/文档/网页参考文本 | id、source_kind、model、source_ref、excerpt |
| `Topic` | 主题/概念，可多标签、可扩展 | name、aliases、parent |
| `Project` | 正在推进的项目 | name、status、goal |
| `Artifact` | 图片、文件、链接、语音 | id、kind、path |

## 4. 枚举

- `assertion_type`：event / preference / open_loop / relation / claim / decision / question / profile_fact
- `epistemic`：self_stated / implicit_adopted / other_stated / inferred / user_confirmed
- `adoption_level`：context / endorsed / internalized
- `status`：occurred / planned / current / cancelled / hypothetical / superseded
- `stability`：volatile / contextual / recurring / settled
- `speaker`：self / other_human
- `source_type`：wechat_direct / wechat_group / ai_chat / local_file / note / image / voice
- `thread_kind`：experience / thought / mixed
- `time_confidence`：exact / inferred / unknown
- `confidence`：high / medium / low

## 5. 切分（滑窗，按会话类型自适应）

| 来源 | 窗口 | 重叠 | 说明 |
|---|---|---|---|
| 私聊 1v1 | **同人同日整日大窗**：字数 6,000 为主、消息数上限 350 | 超出才切，步长 315 条（10% 重叠） | 一次调用在窗内输出 0–N 个 TopicThread；不密滑 |
| AI 对话 | **整段**或 ≤6–10 个用户回合（4–6k 字） | 溢出时贴 1 个用户回合 | 通常 1 段 1–2 次调用 |
| 群聊 | **100 条 / 2,500 字**（先到者为准） | **40%（步长 60 条）** | 多人插话、多线程并行；重复率约 26–31% |
| 长文/笔记 | 按标题/段落 | 无或 1 段 | — |
| 边界疑点 | 前后各 10 条 | 无 | 只在评测失败/边界有疑时二次调用强模型 |

时间间隔（如跨 30 分钟、跨夜）只作**软特征**：同题可接上并记 `time_gaps`，不强制切开；条数阈值同样不是边界。
流程：大窗/小窗 → 窗内模型返回多个主题线的 `spans` → 相邻窗按同主题合并（`continues`）→ 存为一条 TopicThread 的多个 spans；一个消息可属于多个 thread（重叠）。

2026-12-22 定稿参数（1A2A）：私聊同人同日 6,000 字 / 350 条（超出 10% 重叠，步长 315）；群聊 100 条 / 2,500 字、40% 重叠（步长 60）；AI 整段 ≤6–10 用户回合。

## 6. 硬校验（validate.py）

1. frontmatter 必填与枚举、ISO 时间、spans 引用存在。
2. 每条 Assertion 有 ≥1 Evidence；evidence_ids/informed_by 不悬空。
3. quote 必须是 `wechat.db`/`brain.db` 原消息子串；`user:` 证据必须带 ISO 时间戳格式 `user:<ISO>#<slug>`。
4. AI 对话：participants 只能 `["self"]`；Evidence 只能取 user 消息；assistant 只能在 ReferencePassage；`implicit_adopted` 必须有 adoption_signals 与 informed_by；`user_confirmed` 必须带 `user:` 证据。
5. 跨文件 ID 不重复。


## 7. 分支（Branches）：按人的谈话主线切

- `TopicThread` 的边界是**谈话主线/议程**，不是词汇主题；同一主线内对方举例、补充经历、短暂跑题放 `branches`。
- `branch` 字段：`id / title / branch_type（anecdote,evidence,aside,joke,objection,elaboration,example） / owner（self|other） / spans / summary / relation_to_main / evidence_ids`。
- 对方的故事（owner=other）只作 other_stated 背景，不生成我的 Assertion；我的回应/评价（如一句带自我情绪的插话）才生成 my Assertion。
- 示例：一段私聊整日为一个 TopicThread；对方讲前同事跳槽、上课、涨薪 = `anecdote, other` 分支；社区群里的感叹式自述 = `elaboration, self` 分支。
