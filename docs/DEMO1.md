# Demo 1 · 跨 AI 接力与找回（首个纵向切片）

> 目标（来自 [REQUIREMENTS.md](REQUIREMENTS.md)）：把散落在各个 AI 对话、本地文件、微信里的个人上下文，任何 Agent 产品或直接 API 都能找回来；每条结果带出处。
> 本切片是**只读、词法检索版**：先打通工程链路，不包含 embedding、LLM 回答生成和写入接口。

## 1. 用户故事

用户在 ChatGPT / 豆包 / DeepSeek / Gemini 里聊过一个想法，或在 WorkBuddy、笔记、微信里留下过线索。换一个 Agent 产品后，它先调用第二大脑的 `get_context`，拿到带编号的原始证据，再用自己的模型回答，并引用 `[1]` / `evidence_id`。用户能展开引用回到原始对话或消息。

## 2. 已打通的东西

```
原始数据（brain.db / 微信 wechat.db + wechat_search.db）
        │
        ▼
brain/context.py · ContextService（只读）
  ├─ 自动切词（可显式 terms 覆盖）
  ├─ FTS5 trigram / LIKE 多词召回 + 稀有词加权 + RRF 融合
  ├─ 用户本人发言略加权
  ├─ 证据 id / 来源 / 时间 / locator
  └─ 按 token 预算组装上下文 / 按 id 回源原文
        │
        ├── REST API（brain/server.py，Bearer token，127.0.0.1:8765）
        ├── MCP stdio（brain/mcp_server.py，5 个工具）
        ├── CLI（run.py context / sources）
        └── demo 客户端（demos/demo1_http.py、demos/demo1_mcp.py）
```

**检索范围**：`brain.db` 中的 AI 对话（DeepSeek / Gemini / ChatGPT / WorkBuddy / Codex）、本地文件索引、笔记；`wechat_search.db` 中的微信消息。微信原文通过 `wechat.db` 回源。

**为什么没接 derived.db**：`data/full_run_20261222/derived.db` 是窗口化 + 候选召回研究层（23,002 窗口 / 70,618 候选），当前不决定最终召回质量；Demo 1 先直接用一手全文 FTS，derived 只在 `/v1/sources` 展示状态。后续语义抽取的产物可以作为新的检索信号并入融合层。

## 3. 怎么跑

前提：在项目根目录，用 Python 3.11+（本机是 3.12.14；系统默认 `python` 是 3.10，不带 `tomllib`）。

```bash
python run.py sources
python run.py context "上下文工程" --budget 1200 --limit 3

# 方式 A：直接 HTTP
python run.py serve
# 另一个终端：
python demos/demo1_http.py "上下文工程" --budget 1200 --limit 3

# 方式 B：MCP（模拟一个 MCP Agent 客户端）
python demos/demo1_mcp.py "上下文工程" --budget 1200 --limit 3
```

MCP 接入真实 Agent 产品：把 `python run.py mcp` 配成该产品的 MCP stdio server（配置形状见 [API.md](API.md) 第 7 节），然后让它调用 `get_context`，把返回的 `context` 放进提示词，再按 `[编号]` 引用。模型由 Agent 自己的模型完成，不需要本仓库的模型 key。

## 4. 本次实测（2026-12-22，使用真实库）

- `/v1/sources` / `run.py sources`：brain 299 对话 / 1,705 消息 / 1,302 文件 / 8,792 检索块；微信 1,144 会话 / 528,572 条可检索消息；derived 23,002 窗口 / 70,618 候选。
- 真实 HTTP 服务（`run.py serve` + `data/api_token`）：
  - `GET /health` → 200，`auth_required: true`；
  - 无 token 的请求 → 401；
  - `POST /v1/context`（查询“上下文工程”，预算 700，limit 3）→ 3 条证据，估算 341/700 tokens，返回 `brain:` AI 对话与 `wechat:` 微信两类证据；
  - `GET /v1/evidence?id=...` → 200，取回完整原文。
- MCP stdio demo 退出码 0：`initialize` 协商协议 `2025-06-18`，`tools/list` 返回 5 个工具，`tools/call get_context` 经 JSON-RPC 取回 3 条证据。
- 新测试 `tests/test_context_api.py`：6/6 通过（统一检索与过滤、自然语言切词、预算/证据回源、来源状态、HTTP 鉴权与路由、MCP 协议）。
- 全量测试：22 项中 21 项通过；`test_browser_collector` 因本机 Chrome 启动超时失败（既有测试，不涉及本次改动）。

> 文档不贴真实个人数据原文；上面只记录数量与接口行为。

## 5. 验收对照

| 要求 | 状态 |
|---|---|
| 一个查询同时命中 AI 对话、微信、本地文件 | ✅ 已实现并测试 |
| 每条证据有稳定 id、来源、时间、角色 | ✅ |
| 支持任意 Agent 经 MCP 调用 / 直接走 HTTP API | ✅ 协议与 demo 已验证；**还没在第三方 Agent 产品里实测** |
| 按 token 预算返回带引用上下文的包 | ✅ `get_context` |
| 可以展开引用核对完整原文 | ✅ `get_evidence` |
| 只读、本地、token 鉴权、不记录查询 | ✅ |
| 嵌入模型 / 向量检索 | ⏳ 未做，下一步接在 RRF 融合层 |
| Agent 写入 capture / 让想法回流 | ⏳ 未做 |
| 生成带引用的最终回答 | ⏳ 由调用方 Agent 负责；可另做 `demo1_answer.py` 用模型 API 验证 |
| 自动持续同步 | ⏳ 未做（另属 O1） |

## 6. 下一步

1. 在一个真实 MCP Agent 产品里接入 `run.py mcp`，用真实问题验收并记录问题列表。
2. 建 20–50 条评测问题 + 期望证据，量化 Top-K 命中率；加入 embedding 混合检索和 rerank。
3. 用模型 API 做 `demo1_answer.py`：接收 `get_context` 结果，输出带 citations 的回答，并检查引用是否正确。
4. `capture` 写入接口（来源可追溯、去重、只写入 inbox / 待审核层）。
5. 后台定时同步（O1）与客户端调度。

