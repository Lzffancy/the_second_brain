# 架构与数据流

## 定位

**稳定层留给程序，不稳定层交给 agent。**

```
采集 Ingest ──► 归一化 Normalize ──► 存储 Store ──► 索引 Index ──► 使用 Retrieve
  ├─ 代码适配器（确定、可重复）：本地会话 / 文档 / inbox 笔记 / 微信 / agent 交接的 JSONL
  └─ agent（判断、看页面）：用用户真实浏览器/客户端浏览对话 → 写 inbox/web/*.jsonl → 程序入库
```

| 层 | 代码 | 职责 |
|---|---|---|
| 采集 | `brain/adapters/*` | 代码适配器把各来源变成标准条目；网页对话由 agent 按 `docs/AGENT_INGEST.md` 交接成 JSONL，`webingest.py` 校验接收 |
| 归一化 | `brain/adapters/base.py`、`models.py` | 统一为 `Conversation` / `Note` / `FileRef` 三种对象；后面的层不感知来源细节 |
| 存储 | `brain/pipeline.py`、`db.py`、`vault.py` | ① `data/raw/<source>.jsonl` append-only 归档（同一记录只写一次）；② `vault/` Obsidian Markdown；③ `data/brain.db` SQLite |
| 索引 | `db.py`（`chunks_fts`，FTS5 trigram） | 对话按消息、笔记整篇、文件按提取文本切块入 FTS；标题同表可搜 |
| 使用 | `search.py`、`review.py`、`cli.py` | 检索（长词 MATCH、短词 LIKE 兜底、按对话/文件去重）、导出上下文、回顾报告 |

三层存储：**raw 是事实**（可重放），**SQLite 是检索与目录**（唯一查询入口），**Markdown 是视图**（给人看、给 Obsidian、可 git）。`reset --source X` 删某来源的 SQLite 派生数据与 md，再 `collect` 重建。

## 数据模型

- `conversations`：`id`（`source:source_id`）、source、platform、title、started_at、updated_at、url、participants、message_count、raw_ref、markdown_path、hash
- `messages`：`<conv_id>#seq`、role（user/assistant/contact/system/unknown）、content、created_at
- `notes`：同对话结构，正文单字段
- `files`：path（唯一）、name、ext、size、mtime、sha256、summary、excerpt、markdown_path
- `chunks_fts`：text、title、entity_type、entity_id、conversation_id、source、created_at、ordinal；`tokenize='trigram'`
- `ingest_state`：`(kind, key) -> fingerprint(mtime:size)`，做增量跳过（文件类、inbox、webingest）
- `raw_ref` 形如 `data/raw/codex.jsonl#<rid>`；`rid = <entity_id>#<digest16>`

## 适配器契约

```python
class Adapter:
    def collect(self) -> Iterator[Conversation | Note | FileRef]
```

- 每次 `collect` 只产出新增或变化的条目；会话类 id 确定，重复产出被 upsert 覆盖
- 失败只 `self.warn(...)` 或抛异常，pipeline 记录后继续跑其他适配器
- 不直接写库；raw / Markdown / SQLite 由 pipeline 统一落盘

## 网页采集：CDP 自动 + 交接入库两条路

- **CDP 自动（webchat）**：`brain/adapters/webchat.py` 读 `brain/browser/sites.json`，起 `brain/browser/collect.mjs`（Node 22 内置 `WebSocket`/`fetch` 直连 Chrome DevTools Protocol）。浏览器固定用独立配置目录 `data/chrome-profile`，每站首次 `login <site>` 弹可见窗口登录一次，Cookie 存在该目录，后续无头复用。**不要**用目录联接/复制方式借用真实 Chrome 配置目录：实测 Chrome 的图像绑定加密会在新路径启动时清理不可解密的 cookie，把真实配置里的登录态一起清掉（cookie 库只剩十几条追踪 cookie）。采集器自动滚动历史列表、收集匹配 `link_regex` 的链接、逐条进入详情按选择器拆 user/assistant（选择器缺失时退回整页正文 `unknown`），已入库的 id 通过 `seen` 跳过实现续采。
- **交接入库（webingest / `ingest`）**：CDP 覆盖不到的来源（豆包客户端、导出文件、手贴文本）由 agent 或人整理成 `inbox/web/*.jsonl`；`webingest.py` 逐条校验 `source`/`messages`/`content`，补标题与 `source_id`（url 末段或内容哈希），id = `web.<source>:<source_id>`，坏行跳过并报告行号原因；同 id 重复投递幂等覆盖。原始交接文件保留原地，入库另写 `data/raw/web.<source>.jsonl`。

## 微信解密

