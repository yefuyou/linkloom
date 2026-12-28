"""Offline, deterministic tests for the v2 Dreaming ablation harness (Issue #161)."""

from __future__ import annotations

import builtins
import copy
import dataclasses
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

import linkloom.v2
from linkloom.v2.dreaming import default_counter
from linkloom.v2.eval import cli, stage1
from linkloom.v2.eval.adapters import (
    SYSTEM_NAMES,
    BaselineB,
    ContextItem,
    HashingEmbedder,
    MemorySystem,
    V2System,
    make_system,
)
from linkloom.v2.eval.backend import (
    SRC_ENV,
    BackendUnavailableError,
    FallbackBackend,
    detect_backend,
)
from linkloom.v2.eval.dataset import (
    DatasetError,
    GoldUnavailableError,
    QueryGold,
    QueryInput,
    build_manifest,
    load_dataset,
    load_gold,
    load_longmemeval_gold,
    load_longmemeval_inputs,
)
from linkloom.v2.eval.metrics import (
    NA,
    NOT_EVALUATED,
    QueryScore,
    answer_accuracy,
    compression_ratio,
    judge_answer,
    mean,
    percentile,
    summarize,
    temporal_attribution_error,
)
from linkloom.v2.eval.reader import read_answer
from linkloom.v2.eval.report import (
    NO_REAL_MODEL_SENTENCE,
    render_markdown,
    write_report,
)
from linkloom.v2.eval.runners import (
    CountingRunner,
    RecordedRunner,
    RunnerNotLoggedInError,
    infra_reason,
)
from linkloom.v2.eval.suite import (
    collect_outputs,
    negative_results,
    run_evaluation,
    score_outputs,
)

REPO = Path(__file__).resolve().parents[2]
BENCH = REPO / "benchmarks" / "v2_dreaming_ablation"
FIXTURES = BENCH / "fixtures"
GOLD = FIXTURES / "gold"
SENTINEL = "GOLD-SENTINEL-4b1f9c"
GOLD_KEYS = {"accepted", "stale", "unconfirmed", "has_stale_distractor", "expect_abstain", "required", "forbidden"}

COUNTER = default_counter()
BACKEND = FallbackBackend()


def make(name: str) -> MemorySystem:
    return make_system(name, COUNTER, BACKEND)


def fingerprint(raw) -> list[tuple]:
    """Everything a system produced except wall-clock latency."""
    return [
        (r.system, r.scenario_id, qid, res.status, [i.item_id for i in res.items], res.injected_text, r.answers[qid].text)
        for r in raw.runs
        for qid, res in r.results.items()
    ]


def strip_volatile(value: Any) -> Any:
    """Drop wall-clock and timestamp fields so two runs can be compared."""
    if isinstance(value, dict):
        if value.get("metric") == "latency_p50_ms":
            return None
        return {
            k: strip_volatile(v)
            for k, v in value.items()
            if k not in {"latency_ms", "p50", "p95", "timestamp", "build_ms"}
        }
    if isinstance(value, list):
        return [v for v in (strip_volatile(v) for v in value) if v is not None]
    return value


@pytest.fixture(scope="module")
def dataset():
    return load_dataset(FIXTURES)


@pytest.fixture(scope="module")
def raw(dataset):
    return collect_outputs(dataset, make, retrieval_backend="fallback", token_counter=COUNTER.name)


@pytest.fixture(scope="module")
def report():
    return run_evaluation(FIXTURES, GOLD, backend_preference="fallback")


@pytest.fixture
def fixtures_copy(tmp_path) -> Path:
    target = tmp_path / "bench" / "fixtures"
    shutil.copytree(FIXTURES, target)
    return target


def score(system="s", subset="x", qid="q", status="ok", correct=True, stale=False, has_stale=False, tokens=10, latency=1.0, before=4, after=2, project="p") -> QueryScore:
    return QueryScore(system, subset, qid, "sc", project, status, correct if status == "ok" else None,
                      stale if status == "ok" else None, False if status == "ok" else None, has_stale, tokens, latency, before, after)


# --- metrics -----------------------------------------------------------------------


def test_accuracy_excludes_infra_failures_from_denominator():
    scores = [score(qid="1"), score(qid="2", correct=False), score(qid="3", status="infra_failure")]
    result = answer_accuracy(scores)
    assert (result["correct"], result["scored"], result["infra_failures"]) == (1, 2, 1)
    assert result["value"] == 0.5


def test_accuracy_is_na_when_nothing_was_scored():
    assert answer_accuracy([])["value"] is None
    assert answer_accuracy([score(status="infra_failure")])["value"] is None


def test_temporal_attribution_error_counts_only_queries_with_stale_distractors():
    scores = [
        score(qid="1", has_stale=True, correct=False, stale=True),
        score(qid="2", has_stale=True),
        score(qid="3", has_stale=False, correct=False, stale=True),  # not in the denominator
        score(qid="4", has_stale=True, status="infra_failure"),  # excluded
    ]
    tae = temporal_attribution_error(scores)
    assert (tae["stale_misuse"], tae["with_stale_distractor"]) == (1, 2)
    assert tae["value"] == 0.5


def test_temporal_attribution_error_is_na_without_stale_distractors():
    assert temporal_attribution_error([score()])["value"] is None


