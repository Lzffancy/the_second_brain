# 实体层小批审查 · entity_review_v1

> 这是给用户「可视化验证」的候选审查包，不是最终实体库。
> 打开：`data/ontology/entity_review_v1/review.html`（离线单文件，数据 inline 嵌入）。
> 后续：用户授权按 lead 判断代审，已用 `feedback_auto.json` 固化 `data/ontology/final_v1/`（见 `docs/ONTOLOGY_FINAL.md`）。本页保留作为审查记录；用户后续仍可覆盖决定。

## 范围

- **64 条 TopicThread**：2026-12-15 全部 38 条 ∪ 2026-12-14..21 带 Project 的 28 条（并集 64）。
  这是一个有目的性的切片，不是随机抽样，不代表全库比例。
- 样本内：175 Assertion / 423 Evidence / 60 Branch / 177 个原始 Topic 标签 / 21 个原始 Project 标签。
- 来源：AI 对话 9、微信私聊 27、微信群 28。
- 涉及：14 个直接 wxid（13 个候选 Person + 1 个文件传输助手）、11 个群聊 Session。

## 页面里可以审什么

1. **Topic 候选**：14 组建议归并（9 high + 5 medium），29 个原始标签参与合并；另列 7 组边界题（14 个标签，上下位/相关但不等同，建议不合并）。177 个原始标签全部可见；未处理保持 pending。候选归并后 177 → 162（仅预览）。
2. **Project 候选**：4 组来自模型的别名候选；另列 7 个「类型存疑」标签（可能是组织/课程/主题，不是 Project）和 7 个 Topic/Project 跨类型同名冲突。
3. **Person 候选**：按 `wxid` 分组，13 个候选真人；filehelper 与 11 个 `@chatroom` 明确不进 Person；1 个来自 relation 断言的别名候选（微信显示名 Invisible ↔ 林浩鹏），需用户确认。
4. **64 条线程**：可搜索/按来源过滤；展开每条看候选归一后的 Topic/Project 映射、原始标签、Assertion、引用原文。
5. **关系层**：结构边统计（Thread→Topic 196、Thread→Project 29、Person→Thread 26、Assertion→Evidence 306）；展示样本边；仅有 1 条 relation 断言（林浩鹏）供确认，不自动推断 Person→Person。

## 怎么用

1. 打开 review.html；
2. 每个候选/边界题点 `应合并` / `不合并` / `待定`（别名题为 `是同一人` 等）；可写备注；
3. 点右上角「导出反馈 JSON」，得到 `entity-review-feedback.json`；
4. 把文件交给我，后续按你的决定固化受控词表 / 别名映射，再放量。

所有交互只保存在浏览器 `localStorage`（key: `sb_entity_review_v1_feedback`），不写后端、不改任何数据文件。
「清空我的标记」会清 localStorage 和当前页面状态。

## 生成与数据

- 脚本：`pipeline/build_entity_review.py`；模板：`pipeline/templates/entity_review.html`
- 原始 LLM 归并提案：`data/ontology/entity_review_v1/topic_clusters_raw.json`、`project_clusters_raw.json`
- 页面数据：`review_data.json`；原线程快照：`sample_threads.jsonl`
- 模型归并提案里有重复/错配（模型输出质量有限，已人工筛掉低置信、上下位错误候选）。页面上的候选是筛选后的结果。

## 这轮确认后的下一步

把用户反馈应用到 `topic_aliases` / `project_aliases` / `person_aliases` 小批种子，再：
1. 用同一规则批量处理全库 177→全量 18k 原始 Topic（先高频，长尾 pending）；
2. 固化 `entities` 表与 `thread_topics/thread_projects/thread_participants` 关联表；
3. 再接 ContextService 检索。
