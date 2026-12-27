# LinkLoom v2 Parallel Implementation Roadmap

> **版本**：Roadmap v2.0 · 2026-12-27  
> **依据 Spec**：[`docs/specs/linkloom-v2-dreaming-spec.md`](linkloom-v2-dreaming-spec.md)  
> **代码核查快照**：`master` = `9de6c61a5af85f04f2c1839ad5083ae42f25a223`  
> **目标**：把 v2 拆成 9 个文件所有权互斥的小任务（`v2-01` … `v2-09`），让多个 AI coding bot 在 Wave 1（4 路并行）和 Wave 2（3 路并行）同时开工，合并冲突面尽量小。  
> **本文件不授权删代码。** 归档会议模块是后续独立清理，不在这 9 个任务里执行删除。

---

## 0. 怎么用这份 Roadmap

1. 先读 Spec，再认领一个 `v2-0x`。
2. 只改该任务「独占写入」列出的路径。需要读其他模块可以，禁止顺手改别人的文件。
3. 跨任务契约以本文第 3 节的共享类型为准。Wave 1 允许用内存 Fake 实现对方尚未落地的接口。
4. 每个任务自带离线单测。不跑收费 Provider。本机 CLI Dreaming 在单测里用 Fake runner。
5. 一个任务对应一个 Issue、一条实现分支、一个 PR。不要把两个 `v2-0x` 揉进同一个 PR。

共享禁区（所有任务都不得改，除非该任务被明确列为所有者）：

- `src/linkloom/indexing/`
- `src/linkloom/retrieval_v2/`
- `src/linkloom/rerank/`
- `src/linkloom/decision_memory/`
- `src/linkloom/tasks/`
- `src/linkloom/ui/static/product.html`、`product.js`、`tasks.html`
- `docs/specs/linkloom-v2-final-spec.md`

Baseline A 必须保持可 import、可跑旧检索测试。

---

## 1. 依赖 DAG

```text
Wave 1（4 路并行，无互依）
  v2-01 L2 Episode Store + Redaction
  v2-02 L1 Bi-Temporal Graph + FTS5
  v2-03 L0 Hot Index
  v2-04 Ingest Adapters + Export Prompt + import 库

Wave 2（3 路并行；各自只依赖 Wave 1 契约，不互相改文件）
  v2-05 Dreaming Engine          依赖 v2-01, v2-02, v2-03
  v2-06 Snapshot Pin/Rollback    依赖 v2-02, v2-03
  v2-07 MCP + CLI + Daemon       依赖 v2-01, v2-02, v2-03, v2-04

Wave 3（2 路；建议在 Wave 2 合并后做，也可先对 Fake HEAD 开发）
  v2-08 Memory Evolution Dashboard   依赖 v2-03, v2-06, v2-07
  v2-09 Three-Way Ablation Eval      依赖 v2-05, v2-06, v2-07
```

Wave 2 的并行前提：`v2-05` 只通过 `v2-06` 将在 Wave 1 之后提供的 Snapshot 写入接口提交结果；在 `v2-06` 合并前，`v2-05` 对 Fake SnapshotStore 单测。`v2-07` 的 Dream 触发同样先打到接口，不把 Dreaming 实现复制一份。

---

## 2. 任务一览

| ID | Wave | 名称 | 并行组 |
|---|---|---|---|
| `v2-01` | 1 | L2 Immutable Episode Store 与确定性脱敏 | A |
| `v2-02` | 1 | L1 双时间线图 + SQLite FTS5 | A |
| `v2-03` | 1 | L0 Hot Index 与 2000 token 预算 | A |
| `v2-04` | 1 | 采集适配器、Export Prompt、`import` 库 | A |
| `v2-05` | 2 | Auto-Dreaming 巩固引擎 | B |
| `v2-06` | 2 | MemorySnapshot / Changelog / Pin / Rollback | B |
| `v2-07` | 2 | MCP 记忆工具、CLI 接线、本地 Daemon | B |
| `v2-08` | 3 | Memory Evolution Dashboard | C |
| `v2-09` | 3 | 三路消融评测脚手架 | C |

---

## 3. 共享契约（先冻结，再并行）

实现时把下列类型放进各自所有者模块；其他任务只 import，不复制一份。