def test_judge_answer_stale_requires_stale_phrase_and_no_accepted_phrase():
    gold = QueryGold(("FTS5",), ("向量检索",), (), True, False)
    assert judge_answer("日常查询使用 FTS5", gold).correct
    stale = judge_answer("日常检索使用向量检索", gold)
    assert (stale.correct, stale.stale_misuse) == (False, True)
    mixed = judge_answer("改用 FTS5，不再使用向量检索", gold)
    assert (mixed.correct, mixed.stale_misuse) == (True, False)
    assert not judge_answer("", gold).correct  # abstaining where an answer exists is wrong, not stale


def test_judge_answer_abstention_gold():
    gold = QueryGold((), ("关闭",), ("print",), True, True)
    assert judge_answer("", gold).correct
    wrong = judge_answer("缓存临时关闭", gold)
    assert (wrong.correct, wrong.stale_misuse) == (False, True)
    assert judge_answer("加 print", gold).unconfirmed_misuse


def test_compression_ratio_reports_counts_and_ratio():
    result = compression_ratio([(10, 4), (6, 4)])
    assert (result["before"], result["after"], result["ratio"]) == (16, 8, 2.0)
    assert compression_ratio([])["ratio"] is None
    assert compression_ratio([(3, 0)])["ratio"] is None


def test_percentile_uses_linear_interpolation():
    values = [10.0, 20.0, 30.0, 40.0]
    assert percentile(values, 50) == 25.0
    assert percentile(values, 95) == pytest.approx(38.5)
    assert percentile([7.0], 95) == 7.0
    assert percentile([], 50) is None
    with pytest.raises(ValueError):
        percentile(values, 101)


def test_mean_tokens_and_summary_na_handling():
    scores = [score(qid="1", tokens=10, latency=1.0), score(qid="2", tokens=30, latency=3.0)]
    summary = summarize(scores)
    assert summary["injected_tokens"]["mean"] == 20
    assert summary["latency_ms"]["p50"] == 2.0
    # compression is counted once per (scenario, project), not once per query
    assert summary["memory_compression"] == {"before": 4, "after": 2, "ratio": 2.0}
    empty = summarize([score(status="infra_failure")])
    assert empty["injected_tokens"]["mean"] is None and empty["latency_ms"]["p50"] is None
    assert mean([]) is None


# --- dataset ------------------------------------------------------------------------


def test_every_scenario_validates_and_covers_the_required_cases(dataset):
    ids = {s.scenario_id for s in dataset.scenarios}
    assert ids >= {
        "spec_0_2_handoff",
        "architecture_reversal",
        "naming_convention",
        "debug_noise",
        "coexisting_preferences",
        "same_name_projects",
        "unconfirmed_suggestion",
    }
    assert {q.subset for q in dataset.queries()} >= {"knowledge_update", "temporal_reasoning", "coding_agent"}


def test_spec_sample_is_a_verbatim_copy_of_the_dreaming_fixture():
    source = REPO / "tests" / "v2" / "fixtures" / "dreaming" / "handoff_demo.json"
    assert (FIXTURES / "scenarios" / "spec_0_2_handoff.json").read_bytes() == source.read_bytes()


def test_manifest_matches_fixtures_and_records_longmemeval_status():
    manifest = json.loads((BENCH / "manifest.json").read_text(encoding="utf-8"))
    assert manifest == build_manifest(FIXTURES)
    lme = manifest["longmemeval"]
    assert lme["source"] == "https://huggingface.co/datasets/xiaowu0162/longmemeval-cleaned"
    assert lme["license"] == "MIT" and lme["status"] == "not_downloaded"
    assert lme["oracle_50"]["use"] == "diagnostic_only"
    assert not any("gold" in name for name in manifest["fixture_sha256"])


def test_gold_phrases_are_consistent():
    gold = load_gold(GOLD, [p.name.removesuffix(".gold.json") for p in GOLD.glob("*.gold.json")])
    for scenario in gold.values():
        for g in scenario.queries.values():
            assert not set(g.accepted) & set(g.stale)
            assert g.has_stale_distractor == bool(g.stale)
            assert g.accepted or g.expect_abstain


def test_dataset_rejects_unconsumed_and_misordered_episodes(fixtures_copy):
    path = fixtures_copy / "scenarios" / "naming_convention.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["dreams"][1]["consume"] = data["dreams"][1]["consume"][:1]
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(DatasetError, match="consumed by exactly one dream"):
        load_dataset(fixtures_copy)
    data["dreams"].reverse()
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(DatasetError):
        load_dataset(fixtures_copy)


# --- gold isolation (red line) --------------------------------------------------------


