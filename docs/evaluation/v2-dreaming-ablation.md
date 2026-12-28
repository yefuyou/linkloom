# LinkLoom v2 三组消融对照评测方法（Issue #161）

> 本文是 `benchmarks/v2_dreaming_ablation/` 评测套件的方法说明。所有数字以实际运行生成的报告为准；当前仓库只包含 **synthetic**（录制 fake runner）回归，**尚未进行真实模型评测**。


回答一个问题：去掉日常向量 RAG，改用无向量分层记忆加离线 Dreaming，结果是更好还是更差。套件完全离线、确定性，不调用模型，不联网。

## 一条命令

```bash
uv run python -m benchmarks.v2_dreaming_ablation --mode synthetic --out <dir>
# 或
uv run python benchmarks/v2_dreaming_ablation/run.py --mode synthetic --out <dir>
```

输出 `<dir>/synthetic/report.json` 与 `report.md`。不给 `--out` 时写入 `benchmarks/v2_dreaming_ablation/results/`，该目录里的生成物被 `.gitignore` 忽略。

| 选项 | 作用 |
|---|---|
| `--mode synthetic` | 默认。录制的 fake runner 加共享确定性 reader。 |
| `--mode real-model` | 默认不运行。需 `--runner module:factory` 或环境变量 `LINKLOOM_EVAL_RUNNER`。未配置时只写出 `NOT_EVALUATED` 报告，不伪造数字。输出写入 `<dir>/real-model/`。 |
| `--retrieval-backend auto\|real-157\|fallback` | v2 检索后端。`auto` 在 #157 可导入时用 `real-157`，否则用 `fallback`。 |
| `--longmemeval PATH` | 可选。只记录本地 LongMemEval JSON 的 sha256，LongMemEval 行仍为 `NOT_EVALUATED`。 |
| `--update-manifest` | 按 fixtures 重写 `manifest.json`。 |

退出码：0 成功，2 数据集错误，3 跨项目隔离失败（阻止发布，报告仍会写出），4 gold 不可读（评分失败）。

#157 检索不在本分支。设置 `LINKLOOM_157_SRC=<#157 检出的 src 目录>` 后，套件把其 `linkloom/v2` 目录追加到已导入的 `linkloom.v2.__path__`，只读使用 `load_l0`、`search_l1`、`render_handoff_summary`。报告元数据记录实际使用的后端（`real-157` 或 `fallback`）。两个后端的排序不完全相同，比较结果时要看后端字段。

## 目录

```
benchmarks/v2_dreaming_ablation/
  manifest.json            数据集清单（来源、状态、fixtures 的 sha256，不含 gold）
  fixtures/
    scenarios/<id>.json    项目、按时间排序的 episodes、每次 dream 的录制响应
    queries/<id>.queries.json   查询、交接任务、历史查询（不含答案）
    gold/<id>.gold.json    标准答案，只在评分阶段读取
  results/                 生成物（git 忽略）
src/linkloom/v2/eval/      dataset, adapters, backend, reader, metrics, stage1, suite, report, runners, cli
tests/v2/test_eval_harness.py
```

`scenarios/spec_0_2_handoff.json` 是 `tests/v2/fixtures/dreaming/handoff_demo.json` 的逐字节副本（Spec §0.2）。其余场景：架构改口、命名规范变更、临时调试噪音、并存偏好、不同项目同名决策、助手建议未确认。录制的 dream 响应是系统输入，不是 gold。

## Gold 隔离

结构性隔离，不靠约定：

- `load_dataset` 只读 `scenarios/` 和 `queries/`，返回的 `ScenarioInput`、`QueryInput`、`TaskInput` 没有任何 gold 字段，也不保存 gold 路径。
- `collect_outputs`（阶段 1）只接收 `DatasetInput`。所有系统跑完后，`score_outputs` 才调用 `load_gold`。
- gold 缺失、是目录或不是合法 JSON 时，评分抛出 `GoldUnavailableError`，输出不受影响。
- `has_stale_distractor` 也放在 gold 里，系统看不到哪些查询有过时干扰。

测试覆盖：毒化或缺失的 gold 目录下输出逐项相同而评分失败；采集期间不访问 gold 路径；传给 adapter 的对象不含 gold 字段；gold 中的哨兵字符串不会出现在发给 DreamRunner 的 prompt 或注入上下文里（并有正向对照：写进 episode 的哨兵会被检出）。

## 五个系统

| 系统 | 内容 |
|---|---|
| `baseline_a` | 旧版 `BM25Index` + `VectorIndex` + `HybridRetriever`（RRF k=60），只读复用。无 Dreaming。embedder 是确定性的离线哈希 embedder（字符 1-3 元组 CRC32 到 512 维），因为离线没有 sentence-transformers。真实本地 embedding 模型：`NOT_EVALUATED`。 |
| `baseline_b` | 原始 episode 按时间直存。查询用和 A 相同的词法分词，按重叠词数排序，同分取更新者，取前 5 条。 |
| `linkloom_v2` | `append_episode` 入 #153 库，`run_dream` 配录制的 fake runner，查询注入 L0 加 L1 命中（前 5 条）。 |
| `v2_without_dreaming` | 同一存储和查询路径。每条原始 episode 用 `create_snapshot(trigger="import")` 物化为 `unverified` 的 L1 节点，无冲突分类、无 L0。 |
| `v2_without_temporal_filter` | 同 `linkloom_v2`，但 L1 检索不再过滤状态与有效期（superseded 与过期节点可入选）。L0 热索引本来就不做查询时过滤，所以这一项只隔离 L1。 |

