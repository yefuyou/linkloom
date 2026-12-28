"""Metric definitions. Pure functions; ``None`` means N/A (zero denominator), never 0.

Definitions
-----------
* **Answer Accuracy** = correct / scored. Scored queries have status ``ok``;
  ``infra_failure`` queries are excluded from the denominator and counted apart.
* **Temporal Attribution Error** (stale-memory misuse) = stale-misuse queries /
  scored queries that have a stale distractor. A query is a stale misuse if the
  answer contains a stale phrase and no accepted phrase.
* **Memory Compression Ratio** = items before consolidation / items after.
  "Before" counts raw episodes, "after" counts all L1 nodes of the HEAD snapshot
  (superseded history is kept, so it counts). Systems without consolidation have 1.0.
* **Injected tokens** = mean over scored queries of the token count of the text
  injected into the context, measured with the named counter.
* **Latency** = p50 / p95 of wall-clock milliseconds around the query path
  (retrieval and context rendering, not the shared reader). Linear interpolation.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from .dataset import QueryGold

NA = "N/A"
NOT_EVALUATED = "NOT_EVALUATED"


@dataclass(frozen=True)
class Verdict:
    correct: bool
    stale_misuse: bool
    unconfirmed_misuse: bool


def _contains_any(text: str, phrases: Iterable[str]) -> bool:
    folded = text.casefold()
    return any(p.casefold() in folded for p in phrases)


def judge_answer(answer: str, gold: QueryGold) -> Verdict:
    """Phrase matching against gold. An empty answer means the reader abstained."""
    if gold.expect_abstain:
        correct = answer == ""
    else:
        correct = _contains_any(answer, gold.accepted)
    wrong = bool(answer) and not correct
    return Verdict(
        correct=correct,
        stale_misuse=wrong and _contains_any(answer, gold.stale),
        unconfirmed_misuse=wrong and _contains_any(answer, gold.unconfirmed),
    )


@dataclass(frozen=True)
class QueryScore:
    """One scored query of one system. ``correct`` is ``None`` for infra failures."""

    system: str
    subset: str
    query_id: str
    scenario_id: str
    project_id: str
    status: str
    correct: bool | None
    stale_misuse: bool | None
    unconfirmed_misuse: bool | None
    has_stale_distractor: bool
    injected_tokens: int
    latency_ms: float
    items_before: int
    items_after: int


def ratio(numerator: int, denominator: int) -> float | None:
    return numerator / denominator if denominator else None


def answer_accuracy(scores: Sequence[QueryScore]) -> dict[str, Any]:
    scored = [s for s in scores if s.status == "ok"]
    correct = sum(1 for s in scored if s.correct)
    return {
        "correct": correct,
        "scored": len(scored),
        "infra_failures": len(scores) - len(scored),
        "value": ratio(correct, len(scored)),
    }


def temporal_attribution_error(scores: Sequence[QueryScore]) -> dict[str, Any]:
    pool = [s for s in scores if s.status == "ok" and s.has_stale_distractor]
    misuse = sum(1 for s in pool if s.stale_misuse)
    return {"stale_misuse": misuse, "with_stale_distractor": len(pool), "value": ratio(misuse, len(pool))}


def compression_ratio(pairs: Iterable[tuple[int, int]]) -> dict[str, Any]:
    """``pairs`` are (items before, items after) per (scenario, project)."""
    pairs = list(pairs)
    before = sum(b for b, _ in pairs)
    after = sum(a for _, a in pairs)
    return {"before": before, "after": after, "ratio": ratio(before, after)}


def mean(values: Sequence[float]) -> float | None:
    return sum(values) / len(values) if values else None


def percentile(values: Sequence[float], q: float) -> float | None:
    """Linear-interpolation percentile, ``q`` in [0, 100]. ``None`` for no data."""
    if not 0 <= q <= 100:
        raise ValueError("q must be within [0, 100]")
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * q / 100
    low = int(position)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def summarize(scores: Sequence[QueryScore]) -> dict[str, Any]:
    """All five metrics for one group of scored queries."""
    scored = [s for s in scores if s.status == "ok"]
    projects = {(s.scenario_id, s.project_id): (s.items_before, s.items_after) for s in scored}
    latencies = [s.latency_ms for s in scored]
    return {
        "answer_accuracy": answer_accuracy(scores),
        "temporal_attribution_error": temporal_attribution_error(scores),
        "memory_compression": compression_ratio(projects.values()),
        "injected_tokens": {
            "mean": mean([s.injected_tokens for s in scored]),
            "n": len(scored),
        },
        "latency_ms": {
            "p50": percentile(latencies, 50),
            "p95": percentile(latencies, 95),
            "n": len(latencies),
        },
        "auxiliary": {
            "unconfirmed_suggestion_misuse": sum(1 for s in scored if s.unconfirmed_misuse),
        },
    }
