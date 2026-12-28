"""Snapshot history, rollback with anti-resurrection tombstones, and pinning.

All writes publish a new snapshot through ``store.create_snapshot``; existing
snapshots are never touched. Node ids stay stable across snapshots, so a node
id resolves against the project's HEAD.

Errors: ``LookupError`` for unknown or inaccessible ids (the same error for
"missing" and "other project", so ids never leak across projects),
``ValueError`` for invalid requests (``L0BudgetError`` for a pin beyond the
1400-token cap), ``PermissionError`` from the store for revoked projects.
"""

import json
import sqlite3
from collections import defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime

from ..models import ChangelogEntry, Edge, L0Entry, Node, Snapshot
from ..store import create_snapshot, get_head_snapshot
from .conflict import conclusion_key, normalize_text
from .decay import (
    L0BudgetError,
    TokenCounter,
    apply_pack,
    check_pin_budget,
    pack_l0,
    promotion_changes,
)

PIN_SCOPES = ("l1", "l0")


@contextmanager
def write_transaction(conn: sqlite3.Connection) -> Iterator[None]:
    """``BEGIN IMMEDIATE`` ... ``COMMIT`` (a savepoint if a transaction is already open)."""
    nested = conn.in_transaction
    name = "v2_dreaming"
    conn.execute(f"SAVEPOINT {name}" if nested else "BEGIN IMMEDIATE")
    try:
        yield
        conn.execute(f"RELEASE {name}" if nested else "COMMIT")
    except BaseException:
        if conn.in_transaction:
            if nested:
                conn.execute(f"ROLLBACK TO {name}")
                conn.execute(f"RELEASE {name}")
            else:
                conn.rollback()
        raise


@dataclass(frozen=True)
class SnapshotState:
    """Complete content of one snapshot."""

    nodes: tuple[Node, ...] = ()
    edges: tuple[Edge, ...] = ()
    l0: tuple[L0Entry, ...] = ()


@dataclass(frozen=True)
class SnapshotChange:
    """One changelog entry together with the snapshot that recorded it."""

    snapshot_id: str
    version: int
    entry: ChangelogEntry


def load_state(
    conn: sqlite3.Connection, project_id: str, snapshot_id: str | None
) -> SnapshotState:
    """Read nodes (with provenance), edges and L0 entries of a snapshot."""
    if snapshot_id is None:
        return SnapshotState()
    scope = (project_id, snapshot_id)
    evidence: dict[str, list[str]] = defaultdict(list)
    for row in conn.execute(
        "SELECT node_id,episode_id FROM l1_provenance WHERE project_id=? AND snapshot_id=? ORDER BY rowid",
        scope,
    ):
        evidence[row["node_id"]].append(row["episode_id"])
    nodes = []
    for row in conn.execute(
        "SELECT * FROM l1_nodes WHERE project_id=? AND snapshot_id=? ORDER BY rowid",
        scope,
    ):
        data = dict(row)
        data.pop("project_id")
        data.pop("snapshot_id")
        data["in_l0"] = bool(data["in_l0"])
        nodes.append(Node(**data, episode_ids=tuple(evidence[data["node_id"]])))
    edges = [
        Edge(
            r["src_node_id"],
            r["dst_node_id"],
            r["relation"],
            r["edge_id"],
            r["recorded_at"],
        )
        for r in conn.execute(
            "SELECT * FROM l1_edges WHERE project_id=? AND snapshot_id=? ORDER BY rowid",
            scope,
        )
    ]
    l0 = [
        L0Entry(
            r["node_id"],
            r["section"],
            r["text"],
            r["token_estimate"],
            r["position"],
            r["entry_id"],
        )
        for r in conn.execute(
            "SELECT * FROM l0_hot_index WHERE project_id=? AND snapshot_id=? ORDER BY position",
            scope,
        )
    ]
    return SnapshotState(tuple(nodes), tuple(edges), tuple(l0))


def _snapshot_project(
    conn: sqlite3.Connection, snapshot_id: str, project_id: str | None
) -> str:
    row = conn.execute(
        """SELECT s.project_id FROM memory_snapshots s JOIN projects p ON p.project_id=s.project_id
           WHERE s.snapshot_id=? AND p.authorized AND p.status='active'""",
        (snapshot_id,),
    ).fetchone()
    if row is None or (project_id is not None and row[0] != project_id):
        raise LookupError(f"Unknown snapshot: {snapshot_id}")
    return row[0]


