"""UTC comparison and shared access checks for snapshot reads."""

from datetime import UTC, datetime
from sqlite3 import Connection, Row

from ..schema import UNCLASSIFIED_PROJECT_ID
from . import (
    CrossProjectAccessError,
    NodeNotFoundError,
    ProjectAccessError,
    SnapshotNotFoundError,
)


def _utc(value: str) -> datetime:
    """Date-only and naive ISO values denote UTC midnight and UTC respectively."""
    dt = datetime.fromisoformat(value.removesuffix("Z"))
    return dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)


def _valid(row: Row, at: datetime) -> bool:
    return (not row["valid_from"] or _utc(row["valid_from"]) <= at) and (
        not row["valid_to"] or at < _utc(row["valid_to"])
    )


def _current(row: Row) -> bool:
    return row["status"] == "active" and row["superseded_by"] is None


def _snapshot(
    conn: Connection,
    project_id: str,
    snapshot_id: str | None,
    recorded: datetime | None = None,
) -> Row | None:
    project = conn.execute(
        "SELECT status,authorized FROM projects WHERE project_id=?", (project_id,)
    ).fetchone()
    if project_id == UNCLASSIFIED_PROJECT_ID:
        raise ProjectAccessError("unclassified", project_id=project_id)
    if not project:
        raise ProjectAccessError("unknown", project_id=project_id)
    if project["status"] != "active" or not project["authorized"]:
        raise ProjectAccessError(
            "purged" if project["status"] == "purged" else "unauthorized",
            project_id=project_id,
        )
    sql = "SELECT * FROM memory_snapshots WHERE project_id=?"
    if snapshot_id is not None:
        row = conn.execute(
            sql + " AND snapshot_id=?", (project_id, snapshot_id)
        ).fetchone()
        if row is None:
            raise SnapshotNotFoundError(
                "snapshot_not_found", project_id=project_id, snapshot_id=snapshot_id
            )
        return row
    if recorded is None:
        return conn.execute(sql + " AND is_head=1", (project_id,)).fetchone()
    candidates = (
        (_utc(s["created_at"]), s["version"], s)
        for s in conn.execute(sql, (project_id,))
    )
    latest = max((item for item in candidates if item[0] <= recorded), default=None)
    return latest[2] if latest else None


def _node(
    conn: Connection, project_id: str, snapshot_id: str | None, node_id: str
) -> Row:
    snapshot = _snapshot(conn, project_id, snapshot_id)
    sid = snapshot["snapshot_id"] if snapshot else None
    row = conn.execute(
        "SELECT * FROM l1_nodes WHERE project_id=? AND snapshot_id=? AND node_id=?",
        (project_id, sid, node_id),
    ).fetchone()
    if row:
        return row
    if conn.execute(
        "SELECT 1 FROM l1_nodes WHERE project_id<>? AND node_id=? LIMIT 1",
        (project_id, node_id),
    ).fetchone():
        raise CrossProjectAccessError(
            "cross_project", project_id=project_id, snapshot_id=sid, node_id=node_id
        )
    raise NodeNotFoundError(
        "node_not_found", project_id=project_id, snapshot_id=sid, node_id=node_id
    )
