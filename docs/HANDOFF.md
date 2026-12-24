# 交接状态 · 2026-12-22

> 可视化进度图：[ONTOLOGY_STATUS.html](ONTOLOGY_STATUS.html)（素材 → 本体 → 检索 → Agent 的七格进度、已有规则与缺口清单）。

## 当前基线

- 需求：`docs/REQUIREMENTS.md` v0.2 —— 核心是**开放的个人上下文数据层**：收得全、理得清、找得到、给得出、任何 Agent 或直接 API 都能用；画像/导师/规划先做 demo。
- 上一个工作流（已提交，HEAD 之前）：微信全量解密入库（1,144 会话 / 614,538 消息）、`data/full_run_20261222/` 全量切窗与候选、`ontology/` 个人记忆本体 v0.1、`pipeline/` 确定性派生脚本。
- 关键数据（运行时，gitignored）：`data/brain.db`（AI 对话/文件索引）、`data/wechat/wechat.db`（原文）、`data/wechat/wechat_search.db`（FTS）、`data/full_run_20261222/derived.db`（窗口/候选）。

## 2026-12-22 深夜：Ontology 语义抽取第一版（已完成主体）

- 使用 DSH 已配置的 DeepSeek 凭据（`deepseek-flash`）与 `pipeline/extract_ontology.py`，对 10,713 个含自我文本的 eligible 窗口（>12,000 字符的 13 个大窗暂缓）做了本体 v0.1 语义抽取。
- 结果：**10,639 ok / 73 partial / 1 content_filter error**；产出 **12,550 TopicThread / 33,832 Assertion / 90,128 Evidence / 15,612 Branch**；`ontology/validate.py` 校验 **12,550/12,550 通过**。
- 数据位置（gitignored）：`data/ontology/full_v1/threads.jsonl`、`instances/*.md`、`raw/`、`windows/`、`final_summary.json`、`validation.json`。详细设计/复现命令见 `docs/ONTOLOGY_EXTRACTION.md`。
- 新代码：`pipeline/extract_ontology.py`、`pipeline/rebuild_ontology_from_raw.py`、`pipeline/prompts/ontology_extract_v0.1.txt`；测试：`tests/test_ontology_extract.py`。
- 下一步：跨窗去重与合并 → 构建本体实例检索（thread/assertion/evidence/neighbors/timeline）并接入 ContextService → golden set 语义质量评测 → 补 13 大窗、partial 重试 → 画像/规划 demo。
- **实体层小批审查（待用户反馈）**：`data/ontology/entity_review_v1/review.html`，说明见 `docs/ENTITY_REVIEW.md`（64 条样本；Topic 14 组归并候选 + 7 边界题、Project 4 组、13 Person 候选、1 别名候选、结构边统计）。用户点选后导出 JSON 再固化。
- **用户授权后已固化最终实体/关系层（2026-12-23 00:00 前后）**：`data/ontology/final_v1/ontology.db`（SQLite）＋`entities.jsonl`＋`threads_normalized.jsonl`＋`summary.json`，说明见 `docs/ONTOLOGY_FINAL.md`。26,916 个规范实体（Person 561 / Topic 25,796 / Project 559）＋113,747 条关系边；5 类孤儿检查全 0，`PRAGMA integrity_check=ok`。用户表示「我只要最终的 ontology」，不再等逐项审查反馈；Lead 按审查页建议代审 `feedback_auto.json`（13 组 Topic 合并、4 组 Project、1 别名；8 项拒绝，其中撤回天气→深圳天气，机械归一化跳过 ReAct/React 与 KM/Km）。下一步：把 `ontology.db` 接进 ContextService / REST / MCP，再用 golden set 评测。
- **P0 可信度基线 v1 已跑（2026-12-23 00:2x）**：见 `docs/EVALUATION.md`。私有评测材料在 `data/eval/`（44 题 golden：38 可回答 + 6 无答案；100 条审计样本；AI 预审 deepseek-v4-pro）。基线结果：词法 hit@5 = 7/38 (18.4%)；语义 AI 预审 main 60 = 41 pass / 15 minor / 4 fail（严格 68.3%，fatal 6.7%）；全部 implicit_adopted 20 = 15 pass / 2 minor / 3 fail；无 self 证据 20 条 = 1 pass / 1 minor / 18 fail。最关键系统性问题：2,342 条（6.9%）speaker=self 的断言没有任何 self 证据，风险补样 90% fail，多为把其他群友第一人称自述误归给我。下一步先隔离/重标这些断言、人工复核 main 60，再进 P1 去重与 P2 检索接入。

## 本轮做了什么（Demo 1 纵向切片）