| 契约 | 所有者 | 最小字段 |
|---|---|---|
| `Episode` | `v2-01` | `episode_id`, `source_kind`, `source_path`, `session_id`, `captured_at`, `redacted_text`, `content_sha256`, `line_start`, `line_end`, `cursor` |
| `L1Record` | `v2-02` | `record_id`, `kind`, `subject`, `predicate`, `object`, `valid_time_start`, `valid_time_end`, `recorded_time`, `provenance`, `pin`, `heat` |
| `L0Index` | `v2-03` | `snapshot_id`, `token_count`, `budget=2000`, `entries[]`（profile / active / pointer） |
| `IngestBatch` | `v2-04` | `source_kind`, `episodes_ready_for_l2[]`（已脱敏） |
| `DreamProposal` | `v2-05` | `actions[]`：`SUPERSEDE` \| `COEXIST` \| `DISCARD` \| `NORMALIZE` \| `PROMOTE` \| `DEMOTE` |
| `MemorySnapshot` / `Changelog` | `v2-06` | `snapshot_id`, `parent_id`, `created_at`, `head`, `changes[]` |

数据库文件建议：`~/.linkloom/v2/memory.sqlite`（实现可配置）。不要写入现有会议库 `~/.linkloom/product.sqlite`。

---

## 4. Wave 1 任务详情

### `v2-01` L2 Immutable Episode Store 与确定性脱敏

**目标**：只追加的 L2 仓库；秘密进不了存储。

**独占写入**

- 新建 `src/linkloom/episodes/`（`__init__.py`, `models.py`, `store.py`, `redact.py`）
- 新建 `tests/unit/test_v2_episode_store.py`
- 新建 `tests/unit/test_v2_episode_redaction.py`

**只读复用**

- `src/linkloom/memory/redaction.py`
- `src/linkloom/observability/redaction.py`

**禁止写入**：`cli.py`、`mcp_server.py`、任何 `ui/`、L1/L0 模块。

**验收**

- [ ] 同一 `episode_id` 二次写入失败；更新只能追加新 Episode。
- [ ] `content_sha256` 对脱敏后正文计算；原文秘密不出现在 sqlite 与测试日志。
- [ ] 覆盖 `sk-`、GitHub token、`AKIA`、PEM private key、Bearer。
- [ ] 能按 `episode_id` 取回行号与 hash，供后续 blame。
- [ ] 不引入向量依赖。

---

### `v2-02` L1 双时间线图 + SQLite FTS5

**目标**：无向量的结构化记忆层，能按词项、实体、时间窗查询。

**独占写入**

- 新建 `src/linkloom/l1/`（`__init__.py`, `models.py`, `store.py`, `fts.py`, `query.py`）
- 新建 `tests/unit/test_v2_l1_store.py`
- 新建 `tests/unit/test_v2_l1_fts.py`

**只读复用（语义参考，不改这些文件）**

- `src/linkloom/decision_memory/models.py`
- `src/linkloom/temporal_graph/models.py`

**禁止写入**：`decision_memory/`、`temporal_graph/`、`indexing/`、`episodes/`。

**验收**

- [ ] `master` 目前没有 FTS5 用法；本任务新建 FTS5 虚拟表，测试证明查询走 FTS5 而不是全表扫描碰运气。
- [ ] `valid_time_*` 与 `recorded_time` 分列；用导入时间填 `valid_time` 的测试必须失败。
- [ ] `kind` 覆盖 `entity` / `relation` / `preference` / `code_decision`。
- [ ] 查询结果带 `provenance`（`episode_id` + hash）；本任务可用固定假 Episode id，不依赖 `v2-01` 合并。
- [ ] `AS_OF(t)` 不返回 `valid_time_start > t` 或已结束的记录。
- [ ] 零 embedding / 零 rerank import。

---

### `v2-03` L0 Hot Index 与 2000 token 预算

**目标**：会话预加载的热索引，硬顶 2000 tokens。

**独占写入**

- 新建 `src/linkloom/l0/`（`__init__.py`, `models.py`, `budget.py`, `render.py`）
- 新建 `tests/unit/test_v2_l0_budget.py`

**禁止写入**：L1/L2 存储实现、CLI、UI。

**验收**

