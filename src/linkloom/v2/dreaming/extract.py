"""Candidate extraction: prompt building, strict output parsing and epistemics.

The model proposes candidates. This module validates their shape and decides
how much each one may be trusted, using only the actors and origins recorded
on the evidence episodes (Spec §2.2 "证据语义", §3.2).
"""

import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from ..models import Episode, Node
from .prompts import (
    CLASSIFICATIONS,
    EPISTEMIC_STATUSES,
    EXTRACT_PREAMBLE,
    KINDS,
    NORMALIZE_PREAMBLE,
)

MAX_EPISODE_CHARS = 6000
"""Episode content beyond this length is cut in the prompt (the L2 text is intact)."""

INVALID_HINT = "INVALID"
"""Placeholder for a classification string outside the allowed enum."""


class ExtractionError(ValueError):
    """The model output does not match the candidate schema."""


@dataclass(frozen=True)
class Candidate:
    """One proposed memory. ``index`` is its position in the model output."""

    index: int
    text: str
    kind: str
    epistemic_status: str
    subject: str
    predicate: str
    object: str
    time_expression: str | None
    evidence_episode_ids: tuple[str, ...]
    classification: str | None = None
    discard_reason: str | None = None


@dataclass(frozen=True)
class PairHint:
    """Model classification for a (candidate, existing node) pair."""

    candidate_index: int
    node_id: str
    classification: str
    reason: str | None = None


@dataclass(frozen=True)
class Extraction:
    """Validated model output."""

    candidates: tuple[Candidate, ...]
    pair_hints: tuple[PairHint, ...]


def _fail(path: str, message: str) -> ExtractionError:
    return ExtractionError(f"{path}: {message}")


def _string(item: dict, key: str, path: str, *, required: bool = True) -> str | None:
    value = item.get(key)
    if value is None:
        if required:
            raise _fail(f"{path}.{key}", "missing")
        return None
    if not isinstance(value, str):
        raise _fail(f"{path}.{key}", "must be a string")
    value = value.strip()
    if required and not value:
        raise _fail(f"{path}.{key}", "must not be empty")
    return value or None


def _enum(item: dict, key: str, allowed: Sequence[str], path: str) -> str:
    value = _string(item, key, path)
    if value not in allowed:
        raise _fail(f"{path}.{key}", f"must be one of {', '.join(allowed)}")
    assert value is not None
    return value


