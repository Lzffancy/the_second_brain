# 第二大脑 · 上下文接口 v0.3

> 实现：`brain/context.py`（服务）、`brain/server.py`（REST）、`brain/mcp_server.py`（MCP）。
> 只读接口：返回原始证据与带出处的上下文包，不生成回答，不写原始库。

## 1. 启动

```bash
python run.py serve                    # http://127.0.0.1:8765
python run.py serve --port 9000        # 换端口
python run.py mcp                      # MCP stdio，不占端口
python run.py sources                  # 命令行看覆盖状态
python run.py context "问题" --budget 2000 --json   # 命令行调试
```

> 需要 Python 3.11+（项目依赖 `tomllib`）。如果系统 `python` 是 3.10，请使用本机的 3.12 解释器。

### 鉴权

- `serve` 启动时按顺序取 token：`--token` → 环境变量 `SECOND_BRAIN_API_TOKEN` → `data/api_token`。
- 如果三者都没有，会在 `data/api_token` 生成一个随机 token（`data/` 已被 gitignore）。不要把 token 发到聊天或提交到仓库。
- 除 `GET /health` 外，所有 `/v1/*` 请求都要带 `Authorization: Bearer <token>`。
- 默认只监听 `127.0.0.1`。不要随意改为 `0.0.0.0` 暴露到局域网 / 公网。

PowerShell 示例：

```powershell
$token = Get-Content data\api_token -Raw
curl.exe -s http://127.0.0.1:8765/v1/sources -H "Authorization: Bearer $token"
```

## 2. 接口一览

| 方法 | 路径 | 作用 |
|---|---|---|
| GET | `/health` | 存活检查，返回服务名、版本、是否需要鉴权（不需要 token） |
| GET | `/v1/sources` 或 `/v1/status` | 来源、条目数、覆盖时间、后端状态 |
| POST | `/v1/search` | 检索证据摘要列表，带 `evidence_id` |
| POST | `/v1/context` | 检索并按 token 预算组装带编号的上下文包（给模型注入用） |
| GET | `/v1/evidence?id=<urlencoded evidence_id>` | 按 id 取回完整原文证据 |
| GET | `/v1/conversation?id=<conversation_id>` | 取回 AI 对话的全部消息 |

错误统一为：

```json
{"error": {"code": "bad_request", "message": "..."}}
```

状态码：`400` 参数错误，`401` 未授权，`404` 找不到证据/会话，`500` 内部错误。

## 3. POST /v1/search

请求字段（除 `query` 外均可选）：

| 字段 | 类型 | 说明 |
|---|---|---|
| `query` | string | 必填，问题或关键词，最长 2000 字符 |
| `limit` | int | 1–50，默认 10 |
| `terms` | string[] | 显式检索词；提供时覆盖自动切词 |
| `sources` | string[] | 限定逻辑来源：`deepseek`、`chatgpt`、`gemini`、`claude`、`workbuddy`、`codex`、`claude_code`、`wechat`、`local_files`、`inbox` 等；以 `/v1/sources` 返回为准 |
| `kinds` | string[] | `ai_chat` / `wechat` / `file` / `note` |
| `date_from` / `date_to` | string | 含端点的 `YYYY-MM-DD` |
| `chat` / `sender` | string | 仅微信：会话名或发送者包含匹配 |

`date_from/date_to` 的注意点：微信按消息本地时间精确过滤；AI 对话按其记录中的时间字符串日期过滤，网页版 AI 的时间可能是采集时间（平台没给真实时间时）。不要用它推断真实的长期时间趋势。

请求：

```json
{"query": "我之前关于第二大脑的想法是什么？", "limit": 8, "kinds": ["ai_chat", "wechat"]}
```

响应（节选，`evidence_id` 与 `locator` 为示意值）：

```json
{
  "query": "我之前关于第二大脑的想法是什么？",
  "terms": ["第二大脑", "想法"],
  "count": 2,
  "candidate_count": 3,
  "backends": ["brain", "wechat"],
  "hits": [
    {
      "evidence_id": "brain:webchat.deepseek:<uuid>#0",
      "kind": "ai_chat",
      "source": "deepseek",
      "title": "第二大脑讨论",
      "snippet": "我准备做【第二大脑】……",
      "chars": 31,
      "timestamp": "2026-08-02T11:00:00+08:00",
      "date": "2026-08-02",
      "who": "我",
      "role": "user",
      "locator": {"conversation_id": "webchat.deepseek:<uuid>", "seq": 0},
      "url": "https://...",
      "markdown": "AI对话/....md",
      "rank": 1,
      "score": 0.016
    }
  ]
}
```

- `hits` 只给摘要片段，完整原文用 `/v1/evidence`。
- `score` 是 RRF 融合分，只用于本次排序，不要跨查询比较。
- 结果是**证据**，不是对用户的结论。`role=assistant` 的消息是 AI 说过的，不是用户自述。

## 4. POST /v1/context

请求字段 = `/v1/search` 的全部字段，再加：

| 字段 | 类型 | 说明 |
|---|---|---|
| `token_budget` | int | 200–50000，默认 4000；上下文 + 标题的总预算 |
| `max_item_tokens` | int | 20–20000，单条证据最多占多少；默认约 `min(2000, token_budget/2)`，至少 200 |