def _node_project(
    conn: sqlite3.Connection, node_id: str, project_id: str | None
) -> str:
    rows = conn.execute(
        """SELECT DISTINCT n.project_id FROM l1_nodes n
           JOIN project_watermarks w ON w.project_id=n.project_id AND w.head_snapshot_id=n.snapshot_id
           JOIN projects p ON p.project_id=n.project_id
           WHERE n.node_id=? AND p.authorized AND p.status='active'""",
        (node_id,),
    ).fetchall()
    found = [r[0] for r in rows if project_id is None or r[0] == project_id]
    if not found:
        raise LookupError(f"Unknown node in HEAD: {node_id}")
    if len(found) > 1:
        raise ValueError(f"Node id {node_id} is ambiguous; pass project_id")
    return found[0]


def _utc(value: datetime | None) -> datetime:
    value = value or datetime.now(UTC)
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _dump(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


# --- history -----------------------------------------------------------------


def log(
    conn: sqlite3.Connection, project_id: str, *, limit: int | None = None
) -> list[Snapshot]:
    """Snapshots of an accessible project, newest first. Hidden projects give an empty list."""
    rows = conn.execute(
        """SELECT s.* FROM memory_snapshots s JOIN projects p ON p.project_id=s.project_id
           WHERE s.project_id=? AND p.authorized AND p.status='active' ORDER BY s.version DESC""",
        (project_id,),
    ).fetchall()
    return [Snapshot(**row) for row in rows[:limit]]


def changelog(
    conn: sqlite3.Connection, snapshot_id: str, *, project_id: str | None = None
) -> list[SnapshotChange]:
    """Changelog entries recorded by one snapshot, in write order."""
    pid = _snapshot_project(conn, snapshot_id, project_id)
    version = conn.execute(
        "SELECT version FROM memory_snapshots WHERE project_id=? AND snapshot_id=?",
        (pid, snapshot_id),
    ).fetchone()[0]
    return [
        SnapshotChange(
            snapshot_id,
            version,
            ChangelogEntry(
                r["action"],
                r["node_id"],
                r["before_json"],
                r["after_json"],
                r["reason"] or "",
                r["episode_ids_json"] or "[]",
                r["change_id"],
            ),
        )
        for r in conn.execute(
            "SELECT * FROM memory_changelog WHERE project_id=? AND snapshot_id=? ORDER BY rowid",
            (pid, snapshot_id),
        )
    ]


def diff(
    conn: sqlite3.Connection,
    from_snapshot_id: str | None,
    to_snapshot_id: str,
    *,
    project_id: str | None = None,
) -> list[SnapshotChange]:
    """Changelog entries of the snapshots after ``from`` up to and including ``to``.

    ``from`` must be an ancestor of ``to`` (``None`` means the start of
    history). Entries come in publication order, each tagged with its snapshot.
    """
    pid = _snapshot_project(conn, to_snapshot_id, project_id)
    if from_snapshot_id is not None:
        _snapshot_project(conn, from_snapshot_id, pid)
    chain: list[str] = []
    current: str | None = to_snapshot_id
    while current is not None and current != from_snapshot_id:
        chain.append(current)
        row = conn.execute(
            "SELECT parent_snapshot_id FROM memory_snapshots WHERE project_id=? AND snapshot_id=?",
            (pid, current),
        ).fetchone()
        current = row[0]
    if from_snapshot_id is not None and current != from_snapshot_id:
        raise ValueError(
            f"Snapshot {from_snapshot_id} is not an ancestor of {to_snapshot_id}"
        )
    return [
        change
        for sid in reversed(chain)
        for change in changelog(conn, sid, project_id=pid)
    ]


# --- rollback ----------------------------------------------------------------


def _triple(node: Node) -> tuple[str, str, str]:
    return (
        normalize_text(node.subject),
        normalize_text(node.predicate),
        normalize_text(node.object),
    )


def rollback(
    conn: sqlite3.Connection,
    target_snapshot_id: str,
    *,
    project_id: str | None = None,
    now: datetime | None = None,
) -> str:
    """Publish a new HEAD whose content equals ``target_snapshot_id`` and return its id.

    Nodes, provenance, edges and L0 are cloned (``trigger='rollback'``), the
    previous HEAD stays as history and the consumed watermark is kept. Every
    conclusion active in the old HEAD but not in the target is revoked: for
    each of its evidence episodes a ``suppressed_evidence`` tombstone keyed by
    normalized ``(subject, predicate)`` blocks later dreams from writing the
    claim back from that same evidence.

    Raises:
        LookupError: Unknown snapshot or one that belongs to another project.
        ValueError: The target is already HEAD.
    """
    pid = _snapshot_project(conn, target_snapshot_id, project_id)
    stamp = _utc(now).isoformat()
    with write_transaction(conn):
        head = get_head_snapshot(conn, pid)
        if head is None:
            raise PermissionError(pid)
        if head.snapshot_id == target_snapshot_id:
            raise ValueError("Target snapshot is already HEAD")
        target = load_state(conn, pid, target_snapshot_id)
        current = load_state(conn, pid, head.snapshot_id)

        kept_ids = {n.node_id for n in target.nodes if n.status == "active"}
        kept_triples = {_triple(n) for n in target.nodes if n.status == "active"}
        revoked = [
            n
            for n in current.nodes
            if n.status == "active"
            and n.node_id not in kept_ids
            and _triple(n) not in kept_triples
        ]
        entries = [
            ChangelogEntry(
                "ROLLBACK",
                None,
                _dump({"head": head.snapshot_id, "version": head.version}),
                _dump({"target": target_snapshot_id}),
                f"rolled back to snapshot {target_snapshot_id}; revoked {len(revoked)} conclusion(s)",
                _dump(sorted({e for n in revoked for e in n.episode_ids})),
            )
        ]
        entries += [
            ChangelogEntry(
                "ROLLBACK",
                n.node_id,
                _dump(
                    {"subject": n.subject, "predicate": n.predicate, "object": n.object}
                ),
                None,
                "conclusion revoked; evidence tombstoned",
                _dump(list(n.episode_ids)),
            )
            for n in revoked
        ]
        sid = create_snapshot(
            conn,
            pid,
            head.snapshot_id,
            "rollback",
            target.nodes,
            target.edges,
            target.l0,
            entries,
        )
        conn.executemany(
            """INSERT OR IGNORE INTO suppressed_evidence
               (project_id,conclusion_key,episode_id,rollback_snapshot_id,created_at) VALUES(?,?,?,?,?)""",
            [
                (pid, conclusion_key(n.subject, n.predicate), episode_id, sid, stamp)
                for n in revoked
                for episode_id in n.episode_ids
            ],
        )
    return sid


# --- pin ---------------------------------------------------------------------


def _set_pin(
    conn: sqlite3.Connection,
    node_id: str,
    project_id: str | None,
    scope: str,
    counter: TokenCounter | None,
    now: datetime | None,
) -> str:
    with write_transaction(conn):
        pid = _node_project(conn, node_id, project_id)
        head = get_head_snapshot(conn, pid)
        if head is None:
            raise PermissionError(pid)
        state = load_state(conn, pid, head.snapshot_id)
        node = next(n for n in state.nodes if n.node_id == node_id)
        if node.status != "active":
            raise ValueError(
                f"Node {node_id} is {node.status}; only active nodes can be pinned"
            )
        if node.pin_scope == scope:
            raise ValueError(f"Node {node_id} already has pin_scope={scope}")
        if scope == "l0":
            check_pin_budget(state.nodes, replace(node, pin_scope="l0"), counter)
        updated = [
            replace(n, pin_scope=scope) if n.node_id == node_id else n
            for n in state.nodes
        ]
        pack = pack_l0(
            updated,
            state.edges,
            now=_utc(now),
            counter=counter,
            retained={n.node_id for n in state.nodes if n.in_l0},
        )
        nodes = apply_pack(updated, pack)
        action = "UNPIN" if scope == "none" else "PIN"
        entries = [
            ChangelogEntry(
                action,
                node_id,
                _dump({"pin_scope": node.pin_scope}),
                _dump({"pin_scope": scope}),
                f"{action.lower()} by user (pin_scope={scope})",
                _dump(list(node.episode_ids)),
            ),
            *promotion_changes(state.nodes, nodes),
        ]
        return create_snapshot(
            conn,
            pid,
            head.snapshot_id,
            "pin",
            nodes,
            state.edges,
            pack.entries,
            entries,
        )


def pin(
    conn: sqlite3.Connection,
    node_id: str,
    *,
    project_id: str | None = None,
    scope: str = "l0",
    counter: TokenCounter | None = None,
    now: datetime | None = None,
) -> str:
    """Pin an active HEAD node and return the id of the new ``trigger='pin'`` snapshot.

    ``scope='l1'`` protects the node from automatic SUPERSEDE and demotion.
    ``scope='l0'`` also places it at the top of L0 and is rejected with
    ``L0BudgetError`` when all l0 pins would exceed 1400 tokens.
    """
    if scope not in PIN_SCOPES:
        raise ValueError(f"scope must be one of {', '.join(PIN_SCOPES)}")
    return _set_pin(conn, node_id, project_id, scope, counter, now)


def unpin(
    conn: sqlite3.Connection,
    node_id: str,
    *,
    project_id: str | None = None,
    counter: TokenCounter | None = None,
    now: datetime | None = None,
) -> str:
    """Remove a pin and return the id of the new ``trigger='pin'`` snapshot."""
    return _set_pin(conn, node_id, project_id, "none", counter, now)


__all__ = [
    "L0BudgetError",
    "SnapshotChange",
    "SnapshotState",
    "changelog",
    "diff",
    "load_state",
    "log",
    "pin",
    "rollback",
    "unpin",
    "write_transaction",
]
