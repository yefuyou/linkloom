"""Two-phase orchestration.

Phase 1 (``collect_outputs``) runs every system on the system-facing dataset and
never receives gold or a gold path. Phase 2 (``score_outputs``) loads gold only
after all outputs exist, so a missing or poisoned gold directory fails scoring
loudly and cannot change anything the systems produced.

One attempt per query: the harness never retries, resamples or takes a best of N.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from linkloom.v2.dreaming import TokenCounter, default_counter

from . import stage1
from .adapters import (
    HASHING_EMBEDDER_LABEL,
    SYSTEM_NAMES,
    TOP_K,
    BuildInfo,
    ContextItem,
    DreamRunnerFactory,
    MemorySystem,
    QueryResult,
    V2System,
    make_system,
    recorded_runner_factory,
)
from .backend import V2Backend, detect_backend
from .dataset import (
    DatasetInput,
    QueryInput,
    ScenarioGold,
    load_dataset,
    load_gold,
    load_longmemeval_inputs,
    sha256_file,
)
from .metrics import NA, NOT_EVALUATED, QueryScore, judge_answer, summarize
from .reader import Answer, read_answer
from .report import NO_REAL_MODEL_SENTENCE
from .runners import resolve_runner_factory

REPORT_SCHEMA_VERSION = 1
MODES = ("synthetic", "real-model")
SYNTHETIC_LABEL = "SYNTHETIC: recorded fake runner, deterministic reader. Not real-model performance."
READER_NAME = "shared-deterministic-reader-v1"
BASELINES = ("baseline_a", "baseline_b")

SystemFactory = Callable[[str], MemorySystem]


# --- phase 1 --------------------------------------------------------------------


@dataclass
class TaskRun:
    task_id: str
    result: QueryResult
    answer: Answer
    artifact: str


@dataclass
class SystemRun:
    system: str
    scenario_id: str
    build: BuildInfo
    results: dict[str, QueryResult] = field(default_factory=dict)
    answers: dict[str, Answer] = field(default_factory=dict)
    tasks: dict[str, TaskRun] = field(default_factory=dict)
    handoffs: dict[str, str] = field(default_factory=dict)
    history: dict[str, list[ContextItem]] = field(default_factory=dict)


@dataclass
class RawOutputs:
    """Everything the systems produced. Contains no gold."""

    runs: list[SystemRun]
    prompts: list[str]
    model_calls: int
    retrieval_backend: str
    token_counter: str
    runner_name: str


def _answer(query: QueryInput, result: QueryResult) -> Answer:
    return read_answer(query, result.items) if result.status == "ok" else Answer("", None)


def collect_outputs(
    dataset: DatasetInput,
    make: SystemFactory,
    *,
    system_names: Sequence[str] = SYSTEM_NAMES,
    retrieval_backend: str = "n/a",
    token_counter: str = "n/a",
    runner_name: str = "recorded-fake",
) -> RawOutputs:
    runs: list[SystemRun] = []
    prompts: list[str] = []
    model_calls = 0
    for scenario in dataset.scenarios:
        for name in system_names:
            system = make(name)
            try:
                run = SystemRun(name, scenario.scenario_id, system.build(scenario))
                for query in scenario.queries:
                    result = system.answer(query)
                    run.results[query.query_id] = result
                    run.answers[query.query_id] = _answer(query, result)
                for task in scenario.tasks:
                    result = system.answer(task.query)
                    answer = _answer(task.query, result)
                    run.tasks[task.task_id] = TaskRun(
                        task.task_id, result, answer, stage1.derive_artifact(task, answer) if result.status == "ok" else ""
                    )
                if isinstance(system, V2System) and name == "linkloom_v2" and run.build.status == "ok":
                    for project in scenario.projects:
                        run.handoffs[project] = system.handoff(project)
                    for query in scenario.history_queries:
                        run.history[query.query_id] = system.history(query)
                if isinstance(system, V2System):
                    prompts.extend(system.prompts)
                    model_calls += system.model_calls
                runs.append(run)
            finally:
                system.close()
    return RawOutputs(runs, prompts, model_calls, retrieval_backend, token_counter, runner_name)


# --- phase 2 --------------------------------------------------------------------


def _git(args: list[str], cwd: Path) -> str | None:
    try:
        done = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=10, check=True)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip()


def git_metadata(cwd: Path) -> dict[str, Any]:
    sha = _git(["rev-parse", "HEAD"], cwd)
    status = _git(["status", "--porcelain"], cwd)
    return {"commit": sha or "unknown", "dirty": None if status is None else bool(status)}


def score_queries(
    dataset: DatasetInput, raw: RawOutputs, gold: Mapping[str, ScenarioGold]
) -> tuple[list[QueryScore], list[dict[str, Any]]]:
    scores: list[QueryScore] = []
    records: list[dict[str, Any]] = []
    queries = {s.scenario_id: {q.query_id: q for q in s.queries} for s in dataset.scenarios}
    for run in raw.runs:
        for qid, result in run.results.items():
            query = queries[run.scenario_id][qid]
            g = gold[run.scenario_id].queries[qid]
            answer = run.answers[qid]
            ok = result.status == "ok"
            verdict = judge_answer(answer.text, g) if ok else None
            scores.append(
                QueryScore(
                    run.system,
                    query.subset,
                    qid,
                    run.scenario_id,
                    query.project_id,
                    result.status,
                    verdict.correct if verdict else None,
                    verdict.stale_misuse if verdict else None,
                    verdict.unconfirmed_misuse if verdict else None,
                    g.has_stale_distractor,
                    result.injected_tokens,
                    result.latency_ms,
                    result.items_before,
                    result.items_after,
                )
            )
            records.append(
                {
                    "system": run.system,
                    "scenario_id": run.scenario_id,
                    "query_id": qid,
                    "project_id": query.project_id,
                    "subset": query.subset,
                    "status": result.status,
                    "reason": result.reason,
                    "answer": answer.text if ok else None,
                    "answer_item_id": answer.item_id,
                    "correct": verdict.correct if verdict else None,
                    "stale_misuse": verdict.stale_misuse if verdict else None,
                    "has_stale_distractor": g.has_stale_distractor,
                    "injected_tokens": result.injected_tokens if ok else None,
                    "latency_ms": round(result.latency_ms, 3) if ok else None,
                    "items_before": result.items_before,
                    "items_after": result.items_after,
                    "injected_item_ids": [i.item_id for i in result.items],
                    "attempts": 1,
                }
            )
    return scores, records


def score_stage1(
    dataset: DatasetInput, raw: RawOutputs, gold: Mapping[str, ScenarioGold]
) -> dict[str, Any]:
    scenarios = {s.scenario_id: s for s in dataset.scenarios}
    leaks: list[stage1.Leak] = []
    checked: dict[str, int] = {}
    for run in raw.runs:
        scenario = scenarios[run.scenario_id]
        queries = {q.query_id: q for q in (*scenario.queries, *(t.query for t in scenario.tasks))}
        results = {**run.results, **{tr.result.query_id: tr.result for tr in run.tasks.values()}}
        for qid, result in results.items():
            if result.status != "ok":
                continue
            checked[run.system] = checked.get(run.system, 0) + 1
            leaks += stage1.find_leaks(
                run.system, scenario, qid, queries[qid].project_id, result.items, result.injected_text
            )
        for project, text in run.handoffs.items():
            checked[run.system] = checked.get(run.system, 0) + 1
            leaks += stage1.find_leaks(run.system, scenario, f"handoff:{project}", project, (), text)

    handoff_report: dict[str, Any] = {"status": NOT_EVALUATED, "reason": "no scenario with handoff gold"}
    for run in raw.runs:
        g = gold[run.scenario_id].handoff
        if run.system != "linkloom_v2" or g is None or run.build.status != "ok":
            continue
        history = next(iter(run.history.values()), [])
        checks = stage1.check_handoff(g, run.handoffs[g.project_id], history)
        handoff_report = {
            "status": "PASS" if all(c.passed for c in checks) else "FAIL",
            "scenario_id": run.scenario_id,
            "project_id": g.project_id,
            "retrieval_backend": raw.retrieval_backend,
            "checks": [{"name": c.name, "passed": c.passed, "detail": c.detail} for c in checks],
            "handoff_text": run.handoffs[g.project_id],
        }

    compliance: dict[str, dict[str, Any]] = {}
    task_records: list[dict[str, Any]] = []
    for name in dict.fromkeys(r.system for r in raw.runs):
        total = success = stale = with_stale = infra = 0
        tokens: list[int] = []
        for run in (r for r in raw.runs if r.system == name):
            for task_id, task_run in run.tasks.items():
                task_gold = gold[run.scenario_id].tasks[task_id]
                total += 1
                with_stale += task_gold.has_stale_distractor and task_run.result.status == "ok"
                if task_run.result.status != "ok":
                    infra += 1
                    task_records.append({"system": name, "task_id": task_id, "status": "infra_failure", "reason": task_run.result.reason})
                    continue
                verdict = stage1.check_artifact(task_gold, task_run.artifact)
                success += verdict.success
                stale += verdict.stale_misuse
                tokens.append(task_run.result.injected_tokens)
                task_records.append(
                    {
                        "system": name,
                        "task_id": task_id,
                        "status": "ok",
                        "success": verdict.success,
                        "missing": list(verdict.missing),
                        "violated": list(verdict.violated),
                        "stale_misuse": verdict.stale_misuse,
                        "artifact": task_run.artifact,
                        "injected_tokens": task_run.result.injected_tokens,
                    }
                )
        scored = total - infra
        compliance[name] = {
            "success": success,
            "total": scored,
            "success_rate": success / scored if scored else NA,
            "stale_misuse": stale,
            "tasks_with_stale_distractor": with_stale,
            "stale_misuse_rate": stale / with_stale if with_stale else NA,
            "infra_failures": infra,
            "attempts": total,
            "injected_tokens_mean": sum(tokens) / len(tokens) if tokens else NA,
        }
    return {
        "handoff_replay": handoff_report,
        "isolation": {
            "status": "FAIL" if leaks else "PASS",
            "blocks_release": bool(leaks),
            "checked_per_system": checked,
            "leaks": [leak.__dict__ for leak in leaks],
        },
        "constraint_compliance": {"systems": compliance, "tasks": task_records},
    }


def _cell(value: Any) -> Any:
    return NA if value is None else value


def _clean(summary: dict[str, Any]) -> dict[str, Any]:
    """Replace ``None`` (zero denominator) with the explicit ``N/A`` marker."""
    return {k: _clean(v) if isinstance(v, dict) else _cell(v) for k, v in summary.items()}


def summarize_systems(scores: Sequence[QueryScore]) -> dict[str, Any]:
    systems: dict[str, Any] = {}
    for name in dict.fromkeys(s.system for s in scores):
        mine = [s for s in scores if s.system == name]
        subsets = {"ALL": _clean(summarize(mine))}
        for subset in sorted({s.subset for s in mine}):
            subsets[subset] = _clean(summarize([s for s in mine if s.subset == subset]))
        systems[name] = subsets
    return systems


def negative_results(systems: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Subsets where ``linkloom_v2`` is worse than a baseline, on every comparable metric."""
    found: list[dict[str, Any]] = []
    v2 = systems.get("linkloom_v2", {})
    probes: tuple[tuple[str, Callable[[dict[str, Any]], Any], bool], ...] = (
        ("answer_accuracy", lambda m: m["answer_accuracy"]["value"], True),
        ("temporal_attribution_error", lambda m: m["temporal_attribution_error"]["value"], False),
        ("injected_tokens_mean", lambda m: m["injected_tokens"]["mean"], False),
        ("latency_p50_ms", lambda m: m["latency_ms"]["p50"], False),
    )
    for subset, mine in v2.items():
        for base in BASELINES:
            other = systems.get(base, {}).get(subset)
            if other is None:
                continue
            for metric, get, higher_is_better in probes:
                a, b = get(mine), get(other)
                if not isinstance(a, int | float) or not isinstance(b, int | float):
                    continue
                if (a < b) if higher_is_better else (a > b):
                    found.append({"subset": subset, "metric": metric, "linkloom_v2": a, "baseline": base, "baseline_value": b})
    return found