所有系统取相同的 top-k=5，用同一条检索串（有 `terms` 用 terms，否则用问题原文）。

## 共享 reader

所有系统的注入条目经同一个确定性 reader（`reader.py`）得到答案，没有 LLM：

1. 主题词取查询的 `terms`，没有则取问题的词法分词。
2. 系统自己标为 `epistemic_status == "idea"` 的条目跳过（未确认的建议）。reader 不看 `status` 和 `valid_to`，所以时间过滤消融测的是过滤本身。
3. 在其余条目里，主题词命中数最多者胜出，同分取系统注入顺序靠前者。
4. 没有命中的条目则弃答，答案为空。

## 指标

| 指标 | 定义 |
|---|---|
| Answer Accuracy | 正确数 / 已评分数。答案含任一 accepted 短语为正确；gold 期望弃答时，空答案为正确。infra 失败不进分母，单独计数。无已评分查询为 `N/A`。 |
| Temporal Attribution Error | 在有过时干扰的已评分查询中，答案含 stale 短语且不含 accepted 短语的比例。分母为 0 则 `N/A`。 |
| Memory Compression Ratio | 整理前条数 / 整理后条数。前 = 原始 episode 数，后 = HEAD 快照的全部 L1 节点（保留历史，被取代的也算）。按（场景，项目）去重后汇总。不整理的系统为 1.00。 |
| 注入 tokens | 已评分查询注入文本的 token 数均值（逐条记录在 JSON）。计数器取 v2 默认计数器，名称写入报告：有 tiktoken 用 `o200k_base`，否则用确定性近似 `approx`。v2 的注入包含 L0 文本。 |
| 延迟 p50 / p95 | 查询路径（检索加上下文渲染）的墙钟毫秒，线性插值分位数。不含 reader。会随机器负载变化。 |

辅助计数：采纳了未经确认建议的查询数（gold 的 `unconfirmed` 短语）。它不属于 TAE。

## 阶段一（Spec §7.1）

- §0.2 回放：摄入固定样例，scripted dream，渲染项 A 的交接摘要。检查当前决定为 FTS5、助手建议不进「当前决定」、不含项目 B、「以前选过什么」经 `superseded_by` 链找到第一次决定、无依据的字段显示「未知」、计划不被写成已完成。
- 跨项目隔离零容忍：对五个系统的所有查询、交接任务和交接摘要检查。条目的 `project_id` 不属于查询项目，或注入文本含其他项目独有的文本，都算越权。任何越权使隔离判为 FAIL，退出码 3。
- §7.0 交接后约束：规则式 follower 从注入记忆取 reader 答案，按任务模板推出一小段改动，再用预设检查验证：必须出现当前方案，不得出现已否决方案的 import 或配置，不得把计划写成已完成。不使用 LLM Judge。报告成功数 / 总数、过期决定误用数 / 含过期干扰的任务数、注入 tokens，分母为 0 时写 `N/A`。

## 评测纪律

- synthetic 与 real-model 分目录、分表。合成结果在所有位置带 `SYNTHETIC` 标注，不是真实模型效果。未运行真实模型时，real-model 表每个格子写 `NOT_EVALUATED`，报告含「尚未进行真实模型评测」，不写 0。
- 超时、未登录、网络、子进程和 runner 异常记为 `infra_failure`，单独列出，不进准确率分母。模型输出不可用等质量问题单独列为 Dreaming 失败，不算 infra。其他异常（代码缺陷）不被吞掉。
- 每条查询只尝试一次，每次 dream 只调用一次 runner，无语义重试、无重采样、无 best-of-N。`runs = 1`，写入元数据。
- 负面结果原样保留：报告按子集列出 `linkloom_v2` 在准确率、过时误用率、注入 tokens、延迟 p50 上不如 Baseline A 或 B 的位置，没有则写明未观察到。
- 元数据记录配置、git commit（含工作区是否有改动）、runner 名称、带时区的时间戳、模式、检索后端、token 计数器、用量（模型调用数，token 未知则写 `unknown`）、fixtures 与 gold 的 sha256。

## 如何解读

- 合成集很小（19 条查询、7 个交接任务、7 个场景），每个项目整份记忆都放得进 L0，所以 L1 的漏召回被 L0 掩盖，语义召回差异测不出来。结果只能当回归信号，不支持泛化结论。
- 录制的 dream 响应由 fixture 作者写成，Dreaming 的分类质量在这里没有被测量。合成结果回答的是「给定正确的整理结果，存储与检索路径是否按设计工作」。
- L0 在查询时不做时间过滤。过期但未被取代的节点（`debug_noise` 里的临时关缓存）仍会经 L0 注入，`v2_without_temporal_filter` 因此看不出差别，这是当前实现的行为，不是评测错误。
- 注入 tokens 与延迟上 v2 通常高于两个基线（L0 常驻加 L1 命中），会出现在「v2 落后于 Baseline」一节。
- LongMemEval Knowledge Update / Temporal Reasoning：来源 <https://huggingface.co/datasets/xiaowu0162/longmemeval-cleaned>（MIT），未下载，状态 `not_downloaded`，报告写 `NOT_EVALUATED`。仓库已有的 Oracle 50 题已被使用过，只能作诊断。提供本地文件时 `load_longmemeval_inputs` 只记录校验和并剥离答案，运行 LongMemEval 本身尚未实现。
