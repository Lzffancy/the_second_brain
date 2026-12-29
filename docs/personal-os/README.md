# Personal OS · 项目材料

Personal OS 是一套本地优先的个人知识与上下文系统。工程离线整理证据、记录和索引；Agent 像读代码一样读这些文件。文件版不依赖专用查询服务，并不替代仓库仍保留的旧接口。

| 材料 | 内容 |
|---|---|
| [产品介绍](intro.html) | 产品定位、使用场景、五个维度和边界 |
| [产品设计](design.md) | 本体语义、数据契约、风险与验证计划 |
| [系统架构图](architecture.html) | 构建代码、L0–L4 数据层、Agent 如何读目录 |
| [9 页路演文稿](personal-os-pitch.html) | Why / Who / What、实现、验证结果与下一步 |
| [真实样本脱敏演示](public-memory-demo/index.html) | 直接打开，沿实体或五维索引看到同一份随仓库发布的转述数据 |
| [虚构回归演示](demo.html) | 不依赖真实素材的星桥项目，用于最小可重复测试 |

HTML 不依赖外部资源。GitHub 文件页用于查看源码；克隆仓库或整目录下载后，在浏览器打开 HTML。路演页底部数字可跳页，也可用浏览器打印。

## 有数据的演示，不需要启动程序

1. 用浏览器打开 [`public-memory-demo/index.html`](public-memory-demo/index.html)。可以查看五维索引、实体索引、原始记录字段，或沿两条路线核对标题变化。
2. 给 Agent 的目录是 [`public-memory-demo/memory_repo/`](public-memory-demo/memory_repo/)；从 [`START.txt`](public-memory-demo/memory_repo/START.txt) 开始。该目录不是空壳，随仓库提交了真实可读的 JSON、JSONL 和 [`report.json`](public-memory-demo/memory_repo/report.json)。
3. 这份公开快照取自 **7 条真实 AI 对话消息和 6 条真实微信群消息**的人工转述。离线回放重建 5 个窗口、6 条主线、10 个实体，五维索引均非空；**235 个文件引用零断链**。页面展示的是发布版，不是原始窗口或逐字历史。

**脱敏边界**：保留各案例之内的角色、先后与证据关系；改写每条消息，替换 ID、名称和日期，删除能指向人员、组织、账号、群及内部资料的细节。公开文件只能核对到转述，不能核对私人原文。不提供身份映射，也不评价模型自动抽取质量。具体写作要求限于该稿，成员仅代表观察到的发言角色。

需要验证可重复性时，在仓库根目录运行：

```bash
python -S -X utf8 -m pipeline.build_public_memory_demo --out data/public-demo-rebuild
python -S -X utf8 -m unittest discover -s tests -p test_public_memory_demo.py -v
```

[`public-demo-input.json`](public-demo-input.json) 是发布用转述输入，不是私人导出。构建入口固定读取此文件，不会读取本机聊天。重建命令生成等同的静态页与文件快照；不会覆盖已发布目录。

## 开箱运行

要求：Python 3.10+，标准库 SQLite 支持 `json_each`。不装 `requirements.txt`，不用 API 密钥、浏览器、微信登录、MCP 或 HTTP 服务。克隆后在仓库根目录执行：

```bash
git clone --single-branch --branch docs/personal-os-roadshow https://github.com/Lzffancy/the_second_brain.git
cd the_second_brain
python -X utf8 -m pipeline.run_memory_experiment --out data/memory-experiment
python -S -X utf8 -m unittest discover -s tests -p test_memory_experiment.py -v
```

输出目录必须不存在，重跑换一个 `--out`。**Agent 只需要拿到 `data/memory-experiment/memory_repo/`**，从 `START.txt` 开始。其余文件用于核对构建，不交给 Agent。