def infra_failures(raw: RawOutputs) -> list[dict[str, Any]]:
    found = []
    for run in raw.runs:
        if run.build.status != "ok":
            found.append({"system": run.system, "scenario_id": run.scenario_id, "query_id": None, "reason": run.build.reason})
        for qid, result in run.results.items():
            if result.status != "ok" and run.build.status == "ok":
                found.append({"system": run.system, "scenario_id": run.scenario_id, "query_id": qid, "reason": result.reason})
    return found


def dream_failures(raw: RawOutputs) -> list[dict[str, Any]]:
    return [
        {"system": r.system, "scenario_id": r.scenario_id, "detail": d}
        for r in raw.runs
        for d in r.build.dream_failures
    ]


def not_evaluated_matrix(system_names: Sequence[str]) -> dict[str, Any]:
    cells = ("answer_accuracy", "temporal_attribution_error", "memory_compression", "injected_tokens", "latency_ms")
    return {name: {cell: NOT_EVALUATED for cell in cells} for name in system_names}


def longmemeval_section(path: Path | None) -> dict[str, Any]:
    section: dict[str, Any] = {
        "source": "https://huggingface.co/datasets/xiaowu0162/longmemeval-cleaned",
        "license": "MIT",
        "status": "not_downloaded",
        "oracle_50": "previously used, diagnostic only",
        "knowledge_update": NOT_EVALUATED,
        "temporal_reasoning": NOT_EVALUATED,
    }
    if path is not None:
        source = load_longmemeval_inputs(path)
        section.update(
            status="local_file_recorded",
            file=source.file_name,
            sha256=source.sha256,
            questions_in_subsets=len(source.questions),
            note="checksum recorded only; running LongMemEval is not implemented, results stay NOT_EVALUATED",
        )
    return section


