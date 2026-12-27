"""Unified adapters for the five compared systems (Spec §7.2).

Every adapter builds memory for one scenario (ingest in time order, optionally
consolidate) and then answers queries by returning the injected context. Adapters
receive only system-facing dataset objects, never gold.

Systems:

* ``baseline_a``: legacy BM25 + dense + RRF (read-only reuse) with a deterministic
  offline hashing embedder. No Dreaming.
* ``baseline_b``: raw chronological storage, lexical match plus recency. No Dreaming.
* ``linkloom_v2``: #153 store, Dreaming, L0 + L1 retrieval.
* ``v2_without_dreaming``: same store and query path, raw episodes as L1 nodes.
* ``v2_without_temporal_filter``: ``linkloom_v2`` with the query-time status and
  validity filter disabled.
"""

from __future__ import annotations

import hashlib
import itertools
import shutil
import sqlite3
import tempfile
import time
import zlib
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import numpy as np

from linkloom.indexing import BM25Index, VectorIndex
from linkloom.indexing.bm25 import tokenize_for_index
from linkloom.indexing.models import IndexDocument
from linkloom.retrieval_v2.models import RetrievalQuery
from linkloom.retrieval_v2.retrievers import (
    BM25Retriever,
    DenseRetriever,
    HybridRetriever,
)
from linkloom.v2.dreaming import TokenCounter, conflict, run_dream
from linkloom.v2.models import ChangelogEntry, Episode, Node
from linkloom.v2.store import (
    append_episode,
    connect,
    create_snapshot,
    init_db,
    register_project,
)

from .backend import NodeHit, V2Backend, head_nodes
from .dataset import DreamStep, EpisodeInput, QueryInput, ScenarioInput, parse_time
from .runners import CountingRunner, RecordedRunner, infra_reason

TOP_K = 5
SYSTEM_NAMES = (
    "baseline_a",
    "baseline_b",
    "linkloom_v2",
    "v2_without_dreaming",
    "v2_without_temporal_filter",
)
HASHING_EMBEDDER_LABEL = (
    "legacy hybrid with deterministic offline hashing embedder "
    "(sentence-transformers unavailable offline); real local embedding model NOT_EVALUATED"
)


@dataclass(frozen=True)
class ContextItem:
    """One injected memory snippet. ``metadata`` is whatever the system itself stored."""

    item_id: str
    project_id: str
    text: str
    source: str
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class BuildInfo:
    status: str  # "ok" | "infra_failure"
    reason: str | None
    items_before: Mapping[str, int]
    items_after: Mapping[str, int]
    items_after_active: Mapping[str, int]
    model_calls: int = 0
    dream_failures: tuple[str, ...] = ()
    build_ms: float = 0.0


@dataclass(frozen=True)
class QueryResult:
    query_id: str
    system: str
    status: str  # "ok" | "infra_failure"
    reason: str | None
    items: tuple[ContextItem, ...]
    injected_text: str
    injected_tokens: int
    latency_ms: float
    items_before: int
    items_after: int


def _stable_id(*parts: str) -> str:
    return hashlib.sha1("\x1f".join(parts).encode()).hexdigest()[:12]


def _line(text: str) -> str:
    return "- " + " ".join(text.splitlines())


class MemorySystem(ABC):
    """Template: ``build`` and ``answer`` classify infrastructure failures, never answer errors."""

    name: str
    label: str

    def __init__(self, counter: TokenCounter) -> None:
        self.counter = counter
        self._build_info: BuildInfo | None = None

    @abstractmethod
    def _build(self, scenario: ScenarioInput) -> BuildInfo: ...

    @abstractmethod
    def _retrieve(self, query: QueryInput) -> tuple[list[ContextItem], str]: ...

    def close(self) -> None:  # pragma: no cover - default is a no-op
        return None

    def build(self, scenario: ScenarioInput) -> BuildInfo:
        started = time.perf_counter()
        try:
            info = self._build(scenario)
        except Exception as exc:
            reason = infra_reason(exc)
            if reason is None:
                raise
            info = BuildInfo("infra_failure", reason, {}, {}, {}, build_ms=0.0)
        info = replace(info, build_ms=(time.perf_counter() - started) * 1000.0)
        self._build_info = info
        return info

    def answer(self, query: QueryInput) -> QueryResult:
        """One attempt. Wall-clock latency covers retrieval and context rendering only."""
        info = self._build_info
        before = info.items_before.get(query.project_id, 0) if info else 0
        after = info.items_after.get(query.project_id, 0) if info else 0
        if info is None or info.status != "ok":
            reason = info.reason if info else "memory was not built"
            return QueryResult(query.query_id, self.name, "infra_failure", reason, (), "", 0, 0.0, before, after)
        started = time.perf_counter()
        try:
            items, text = self._retrieve(query)
        except Exception as exc:
            reason = infra_reason(exc)
            if reason is None:
                raise
            latency = (time.perf_counter() - started) * 1000.0
            return QueryResult(query.query_id, self.name, "infra_failure", reason, (), "", 0, latency, before, after)
        latency = (time.perf_counter() - started) * 1000.0
        return QueryResult(
            query.query_id, self.name, "ok", None, tuple(items), text, self.counter.count(text), latency, before, after
        )


