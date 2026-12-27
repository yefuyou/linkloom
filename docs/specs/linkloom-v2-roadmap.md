# LinkLoom v2 Parallel Implementation Roadmap

> **版本**：Roadmap v2.3 · 2026-12-28（对齐 Dreaming Spec v2.3 旗舰 RFC）  
> **依据 Spec**：[`docs/specs/linkloom-v2-dreaming-spec.md`](linkloom-v2-dreaming-spec.md)。产品行为、安全边界与跨模块契约以 Spec 为准；任务编号、Wave 与文件所有权以本文和对应 Issue 为准。  
> **跟踪 Issue**：[#163](https://github.com/yefuyou/linkloom/issues/163)  
> **代码核查快照**：`master` = `9de6c61a5af85f04f2c1839ad5083ae42f25a223`  
> **口径**：本文与 GitHub Issues `#153`–`#163` **一一对应**。`v2-0x` 编号、Wave、依赖、包路径以对应 Issue 正文为准。若本文与 Issue 正文冲突，以 Issue 正文为准，并先改文档再开工。  
> **文档 PR 不改代码、不删模块。** 会议待办 / 审批 UI / Glossary 的归档由 [#153](https://github.com/yefuyou/linkloom/issues/153) 执行，移动到 `legacy/`，不是本文件直接授权删除。

---

## 0. 怎么用这份 Roadmap

1. 先读 Spec，再打开对应 GitHub Issue。认领单位是 **Issue 编号**，不是旧草稿里的同名 `v2-0x`。
2. 只改该 Issue「改动边界」列出的路径。需要读其他模块可以，禁止顺手改别人的文件。
3. 共享入口 `src/linkloom/v2/cli.py`、`src/linkloom/v2/__init__.py`、`pyproject.toml` 只由 [#153](https://github.com/yefuyou/linkloom/issues/153) 预留注册点。其他 Issue 通过注册接入，不改这些文件。
4. 每个任务自带离线确定性单测。不跑真实模型或真实 `claude` / `codex`。Dreaming 单测使用 fake `DreamRunner`。
5. 一个 Issue 对应一条实现分支、一个 PR。PR 用 `Closes #N` 关联，并贴出实际测试命令与结果。
6. 基线从 `master` 拉出，建议开发分支名 `feat/v2-dreaming`。不要基于未合并的 `feat/multi-agent`（PR #127）。

共享禁区（除非该 Issue 被明确列为所有者）：

- `src/linkloom/indexing/`
- `src/linkloom/retrieval_v2/`
- `src/linkloom/rerank/`
- `src/linkloom/decision_memory/`
- `src/linkloom/v2/schema.py`、`src/linkloom/v2/store.py`（仅 [#153](https://github.com/yefuyou/linkloom/issues/153) 可写）
- `src/linkloom/v2/cli.py`、`src/linkloom/v2/__init__.py`（仅 [#153](https://github.com/yefuyou/linkloom/issues/153) 可写）

Baseline A 必须保持可 import、可跑旧检索测试。`indexing/` 与 `retrieval_v2/` 不得被移动或修改。

---

## 1. Issue 对照表

| Issue | ID | Wave | 标题 | 前置 |
|---|---|---|---|---|
| [#163](https://github.com/yefuyou/linkloom/issues/163) | Roadmap | — | `[v2 Roadmap] LinkLoom v2：无感 Dreaming 记忆引擎与记忆演变看板` | — |
| [#153](https://github.com/yefuyou/linkloom/issues/153) | `v2-01` | 0 | 底座瘦身与 L0/L1/L2 双时间线快照 SQLite Schema | 无 |
| [#154](https://github.com/yefuyou/linkloom/issues/154) | `v2-02` | 1 | 零 API Key 的本机 CLI 推理后端与 Secret 脱敏中间件 | `#153` |
| [#155](https://github.com/yefuyou/linkloom/issues/155) | `v2-03` | 1 | 60 秒冷启动：内置网页 Chat 记忆导出提示词与 `linkloom import` | `#153` |
| [#156](https://github.com/yefuyou/linkloom/issues/156) | `v2-04` | 1 | 本地 CLI 会话日志静默采集器（Claude Code / Codex JSONL + 丢入目录） | `#153`；脱敏接口对接 `#154` |
| [#157](https://github.com/yefuyou/linkloom/issues/157) | `v2-05` | 1 | 无向量 L0/L1/L2 渐进披露检索引擎与 Provenance Blame | `#153` |
| [#158](https://github.com/yefuyou/linkloom/issues/158) | `v2-06` | 2 | Git 式离线自动 Dreaming 巩固引擎（冲突三分类、时间归一化、衰减与回滚/锁定） | `#153`、`#154` |
| [#159](https://github.com/yefuyou/linkloom/issues/159) | `v2-07` | 2 | 可读写 MCP Server 与本地 CLI 插件/Hook 打包 | `#156`、`#157`、`#158` |
| [#160](https://github.com/yefuyou/linkloom/issues/160) | `v2-08` | 2 | 记忆演变看板（本地 Web UI：想法/代码时间线、Dream Diff、L0 预算、一键 Pin/Rollback） | `#157`、`#158` |
| [#161](https://github.com/yefuyou/linkloom/issues/161) | `v2-09` | 3 | 三组消融对照评测套件（旧版混合 RAG vs 无 Dreaming 直存 vs v2 无向量 Dreaming） | `#157`、`#158` |

---

## 2. 依赖 DAG

```text
Wave 0（先单独完成并合并）
  #153  [v2-01]  底座瘦身 + src/linkloom/v2/ Schema / store / CLI 注册表

Wave 1（#153 合并后 4 路并行）
  #154  [v2-02]  CLI DreamRunner + Secret 脱敏
  #155  [v2-03]  导出提示词 + linkloom import
  #156  [v2-04]  JSONL / drop-in 采集器     （脱敏按 #154 签名对接）
  #157  [v2-05]  L0/L1/L2 检索 + blame

Wave 2
  #158  [v2-06]  Dreaming 引擎 + pin/rollback     依赖 #153 #154
  #159  [v2-07]  可读写 MCP + Plugin/Hook         依赖 #156 #157 #158
  #160  [v2-08]  记忆演变看板                     依赖 #157 #158

Wave 3
  #161  [v2-09]  三组消融评测                     依赖 #157 #158
```

```text
#153 (Wave 0)
 ├─ #154 ─┬─ #156 ──┐
 │        └─ #158 ──┼─ #159
 ├─ #155            │
 └─ #157 ─────┬─────┘
              ├─ #160
              └─ #161 (also needs #158)
```

并行说明（与 [#163](https://github.com/yefuyou/linkloom/issues/163) 一致）：

- `#159` 依赖同在 Wave 2 的 `#158`。建议 `#158` 合并后再启动 `#159`；也可以先按 `#158` 约定接口开发，合并后接线。
- `#160` 同样依赖 `#158`。`#158` 未合并前，看板只对约定的 `pin` / `rollback` / Changelog 接口开发。
- `#156` 在 `#154` 未合并时，按 `redact_secrets(text) -> RedactionResult` 做薄适配，并在 PR 注明。

---

## 3. 包根与共享契约

v2 代码根目录是 **`src/linkloom/v2/`**。不要新建 `src/linkloom/episodes/`、`src/linkloom/l1/`、`src/linkloom/dreaming/`、`src/linkloom/dashboard/` 这类平行包。

| 路径 | 所有者 |
|---|---|
| `src/linkloom/v2/__init__.py`、`schema.py`、`store.py`、`models.py`、`cli.py` | `#153` `[v2-01]` |
| `src/linkloom/v2/inference/`、`src/linkloom/v2/security/` | `#154` `[v2-02]` |
| `src/linkloom/v2/coldstart/` | `#155` `[v2-03]` |
| `src/linkloom/v2/collect/` | `#156` `[v2-04]` |
| `src/linkloom/v2/retrieval/` | `#157` `[v2-05]` |
| `src/linkloom/v2/dreaming/` | `#158` `[v2-06]` |
| `src/linkloom/v2/mcp/`、`src/linkloom/v2/plugins/`、`plugins/` | `#159` `[v2-07]` |
| `src/linkloom/v2/dashboard/` | `#160` `[v2-08]` |
| `src/linkloom/v2/eval/`、`benchmarks/v2_dreaming_ablation/` | `#161` `[v2-09]` |

数据库：单个本地 SQLite 文件，默认 `~/.linkloom/v2/memory.db`，可用环境变量 `LINKLOOM_V2_DB` 覆盖，启用 WAL。不要写入现有会议库 `~/.linkloom/product.sqlite`。

`#153` 必须暴露、后续 Issue 只调用的存储接口：

```python
# src/linkloom/v2/store.py
def connect(db_path: str | None = None) -> sqlite3.Connection: ...
def init_db(conn) -> None: ...
def append_episode(conn, episode: Episode) -> str: ...
def get_head_snapshot(conn) -> Snapshot | None: ...
def create_snapshot(conn, parent_id, trigger, nodes, edges, l0_entries, changelog) -> str: ...
```

`src/linkloom/v2/cli.py` 暴露 `register_command(name, handler)` 或等价注册机制。

---

## 4. Wave 0 · `#153` `[v2-01]`

**Issue**：https://github.com/yefuyou/linkloom/issues/153  
**标题**：`[v2-01] 底座瘦身与 L0/L1/L2 双时间线快照 SQLite Schema`

**目标**

1. 把会议待办、强人工审批 UI、Glossary 等枝蔓归档到 `legacy/`。
2. 建立 `src/linkloom/v2/` 包骨架。
3. 定义 L2 Episodes / L1 BiTemporalNodes & Edges + FTS5 / L0 HotIndex / 不可变 MemorySnapshot + Changelog 的 SQLite Schema 与迁移。
4. 提供确定性离线单测。

**可以新建 / 修改**

- `src/linkloom/v2/__init__.py`
- `src/linkloom/v2/schema.py`
- `src/linkloom/v2/store.py`
- `src/linkloom/v2/models.py`
- `src/linkloom/v2/cli.py`
- `legacy/` 及被归档模块的移动
- `tests/v2/test_schema.py`、`tests/v2/conftest.py`
- `docs/v2/architecture.md`

**归档规则（移动而非删除）**

- 归档：会议待办抽取（`src/linkloom/semantic_ingestion/meeting_tasks_v2.py`、`meeting_tasks_v3.py`、`src/linkloom/tasks/` 中会议相关）、强人工审批 UI（`src/linkloom/ui/meeting_task_review.py`、`src/linkloom/ui/task_review.py` 等）、Glossary 相关代码（含 `src/linkloom/memory/tier2.py` 的 Glossary 路径、`src/linkloom/ui/feedback_memory.py`）。
- **必须原样保留**：`src/linkloom/indexing/`、`src/linkloom/retrieval_v2/`。
- **保留复用**：`src/linkloom/decision_memory/`、`src/linkloom/runtime/checkpoint.py`、`src/linkloom/memory/redaction.py`、`src/linkloom/observability/redaction.py`、`src/linkloom/mcp_server.py`、`benchmarks/memoryagentbench/`。
- 归档后若旧测试 import 失败：把对应旧测试移到 `legacy/tests/`。`pyproject.toml` 保持 `testpaths = ["tests"]`。不得为了让 CI 变绿而删除或跳过仍在主线的测试。
- 归档前先跑现有离线测试记录基线，归档后再跑，PR 贴出前后结果。

**不要碰**

- `src/linkloom/mcp_server.py`（留给 `#159`）
- Dreaming、采集器、导入、检索查询、看板、评测代码

**Schema 要点**

- L2 `l2_episodes`：append-only；`source` ∈ `claude_code` / `codex` / `grok_build` / `import` / `dropin` / `mcp`；`(source, session_id, content_hash)` 幂等。
- L1 `l1_nodes` / `l1_edges` / `l1_provenance` / `l1_fts`：`valid_from` / `valid_to` = valid_time；`recorded_at` = recorded_time。
- L0 `l0_hot_index`：`L0_TOKEN_BUDGET = 2000`。
- `memory_snapshots`、`memory_changelog`、`dream_runs`：新状态 = 新 snapshot；回滚 = 切换 head 并追加 `ROLLBACK`，不删历史。

**验收**

- [ ] `legacy/` 含被归档代码，并有 `legacy/README.md`。
- [ ] `indexing/` 与 `retrieval_v2/` 未被移动或修改。
- [ ] `init_db` 幂等。
- [ ] L2 UPDATE / DELETE 被拒绝；重复 episode 幂等。
- [ ] `create_snapshot` 失败时整体回滚，head 不变。
- [ ] FTS5 可对中英文关键词检索。
- [ ] 可分别按 valid_time 与 recorded_time 过滤。
- [ ] `pytest tests/v2/test_schema.py` 全绿；现有离线测试在归档后仍全绿，或仅归档对应旧测试并在 PR 说明。

---

## 5. Wave 1 · 四路并行

四个 Issue 都以前置 `#153` 合并为开工条件，彼此不改对方目录。

### `#154` `[v2-02]` 零 API Key 的本机 CLI 推理后端与 Secret 脱敏中间件

**Issue**：https://github.com/yefuyou/linkloom/issues/154

**可以新建**

- `src/linkloom/v2/inference/__init__.py`
- `src/linkloom/v2/inference/base.py`（`DreamRunner`）
- `src/linkloom/v2/inference/cli_runner.py`
- `src/linkloom/v2/inference/api_runner.py`（默认不启用）
- `src/linkloom/v2/inference/fake_runner.py`
- `src/linkloom/v2/security/__init__.py`、`src/linkloom/v2/security/redaction.py`
- `tests/v2/test_cli_runner.py`、`tests/v2/test_redaction.py`、`tests/v2/fixtures/fake_cli/*`

**不要碰**：`schema.py`、`store.py`、`src/linkloom/v2/cli.py`；旧 `memory/redaction.py`、`observability/redaction.py` 只读复用规则，不修改。

**接口**

```python
class DreamRunner(Protocol):
    name: str
    def available(self) -> bool: ...
    def run(self, prompt: str, *, json_schema: dict | None = None, timeout_s: float = 300) -> RunResult: ...
```

- 默认探测本机 `claude` / `codex`，要求结构化 JSON。
- CLI 失败不得静默退回 API。API 仅在显式配置（如 `LINKLOOM_V2_RUNNER=api`）时启用。
- `redact_secrets(text) -> RedactionResult(text, findings)`：确定性、稳定占位符、含熵检测与反例。

**验收**：fake CLI 覆盖成功 / 非法 JSON / 超时 / 非零退出 / 未登录；未显式配置时 CLI 失败不调用 API；`pytest tests/v2/test_cli_runner.py tests/v2/test_redaction.py` 全绿。

---

### `#155` `[v2-03]` 60 秒冷启动：内置网页 Chat 记忆导出提示词与 `linkloom import`

**Issue**：https://github.com/yefuyou/linkloom/issues/155

**可以新建**

- `src/linkloom/v2/coldstart/__init__.py`
- `src/linkloom/v2/coldstart/export_prompt.md`（或 `.txt`）
- `src/linkloom/v2/coldstart/parser.py`
- `src/linkloom/v2/coldstart/import_cmd.py`（注册 `linkloom prompt` 与 `linkloom import`）
- `tests/v2/test_coldstart_import.py`、`tests/v2/fixtures/coldstart/*`
- `docs/v2/coldstart.md`

**不要碰**：`schema.py` / `store.py`（只调用）；`src/linkloom/v2/cli.py`（只注册）。

**命令**

- `linkloom prompt [--lang zh|en]`
- `linkloom import <file|-> [--source chatgpt|claude|other] [--dry-run]`

导出提示词要求旧助手按 `## Profile` / `## Preferences` / `## Projects` / `## Decisions` / `## Timeline` 输出，中英文各一份。导入写入 L2（`source=import`），生成 `trigger=import` 的初始 Snapshot 与不超过 2000 tokens 的 L0。解析失败片段不得静默丢弃。同一文件重复导入幂等。脱敏优先调用 `#154` 的 `redact_secrets`。

**验收**：`pytest tests/v2/test_coldstart_import.py` 全绿；`--dry-run` 不写库。

---

### `#156` `[v2-04]` 本地 CLI 会话日志静默采集器

**Issue**：https://github.com/yefuyou/linkloom/issues/156

**可以新建**

- `src/linkloom/v2/collect/__init__.py`
- `src/linkloom/v2/collect/offsets.py`
- `src/linkloom/v2/collect/claude_code.py`
- `src/linkloom/v2/collect/codex.py`
- `src/linkloom/v2/collect/dropin.py`
- `src/linkloom/v2/collect/collector.py`（`collect_once()`）
- `src/linkloom/v2/collect/command.py`（注册 `linkloom collect`）
- `tests/v2/test_collect.py`、`tests/v2/fixtures/collect/**`
- `docs/v2/collect.md`

**不要碰**：`schema.py` / `store.py`、`src/linkloom/v2/cli.py`；本机 CLI 日志原文件只读。Hook / 插件模板属于 `#159`。

**默认扫描位置（可配置，测试只用 fixture）**

- Claude Code：`~/.claude/projects/**/*.jsonl`
- Codex：`~/.codex/sessions/**/*.jsonl`
- drop-in：`~/.linkloom/v2/inbox/`，处理后移到 `inbox/processed/`

增量 offset、半行保留、截断后靠内容哈希去重。写入 L2 前必须 `redact_secrets`。

**验收**：`pytest tests/v2/test_collect.py` 全绿；源日志内容与 mtime 不变。

---

### `#157` `[v2-05]` 无向量 L0/L1/L2 渐进披露检索引擎与 Provenance Blame

**Issue**：https://github.com/yefuyou/linkloom/issues/157

**可以新建**

- `src/linkloom/v2/retrieval/__init__.py`
- `src/linkloom/v2/retrieval/l0.py`
- `src/linkloom/v2/retrieval/l1_query.py`
- `src/linkloom/v2/retrieval/temporal.py`
- `src/linkloom/v2/retrieval/blame.py`
- `src/linkloom/v2/retrieval/command.py`（注册 `linkloom recall` / `linkloom blame` / `linkloom index`）
- `tests/v2/test_retrieval.py`、`tests/v2/test_blame.py`、`tests/v2/fixtures/retrieval_seed.py`

**不要碰**：`schema.py` / `store.py`；`src/linkloom/indexing/`、`src/linkloom/retrieval_v2/`；Dreaming 写入（`#158`）。

**接口**

```python
def load_l0(conn, snapshot_id=None, token_budget=2000) -> L0Index: ...
def search_l1(conn, query: str, *, as_of_valid: str | None = None,
              as_of_recorded: str | None = None, entity: str | None = None,
              include_superseded: bool = False, limit: int = 10,
              snapshot_id=None) -> list[SearchHit]: ...
def neighbors(conn, node_id: str, relation: str | None = None) -> list[Edge]: ...
def blame(conn, node_id: str) -> BlameReport: ...
```

零 embedding。默认不返回已被取代的旧记忆。`blame` 返回演变链与 L2 原文行号。

**验收**：`pytest tests/v2/test_retrieval.py tests/v2/test_blame.py` 全绿。

---

## 6. Wave 2 · 引擎与消费端

### `#158` `[v2-06]` Git 式离线自动 Dreaming 巩固引擎

**Issue**：https://github.com/yefuyou/linkloom/issues/158  
**前置**：`#153`、`#154`

**可以新建**

- `src/linkloom/v2/dreaming/__init__.py`
- `src/linkloom/v2/dreaming/pipeline.py`
- `src/linkloom/v2/dreaming/extract.py`
- `src/linkloom/v2/dreaming/conflict.py`
- `src/linkloom/v2/dreaming/temporal_normalize.py`
- `src/linkloom/v2/dreaming/decay.py`
- `src/linkloom/v2/dreaming/versions.py`
- `src/linkloom/v2/dreaming/prompts/`
- `src/linkloom/v2/dreaming/command.py`（注册 `dream` / `rollback` / `pin` / `log` / `diff`）
- `tests/v2/test_dreaming.py`、`tests/v2/test_versions.py`、`tests/v2/fixtures/dreaming/**`

**不要碰**：`schema.py` / `store.py`、`inference/`、`security/`、`retrieval/`、`mcp_server.py`、看板、`src/linkloom/v2/cli.py`。

**接口**

```python
def run_dream(conn, runner: DreamRunner, *, now: datetime | None = None) -> DreamReport: ...
def rollback(conn, target_snapshot_id: str) -> str: ...
def pin(conn, node_id: str) -> None: ...
def unpin(conn, node_id: str) -> None: ...
```

流水线：选输入 → 抽取候选 → 相对时间归一化 → `SUPERSEDE` / `COEXIST` / `DISCARD` → 热度衰减与 L0 升降级 → 单事务提交新 Snapshot。输入不可变。pinned 节点不可被自动 SUPERSEDE 或 DEMOTE。无新输入时 no-op。失败时 head 不变。

**验收**：`pytest tests/v2/test_dreaming.py tests/v2/test_versions.py` 全绿；全部使用 `fake_runner`。

---

### `#159` `[v2-07]` 可读写 MCP Server 与本地 CLI 插件/Hook 打包

**Issue**：https://github.com/yefuyou/linkloom/issues/159  
**前置**：`#156`、`#157`、`#158`

**可以新建 / 修改**

- `src/linkloom/v2/mcp/__init__.py`、`server.py`、`tools.py`
- `src/linkloom/mcp_server.py`：仅最小改动，挂载 v2 工具或转发到 `v2/mcp/server.py`；不得破坏现有只读工具
- `plugins/claude-code/`、`plugins/codex/`、`plugins/grok-build/`
- `src/linkloom/v2/plugins/command.py`（注册 `linkloom plugin print <target>`，只打印模板）
- `tests/v2/test_mcp_v2.py`、`tests/v2/test_plugin_templates.py`
- `docs/v2/mcp-and-plugins.md`

**不要碰**：采集 / 检索 / Dreaming 内部实现；看板；评测；`src/linkloom/v2/cli.py`。

**MCP 工具**：`memory_index`、`memory_search`、`memory_blame`、`memory_record_episode`、`memory_collect`、`memory_dream`、`memory_log`、`memory_diff`、`memory_pin`、`memory_rollback`。

现有只读工具 `ask`、`list_decisions`、`get_decision_history`、`list_tasks` 必须继续可用。模板不自动写入用户全局配置。

**验收**：`pytest tests/v2/test_mcp_v2.py tests/v2/test_plugin_templates.py` 全绿；现有 MCP 只读工具测试仍全绿。

---

### `#160` `[v2-08]` 记忆演变看板

**Issue**：https://github.com/yefuyou/linkloom/issues/160  
**前置**：`#157`、`#158`

**可以新建**

- `src/linkloom/v2/dashboard/__init__.py`
- `src/linkloom/v2/dashboard/server.py`（只绑定 `127.0.0.1`）
- `src/linkloom/v2/dashboard/api.py`
- `src/linkloom/v2/dashboard/static/`
- `src/linkloom/v2/dashboard/command.py`（注册 `linkloom dashboard`）
- `tests/v2/test_dashboard_api.py`
- `docs/v2/dashboard.md`

**不要碰**：旧 `src/linkloom/ui/`；检索与 Dreaming 内部实现；`src/linkloom/v2/cli.py`。

三个视图：想法与代码时间线、Dream 快照 Diff、L0 顶层预算。操作：Pin / Unpin、Rollback（二次确认，回滚生成新快照）。这是面向人的演变史，不是 Trace 面板。写请求校验来源；页面转义 HTML。

**验收**：`pytest tests/v2/test_dashboard_api.py` 全绿；PR 附三个视图截图。

---

## 7. Wave 3 · `#161` `[v2-09]`

**Issue**：https://github.com/yefuyou/linkloom/issues/161  
**前置**：`#157`、`#158`

**可以新建**

- `benchmarks/v2_dreaming_ablation/`
- `src/linkloom/v2/eval/__init__.py`、`adapters.py`、`metrics.py`、`report.py`
- `tests/v2/test_eval_harness.py`
- `docs/evaluation/v2-dreaming-ablation.md`

**不要碰**：v2 引擎实现；旧版检索代码；已有 benchmark 历史结果。

三组：Baseline A（`indexing/` + `retrieval_v2/`）、Baseline B（无 Dreaming 直存）、LinkLoom v2。数据集：LongMemEval Knowledge Update 与 Temporal Reasoning，以及 Coding Agent 多会话 fixtures。`benchmarks/memoryagentbench/longmemeval-oracle.md` 的 50 题已使用，只可用于诊断。

纪律：Gold 隔离；`synthetic` 与 `real-model` 分开；infra failure 不算回答错误；禁止挑最好一次；保留负面结果。

**验收**：一条命令可离线跑完 synthetic 三组对照；`pytest tests/v2/test_eval_harness.py` 全绿；未跑真实模型时明确写「尚未进行真实模型评测」。

---

## 8. 合并顺序与冲突规则

1. 先合并 `#153`。Wave 1 的 `#154` `#155` `#156` `#157` 在此之后同时开工。
2. `#158` 等 `#153`、`#154`。
3. `#159` 等 `#156`、`#157`、`#158`；可先按 `#158` 接口并行，合并后接线。
4. `#160` 等 `#157`、`#158`。
5. `#161` 等 `#157`、`#158`。
6. 两个 bot 若都需要改同一文件：停下来，以对应 Issue 的改动边界为准。
7. 共享入口被非 `#153` 修改，视为越界。

---

## 9. 完成定义

Roadmap 完成，当且仅当：

- `#153` … `#161` 均已合并，并关闭对应 Issue；
- 无 API Key 能走通：`linkloom import` → L2 → `linkloom dream`（fake 或本机 CLI）→ L0 → MCP 渐进披露 → `linkloom dashboard` 的 Pin/Rollback；
- Baseline A 旧检索测试仍绿；
- `#161` 合成三路报告可复现；真实模型表要么有数，要么明确尚未评测。


---

## 10. 从 Spec 迁出的实施与历史记录

以下内容原在 Spec 中，v2.3 整理时迁到本文，使 Spec 只保留终态设计。

### 10.1 文档修订记录

- v2.2：定义 DreamTapir 记忆工作流与增量验收标准（#163）。
- v2.2.1：收紧 P0/P1 契约与第十章；同步修订 #153、#159 正文，并给 #155–#158、#160–#161 追加增量验收备注。未改 Python 源码，未删除现有模块，未调用收费模型。
- v2.3：旗舰 RFC 整理。Spec 与本文分离；三层架构与 Dreaming 前置于 Onboarding；安全、隔离与并发规则合并为 Spec §5；补齐中文 FTS5、冷启动待确认分区、三层自采集防护、`pin_scope`、L0 计数标尺与 `project_id` 归属优先级；纳入 PR #166 的梦境花园呈现方向。

### 10.2 v1 代码路径对照（按 `master` = `9de6c61` 核对）

**v1 日常检索栈（保留为 Eval Baseline A）**

- `src/linkloom/indexing/bm25.py`、`src/linkloom/indexing/vector.py`（`SentenceTransformerEmbedder`，默认 `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2`）
- `src/linkloom/retrieval_v2/`（BM25 / Dense / Hybrid）
- `src/linkloom/rerank/`（本地 cross-encoder；`model_cache.py` 固定 `BAAI/bge-reranker-base` 与 `BAAI/bge-reranker-v2-m3`，ONNX 推理见 `local.py`）
- `.env.example` 默认 `LINKLOOM_RETRIEVAL_MODE=hybrid`，需要 `retrieval` / `rerank` extra
- `scripts/run_retrieval_v2_benchmark.py`、`scripts/bench_rerank.py`：保留为对照工具

**v1 人工审批门**

- 通用记忆：`src/linkloom/memory/lifecycle.py` 的 `propose` / `confirm` / `revoke`；CLI 见 `src/linkloom/cli.py` 的 `memory` 子命令
- 会议待办审核：`src/linkloom/ui/meeting_task_review.py`、`src/linkloom/ui/task_review.py`、`src/linkloom/ui/static/product-task-review.js`
- 产品页：`src/linkloom/ui/static/product.html`（会议 / 待办 / 决定 / 提问）

**可复用的时序、溯源与基础设施**

| 路径 | 用途 |
|---|---|
| `src/linkloom/decision_memory/` | 时序、supersession、证据链语义 |
| `src/linkloom/temporal_graph/` | 只读图谱与 `Evidence` 哈希（`quote_sha256`、`line_start` / `line_end`） |
| `src/linkloom/semantic_ingestion/evidence.py` | 行号 / hash 溯源 |
| `src/linkloom/runtime/checkpoint.py` | SQLite 持久化经验 |
| `src/linkloom/agents/model_adapter.py`、`src/linkloom/agents/providers/` | Eval / CI 的可选 API Provider（`gemini_api.py`、`deepseek_api.py`） |
| `src/linkloom/memory/redaction.py`、`src/linkloom/observability/redaction.py` | 确定性脱敏规则 |
| `src/linkloom/mcp_server.py` | stdio MCP 骨架；当前为只读四工具 `ask`、`list_decisions`、`get_decision_history`、`list_tasks`，绑定会议 Workspace |
| `src/linkloom/evaluation/` | 评测 runner / result adapter |
| `benchmarks/memoryagentbench/` | 已有 LongMemEval Oracle 材料与适配 |
| `src/linkloom/ui/`（`__main__.py`、`server.py`） | v1 本地 UI 启动方式；v2 看板不复用其会议审核信息架构 |

`master` 上 `src/linkloom/cli.py` 现有子命令为 `scan` / `ask` / `connect` / `run` / `trace` / `agent` / `memory` / `eval`。`master` 没有 SQLite FTS5 用法。`master` 上不存在 `src/linkloom/orchestration/`（该包在未合入的 `feat/multi-agent` 上）。

**归档清单（由 #153 移动到 `legacy/`，附 `legacy/README.md`）**

- 会议待办抽取：`src/linkloom/semantic_ingestion/meeting_tasks_v2.py`、`meeting_tasks_v3.py`、`src/linkloom/tasks/`
- 强人工审批 UI：`src/linkloom/ui/meeting_task_review.py`、`src/linkloom/ui/task_review.py`、`src/linkloom/ui/static/product-task-review.js`、`src/linkloom/ui/static/tasks.html`
- Glossary / Tier 2 会议术语：`src/linkloom/memory/tier2.py`（`Tier2Category.GLOSSARY`）、`src/linkloom/ui/feedback_memory.py`
- 会议产品页：`src/linkloom/ui/static/product.html` 的会议 / 待办 / 决定导航

归档是移动，不是从 git 历史抹掉。`indexing/` 与 `retrieval_v2/` 不在归档范围内。

### 10.3 v2.1 → v2.2 增量交付

先按现有 PR 做差异检查，已有实现通过对应验收即可复用。未覆盖项可用后续补丁完成，无需重开任务或重命名工程。#153 在 v2.2 时尚未合入任何代码，因此不做「旧库迁移」或「外挂关联表」，直接按 v2.2 存储契约实现。#153 与 #159 的 Issue 正文已按 v2.2.1 修订；#155–#158、#160–#161 以增量验收备注指向 Spec 的跨模块契约（现为 Spec §5.1）。

| 原任务 | 保留 | 补丁与验收 |
|---|---|---|
| #153 | SQLite、WAL、原有存储入口、`legacy/` 归档与 Baseline A 保留 | 直接实现 v2.2 存储契约：核心表带 `project_id`，新增 `projects`、`project_watermarks`、`suppressed_evidence`；无法识别项目的导入进入待归类区。验证重复启动、跨项目同文不合并、显式清除后不可恢复 |
| #154 | [PR #164](https://github.com/yefuyou/linkloom/pull/164) 的 DreamRunner、`api_runner`、`fake_runner`、脱敏、超时处理（约 95% 复用） | `cli_runner.py` 只补一个很小的向后兼容补丁：环境变量白名单放行 `LINKLOOM_V2_INTERNAL_RUN_ID`，并支持可选 `cwd` 与防落盘参数（已在 PR #164 commit `0a52040` 完成）。外发授权与每日额度上限放在调用层的薄包装里。拒绝外发时远程调用数为零 |
| #155 | 导出提示词、解析器、导入报告 | 新增可选 `--project` 绑定（未指定进待归类区），写入 `origin=import`、`actor=unknown`。未知角色不猜测，旧格式仍可导入。混合建议与决定的摘要标 `unverified`，不能自动变成确定指令 |
| #156 | 只读 JSONL 扫描、offset、坏行容错、脱敏 | 默认关闭后台采集，只扫已授权项目；解析 `actor` 与稳定 `event_id`，offset 补 `file_generation`；按内部运行标记排除自采集日志 |
| #157 | 无向量 L0/L1/L2、FTS5 与双时间线、blame | 公开函数强制 `project_id` 并在 FTS 前过滤；拒绝跨项目直接按 `node_id` 查询；缓存键含 `(project_id, snapshot_id)`；提供结构化 `HandoffSummary` 渲染 |
| #158 | 不可变快照、冲突三分类、时间归一化、fake runner 测试 | 落地冻结水位、事务外调模型、事务内复核与 CAS；加按项目 advisory lock；按 `actor` 区分建议与决定；回滚写 `suppressed_evidence`；`pin` 前做 L0 预算预检；复用 #157 的 `HandoffSummary` 渲染 |
| #159 | `mcp_server.py` 最小挂载、只读查询工具 | MCP 默认只读，写、采、整理分别显式授权；会话绑定已授权 `project_id`；MCP 不提供 `memory_pin` / `memory_rollback`；首版只交付 1 套主力 CLI 插件模板 |
| #160 | `127.0.0.1`、Origin 校验、四视图、Pin / Rollback | 首屏显示当前项目、整理状态、交接摘要与一键复制，原四视图下沉到详情页；失败保留上次成功摘要；加授权开关与项目清除确认 |
| #161 | Baseline A/B/v2、gold 隔离、分表、基础设施失败另报 | 分两阶段：先做 §0 回放、越权零容忍测试与以预设单测和确定性规则为主判定的交接对照；再做三组对比与单项消融，消融须包含 `v2 without Dreaming` 与 `v2 without temporal filter` |

集成顺序：先落地 #153 的存储契约，再接入采集和整理，最后验证新会话。契约尚未落地时可用 fixture 并行开发，禁止以跨项目默认可见作为临时兼容方案。

任何实现 PR 必须列出 `REUSE / EXTEND / NEW / ARCHIVE` 路径，并保持 Baseline A 代码可运行，直到三路评测完成。

### 10.4 v2.3 新增的增量要求

| 任务 | v2.3 增量 |
|---|---|
| #153 | `l1_fts` 使用 `tokenize='trigram'`；`l1_nodes` 使用 `pin_scope: none \| l1 \| l0`；`projects` 记录归属来源，支持 Spec §5.2 的归属优先级 |
| #154 | 内部 Dream 调用默认 `cwd` 指向 `~/.linkloom/v2/internal-runner/`，并默认启用官方禁落盘参数 |
| #155 | 导入结果进入 `HandoffSummary` 的「待确认迁移记忆」分区；可选批量确认 |
| #156 | 三层自采集防护（路径前缀、运行标识、`[LINKLOOM_INTERNAL_DREAM_RUN]` 哨兵），见 [PR #165](https://github.com/yefuyou/linkloom/pull/165) |
| #157 | 少于 3 个字符的查询走标准 SQL 子串匹配兜底；`HandoffSummary` 输出待确认迁移记忆分区 |
| #158 | 内部提示词首行写入哨兵；墓碑按规范化 `(subject, predicate)` 匹配；L0 预算统一用 `tiktoken` `o200k_base` 计数，主题目录超 600 tokens 时 Top-K 折叠 |
| #160 | 工作台保持可查证核心视图；梦境花园呈现层（PR #166）只读引擎数据，作为后续呈现层方向 |