1. `brain/context.py`：只读统一检索服务。合并 `brain.db`（AI 对话/文件/笔记）与 `wechat_search.db`；自然语言启发式切词；多词多后端 FTS5/LIKE + 稀有词加权 + RRF；用户本人发言略加权；证据 id、角色、locator；`get_context` token 预算组装；`get_evidence` 四类 id 回源；`get_conversation`；`status`。
2. `brain/server.py`：stdlib HTTP API（ThreadingHTTPServer），默认 `127.0.0.1:8765`，Bearer token（`data/api_token` 自动生成，gitignored），只读路由 `/v1/search`、`/v1/context`、`/v1/evidence`、`/v1/conversation`、`/v1/sources`、`/health`。
3. `brain/mcp_server.py`：无依赖 MCP stdio server，5 个工具；支持协议版本协商；工具错误 `isError`。
4. `brain/cli.py`：新增 `serve` / `mcp` / `context` / `sources` 子命令。
5. `demos/demo1_http.py`、`demos/demo1_mcp.py`：只走公开接口的参考客户端；MCP demo 会真实启动 `run.py mcp` 并完成 initialize → tools/list → tools/call。
6. `tests/test_context_api.py`：6 项新测试；`README.md`、`ARCHITECTURE.md` 更新；`docs/API.md`、`docs/DEMO1.md` 新增。

## 已做的设计决定

- **先只读，不先做写入**：Demo 1 的最小闭环是找回+引用；`capture` 留作下一步。接口不修改 raw / brain.db / 微信库。
- **证据 id 兼容 ontology**：AI 消息 `brain:<conv>#<seq>`，微信 `wechat:<msg_id>`；文件和笔记带内容哈希。`role=assistant` 明确标注，不当用户事实。
- **检索不做假语义**：现在没有 embedding 就不声称有；用 FTS5 trigram + 启发式切词 + RRF，弱点是同义改写召回差。下一步把向量召回作为新列表并入 `_ranked_hits` 的融合层。
- **derived.db 暂不参与排序**：窗口/候选是研究产物，Demo 1 直接对一手全文检索；后续语义抽取结果再接入。
- **MCP + REST 并存**：REST 是通用基本盘；MCP 是 Agent 产品零代码接入适配；演示都走公开接口（HTTP 或 MCP），不绕过直接读库。
- **本地优先**：默认回环、Bearer token、不记录查询；文档不写真实个人原文或联系人。

## 验证结果

- 真实数据：`run.py sources` 正常；HTTP 服务经 `run.py serve` 启停 + `/health` / `/v1/context` / `/v1/evidence` / `/v1/sources` 实测通过；MCP stdio demo 退出码 0，查询“上下文工程”经 `get_context` 返回 3 条跨 AI 对话 + 微信证据（341/900 tokens）。
- 新测试 6/6 通过；全量测试 21/22，唯一失败 `test_browser_collector` 是本机 Chrome 启动超时（既有、与本轮无关）。
- 环境注意：系统默认 `python` 为 3.10.2（缺 `tomllib`），须用本机 Python 3.12.14；在 DSH workspace-write 沙箱里 `tempfile` 默认目录会 ACL 拒绝，验证测试时把 `tempfile.tempdir` 指向 `data/tmp/testwork` 并替换 `mkdtemp` 为继承目录的 `os.makedirs`（未改项目测试）。普通终端应无此问题。

## 下一步（按优先级）

1. **真实 Agent 产品接入实测**：把 `python run.py mcp` 配进一个你日常用的 MCP Agent（下一个真实问题列表），确认工具 schema、返回体量、语言与引用格式在真实客户端里可用。
2. **eval set**：用 Demo 1 问题建 20–50 条“问题→期望证据”，量化 Top-K 命中率/引用正确率；据此调切词与融合权重。
3. **向量混合检索**：选可配置 embedding 提供方，向量索引可重建；与 FTS 候选在 RRF 或 rerank 合并；未配置时保持纯词法可用。
4. **模型回答 demo**：`demo1_answer.py` 调模型 API，用 `get_context` 的上下文产出带引用回答；评测引用是否真实。
5. **capture 写入**：API + MCP 可选工具，按来源/敏感性控制；写入可审阅层，不直接污染原始证据。
6. 自动同步 / 调度（O1）、手机笔记、豆包等自动采集路径仍未做。

## 常用命令

```bash
python run.py sources
python run.py context "上下文工程" --budget 1500 --limit 5
python run.py serve --port 8765
python demos/demo1_http.py "上下文工程" --budget 1500
python demos/demo1_mcp.py "上下文工程" --budget 1500
python -m unittest tests.test_context_api -v
```

真实个人库不要提交：`data/`、`vault/`、`inbox/`、`config.toml` 已在 `.gitignore`。