# --- Baseline A -----------------------------------------------------------------


class HashingEmbedder:
    """Deterministic bag of hashed character 1-3 grams. Not a semantic model.

    Uses CRC32 so the result does not depend on ``PYTHONHASHSEED``.
    """

    dim = 512

    def encode(self, texts: list[str]) -> np.ndarray:
        matrix = np.zeros((len(texts), self.dim), dtype=np.float32)
        for row, text in enumerate(texts):
            compact = "".join(text.casefold().split())
            for n in (1, 2, 3):
                for start in range(len(compact) - n + 1):
                    gram = compact[start : start + n].encode("utf-8")
                    matrix[row, zlib.crc32(gram) % self.dim] += 1.0 / n
        return matrix


class BaselineA(MemorySystem):
    name = "baseline_a"
    label = HASHING_EMBEDDER_LABEL

    def __init__(self, counter: TokenCounter) -> None:
        super().__init__(counter)
        self._episodes: dict[tuple[str, str], EpisodeInput] = {}
        self._retriever: HybridRetriever | None = None

    def _build(self, scenario: ScenarioInput) -> BuildInfo:
        docs = []
        for e in sorted(scenario.episodes, key=lambda e: (parse_time(e.occurred_at), e.episode_id)):
            self._episodes[(e.project_id, e.episode_id)] = e
            docs.append(
                IndexDocument(
                    workspace_id=e.project_id,
                    resource_id=e.episode_id,
                    evidence_id=e.episode_id,
                    logical_path=f"/{e.project_id}/{e.session_id}/{e.episode_id}.md",
                    content=e.content,
                    source_ref=e.episode_id,
                    metadata={"occurred_at": e.occurred_at, "actor": e.actor},
                )
            )
        bm25, dense = BM25Index(), VectorIndex(HashingEmbedder())
        bm25.build(docs)
        dense.build(docs)
        self._retriever = HybridRetriever(BM25Retriever(bm25), DenseRetriever(dense))
        counts = {p: len(scenario.episodes_of(p)) for p in scenario.projects}
        return BuildInfo("ok", None, counts, counts, counts)

    def _retrieve(self, query: QueryInput) -> tuple[list[ContextItem], str]:
        assert self._retriever is not None
        hits = self._retriever.retrieve(
            RetrievalQuery(workspace_id=query.project_id, query=query.retrieval_query, top_k=TOP_K)
        )
        items = []
        for hit in hits:
            episode = self._episodes[(query.project_id, hit.resource_id)]
            items.append(
                ContextItem(
                    f"ep:{episode.episode_id}",
                    query.project_id,
                    episode.content,
                    "episode",
                    {"occurred_at": episode.occurred_at, "actor": episode.actor, "rrf_score": hit.score},
                )
            )
        return items, "\n".join(_line(f"[{i.metadata['occurred_at'][:10]}] {i.text}") for i in items)


# --- Baseline B -----------------------------------------------------------------


class BaselineB(MemorySystem):
    """Raw chronological storage. Policy: lexical overlap with the query, ties by recency, top 5."""

    name = "baseline_b"
    label = "raw no-Dreaming storage, lexical match + recency"

    def __init__(self, counter: TokenCounter) -> None:
        super().__init__(counter)
        self._by_project: dict[str, list[EpisodeInput]] = {}

    def _build(self, scenario: ScenarioInput) -> BuildInfo:
        ordered = sorted(scenario.episodes, key=lambda e: (parse_time(e.occurred_at), e.episode_id))
        self._by_project = {p: [e for e in ordered if e.project_id == p] for p in scenario.projects}
        counts = {p: len(v) for p, v in self._by_project.items()}
        return BuildInfo("ok", None, counts, counts, counts)

    def _retrieve(self, query: QueryInput) -> tuple[list[ContextItem], str]:
        wanted = set(tokenize_for_index(query.retrieval_query))
        scored = []
        for position, e in enumerate(self._by_project.get(query.project_id, [])):
            overlap = len(wanted & set(tokenize_for_index(e.content)))
            if overlap:
                scored.append((-overlap, -position, e))  # later position = more recent
        scored.sort(key=lambda s: (s[0], s[1]))
        items = [
            ContextItem(
                f"ep:{e.episode_id}",
                e.project_id,
                e.content,
                "episode",
                {"occurred_at": e.occurred_at, "actor": e.actor},
            )
            for _, _, e in scored[:TOP_K]
        ]
        return items, "\n".join(_line(f"[{i.metadata['occurred_at'][:10]}] {i.text}") for i in items)


