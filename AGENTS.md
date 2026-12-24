# AGENTS.md — 给 Agent 的操作手册

## 这个项目是什么

个人知识库的**稳定层**：校验入库、去重、全文索引、Obsidian Markdown、导出上下文。
不稳定的判断（浏览页面、识别消息、处理验证码、决定抄什么）由 agent 用**用户真实浏览器/客户端**完成，结果经 `inbox/web/` 交接进来。

分工原则：**agent 负责看和判断，程序负责簿记。** 不要用脚本固化对网页结构的假设。

## 先读哪几份

- `docs/AGENT_INGEST.md`：网页对话交接格式 `sb.conversation.v1`（必读）
- `README.md`：命令与目录
- `ARCHITECTURE.md`：分层、数据模型、适配器契约

## 命令速查

| 命令 | 用途 |
|---|---|
| `python run.py collect [--only X]` | 跑代码适配器（本地会话、文档、inbox、webingest、微信） |
| `python run.py ingest <文件或目录>` | 入库 agent 交来的网页对话 JSONL/JSON，逐条报告接受或跳过原因 |
| `python run.py search "词" [-n 10] [--type conversation\|note\|file] [--source X]` | 全文检索，带溯源 |
| `python run.py stats` / `doctor` | 库统计 / 环境体检 |
| `python run.py review [--days 7]` | 近 N 天回顾报告 → `data/reports/` |
| `python run.py export "主题"` | 导出主题上下文 Markdown，可直接喂给 AI |
| `python run.py reset --source X --yes` + `prune` | 清掉某来源的派生数据后重建（raw 归档保留） |
| `python run.py reindex` | 从库内数据重建全文索引 |

## 采集网页版 AI 对话（标准流程）

1. **用用户真实浏览器**：在用户已登录的浏览器/客户端里操作。不另起隔离浏览器去登录，不向用户要密码。
2. **逐条打开历史会话**：历史列表要滚动或点「查看更多」就继续加载；点开每条对话，抄全 `user` 与 `assistant` 的正文。不做摘要、不省略长回答。
3. **写交接文件**：`inbox/web/<site>-<YYYYMMDD>.jsonl`，一行一个对话，UTF-8。字段见 `docs/AGENT_INGEST.md`；`messages` 必填，`source` 必填。
4. **入库并核对**：`python run.py ingest inbox/web/<site>-<YYYYMMDD>.jsonl`，跳过条数应为 0；有跳过按提示修。
5. **验证**：`python run.py search "<对话里的一句原话>"` 能命中，结果 `source` 为 `web.<site>`。
6. **卡住时**：验证码、二次验证、虚拟滚动加载不出、空白页 → 说明卡在哪条对话哪一步，请用户接管后继续；已采部分先入库，不必等全部完成。**不得编造没看到的内容。**

## 稳定来源（代码处理，不需要 agent 介入）

`codex`（`~/.codex/sessions`）、`claude_code`、`workbuddy`（`~/.workbuddy/projects`）、`local_files`（文档扫描+摘要）、`inbox`（`.md/.txt` 笔记）、`wechat`（需微信运行，复用 `wx_key`）。

## 硬性约定

- 不改数据契约字段含义；加字段向后兼容。
- 不改记录 id 生成规则（`web.<source>:<source_id>`，`source_id` 缺省由 url 末段或内容哈希推导），否则同对话重复入库。
- 不手工改 `data/brain.db`；重建走 `reset` / `prune` / `collect` / `reindex`。
- 原始证据只增不删：`data/raw/*.jsonl`、`inbox/web/*` 保留。
- 网页对话必须整段正文入库，不用摘要代替原文。
- 改完代码跑测试：`python -m unittest tests.test_core tests.test_adapters tests.test_ingest`。

## 维护入口

- **加一个代码来源**：`brain/adapters/<name>.py` 继承 `Adapter` 并实现 `collect()` → 在 `brain/adapters/__init__.py` 注册一行 → `config.toml` 加 `[adapters.<name>]`；后面四层不用动。
- **改解析规则后重建某来源**：`reset --source X --yes` → `prune` → `collect --only X`。
- **网页/客户端页面改版**：属于 agent 采集侧，更新操作步骤或提示词即可，不改程序。
- **新增交接字段**：先改 `docs/AGENT_INGEST.md` 与 `brain/adapters/webingest.py`，保持旧记录仍可入库。
