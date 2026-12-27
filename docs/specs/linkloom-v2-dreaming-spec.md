# LinkLoom v2 Spec：无感 Dreaming 记忆引擎与演变看板

> **版本**：Dreaming Spec v2.1 · 2026-12-27  
> **性质**：产品与工程实施基线。描述目标设计，**不是**已完成实现的声明。  
> **代码核查快照**：`master` = `9de6c61a5af85f04f2c1839ad5083ae42f25a223`。下文所有**现有**仓库路径均按该快照核对。  
> **与旧 Spec 的关系**：[`docs/specs/linkloom-v2-final-spec.md`](linkloom-v2-final-spec.md)（2026-11-19）记录的是会议决策工作台方向。本文件取代其作为 **当前产品方向**；旧文件保留为历史基线，本 PR 不改写、不删除。  
> **实施拆分**：与 GitHub Issues 一一对应，见 [`docs/specs/linkloom-v2-roadmap.md`](linkloom-v2-roadmap.md) 与跟踪 Issue [#163](https://github.com/yefuyou/linkloom/issues/163)。子 Issue 为 `#153`–`#161`。  
> **v2 包根**：`src/linkloom/v2/`。  
> **本轮操作**：只更新上述两份文档。不改 Python 源码，不删除现有模块，不跑收费模型。

---

## 0. 一句话定位

LinkLoom v2 是给本地 Coding / CLI Agent（Claude Code、Codex CLI、Grok Build）装的**无感本地长期记忆 Daemon + MCP Server**：平时静默采集会话，空闲时用用户本机已登录的 CLI Agent 做离线 auto-Dreaming，把碎片整理成 Git 式不可变 Snapshot；人通过 Memory Evolution Dashboard 回看想法、偏好与代码/架构决策如何演变，并可一键 Pin / Rollback。

日常主链路：**无向量**。L0 / L1 / L2 渐进披露。默认 **Zero-API-Key**。

---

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

v2 **不把这条链路删掉**。它退出日常主路径，整包保留为 **Eval Baseline A**。个人记忆的主查询改为：L0 预加载 → L1 SQLite FTS5 + 实体邻居 + 时间窗 → 必要时下钻 L2 原文。这样查询可解释、无向量模型冷启动，时间版本由 `valid_time` 表达，而不是靠相似度碰巧排到旧段落。

### 1.4 为什么放弃阻塞式人工审批门

`master` 的不变量是「抽取只产候选，正式权威须人审」：

- 通用记忆：`src/linkloom/memory/lifecycle.py` 的 `propose` / `confirm` / `revoke`；CLI 见 `src/linkloom/cli.py` 的 `memory` 子命令
- 会议待办审核：`src/linkloom/ui/meeting_task_review.py`、`src/linkloom/ui/task_review.py`、`src/linkloom/ui/static/product-task-review.js`
- 产品页：`src/linkloom/ui/static/product.html`（会议 / 待办 / 决定 / 提问）

v2 的默认写入是 **Dream 成功即生成新 Snapshot 并切换 HEAD**。人的控制点后移为：看 Changelog、Pin 保护、Rollback。错误 Dream 的代价是一次回滚，不是每天点几十条确认。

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

### 2.1 60 秒冷启动

目标：新用户在一分钟内得到第一份可查询记忆，并在看板上看到初始图谱。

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

### 2.3 持续静默采集

三条入口，全部先脱敏再进 L2：

1. **本地 CLI 会话日志（JSONL）**：由 [#156](https://github.com/yefuyou/linkloom/issues/156) 扫描 Claude Code（默认 `~/.claude/projects/**/*.jsonl`）与 Codex CLI（默认 `~/.codex/sessions/**/*.jsonl`），按 offset / 内容 hash 做增量。源日志只读。
2. **Drop-in folder**：默认 `~/.linkloom/v2/inbox/`。处理后移到 `inbox/processed/`。
3. **MCP / CLI Plugin hooks**：由 [#159](https://github.com/yefuyou/linkloom/issues/159) 提供 Claude Code / Codex / Grok Build 模板。hook 只追加 Episode 或触发 `collect` / `dream`，不直接改 L1 权威记录。

`master` 的 MCP 入口是 `src/linkloom/mcp_server.py`（`python -m linkloom.mcp_server`），当前为**只读**四工具：`ask`、`list_decisions`、`get_decision_history`、`list_tasks`，且绑定会议 Workspace。v2 在同一 stdio 骨架上扩展可读写记忆工具；实现落在 `src/linkloom/v2/mcp/`，`mcp_server.py` 只允许最小挂载改动。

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

每次新会话由 MCP / Plugin **预加载 L0**。超出预算时，Dream 必须先降级再提交 Snapshot；提交后的 L0 若仍超预算，该次 Dream 失败，HEAD 不切换。

Pin 住的条目优先留在 L0；仍超预算则拒绝该次 Dream，而不是静默丢掉 Pin。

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

检索：FTS5 词项匹配 + 实体邻居扩展 + `valid_time` 窗口过滤。结果必须能指出命中字段与 provenance，禁止只返回一段不可追溯摘要。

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

热度至少综合：引用频次、最近活跃、是否 Pin。

- 高频且仍有效 → 提升进 L0
- 长期未触达的细节 → 降回 L1，L0 只留主题指针
- Pin → 不因衰减被移出保护范围；若因此无法满足 2000 token 预算，Dream 失败

衰减改变的是 **哪一层可见**，不是删除 L1/L2 历史。

### 4.5 Rollback 与 Pin

- `linkloom rollback <snapshot_id>`（[#158](https://github.com/yefuyou/linkloom/issues/158)）：把目标快照状态复制为一个**新** Snapshot（`trigger=rollback`），历史快照全部保留。L2 不删。回滚后的查询、L0、MCP 预加载必须与目标 Snapshot 一致。
- `linkloom pin` / `unpin`：pinned 节点不可被后续 Dream 自动 `SUPERSEDE` 或 `DEMOTE`。解除 Pin 是显式操作。
- 失败 Dream、校验失败、预算失败：HEAD 不动。

这两项是 v2 取代「逐条审批」的人控面，必须能在 CLI、MCP、Dashboard 三处到达同一存储事务。

---

## 5. Memory Evolution Dashboard（本地 Web UI）

这是给人看的记忆演变界面，和开发者 Trace / 调试视图分开。

`master` 现有本地 UI 是会议产品：

- 启动：`python -m linkloom.ui`（`src/linkloom/ui/__main__.py`、`src/linkloom/ui/server.py`）
- 页面：`src/linkloom/ui/static/product.html`、`product.js`、`tasks.html`
- Trace：`src/linkloom/observability/`、CLI `trace show` / `trace summary`

v2 Dashboard **不复用会议审核信息架构**。实现位于 `src/linkloom/v2/dashboard/`，启动命令为 `linkloom dashboard`（[#160](https://github.com/yefuyou/linkloom/issues/160)），只绑定 `127.0.0.1`。页面职责必须换成下面四块：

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
- `#161`：`eval/` 三路消融套件

---

## 7. 三路消融评测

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

## 10. 文档与实现边界

- 当前产品方向以本文件为准。
- 并行实施以 [`linkloom-v2-roadmap.md`](linkloom-v2-roadmap.md) 与 Issues [#163](https://github.com/yefuyou/linkloom/issues/163)、[#153](https://github.com/yefuyou/linkloom/issues/153)–[#161](https://github.com/yefuyou/linkloom/issues/161) 的 Wave、文件所有权与验收为准。编号冲突时以 Issue 为准。
- 任何实现 PR 必须列出 `REUSE / EXTEND / NEW / ARCHIVE` 路径，并保持 Baseline A 代码可运行，直到三路评测完成。
