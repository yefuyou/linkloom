"""Evolution history and redacted source evidence."""

from collections import defaultdict
from dataclasses import dataclass, fields
from sqlite3 import Connection, Row

from ..models import Episode, Node
from .temporal import _node, _utc


@dataclass(frozen=True)
class BlameVersion(Node):
    """Snapshot-local node plus its publication history across the project."""

    snapshots: tuple[dict[str, object], ...] = ()
    changelog: tuple[dict[str, object], ...] = ()
    episodes: tuple[Episode, ...] = ()


@dataclass(frozen=True)
class BlameReport:
    project_id: str
    snapshot_id: str
    node_id: str
    versions: tuple[BlameVersion, ...]


def _episodes(conn: Connection, row: Row) -> tuple[Episode, ...]:
    rows = conn.execute(
        """SELECT e.* FROM l1_provenance p
        JOIN l2_episodes e USING(project_id,episode_id)
        WHERE p.project_id=? AND p.snapshot_id=? AND p.node_id=? ORDER BY e.ingest_seq""",
        (row["project_id"], row["snapshot_id"], row["node_id"]),
    )
    return tuple(Episode(**e) for e in rows)


def _version(conn: Connection, row: Row) -> BlameVersion:
    args = (row["project_id"], row["node_id"])
    appearances = conn.execute(
        """SELECT snapshot_id,version,created_at,status,superseded_by
        FROM memory_snapshots JOIN l1_nodes USING(project_id,snapshot_id)
        WHERE project_id=? AND node_id=? ORDER BY version""",
        args,
    )
    changes = conn.execute(
        """SELECT c.*,s.version FROM memory_changelog c
        JOIN memory_snapshots s USING(project_id,snapshot_id)
        WHERE project_id=? AND node_id=? ORDER BY version,change_id""",
        args,
    )
    episodes = _episodes(conn, row)
    data = {f.name: row[f.name] for f in fields(Node) if f.name != "episode_ids"}
    return BlameVersion(
        **data,
        episode_ids=tuple(e.episode_id for e in episodes),
        snapshots=tuple(map(dict, appearances)),
        changelog=tuple(map(dict, changes)),
        episodes=episodes,
    )


def blame(
    conn: Connection, node_id: str, *, project_id: str, snapshot_id: str | None = None
) -> BlameReport:
    """Walk predecessors then successors, guarding against malformed cycles."""
    start = _node(conn, project_id, snapshot_id, node_id)
    sid = start["snapshot_id"]
    nodes = {
        r["node_id"]: r
        for r in conn.execute(
            "SELECT * FROM l1_nodes WHERE project_id=? AND snapshot_id=? ORDER BY node_id",
            (project_id, sid),
        )
    }
    parents: dict[str, list[str]] = defaultdict(list)
    for key, row in nodes.items():
        if row["superseded_by"]:
            parents[row["superseded_by"]].append(key)
    seen = set()
    stack = [node_id]
    chain = []
    while stack:
        key = stack.pop()
        if key not in seen:
            seen.add(key)
            chain.append(nodes[key])
            stack.extend(parents[key])
    key = start["superseded_by"]
    while key in nodes and key not in seen:
        seen.add(key)
        chain.append(nodes[key])
        key = nodes[key]["superseded_by"]
    chain.sort(
        key=lambda r: (
            _utc(r["recorded_at"]),
            r["valid_from"] is not None,
            _utc(r["valid_from"]) if r["valid_from"] else None,
            r["node_id"],
        )
    )
    return BlameReport(
        project_id, sid, node_id, tuple(_version(conn, row) for row in chain)
    )
