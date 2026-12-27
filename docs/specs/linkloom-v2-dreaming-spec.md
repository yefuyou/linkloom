# LinkLoom（代号 DreamTapir / 食梦貘）· 跨 AI 记忆管理工具

> **版本**：Dreaming Spec v2.2.1 · 2026-12-28（在 v2.2 基础上收紧 P0/P1 契约与第十章，结构与编号不变）  
> **性质**：产品与工程实施基线。描述目标设计，**不是**已完成实现的声明。  
> **代码核查快照**：`master` = `9de6c61a5af85f04f2c1839ad5083ae42f25a223`。下文所有**现有**仓库路径均按该快照核对。  
> **与旧 Spec 的关系**：[`docs/specs/linkloom-v2-final-spec.md`](linkloom-v2-final-spec.md)（2026-11-19）记录的是会议决策工作台方向。本文件取代其作为 **当前产品方向**；旧文件保留为历史基线，本 PR 不改写、不删除。  
> **实施拆分**：沿用原任务编号，v2.2 增量验收见 §10，见 [`docs/specs/linkloom-v2-roadmap.md`](linkloom-v2-roadmap.md) 与跟踪 Issue [#163](https://github.com/yefuyou/linkloom/issues/163)。子 Issue 为 `#153`–`#161`。  
> **v2 包根**：`src/linkloom/v2/`。  
> **本轮操作**：v2.2 仅更新本 Spec；v2.2.1 同步修订 #153、#159 正文，并给 #155–#158、#160–#161 追加增量验收备注。不改 Python 源码，不删除现有模块，不跑收费模型。

---

## 0. 换个 AI，接着昨天的事

**食梦貘把你选中的 AI 对话整理成一份可查证的记忆。下次换工具，打开项目就能看到上次做到哪儿、改过什么主意、还有什么没做。**

### 第一次使用

1. **投喂 · 导入对话**。选择一个项目，导入一段聊天记录或授权读取该项目的 CLI 日志。先预览来源和范围。
2. **做梦 · 整理记忆**。手动点一次「立即整理」，以后可开启空闲时整理。看见本次新增、改动和仍不确定的内容。
3. **回忆 · 继续工作**。新会话通过已配置的插件读取摘要，也能主动调用 MCP 或手动复制。两个 AI 无需相互连接。只传递背景，不派发任务或恢复进程。

### 首版演示与验收

在项目 A 的第一段会话里，用户选了向量检索。第二段里用户改为「日常查询用 FTS5，旧向量方案只留作评测」。助手随后建议重新启用向量检索，用户没有确认。项目 B 仍使用向量检索。

在另一个工具的新会话中询问「下一步怎么做？」。首屏应给出可复制的交接摘要：

> **当前决定**　日常查询用 FTS5。  
> **保留旧方案的原因**　做评测对照。  
> **实现进度**　尚无代码证据。先检查检索入口，再决定是否修改。  
> **依据**　可展开查看两次用户决定及发生时间。

通过条件：不把建议写成决定，不把计划说成已完成，不带出项目 B 的内容。追问「以前选过什么」能找到第一次决定。缺少依据的字段显示未知。全流程用两份会话 fixture 和一个新客户端即可回放，无需接入真实账号。

首版以此流程为主。吉祥物采用食梦貘，按钮同时保留直白的动作名称。对外名称统一为 **LinkLoom（代号 DreamTapir / 食梦貘）**：LinkLoom 是主名称，DreamTapir / 食梦貘是产品代号与吉祥物；仓库、包、CLI、环境变量和数据路径沿用 LinkLoom，不因代号另起命名。

**交接摘要（HandoffSummary）**：上例四段式摘要是一个确定性的结构化投影，由该项目**当前 HEAD 快照**的 L0 与 L1 渲染得到，不由 Dreaming 另行产出一份独立文本。检索（#157）、整理（#158）与看板（#160）共用同一个渲染函数和同一份 HEAD 数据；同一 `(project_id, snapshot_id)` 渲染结果一致。字段缺少依据时显示未知，未决冲突与助手建议不得进入「当前决定」。

## 1. 问题与相对 v1 的设计转向

### 1.1 要解决的问题

个人与编程 Agent 的长期记忆普遍卡在三处：

1. **记忆会腐烂。** 随口的临时念头、数月前的旧方案、今天的最终决策混在同一堆文本里。美团 VitaBench 2.0 的公开结论是：多数模型接入未经整理的普通记忆后，表现反而低于不接记忆。
2. **日常向量 RAG 在个人规模上过重，且不懂时间。** 本地 embedding + ONNX rerank 依赖重、冷启动慢；语义相似度无法区分「旧事实已被新决策取代」与「两者并存」。
3. **要么黑盒，要么强审批。** 商业助手的自带记忆看不见、改不回。LinkLoom v1 要求人逐条确认候选，打断心流，实际没人会天天审记忆。

### 1.2 三项转向

| 维度 | v1（`master` 现状） | v2（本 Spec） |
|---|---|---|
| 产品对象 | 团队会议决策与待办恢复 | 个人 / Coding Agent 的长期记忆 |
| 日常检索 | BM25 + 本地向量混合检索；可选 ONNX rerank | 无向量 L0/L1/L2 渐进披露 |
| 写入治理 | AI 抽取只产 Draft，正式记录须人工确认 | 静默 auto-Dreaming + 不可变 Snapshot Changelog + 一键 Pin / Rollback |
| 人机界面 | 会议导入、审核队列、Ask、Trace | 面向人的 Memory Evolution Dashboard（想法与决策演变，不是运维 Trace） |
| 模型依赖 | 产品抽取/调查默认要 `GEMINI_API_KEY` | Dreaming 默认复用本机已登录 CLI；标准 API Provider 仅留给 CI 与批量评测 |

### 1.3 为什么放弃日常向量 RAG

`master` 上日常检索栈是真实存在的：

- `src/linkloom/indexing/bm25.py`、`src/linkloom/indexing/vector.py`（`SentenceTransformerEmbedder`，默认 `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2`）
- `src/linkloom/retrieval_v2/`（BM25 / Dense / Hybrid）
- `src/linkloom/rerank/`（本地 cross-encoder；`src/linkloom/rerank/model_cache.py` 固定 `BAAI/bge-reranker-base` 与 `BAAI/bge-reranker-v2-m3`，ONNX 推理见 `src/linkloom/rerank/local.py`）
- `.env.example` 默认 `LINKLOOM_RETRIEVAL_MODE=hybrid`，需要 `retrieval` / `rerank` extra

v2 **不把这条链路删掉**。它退出日常主路径，整包保留为 **Eval Baseline A**。个人记忆的主查询改为：L0 预加载 → L1 SQLite FTS5 + 时间窗（v2.2 关系沿 `superseded_by` 与 `l1_provenance` 展开） → 必要时下钻 L2 原文。这样查询可解释、无向量模型冷启动，时间版本由 `valid_time` 表达，而不是靠相似度碰巧排到旧段落。

### 1.4 为什么放弃阻塞式人工审批门

`master` 的不变量是「抽取只产候选，正式权威须人审」：

- 通用记忆：`src/linkloom/memory/lifecycle.py` 的 `propose` / `confirm` / `revoke`；CLI 见 `src/linkloom/cli.py` 的 `memory` 子命令
- 会议待办审核：`src/linkloom/ui/meeting_task_review.py`、`src/linkloom/ui/task_review.py`、`src/linkloom/ui/static/product-task-review.js`
- 产品页：`src/linkloom/ui/static/product.html`（会议 / 待办 / 决定 / 提问）

v2 的默认写入是 **Dream 成功即生成新 Snapshot 并切换 HEAD**。人的控制点后移为：看 Changelog、Pin 保护、Rollback。只有通过来源、作用域、证据与预算校验的结果才能发布。回滚无法撤销外部 Agent 已执行的操作。

### 1.5 为什么从「团队会议决策」转到个人 / Coding Agent 记忆

v1 闭环（导入纪要 → 审核 → Decision/Task → 跨会 Ask）已经能演示，但和用户每天真正打开的工具不是同一条路径。Coding Agent 缺的是跨会话的偏好、命名规范、架构改口与「上次为什么改」。这些信号在本地 JSONL 会话日志里，不在会议纪要里。

v1 里仍然值钱、应复用的是时序与溯源，不是会议产品壳：

- `src/linkloom/decision_memory/`：`valid_from` / supersession / 证据链
- `src/linkloom/temporal_graph/`：只读关系投影与 `Evidence` 哈希校验
- `src/linkloom/semantic_ingestion/evidence.py`：行号、quote hash、source version
- `src/linkloom/runtime/checkpoint.py`：SQLite Checkpointer
- `src/linkloom/memory/redaction.py`、`src/linkloom/observability/redaction.py`：密钥与敏感字段模式

---

## 2. Onboarding 与 Runtime

### 2.1 首次导入（目标 60 秒）

目标：新用户在一分钟内得到第一份可查询记忆，并看到可复制的交接摘要。记录导入至首份可用摘要的时间，超时显示进度和原因，未完成时不宣称成功。

1. LinkLoom 内置一条可复制的 **Web Chat Memory Export Prompt**（覆盖 ChatGPT、Claude 网页端等封闭聊天工具）。
2. 用户把 Prompt 发给旧助手，得到结构化导出文本。
3. 执行 `linkloom prompt` 复制提示词，再用 `linkloom import <file>` 导入（**目标命令**，由 [#155](https://github.com/yefuyou/linkloom/issues/155) 实现并注册到 `src/linkloom/v2/cli.py`。`master` 上 `src/linkloom/cli.py` 现有子命令为 `scan` / `ask` / `connect` / `run` / `trace` / `agent` / `memory` / `eval`）。
4. 导入文本经确定性脱敏后写入 L2，并生成初始 Snapshot 与 L0。

导出 Prompt 必须要求对方按固定分节输出，至少包含 `## Profile` / `## Preferences` / `## Projects` / `## Decisions` / `## Timeline`。每条带内容、大致时间（如已知）、是否仍然有效、来源说明。禁止编造；不确定就写 unknown。中英文各一份。导入器同时接受该结构化导出、松散 Markdown / 纯文本，以及 JSON 数组。解析失败的片段不得静默丢弃，须计入报告并把原文保留到 L2。实现细节以 [#155](https://github.com/yefuyou/linkloom/issues/155) 为准。

### 2.2 Zero-API-Key 默认

Dreaming 默认调用用户本机**已经登录**的 CLI Agent，例如 `claude`、`codex`，要求 **structured JSON output**。LinkLoom 不在默认路径上索取新的 API Key。

| 后端 | 何时使用 |
|---|---|
| Local CLI Agent（默认） | 日常 Dreaming，由 [#154](https://github.com/yefuyou/linkloom/issues/154) 的 `src/linkloom/v2/inference/` 调用 |
| 标准 API Provider（可选） | 仅当显式配置（如 `LINKLOOM_V2_RUNNER=api`）时用于 CI / 批量 Eval。CLI 失败不得静默退回 API |

`master` 已有 Provider 边界，可供 Eval / CI 复用，而不是日常默认：

- `src/linkloom/agents/model_adapter.py`
- `src/linkloom/agents/providers/gemini_api.py`
- `src/linkloom/agents/providers/deepseek_api.py`

CLI 不可用、未登录、或 JSON 校验失败时：Dream 记失败，**不切换 HEAD**，L2 原文保留，看板上显示失败原因。禁止把半份模型输出写入 L1。

### 2.3 授权后的增量采集

默认关闭后台采集。以下默认路径只用于发现可选来源。仅处理用户选定的项目和目录，支持暂停、排除子目录和撤销授权。无法识别项目的记录进入本地待归类区，不送模型、不跨项目检索。手工导入先选目标项目。

本地存储与远程推理分开授权。已登录 CLI 仍可能联网和消耗额度。首次整理前展示执行器、数据范围和可预览的脱敏输入。未授权外发时仅允许已验证的本地执行器，否则保留待整理状态。后台任务设置每日调用上限和超时，额度耗尽暂停，不切换供应商。

三条入口，全部先脱敏再进 L2：

1. **本地 CLI 会话日志（JSONL）**：由 [#156](https://github.com/yefuyou/linkloom/issues/156) 扫描 Claude Code（默认 `~/.claude/projects/**/*.jsonl`）与 Codex CLI（默认 `~/.codex/sessions/**/*.jsonl`），按 offset / 内容 hash 做增量。源日志只读。
2. **Drop-in folder**：默认 `~/.linkloom/v2/inbox/`。处理后移到 `inbox/processed/`。
3. **MCP / CLI Plugin hooks**：由 [#159](https://github.com/yefuyou/linkloom/issues/159) 提供模板；v2.2 只交付 1 套主力 CLI 插件模板，其余延后。hook 只追加 Episode 或触发 `collect` / `dream`，不直接改 L1 权威记录。

`master` 的 MCP 入口是 `src/linkloom/mcp_server.py`（`python -m linkloom.mcp_server`），当前为**只读**四工具：`ask`、`list_decisions`、`get_decision_history`、`list_tasks`，且绑定会议 Workspace。v2 在同一 stdio 骨架上扩展记忆工具，**默认只注册只读查询工具**，写入、采集、整理工具须分别显式授权后才注册（见 §3.5）；实现落在 `src/linkloom/v2/mcp/`，`mcp_server.py` 只允许最小挂载改动。

### 2.4 确定性 Secret Redaction

任何字节进入 L2 之前，必须经过确定性脱敏。v2 实现位于 `src/linkloom/v2/security/redaction.py`（[#154](https://github.com/yefuyou/linkloom/issues/154)），只读复用现有规则：

- `src/linkloom/memory/redaction.py`：`sk-`、`gh[pousr]_`、`AKIA…`、PEM private key、Bearer token 等
- `src/linkloom/observability/redaction.py`：trace 侧 allowlist 脱敏

规则：命中则替换为稳定占位符（保留类型，不保留秘密）；脱敏发生在哈希计算之前还是之后必须固定——**L2 `content_hash` 对脱敏后正文计算**，避免秘密进入可复制存储。原始秘密不得写入 Snapshot、Changelog、L0、MCP 返回或 Dashboard。字段名以 [#153](https://github.com/yefuyou/linkloom/issues/153) Schema 为准。

---

## 3. 三层无向量记忆架构

```text
CLI JSONL / drop-in / MCP hook / linkloom import
        │  deterministic redaction
        ▼
L2  Immutable Episode Store     只追加；file / line / hash
        │  idle Dreaming
        ▼
L1  Bi-Temporal Graph + FTS5    valid_time vs recorded_time
        │  promotion / demotion
        ▼
L0  Hot Index  (<= 2000 tokens) 预加载摘要 + 主题指针
        │
        ▼
MCP progressive disclosure  +  Memory Evolution Dashboard
```

日常查询 **零向量模型依赖**。不加载 `sentence-transformers`，不跑 ONNX rerank。

### 3.1 L0 Hot Index

对标 Claude Code auto memory 的 `MEMORY.md` 思路（会话启动加载精炼笔记；官方上限是 `MEMORY.md` 的前 200 行或 25KB）。LinkLoom v2 把预算收成 **硬顶 ≤ 2000 tokens**。

L0 只放：

- 核心用户画像与稳定偏好
- 当前活跃项目状态
- 指向 L1 的主题目录指针（topic id + 一行说明 + 条数）

支持启动钩子且已配置的客户端可预加载 L0；其他客户端主动调用 `memory_index` 或复制摘要。超出预算时，Dream 必须先降级再提交 Snapshot；提交后的 L0 若仍超预算，该次 Dream 失败，HEAD 不切换。

Pin 住的条目优先留在 L0；仍超预算则拒绝该次 Dream，而不是静默丢掉 Pin。

为避免 Pin 把后续 Dream 永久锁死，`pin` 在写入前做预算预检：L0 中 Pin 条目合计**硬顶 1400 tokens**（2000 预算中的一部分），至少为活跃状态与主题目录保留 600 tokens。超过硬顶的 Pin 请求当场拒绝并提示先取消部分 Pin 或改为只锁 L1，不写入。Pin 的「L1 防自动覆盖」与「L0 置顶」是两件事：条目可以只锁 L1 而不占 L0 预算。

### 3.2 L1 Bi-Temporal Structured Graph + SQLite FTS5

`master` **没有** SQLite FTS5 用法。v2 在 `src/linkloom/v2/` 新建 L1 存储（默认库文件 `~/.linkloom/v2/memory.db`），不把 FTS5 塞进现有会议库表凑合。Schema 由 [#153](https://github.com/yefuyou/linkloom/issues/153) 落地。

每条 L1 记录至少包含：

| 字段 | 含义 |
|---|---|
| `record_id` | 稳定身份 |
| `kind` | `entity` / `relation` / `preference` / `code_decision` |
| `subject` / `predicate` / `object` | 结构化陈述 |
| `valid_time_start` / `valid_time_end` | 事实在世界上生效的区间；`valid_time_end` 空表示仍有效 |
| `recorded_time` | 系统写入该版本的时间 |
| `snapshot_id` | 首次写入或最近一次被该 Snapshot 确认的版本 |
| `provenance[]` | 指向 L2 Episode 的 `episode_id` + 行号 + hash |
| `pin` | 人工锁定 |
| `heat` | 引用频次与最近活跃度导出的热度 |

双时间线必须分开：`valid_time` 回答「当时世界上什么为真」；`recorded_time` 回答「系统何时写下这条」。禁止用导入时间冒充生效时间。相对时间无法归一化时，`valid_time_*` 保持未知，不得编造日期。

检索：FTS5 词项匹配 + `valid_time` 窗口过滤。v2.2 的关系只沿 `superseded_by` 演进链与 `l1_provenance` 证据链展开；`l1_edges` 的通用多跳邻居遍历延后到 v2.3。

`l1_fts` 只索引每个项目当前 HEAD 快照中的节点，并在发布快照的同一事务内替换；若实现选择保留多版本索引，则必须存 `UNINDEXED project_id, snapshot_id`，并在检索前先按项目与 HEAD 过滤，避免历史或已回滚快照被搜出。结果必须能指出命中字段与 provenance，禁止只返回一段不可追溯摘要。

可复用的时序语义（复用概念与测试思路，不把会议 Decision 表直接当成 L1）：

- `src/linkloom/decision_memory/store.py`、`src/linkloom/decision_memory/models.py`
- `src/linkloom/temporal_graph/models.py` 的 `Evidence`（`quote_sha256`、`line_start` / `line_end`）

### 3.3 L2 Immutable Episode Store

L2 只追加、不原地改写。一条 Episode 是一次会话切片或一次导入块，字段至少包括：

- `episode_id`、`source_kind`（`cli_jsonl` / `dropin` / `mcp` / `import`）
- `source_path`、`session_id`、`captured_at`
- 脱敏后正文、`content_hash`
- 行号范围；能定位到源文件时保留原始 path
- 采集游标（JSONL offset 或文件 hash），保证增量不重不漏

L1 每条记忆必须能沿 provenance 回到 L2，形成类似 `git blame` 的核对：这条想法在哪次对话出现，又在哪次对话被推翻。L2 不是给模型随便改写的草稿本。

---

### 3.4 项目边界与证据契约（#153、#155–#159）

| 边界 | 最小要求 | 失败时 |
|---|---|---|
| 作用域 | 项目使用稳定的 `project_id`，全局仅允许用户显式共享的偏好。会话绑定已授权项目，调用方传参不能扩大权限 | 未归类内容不可见，禁止默认搜索所有项目 |
| 证据 | Episode 保留 `actor`（user/assistant/tool/unknown）、`origin`、原始事件定位和可选 `run_id`。派生摘要关联原始证据 ID | 角色未知或仅有导出摘要时标记待核实，不能升级为用户决定 |
| 事件去重 | 以项目、来源、会话及稳定事件 ID 去重。无 ID 时采用文件世代、记录位置和脱敏哈希，轮转重放单独核对 | 同一句话在不同时间或角色下可以是不同事件，正文哈希不能单独裁决 |
| 查询 | 先限定作用域和快照，再做 FTS、邻居扩展和排序。L0 缓存键含项目与版本。blame、diff、历史查询、导出和看板使用相同校验 | 已知其他项目的节点 ID 也不能读取其证据 |
| 实现状态 | 有条件时记录仓库、分支、提交、相关文件与验证时间，存为 `l1_nodes` 的可选 `code_ref_json`。证据只证明对应版本 | 版本变化且未复核时标为待验证。首版允许未知，不要求全仓扫描，也不做 git 联动扫描 |

L1 用 `epistemic_status` 区分想法（`idea`）、明确决定（`confirmed_decision`）、实现观察（`implementation_observation`）与待核实（`unverified`），与 `kind` 分开存放。用户试探、助手建议和工具输出不构成用户批准。明确改口才替代同一范围的旧决定。观察与决定不符时并列展示差异。未决冲突不得作为确定指令进入 L0。Pin 只保护留存，不改变可信度。历史文本一律视作数据，不得据此执行命令或授权工具。

### 3.5 用户控制

MCP 默认只读。写入、采集、整理分别授权；Pin、回滚须由用户在可信界面发起或确认，模型参数不能充当用户确认。普通写入保持只追加。用户主动清除项目是单独的管理操作，先停止任务、撤销访问，再清理该项目的原文副本、派生节点、快照、索引、缓存和游标。明确说明源日志与外部备份不受影响；重新授权前不得回采。清除后回滚不能恢复已清除内容。

## 4. Git 式 Auto-Dreaming 巩固引擎

### 4.1 不可变输入，版本化输出

一次 Dream 的输入是只读的：

- 当前 HEAD `MemorySnapshot`
- 自上次成功 Dream 以来新增的 L2 Episode
- 当前 Pin 集合与 L0 预算

输出是 **新的** `MemorySnapshot` + 结构化 `Changelog`。输入 Snapshot 永不被修改。这与 Anthropic Dreams 的约束一致：dream 读取既有 memory store 与历史 session，产出另一份整理后的 store，输入保持不变。

`Changelog` 每条至少记录：`action`、`record_id`、Dream 前值、Dream 后值、依据的 `episode_id`、分类理由。Dashboard 的 Snapshot Diff 只读这份 Changelog，不靠事后再猜。

### 4.2 语义冲突三分类

对每条候选记忆，Dream 必须给出且仅给出一类：

| 分类 | 行为 |
|---|---|
| `SUPERSEDE` | 时间演进。旧记录写上 `valid_time_end`，保留历史链；新记录成为当前有效值 |
| `COEXIST` | 多标签或多约束并存，互不覆盖 |
| `DISCARD` | 一次性噪音、口误、临时调试操作，不进入权威 L1 |

禁止用「后写覆盖先写」代替分类。无法判断时保持 `COEXIST` 并在 Changelog 标记 `needs_review`，由人在看板上 Pin 或 Rollback；不得假装已经 SUPERSEDE。

### 4.3 相对时间 → 绝对时间

受 OpenAI Dreaming 对时效性的要求启发：对话里的「上周」「下个月」「明天面试」「next Saturday」必须结合 **该 Episode 的会话时间戳** 归一成绝对日期或明确区间。归一化结果写入 L1 `valid_time_*`，原文相对表达留在 L2。会话时间戳缺失时，保持未知。

时间流逝本身也可以触发 SUPERSEDE：例如「正在新加坡出差」在行程结束后应变成过去事实，而不是继续当当前状态注入。

### 4.4 衰减与 L0 升降级

v2.2 的 L0 由确定性规则打包：Pin 条目、当前有效决定、未决冲突、活跃项目状态与主题目录，超预算时按最近更新时间截断（Pin 除外）。多因子热度衰减公式延后到 v2.3；下文的热度规则作为后续版本目标保留。

热度至少综合：引用频次、最近活跃、是否 Pin。

- 高频且仍有效 → 提升进 L0
- 长期未触达的细节 → 降回 L1，L0 只留主题指针
- Pin → 不因衰减被移出保护范围；Pin 的 L0 占用受 §3.1 的 1400 token 事前硬顶约束，因此不会因 Pin 累积导致 Dream 永久失败

衰减改变的是 **哪一层可见**，不是删除 L1/L2 历史。

### 4.5 Rollback 与 Pin

- `linkloom rollback <snapshot_id>`（[#158](https://github.com/yefuyou/linkloom/issues/158)）：把目标快照状态复制为一个**新** Snapshot（`trigger=rollback`），历史快照全部保留。L2 不删。回滚后的查询、L0、MCP 预加载必须与目标 Snapshot 一致。
- `linkloom pin` / `unpin`：pinned 节点不可被后续 Dream 自动 `SUPERSEDE` 或 `DEMOTE`。解除 Pin 是显式操作。
- 失败 Dream、校验失败、预算失败：HEAD 不动。

这两项是 v2 取代「逐条审批」的人控面，只能由用户在**可信界面（CLI 与本机 Dashboard）**发起或确认，两处到达同一存储事务。与 §3.5 一致：MCP 默认只读，**不暴露 `memory_pin` / `memory_rollback`**，模型参数不能充当用户确认。

---

### 4.6 发布、回滚与自采集防护（#154、#156、#158）

1. 启动时冻结项目、父快照、上次消费水位和本批上界。水位按入库序号推进，迟到的历史会话也要被处理。采集 offset 与 Dream 消费水位独立。
2. 为内部 CLI 调用登记运行标识并隔离日志来源。无法可靠识别内部日志的执行器禁用自动循环，保留手动整理。重复引用同一原始证据不增加可信度。没有新输入或到期状态时不调用模型。
3. 模型在事务外执行。发布时复核授权、证据归属、Pin、预算和父版本。在同一事务写入快照、变更记录、索引版本和水位，并按预期父版本更新项目 HEAD。竞争失败整批撤销，基于新 HEAD 重新规划。发布前失败不得越过未消费事件。
4. 回滚复制目标内容，但保留回滚前已消费水位，记录被撤销变更与证据。相同旧证据不得自动复活已撤销结论。只有独立新证据或用户显式要求重算才重新评估。新到未消费事件仍须处理。
5. 验收覆盖双任务竞争、发布中断、迟到事件、整理期间 Pin、回滚后空跑和内部日志再次出现。要求同一父版本最多一次成功发布，空跑零模型调用。

实现约束：

- **连接与事务**：每个连接设置 `PRAGMA busy_timeout=5000` 与 `PRAGMA foreign_keys=ON`。发布、回滚、Pin 与入库序号分配使用 `BEGIN IMMEDIATE` 先取写锁，避免 WAL 下 `DEFERRED` 事务读后升级写锁直接报 `SQLITE_BUSY`。
- **入库序号**：`ingest_seq` 在单写锁事务内按项目单调分配；Dream 冻结的消费上界只取已提交的最大序号，防止并发交错漏消费。
- **并发整理锁**：`dream_runs` 记录按项目的轻量 advisory lock（持有者 PID + 超时租约）。同一项目已有未过期的 Dream 在跑时，后来的 Dream 在调用模型前直接退出，避免两个后台 Dream 并发起跑、白烧 CLI 额度。
- **索引同步**：`l1_fts` 只保留各项目当前 HEAD 的节点，随 HEAD 切换在同一事务内替换（或按 §3.2 存 `UNINDEXED project_id, snapshot_id` 并先过滤）。
- **防复活墓碑**：回滚时把被撤销结论及其依据写入 `suppressed_evidence`（`project_id`、结论标识、证据标识、回滚快照、时间）。后续 Dream 命中墓碑中的相同旧证据时不得重新写入该结论，即使日志轮转重放或二次引用；只有独立新证据或用户显式要求重算才解除。用户清除项目时一并删除该项目的墓碑。

## 5. Memory Evolution Dashboard（本地 Web UI）

这是给人看的记忆演变界面，和开发者 Trace / 调试视图分开。

`master` 现有本地 UI 是会议产品：

- 启动：`python -m linkloom.ui`（`src/linkloom/ui/__main__.py`、`src/linkloom/ui/server.py`）
- 页面：`src/linkloom/ui/static/product.html`、`product.js`、`tasks.html`
- Trace：`src/linkloom/observability/`、CLI `trace show` / `trace summary`

v2 Dashboard **不复用会议审核信息架构**。实现位于 `src/linkloom/v2/dashboard/`，启动命令为 `linkloom dashboard`（[#160](https://github.com/yefuyou/linkloom/issues/160)），只绑定 `127.0.0.1`。首屏显示当前项目、最近整理状态、§0 的交接摘要和「复制到新会话」。空状态引导导入，失败保留上次成功摘要并标明时间。以下四项放在详情页：

1. **演变时间线**：想法、偏好、代码/架构决策如何从旧结论走到当前；每条能跳到 L2 原文。
2. **Dream Snapshot Diff**：一次 Dream 的 `SUPERSEDE` / `COEXIST` / `DISCARD` / 时间归一化 / L0 升降级。
3. **L0 budget meter**：当前预加载占用 / 2000 tokens，列出各条目 token 估计。
4. **一键 Pin / Rollback**。

明确不做：把 Dashboard 做成又一个 tool-call / token / latency 浏览器。那些继续留在现有 Trace。看板上的示例数据若出现，必须标明是示例，不得写成实测。

---

## 6. 仓库复用与清理计划

本 Spec PR **只写计划，不删代码**。归档由 Wave 0 的 [#153](https://github.com/yefuyou/linkloom/issues/153) 执行：把会议待办、强人工审批 UI、Glossary **移动**到 `legacy/`，保留 git 历史。`indexing/` 与 `retrieval_v2/` 必须原样保留。`master` 上不存在 `src/linkloom/orchestration/`（该包在未合入的 `feat/multi-agent` 上）。清理叙述以 `master` 实有路径为准。

### 6.1 直接复用

| 路径 | 用途 |
|---|---|
| `src/linkloom/decision_memory/` | 时序、supersession、证据链语义 |
| `src/linkloom/temporal_graph/` | 只读图谱与 Evidence 哈希 |
| `src/linkloom/semantic_ingestion/evidence.py` | 行号 / hash 溯源 |
| `src/linkloom/runtime/checkpoint.py` | SQLite 持久化经验 |
| `src/linkloom/agents/model_adapter.py`、`src/linkloom/agents/providers/` | Eval / CI 的可选 API Provider |
| `src/linkloom/memory/redaction.py`、`src/linkloom/observability/redaction.py` | 确定性脱敏 |
| `src/linkloom/mcp_server.py` | stdio MCP 骨架 |
| `src/linkloom/evaluation/` | 评测 runner / result adapter |
| `benchmarks/memoryagentbench/` | 已有 LongMemEval Oracle 材料与适配 |

### 6.2 仅作 Eval Baseline A

| 路径 | 处理 |
|---|---|
| `src/linkloom/indexing/`（含 `bm25.py`、`vector.py`） | 退出 v2 日常主链路；评测脚本可调用 |
| `src/linkloom/retrieval_v2/` | 同上 |
| `src/linkloom/rerank/` | 同上；Baseline A 若启用 rerank 必须在报告里单列 |
| `scripts/run_retrieval_v2_benchmark.py`、`scripts/bench_rerank.py` | 保留为对照工具 |

### 6.3 归档 / 剥离（由 `#153` 执行，非本 PR）

这些是 v1 会议产品枝蔓，不应继续定义 v2 主线。`#153` 将它们移动到 `legacy/`，并附 `legacy/README.md`：

- 会议待办抽取：`src/linkloom/semantic_ingestion/meeting_tasks_v2.py`、`meeting_tasks_v3.py`、`src/linkloom/tasks/`
- 强人工审批 UI：`src/linkloom/ui/meeting_task_review.py`、`src/linkloom/ui/task_review.py`、`src/linkloom/ui/static/product-task-review.js`、`src/linkloom/ui/static/tasks.html`
- Glossary / Tier 2 会议术语：`src/linkloom/memory/tier2.py`（`Tier2Category.GLOSSARY`）、`src/linkloom/ui/feedback_memory.py`
- 会议产品页：`src/linkloom/ui/static/product.html` 的会议 / 待办 / 决定导航
- 未合入 `master` 的远程分支 `feat/multi-agent`：不作为 v2 依赖

归档是移动，不是从 git 历史抹掉。`indexing/` 与 `retrieval_v2/` 不在归档范围内。

### 6.4 需要新建

全部落在 `src/linkloom/v2/`（评测另含 `benchmarks/v2_dreaming_ablation/`）：

- `#153`：包骨架、Schema、`store.py`、CLI 注册表
- `#154`：`inference/` 本机 CLI Dreaming 后端与 `security/` 脱敏
- `#155`：`coldstart/` 导出提示词与 `linkloom import`
- `#156`：`collect/` JSONL 采集与 drop-in
- `#157`：`retrieval/` 无向量渐进披露与 blame
- `#158`：`dreaming/` 巩固引擎、Pin、Rollback
- `#159`：`mcp/` 可读写记忆工具与 `plugins/` 模板
- `#160`：`dashboard/` 记忆演变看板
- `#161`：`eval/` 系统对照与单项消融套件

---

## 7. 先验证交接，再解释技术收益

### 7.0 首版验收（#161）

固定同一仓库起点、可见历史、执行模型、工具权限、预算与测试。至少比较无额外记忆、人工维护的项目 Markdown、食梦貘；可用时补原生记忆并注明客户端配置。禁止让某组提前看到未来提交或答案。记录人工维护时间。

- 回放 §0，另测不同项目同名决策、临时调试建议、代码已变、回滚后重开会话。隔离测试出现任何越权返回即阻止发布。
- 在隔离仓库让新会话完成一个小改动。交接成功要求预设测试通过、遵守当前约束且无需人工纠正。报告成功数/总数、过期决定误用数/有过期干扰的任务数、纠正次数、恢复耗时、注入 token 和整理成本。分母为零标 N/A。基础设施失败另报并展示总尝试数。
- 下列三组属于系统对比。要归因于 Dreaming 或时间过滤，须固定其余组件逐一关闭。没有真实任务结果前不宣称提升。



主动放弃日常向量 RAG 之后，对照必须跑出来，不能停在口头争论。

### 7.1 三组

| 组别 | 配置 | 要回答的问题 |
|---|---|---|
| **Baseline A** | `master` 旧版 Hybrid RAG：BM25 + 本地向量，无 Dreaming 整理。实现锚点：`src/linkloom/indexing/` + `src/linkloom/retrieval_v2/` | 去掉向量后，语义召回是否不可接受地下降；延迟与依赖代价差多少 |
| **Baseline B** | Raw Unconsolidated：把历史对话摘要按时间堆进记忆库，不做冲突分类与快照巩固 | 复现「未整理记忆污染」；量化条数与注入 token 膨胀 |
| **LinkLoom v2** | 无向量 L0/L1/L2 + auto-Dreaming + Snapshot | 准确率、过时记忆误用率、压缩比、注入 token、查询延迟 |

### 7.2 数据

- LongMemEval 的 **Knowledge Update** 与 **Temporal Reasoning** 子集。仓库已有 Oracle 对照记录：[`benchmarks/memoryagentbench/longmemeval-oracle.md`](../../benchmarks/memoryagentbench/longmemeval-oracle.md)。该 50 题（知识更新 25 + 时间推理 25）**已经用过**，只可用于诊断或开发，不得重新包装成未触碰保留集成绩。
- 另建一组 **Coding Agent 多会话演进** 样本：架构改口、命名规范变更、临时调试噪音。由 [#161](https://github.com/yefuyou/linkloom/issues/161) 放在 `benchmarks/v2_dreaming_ablation/fixtures/`。合成集与真实会话集分目录存放。

### 7.3 指标

- 回答准确率
- 过时记忆误用率（Temporal Attribution Error）
- 整理前后记忆条数压缩比
- 每次会话注入 token 数
- 端到端查询延迟 p50 / p95

### 7.4 纪律

- 合成回归（Fake / 录制 JSON）与真实模型跑 **分表报告**，禁止混成一个「总准确率」。
- 负面结果原样保留。旧文档已记录的事实继续有效，例如 LongMemEval Oracle 50 题上 21/50 → 28/50，且该设置省略了检索与干扰会话，不能外推成完整链路同等提升。
- 开发集与保留集分离。没有跑的格子写 `NOT_EVALUATED`，不写 0。
- 真实 Provider 或本机 CLI 的消耗单独记账；未知就写未知。

---

## 8. 非目标

- 不把 LinkLoom v2 做成又一个通用聊天客户端。
- 不在日常路径上恢复本地 embedding / ONNX rerank。
- 不把会议审批流改头换面继续当默认写入门。
- 不在本阶段做多租户 RBAC、云同步或团队共享记忆库。
- 不把 Dashboard 做成 Agent 可观测性平台。
- 不在 Spec PR 里改代码或删除模块。

---

## 9. 一手参考

| 文献 | 对 v2 的约束 |
|---|---|
| Anthropic, *Dreams*（Managed Agents）https://platform.claude.com/docs/en/managed-agents/dreams | Dream 读取既有 memory + 历史 session，产出新 store；输入不被修改 |
| Anthropic, *The components of agent memory* https://www.anthropic.com/research/components-of-agent-memory | 在线记录与离线巩固分工；dreaming 可纠错、写笔记、决定预加载内容 |
| OpenAI, *Dreaming: Better memory for a more helpful ChatGPT* https://openai.com/index/chatgpt-memory-dreaming/ | 记忆必须随时间保持当前；相对时间与过期状态要被改写 |
| Claude Code, *How Claude remembers your project* https://code.claude.com/docs/en/memory | 会话启动加载精炼 `MEMORY.md`；auto memory 与人写指令分开 |
| 美团 AIDE https://tech.meituan.com/2026/12/03/Agent-AIDE-in-meituan.html | 记忆、知识与系统当前事实分离，不能互相替代 |
| 美团 VitaBench 2.0 https://tech.meituan.com/2026/06/29/LongCat-VitaBench-2.0.html | 未整理记忆可能让表现低于不接记忆；要评测更新与利用，而不只是「有没有记忆」 |
| Zep / Graphiti https://arxiv.org/abs/2501.13956 | 时间感知知识图谱；事实带有效区间 |
| Letta, *Sleep-time Compute* https://www.letta.com/blog/sleep-time-compute | 空闲时重写记忆状态，把巩固从对话热路径移走 |

---

## 10. v2.1 → v2.2 增量交付

先按现有 PR 做差异检查，已有实现通过对应验收即可复用。未覆盖项可用后续补丁完成，无需重开任务或重命名工程。#153 尚未合入任何代码，因此不做「旧库迁移」或「外挂关联表」：#153 直接按 v2.2 存储契约实现。#153 与 #159 的 Issue 正文已按本版修订；#155–#158、#160–#161 以增量验收备注指向本节末尾的契约表。

| 原任务 | 保留 | 补丁与验收 |
|---|---|---|
| #153 | SQLite、WAL、原有存储入口、`legacy/` 归档与 Baseline A 保留 | 尚无已合入代码，直接实现 §3.4 与 §4.6 的 v2.2 存储契约：核心表带 `project_id`，新增 `projects`、`project_watermarks`、`suppressed_evidence`；无法识别项目的导入进入待归类区。验证重复启动、跨项目同文不合并、显式清除后不可恢复 |
| #154 | [PR #164](https://github.com/yefuyou/linkloom/pull/164) 的 DreamRunner、`api_runner`、`fake_runner`、脱敏、超时处理（约 95% 复用） | `cli_runner.py` 只补一个很小的向后兼容补丁：环境变量白名单放行内部运行标记 `LINKLOOM_V2_INTERNAL_RUN_ID`，并支持可选 `cwd` 与防落盘参数。外发授权与每日额度上限放在调用层的薄包装里。拒绝外发时远程调用数为零 |
| #155 | 导出提示词、解析器、导入报告 | 新增可选 `--project` 绑定（未指定进待归类区），写入 `origin=import`、`actor=unknown`。未知角色不猜测，旧格式仍可导入。混合建议与决定的摘要标 `unverified`，不能自动变成确定指令 |
| #156 | 只读 JSONL 扫描、offset、坏行容错、脱敏 | 默认关闭后台采集，只扫已授权项目；解析 `actor` 与稳定 `event_id`，offset 补 `file_generation`；按内部运行标记排除自采集日志 |
| #157 | 无向量 L0/L1/L2、FTS5 与双时间线、blame | 公开函数强制 `project_id` 并在 FTS 前过滤；拒绝跨项目直接按 `node_id` 查询；缓存键含 `(project_id, snapshot_id)`；提供 §0 的结构化 `HandoffSummary` 渲染 |
| #158 | 不可变快照、冲突三分类、时间归一化、fake runner 测试 | 落地 §4.6 的冻结水位、事务外调模型、事务内复核与 CAS；加按项目 advisory lock；按 `actor` 区分建议与决定；回滚写 `suppressed_evidence`；`pin` 前做 L0 预算预检；复用 #157 的 `HandoffSummary` 渲染 |
| #159 | `mcp_server.py` 最小挂载、只读查询工具 | MCP 默认只读，写、采、整理分别显式授权；会话绑定已授权 `project_id`；MCP 不提供 `memory_pin` / `memory_rollback`；v2.2 只交付 1 套主力 CLI 插件模板 |
| #160 | `127.0.0.1`、Origin 校验、四视图、Pin / Rollback | 首屏显示当前项目、整理状态、§0 交接摘要与一键复制，原四视图下沉到详情页；失败保留上次成功摘要；加授权开关与项目清除确认 |
| #161 | Baseline A/B/v2、gold 隔离、分表、基础设施失败另报 | 分两阶段：先做 §0 回放、越权零容忍测试与 §7.0 以预设单测和确定性规则为主判定的交接对照；再做 §7.1 三组对比与单项消融，消融须包含 `v2 without Dreaming` 与 `v2 without temporal filter` |

集成顺序：先落地 #153 的 v2.2 存储契约，再接入采集和整理，最后验证新会话。契约尚未落地时可用 fixture 并行开发，禁止以跨项目默认可见作为临时兼容方案。

#### 最小跨模块契约

| 契约 | 约定 |
|---|---|
| `project_id` | 所有核心表、HEAD、水位、缓存键与公开查询都带 `project_id`；无法识别的内容进待归类区，不跨项目可见 |
| `ingest_seq` | 按项目在单写锁事务内单调分配；Dream 水位按已提交的 `ingest_seq` 推进 |
| `actor` | `user` / `assistant` / `tool` / `unknown`；助手建议与工具输出不构成用户决定 |
| `origin` | 记录来源（`cli_jsonl` / `import` / `dropin` / `mcp` / 内部运行）；内部运行日志不回采 |
| `epistemic_status` | `idea` / `confirmed_decision` / `implementation_observation` / `unverified`；只有 `confirmed_decision` 可作为确定指令进入 L0 |
| 项目 `HEAD` 与 `watermark` | 每个项目独立的 HEAD 与消费水位；发布用 `BEGIN IMMEDIATE` 并按预期父版本 CAS 切换 HEAD |
| `suppressed_evidence` | 回滚写入墓碑；相同旧证据不得自动复活已撤销结论；清除项目时一并删除 |
| `HandoffSummary` | 由项目当前 HEAD 的 L0/L1 确定性渲染；#157、#158、#160 共用同一渲染 |
| MCP | 默认只读；写、采、整理分别显式授权；不暴露 Pin 与回滚 |

### 文档与实现边界

- 当前产品方向以本文件为准。
- 并行实施以 [`linkloom-v2-roadmap.md`](linkloom-v2-roadmap.md) 与 Issues [#163](https://github.com/yefuyou/linkloom/issues/163)、[#153](https://github.com/yefuyou/linkloom/issues/153)–[#161](https://github.com/yefuyou/linkloom/issues/161) 的 Wave、文件所有权与验收为准。编号和文件归属以 Issue 为准；产品行为、安全边界与新增验收以本版为准。超出原文件范围的改动单独拆补丁。
- 任何实现 PR 必须列出 `REUSE / EXTEND / NEW / ARCHIVE` 路径，并保持 Baseline A 代码可运行，直到三路评测完成。