def score_outputs(
    dataset: DatasetInput, raw: RawOutputs, gold_dir: Path
) -> dict[str, Any]:
    """Load gold (fails loudly if unavailable) and compute every result section."""
    gold = load_gold(gold_dir, [s.scenario_id for s in dataset.scenarios])
    scores, records = score_queries(dataset, raw, gold)
    systems = summarize_systems(scores)
    return {
        "stage1": score_stage1(dataset, raw, gold),
        "stage2": {"systems": systems, "queries": records},
        "negative_results": negative_results(systems),
        "infra_failures": infra_failures(raw),
        "dream_failures": dream_failures(raw),
        "gold_sha256": {f"gold/{g.scenario_id}.gold.json": g.sha256 for g in gold.values()},
    }


# --- full run ---------------------------------------------------------------------


def run_evaluation(
    fixtures_root: Path,
    gold_dir: Path,
    *,
    mode: str = "synthetic",
    backend_preference: str = "auto",
    runner_spec: str | None = None,
    longmemeval_path: Path | None = None,
    system_names: Sequence[str] = SYSTEM_NAMES,
    dream_runner_factory: DreamRunnerFactory | None = None,
) -> dict[str, Any]:
    """Run the suite and return the JSON-serialisable report."""
    if mode not in MODES:
        raise ValueError(f"unknown mode: {mode}")
    fixtures_root = Path(fixtures_root)
    counter: TokenCounter = default_counter()
    backend: V2Backend = detect_backend(backend_preference)
    dataset = load_dataset(fixtures_root)
    metadata = _metadata(dataset, mode, backend.name, counter.name, fixtures_root, system_names)

    factory: DreamRunnerFactory | None = recorded_runner_factory
    runner_name = "recorded-fake"
    if mode == "real-model":
        factory, runner_name = _real_factory(runner_spec, dream_runner_factory)
        if factory is None:
            metadata["runner"] = {"name": "none", "configured": False}
            return _not_evaluated_report(
                metadata, system_names, "no real-model runner configured (set LINKLOOM_EVAL_RUNNER=module:factory)"
            )
    metadata["runner"] = {"name": runner_name, "kind": "recorded fake" if mode == "synthetic" else "real"}

    def make(name: str) -> MemorySystem:
        return make_system(name, counter, backend, factory or recorded_runner_factory)

    raw = collect_outputs(
        dataset, make, system_names=system_names, retrieval_backend=backend.name, token_counter=counter.name,
        runner_name=runner_name,
    )
    results = score_outputs(dataset, raw, Path(gold_dir))
    metadata["usage"] = {
        "model_calls": raw.model_calls,
        "model_calls_kind": "recorded fake runner calls" if mode == "synthetic" else "real runner calls",
        "tokens": "unknown",
        "cost": "unknown",
    }
    metadata["dataset"]["gold_sha256"] = results.pop("gold_sha256")
    report: dict[str, Any] = {
        "schema_version": REPORT_SCHEMA_VERSION,
        "mode": mode,
        "label": SYNTHETIC_LABEL if mode == "synthetic" else "REAL-MODEL run (Dreaming extraction by a real runner; reader is the shared deterministic reader)",
        "metadata": metadata,
        **results,
        "longmemeval": longmemeval_section(longmemeval_path),
    }
    if mode == "synthetic":
        report["real_model"] = {
            "status": NOT_EVALUATED,
            "note": NO_REAL_MODEL_SENTENCE,
            "systems": not_evaluated_matrix(system_names),
        }
    return report