| 层 | 处理方法 | 实际输出和关键字段（相对 `--out`） |
|---|---|---|
| L0 原始证据 | 从 [虚构输入](experiment-fixture.json) 保留原话、角色、说话人和顺序，写入两个最小 SQLite 输入表 | `messages.jsonl` / `memory_repo/sources/`：`ref, session_id, role, sender, sent_at, text`；`data/brain.db`、`data/wechat/wechat.db` 用于回源 |
| L1 窗口 | 运行仓库原生 `build_windows_all.py`；AI 按用户回合，微信按会话/UTC 日期切窗 | `windows.jsonl` / `memory_repo/windows/`：`window_id, day, message_count, chars, message_refs`；`window-prompts.jsonl` 保留窗口首条引用和 `m0` 等临时 ID 映射 |
| L2 本体候选 | 回放夹具中的候选 JSON；运行 `normalize_window`、`ontology/validate.py` 和 `build_final_ontology`，校验字段、说话角色和引文 | `validated/`、`threads.jsonl`、`ontology/ontology.db`；主线、断言、证据、实体、他人分支、AI 参考分开 |
| L3 条目与状态 | 读取显式 `curation`，装配条目、带日期的画像状态和变化步骤；从他人实际发言派生会话内观察 | `curation-resolved.json`、`assembly.db`、`memory_repo/records/`：`blocks, basis, from_step, to_step, identity_status` |
| L4 读目录 | `export_memory_repo.py` 建立实体和五维静态索引，回读校验每个引用的类型、ID、文件和物理行号 | `memory_repo/indexes/`、`START.txt`、`report.json` |

### 不打开数据库，怎么验

- **维度入口**：读 `indexes/evolution.jsonl` 的「星桥项目 / 发布时间」，打开 `change`，沿 `from_step/to_step → assertion → evidence_refs → source_ref` 回到周三与周五的原话。
- **实体入口**：读 `indexes/entities.jsonl` 的「发布时间」，沿 `topic_of_assertion → evolution_steps → changes` 到同一变化。两条路线必须读到相同证据。
- 本人记录证明的是**计划变更**，不是实际发布日期；原因未说明。检查清单仍是 AI 参考，回滚窗口是他人建议，不代表本人采纳；关系索引只记发言，不做身份或好友推断。
- 预期：7 条消息、2 个原生窗口、6 个实体、5 条断言、5 个非空维度索引、121 个引用、0 个断链。这是固定虚构夹具，不与下方真实样本的规模混用。只验证可重复构建、结构与回源，不验证自动提炼质量。

可选：`python -X utf8 -m pipeline.render_ontology_review data/memory-experiment/ontology/ontology.db --wechat-db data/memory-experiment/data/wechat/wechat.db --out data/memory-experiment/ontology-review.html`。用浏览器打开该审阅页；它只审阅 L2 本体，不替代 Agent 读取 L3/L4。

### 接入你自己的授权导出

1. 参照 [夹具](experiment-fixture.json) 创建本地 JSON，仅保留 `schema` 和 `conversations`。用显式 `--input` 指定。AI 会话用 `source_type: ai_chat`，消息有稳定 `seq`（从 0 起），角色是 `user/assistant/system`；微信导出的单聊/群聊用 `direct/group`，消息用全局唯一的正整数 `id`，角色是 `user/contact`，本人显示名用「我」，其他发言保留显示名。`at` 必须含时区；用授权导出文本，不需要本程序登录或解密聊天库。此实验不支持附件。
2. 首次运行没有候选时，仍会产生 L0/L1、窗口提示和空的五维索引；实体索引可包含固定的本人实体。随后按 `window-prompts.jsonl` 的 `anchor`（该窗口首条消息原始引用）填 `candidates[].output`；其 JSON 形状见 [原提示词](../../pipeline/prompts/ontology_extract_v0.1.txt)。由你本地提供候选，实验不会发起模型调用。窗口变更后重新核对 `m0` 等映射。
3. 可用 `bindings` 按 `anchor + thread + kind + index`（线程和记录索引从 0 起）把候选记录绑定为 `@别名`，再填写 `curation`。如只想观察 L2，可省略两者。用新目录重跑：`python -X utf8 -m pipeline.run_memory_experiment --input "path/to/local-input.json" --out data/my-memory-experiment`。
4. 输入、窗口提示、SQLite 与 `memory_repo/` 均可能含完整原话。放在仓库外或已忽略的 `data/` 下，不提交，不分享给未授权的环境。若需要只打包可读目录，可用 `python -X utf8 -m pipeline.export_memory_repo --db data/my-memory-experiment/assembly.db --out data/my-snapshot --package data/my-snapshot.zip`。

## 当前成熟度与公开范围

- 本地真实快照此前回读核对 16,008 个文件引用，无断链；扩展微信完成归一与切窗，未批量语义提炼。自动增量、权限撤回、跨模型对照仍待验证。
- Git 包含人工转述的公开快照、虚构夹具、通用代码和报告。不包含私人逐字聊天、原始 ID、身份映射、原始 SQLite 或凭据。
