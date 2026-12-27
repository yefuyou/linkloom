"""Budgeted, immutable projections of the published hot index."""

from dataclasses import dataclass
from sqlite3 import Connection, Row
from typing import Protocol
from unicodedata import category, east_asian_width

from ..models import L0Entry
from ..schema import L0_PINNED_TOKEN_CAP, L0_TOKEN_BUDGET
from .temporal import _snapshot, _utc


class TokenCounter(Protocol):
    """Counters with the same name must give identical counts."""

    name: str

    def count(self, text: str) -> int: ...


class TiktokenCounter:
    """Use the optional reference encoding, treating special strings as data."""

    name = "o200k_base"

    def __init__(self) -> None:
        import tiktoken

        self.encoding = tiktoken.get_encoding(self.name)

    def count(self, text: str) -> int:
        return len(self.encoding.encode_ordinary(text))


class FallbackCounter:
    """Count wide characters and punctuation singly, other runs in groups of four."""

    name = "fallback"

    def count(self, text: str) -> int:
        total = run = 0
        for c in text:
            if c.isspace():
                run = 0
            elif east_asian_width(c) in "WF" or category(c).startswith("P"):
                total += 1
                run = 0
            else:
                total += run % 4 == 0
                run += 1
        return total


def default_token_counter() -> TokenCounter:
    """Prefer the reference encoding when installed."""
    try:
        return TiktokenCounter()
    except ImportError:
        return FallbackCounter()


@dataclass(frozen=True)
class L0Index:
    project_id: str
    snapshot_id: str | None
    entries: tuple[L0Entry, ...]
    text: str
    token_count: int
    token_budget: int
    truncated_count: int
    truncated_pinned_count: int
    pinned_token_count: int
    counter_name: str


# SQLite rows compare by column names and values, independent of the connection.
_cache: dict[tuple[str, str, int, str, tuple[Row, ...]], L0Index] = {}


def clear_l0_cache() -> None:
    """Release all cached projections."""
    _cache.clear()


def _pack(rows: list[Row]) -> tuple[tuple[L0Entry, ...], str]:
    groups: dict[str, list[L0Entry]] = {}
    for row in sorted(rows, key=lambda r: (r["position"], r["node_id"], r["entry_id"])):
        entry = L0Entry(**{key: row[key] for key in L0Entry.__dataclass_fields__})
        groups.setdefault(entry.section, []).append(entry)
    entries = tuple(e for group in groups.values() for e in group)
    return entries, "\n".join(e.text for e in entries)


def load_l0(
    conn: Connection,
    *,
    project_id: str,
    snapshot_id: str | None = None,
    token_budget: int = L0_TOKEN_BUDGET,
    token_counter: TokenCounter | None = None,
) -> L0Index:
    """Skip oversized entries and continue. Recount rendered text including separators.

    Sections follow first position, with original position order within each section.
    """
    snap = _snapshot(conn, project_id, snapshot_id)
    if token_budget < 0:
        raise ValueError("negative token budget")
    counter = token_counter or default_token_counter()
    if not snap:
        return L0Index(project_id, None, (), "", 0, token_budget, 0, 0, 0, counter.name)
    sid = snap["snapshot_id"]
    rows = conn.execute(
        """SELECT h.*,n.pin_scope,n.heat,n.recorded_at FROM l0_hot_index h
        JOIN l1_nodes n USING(project_id,snapshot_id,node_id)
        WHERE h.project_id=? AND h.snapshot_id=? ORDER BY position,node_id,entry_id""",
        (project_id, sid),
    ).fetchall()
    key = (project_id, sid, token_budget, counter.name, tuple(rows))
    cache = {} if conn.in_transaction else _cache
    if key in cache:
        return cache[key]
    pins = [r for r in rows if r["pin_scope"] == "l0"]
    rest = [r for r in rows if r["pin_scope"] != "l0"]
    rest.sort(key=lambda r: (r["heat"], _utc(r["recorded_at"])), reverse=True)
    selected: list[Row] = []
    total = pinned = skipped = 0
    budget = min(token_budget, L0_TOKEN_BUDGET)
    for row in pins + rest:
        is_pin = row["pin_scope"] == "l0"
        # Newlines reset fallback runs, so the offline path can count each
        # entry once. Other encodings can merge tokens across separators.
        if type(counter) is FallbackCounter:
            size = total + counter.count(row["text"])
        else:
            size = counter.count(_pack([*selected, row])[1])
        if size > budget or (is_pin and size > L0_PINNED_TOKEN_CAP):
            skipped += is_pin
            continue
        selected.append(row)
        total = size
        if is_pin:
            pinned = size
    entries, text = _pack(selected)
    result = L0Index(
        project_id,
        sid,
        entries,
        text,
        total,
        token_budget,
        len(rows) - len(entries),
        skipped,
        pinned,
        counter.name,
    )
    if len(cache) >= 128:
        cache.pop(next(iter(cache)))
    cache[key] = result
    return result