1. 定位 `xwechat_files/*/db_storage/message/message_*.db`（跳过 `biz_message_*` 公众号库）
2. `wx_key.initialize_hook(微信 pid)` → `poll_key_data()` 取 32 字节密钥，缓存 `data/wechat/key.json`；取不到就跳过并提示
3. `decrypt_sqlcipher`：按 SQLCipher 4 页结构做 AES-256-CBC 解密，自动尝试 `reserve∈{48,80}` × 两种 IV 布局，以首块明文 `SQLite format 3\0` 校验；解密副本写到 `data/wechat/decrypted/`
4. 自适应找消息表（列名匹配 content/talker/time/type/sender）；按 talker 归并为 `微信：<talker>`，`sender=1` 记 `user`，对方记 `contact`，非文本消息转占位符

## 统一上下文层与开放接口（Demo 1）

```
brain.db（AI 对话 / 笔记 / 本地文件索引）
wechat_search.db（微信 528k 条可检索消息）           ──► ContextService ──► REST API（Bearer token）
wechat.db（微信原文，按 message_id 回源）                         │        MCP stdio（tools/list + tools/call）
derived.db（窗口 / 候选：仅状态展示，暂不参与排序）               │        CLI（context / sources）
                                                                    ▼
                                                   任意 Agent 产品 / 直接 API 调用方 / 参考 demo
```

- **`brain/context.py` · ContextService**：只读连接各库。`search` 返回带 `evidence_id` 的片段列表；`get_context` 按 token 预算组装带 `[编号]` 的上下文包；`get_evidence` 按 id 回源原文；`get_conversation` 取完整 AI 会话；`status` 返回来源覆盖。
- **检索流程**：自然语言问题 → `extract_terms` 启发式切词（可被显式 `terms` 覆盖）→ 各后端 FTS5 trigram（≤2 字短词回退 `instr`/LIKE）取候选 → 按每个词的候选规模做稀有词加权，再做 Reciprocal Rank Fusion → 用户本人发言略加权（其他人和 AI 回答仍保留）→ 顶层取 `limit` 条。没有 embedding；后续向量召回只需并入同一融合层。
- **证据 id 契约**：AI 消息 `brain:<conversation_id>#<seq>`；微信 `wechat:<message_id>`；文件/笔记为 `<file|note>:<entity_id>#<ordinal>:<sha1前8位>`。`get_evidence` 支持这四类；`get_conversation` 只接受 brain.db 的 AI 会话 id。AI 助手回复会作为证据返回，但 `role` 明确标为 assistant，不能被当作用户本人的陈述。
- **上下文包**：每条证据含 `citation`、`evidence_id`、kind、来源、标题、时间、`who`/role、原文片段（按预算可能截断）和 `truncated`；外层返回 `terms`、`candidate_count`、`estimated_tokens`、`token_budget`、`backend`。token 按中英混合保守估算，不是具体模型的精确 tokenizer。
- **`brain/server.py`**：stdlib `ThreadingHTTPServer`，默认只绑 `127.0.0.1:8765`；除 `/health` 外均要 Bearer token（默认存 `data/api_token`，首次生成，已 gitignore）。`POST /v1/search`、`POST /v1/context`、`GET /v1/evidence?id=...`、`GET /v1/conversation?id=...`、`GET /v1/sources`。日志不记录查询串。
- **`brain/mcp_server.py`**：stdio 行分隔 JSON-RPC 2.0，无第三方依赖；暴露 `search`、`get_context`、`get_evidence`、`get_conversation`、`list_sources`；`initialize` 协商协议版本，`tools/call` 同时返回 content text 与 structuredContent（失败返回 `isError=true`）。
- **边界**：接口只读，不改 raw / brain.db / 微信库；不调用模型、不生成回答。Demo 的上下文组装证明的是 Agent 可把证据注入自己的模型；`capture` 写入、向量检索、持久化画像尚未实现。

## 设计取舍

- **FTS5 trigram**：中文不需要分词器，≥3 字子串直接命中；2 字以内用 `LIKE '%词%'` 兜底
- **不存原文件**：本地文件只存路径/大小/哈希/摘要/摘录；文本提取结果进 FTS，原文随时可回到磁盘读
- **不依赖模型做摘要**：`extractive_summary` 取正文首几段首句，离线、零成本、可重复
- **CDP 自动采集保留为网页主路径**：已用真实登录态在 DeepSeek 实测跑通（角色拆分正确），对结构稳定的站点成本最低；页面改版时改 `sites.json` 选择器并 `reset --source webchat.<site>` 重采。CDP 采不到的来源（本地客户端、验证码拦截）走 `webingest` 交接，两条路共享同一套存储与索引
- **未做**：向量语义检索（嵌入模型可替换、索引可重建）、网页对话的真实创建时间（平台不提供时用采集时间）