def _hint(value: object, path: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise _fail(path, "must be a string")
    cleaned = value.strip().upper()
    if not cleaned:
        return None
    return cleaned if cleaned in CLASSIFICATIONS else INVALID_HINT


def parse_extraction(payload: object) -> Extraction:
    """Validate the model payload against the candidate schema.

    Types and the ``kind`` / ``epistemic_status`` enums are strict: any
    violation raises ``ExtractionError`` and fails the whole dream. A
    ``classification`` outside its enum is not an error here. It is kept as an
    invalid hint so that conflict resolution can fall back to COEXIST.
    Unknown keys are ignored.
    """
    if not isinstance(payload, dict):
        raise _fail("$", "must be a JSON object")
    raw_candidates = payload.get("candidates")
    if not isinstance(raw_candidates, list):
        raise _fail("candidates", "must be an array")
    candidates: list[Candidate] = []
    for index, item in enumerate(raw_candidates):
        path = f"candidates[{index}]"
        if not isinstance(item, dict):
            raise _fail(path, "must be an object")
        evidence = item.get("evidence_episode_ids")
        if not isinstance(evidence, list) or not all(
            isinstance(e, str) for e in evidence
        ):
            raise _fail(f"{path}.evidence_episode_ids", "must be an array of strings")
        candidates.append(
            Candidate(
                index=index,
                text=_string(item, "text", path) or "",
                kind=_enum(item, "kind", KINDS, path),
                epistemic_status=_enum(
                    item, "epistemic_status", EPISTEMIC_STATUSES, path
                ),
                subject=_string(item, "subject", path) or "",
                predicate=_string(item, "predicate", path) or "",
                object=_string(item, "object", path) or "",
                time_expression=_string(item, "time_expression", path, required=False),
                evidence_episode_ids=tuple(
                    dict.fromkeys(e.strip() for e in evidence if e.strip())
                ),
                classification=_hint(
                    item.get("classification"), f"{path}.classification"
                ),
                discard_reason=_string(item, "discard_reason", path, required=False),
            )
        )
    raw_conflicts = payload.get("conflicts")
    if raw_conflicts is None:
        raw_conflicts = []
    if not isinstance(raw_conflicts, list):
        raise _fail("conflicts", "must be an array")
    hints: list[PairHint] = []
    for position, item in enumerate(raw_conflicts):
        path = f"conflicts[{position}]"
        if not isinstance(item, dict):
            raise _fail(path, "must be an object")
        index = item.get("candidate_index")
        if (
            isinstance(index, bool)
            or not isinstance(index, int)
            or not 0 <= index < len(candidates)
        ):
            raise _fail(f"{path}.candidate_index", "must index an existing candidate")
        classification = _hint(item.get("classification"), f"{path}.classification")
        hints.append(
            PairHint(
                candidate_index=index,
                node_id=_string(item, "existing_node_id", path) or "",
                classification=classification or INVALID_HINT,
                reason=_string(item, "reason", path, required=False),
            )
        )
    return Extraction(tuple(candidates), tuple(hints))


def parse_normalizations(
    payload: object, count: int
) -> dict[int, tuple[str | None, str | None]]:
    """Validate the temporal fallback payload into ``{candidate_index: (from, to)}``."""
    if not isinstance(payload, dict) or not isinstance(
        payload.get("normalizations"), list
    ):
        raise ExtractionError("normalizations must be an array")
    result: dict[int, tuple[str | None, str | None]] = {}
    for item in payload["normalizations"]:
        if not isinstance(item, dict):
            raise ExtractionError("normalization must be an object")
        index = item.get("candidate_index")
        if (
            isinstance(index, bool)
            or not isinstance(index, int)
            or not 0 <= index < count
        ):
            raise ExtractionError("candidate_index out of range")
        values = []
        for key in ("valid_from", "valid_to"):
            value = item.get(key)
            if value is not None and not isinstance(value, str):
                raise ExtractionError(f"{key} must be a string or null")
            values.append(value.strip() if value else None)
        result[index] = (values[0], values[1])
    return result


# --- epistemics --------------------------------------------------------------


def is_user_evidence(episode: Episode) -> bool:
    """A trustworthy user statement: user actor and not a migrated import."""
    return episode.actor == "user" and episode.origin != "import"


def _untrusted(episode: Episode) -> bool:
    return episode.actor == "unknown" or episode.origin == "import"


def resolve_epistemics(claimed: str, evidence: Sequence[Episode]) -> tuple[str, str]:
    """Return ``(status, note)`` allowed by the evidence actors.

    - Only user evidence (not an import) can yield ``confirmed_decision``.
      Assistant/tool-only evidence downgrades it to ``idea``.
    - Evidence that is only of unknown actor or import origin yields
      ``unverified``, unless a user statement is part of the evidence.
    ``note`` is empty if the claim stands, otherwise it explains the downgrade.
    """
    if any(is_user_evidence(e) for e in evidence):
        return claimed, ""
    if not evidence or all(_untrusted(e) for e in evidence):
        status = "unverified"
    elif claimed == "confirmed_decision":
        status = (
            "idea"
            if all(e.actor in ("assistant", "tool") for e in evidence)
            else "unverified"
        )
    else:
        status = claimed
    if status == claimed:
        return claimed, ""
    actors = ",".join(sorted({e.actor for e in evidence})) or "none"
    return (
        status,
        f"epistemic downgrade {claimed}->{status} (evidence actors: {actors})",
    )


# --- prompts -------------------------------------------------------------------


def _json_line(value: dict) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def build_extract_prompt(episodes: Iterable[Episode], nodes: Iterable[Node]) -> str:
    """Render the extraction prompt. Episode text is JSON-encoded data lines."""
    existing = [
        _json_line(
            {
                "node_id": n.node_id,
                "kind": n.kind,
                "epistemic_status": n.epistemic_status,
                "subject": n.subject,
                "predicate": n.predicate,
                "object": n.object,
                "valid_from": n.valid_from,
                "valid_to": n.valid_to,
                "pinned": n.pin_scope != "none",
            }
        )
        for n in nodes
        if n.status == "active"
    ]
    lines = [
        _json_line(
            {
                "episode_id": e.episode_id,
                "actor": e.actor,
                "origin": e.origin,
                "occurred_at": e.occurred_at,
                "content": e.content[:MAX_EPISODE_CHARS],
            }
        )
        for e in episodes
    ]
    return "\n".join(
        [
            EXTRACT_PREAMBLE.rstrip("\n"),
            "",
            "<<<EXISTING_MEMORY",
            *existing,
            "EXISTING_MEMORY>>>",
            "",
            "<<<EPISODES",
            *lines,
            "EPISODES>>>",
            "",
        ]
    )


def build_normalize_prompt(items: Iterable[tuple[int, str, str]]) -> str:
    """Render the temporal fallback prompt from ``(candidate_index, expression, anchor_date)``."""
    lines = [
        _json_line(
            {"candidate_index": index, "expression": expr, "anchor_date": anchor}
        )
        for index, expr, anchor in items
    ]
    return "\n".join(
        [NORMALIZE_PREAMBLE.rstrip("\n"), "", "<<<ITEMS", *lines, "ITEMS>>>", ""]
    )
