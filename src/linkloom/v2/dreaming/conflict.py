"""Three-way conflict classification and consolidation (Spec §3.2).

Candidates are matched against active L1 nodes by normalized
``(subject, predicate)``. The model's classification is only a hint. These
deterministic guards always win:

- a candidate suppressed by a rollback tombstone is discarded;
- an identical normalized triple is a duplicate and only merges provenance
  (no node, no changelog entry);
- pinned nodes are never superseded: the candidate is kept next to them
  (COEXIST, ``needs_review``) so no information is lost;
- a candidate may supersede only a node it is at least as authoritative as, so
  an assistant suggestion never replaces a user's confirmed decision;
- a missing or unknown classification becomes COEXIST with ``needs_review``.
"""

import json
import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace

from ..models import ChangelogEntry, Edge, Episode, Node, new_id
from .extract import INVALID_HINT, Candidate, PairHint, resolve_epistemics
from .temporal_normalize import TimeResolution

COEXISTS = "coexists_with"
KEY_SEPARATOR = "\x1f"
PIN_PROTECTED = "pinned node protected; candidate held for observation"
SUPPRESSED = "suppressed by rollback"

_RANK = {
    "unverified": 0,
    "idea": 1,
    "implementation_observation": 2,
    "confirmed_decision": 3,
}


def normalize_text(value: str) -> str:
    """NFKC, casefold, trim and collapse whitespace."""
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", value)).strip().casefold()


def conclusion_key(subject: str, predicate: str) -> str:
    """Tombstone and matching key for a claim (Spec v2.3 §5.5)."""
    return normalize_text(subject) + KEY_SEPARATOR + normalize_text(predicate)


@dataclass(frozen=True)
class Consolidation:
    """The complete node and edge set of the next snapshot plus its changelog."""

    nodes: tuple[Node, ...]
    edges: tuple[Edge, ...]
    changelog: tuple[ChangelogEntry, ...]


def node_json(node: Node) -> str:
    """Compact JSON of the fields a changelog reader needs."""
    return json.dumps(
        {
            "node_id": node.node_id,
            "kind": node.kind,
            "epistemic_status": node.epistemic_status,
            "subject": node.subject,
            "predicate": node.predicate,
            "object": node.object,
            "text": node.text,
            "valid_from": node.valid_from,
            "valid_to": node.valid_to,
            "status": node.status,
            "superseded_by": node.superseded_by,
            "pin_scope": node.pin_scope,
        },
        ensure_ascii=False,
        sort_keys=True,
    )