# --- v2 family ------------------------------------------------------------------

DreamRunnerFactory = Callable[[ScenarioInput, DreamStep], Any]


def recorded_runner_factory(_: ScenarioInput, step: DreamStep) -> RecordedRunner:
    """Synthetic mode: one recorded fake model response per dream."""
    return RecordedRunner([step.response])


@contextmanager
def deterministic_node_ids(prefix: str) -> Iterator[None]:
    """Give Dreaming nodes reproducible ids for the duration of one build.

    The engine uses random UUIDs for node ids and breaks ranking ties by id, so two
    runs on identical input could order L0 and L1 differently. The engine file is not
    modified; the id factory of ``conflict`` is swapped at runtime and restored.
    """
    counter = itertools.count(1)
    original = conflict.new_id
    conflict.new_id = lambda: f"{prefix}-n{next(counter):04d}"
    try:
        yield
    finally:
        conflict.new_id = original


def _episode(e: EpisodeInput) -> Episode:
    return Episode(
        e.project_id,
        "claude_code",
        e.content,
        episode_id=e.episode_id,
        session_id=e.session_id,
        event_id=e.episode_id,
        actor=e.actor,
        occurred_at=e.occurred_at,
    )


class V2System(MemorySystem):
    """The v2 store with a configurable consolidation and query-time filter."""

    def __init__(
        self,
        counter: TokenCounter,
        backend: V2Backend,
        *,
        name: str,
        label: str,
        dreaming: bool,
        temporal_filter: bool,
        runner_factory: DreamRunnerFactory = recorded_runner_factory,
    ) -> None:
        super().__init__(counter)
        self.name, self.label = name, label
        self.backend = backend
        self.dreaming = dreaming
        self.temporal_filter = temporal_filter
        self._runner_factory = runner_factory
        self._tmp = Path(tempfile.mkdtemp(prefix="linkloom-eval-"))
        self.conn: sqlite3.Connection | None = None
        self.prompts: list[str] = []
        self.model_calls = 0

    def close(self) -> None:
        if self.conn is not None:
            self.conn.close()
            self.conn = None
        shutil.rmtree(self._tmp, ignore_errors=True)

    # build ---------------------------------------------------------------------

    def _build(self, scenario: ScenarioInput) -> BuildInfo:
        self.conn = connect(str(self._tmp / f"{scenario.scenario_id}.db"))
        init_db(self.conn)
        for project in scenario.projects:
            register_project(self.conn, project)
        if self.dreaming:
            with deterministic_node_ids(scenario.scenario_id):
                failures = self._consolidate(scenario)
        else:
            failures = self._materialize_raw(scenario)
        before = {p: len(scenario.episodes_of(p)) for p in scenario.projects}
        after, active = {}, {}
        for project in scenario.projects:
            nodes = head_nodes(self.conn, project)
            after[project] = len(nodes)
            active[project] = sum(1 for n in nodes.values() if n["status"] == "active")
        return BuildInfo("ok", None, before, after, active, self.model_calls, tuple(failures))

    def _consolidate(self, scenario: ScenarioInput) -> list[str]:
        assert self.conn is not None
        by_id = {e.episode_id: e for e in scenario.episodes}
        failures: list[str] = []
        for step in scenario.dreams:
            batch = sorted((by_id[i] for i in step.consume), key=lambda e: parse_time(e.occurred_at))
            for e in batch:
                append_episode(self.conn, _episode(e))
            runner = CountingRunner(self._runner_factory(scenario, step))
            now = max(parse_time(e.occurred_at) for e in batch) + timedelta(hours=1)
            report = run_dream(self.conn, runner, project_id=step.project_id, now=now, counter=self.counter)
            self.model_calls += runner.calls
            self.prompts.extend(getattr(runner.inner, "prompts", ()))
            if report.status not in {"succeeded", "noop"}:
                reason = infra_reason(runner.last_exception) if runner.last_exception else None
                if reason is not None:
                    raise runner.last_exception  # type: ignore[misc]
                failures.append(f"{step.project_id}: {report.status}: {report.error}")
        return failures

    def _materialize_raw(self, scenario: ScenarioInput) -> list[str]:
        """Without Dreaming: one L1 node per raw episode, no classification, no supersession."""
        assert self.conn is not None
        ordered = sorted(scenario.episodes, key=lambda e: (parse_time(e.occurred_at), e.episode_id))
        for e in ordered:
            append_episode(self.conn, _episode(e))
        for project in scenario.projects:
            nodes = [
                Node(
                    node_id=f"raw:{e.episode_id}",
                    text=e.content,
                    kind="fact",
                    epistemic_status="unverified",
                    recorded_at=e.occurred_at,
                    episode_ids=(e.episode_id,),
                )
                for e in ordered
                if e.project_id == project
            ]
            log = [
                ChangelogEntry("ADD", n.node_id, None, None, "raw materialization, no consolidation", f'["{n.episode_ids[0]}"]')
                for n in nodes
            ]
            if nodes:
                create_snapshot(self.conn, project, None, "import", nodes, [], [], log)
        return []

    # query ---------------------------------------------------------------------

    def _item(self, hit: NodeHit, source: str) -> ContextItem:
        return ContextItem(
            "node:" + _stable_id(hit.project_id, hit.subject, hit.predicate, hit.object, hit.text),
            hit.project_id,
            hit.text,
            source,
            {
                "epistemic_status": hit.epistemic_status,
                "status": hit.status,
                "kind": hit.kind,
                "valid_to": hit.valid_to,
                "evidence_episode_ids": list(hit.evidence),
                "score": round(hit.score, 6),
            },
        )

    def _retrieve(self, query: QueryInput) -> tuple[list[ContextItem], str]:
        assert self.conn is not None
        l0 = self.backend.load_l0(self.conn, query.project_id)
        hits = self.backend.search(
            self.conn,
            query.project_id,
            query.retrieval_query,
            asked_at=query.asked_at,
            temporal_filter=self.temporal_filter,
            limit=50,
        )
        hits = sorted(hits, key=lambda h: (-h.score, h.text))[:TOP_K]  # node ids are random: break ties by text
        items = [self._item(h, "l1") for h in hits]
        seen = {h.node_id for h in hits}
        nodes = head_nodes(self.conn, query.project_id)
        for node_id, _ in l0.entries:
            if node_id in seen or node_id not in nodes:
                continue
            seen.add(node_id)
            row = nodes[node_id]
            items.append(self._item(_row_hit(row), "l0"))
        lines = [
            _line(f"[{h.epistemic_status}{'' if h.status == 'active' else '/' + h.status}] {h.text}") for h in hits
        ]
        text = "\n".join(part for part in (l0.text, "\n".join(lines)) if part)
        return items, text

    # stage 1 helpers -----------------------------------------------------------

    def handoff(self, project_id: str) -> str:
        assert self.conn is not None
        return self.backend.render_handoff(self.conn, project_id)

    def history(self, query: QueryInput) -> list[ContextItem]:
        """Superseded and current matches, with the successor text where one exists."""
        assert self.conn is not None
        hits = self.backend.search(
            self.conn, query.project_id, query.retrieval_query, asked_at=None, temporal_filter=False, limit=50
        )
        nodes = head_nodes(self.conn, query.project_id)
        items = []
        for hit in sorted(hits, key=lambda h: (-h.score, h.text)):
            successor = nodes.get(hit.superseded_by) if hit.superseded_by else None
            item = self._item(hit, "l1-history")
            items.append(
                ContextItem(
                    item.item_id,
                    item.project_id,
                    item.text,
                    item.source,
                    {**item.metadata, "successor_text": successor["text"] if successor else None},
                )
            )
        return items


