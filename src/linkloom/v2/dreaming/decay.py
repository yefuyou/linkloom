"""Deterministic L0 hot-index packing and promotion/demotion (Spec §2.3, §3.4).

Version 1 uses fixed rules instead of multi-factor decay. Heat is the number of
evidence episodes of a node. Decay only changes visibility: it never deletes
L1 nodes or evidence.

Packing order, mapped onto the schema sections:

1. ``pin_scope='l0'`` nodes                      -> ``profile``
2. active ``confirmed_decision`` nodes           -> ``active``
3. active ``project_state`` nodes                -> ``active``
4. unresolved conflicts (``coexists_with`` pairs)-> ``active`` (hint prefix)
5. short pointers to unverified items            -> ``active`` (pointer prefix)
6. topic directory (one entry per subject)       -> ``directory``

Nodes whose ``valid_to`` lies before ``now`` are past facts: tiers 2 to 5
skip them (they stay in L1, status unchanged). Pinned nodes are exempt.

Truncation keeps the most recently recorded entries and never drops pinned
entries. A directory above its token cap keeps the most recent topics and folds
the rest into one line "另有 N 个主题".
"""

import functools
import json
import re
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Protocol

from ..models import ChangelogEntry, Edge, L0Entry, Node
from ..schema import L0_PINNED_TOKEN_CAP, L0_TOKEN_BUDGET
from .conflict import COEXISTS, normalize_text
from .temporal_normalize import is_expired

DIRECTORY_TOKEN_CAP = 600
ONE_LINE_CHARS = 40
CONFLICT_PREFIX = "[未决冲突，仅供参考] "
UNVERIFIED_PREFIX = "[待确认] "
POINTER_CHARS = 60

PROFILE, ACTIVE, DIRECTORY = "profile", "active", "directory"


class L0BudgetError(ValueError):
    """The mandatory L0 entries alone exceed the token budget."""


class TokenCounter(Protocol):
    """Counts tokens of a text. Implementations must be deterministic."""

    def count(self, text: str) -> int: ...


_CJK = re.compile(
    r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uf900-\ufaff]"
)
_PIECES = re.compile(r"[A-Za-z0-9]+|[^\sA-Za-z0-9]")