def _dump(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _hint_for(
    candidate: Candidate, node: Node, pair_hints: Mapping[tuple[int, str], PairHint]
) -> tuple[str | None, str | None]:
    pair = pair_hints.get((candidate.index, node.node_id))
    if pair is not None:
        return pair.classification, pair.reason
    return candidate.classification, None


def _verdict(
    status: str, hint: str | None, match: Node, reason: str | None
) -> tuple[str, str, bool]:
    """Classify one candidate against one existing node: ``(action, reason, needs_review)``."""
    if hint is None or hint == INVALID_HINT:
        return "COEXIST", "no valid model classification; kept both", True
    if hint != "SUPERSEDE":
        return "COEXIST", reason or "model classified as compatible", False
    if match.pin_scope != "none":
        return "COEXIST", PIN_PROTECTED, True
    if _RANK[status] < _RANK[match.epistemic_status]:
        if match.epistemic_status == "confirmed_decision":
            why = f"{status} evidence cannot supersede a user confirmed_decision"
        else:
            why = f"{status} candidate is weaker than {match.epistemic_status} node"
        return "COEXIST", why, True
    return "SUPERSEDE", reason or "model classified as temporal evolution", False


def consolidate(
    nodes: Sequence[Node],
    edges: Sequence[Edge],
    candidates: Iterable[Candidate],
    *,
    episodes: Mapping[str, Episode],
    allowed_evidence: frozenset[str],
    times: Mapping[int, TimeResolution],
    pair_hints: Iterable[PairHint],
    tombstones: Mapping[str, frozenset[str]],
    now_iso: str,
) -> Consolidation:
    """Apply candidates to the parent state and return the next state.

    Candidates are processed in evidence order (highest ``ingest_seq`` of their
    evidence, then model order) so a later statement in the same batch can
    supersede an earlier one. Evidence ids that are not in ``allowed_evidence``
    (the frozen batch, existing provenance, tombstoned episodes of this
    project) drop the candidate with a DISCARD record; one bad id never fails
    the batch and ids never resolve across projects.
    """
    work: dict[str, Node] = {n.node_id: n for n in nodes}
    out_edges = list(edges)
    log: list[ChangelogEntry] = []
    hints = {(h.candidate_index, h.node_id): h for h in pair_hints}

    def latest_seq(c: Candidate) -> int:
        return max(
            (
                episodes[e].ingest_seq or 0
                for e in c.evidence_episode_ids
                if e in episodes
            ),
            default=0,
        )

    def discard(c: Candidate, reason: str) -> None:
        log.append(
            ChangelogEntry(
                "DISCARD",
                None,
                None,
                _dump(
                    {
                        "subject": c.subject,
                        "predicate": c.predicate,
                        "object": c.object,
                        "text": c.text,
                    }
                ),
                reason,
                _dump(list(c.evidence_episode_ids)),
            )
        )

    for cand in sorted(candidates, key=lambda c: (latest_seq(c), c.index)):
        ids = cand.evidence_episode_ids
        if not ids:
            discard(cand, "no evidence episode ids")
            continue
        unknown = [e for e in ids if e not in allowed_evidence or e not in episodes]
        if unknown:
            discard(cand, "unknown evidence episode ids: " + ", ".join(unknown))
            continue

        key = conclusion_key(cand.subject, cand.predicate)
        tomb = tombstones.get(key)
        if tomb and set(ids) <= tomb:
            discard(cand, SUPPRESSED)
            continue

        pair_discard = next(
            (
                h
                for (i, _), h in hints.items()
                if i == cand.index and h.classification == "DISCARD"
            ),
            None,
        )
        if (
            pair_discard
            or cand.classification == "DISCARD"
            or (cand.classification is None and cand.discard_reason)
        ):
            reason = cand.discard_reason or (
                pair_discard.reason if pair_discard else None
            )
            discard(cand, reason or "model classified as noise")
            continue

        status, note = resolve_epistemics(
            cand.epistemic_status, [episodes[e] for e in ids]
        )
        matches = [
            n
            for n in work.values()
            if n.status == "active" and conclusion_key(n.subject, n.predicate) == key
        ]
        wanted = normalize_text(cand.object)
        duplicate = next(
            (m for m in matches if normalize_text(m.object) == wanted), None
        )
        if duplicate is not None:
            merged = tuple(dict.fromkeys((*duplicate.episode_ids, *ids)))
            if merged != duplicate.episode_ids:
                work[duplicate.node_id] = replace(
                    duplicate, episode_ids=merged, heat=float(len(merged))
                )
            continue

        resolution = times.get(cand.index)
        valid_from = resolution.valid_from if resolution else None
        valid_to = resolution.valid_to if resolution else None
        new = Node(
            node_id=new_id(),
            text=cand.text,
            kind=cand.kind,
            epistemic_status=status,
            subject=cand.subject,
            predicate=cand.predicate,
            object=cand.object,
            valid_from=valid_from,
            valid_to=valid_to,
            recorded_at=now_iso,
            status="active",
            heat=float(len(ids)),
            episode_ids=ids,
        )
        work[new.node_id] = new
        evidence_json = _dump(list(ids))
        entries: list[ChangelogEntry] = []

        if not matches:
            reason = "new claim" + (f"; {note}" if note else "")
            entries.append(
                ChangelogEntry(
                    "ADD", new.node_id, None, node_json(new), reason, evidence_json
                )
            )
        for match in matches:
            hint, hint_reason = _hint_for(cand, match, hints)
            action, reason, review = _verdict(status, hint, match, hint_reason)
            if note:
                reason = f"{reason}; {note}"
            if action == "SUPERSEDE":
                ended = match.valid_to or valid_from or now_iso
                old = replace(
                    match,
                    status="superseded",
                    valid_to=ended,
                    superseded_by=new.node_id,
                )
                work[match.node_id] = old
                entries.append(
                    ChangelogEntry(
                        "SUPERSEDE",
                        new.node_id,
                        node_json(match),
                        node_json(new),
                        reason,
                        evidence_json,
                    )
                )
            else:
                out_edges.append(
                    Edge(new.node_id, match.node_id, COEXISTS, recorded_at=now_iso)
                )
                if review:
                    reason = f"needs_review: {reason}"
                entries.append(
                    ChangelogEntry(
                        "COEXIST",
                        new.node_id,
                        node_json(match),
                        node_json(new),
                        reason,
                        evidence_json,
                    )
                )
        if resolution and (resolution.valid_from or resolution.valid_to):
            entries.append(
                ChangelogEntry(
                    "NORMALIZE",
                    new.node_id,
                    _dump(
                        {
                            "time_expression": resolution.expression,
                            "anchor": resolution.anchor,
                        }
                    ),
                    _dump(
                        {
                            "valid_from": resolution.valid_from,
                            "valid_to": resolution.valid_to,
                            "source": resolution.source,
                        }
                    ),
                    f"source={resolution.source}",
                    evidence_json,
                )
            )
        log.extend(entries)

    return Consolidation(tuple(work.values()), tuple(out_edges), tuple(log))


__all__ = [
    "COEXISTS",
    "PIN_PROTECTED",
    "SUPPRESSED",
    "Consolidation",
    "conclusion_key",
    "consolidate",
    "node_json",
    "normalize_text",
]