- [ ] 渲染结果含画像、活跃项目、L1 主题指针三类。
- [ ] `token_count > 2000` 时 `commit` 失败，不截断后假装成功。
- [ ] Pin 条目优先保留；Pin 本身导致超预算时失败，并给出超预算条目列表。
- [ ] token 估计函数固定且单测锁定，避免各任务各算各的。
- [ ] 输出是稳定 Markdown 或等价纯文本，可供 MCP 预加载。

---

### `v2-04` 采集适配器、Export Prompt、`import` 库

**目标**：把外部文本变成「待写入 L2 的已脱敏批次」。本任务不改 `cli.py`。

**独占写入**

- 新建 `src/linkloom/ingest/`（`__init__.py`, `export_prompt.py`, `import_export.py`, `jsonl.py`, `dropin.py`, `schema.py`）
- 新建 `src/linkloom/ingest/prompts/memory_export_v1.txt`（Spec §2.1 的 Prompt 正文）
- 新建 `tests/unit/test_v2_ingest_import.py`
- 新建 `tests/unit/test_v2_ingest_jsonl.py`
- 新建 `tests/fixtures/v2_ingest/`（合成 JSONL 与导出 JSON，不含真实秘密）

**只读复用**

- `v2-01` 的脱敏函数；合并前复制调用约定，合并后改为 import `linkloom.episodes.redact`

**禁止写入**：`src/linkloom/cli.py`、`mcp_server.py`、真实用户主目录下的 CLI 日志。测试只用 fixture 路径。

**验收**

- [ ] Export Prompt 可原样复制；导入器只接受 `schema = linkloom.memory_export.v1`。
- [ ] 缺字段、错误 schema、非 JSON 导出失败，不写 L2。
- [ ] JSONL 增量：同一 cursor 重跑不产生重复 Episode 候选。
- [ ] Drop-in 只处理约定后缀（`.json` / `.md` / `.txt`），忽略临时文件。
- [ ] 适配器输出必须已经过脱敏；单测放入假 `sk-` 密钥，断言输出无原文。

---

## 5. Wave 2 任务详情

### `v2-05` Auto-Dreaming 巩固引擎

**目标**：空闲时把新 Episode 巩固成 `DreamProposal`。默认后端是本机 CLI；单测用 Fake。

**独占写入**

- 新建 `src/linkloom/dreaming/`（`__init__.py`, `engine.py`, `classify.py`, `temporal.py`, `decay.py`, `cli_runner.py`, `schema.py`）
- 新建 `tests/unit/test_v2_dreaming_classify.py`
- 新建 `tests/unit/test_v2_dreaming_temporal.py`
- 新建 `tests/unit/test_v2_dreaming_decay.py`
- 新建 `tests/fixtures/v2_dreaming/`

**只读复用**

- `src/linkloom/agents/model_adapter.py`、`src/linkloom/agents/providers/`（仅可选 API 后端）
- Wave 1 的 L0/L1/L2 读取接口

**禁止写入**：`v2-06` 的 Snapshot 存储实现、`cli.py`、`mcp_server.py`、Dashboard。

**验收**

- [ ] 输入 Snapshot 只读；引擎不得 `UPDATE` 旧 Snapshot 行。
- [ ] 每条候选只能是 `SUPERSEDE` / `COEXIST` / `DISCARD` 之一；非法标签使整次 Dream 失败。
- [ ] 「上周」「明天」等相对时间结合 Episode `captured_at` 归一；缺时间戳则保持未知。
- [ ] 热度衰减能提出 `PROMOTE` / `DEMOTE`，且提出后的 L0 仍须 ≤ 2000 tokens，否则失败。
- [ ] CLI runner 要求 structured JSON；校验失败不产出可提交 Proposal。
- [ ] 默认路径不读取 `GEMINI_API_KEY` / `DEEPSEEK_API_KEY`。
- [ ] Fake runner 覆盖：改口 SUPERSEDE、并存偏好 COEXIST、临时文件 DISCARD。

---

### `v2-06` MemorySnapshot / Changelog / Pin / Rollback

**目标**：Git 式版本治理。这是取代逐条审批的存储事务。

**独占写入**

