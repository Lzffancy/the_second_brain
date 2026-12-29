# the_second_brain 个人知识库

把散落在各处的文字痕迹收进一个本地库：**AI 对话**（WorkBuddy、Codex、Claude Code 本地会话；DeepSeek/豆包/Gemini/ChatGPT 等网页或客户端对话由 agent 交接）、**微信聊天记录**、**手动投递的笔记**、**本地文档**。
文字尽量完整保存；文件只记「在哪 + 大概讲什么」，不搬运原件。

存储是 **SQLite（检索真相源）+ Markdown（Obsidian 可直接打开）**，全部在本机，不上传。

## Personal OS 文件版

[产品介绍、系统架构、9 页路演和演示材料](docs/personal-os/README.md)。文件版让 Agent 从实体或五维索引沿引用读取出处，不依赖下文的旧查询接口。

**无需运行代码**：克隆后用浏览器打开 [`docs/personal-os/public-memory-demo/index.html`](docs/personal-os/public-memory-demo/index.html)。演示取自真实 AI 对话和微信群选段，仓库已附带转述后的记忆目录和报告。真实逐字原文与身份映射不入库。

在仓库根目录运行 `python -X utf8 -m pipeline.run_memory_experiment --out data/memory-experiment`，仅需 Python 3.10+（标准库 SQLite 需支持 `json_each`），不装依赖、不配置模型。打开 `data/memory-experiment/memory_repo/START.txt` 即可开始读。[实验方法、验证和自带数据接入](docs/personal-os/README.md#开箱运行)。

## 定位：两条采集路径并存

- **CDP 自动采集（webchat 适配器）**：`brain/browser/collect.mjs` 用 Node 22 直连 Chrome DevTools 协议，按 `sites.json` 配方抓取 DeepSeek / Gemini / ChatGPT。浏览器固定用独立配置目录 `data/chrome-profile`，不碰日常 Chrome；每个站点首次用 `python run.py login <site>` 在弹出窗口登录一次，之后无头复用登录态。
- **agent 交接入库（webingest 适配器 + `ingest` 命令）**：agent 或你手动把对话整理成 JSONL 丢进 `inbox/web/`，程序校验、去重、入库。用于 CDP 采不到的来源（豆包客户端、导出文件、复制粘贴的整段文本等）。
- **程序负责稳定的部分**：校验、去重、入库、全文索引、Markdown、导出、CDP 抓取；**agent 负责 CDP 覆盖不到位时的判断与兜底**。

操作约定见 `AGENTS.md`，网页对话交接格式见 `docs/AGENT_INGEST.md`。

## 快速开始

```bash
python run.py doctor                 # 环境体检
python run.py collect                # 跑所有代码适配器（本地会话、文档、inbox、webingest、微信）
python run.py ingest <文件或目录>      # 入库 agent 交接的网页对话 JSONL
python run.py search 关键词            # 全文检索
python run.py review                 # 近 7 天回顾报告（data/reports/）
python run.py export 主题             # 导出主题上下文 Markdown，直接喂给 AI
```

依赖：`zstandard`（解压 Codex 会话）、`pycryptodome` + `psutil` + `wx_key`（微信取密钥与解密，可选）、`pypdf`（PDF 文本）。
在新机器上执行 `pip install -r requirements.txt` 即可（`wx_key` 一般不在 PyPI，缺失时微信适配器会跳过并提示）。

## 在新机器 / 别人那里复用

仓库只装**代码、本体 schema、流水线脚本、测试和方法文档**，不含任何个人数据。每个人用它处理自己的数据，步骤：

```bash
git clone https://github.com/Lzffancy/the_second_brain.git && cd the_second_brain
pip install -r requirements.txt
cp config.example.toml config.toml   # 按本机改：扫描目录、各会话目录、是否启用微信/网页采集

python run.py doctor                 # 环境体检
python run.py collect                # 采本地 AI 会话、本地文档、inbox 笔记
python run.py search 关键词           # 建库并验证
```

- 网页版 AI：先 `python run.py login <site>` 登录一次，再 `collect --only webchat`；或让 agent 用 `inbox/web/<site>-<日期>.jsonl` 交接后 `run.py ingest`。
- 本体抽取流水线（`pipeline/`）：需要设置 `DEEPSEEK_API_KEY`（或 ~/.dsh/.credentials.yaml）；按 `docs/ONTOLOGY_EXTRACTION.md` 的顺序跑 `build_windows_all.py → extract_ontology.py → build_final_ontology.py`，产物落在 `data/ontology/`。`data/full_run_20261222/` 只是本机快照目录名，新库照跑会生成同名目录。
- 评测：`docs/EVALUATION.md` 的 golden set 与审计样本是私有的，不在仓库里；新用户按同格式自建 `data/eval/*.jsonl` 再跑 `pipeline/eval_baseline.py`、`build_audit_sample.py`。
- 所有个人数据（`data/`、`vault/`、`inbox/`、`config.toml`、`.workbuddy/`）都被 `.gitignore` 排除；不要用 `git add -f` 绕过。

## 统一上下文接口（Demo 1：任何 Agent / 直接 API 都能用）

统一检索把 `data/brain.db`（AI 对话、笔记、本地文件索引）和 `data/wechat/wechat_search.db`（微信消息）放在同一个只读入口后面，返回带 `evidence_id`、来源、时间、原文片段的证据。

```bash
python run.py sources                         # 看来源、覆盖、数据状态
python run.py context "五台山徒步" --budget 2000  # 命令行直接取带证据的上下文包
python run.py serve                           # 本地 HTTP API：默认 http://127.0.0.1:8765
python run.py mcp                             # MCP stdio server：给任何支持 MCP 的 Agent 产品接入

python demos/demo1_http.py "上下文工程" --budget 1500   # 需先启动 serve
python demos/demo1_mcp.py "上下文工程" --budget 1500    # 启动 run.py mcp 并走完整 JSON-RPC
```

- HTTP API 只监听本机回环地址，所有 `/v1/*` 请求需要 `Authorization: Bearer <token>`。token 默认读取 `SECOND_BRAIN_API_TOKEN` 或 `data/api_token`（不存在时 `serve` 首次启动会自动生成，已加入 .gitignore 的 data 目录）。
- REST 接口：`POST /v1/search`、`POST /v1/context`、`GET /v1/evidence?id=...`、`GET /v1/conversation?id=...`、`GET /v1/sources`。
- MCP 工具：`search`、`get_context`、`get_evidence`、`get_conversation`、`list_sources`。Agent 拿到上下文后用**自己的模型**生成回答，本层只提供证据。
- 接口契约见 [docs/API.md](docs/API.md)；Demo 1 场景与验收见 [docs/DEMO1.md](docs/DEMO1.md)；交接状态见 [docs/HANDOFF.md](docs/HANDOFF.md)。
- 从素材到 Ontology 的当前进度与缺口图（可直接用浏览器打开）：[docs/ONTOLOGY_STATUS.html](docs/ONTOLOGY_STATUS.html)。
- 总体方案与下一阶段路线（定位、现状、优先级、验收口径）：[docs/PLAN.md](docs/PLAN.md)。
- Ontology 语义抽取的设计、复现与第一版全量结果见 [docs/ONTOLOGY_EXTRACTION.md](docs/ONTOLOGY_EXTRACTION.md)。
- 实体层小批可视化审查（64 条样本）：说明见 [docs/ENTITY_REVIEW.md](docs/ENTITY_REVIEW.md)，交互页在 `data/ontology/entity_review_v1/review.html`，脚本 `pipeline/build_entity_review.py`。
- 最终 Ontology v1（规范化实体与关系层）：说明见 [docs/ONTOLOGY_FINAL.md](docs/ONTOLOGY_FINAL.md)；数据在 `data/ontology/final_v1/`（SQLite + JSONL），脚本 `pipeline/build_final_ontology.py`。
- P0 可信度基线（golden set、语义预审与词法检索基线）：[docs/EVALUATION.md](docs/EVALUATION.md)；私有评测数据在 `data/eval/`，脚本 `pipeline/eval_baseline.py` 等。

当前检索是确定性的词法检索（自然语言自动切词 → FTS5 trigram / LIKE → 多词多来源 RRF 融合），向量 / embedding 检索尚未接入；返回的是原始片段与元数据，不生成结论。

## 网页版 AI 对话怎么进来（agent 交接）

1. agent 在用户**已登录的真实浏览器/客户端**里逐条打开历史对话，抄全 user / assistant 正文；
2. 写成 `inbox/web/<site>-<YYYYMMDD>.jsonl`（一行一个对话，格式见 `docs/AGENT_INGEST.md`）；
3. 运行 `python run.py ingest inbox/web/<site>-<YYYYMMDD>.jsonl`，逐条报告接受/跳过原因；
4. 写进库的 id 是 `web.<source>:<source_id>`，同一对话重复投递幂等覆盖；`collect` 也会自动扫描 `inbox/web/`。

## 命令清单

| 命令 | 作用 |
|---|---|
| `collect [--only a,b] [--skip a,b] [--site x] [--limit N]` | 运行采集；名称：`codex,claude_code,workbuddy,inbox,webingest,local_files,webchat,wechat`；`--site` 限定网页站点、`--limit` 限制每站本轮新增数 |
| `login <site>` | dedicated 模式下打开可见浏览器登录某站点（system_link 模式走真实 Chrome 配置，不需要） |
| `ingest <path...>` | 入库 agent 交接的网页对话 JSONL/JSON，逐条校验报告 |
| `search 关键词 [-n 10] [--type conversation\|note\|file] [--source x] [--json]` | 全文检索，结果带溯源路径 |
| `stats` | 库内统计 |
| `review [--days N]` | 生成回顾报告到 `data/reports/review-YYYY-MM-DD.md` |
| `export 主题 [-n 12] [-o file]` | 导出主题上下文 |
| `reindex` | 从库内数据重建全文索引 |
| `reset --source X --yes` | 删掉某来源的派生数据（库记录+索引+vault 对应 md，raw 归档保留） |
| `prune` | 清理 vault 里未被库引用的 Markdown（reset 后的收尾） |
| `doctor` | 环境体检 |
| `sources` | 统一上下文层的数据源、条目数与覆盖状态（JSON） |
| `context "问题" [--budget N] [--json]` | 命令行直接取带证据的上下文包（快速验证） |
| `serve` | 启动本地 HTTP 上下文 API（默认 127.0.0.1:8765，Bearer token） |
| `mcp` | 以 MCP stdio server 运行，供任何支持 MCP 的 Agent 接入 |

## 目录

```
AGENTS.md                给 agent 的操作手册（先读这个）
docs/AGENT_INGEST.md     网页对话交接协议 sb.conversation.v1
config.toml              唯一配置文件（路径、扫描范围、各适配器开关）
run.py                   入口
brain/
  cli.py                 子命令
  config.py              配置加载
  models.py              Conversation / Message / Note / FileRef 归一化模型
  pipeline.py            采集→归一化→写 raw/Markdown/SQLite 的串联
  db.py                  SQLite schema + FTS5(trigram) 索引
  vault.py               Markdown 渲染（Obsidian 兼容 frontmatter）
  search.py              检索 + 上下文导出
  context.py             统一上下文服务：跨 brain.db / 微信检索、证据回源、上下文组装
  server.py              本地 HTTP API（Bearer token）
  mcp_server.py          MCP stdio server（JSON-RPC 2.0）
  review.py              回顾报告
  extract.py             文档文本提取（pdf/docx/xlsx/pptx/txt/md/html）
  textutil.py            清洗、摘要、slug
  adapters/              每个来源一个文件
    webingest.py         inbox/web/*.jsonl 交接入库（agent 采集结果）
    inbox.py             inbox/*.md/.txt 笔记
    codex.py / claude_code.py / workbuddy.py   本地 AI 会话
    local_files.py       本地文档扫描 + 摘要
    wechat.py            微信（wx_key 取密钥 + SQLCipher 解密）
data/
  raw/*.jsonl            原始记录归档（append-only，不可变）
  brain.db               SQLite（检索真相源）
  wechat/                微信密钥缓存与解密副本（敏感，勿提交）
  reports/               回顾与导出文件
  api_token              HTTP API token（首次 serve 生成，gitignored）
vault/                   Obsidian 库：AI对话/ 笔记/ 文件索引/
inbox/                   手动投递：*.md/.txt 笔记；web/*.jsonl 是 agent 交接的网页对话
demos/                   Demo 1：直接调 HTTP / MCP 的示例客户端
tests/                   单元测试
```

## 采集来源与状态

| 来源 | 方式 | 现状 |
|---|---|---|
| Codex 本地会话 | `~/.codex/sessions/**/*.jsonl.zst` 解压解析 | 已实测 |
| WorkBuddy 本地会话 | `~/.workbuddy/projects/**/*.jsonl` 通用启发式解析（过滤工具/子代理噪声） | 已实测 |
| Claude Code | `~/.claude/projects/**/*.jsonl` | 已实现 |
| 本地文件 | 扫描 `~/Desktop ~/Documents ~/Downloads`，提取文本 + 摘要 | 已实测（1300+ 文档），只登记不复制 |
| 手动投递（inbox 笔记） | 丢 `.md/.txt` 进 `inbox/` | 已实现 |
| 网页版 AI（DeepSeek / Gemini / ChatGPT） | webchat：Node+CDP 驱动 Chrome，独立配置目录 + `login <site>` 登录一次 | 已实测：DeepSeek 采到 3 条（角色拆分正确）；Gemini / ChatGPT 需在独立登录窗口各登录一次 |
| agent 交接 / 手动投递（`inbox/web/*.jsonl`） | `ingest` 命令或 `collect --only webingest` | 入库协议已实现并测试；豆包客户端等 CDP 采不到的来源走这条 |
| 微信 | 定位 `xwechat_files` → `wx_key` 取密钥 → 解密 SQLCipher → 按联系人归并 | 已实现；打开微信后运行 `collect --only wechat` |

## 维护指南（给人类）

**加一个代码来源**：在 `brain/adapters/` 新建类继承 `Adapter` 实现 `collect()`，在 `brain/adapters/__init__.py` 注册一行，并在 `config.toml` 加 `[adapters.xxx]`。后面四层不用动。
**改解析规则后重建某来源**：`python run.py reset --source workbuddy --yes && python run.py prune && python run.py collect --only workbuddy`。
**网页版 AI 页面改版**：属于 agent 采集侧，更新 `AGENTS.md` / 提示词里的采集步骤；程序只认 JSONL 协议。
**换电脑迁移**：拷整个项目目录；`data/` 与 `vault/` 是全部成果，`vault/` 可单独用 Obsidian 打开。
**彻底重来**：删掉 `data/` 和 `vault/`，重跑 `collect`（本地源都能重新生成；网页对话靠 `inbox/web/` 的交接文件重放）。

## 已知边界

- WorkBuddy 会话文件字段随版本变化，解析器是启发式的；新版本抓不到时看 `data/raw/workbuddy.jsonl`，必要时在 `brain/adapters/generic_chat.py` 补一条噪声前缀或字段名。
- 微信只取文本类消息；需要微信正在运行以提取密钥；解密参数自动探测，失败会在警告里写明。
- 网页对话时间平台不显示时只能取采集时间；agent 采集质量取决于其是否完整抄录，程序只做校验不补内容。
- 统一检索当前是词法检索（FTS5 trigram，中文 2 字以内走 LIKE；自然语言问题会启发式切词），语义向量 / embedding 检索尚未接入。
- 统一 API / MCP 目前只读：`get_context` 等返回证据与上下文包，不生成最终回答；`capture` 写入接口尚未提供。
