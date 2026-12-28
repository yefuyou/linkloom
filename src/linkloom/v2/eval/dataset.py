"""Dataset loading with structural gold isolation.

Two disjoint families of types and loaders live here:

* System-facing: ``ScenarioInput``, ``QueryInput``, ``TaskInput``. ``load_dataset``
  reads only ``scenarios/`` and ``queries/`` below the fixtures root. The
  resulting objects hold no gold field and no path to the gold directory.
* Gold: ``ScenarioGold`` and friends. ``load_gold`` is called only by the
  scoring stage, after every system has produced its outputs.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

SCENARIO_DIR = "scenarios"
QUERY_DIR = "queries"
GOLD_DIR = "gold"


class DatasetError(ValueError):
    """A fixture is malformed."""


class GoldUnavailableError(RuntimeError):
    """The scoring stage could not read gold data. Scoring must fail loudly."""


# --- system-facing types ------------------------------------------------------


@dataclass(frozen=True)
class EpisodeInput:
    project_id: str
    episode_id: str
    session_id: str
    actor: str
    occurred_at: str
    content: str


@dataclass(frozen=True)
class DreamStep:
    """A recorded (fake) model response and the episodes the dream consumes."""

    project_id: str
    consume: tuple[str, ...]
    response: Mapping[str, Any]


@dataclass(frozen=True)
class QueryInput:
    query_id: str
    scenario_id: str
    project_id: str
    question: str
    terms: tuple[str, ...]
    subset: str
    asked_at: str | None

    @property
    def retrieval_query(self) -> str:
        """The string every system retrieves with: query terms, else the question."""
        return " ".join(self.terms) if self.terms else self.question


@dataclass(frozen=True)
class TemplateRule:
    when_contains: str
    artifact: str


@dataclass(frozen=True)
class TaskInput:
    """A small change task for the deterministic post-handoff follower (Spec §7.0)."""

    task_id: str
    scenario_id: str
    project_id: str
    description: str
    query: QueryInput
    templates: tuple[TemplateRule, ...]
    default_artifact: str


@dataclass(frozen=True)
class ScenarioInput:
    scenario_id: str
    description: str
    projects: tuple[str, ...]
    episodes: tuple[EpisodeInput, ...]
    dreams: tuple[DreamStep, ...]
    queries: tuple[QueryInput, ...]
    tasks: tuple[TaskInput, ...]
    history_queries: tuple[QueryInput, ...] = ()

    def episodes_of(self, project_id: str) -> tuple[EpisodeInput, ...]:
        return tuple(e for e in self.episodes if e.project_id == project_id)


@dataclass(frozen=True)
class DatasetInput:
    scenarios: tuple[ScenarioInput, ...]
    manifest: Mapping[str, Any]
    fixture_sha256: Mapping[str, str]

    def queries(self) -> list[QueryInput]:
        return [q for s in self.scenarios for q in s.queries]


# --- gold types ---------------------------------------------------------------


@dataclass(frozen=True)
class QueryGold:
    accepted: tuple[str, ...]
    stale: tuple[str, ...]
    unconfirmed: tuple[str, ...]
    has_stale_distractor: bool
    expect_abstain: bool


@dataclass(frozen=True)
class TaskGold:
    required: tuple[str, ...]
    forbidden: tuple[str, ...]
    has_stale_distractor: bool


@dataclass(frozen=True)
class HandoffGold:
    project_id: str
    current_decision_contains: tuple[str, ...]
    current_decision_forbidden: tuple[str, ...]
    foreign_forbidden: tuple[str, ...]
    history_must_find: tuple[str, ...]
    history_successor_contains: str
    unknown_sections: tuple[str, ...]
    progress_forbidden: tuple[str, ...]


@dataclass(frozen=True)
class ScenarioGold:
    scenario_id: str
    queries: Mapping[str, QueryGold]
    tasks: Mapping[str, TaskGold]
    handoff: HandoffGold | None = None
    sha256: str = field(default="", compare=False)


# --- helpers ------------------------------------------------------------------


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise DatasetError(f"cannot read {path.name}: {exc}") from exc
    if not isinstance(data, dict):
        raise DatasetError(f"{path.name}: top level must be an object")
    return data


def parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value)


def _query(scenario_id: str, raw: Mapping[str, Any], *, default_subset: str = "coding_agent") -> QueryInput:
    return QueryInput(
        query_id=str(raw["query_id"]),
        scenario_id=scenario_id,
        project_id=str(raw["project_id"]),
        question=str(raw["question"]),
        terms=tuple(raw.get("terms") or ()),
        subset=str(raw.get("subset") or default_subset),
        asked_at=raw.get("asked_at"),
    )


def _scenario(path: Path, queries_path: Path | None) -> ScenarioInput:
    sid = path.stem
    raw = _read_json(path)
    if raw.get("scenario_id", sid) != sid:
        raise DatasetError(f"{path.name}: scenario_id does not match the file name")
    episodes = tuple(
        EpisodeInput(
            project_id=str(e["project"]),
            episode_id=str(e["episode_id"]),
            session_id=str(e.get("session_id") or str(e["episode_id"]).rsplit("-", 1)[0]),
            actor=str(e["actor"]),
            occurred_at=str(e["occurred_at"]),
            content=str(e["content"]),
        )
        for e in raw["episodes"]
    )
    dreams = tuple(
        DreamStep(str(d["project"]), tuple(d["consume"]), d["response"])
        for d in raw["dreams"]
    )
    projects = tuple(raw.get("projects") or dict.fromkeys(e.project_id for e in episodes))
    queries: tuple[QueryInput, ...] = ()
    tasks: tuple[TaskInput, ...] = ()
    history: tuple[QueryInput, ...] = ()
    if queries_path is not None and queries_path.exists():
        qraw = _read_json(queries_path)
        queries = tuple(_query(sid, q) for q in qraw.get("queries", ()))
        history = tuple(_query(sid, q, default_subset="history") for q in qraw.get("history_queries", ()))
        tasks = tuple(
            TaskInput(
                task_id=str(t["task_id"]),
                scenario_id=sid,
                project_id=str(t["project_id"]),
                description=str(t.get("description", "")),
                query=_query(
                    sid,
                    {
                        "query_id": f"{t['task_id']}:context",
                        "project_id": t["project_id"],
                        "question": t["question"],
                        "terms": t.get("terms"),
                        "asked_at": t.get("asked_at"),
                    },
                ),
                templates=tuple(TemplateRule(r["when_contains"], r["artifact"]) for r in t["templates"]),
                default_artifact=str(t["default_artifact"]),
            )
            for t in qraw.get("tasks", ())
        )
    scenario = ScenarioInput(sid, str(raw.get("description", "")), projects, episodes, dreams, queries, tasks, history)
    validate_scenario(scenario)
    return scenario


def validate_scenario(scenario: ScenarioInput) -> None:
    """Every episode is consumed by exactly one dream of its project, in time order."""
    by_id = {e.episode_id: e for e in scenario.episodes}
    if len(by_id) != len(scenario.episodes):
        raise DatasetError(f"{scenario.scenario_id}: duplicate episode ids")
    consumed: dict[str, int] = {}
    last_seen: dict[str, datetime] = {}
    for step in scenario.dreams:
        batch = [by_id[eid] for eid in step.consume if eid in by_id]
        if len(batch) != len(step.consume):
            raise DatasetError(f"{scenario.scenario_id}: dream consumes an unknown episode")
        for episode in batch:
            if episode.project_id != step.project_id:
                raise DatasetError(f"{scenario.scenario_id}: dream for {step.project_id} consumes {episode.episode_id}")
            consumed[episode.episode_id] = consumed.get(episode.episode_id, 0) + 1
            moment = parse_time(episode.occurred_at)
            if moment < last_seen.get(step.project_id, moment):
                raise DatasetError(f"{scenario.scenario_id}: dreams of {step.project_id} are not time ordered")
        if batch:
            last_seen[step.project_id] = max(parse_time(e.occurred_at) for e in batch)
    if set(consumed) != set(by_id) or any(n != 1 for n in consumed.values()):
        raise DatasetError(f"{scenario.scenario_id}: every episode must be consumed by exactly one dream")
    projects = set(scenario.projects)
    for query in (*scenario.queries, *scenario.history_queries, *(t.query for t in scenario.tasks)):
        if query.project_id not in projects:
            raise DatasetError(f"{scenario.scenario_id}: query {query.query_id} targets an unknown project")


def load_dataset(fixtures_root: Path) -> DatasetInput:
    """Load the system-facing dataset. Never touches the gold directory."""
    root = Path(fixtures_root)
    scenario_files = sorted((root / SCENARIO_DIR).glob("*.json"))
    if not scenario_files:
        raise DatasetError(f"no scenarios under {root / SCENARIO_DIR}")
    scenarios: list[ScenarioInput] = []
    checksums: dict[str, str] = {}
    for path in scenario_files:
        queries_path = root / QUERY_DIR / f"{path.stem}.queries.json"
        scenarios.append(_scenario(path, queries_path))
        checksums[f"{SCENARIO_DIR}/{path.name}"] = sha256_file(path)
        if queries_path.exists():
            checksums[f"{QUERY_DIR}/{queries_path.name}"] = sha256_file(queries_path)
    manifest_path = root.parent / "manifest.json"
    manifest = _read_json(manifest_path) if manifest_path.exists() else {}
    return DatasetInput(tuple(scenarios), manifest, checksums)


def _strings(values: Any) -> tuple[str, ...]:
    return tuple(str(v) for v in values or ())


def load_gold(gold_dir: Path, scenario_ids: list[str]) -> dict[str, ScenarioGold]:
    """Scoring stage only. Raises ``GoldUnavailableError`` if any gold file is unreadable."""
    gold: dict[str, ScenarioGold] = {}
    for sid in scenario_ids:
        path = Path(gold_dir) / f"{sid}.gold.json"
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            digest = sha256_file(path)
        except (OSError, ValueError) as exc:
            raise GoldUnavailableError(f"gold for {sid} is unavailable: {exc}") from exc
        handoff = None
        if "handoff" in raw:
            h = raw["handoff"]
            history = h["history"]
            handoff = HandoffGold(
                project_id=str(h["project_id"]),
                current_decision_contains=_strings(h["current_decision_contains"]),
                current_decision_forbidden=_strings(h["current_decision_forbidden"]),
                foreign_forbidden=_strings(h["foreign_forbidden"]),
                history_must_find=_strings(history["must_find"]),
                history_successor_contains=str(history["successor_contains"]),
                unknown_sections=_strings(h["unknown_sections"]),
                progress_forbidden=_strings(h["progress_forbidden"]),
            )
        gold[sid] = ScenarioGold(
            sid,
            {
                qid: QueryGold(
                    _strings(g["accepted"]),
                    _strings(g.get("stale")),
                    _strings(g.get("unconfirmed")),
                    bool(g["has_stale_distractor"]),
                    bool(g.get("expect_abstain", False)),
                )
                for qid, g in raw.get("queries", {}).items()
            },
            {
                tid: TaskGold(_strings(g["required"]), _strings(g["forbidden"]), bool(g["has_stale_distractor"]))
                for tid, g in raw.get("tasks", {}).items()
            },
            handoff,
            digest,
        )
    return gold


# --- manifest -----------------------------------------------------------------

LONGMEMEVAL_SOURCE = "https://huggingface.co/datasets/xiaowu0162/longmemeval-cleaned"


def build_manifest(fixtures_root: Path) -> dict[str, Any]:
    """Manifest content derived from the system-facing fixtures (no gold files)."""
    dataset = load_dataset(fixtures_root)
    return {
        "name": "v2_dreaming_ablation",
        "version": 1,
        "kind": "synthetic",
        "description": "Coding Agent multi-session evolution fixtures with recorded fake Dreaming responses.",
        "scenarios": [s.scenario_id for s in dataset.scenarios],
        "fixture_sha256": dict(dataset.fixture_sha256),
        "longmemeval": {
            "source": LONGMEMEVAL_SOURCE,
            "license": "MIT",
            "subsets": ["knowledge-update", "temporal-reasoning"],
            "status": "not_downloaded",
            "oracle_50": {
                "status": "previously_used",
                "use": "diagnostic_only",
                "reference": "benchmarks/memoryagentbench/longmemeval-oracle.md",
            },
            "reported_as": "NOT_EVALUATED",
        },
    }


# --- optional LongMemEval hook ------------------------------------------------


@dataclass(frozen=True)
class LongMemEvalQuestion:
    """System-facing part of a LongMemEval record. ``answer`` and ``has_answer`` are stripped."""

    question_id: str
    question_type: str
    question: str
    question_date: str
    sessions: tuple[tuple[tuple[str, str], ...], ...]


@dataclass(frozen=True)
class LongMemEvalSource:
    file_name: str
    sha256: str
    questions: tuple[LongMemEvalQuestion, ...]


def load_longmemeval_inputs(path: Path) -> LongMemEvalSource:
    """Read a user-supplied local LongMemEval JSON and record its checksum.

    Nothing is downloaded and the default run never calls this. Only the
    ``knowledge-update`` and ``temporal-reasoning`` question types are kept.
    """
    path = Path(path)
    try:
        records = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise DatasetError(f"cannot read LongMemEval file: {exc}") from exc
    if not isinstance(records, list):
        raise DatasetError("LongMemEval file must be a JSON list")
    kept = tuple(
        LongMemEvalQuestion(
            question_id=str(r["question_id"]),
            question_type=str(r["question_type"]),
            question=str(r["question"]),
            question_date=str(r.get("question_date", "")),
            sessions=tuple(
                tuple((str(t["role"]), str(t["content"])) for t in session)
                for session in r.get("haystack_sessions", ())
            ),
        )
        for r in records
        if str(r.get("question_type")) in {"knowledge-update", "temporal-reasoning"}
    )
    return LongMemEvalSource(path.name, sha256_file(path), kept)


def load_longmemeval_gold(path: Path) -> dict[str, str]:
    """Scoring stage only: ``question_id -> answer``."""
    try:
        records = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise GoldUnavailableError(f"LongMemEval gold is unavailable: {exc}") from exc
    return {str(r["question_id"]): str(r["answer"]) for r in records}