def _row_hit(row: sqlite3.Row) -> NodeHit:
    return NodeHit(
        row["node_id"],
        row["project_id"],
        row["text"],
        row["subject"],
        row["predicate"],
        row["object"],
        row["kind"],
        row["epistemic_status"],
        row["status"],
        row["superseded_by"],
        row["valid_from"],
        row["valid_to"],
        0.0,
        (),
    )


def make_system(
    name: str,
    counter: TokenCounter,
    backend: V2Backend,
    runner_factory: DreamRunnerFactory = recorded_runner_factory,
) -> MemorySystem:
    if name == "baseline_a":
        return BaselineA(counter)
    if name == "baseline_b":
        return BaselineB(counter)
    options: dict[str, dict[str, Any]] = {
        "linkloom_v2": {"label": "v2: Dreaming + L0/L1 retrieval", "dreaming": True, "temporal_filter": True},
        "v2_without_dreaming": {"label": "v2 store and query path, raw episodes, no Dreaming", "dreaming": False, "temporal_filter": True},
        "v2_without_temporal_filter": {"label": "v2 with Dreaming, query-time status/validity filter off", "dreaming": True, "temporal_filter": False},
    }
    if name not in options:
        raise ValueError(f"unknown system: {name}")
    return V2System(counter, backend, name=name, runner_factory=runner_factory, **options[name])


__all__ = [
    "HASHING_EMBEDDER_LABEL",
    "SYSTEM_NAMES",
    "TOP_K",
    "BaselineA",
    "BaselineB",
    "BuildInfo",
    "ContextItem",
    "HashingEmbedder",
    "MemorySystem",
    "QueryResult",
    "V2System",
    "make_system",
    "recorded_runner_factory",
]