- 新建 `src/linkloom/snapshot/`（`__init__.py`, `models.py`, `store.py`, `changelog.py`, `pin.py`, `rollback.py`）
- 新建 `tests/unit/test_v2_snapshot_store.py`
- 新建 `tests/unit/test_v2_snapshot_rollback.py`
- 新建 `tests/unit/test_v2_snapshot_pin.py`

**禁止写入**：`dreaming/`、`cli.py`、Dashboard、会议库 schema。

**验收**

- [ ] 每次成功提交产生新 `snapshot_id`，`parent_id` 指向旧 HEAD；旧 Snapshot 字节级不变。
- [ ] Changelog 能还原 Dashboard Diff 所需的前值/后值/action/`episode_id`。
- [ ] `rollback(snapshot_id)` 在一个事务里切换 HEAD、L0 投影与 Pin 视图；失败则全部保持原 HEAD。
- [ ] Pin 住的 `record_id` 在后续提交中不能被 SUPERSEDE / DISCARD。
- [ ] 对不存在的 Snapshot rollback 失败，HEAD 不变。
- [ ] L2 Episode 在 rollback 后仍在。

---

### `v2-07` MCP 记忆工具、CLI 接线、本地 Daemon

**目标**：把 Wave 1 能力接到进程入口。这是唯一允许改 `cli.py` 与 `mcp_server.py` 的任务。

**独占写入**

- `src/linkloom/cli.py`（只追加 v2 子命令，不改旧命令语义）
- `src/linkloom/mcp_server.py`（保留现有四只读工具，新增记忆工具）
- 新建 `src/linkloom/daemon/`（`__init__.py`, `loop.py`, `config.py`）
- 新建 `tests/unit/test_v2_cli_memory.py`
- 新建 `tests/unit/test_v2_mcp_memory_tools.py`
- 新建 `tests/unit/test_v2_daemon_ingest.py`

**目标 CLI（名称以实现为准，语义必须有）**

- `linkloom import`
- `linkloom memory-v2 status|search|pin|rollback|dream`
- `linkloom daemon`

旧命令 `scan` / `ask` / `connect` / `run` / `trace` / `agent` / `memory` / `eval` 保持可运行。

**目标 MCP 工具（渐进披露）**

- `memory_l0`：返回当前 L0
- `memory_search`：L1 FTS5 / 实体 / 时间窗
- `memory_episode`：按 provenance 下钻 L2
- `memory_pin` / `memory_rollback`：写操作，需明确参数

现有 `ask` / `list_decisions` / `get_decision_history` / `list_tasks` 暂留，避免无迁移说明地拆掉 `master` 的 Claude 接入。

**禁止写入**：`dreaming/` 算法、`snapshot/` 存储、Dashboard 静态页、`indexing/`。

**验收**

- [ ] `python -m linkloom --help` 能看到新子命令；旧子命令 help 仍在。
- [ ] MCP 新工具默认不把 L2 全文塞进 L0 预加载。
- [ ] Daemon 一轮：扫 JSONL → 脱敏 → L2 →（可配置）触发 Dream 接口。
- [ ] Dream 接口在 `v2-05`/`v2-06` 未合并时允许 Fake；合并后接到真实现，本任务不复制分类逻辑。
- [ ] 无 API Key 时可完成 import + L2 写入 + L0 读取。
- [ ] 单测不访问真实 `~/.claude` 或 `~/.codex`。

---

## 6. Wave 3 任务详情

### `v2-08` Memory Evolution Dashboard

**目标**：本地 Web UI，给人看想法与决策如何演变。

**独占写入**

- 新建 `src/linkloom/dashboard/`（`__init__.py`, `__main__.py`, `server.py`, `api.py`）
- 新建 `src/linkloom/dashboard/static/`（`index.html`, `app.js`, `app.css`）
- 新建 `tests/unit/test_v2_dashboard_api.py`
- 新建 `tests/ui/test_v2_dashboard_smoke.py`（或等价的静态/API 冒烟）

**禁止写入**

- `src/linkloom/ui/static/product.html`、`product.js`、`tasks.html`、`product-task-review.js`
- `src/linkloom/ui/server.py`（会议产品服务器保持原样）

启动方式：`python -m linkloom.dashboard`，与 `python -m linkloom.ui` 分开。

**验收**