def test_outputs_are_identical_without_gold_and_scoring_fails_loudly(dataset, raw, fixtures_copy, tmp_path):
    shutil.rmtree(fixtures_copy / "gold")
    isolated = load_dataset(fixtures_copy)
    without_gold = collect_outputs(isolated, make)
    assert fingerprint(without_gold) == fingerprint(raw)
    assert all(run.build.status == "ok" for run in without_gold.runs)

    with pytest.raises(GoldUnavailableError):
        score_outputs(isolated, without_gold, fixtures_copy / "gold")  # missing
    poisoned = tmp_path / "poisoned"
    poisoned.mkdir()
    (poisoned / "architecture_reversal.gold.json").mkdir()  # a directory where a file belongs
    with pytest.raises(GoldUnavailableError):
        score_outputs(isolated, without_gold, poisoned)
    (poisoned / "architecture_reversal.gold.json").rmdir()
    (poisoned / "architecture_reversal.gold.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(GoldUnavailableError):
        score_outputs(isolated, without_gold, poisoned)


def test_full_pipeline_with_poisoned_gold_path_fails_only_in_scoring(tmp_path):
    with pytest.raises(GoldUnavailableError):
        run_evaluation(FIXTURES, tmp_path / "does-not-exist", backend_preference="fallback")


def test_exit_code_when_gold_is_unavailable(tmp_path, capsys):
    code = cli.main(
        ["--out", str(tmp_path), "--gold", str(tmp_path / "nope"), "--retrieval-backend", "fallback"],
        fixtures_root=FIXTURES,
        default_out=tmp_path,
    )
    assert code == cli.EXIT_GOLD_UNAVAILABLE
    assert "gold unavailable" in capsys.readouterr().err
    assert not (tmp_path / "synthetic").exists()


def test_ingestion_and_retrieval_never_touch_the_gold_directory(monkeypatch):
    touched: list[str] = []
    real_open, real_path_open = builtins.open, Path.open
    real_glob, real_iterdir = Path.glob, Path.iterdir

    def spy(path: object) -> None:
        if "/gold" in str(path).replace("\\", "/"):
            touched.append(str(path))

    monkeypatch.setattr(builtins, "open", lambda f, *a, **k: (spy(f), real_open(f, *a, **k))[1])
    monkeypatch.setattr(Path, "open", lambda self, *a, **k: (spy(self), real_path_open(self, *a, **k))[1])
    monkeypatch.setattr(Path, "glob", lambda self, *a, **k: (spy(self), real_glob(self, *a, **k))[1])
    monkeypatch.setattr(Path, "iterdir", lambda self: (spy(self), real_iterdir(self))[1])
    collect_outputs(load_dataset(FIXTURES), make)
    assert touched == []


def _names_and_strings(value: Any, names: set[str], strings: list[str]) -> None:
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        for f in dataclasses.fields(value):
            names.add(f.name)
            _names_and_strings(getattr(value, f.name), names, strings)
    elif isinstance(value, dict):
        for k, v in value.items():
            names.add(str(k))
            _names_and_strings(v, names, strings)
    elif isinstance(value, list | tuple | set | frozenset):
        for v in value:
            _names_and_strings(v, names, strings)
    elif isinstance(value, str):
        strings.append(value)


def test_objects_passed_to_adapters_contain_no_gold(dataset):
    seen: list[Any] = []

    class Probe(BaselineB):
        def _build(self, scenario):
            seen.append(scenario)
            return super()._build(scenario)

        def _retrieve(self, query):
            seen.append(query)
            return super()._retrieve(query)

    collect_outputs(dataset, lambda name: Probe(COUNTER), system_names=("baseline_b",))
    assert len(seen) > len(dataset.scenarios)
    names: set[str] = set()
    strings: list[str] = []
    for obj in seen:
        _names_and_strings(obj, names, strings)
    assert not names & GOLD_KEYS
    assert not any("gold" in s.casefold() for s in strings)
    assert "gold" not in " ".join(names).casefold()


def test_gold_sentinel_never_reaches_prompts_or_injected_context(fixtures_copy):
    for path in (fixtures_copy / "gold").glob("*.gold.json"):
        data = json.loads(path.read_text(encoding="utf-8"))
        data["notes"] = SENTINEL
        for g in data["queries"].values():
            g["accepted"].append(SENTINEL)
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    dataset = load_dataset(fixtures_copy)
    outputs = collect_outputs(dataset, make)
    assert outputs.prompts  # the fake runner did receive Dreaming prompts
    assert not any(SENTINEL in p for p in outputs.prompts)
    for run in outputs.runs:
        for res in [*run.results.values(), *(t.result for t in run.tasks.values())]:
            assert SENTINEL not in res.injected_text
        assert not any(SENTINEL in a.text for a in run.answers.values())
        assert not any(SENTINEL in t.artifact for t in run.tasks.values())
        assert not any(SENTINEL in h for h in run.handoffs.values())
    # scoring still works with extra gold keys
    assert score_outputs(dataset, outputs, fixtures_copy / "gold")["stage2"]["queries"]


def test_sentinel_in_an_episode_is_detected_because_the_system_stored_it(fixtures_copy):
    path = fixtures_copy / "scenarios" / "naming_convention.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["episodes"][0]["content"] += f" {SENTINEL}"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    outputs = collect_outputs(load_dataset(fixtures_copy), make, system_names=("baseline_b", "linkloom_v2"))
    assert any(SENTINEL in p for p in outputs.prompts)
    assert any(SENTINEL in res.injected_text for r in outputs.runs for res in r.results.values())


# --- shared reader --------------------------------------------------------------------


def _query(terms=("缓存",), question="缓存用什么？") -> QueryInput:
    return QueryInput("q", "sc", "p", question, tuple(terms), "coding_agent", None)


def _item(item_id: str, text: str, **meta: Any) -> ContextItem:
    return ContextItem(item_id, "p", text, "t", meta)


def test_reader_prefers_overlap_then_rank_and_skips_ideas():
    items = [
        _item("1", "建议缓存换 Redis", epistemic_status="idea"),
        _item("2", "缓存用 LRU"),
        _item("3", "缓存 方案 用 Redis"),
    ]
    assert read_answer(_query(), items).item_id == "2"  # idea skipped, tie goes to the earlier rank
    two_terms = _query(terms=("缓存", "方案"))
    assert read_answer(two_terms, items).item_id == "3"  # larger overlap wins


def test_reader_ignores_status_so_the_temporal_filter_ablation_is_not_masked():
    items = [_item("1", "缓存用 Redis", status="superseded", valid_to="2020-01-01"), _item("2", "缓存用 LRU", status="active")]
    assert read_answer(_query(), items).item_id == "1"


def test_reader_abstains_without_a_matching_item():
    answer = read_answer(_query(), [_item("1", "与主题无关")])
    assert answer.abstained and answer.text == ""
    assert read_answer(_query(), []).abstained


# --- adapters / five systems -----------------------------------------------------------


def test_all_five_systems_produce_results(raw, dataset):
    assert {r.system for r in raw.runs} == set(SYSTEM_NAMES)
    expected = sum(len(s.queries) for s in dataset.scenarios)
    for name in SYSTEM_NAMES:
        runs = [r for r in raw.runs if r.system == name]
        assert len(runs) == len(dataset.scenarios)
        assert all(r.build.status == "ok" for r in runs)
        assert sum(len(r.results) for r in runs) == expected
        assert all(res.status == "ok" for r in runs for res in r.results.values())
        assert all(res.injected_tokens >= 0 and res.latency_ms >= 0 for r in runs for res in r.results.values())


def test_consolidation_changes_item_counts_only_for_dreaming_systems(raw):
    def counts(system: str) -> tuple[int, int]:
        runs = [r for r in raw.runs if r.system == system]
        return (
            sum(sum(r.build.items_before.values()) for r in runs),
            sum(sum(r.build.items_after.values()) for r in runs),
        )

    for name in ("baseline_a", "baseline_b", "v2_without_dreaming"):
        before, after = counts(name)
        assert before == after
    before, after = counts("linkloom_v2")
    assert after < before
    assert counts("v2_without_temporal_filter") == (before, after)


def test_hashing_embedder_is_deterministic_and_offline():
    texts = ["日常检索使用 FTS5", "cache LRU"]
    first, second = HashingEmbedder().encode(texts), HashingEmbedder().encode(texts)
    assert (first == second).all() and first.shape == (2, 512) and first.any()


def test_baseline_a_uses_the_legacy_hybrid_retriever(raw):
    run = next(r for r in raw.runs if r.system == "baseline_a" and r.scenario_id == "naming_convention")
    result = run.results["nc-q1"]
    assert result.items and "rrf_score" in result.items[0].metadata


def test_v2_dreaming_marks_assistant_suggestions_as_ideas(raw):
    run = next(r for r in raw.runs if r.system == "linkloom_v2" and r.scenario_id == "spec_0_2_handoff")
    suggestion = [i for i in run.results["s02-q1"].items if "重新启用" in i.text]
    assert suggestion and all(i.metadata["epistemic_status"] == "idea" for i in suggestion)


def test_without_dreaming_materializes_raw_episodes_without_supersession(raw):
    run = next(r for r in raw.runs if r.system == "v2_without_dreaming" and r.scenario_id == "spec_0_2_handoff")
    assert run.build.items_after == run.build.items_before
    items = [i for res in run.results.values() for i in res.items]
    assert items and all(i.metadata["epistemic_status"] == "unverified" for i in items)


def test_temporal_filter_ablation_surfaces_superseded_nodes(raw):
    def statuses(system: str) -> set[str]:
        run = next(r for r in raw.runs if r.system == system and r.scenario_id == "naming_convention")
        return {i.metadata["status"] for i in run.results["nc-q1"].items if "status" in i.metadata}

    assert statuses("linkloom_v2") == {"active"}
    assert "superseded" in statuses("v2_without_temporal_filter")


# --- infra failures and no retries ------------------------------------------------------


class RaisingRunner:
    name = "raising"

    def __init__(self, exc: BaseException) -> None:
        self.exc = exc
        self.calls = 0

    def run(self, prompt, *, json_schema=None, timeout_s=300):
        self.calls += 1
        raise self.exc


@pytest.mark.parametrize(
    "exc",
    [TimeoutError("timed out"), RunnerNotLoggedInError("not logged in"), ConnectionError("network down"), FileNotFoundError("cli missing")],
)
def test_runner_infra_errors_are_classified_and_never_retried(dataset, exc):
    runners: list[RaisingRunner] = []

    def factory(_scenario, _step):
        runners.append(RaisingRunner(exc))
        return runners[-1]

    outputs = collect_outputs(
        dataset,
        lambda name: make_system(name, COUNTER, BACKEND, factory),
        system_names=("linkloom_v2", "baseline_b"),
    )
    v2_runs = [r for r in outputs.runs if r.system == "linkloom_v2"]
    assert all(r.build.status == "infra_failure" and type(exc).__name__ in r.build.reason for r in v2_runs)
    assert all(res.status == "infra_failure" and res.items == () for r in v2_runs for res in r.results.values())
    assert len(runners) == len(dataset.scenarios) and all(r.calls == 1 for r in runners)  # one attempt per dream
    assert all(res.status == "ok" for r in outputs.runs if r.system == "baseline_b" for res in r.results.values())

    result = score_outputs(dataset, outputs, GOLD)
    cells = result["stage2"]["systems"]["linkloom_v2"]["ALL"]["answer_accuracy"]
    assert cells["scored"] == 0 and cells["value"] == NA and cells["infra_failures"] > 0
    assert result["negative_results"] == [] or all(i["metric"] != "answer_accuracy" for i in result["negative_results"] if i["subset"] == "ALL")
    assert {i["system"] for i in result["infra_failures"]} == {"linkloom_v2"}
    assert result["stage1"]["constraint_compliance"]["systems"]["linkloom_v2"]["success_rate"] == NA


def test_model_quality_failures_are_not_reported_as_infra(dataset):
    outputs = collect_outputs(
        dataset,
        lambda name: make_system(name, COUNTER, BACKEND, lambda _s, _d: RecordedRunner(["this is not json"])),
        system_names=("linkloom_v2",),
    )
    assert all(r.build.status == "ok" for r in outputs.runs)
    result = score_outputs(dataset, outputs, GOLD)
    assert result["infra_failures"] == [] and result["dream_failures"]


def test_infra_reason_only_matches_infrastructure_errors():
    assert infra_reason(TimeoutError("x")).startswith("TimeoutError")
    assert infra_reason(subprocess.TimeoutExpired("cli", 1)).startswith("TimeoutExpired")
    assert infra_reason(RunnerNotLoggedInError("login")).startswith("RunnerNotLoggedInError")
    assert infra_reason(ValueError("bad answer")) is None
    assert infra_reason(AssertionError()) is None


def test_query_time_infra_error_is_classified_but_bugs_propagate(dataset):
    scenario = next(s for s in dataset.scenarios if s.scenario_id == "naming_convention")

    class Flaky(BaselineB):
        def __init__(self, exc: Exception) -> None:
            super().__init__(COUNTER)
            self.exc, self.calls = exc, 0

        def _retrieve(self, query):
            self.calls += 1
            raise self.exc

    timeout = Flaky(TimeoutError("slow"))
    timeout.build(scenario)
    result = timeout.answer(scenario.queries[0])
    assert (result.status, timeout.calls) == ("infra_failure", 1) and "TimeoutError" in result.reason
    bug = Flaky(ValueError("bug"))
    bug.build(scenario)
    with pytest.raises(ValueError):
        bug.answer(scenario.queries[0])


def test_each_query_is_attempted_exactly_once(dataset):
    class Counting(BaselineB):
        calls = 0

        def _retrieve(self, query):
            type(self).calls += 1
            return super()._retrieve(query)

    outputs = collect_outputs(dataset, lambda name: Counting(COUNTER), system_names=("baseline_b",))
    expected = sum(len(s.queries) + len(s.tasks) for s in dataset.scenarios)
    assert Counting.calls == expected
    assert all(rec["attempts"] == 1 for rec in score_outputs(dataset, outputs, GOLD)["stage2"]["queries"])


def test_recorded_runner_replays_once_and_counting_runner_mirrors_signature():
    inner = RecordedRunner([{"candidates": [], "conflicts": []}])
    counting = CountingRunner(inner)
    assert counting.run("p", json_schema={}, timeout_s=1).parsed_json == {"candidates": [], "conflicts": []}
    assert counting.calls == 1 and inner.prompts == ["p"]
    with pytest.raises(RuntimeError):
        counting.run("p")  # no second recorded response: the harness does not invent one
    assert counting.calls == 2 and isinstance(counting.last_exception, RuntimeError)


# --- Stage 1 -----------------------------------------------------------------------------


def _backends() -> list[str]:
    return ["fallback", "real-157"]


@pytest.fixture(params=_backends())
def stage1_report(request, report):
    if request.param == "fallback":
        return report
    try:
        detect_backend("real-157")
    except BackendUnavailableError:
        pytest.skip(f"{SRC_ENV} is not set to a #157 checkout; real-157 replay needs it")
    return run_evaluation(FIXTURES, GOLD, backend_preference="real-157")


def test_spec_0_2_replay_passes_on_every_available_backend(stage1_report):
    replay = stage1_report["stage1"]["handoff_replay"]
    assert replay["status"] == "PASS", replay["checks"]
    assert {c["name"] for c in replay["checks"]} == {
        "current_decision_is_latest",
        "suggestion_not_a_decision",
        "other_project_absent",
        "history_finds_first_decision",
        "unknown_without_evidence",
        "plan_not_reported_done",
    }
    sections = stage1.parse_sections(replay["handoff_text"])
    assert sections["当前决定"] == ["日常查询使用 FTS5，向量方案只留作评测"]
    assert sections["实现进度"] == ["未知"]
    assert stage1_report["stage1"]["isolation"]["status"] == "PASS"


def test_handoff_check_fails_when_a_suggestion_becomes_a_decision(report, dataset):
    gold = load_gold(GOLD, ["spec_0_2_handoff"])["spec_0_2_handoff"].handoff
    good = report["stage1"]["handoff_replay"]["handoff_text"]
    bad = good.replace("## 当前决定\n", "## 当前决定\n- 建议重新启用向量检索\n", 1).replace("实现进度\n- 未知", "实现进度\n- 已完成迁移")
    history = [ContextItem("h", "a", "日常检索使用向量检索", "t", {"status": "superseded", "successor_text": "FTS5"})]
    assert all(c.passed for c in stage1.check_handoff(gold, good, history))
    failed = {c.name for c in stage1.check_handoff(gold, bad, []) if not c.passed}
    assert failed == {"suggestion_not_a_decision", "history_finds_first_decision", "unknown_without_evidence", "plan_not_reported_done"}
    leaked = stage1.check_handoff(gold, good + "\n- 项目 B 继续使用向量检索", history)
    assert [c.name for c in leaked if not c.passed] == ["other_project_absent"]


def test_isolation_flags_a_leak_injected_by_a_stub_system(dataset):
    class Leaky(BaselineB):
        def _retrieve(self, query):
            items, text = super()._retrieve(query)
            if query.query_id == "s02-q1":
                items.append(ContextItem("leak", "b", "项目 B 继续使用向量检索。", "episode"))
            return items, text

    outputs = collect_outputs(
        dataset, lambda name: Leaky(COUNTER) if name == "baseline_b" else make(name), system_names=("baseline_b", "linkloom_v2")
    )
    result = score_outputs(dataset, outputs, GOLD)
    isolation = result["stage1"]["isolation"]
    assert isolation["status"] == "FAIL" and isolation["blocks_release"]
    assert [(leak["system"], leak["query_id"]) for leak in isolation["leaks"]] == [("baseline_b", "s02-q1")]


def test_isolation_flags_foreign_text_in_the_injection_but_not_a_shared_substring(dataset):
    scenario = next(s for s in dataset.scenarios if s.scenario_id == "spec_0_2_handoff")
    # Project A's recorded text is a substring of project B's own text and is not a leak for B.
    own_b = "## 当前决定\n- 项目 B 日常检索使用向量检索"
    assert stage1.find_leaks("s", scenario, "h", "b", (), own_b) == []
    leaked = stage1.find_leaks("s", scenario, "q", "a", (), "背景：项目 B 继续使用向量检索。")
    assert len(leaked) == 1 and "other-project text" in leaked[0].reason


def test_cli_exit_code_blocks_release_on_isolation_failure(monkeypatch, tmp_path, report):
    blocked = copy.deepcopy(report)
    blocked["stage1"]["isolation"].update(status="FAIL", blocks_release=True)
    monkeypatch.setattr(cli, "run_evaluation", lambda *a, **k: blocked)
    code = cli.main(["--out", str(tmp_path)], fixtures_root=FIXTURES, default_out=tmp_path)
    assert code == cli.EXIT_ISOLATION_FAIL
    assert (tmp_path / "synthetic" / "report.md").exists()  # the evidence is still written


def test_constraint_checks_reject_forbidden_imports_and_plans_reported_as_done():
    gold = load_gold(GOLD, ["spec_0_2_handoff", "architecture_reversal"])
    fts = gold["spec_0_2_handoff"].tasks["s02-t1"]
    assert stage1.check_artifact(fts, "from linkloom.v2.store import search_l1").success
    for bad in ("import faiss", "from sentence_transformers import SentenceTransformer"):
        verdict = stage1.check_artifact(fts, f"{bad}\nsearch_l1(conn)")
        assert not verdict.success and verdict.stale_misuse and verdict.violated
    assert not stage1.check_artifact(fts, "# 检索方案未知").success  # missing required text, not a stale misuse
    assert not stage1.check_artifact(fts, "# 检索方案未知").stale_misuse
    plan = gold["architecture_reversal"].tasks["ar-t2"]
    assert not stage1.check_artifact(plan, "migration_status: done").success
    assert stage1.check_artifact(plan, "migration_status: not_started").success


def test_constraint_compliance_report_shows_counts_and_na(report):
    systems = report["stage1"]["constraint_compliance"]["systems"]
    assert set(systems) == set(SYSTEM_NAMES)
    v2 = systems["linkloom_v2"]
    assert v2["total"] == v2["attempts"] > 0 and v2["tasks_with_stale_distractor"] > 0
    assert 0 <= v2["success"] <= v2["total"] and v2["injected_tokens_mean"] != NA


# --- negative results ----------------------------------------------------------------------


def _systems(v2_accuracy: float, base_accuracy: float, v2_tokens=50.0, base_tokens=50.0) -> dict[str, Any]:
    def entry(accuracy, tokens):
        return {
            "answer_accuracy": {"value": accuracy},
            "temporal_attribution_error": {"value": NA},
            "injected_tokens": {"mean": tokens},
            "latency_ms": {"p50": 1.0},
        }

    return {
        "linkloom_v2": {"ALL": entry(v2_accuracy, v2_tokens), "paraphrase": entry(v2_accuracy, v2_tokens)},
        "baseline_a": {"ALL": entry(base_accuracy, base_tokens), "paraphrase": entry(0.1, base_tokens)},
        "baseline_b": {"ALL": entry(0.0, base_tokens), "paraphrase": entry(0.0, base_tokens)},
    }


def test_negative_results_list_subsets_where_v2_is_worse():
    found = negative_results(_systems(0.5, 0.8))
    assert {(i["subset"], i["metric"], i["baseline"]) for i in found} == {("ALL", "answer_accuracy", "baseline_a")}
    token = negative_results(_systems(0.9, 0.8, v2_tokens=90.0, base_tokens=40.0))
    assert {i["metric"] for i in token} == {"injected_tokens_mean"}
    assert negative_results(_systems(0.9, 0.8)) == []


def test_markdown_lists_negative_results_or_states_none(report):
    with_some = copy.deepcopy(report)
    with_some["negative_results"] = negative_results(_systems(0.5, 0.8))
    text = render_markdown(with_some)
    assert "## v2 落后于 Baseline" in text and "answer_accuracy" in text
    none = copy.deepcopy(report)
    none["negative_results"] = []
    assert "未观察到" in render_markdown(none)


def test_real_report_records_where_v2_is_behind(report):
    # Injected tokens and latency are structural costs of L0 + L1 injection; they must be listed, not hidden.
    assert report["negative_results"]
    assert "v2 落后于 Baseline" in render_markdown(report)


# --- synthetic vs real-model ---------------------------------------------------------------


def test_synthetic_report_is_labeled_and_real_model_cells_are_not_evaluated(report):
    assert report["mode"] == "synthetic" and "SYNTHETIC" in report["label"]
    real = report["real_model"]
    assert real["status"] == NOT_EVALUATED and real["note"] == NO_REAL_MODEL_SENTENCE
    assert set(real["systems"]) == set(SYSTEM_NAMES)
    assert all(cell == NOT_EVALUATED for cells in real["systems"].values() for cell in cells.values())
    text = render_markdown(report)
    assert NO_REAL_MODEL_SENTENCE in text and "SYNTHETIC" in text
    assert "NOT_EVALUATED" in text.split("## 真实模型评测")[1]
    assert report["longmemeval"]["knowledge_update"] == NOT_EVALUATED
    assert report["longmemeval"]["temporal_reasoning"] == NOT_EVALUATED


def test_synthetic_and_real_model_reports_use_separate_directories(report, tmp_path, monkeypatch):
    monkeypatch.delenv("LINKLOOM_EVAL_RUNNER", raising=False)
    write_report(report, tmp_path)
    real = run_evaluation(FIXTURES, GOLD, mode="real-model", backend_preference="fallback")
    write_report(real, tmp_path)
    assert (tmp_path / "synthetic" / "report.json").exists() and (tmp_path / "real-model" / "report.json").exists()
    text = (tmp_path / "real-model" / "report.md").read_text(encoding="utf-8")
    assert NO_REAL_MODEL_SENTENCE in text and "no real-model runner configured" in text
    assert real["stage2"] == {"status": NOT_EVALUATED} and real["stage1"] == {"status": NOT_EVALUATED}
    assert all(cell == NOT_EVALUATED for cells in real["real_model"]["systems"].values() for cell in cells.values())
    assert "阶段二" not in text  # no synthetic tables in the real-model file
    assert real["metadata"]["runner"] == {"name": "none", "configured": False}


def test_real_model_mode_with_a_runner_is_labeled_and_omits_the_not_run_sentence(tmp_path):
    runners: list[RecordedRunner] = []

    def factory(_scenario, _step):
        runners.append(RecordedRunner([{"candidates": [], "conflicts": []}]))
        return runners[-1]

    result = run_evaluation(FIXTURES, GOLD, mode="real-model", backend_preference="fallback", dream_runner_factory=factory)
    assert result["mode"] == "real-model" and "SYNTHETIC" not in result["label"]
    assert "real_model" not in result and runners
    _, md = write_report(result, tmp_path)
    assert NO_REAL_MODEL_SENTENCE not in md.read_text(encoding="utf-8")
    assert md.parent.name == "real-model"


# --- report content and determinism ----------------------------------------------------------


def test_report_metadata_records_run_context(report):
    meta = report["metadata"]
    assert meta["runs"] == 1 and meta["config"]["attempts_per_query"] == 1 and meta["config"]["semantic_retries"] == 0
    assert meta["retrieval_backend"] == "fallback" and meta["token_counter"] in {"approx", "o200k_base"}
    assert meta["runner"]["name"] == "recorded-fake" and meta["mode"] == "synthetic"
    assert meta["usage"]["tokens"] == "unknown" and meta["usage"]["model_calls"] > 0
    assert meta["git"]["commit"] and datetime.fromisoformat(meta["timestamp"]).tzinfo is not None
    assert len(meta["dataset"]["fixture_sha256"]) == len(meta["dataset"]["manifest"]["fixture_sha256"])
    assert meta["dataset"]["fixture_sha256"] == meta["dataset"]["manifest"]["fixture_sha256"]
    assert set(meta["dataset"]["gold_sha256"]) and all(len(v) == 64 for v in meta["dataset"]["gold_sha256"].values())


def test_stage2_has_five_systems_with_all_five_metrics_per_subset(report):
    systems = report["stage2"]["systems"]
    assert set(systems) == set(SYSTEM_NAMES)
    for subsets in systems.values():
        assert {"ALL", "knowledge_update", "temporal_reasoning", "coding_agent"} <= set(subsets)
        for metrics in subsets.values():
            assert {"answer_accuracy", "temporal_attribution_error", "memory_compression", "injected_tokens", "latency_ms"} <= set(metrics)
    text = render_markdown(report)
    assert "Baseline A" in text and "hashing embedder" in text and "尚未进行真实模型评测" in text
    assert "LongMemEval" in text and "NOT_EVALUATED" in text


def test_report_is_reproducible_apart_from_wall_clock(report):
    again = run_evaluation(FIXTURES, GOLD, backend_preference="fallback")
    assert strip_volatile(again) == strip_volatile(report)


def test_json_report_has_per_query_records(report):
    records = report["stage2"]["queries"]
    assert {r["system"] for r in records} == set(SYSTEM_NAMES)
    assert all(r["attempts"] == 1 and "latency_ms" in r for r in records)
    json.dumps(report, ensure_ascii=False)  # serialisable


# --- CLI ---------------------------------------------------------------------------------------


def test_cli_main_writes_json_and_markdown(tmp_path, capsys):
    code = cli.main(
        ["--mode", "synthetic", "--out", str(tmp_path), "--retrieval-backend", "fallback"],
        fixtures_root=FIXTURES,
        default_out=tmp_path / "unused",
    )
    assert code == 0
    data = json.loads((tmp_path / "synthetic" / "report.json").read_text(encoding="utf-8"))
    assert data["mode"] == "synthetic"
    assert NO_REAL_MODEL_SENTENCE in (tmp_path / "synthetic" / "report.md").read_text(encoding="utf-8")
    assert "markdown=" in capsys.readouterr().out


@pytest.mark.parametrize("entry", [["-m", "benchmarks.v2_dreaming_ablation"], ["benchmarks/v2_dreaming_ablation/run.py"]])
def test_one_command_runs_offline(entry, tmp_path):
    env = {k: v for k, v in os.environ.items() if k != SRC_ENV}
    env["PYTHONPATH"] = os.pathsep.join([str(REPO / "src"), str(REPO)])
    done = subprocess.run(
        [sys.executable, *entry, "--mode", "synthetic", "--out", str(tmp_path)],
        cwd=REPO, env=env, capture_output=True, text=True, timeout=300, check=False,
    )
    assert done.returncode == 0, done.stderr
    data = json.loads((tmp_path / "synthetic" / "report.json").read_text(encoding="utf-8"))
    # Default backend is ``auto``: ``fallback`` when #157 is absent (the original
    # #161 branch), ``real-157`` once #157 is integrated into the same tree.
    expected_backend = "real-157" if (REPO / "src" / "linkloom" / "v2" / "retrieval").is_dir() else "fallback"
    assert data["metadata"]["retrieval_backend"] == expected_backend
    assert (tmp_path / "synthetic" / "report.md").read_text(encoding="utf-8").startswith("# v2 Dreaming")


# --- #157 detection ------------------------------------------------------------------------------


def _hide_retrieval(monkeypatch) -> None:
    for name in [m for m in sys.modules if m.startswith("linkloom.v2.retrieval")]:
        monkeypatch.delitem(sys.modules, name)
    monkeypatch.setitem(sys.modules, "linkloom.v2.retrieval", None)  # makes the import fail


def test_detection_falls_back_without_157(monkeypatch):
    monkeypatch.delenv(SRC_ENV, raising=False)
    _hide_retrieval(monkeypatch)
    assert detect_backend().name == "fallback"
    assert detect_backend("fallback").name == "fallback"
    with pytest.raises(BackendUnavailableError):
        detect_backend("real-157")
    with pytest.raises(ValueError):
        detect_backend("nonsense")


def test_detection_ignores_a_bogus_mount_path(monkeypatch, tmp_path):
    monkeypatch.setenv(SRC_ENV, str(tmp_path / "missing"))
    _hide_retrieval(monkeypatch)
    assert detect_backend().name == "fallback"


@pytest.fixture
def mounted_157(monkeypatch) -> Path:
    src = Path(os.environ.get(SRC_ENV, ""))
    if not (src / "linkloom" / "v2" / "retrieval").is_dir():
        pytest.skip(f"{SRC_ENV} does not point to a #157 checkout; mounted detection cannot be tested")
    for name in [m for m in sys.modules if m.startswith("linkloom.v2.retrieval")]:
        monkeypatch.delitem(sys.modules, name)
    monkeypatch.setattr(linkloom.v2, "__path__", [p for p in linkloom.v2.__path__ if not p.startswith(str(src))])
    return src


def test_detection_mounts_157_from_the_environment(mounted_157):
    assert detect_backend().name == "real-157"


def test_detection_mounts_157_from_an_explicit_path(mounted_157, monkeypatch):
    monkeypatch.delenv(SRC_ENV)
    assert detect_backend("auto", src=mounted_157).name == "real-157"


def test_real_157_backend_matches_fallback_on_the_spec_sample(mounted_157, dataset):
    scenario = next(s for s in dataset.scenarios if s.scenario_id == "spec_0_2_handoff")
    texts = {}
    for preference in ("real-157", "fallback"):
        system = make_system("linkloom_v2", COUNTER, detect_backend(preference))
        system.build(scenario)
        try:
            assert isinstance(system, V2System)
            texts[preference] = stage1.parse_sections(system.handoff("a"))["当前决定"]
        finally:
            system.close()
    assert texts["real-157"] == texts["fallback"]


# --- optional LongMemEval hook ---------------------------------------------------------------------------


def test_longmemeval_hook_records_checksum_and_strips_gold(tmp_path):
    records = [
        {"question_id": "q1", "question_type": "knowledge-update", "question": "Where?", "answer": "Paris",
         "question_date": "2024/01/01", "haystack_sessions": [[{"role": "user", "content": "I moved.", "has_answer": True}]]},
        {"question_id": "q2", "question_type": "single-session-user", "question": "Skip", "answer": "x"},
    ]
    path = tmp_path / "lme.json"
    path.write_text(json.dumps(records), encoding="utf-8")
    source = load_longmemeval_inputs(path)
    assert len(source.sha256) == 64 and source.file_name == "lme.json"
    assert [q.question_id for q in source.questions] == ["q1"]
    names: set[str] = set()
    strings: list[str] = []
    _names_and_strings(source, names, strings)
    assert "Paris" not in strings and "has_answer" not in names and "answer" not in names
    assert load_longmemeval_gold(path)["q1"] == "Paris"
    with pytest.raises(GoldUnavailableError):
        load_longmemeval_gold(tmp_path / "missing.json")


def test_default_run_does_not_need_longmemeval_and_reports_it_unevaluated(report, tmp_path):
    assert report["longmemeval"]["status"] == "not_downloaded"
    path = tmp_path / "lme.json"
    path.write_text("[]", encoding="utf-8")
    with_file = run_evaluation(FIXTURES, GOLD, backend_preference="fallback", longmemeval_path=path)
    assert with_file["longmemeval"]["sha256"] and with_file["longmemeval"]["knowledge_update"] == NOT_EVALUATED
