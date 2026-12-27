# LinkLoom（代号 DreamTapir / 食梦貘）· 跨 AI 记忆管理工具

> **版本**：Dreaming Spec v2.3（旗舰 RFC）· 2026-12-28  
> **性质**：产品与工程设计基线，描述目标设计，**不是**已完成实现的声明。  
> **取代**：v2.2.1 及更早的 Dreaming Spec 草案；v1 会议决策工作台方向见 [`linkloom-v2-final-spec.md`](linkloom-v2-final-spec.md)（历史基线）。  
> **实施拆分**：任务编号、Wave、文件所有权与增量验收见 [`linkloom-v2-roadmap.md`](linkloom-v2-roadmap.md) 与跟踪 Issue [#163](https://github.com/yefuyou/linkloom/issues/163)。本文只描述终态设计。

---

## 0. 换个 AI，接着昨天的事

**LinkLoom 把你选中的 AI 对话整理成一份可查证的记忆。下次换工具，打开项目就能看到上次做到哪儿、改过什么主意、还有什么没做。**

### 0.1 第一次使用

1. **投喂 · 导入对话**。选择一个项目，导入一段聊天记录，或授权读取该项目的 CLI 日志。先预览来源和范围。
2. **做梦 · 整理记忆**。手动点一次「立即整理」，之后可开启空闲时整理。整理结束后能看到本次新增、改动和仍不确定的内容。
3. **回忆 · 继续工作**。新会话通过已配置的插件读取摘要，也可以主动调用 MCP 或手动复制。两个 AI 之间不需要互相连接；LinkLoom 只传递背景，不派发任务，也不恢复进程。

### 0.2 首版演示与验收

在项目 A 的第一段会话里，用户选了向量检索。第二段里用户改为「日常查询用 FTS5，旧向量方案只留作评测」。助手随后建议重新启用向量检索，用户没有确认。项目 B 仍使用向量检索。

在另一个工具的新会话中询问「下一步怎么做？」，首屏应给出可复制的交接摘要：

> **当前决定**　日常查询用 FTS5。  
> **保留旧方案的原因**　做评测对照。  
> **实现进度**　尚无代码证据。先检查检索入口，再决定是否修改。  
> **依据**　可展开查看两次用户决定及发生时间。

通过条件：不把建议写成决定，不把计划说成已完成，不带出项目 B 的内容。追问「以前选过什么」能找到第一次决定。缺少依据的字段显示「未知」。全流程用两份会话 fixture 和一个新客户端即可回放，无需接入真实账号。

### 0.3 命名

对外名称统一为 **LinkLoom（代号 DreamTapir / 食梦貘）**：LinkLoom 是主名称，DreamTapir / 食梦貘是产品代号与吉祥物。吉祥物可以出现在按钮和呈现层，但按钮同时保留直白的动作名称。仓库、包、CLI、环境变量和数据路径沿用 LinkLoom，不因代号另起命名。

### 0.4 交接摘要（HandoffSummary）

交接摘要是一个**确定性的结构化投影**，由该项目**当前 HEAD 快照**的 L0 与 L1 渲染得到，Dreaming 不另行产出一份独立文本。检索、整理与看板共用同一个渲染函数和同一份 HEAD 数据；同一 `(project_id, snapshot_id)` 的渲染结果一致。

摘要按固定分区输出：

| 分区 | 内容 | 进入条件 |
|---|---|---|
| 当前决定 | 当前有效的用户决定 | 仅 `epistemic_status = confirmed_decision` |
| 保留旧方案的原因 | 被取代方案当初为何保留 | 由 `superseded_by` 演进链及其证据确定性映射 |
| 实现进度 | 代码层面已观察到的状态 | `implementation_observation`，附 `code_ref_json` 对应版本；无证据时显示未知 |
| 未决冲突 | 尚未裁决的分歧 | 单独列出，只作提示，不作为指令 |
| 待确认迁移记忆（Imported / Unverified） | 导入或角色未知、尚未经用户确认的条目 | `origin = import` 或 `actor = unknown` 且仍为 `unverified` |
| 依据 | 可展开的原始证据与时间 | 沿 `l1_provenance` 回到 L2 |

「待确认迁移记忆」分区解决冷启动的空摘要问题：导入内容默认是 `unverified`，不能进入「当前决定」，但如果摘要完全不展示它们，用户在 60 秒导入后看到的首屏几乎全是「未知」。该分区如实标注「来自导入，尚未确认」，让导入结果立刻可用，同时不把未核实内容提升为决定。导入流程可以提供一步可选的**批量确认**：用户勾选的条目由这次人工操作升级为 `confirmed_decision`，未勾选的留在待确认分区。

字段缺少依据时显示「未知」。未决冲突与助手建议不得进入「当前决定」。

---

## 1. 问题与设计转向

### 1.1 要解决的问题

个人与编程 Agent 的长期记忆普遍卡在三处：

1. **记忆会腐烂。** 随口的临时念头、数月前的旧方案、今天的最终决策混在同一堆文本里。美团 VitaBench 2.0 的公开结论是：多数模型接入未经整理的普通记忆后，表现反而低于不接记忆。
2. **日常向量 RAG 在个人规模上过重，且不懂时间。** 本地 embedding 与 rerank 依赖重、冷启动慢；语义相似度无法区分「旧事实已被新决策取代」与「两者并存」。
3. **要么黑盒，要么强审批。** 商业助手的自带记忆看不见、改不回；逐条人工确认候选又会打断心流，实际没人会天天审记忆。

### 1.2 三项转向

| 维度 | v1（会议决策工作台） | v2（本 Spec） |
|---|---|---|
| 产品对象 | 团队会议决策与待办恢复 | 个人 / Coding Agent 的长期记忆 |
| 日常检索 | BM25 + 本地向量混合检索，可选 rerank | 无向量 L0/L1/L2 渐进披露 |
| 写入治理 | AI 抽取只产 Draft，正式记录须人工确认 | 静默 auto-Dreaming + 不可变 Snapshot Changelog + 一键 Pin / Rollback |
| 人机界面 | 会议导入、审核队列、Ask、Trace | 面向人的 Memory Evolution Dashboard（想法与决策演变，不是运维 Trace） |
| 模型依赖 | 抽取与调查默认依赖远程 API Key | Dreaming 默认复用本机已登录 CLI；标准 API Provider 仅留给 CI 与批量评测 |

### 1.3 为什么放弃日常向量 RAG

v2 不删除 v1 的混合检索链路，它退出日常主路径，整包保留为 **Eval Baseline A**（路径清单见 Roadmap）。个人记忆的主查询改为：L0 预加载 → L1 SQLite FTS5 + 时间窗，关系沿 `superseded_by` 演进链与 `l1_provenance` 证据链展开 → 必要时下钻 L2 原文。这样查询可解释、没有向量模型冷启动，时间版本由 `valid_time` 表达，而不是靠相似度碰巧排到旧段落。

### 1.4 为什么放弃阻塞式人工审批门

v2 的默认写入是 **Dream 成功即生成新 Snapshot 并切换 HEAD**。人的控制点后移为：看 Changelog、Pin 保护、Rollback。只有通过来源、作用域、证据与预算校验的结果才能发布。回滚无法撤销外部 Agent 已经执行的操作。

### 1.5 为什么转向个人 / Coding Agent 记忆

Coding Agent 缺的是跨会话的偏好、命名规范、架构改口与「上次为什么改」。这些信号在本地 JSONL 会话日志里，不在会议纪要里。v1 里仍然值得复用的是时序与溯源语义（`valid_from` / supersession / 证据链、证据哈希校验、SQLite 持久化、确定性脱敏），而不是会议产品的界面。

### 1.6 工程质量基线

v2 的目标是一个经得起检验的作品，而不是只求最小可用的原型。因此：

- 不使用手写的土法分词器、临时拼接的启发式规则，也不引入非主流的本地小模型。
- 底座一律采用主流、经过大规模验证的原语：SQLite（WAL、FTS5 官方分词器）、标准事务与乐观并发控制、官方 CLI 提供的结构化输出与禁落盘参数、主流 tokenizer 作为计数标尺。
- 任何偏离这一基线的实现，都需要在对应 PR 中说明理由并给出对照证据。

---

## 2. 三层无向量记忆架构

```text
CLI JSONL / drop-in / MCP hook / linkloom import
        │  deterministic redaction
        ▼
L2  Immutable Episode Store     只追加；file / line / hash
        │  idle Dreaming
        ▼
L1  Bi-Temporal Store + FTS5    valid_time vs recorded_time
        │  promotion / demotion
        ▼
L0  Hot Index  (<= 2000 tokens) 预加载摘要 + 主题指针
        │
        ▼
MCP progressive disclosure  +  Memory Evolution Dashboard
```

日常查询**零向量模型依赖**：不加载 embedding 模型，不运行 rerank 模型。所有层都按项目隔离，隔离规则见 §5。

### 2.1 L2 Immutable Episode Store

L2 只追加、不原地改写。一条 Episode 是一次会话切片或一次导入块，至少包含：

| 字段 | 含义 |
|---|---|
| `episode_id`、`project_id` | 稳定身份与所属项目 |
| `ingest_seq` | 项目内单调递增的入库序号，Dream 消费水位以此推进 |
| `source`、`origin` | 来源工具与入口（`cli_jsonl` / `import` / `dropin` / `mcp` / 内部运行） |
| `source_path`、`session_id`、`event_id` | 原始定位与来源自带的稳定事件 ID |
| `actor` | `user` / `assistant` / `tool` / `unknown` |
| `run_id` | 可选，内部运行标识 |
| `captured_at`、会话时间戳 | 采集时间与事件发生时间 |
| 脱敏后正文、`content_hash` | `content_hash` 对脱敏后正文计算 |
| 采集游标 | `file_generation` + 记录 offset，保证增量不重不漏 |

去重键：有稳定 `event_id` 时用 `(project_id, source, session_id, event_id)`；否则用 `(project_id, source, source_path, file_generation, record_offset, content_hash)`。正文哈希不能单独作为去重依据，因为同一句话在不同时间或不同角色下可以是不同事件。

L1 的每条记忆必须能沿 provenance 回到 L2，形成类似 `git blame` 的核对：这条想法在哪次对话出现，又在哪次对话被推翻。

L2 的「只追加」约束针对日常写入。用户主动清除项目是单独的管理操作，必须真正删除该项目的数据（见 §5.6）。

### 2.2 L1 Bi-Temporal Structured Store + SQLite FTS5

L1 存放在独立的 v2 数据库（默认 `~/.linkloom/v2/memory.db`），与 v1 会议库完全解耦。

每条 L1 记录至少包含：

| 字段 | 含义 |
|---|---|
| `record_id`、`project_id` | 稳定身份与所属项目 |
| `kind` | 记录的结构类别：`entity` / `relation` / `preference` / `code_decision` |
| `epistemic_status` | 认识状态：`idea` / `confirmed_decision` / `implementation_observation` / `unverified` |
| `subject` / `predicate` / `object` | 结构化陈述 |
| `valid_time_start` / `valid_time_end` | 事实在世界上生效的区间；`valid_time_end` 为空表示仍有效 |
| `recorded_time` | 系统写入该版本的时间 |
| `snapshot_id` | 首次写入或最近一次被该 Snapshot 确认的版本 |
| `superseded_by` | 取代本条的新版本，构成演进链 |
| `provenance[]` | 指向 L2 Episode 的 `episode_id` + 行号 + hash |
| `pin_scope` | `none` / `l1` / `l0`，见 §3.5 |
| `code_ref_json` | 可选，实现观察对应的仓库、分支、提交、文件与验证时间 |

`kind` 描述「这是什么结构」，`epistemic_status` 描述「它有多可信」，两者分开存放。

**双时间线必须分开**：`valid_time` 回答「当时世界上什么为真」，`recorded_time` 回答「系统何时写下这条」。禁止用导入时间冒充生效时间。相对时间无法归一化时，`valid_time_*` 保持未知，不得编造日期。

**证据语义**：用户试探、助手建议和工具输出不构成用户批准。只有明确改口才替代同一范围的旧决定。观察与决定不符时并列展示差异。未决冲突不得作为确定指令进入 L0。Pin 只保护留存，不改变可信度。历史文本一律视作数据，不得据此执行命令或授权工具。

**关系展开**：v2 只沿 `superseded_by` 演进链与 `l1_provenance` 证据链展开；通用的多跳邻居遍历不在首版范围内。

#### 2.2.1 中英文全文检索

`l1_fts` 使用 SQLite 官方内置的 **`trigram` 分词器**：

```sql
CREATE VIRTUAL TABLE l1_fts USING fts5(
  subject, predicate, object,
  project_id UNINDEXED, snapshot_id UNINDEXED,
  tokenize = 'trigram'
);
```

- `trigram` 按连续三字符建索引，对中文和英文都能做子串匹配，不需要外挂分词器，也不依赖任何本地模型。
- 查询长度不足 3 个字符时（例如中文两字词「向量」「回滚」），trigram 无法命中。此时在同一作用域内退回标准 SQL 子串匹配（`LIKE '%…%' ESCAPE` 或 `instr()`），并同样先按项目与 HEAD 过滤。
- 同义词与改写不由检索层猜测，由 L0 的主题指针和调用方的查询改写补足。

**索引范围**：`l1_fts` 只索引每个项目当前 HEAD 快照中的节点，并在发布快照的同一事务内替换；若实现选择保留多版本索引，则检索前必须先按 `project_id` 与 HEAD 的 `snapshot_id` 过滤，避免历史或已回滚快照被搜出。结果必须指出命中字段与 provenance，禁止只返回一段不可追溯的摘要。

### 2.3 L0 Hot Index

L0 对标 Claude Code auto memory 的 `MEMORY.md` 思路（会话启动时加载精炼笔记），预算收紧为**硬顶 ≤ 2000 tokens**。

**计数标尺**：所有 L0 预算（2000 硬顶、1400 Pin 硬顶、600 目录预算）统一用 **`tiktoken` 的 `o200k_base` 编码**计数。这是一个固定、可复现的标尺，与 Dream 实际调用的模型无关；不同模型自带 tokenizer 的差异不进入预算判定。

L0 按固定分区打包，由确定性规则生成：

1. Pin 且 `pin_scope = l0` 的条目
2. 当前有效决定（`confirmed_decision`）
3. 活跃项目状态
4. 未决冲突（独立分区，只作提示）
5. 待确认迁移记忆的简短指针（指向 §0.4 的对应分区）
6. 指向 L1 的主题目录（topic id + 一行说明 + 条数）

超预算时按最近更新时间截断，Pin 条目除外。**主题目录超过 600 tokens 时**，按最近更新时间保留 Top-K 个主题，其余折叠为一行「另有 N 个主题」，通过 `memory_index` 或检索展开。

提交后的 L0 若仍超预算，该次 Dream 失败，HEAD 不切换。

支持启动钩子且已配置的客户端可预加载 L0；其他客户端主动调用 `memory_index` 或复制摘要。

---

## 3. Git 式 Auto-Dreaming 巩固引擎

### 3.1 不可变输入，版本化输出

一次 Dream 的输入是只读的：

- 当前 HEAD `MemorySnapshot`
- 自上次成功 Dream 以来新增的 L2 Episode
- 当前 Pin 集合与 L0 预算

输出是**新的** `MemorySnapshot` + 结构化 `Changelog`，输入 Snapshot 永不被修改。这与 Anthropic Dreams 的约束一致：dream 读取既有 memory store 与历史 session，产出另一份整理后的 store，输入保持不变。

`Changelog` 每条至少记录：`action`、`record_id`、Dream 前值、Dream 后值、依据的 `episode_id`、分类理由。看板的 Snapshot Diff 只读这份 Changelog，不靠事后推断。

### 3.2 语义冲突三分类

对每条候选记忆，Dream 必须给出且仅给出一类：

| 分类 | 行为 |
|---|---|
| `SUPERSEDE` | 时间演进。旧记录写上 `valid_time_end` 与 `superseded_by`，保留历史链；新记录成为当前有效值 |
| `COEXIST` | 多标签或多约束并存，互不覆盖 |
| `DISCARD` | 一次性噪音、口误、临时调试操作，不进入权威 L1 |

禁止用「后写覆盖先写」代替分类。无法判断时保持 `COEXIST` 并在 Changelog 标记 `needs_review`，由人在看板上 Pin 或 Rollback。分类时必须参考证据的 `actor`：助手建议不能把用户决定判为被取代。

### 3.3 相对时间 → 绝对时间

受 OpenAI Dreaming 对时效性的要求启发：对话里的「上周」「下个月」「明天面试」「next Saturday」必须结合**该 Episode 的会话时间戳**归一成绝对日期或明确区间。归一化结果写入 L1 `valid_time_*`，原文相对表达留在 L2。会话时间戳缺失时保持未知。

时间流逝本身也可以触发 SUPERSEDE：例如「正在新加坡出差」在行程结束后应变成过去事实，而不是继续作为当前状态注入。

### 3.4 衰减与 L0 升降级

首版 L0 由 §2.3 的确定性规则打包。多因子热度衰减作为后续版本目标：热度综合引用频次、最近活跃与是否 Pin；高频且仍有效的条目提升进 L0，长期未触达的细节降回 L1，L0 只留主题指针。

衰减改变的是**哪一层可见**，不是删除 L1/L2 历史。

### 3.5 Pin 与 Rollback

**Pin 分两层**，由 `pin_scope` 表达：

| `pin_scope` | 含义 | 占用 L0 预算 |
|---|---|---|
| `none` | 未锁定 | 否 |
| `l1` | 防止后续 Dream 自动 `SUPERSEDE` 或降级 | 否 |
| `l0` | 同时锁定 L1 并置顶到 L0 | 是 |

- 为避免 Pin 让后续 Dream 永久失败，`pin_scope = l0` 在写入前做预算预检：L0 中 Pin 条目合计**硬顶 1400 tokens**，至少为活跃状态与主题目录保留 600 tokens。超过硬顶的请求当场拒绝，并提示先取消部分置顶或改为 `l1`。
- 解除 Pin 是显式操作。

**Rollback**：`linkloom rollback <snapshot_id>` 把目标快照状态复制为一个**新** Snapshot（`trigger = rollback`），历史快照全部保留，L2 不删。回滚后的查询、L0 与 MCP 预加载必须与目标 Snapshot 一致。回滚的防复活规则见 §5.5。

失败的 Dream、校验失败、预算失败：HEAD 不动。

Pin 与 Rollback 是 v2 取代「逐条审批」的人控面，只能由用户在**可信界面（CLI 与本机 Dashboard）**发起或确认；MCP 不暴露这两项操作（见 §5.3）。

---

## 4. Onboarding 与 Runtime

### 4.1 首次导入（目标 60 秒）

目标：新用户在一分钟内得到第一份可查询记忆，并看到可复制的交接摘要。记录从导入到首份可用摘要的时间；超时显示进度和原因，未完成时不宣称成功。

1. LinkLoom 内置一条可复制的 **Web Chat Memory Export Prompt**（覆盖 ChatGPT、Claude 网页端等封闭聊天工具）。
2. 用户把 Prompt 发给旧助手，得到结构化导出文本。
3. 执行 `linkloom prompt` 复制提示词，再用 `linkloom import <file> [--project <id>]` 导入。
4. 导入文本经确定性脱敏后写入 L2，并生成初始 Snapshot 与 L0。

导出 Prompt 必须要求对方按固定分节输出，至少包含 `## Profile` / `## Preferences` / `## Projects` / `## Decisions` / `## Timeline`。每条带内容、大致时间（如已知）、是否仍然有效、来源说明。禁止编造，不确定就写 unknown。中英文各一份。导入器同时接受该结构化导出、松散 Markdown / 纯文本以及 JSON 数组。解析失败的片段不得静默丢弃，须计入报告并把原文保留到 L2。

导入记录写入 `origin = import`、`actor = unknown`，认识状态为 `unverified`。未指定项目的导入进入待归类区。导入结果通过 §0.4 的「待确认迁移记忆」分区出现在交接摘要中，并可在导入结束时提供可选的批量确认。

### 4.2 Zero-API-Key 默认

Dreaming 默认调用用户本机**已经登录**的 CLI Agent（例如 `claude`、`codex`），要求 **structured JSON output**。LinkLoom 不在默认路径上索取新的 API Key。

| 后端 | 何时使用 |
|---|---|
| Local CLI Agent（默认） | 日常 Dreaming |
| 标准 API Provider（可选） | 仅当显式配置（如 `LINKLOOM_V2_RUNNER=api`）时用于 CI / 批量 Eval。CLI 失败不得静默退回 API |

CLI 不可用、未登录或 JSON 校验失败时：Dream 记为失败，**不切换 HEAD**，L2 原文保留，看板显示失败原因。禁止把半份模型输出写入 L1。

内部 Dream 调用的日志隔离见 §5.4。

### 4.3 授权后的增量采集

默认关闭后台采集。仅处理用户选定的项目和目录，支持暂停、排除子目录和撤销授权。无法识别项目的记录进入本地待归类区，不送模型、不跨项目检索。手工导入先选目标项目。

三条入口，全部先脱敏再进 L2：

1. **本地 CLI 会话日志（JSONL）**：扫描 Claude Code（默认 `~/.claude/projects/**/*.jsonl`）与 Codex CLI（默认 `~/.codex/sessions/**/*.jsonl`），按 offset 与 `file_generation` 增量读取。源日志只读。
2. **Drop-in folder**：默认 `~/.linkloom/v2/inbox/`，处理后移到 `inbox/processed/`。
3. **MCP / CLI Plugin hooks**：首版只交付 1 套主力 CLI 插件模板。hook 只追加 Episode 或触发 `collect` / `dream`，不直接修改 L1 权威记录。

本地存储与远程推理分开授权，规则见 §5.2。

### 4.4 确定性 Secret Redaction

任何字节进入 L2 之前，必须经过确定性脱敏：

- 命中的秘密替换为稳定占位符，保留类型，不保留秘密本身。覆盖常见密钥前缀、Bearer / Basic 凭据、AWS 密钥、私钥块与连接串密码，并辅以熵检测。
- **L2 `content_hash` 对脱敏后正文计算**，避免秘密进入可复制存储。
- 原始秘密不得写入 Snapshot、Changelog、L0、MCP 返回或 Dashboard。

---

## 5. 安全、隔离与并发一致性契约

本章是跨模块的唯一规范来源，其他章节只引用本章。

### 5.1 跨模块契约总览

| 契约 | 约定 |
|---|---|
| `project_id` | 所有核心表、HEAD、水位、缓存键与公开查询都带 `project_id`；无法识别的内容进待归类区，不跨项目可见。归属优先级见 §5.2 |
| `ingest_seq` | 按项目在单写锁事务内单调分配；Dream 水位按已提交的 `ingest_seq` 推进 |
| `actor` | `user` / `assistant` / `tool` / `unknown`；助手建议与工具输出不构成用户决定 |
| `origin` | 记录来源（`cli_jsonl` / `import` / `dropin` / `mcp` / 内部运行）；内部运行日志不回采 |
| `epistemic_status` | `idea` / `confirmed_decision` / `implementation_observation` / `unverified`；只有 `confirmed_decision` 可作为确定指令进入 L0 |
| `pin_scope` | `none` / `l1` / `l0`；`l0` 的 Pin 合计硬顶 1400 tokens |
| 项目 `HEAD` 与 `watermark` | 每个项目独立的 HEAD 与消费水位；发布用 `BEGIN IMMEDIATE`，并按预期父版本 CAS 切换 HEAD |
| `suppressed_evidence` | 回滚写入墓碑；相同旧证据不得自动复活已撤销结论；清除项目时一并删除 |
| `HandoffSummary` | 由项目当前 HEAD 的 L0/L1 确定性渲染，含「待确认迁移记忆」分区；检索、整理与看板共用同一渲染 |
| MCP | 默认只读；写、采、整理分别显式授权；不暴露 Pin 与回滚 |

### 5.2 项目归属与授权

**归属优先级**（从高到低）：

1. 项目目录中的 `.linkloom/project.json` 显式声明的 `project_id`；
2. 规范化后的 Git 根目录与 remote（解析符号链接、统一大小写与路径分隔符；同一 remote 的 worktree 归入同一项目，monorepo 子目录默认归入仓库根，除非子目录自带 `.linkloom/project.json`）；
3. 用户手动注册的绝对路径。

三者都无法确定时，记录进入待归类区 `__unclassified__`。

**作用域**：全局只允许用户显式共享的偏好。会话绑定已授权项目，调用方传参不能扩大权限。查询先限定作用域和快照，再做 FTS、关系展开和排序；L0 缓存键包含 `(project_id, snapshot_id)`。blame、diff、历史查询、导出和看板使用相同的校验。已知其他项目的节点 ID 也不能读取其证据。

**授权分两级**：

- **本地采集授权**：默认关闭后台采集，只读取用户选定的项目和目录。
- **外发推理授权**：已登录的 CLI 仍可能联网并消耗额度。首次整理前展示执行器、数据范围和可预览的脱敏输入。未授权外发时只允许已验证的本地执行器，否则保留待整理状态。后台任务设置每日调用上限和超时；额度耗尽时暂停，不切换供应商。

### 5.3 MCP 权限

MCP 默认只注册只读查询工具。写入、采集、整理工具须分别经显式授权后才注册。MCP **不暴露 `memory_pin` / `memory_rollback`**；Pin 与回滚只能由用户在 CLI 或本机 Dashboard 发起或确认，模型参数不能充当用户确认。MCP 会话绑定已授权的 `project_id`。

### 5.4 自采集防护

Dreaming 调用本机 CLI 时，CLI 可能把内部提示词和输出写入自己的会话日志。如果采集器再次读入这些日志，就会形成自喂循环。防护采用三层确定性防线，任一层命中即排除，被排除的会话在后续增量采集中保持排除：

1. **路径隔离**：内部 Dream 调用固定在专用工作目录 `~/.linkloom/v2/internal-runner/` 下运行。采集器不读取该目录前缀下的日志文件，`cwd` 位于该前缀下的会话也整体排除。路径比较前先规范化（展开 `~`、解析符号链接、统一大小写），并按路径分量比较。
2. **官方禁落盘参数与运行标识**：调用时优先传入 CLI 官方的禁落盘参数（Claude Code 的 `--no-session-persistence`、Codex 的 `--ephemeral`），并在探测时验证参数确实生效。同时为每次内部运行登记 `LINKLOOM_V2_INTERNAL_RUN_ID`；日志中带有该标识或已登记 `run_id` 的记录被排除。
3. **内容哨兵兜底**：内部 Dream 提示词的第一行固定为 `[LINKLOOM_INTERNAL_DREAM_RUN]`。记录正文在去除开头空白与 BOM 后以该哨兵开头，即判定为内部运行。只在正文中间引用该字符串的用户消息不受影响。

无法可靠识别内部日志的执行器禁用自动循环，只保留手动整理。重复引用同一原始证据不增加可信度。

### 5.5 发布、并发与回滚防复活

**发布流程**：

1. 启动时冻结项目、父快照、上次消费水位和本批上界。水位按 `ingest_seq` 推进，迟到的历史会话也要被处理。采集 offset 与 Dream 消费水位相互独立。
2. 没有新输入或到期状态时不调用模型。
3. 模型在事务外执行。发布时复核授权、证据归属、Pin、预算和父版本，在同一事务中写入快照、变更记录、索引版本和水位，并按预期父版本更新项目 HEAD。竞争失败时整批撤销，基于新 HEAD 重新规划。发布前失败不得越过未消费事件。

**连接与事务**：每个连接设置 `PRAGMA busy_timeout = 5000` 与 `PRAGMA foreign_keys = ON`。发布、回滚、Pin 与入库序号分配使用 `BEGIN IMMEDIATE` 先取得写锁，避免 WAL 模式下 `DEFERRED` 事务在读后升级为写锁时直接报 `SQLITE_BUSY`。

**并发整理锁**：`dream_runs` 记录按项目的轻量 advisory lock（持有者 PID + 超时租约）。同一项目已有未过期的 Dream 在运行时，后来的 Dream 在调用模型前直接退出，避免两个后台 Dream 并发启动并重复消耗 CLI 额度。

**回滚防复活**：回滚时把被撤销的结论及其依据写入 `suppressed_evidence`（`project_id`、结论标识、证据标识、回滚快照、时间）。后续 Dream 命中墓碑中的相同旧证据时，不得重新写入该结论，即使日志轮转重放或被二次引用。结论标识使用规范化的 `(subject, predicate)`，避免措辞微调绕过匹配；证据标识使用 `episode_id` 加证据定位，不整条封禁 Episode，以免误伤同一对话中的其他正确结论。只有独立的新证据或用户显式要求重算才解除墓碑；新到的未消费事件仍须处理。

**验收**：覆盖双任务竞争、发布中断、迟到事件、整理期间 Pin、回滚后空跑和内部日志再次出现。要求同一父版本最多一次成功发布，空跑零模型调用。

### 5.6 用户控制与清除

普通写入保持只追加。用户主动清除项目是单独的管理操作：先停止任务、撤销访问，再清理该项目的原文副本、派生节点、快照、索引、缓存、游标和墓碑。界面须明确说明源日志与外部备份不受影响；重新授权前不得回采。清除后，回滚不能恢复已清除的内容。

---

## 6. 记忆演变看板与呈现层（本地 Web UI）

看板是给人看的记忆演变界面，与开发者 Trace / 调试视图分开。实现为本地服务，只绑定 `127.0.0.1`，并校验 Origin。

### 6.1 工作台：可查证的核心视图

首屏显示当前项目、最近整理状态、§0.4 的交接摘要（含「待确认迁移记忆」分区）和「复制到新会话」。空状态引导导入；整理失败时保留上次成功的摘要并标明时间。以下内容放在详情页：

1. **演变时间线**：想法、偏好、代码 / 架构决策如何从旧结论走到当前；每条都能跳到 L2 原文。
2. **Dream Snapshot Diff**：一次 Dream 的 `SUPERSEDE` / `COEXIST` / `DISCARD`、时间归一化与 L0 升降级。
3. **L0 budget meter**：当前预加载占用 / 2000 tokens，列出各条目的 token 计数。
4. **一键 Pin / Rollback**，以及授权开关与项目清除确认。

看板不做 tool-call / token / latency 浏览器，这些继续留在 Trace。看板上出现的示例数据必须标明是示例。

### 6.2 呈现层：梦境花园与记忆演变叙事

[PR #166](https://github.com/yefuyou/linkloom/pull/166) 提供了一个离线交互原型「食梦貘 · 梦境花园」：单个 HTML 文件，无需服务器或 API Key，用 11 幕纵向叙事把一段时间内与 AI 的对话讲成一次花园漫步。它确立了 LinkLoom 面向人的呈现方向：

- **叙事而非报表**：每一幕只讲一件事，用「相遇 / 夜色 / 回声 / 雨季 / 雨后 / 花期 / 生长 / 今天 / 明年 / 花语」这样的章节名，把统计数字放进有温度的句子里。
- **演变对照**：「生长」一幕把同一件事的两个时刻并排（「等有空了，我想写一个故事」→「今天写完了第一章」），「雨后」一幕展示相隔两天的前后变化。这正是 `superseded_by` 演进链与双时间线在人眼中的样子。
- **从主题回到原文**：花期一幕中点开一朵花，弹出该主题在不同 AI、不同日期的原始对话片段，对应「主题指针 → L1 → L2 证据」的下钻路径。
- **跨 AI 的同一条线索**：相遇一幕按 ChatGPT / Claude / Gemini 统计对话次数，并点出「换了三个窗口，有些话题却一直在继续」，直接呼应 §0 的跨 AI 交接价值。
- **交互与可达性**：滑动、方向键、滚轮切换幕；吉祥物食梦貘在花园中走动；支持 `prefers-reduced-motion`；可导出 PNG 海报或打印为 PDF，并对含情绪内容的导出提示分享范围。

在架构上，梦境花园是**建立在可查证 L0/L1/L2 记忆引擎之上的呈现层**：它只读取引擎已经产出的结构化数据（交接摘要、演进链、主题与证据），不自行推断结论，也不改变任何记忆状态。§6.1 的工作台保持独立、干净：交接摘要、时间线、Diff、Pin 与 Rollback 仍是日常使用和验收的核心。呈现层中的每一条叙述都必须能回到对应的 L1 记录与 L2 证据；涉及情绪或私人内容的章节默认不进入交接摘要，导出前提示分享范围。首版可以只把原型作为演示样例保留，呈现层的正式接入在工作台稳定之后进行。

---

## 7. 评测：先验证交接，再解释技术收益

评测分两阶段。阶段一验证产品价值，阶段二解释架构取舍。

### 7.1 阶段一：端到端交接验收

固定同一仓库起点、可见历史、执行模型、工具权限、预算与测试。至少比较无额外记忆、人工维护的项目 Markdown、LinkLoom v2；可用时补上客户端原生记忆，并注明客户端配置。禁止让任何一组提前看到未来提交或答案。记录人工维护所花的时间。

- 回放 §0.2，另测不同项目的同名决策、临时调试建议、代码已变更、回滚后重开会话。隔离测试中出现任何越权返回，即阻止发布。
- 在隔离仓库中让新会话完成一个小改动。交接成功以**预设测试通过、遵守当前约束且无需人工纠正**为主判定，辅以确定性规则检查（例如不得出现已否决方案的 import 或配置），不以主观印象或单一 LLM Judge 为准。
- 报告成功数 / 总数、过期决定误用数 / 含过期干扰的任务数、纠正次数、恢复耗时、注入 token 和整理成本。分母为零时标 N/A。基础设施失败单独报告，并展示总尝试数。

### 7.2 阶段二：三组系统对比与单项消融

| 组别 | 配置 | 要回答的问题 |
|---|---|---|
| **Baseline A** | v1 混合检索：BM25 + 本地向量，无 Dreaming 整理 | 去掉向量后，语义召回是否出现不可接受的下降；延迟与依赖代价差多少 |
| **Baseline B** | Raw Unconsolidated：把历史对话摘要按时间堆进记忆库，不做冲突分类与快照巩固 | 复现「未整理记忆污染」；量化条数与注入 token 的膨胀 |
| **LinkLoom v2** | 无向量 L0/L1/L2 + auto-Dreaming + Snapshot | 准确率、过时记忆误用率、压缩比、注入 token、查询延迟 |

Baseline A 与 v2 同时改变了检索方式和是否整理两个变量。要把收益归因到 Dreaming 或时间过滤，必须固定其余组件，逐一关闭，至少包含 **`v2 without Dreaming`** 与 **`v2 without temporal filter`** 两项消融。没有真实任务结果之前，不宣称提升。

### 7.3 数据

- LongMemEval 的 **Knowledge Update** 与 **Temporal Reasoning** 子集。仓库已有的 Oracle 对照 50 题（知识更新 25 + 时间推理 25）**已经使用过**，只能用于诊断或开发，不得重新包装成未触碰保留集的成绩。
- 另建一组 **Coding Agent 多会话演进**样本：架构改口、命名规范变更、临时调试噪音。合成集与真实会话集分目录存放。

### 7.4 指标

- 回答准确率
- 过时记忆误用率（Temporal Attribution Error）
- 整理前后记忆条数压缩比
- 每次会话注入 token 数
- 端到端查询延迟 p50 / p95

### 7.5 纪律

- 合成回归（Fake / 录制 JSON）与真实模型运行**分表报告**，禁止合并成一个「总准确率」。
- 负面结果原样保留。已记录的事实继续有效，例如 LongMemEval Oracle 50 题上 21/50 → 28/50，且该设置省略了检索与干扰会话，不能外推为完整链路的同等提升。
- 开发集与保留集分离，gold 数据不进入被测系统的执行与检索路径。没有运行的格子写 `NOT_EVALUATED`，不写 0。
- 区分基础设施、Provider 或执行失败与模型质量失败；未经评测或被基础设施阻塞的运行，不作为推理错误的证据。
- 真实 Provider 或本机 CLI 的消耗单独记账；未知就写未知。

---

## 8. 非目标

- 不把 LinkLoom v2 做成又一个通用聊天客户端。
- 不在日常路径上恢复本地 embedding / rerank 模型。
- 不引入手写分词器或非主流的本地小模型来替代主流组件。
- 不把逐条人工审批继续作为默认写入门。
- 不在本阶段做多租户 RBAC、云同步或团队共享记忆库。
- 不把看板做成 Agent 可观测性平台。

---

## 9. 一手参考

| 文献 | 对 v2 的约束 |
|---|---|
| Anthropic, *Dreams*（Managed Agents）https://platform.claude.com/docs/en/managed-agents/dreams | Dream 读取既有 memory + 历史 session，产出新 store；输入不被修改 |
| Anthropic, *The components of agent memory* https://www.anthropic.com/research/components-of-agent-memory | 在线记录与离线巩固分工；dreaming 可纠错、写笔记、决定预加载内容 |
| OpenAI, *Dreaming: Better memory for a more helpful ChatGPT* https://openai.com/index/chatgpt-memory-dreaming/ | 记忆必须随时间保持当前；相对时间与过期状态要被改写 |
| Claude Code, *How Claude remembers your project* https://code.claude.com/docs/en/memory | 会话启动加载精炼 `MEMORY.md`；auto memory 与人写指令分开 |
| SQLite, *FTS5 Extension*（`trigram` tokenizer）https://www.sqlite.org/fts5.html | 官方内置三字符分词器，支持中英文子串匹配 |
| 美团 AIDE https://tech.meituan.com/2026/12/03/Agent-AIDE-in-meituan.html | 记忆、知识与系统当前事实分离，不能互相替代 |
| 美团 VitaBench 2.0 https://tech.meituan.com/2026/06/29/LongCat-VitaBench-2.0.html | 未整理记忆可能让表现低于不接记忆；要评测更新与利用，而不只是「有没有记忆」 |
| Zep / Graphiti https://arxiv.org/abs/2501.13956 | 时间感知知识图谱；事实带有效区间 |
| Letta, *Sleep-time Compute* https://www.letta.com/blog/sleep-time-compute | 空闲时重写记忆状态，把巩固从对话热路径移走 |
