# Agent 入库协议：网页对话

**边界**：程序不做浏览器自动化。网页版 AI（DeepSeek / 豆包 / Gemini / ChatGPT 等）的对话由 agent 用用户**已经登录的真实浏览器或客户端**读取，整理成 JSONL 投递到 `inbox/web/`，再由程序做校验、去重、入库、索引。
Agent 负责「看和判断」，程序负责「簿记」。

## 投递方式

- 文件放到 `inbox/web/<站点>-<YYYYMMDD>.jsonl`，一行一个对话对象。
- 也支持单个 `.json`：对象数组，或 `{"conversations": [...]}`。
- 两种入库方式：
  - 显式：`python run.py ingest inbox/web/<文件>.jsonl` → 逐条打印「已入库 / 跳过原因」
  - 自动：`python run.py collect --only webingest`（按文件 mtime:size 增量跳过）
- 交接文件保留原地作为原始证据；库内归档在 `data/raw/web.<source>.jsonl`，Markdown 在 `vault/AI对话/web-<source>/`。

## 记录格式 `sb.conversation.v1`

| 字段 | 必填 | 说明 |
|---|---|---|
| `schema` | 否 | 填 `"sb.conversation.v1"` 便于回溯 |
| `source` | 是 | 短站点标识（小写、无空格）：`deepseek` / `doubao` / `gemini` / `chatgpt` / `kimi` / `yuanbao` / `claude` / `qwen` / 自定义 |
| `source_id` | 否 | 来源内稳定 id。缺省时从 `url` 末段推导，再没有就用内容哈希。**同一对话反复投递必须得到同一 id**，否则会重复 |
| `title` | 否 | 缺省取第一条用户消息首行前 50 字 |
| `url` | 否 | 原对话链接，尽量填，检索结果里可直接点回去 |
| `started_at` | 否 | 对话开始时间，ISO 格式；平台不显示就留空（会记为采集时间） |
| `updated_at` | 否 | 最后一条消息时间，缺省同 `started_at` |
| `collected_at` | 否 | 采集时间，ISO 格式 |
| `collected_by` | 否 | 填 `"agent"` 即可 |
| `participants` | 否 | 字符串数组 |
| `messages` | **是** | 非空数组，每项 `{role, content, created_at?}` |
| `messages[].role` | 是 | `user` / `assistant` / `contact` / `unknown`（`human`/`me` 自动归一为 user，`ai`/`bot`/`model` 归一为 assistant，其他归为 unknown） |
| `messages[].content` | 是 | 消息正文，必须非空；原样抄写，不要摘要替代原文 |

校验失败的行会被跳过并给出「第几条 + 原因」，不影响同文件其他记录。

## 示例

```json
{"schema":"sb.conversation.v1","source":"deepseek","source_id":"9ab3cb50-0381-498e-9b65-f70da1c9bf59","title":"职业路径讨论","url":"https://chat.deepseek.com/a/chat/s/9ab3cb50-0381-498e-9b65-f70da1c9bf59","collected_at":"2026-12-21T09:00:00+08:00","collected_by":"agent","messages":[{"role":"user","content":"中间层的能力是不是在变平？"},{"role":"assistant","content":"可以把中间层理解成标准化执行与协调层……"}]}
```

整页只有一大段文本、分不清角色时：写成一条 `role: "unknown"` 的消息，正文不丢即可。

## 幂等与更新

- 记录 id = `web.<source>:<source_id>`；同一 id 再次投递会覆盖更新（比如对话新增了消息，重新投递整段即可）。
- 文件内容变了（mtime/size 变化）`collect` 会重读整份文件；同一 id 幂等覆盖，不会重复。
- `reset --source web.<site> --yes` 清掉某个站点的库内数据与 Markdown，交接文件保留，重新 `collect` 即可重建。

## Agent 采集流程（推荐）

1. **用用户真实浏览器**：在用户已登录的浏览器/客户端里操作（扩展、浏览器操控或桌面操控均可）。不要另起隔离浏览器，不要让用户提供密码。
2. **逐条打开历史会话**：历史列表需要滚动/点「查看更多」时继续加载；点开每条对话，把 user 与 assistant 的正文完整取出。不做总结、不省略长回答。
3. **写文件**：`inbox/web/<site>-<YYYYMMDD>.jsonl`，一行一个对话，UTF-8。
4. **入库并核对**：`python run.py ingest inbox/web/<site>-<YYYYMMDD>.jsonl`，跳过条数应为 0；有跳过按提示修。
5. **验证**：`python run.py search "<对话里的一句原话>"` 应能命中，结果里 source 是 `web.<site>`。
6. **失败要可解释**：遇到验证码、二次验证、虚拟滚动加载不出来、页面空白，记录卡在哪条对话哪一步，请用户接管后继续（已写好的文件先入库，不必等全部完成）。**不要编造没看到的内容。**

## 已知取舍

- 对话创建时间平台不显示时只能取采集时间，靠 `started_at` 留空如实表达。
- 图片、附件、语音不抓二进制：正文里可保留一行占位（如 `[图片]`），不要为此编造内容。
- 一次投递建议不超过 50 MB；超长历史按天/按批分文件写。