```json
{"query": "上下文工程", "token_budget": 1500, "limit": 8}
```

响应：

```json
{
  "query": "上下文工程",
  "terms": ["上下文工程"],
  "context": "# 个人上下文证据\n查询：上下文工程\n...\n[1] ...\n证据ID：...\n原文...",
  "evidence": [
    {"citation": 1, "evidence_id": "...", "kind": "ai_chat", "text": "……",
     "truncated": false, "title": "...", "role": "user", ...}
  ],
  "evidence_count": 3,
  "candidate_count": 21,
  "token_budget": 1500,
  "estimated_tokens": 341,
  "truncated": false,
  "backends": ["brain", "wechat"]
}
```

- `context` 是可以直接拼接到模型提示词里的 Markdown；`evidence` 是同一批证据的机器可读版本，用 `citation` 对应 `[编号]`。
- `estimated_tokens` 是保守估算（中日韩字符约 1 字 1 token、其他约 4 字符 1 token），不是具体模型的精确 tokenizer；预算门限保证 `estimated_tokens <= token_budget`。
- `truncated=true` 表示有证据被单条上限截断，或因预算没放完。可减少 `limit` / 提高预算 / 调小 `max_item_tokens`。
- 给 Agent 的提示语建议：**“引用时保留 [编号] 与 evidence_id；没检索到的个人事实不要编。”**

## 5. 证据回源

### evidence_id 规则

| 类型 | 格式 | 示例 |
|---|---|---|
| AI 对话消息 | `brain:<conversation_id>#<seq>` | `brain:webchat.deepseek:<uuid>#0` |
| 微信消息 | `wechat:<message_id>` | `wechat:123456` |
| 本地文件片段 | `file:<entity_id>#<ordinal>:<sha1前8位>` | `file:local_files:C:\...md#0:1a2b3c4d` |
| 笔记片段 | `note:<entity_id>#<ordinal>:<sha1前8位>` | `note:inbox:a.md#0:1a2b3c4d` |

`GET /v1/evidence?id=<urlencoded>`：

- AI 消息：返回完整 `text`、角色、会话标题、URL/Markdown 路径、`locator.conversation_id/seq`。
- 微信：从 `wechat.db` 按 message_id 取回原始全文、会话、发送者、本地时间、vault 路径。
- 文件 / 笔记：从 `chunks_fts` 对应片段取回文本、路径 / 标题。
- 找不到返回 404；id 非法返回 400。

## 6. 其他 GET

- `/v1/sources` / `/v1/status`：`brain`（对话/消息/笔记/文件/块的数量）、`wechat`（会话数、已索引消息数、首末时间）、`derived`（窗口、候选数量）、以及按逻辑来源汇总的 `sources`。`derived` 当前只做状态展示，不参与排序。
- `/v1/conversation?id=...`：只接受 `brain.db` 的 AI 会话 id，返回会话元数据 + 全部 `messages`（seq、role、content、created_at）。微信请用 `search` + `get_evidence`。
- `/health`：`{"ok": true, "service": "second-brain-context", "version": "0.3.0", "auth_required": true}`。

## 7. 在 Agent 产品里接入 MCP

任何支持 **MCP stdio** 的 Agent 产品都可以把 `python run.py mcp` 配成 server，例如配置形状：

```json
{
  "mcpServers": {
    "second-brain": {
      "command": "<python 3.11+ 的完整路径>",
      "args": ["<项目目录>/run.py", "mcp"],
      "cwd": "<项目目录>"
    }
  }
}
```

具体字段名（`mcpServers`、`command`、`args`）由各客户端定义，以它的文档为准。若客户端不支持 `cwd`，把项目目录写成 `run.py` 的绝对路径，并保证 `command` 是能运行该项目的 Python 3.11+。

服务声明的工具：

| 工具 | 作用 |
|---|---|
| `search` | 同 `POST /v1/search` |
| `get_context` | 同 `POST /v1/context`；**Agent 最常用的入口** |
| `get_evidence` | 同 `/v1/evidence` |
| `get_conversation` | 同 `/v1/conversation` |
| `list_sources` | 同 `/v1/sources` |

协议细节：行分隔 JSON-RPC 2.0；支持 `initialize`（协商 `2025-06-18` / `2025-03-26` / `2024-11-05`）、`notifications/initialized`、`ping`、`tools/list`、`tools/call`；`tools/call` 返回 `content:[{type:"text", text: JSON}]` 与 `structuredContent`，工具级错误返回 `isError: true`。stdout 只输出协议消息。

用本仓库的客户端脚本验证：

```bash
python demos/demo1_mcp.py "上下文工程" --budget 1500
```

## 8. 当前限制

- **词法检索，不是语义检索**：没有 embedding / 向量 / rerank。自然语言问题会被启发式切词；找不到时请换更具体的词，或显式传 `terms`。同义表达（例如“心情低落” ↔ “沮丧”）召回有限。
- **只读**：没有 `capture` 写入接口；Agent 还不能通过 API 把新笔记写回来。
- **不生成答案**：回答由调用方 Agent 的模型负责；本接口只给带出处的证据。调用方必须保留引用，不能把 assistant 的话当作用户事实。
- **数据滞后**：接口读的是当前库里的内容；`collect` 仍是手动的（自动同步未做）。

