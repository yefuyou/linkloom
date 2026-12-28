"""JSON and Markdown reports. Synthetic and real-model results never share a table."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .adapters import HASHING_EMBEDDER_LABEL
from .metrics import NA, NOT_EVALUATED

NO_REAL_MODEL_SENTENCE = "尚未进行真实模型评测"
SYSTEM_TITLES = {
    "baseline_a": "Baseline A（旧版混合 RAG）",
    "baseline_b": "Baseline B（无 Dreaming 直存）",
    "linkloom_v2": "LinkLoom v2",
    "v2_without_dreaming": "v2 without Dreaming",
    "v2_without_temporal_filter": "v2 without temporal filter",
}
METRIC_HEADER = "| 系统 | 准确率 | 过时误用率 (TAE) | 压缩比 (前→后) | 注入 tokens 均值 | p50 ms | p95 ms |\n|---|---|---|---|---|---|---|"


def write_report(report: dict[str, Any], out_root: Path) -> tuple[Path, Path]:
    """Write ``<out_root>/<mode>/report.json`` and ``report.md``; modes use separate directories."""
    directory = Path(out_root) / report["mode"]
    directory.mkdir(parents=True, exist_ok=True)
    json_path = directory / "report.json"
    md_path = directory / "report.md"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    md_path.write_text(render_markdown(report), encoding="utf-8")
    return json_path, md_path


def _pct(num: int, den: int) -> str:
    return f"{100 * num / den:.0f}%"


def _ratio_cell(count: int, total: int, value: Any, infra: int = 0) -> str:
    if value == NA or not total:
        text = NA
    else:
        text = f"{count}/{total} ({_pct(count, total)})"
    return f"{text}; infra {infra}" if infra else text


def _num(value: Any, digits: int = 1) -> str:
    return NA if value == NA or value is None else f"{value:.{digits}f}"


def _row(name: str, metrics: dict[str, Any]) -> str:
    acc, tae = metrics["answer_accuracy"], metrics["temporal_attribution_error"]
    comp = metrics["memory_compression"]
    comp_text = NA if comp["ratio"] == NA else f"{comp['before']}→{comp['after']} ({comp['ratio']:.2f}×)"
    return (
        f"| {SYSTEM_TITLES.get(name, name)} "
        f"| {_ratio_cell(acc['correct'], acc['scored'], acc['value'], acc['infra_failures'])} "
        f"| {_ratio_cell(tae['stale_misuse'], tae['with_stale_distractor'], tae['value'])} "
        f"| {comp_text} | {_num(metrics['injected_tokens']['mean'])} "
        f"| {_num(metrics['latency_ms']['p50'], 2)} | {_num(metrics['latency_ms']['p95'], 2)} |"
    )


def _metadata_table(meta: dict[str, Any]) -> list[str]:
    git = meta["git"]
    rows = [
        ("mode", meta["mode"]),
        ("runs", f"{meta['runs']}（每条查询只尝试 1 次，无语义重试、无重采样、无 best-of-N）"),
        ("git commit", f"{git['commit']}{'（工作区有未提交改动）' if git['dirty'] else ''}"),
        ("runner", meta["runner"]["name"]),
        ("timestamp", meta["timestamp"]),
        ("retrieval backend (v2)", meta["retrieval_backend"]),
        ("token counter", meta["token_counter"]),
        ("shared reader", meta["config"]["reader"]),
        ("usage", f"model calls = {meta['usage']['model_calls']}；tokens = {meta['usage']['tokens']}；cost = {meta['usage']['cost']}"),
        ("Baseline A", HASHING_EMBEDDER_LABEL),
        ("fixtures", f"{len(meta['dataset']['fixture_sha256'])} 个文件，sha256 见 JSON"),
    ]
    return ["| 项 | 值 |", "|---|---|", *[f"| {k} | {v} |" for k, v in rows]]


def _stage1(stage: dict[str, Any]) -> list[str]:
    if stage.get("status") == NOT_EVALUATED:
        return ["## 阶段一", "", f"{NOT_EVALUATED}"]
    lines = ["## 阶段一：交接验收", "", "### §0.2 固定样例回放（linkloom_v2）", ""]
    replay = stage["handoff_replay"]
    if replay["status"] == NOT_EVALUATED:
        lines.append(f"{NOT_EVALUATED}: {replay.get('reason', '')}")
    else:
        lines += [
            f"结果：**{replay['status']}**（场景 `{replay['scenario_id']}`，项目 `{replay['project_id']}`，检索后端 `{replay['retrieval_backend']}`）",
            "",
            "| 检查 | 结果 | 说明 |",
            "|---|---|---|",
            *[f"| {c['name']} | {'PASS' if c['passed'] else 'FAIL'} | {c['detail']} |" for c in replay["checks"]],
            "",
            "渲染出的交接摘要：",
            "",
            "```text",
            replay["handoff_text"],
            "```",
        ]
    iso = stage["isolation"]
    lines += [
        "",
        "### 跨项目隔离（零容忍）",
        "",
        f"结果：**{iso['status']}**" + ("（阻止发布）" if iso["blocks_release"] else ""),
        "",
        "| 系统 | 检查次数 |",
        "|---|---|",
        *[f"| {SYSTEM_TITLES.get(k, k)} | {v} |" for k, v in iso["checked_per_system"].items()],
    ]
    for leak in iso["leaks"]:
        lines.append(f"\n- LEAK `{leak['system']}` / `{leak['scenario_id']}` / `{leak['query_id']}`: {leak['reason']}")
    lines += [
        "",
        "### §7.0 交接后约束遵守（确定性规则检查）",
        "",
        "由规则式 follower 从注入记忆推出一个小改动，再用预设检查验证：必须出现当前方案，不得出现已否决方案的 import / 配置，不得把计划写成已完成。未使用 LLM Judge。",
        "",
        "| 系统 | 成功 / 总数 | 过时决定误用 / 含过时干扰任务 | 注入 tokens 均值 | infra 失败 | 总尝试 |",
        "|---|---|---|---|---|---|",
    ]
    for name, c in stage["constraint_compliance"]["systems"].items():
        lines.append(
            f"| {SYSTEM_TITLES.get(name, name)} | {_ratio_cell(c['success'], c['total'], c['success_rate'])} "
            f"| {_ratio_cell(c['stale_misuse'], c['tasks_with_stale_distractor'], c['stale_misuse_rate'])} "
            f"| {_num(c['injected_tokens_mean'])} | {c['infra_failures']} | {c['attempts']} |"
        )
    return lines


def _stage2(report: dict[str, Any]) -> list[str]:
    mode = report["mode"]
    stage = report["stage2"]
    if stage.get("status") == NOT_EVALUATED:
        return []
    lines = [f"## 阶段二（{mode}）：五系统对比与消融", "", f"> {report['label']}", ""]
    systems = stage["systems"]
    subsets = list(next(iter(systems.values())))
    for subset in ["ALL", *[s for s in subsets if s != "ALL"]]:
        title = "全部查询" if subset == "ALL" else subset
        lines += [f"### 子集：{title}", "", METRIC_HEADER, *[_row(n, subs[subset]) for n, subs in systems.items() if subset in subs], ""]
    lines += [
        "### LongMemEval 行",
        "",
        "| 子集 | 结果 |",
        "|---|---|",
        f"| Knowledge Update | {report['longmemeval']['knowledge_update']} |",
        f"| Temporal Reasoning | {report['longmemeval']['temporal_reasoning']} |",
        "",
        "原始数据未下载；仓库已有的 Oracle 50 题已被使用过，仅作诊断，不是未触碰保留集。",
        "",
        "### 辅助计数",
        "",
        "| 系统 | 采纳未经确认建议的查询数 |",
        "|---|---|",
        *[f"| {SYSTEM_TITLES.get(n, n)} | {subs['ALL']['auxiliary']['unconfirmed_suggestion_misuse']} |" for n, subs in systems.items()],
    ]
    return lines


def _negative(report: dict[str, Any]) -> list[str]:
    items = report["negative_results"]
    lines = ["## v2 落后于 Baseline", ""]
    if report["stage2"].get("status") == NOT_EVALUATED:
        return [*lines, NOT_EVALUATED]
    if not items:
        return [*lines, "本次运行未观察到 linkloom_v2 落后于 Baseline A / B 的子集与指标。"]
    lines += [
        "以下为 linkloom_v2 在对应指标上不如 Baseline 的子集（准确率更低，或过时误用率、注入 tokens、延迟 p50 更高）。延迟为墙钟时间，两次运行之间可能变化。",
        "",
        "| 子集 | 指标 | linkloom_v2 | Baseline | Baseline 值 |",
        "|---|---|---|---|---|",
    ]
    lines += [
        f"| {i['subset']} | {i['metric']} | {i['linkloom_v2']:.3f} | {SYSTEM_TITLES[i['baseline']]} | {i['baseline_value']:.3f} |"
        for i in items
    ]
    return lines


def _infra(report: dict[str, Any]) -> list[str]:
    items = report["infra_failures"]
    lines = ["## 基础设施失败（单独报告，不计入回答错误）", ""]
    if not items:
        lines.append("本次运行无基础设施失败。")
    else:
        lines += ["| 系统 | 场景 | 查询 | 原因 |", "|---|---|---|---|"]
        lines += [f"| {i['system']} | {i['scenario_id'] or '-'} | {i['query_id'] or '-'} | {i['reason']} |" for i in items]
    others = report.get("dream_failures", [])
    if others:
        lines += ["", "非基础设施的 Dreaming 失败（模型输出不可用等，属于质量问题）：", ""]
        lines += [f"- {d['system']} / {d['scenario_id']}: {d['detail']}" for d in others]
    return lines


def _real_model(report: dict[str, Any]) -> list[str]:
    real = report.get("real_model")
    if real is None:
        return []
    lines = ["## 真实模型评测（real-model）", "", f"状态：**{NOT_EVALUATED}**。{NO_REAL_MODEL_SENTENCE}，不给出任何效果结论。"]
    if real.get("reason"):
        lines.append(f"\n原因：{real['reason']}")
    lines += [
        "",
        "| 系统 | 准确率 | 过时误用率 | 压缩比 | 注入 tokens | 延迟 p50/p95 |",
        "|---|---|---|---|---|---|",
    ]
    for name, cells in real["systems"].items():
        lines.append(
            f"| {SYSTEM_TITLES.get(name, name)} | {cells['answer_accuracy']} | {cells['temporal_attribution_error']} "
            f"| {cells['memory_compression']} | {cells['injected_tokens']} | {cells['latency_ms']} |"
        )
    return lines


CAVEATS = (
    "Baseline A 使用确定性的离线哈希 embedder（字符 1-3 元组哈希到 512 维），不是语义模型；真实本地 embedding 模型：NOT_EVALUATED。",
    "合成运行的 Dreaming 回答来自录制的 fake runner 响应，它们是系统输入，不是模型能力的度量。",
    "回答由一个共享的确定性 reader 产生，所有系统相同，没有 LLM。",
    "LongMemEval 原始数据未下载；Oracle 50 题已被使用，仅作诊断。",
    "合成 fixtures 很小（见各子集查询数），不支持任何泛化结论，也不能当作真实模型效果。",
    "延迟是墙钟时间，会随机器负载变化；JSON 中的其余字段在相同输入下可复现。",
    "每个合成项目都小到整份记忆能放进 L0 预算，L1 检索漏召回会被 L0 掩盖，因此语义召回差异在这里测不出来。",
    "v2 的 L0 热索引在查询时不做时间过滤，因此 `v2_without_temporal_filter` 只隔离 L1 检索的状态与有效期过滤。",
)


def render_markdown(report: dict[str, Any]) -> str:
    mode = report["mode"]
    lines = [f"# v2 Dreaming 三组消融对照评测报告（{mode}）", "", f"> **{report['label']}**", ""]
    lines += ["## 元数据", "", *_metadata_table(report["metadata"]), ""]
    if report["stage1"].get("status") != NOT_EVALUATED:
        lines += [*_stage1(report["stage1"]), ""]
    lines += [*_stage2(report), ""] if report["stage2"].get("status") != NOT_EVALUATED else []
    lines += [*_negative(report), "", *_infra(report), ""]
    real = _real_model(report)
    if real:
        lines += [*real, ""]
    lines += ["## 说明与限制", "", *[f"- {c}" for c in CAVEATS], ""]
    return "\n".join(lines)