- [ ] 时间线能展示 SUPERSEDE 链，并打开对应 L2 片段。
- [ ] Snapshot Diff 只渲染 Changelog，不现场重算 Dream。
- [ ] L0 meter 显示 `token_count / 2000`。
- [ ] Pin / Rollback 走与 CLI 相同的 snapshot API。
- [ ] 页面文案表明这是记忆演变看板，不是 Trace 浏览器。
- [ ] 不把会议审核队列搬过来。

---

### `v2-09` 三路消融评测脚手架

**目标**：让 Baseline A / Baseline B / LinkLoom v2 能在同一套题上出分表。本任务写脚手架与合成回归，不宣称真实模型成绩。

**独占写入**

- 新建 `benchmarks/v2_ablation/`（`README.md`, `cases_synthetic.jsonl`, `run_ablation.py`, `report_schema.json`）
- 新建 `tests/unit/test_v2_ablation_scaffold.py`
- 新建 `docs/evaluation/v2_ablation_protocol.md`

**只读复用**

- Baseline A：`src/linkloom/indexing/`、`src/linkloom/retrieval_v2/`
- LongMemEval 既有记录：`benchmarks/memoryagentbench/longmemeval-oracle.md`、`benchmarks/memoryagentbench/adapter.py`
- `src/linkloom/evaluation/result_adapter.py`

**禁止写入**：冻结 Gold、`docs/evaluation/public_memory_benchmark_clean/` 旧账本、Baseline A 实现文件。

**验收**

- [ ] 三组配置在协议里写死，报告字段含 `system_id` ∈ {`baseline_a_hybrid_rag`, `baseline_b_raw`, `linkloom_v2`}。
- [ ] 合成跑与真实模型跑分文件；缺真实跑时该表为 `NOT_EVALUATED`。
- [ ] 指标至少包括准确率、过时记忆误用率、压缩比、注入 token、p50/p95。
- [ ] 明确标注 `longmemeval-oracle.md` 的 50 题已使用，只能诊断。
- [ ] 合成 Coding Agent 多会话包含：架构改口、命名规范变更、临时调试噪音。
- [ ] 脚手架默认不调用付费 API；真实跑需显式 flag。
- [ ] 负面或持平结果按原样写入 schema，不允许只保留最好的一组。

---

## 7. 合并顺序与冲突规则

1. Wave 1 四个 PR 可同时开、同时合。它们不共享新目录。
2. Wave 2 在 Wave 1 合并后 rebase。`v2-07` 若与尚未合并的 `v2-05`/`v2-06` 对接，只依赖第 3 节契约。
3. `v2-08` 等 `v2-06`、`v2-07` 的 API 稳定后再合。
4. `v2-09` 可与 `v2-08` 并行，但真实对照要等 v2 读写路径能跑。
5. 若两个 bot 都需要改同一文件：停下来改 Roadmap 所有权，禁止「先改了再解释」。
6. 会议模块删除、README 产品转向、`SPEC.md` 使命改写，全部放在 9 个任务完成之后的单独清理 PR。

---

## 8. Issue 标题建议

开 Issue 时直接用这些标题，便于并行认领：

1. `v2-01 L2 Episode Store and deterministic secret redaction`
2. `v2-02 L1 bi-temporal graph and SQLite FTS5`
3. `v2-03 L0 hot index with 2000-token budget`
4. `v2-04 Ingest adapters, memory export prompt, and import library`
5. `v2-05 Auto-Dreaming consolidation engine`
6. `v2-06 MemorySnapshot changelog, pin, and rollback`
7. `v2-07 MCP memory tools, CLI wiring, and local daemon`
8. `v2-08 Memory Evolution Dashboard`
9. `v2-09 Three-way ablation evaluation scaffold`

每个 Issue 正文应粘贴本文件对应小节的独占路径与验收清单，并链回 Spec。

---

## 9. 完成定义

Roadmap 完成，当且仅当：

- `v2-01` … `v2-09` 均已合并；
- 无 API Key 能走通：import → L2 → Dream（Fake 或本机 CLI）→ L0 → MCP 渐进披露 → Dashboard Pin/Rollback；
- Baseline A 旧检索测试仍绿；
- `v2-09` 合成三路报告可复现；真实模型表要么有数，要么明确 `NOT_EVALUATED`。