class ApproxTokenCounter:
    """Dependency-free counter used when ``tiktoken`` is unavailable.

    Each CJK character counts as one token, a Latin or digit run counts
    ``ceil(len / 4)`` tokens, and every other visible symbol counts as one.
    It is deterministic and slightly conservative for CJK text, but it is not
    the Spec's ``o200k_base`` ruler.
    """

    name = "approx"

    def count(self, text: str) -> int:
        total = 0
        for piece in _PIECES.findall(_CJK.sub(lambda m: f" {m.group(0)} ", text)):
            total += (
                -(-len(piece) // 4) if piece[0].isalnum() and piece.isascii() else 1
            )
        return total


class TiktokenCounter:
    """Counts with ``tiktoken``'s ``o200k_base`` encoding (Spec §2.3)."""

    name = "o200k_base"

    def __init__(self, encoding: object) -> None:
        self._encoding = encoding

    def count(self, text: str) -> int:
        return len(self._encoding.encode(text, disallowed_special=()))  # type: ignore[attr-defined]


@functools.cache
def default_counter() -> TokenCounter:
    """``o200k_base`` if ``tiktoken`` imports and the encoding loads offline, else the approximation."""
    try:
        import tiktoken

        return TiktokenCounter(tiktoken.get_encoding("o200k_base"))
    except Exception:  # noqa: BLE001 - missing package, or encoding data needs a download
        return ApproxTokenCounter()


def _truncate(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def entry_text(node: Node) -> str:
    """L0 text of a node in the pinned and decision tiers."""
    return node.text


def pinned_l0_tokens(nodes: Iterable[Node], counter: TokenCounter | None = None) -> int:
    """Token total of all active ``pin_scope='l0'`` entries."""
    counter = counter or default_counter()
    return sum(
        counter.count(entry_text(n))
        for n in nodes
        if n.status == "active" and n.pin_scope == "l0"
    )


def check_pin_budget(
    nodes: Sequence[Node], candidate: Node, counter: TokenCounter | None = None
) -> None:
    """Raise ``L0BudgetError`` if pinning ``candidate`` to L0 exceeds the 1400-token cap."""
    counter = counter or default_counter()
    others = [n for n in nodes if n.node_id != candidate.node_id]
    total = pinned_l0_tokens(others, counter) + counter.count(entry_text(candidate))
    if total > L0_PINNED_TOKEN_CAP:
        raise L0BudgetError(
            f"Pinning would use {total} L0 tokens; the cap is {L0_PINNED_TOKEN_CAP}. "
            "Unpin another node or use pin_scope='l1'."
        )


@dataclass(frozen=True)
class L0Pack:
    """Packed L0 entries and the set of nodes that appear in L0."""

    entries: tuple[L0Entry, ...]
    in_l0: frozenset[str]
    total_tokens: int


@dataclass
class _Draft:
    tier: int
    section: str
    node: Node
    text: str
    tokens: int
    mandatory: bool = False


def _recency(items: list[Node]) -> list[Node]:
    ordered = sorted(items, key=lambda n: n.node_id)
    return sorted(ordered, key=lambda n: n.recorded_at, reverse=True)


def _tier(node: Node, *, current: bool) -> int:
    """Tier (2, 3 or 5) of a node in the non-pinned sections, or 0."""
    if node.status != "active" or not current:
        return 0
    if node.epistemic_status == "confirmed_decision":
        return 2
    if node.epistemic_status == "unverified":
        return 5
    return 3 if node.kind == "project_state" else 0


def _tier_text(node: Node, tier: int) -> str:
    if tier == 5:
        return UNVERIFIED_PREFIX + _truncate(node.text, POINTER_CHARS)
    return entry_text(node)


def _directory(
    nodes: Sequence[Node], counter: TokenCounter, cap: int
) -> list[tuple[Node, str, int]]:
    """Directory entries ``(representative node, text, tokens)`` within ``cap`` tokens."""
    topics: dict[str, list[Node]] = {}
    for node in nodes:
        if node.status == "active":
            topics.setdefault(normalize_text(node.subject) or node.node_id, []).append(
                node
            )
    ranked = []
    for key, members in topics.items():
        latest = _recency(members)[0]
        text = f"{latest.subject}：{_truncate(latest.text, ONE_LINE_CHARS)}（{len(members)} 条）"
        ranked.append((latest.recorded_at, key, latest, text))
    ranked.sort(key=lambda t: t[1])
    ranked.sort(key=lambda t: t[0], reverse=True)

    costs = [counter.count(text) for _, _, _, text in ranked]
    for keep in range(len(ranked), -1, -1):
        used = sum(costs[:keep])
        folded = len(ranked) - keep
        fold_text = f"另有 {folded} 个主题"
        fold_cost = counter.count(fold_text) if folded else 0
        if used + fold_cost <= cap:
            result = [
                (r[2], r[3], c)
                for r, c in zip(ranked[:keep], costs[:keep], strict=True)
            ]
            if folded:
                result.append((ranked[keep][2], fold_text, fold_cost))
            return result
    return []


def pack_l0(
    nodes: Sequence[Node],
    edges: Sequence[Edge],
    *,
    now: datetime,
    counter: TokenCounter | None = None,
    retained: Collection[str] = (),
    budget: int = L0_TOKEN_BUDGET,
    directory_cap: int = DIRECTORY_TOKEN_CAP,
) -> L0Pack:
    """Pack nodes into L0 within ``budget`` tokens.

    ``retained`` holds the node ids that were in the parent's L0. Nodes pinned
    at ``l1`` or ``l0`` among them are mandatory like l0 pins, so automatic
    packing never demotes a pinned node.

    Raises:
        L0BudgetError: Mandatory entries alone exceed ``budget``.
    """
    counter = counter or default_counter()
    by_id = {n.node_id: n for n in nodes}
    claimed: set[str] = set()
    drafts: list[_Draft] = []

    def add(
        tier: int, section: str, node: Node, text: str, *, mandatory: bool = False
    ) -> None:
        drafts.append(_Draft(tier, section, node, text, counter.count(text), mandatory))

    for node in _recency(
        [n for n in nodes if n.status == "active" and n.pin_scope == "l0"]
    ):
        claimed.add(node.node_id)
        add(1, PROFILE, node, entry_text(node), mandatory=True)

    for tier in (2, 3):
        pool = [
            n
            for n in nodes
            if n.node_id not in claimed
            and _tier(n, current=not is_expired(n.valid_to, now)) == tier
        ]
        for node in sorted(_recency(pool), key=lambda n: n.pin_scope == "none"):
            claimed.add(node.node_id)
            keep = node.pin_scope != "none" and node.node_id in retained
            add(tier, ACTIVE, node, _tier_text(node, tier), mandatory=keep)

    seen_pairs: set[frozenset[str]] = set()
    pairs: list[tuple[Node, Node]] = []
    for edge in edges:
        a, b = by_id.get(edge.src_node_id), by_id.get(edge.dst_node_id)
        pair = frozenset((edge.src_node_id, edge.dst_node_id))
        if edge.relation != COEXISTS or a is None or b is None or pair in seen_pairs:
            continue
        if a.status == "active" and b.status == "active":
            seen_pairs.add(pair)
            pairs.append((a, b))
    pairs.sort(key=lambda p: (p[0].node_id, p[1].node_id))
    pairs.sort(key=lambda p: max(p[0].recorded_at, p[1].recorded_at), reverse=True)
    for a, b in pairs:
        add(
            4,
            ACTIVE,
            a,
            f"{CONFLICT_PREFIX}{_truncate(a.text, POINTER_CHARS)} ⇄ {_truncate(b.text, POINTER_CHARS)}",
        )

    pool = [
        n
        for n in nodes
        if n.node_id not in claimed
        and _tier(n, current=not is_expired(n.valid_to, now)) == 5
    ]
    for node in sorted(_recency(pool), key=lambda n: n.pin_scope == "none"):
        claimed.add(node.node_id)
        add(
            5,
            ACTIVE,
            node,
            _tier_text(node, 5),
            mandatory=node.pin_scope != "none" and node.node_id in retained,
        )

    # Pinned l1/l0 nodes that were in L0 stay there even if they are now past facts.
    for node in _recency(
        [
            n
            for n in nodes
            if n.status == "active"
            and n.node_id in retained
            and n.node_id not in claimed
        ]
    ):
        if node.pin_scope != "none":
            claimed.add(node.node_id)
            tier = _tier(node, current=True) or 3
            add(tier, ACTIVE, node, _tier_text(node, tier), mandatory=True)

    mandatory = sum(d.tokens for d in drafts if d.mandatory)
    if mandatory > budget:
        raise L0BudgetError(
            f"Pinned L0 entries need {mandatory} tokens; the budget is {budget}"
        )
    remaining = budget - mandatory
    chosen: list[_Draft] = [d for d in drafts if d.mandatory]
    truncated = False
    for tier in (2, 3, 4, 5):
        if truncated:
            break
        for draft in (d for d in drafts if d.tier == tier and not d.mandatory):
            if draft.tokens > remaining:
                truncated = True
                break
            remaining -= draft.tokens
            chosen.append(draft)

    directory = _directory(nodes, counter, min(directory_cap, remaining))
    ordered = sorted(
        chosen, key=lambda d: d.tier
    )  # stable: keeps recency order per tier
    entries: list[L0Entry] = []
    in_l0: set[str] = set()
    total = 0
    for draft in ordered:
        entries.append(
            L0Entry(
                draft.node.node_id,
                draft.section,
                draft.text,
                draft.tokens,
                len(entries),
            )
        )
        in_l0.add(draft.node.node_id)
        total += draft.tokens
    for node, text, tokens in directory:
        entries.append(L0Entry(node.node_id, DIRECTORY, text, tokens, len(entries)))
        total += tokens
    return L0Pack(tuple(entries), frozenset(in_l0), total)


def apply_pack(nodes: Iterable[Node], pack: L0Pack) -> list[Node]:
    """Return nodes with ``in_l0`` set from the pack."""
    return [replace(n, in_l0=n.node_id in pack.in_l0) for n in nodes]


def promotion_changes(
    parent_nodes: Iterable[Node], new_nodes: Iterable[Node]
) -> list[ChangelogEntry]:
    """PROMOTE for nodes entering L0 and DEMOTE for active nodes that left it.

    A node that was superseded in the new snapshot is not demoted. Its
    SUPERSEDE entry already explains the change. Pinned nodes never leave L0
    automatically (see ``pack_l0``).
    """
    before = {n.node_id for n in parent_nodes if n.in_l0}
    changes: list[ChangelogEntry] = []
    for node in new_nodes:
        if node.in_l0 and node.node_id not in before:
            changes.append(_level_change("PROMOTE", node, "entered L0"))
        elif not node.in_l0 and node.node_id in before and node.status == "active":
            changes.append(
                _level_change("DEMOTE", node, "left L0 (visibility only; L1 unchanged)")
            )
    return changes


def _level_change(action: str, node: Node, reason: str) -> ChangelogEntry:
    return ChangelogEntry(
        action,
        node.node_id,
        json.dumps({"in_l0": action == "DEMOTE"}),
        json.dumps({"in_l0": action == "PROMOTE"}),
        reason,
        json.dumps(list(node.episode_ids)),
    )