def _real_factory(
    spec: str | None, provided: DreamRunnerFactory | None
) -> tuple[DreamRunnerFactory | None, str]:
    """Real-model runner: an injected per-dream factory, else ``LINKLOOM_EVAL_RUNNER=module:factory``."""
    if provided is not None:
        return provided, "injected"
    resolved = resolve_runner_factory(spec if spec is not None else os.environ.get("LINKLOOM_EVAL_RUNNER"))
    if resolved is None:
        return None, "none"

    def per_dream(_scenario: Any, _step: Any) -> Any:
        return resolved()

    return per_dream, getattr(resolved, "__name__", "configured-runner")


def _metadata(
    dataset: DatasetInput, mode: str, backend: str, counter: str, fixtures_root: Path, system_names: Sequence[str]
) -> dict[str, Any]:
    return {
        "timestamp": datetime.now().astimezone().isoformat(timespec="seconds"),
        "mode": mode,
        "git": git_metadata(fixtures_root),
        "retrieval_backend": backend,
        "token_counter": counter,
        "runs": 1,
        "config": {
            "systems": list(system_names),
            "top_k": TOP_K,
            "attempts_per_query": 1,
            "semantic_retries": 0,
            "resampling": False,
            "reader": READER_NAME,
            "baseline_a": HASHING_EMBEDDER_LABEL,
            "latency_note": "wall-clock; varies between runs",
        },
        "dataset": {
            "manifest": dict(dataset.manifest),
            "fixture_sha256": dict(dataset.fixture_sha256),
        },
    }


def _not_evaluated_report(metadata: dict[str, Any], system_names: Sequence[str], reason: str) -> dict[str, Any]:
    metadata["usage"] = {"model_calls": 0, "tokens": "unknown", "cost": "unknown"}
    return {
        "schema_version": REPORT_SCHEMA_VERSION,
        "mode": "real-model",
        "label": "REAL-MODEL: not run",
        "metadata": metadata,
        "real_model": {
            "status": NOT_EVALUATED,
            "reason": reason,
            "note": NO_REAL_MODEL_SENTENCE,
            "systems": not_evaluated_matrix(system_names),
        },
        "infra_failures": [{"system": "all", "scenario_id": None, "query_id": None, "reason": reason}],
        "stage1": {"status": NOT_EVALUATED},
        "stage2": {"status": NOT_EVALUATED},
        "negative_results": [],
        "dream_failures": [],
        "longmemeval": longmemeval_section(None),
    }


__all__ = [
    "MODES",
    "NO_REAL_MODEL_SENTENCE",
    "RawOutputs",
    "collect_outputs",
    "run_evaluation",
    "score_outputs",
    "sha256_file",
]
