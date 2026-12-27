"""Transactional storage for already-redacted episodes and complete snapshots."""

import os
import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path

from .models import ChangelogEntry, Edge, Episode, L0Entry, Node, Snapshot, new_id, now
from .schema import SNAPSHOT_TABLES, UNCLASSIFIED_PROJECT_ID, migrate


class StaleParentError(RuntimeError):
    """The expected parent is no longer HEAD."""


def connect(db_path: str | None = None) -> sqlite3.Connection:
    """Open a thread-local WAL connection. LINKLOOM_V2_DB overrides the default path."""
    path = Path(
        db_path or os.getenv("LINKLOOM_V2_DB") or "~/.linkloom/v2/memory.db"
    ).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA recursive_triggers=ON")
    conn.execute("PRAGMA secure_delete=ON")
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


@contextmanager
def _write(conn: sqlite3.Connection) -> Iterator[None]:
    nested = conn.in_transaction
    conn.execute("SAVEPOINT v2_write" if nested else "BEGIN IMMEDIATE")
    try:
        yield
        conn.execute("RELEASE v2_write" if nested else "COMMIT")
    except BaseException:
        if conn.in_transaction:
            if nested:
                conn.execute("ROLLBACK TO v2_write")
                conn.execute("RELEASE v2_write")
            else:
                conn.rollback()
        raise


def init_db(conn: sqlite3.Connection) -> None:
    """Atomically initialize storage and the inaccessible unclassified project."""
    with _write(conn):
        migrate(conn)
        register_project(conn, UNCLASSIFIED_PROJECT_ID, authorized=False)


def register_project(
    conn: sqlite3.Connection,
    project_id: str,
    name: str | None = None,
    root_path: str | None = None,
    *,
    authorized: bool = True,
) -> None:
    """Register once. Repeated registration never restores revoked access."""
    if not project_id:
        raise ValueError("Missing project ID")
    with _write(conn):
        created = now()
        row = conn.execute(
            """INSERT INTO projects(project_id,name,root_path,created_at,authorized)
               VALUES(?,?,?,?,?) ON CONFLICT(project_id) DO NOTHING""",
            (project_id, name or project_id, root_path, created, authorized),
        )
        if row.rowcount:
            conn.execute(
                "INSERT INTO project_watermarks(project_id,updated_at) VALUES(?,?)",
                (project_id, created),
            )


def _insert(conn, table, values):
    # Only internal table names and dataclass fields form SQL identifiers.
    columns = ",".join(values)
    params = ",".join("?" for _ in values)
    conn.execute(
        f"INSERT INTO {table} ({columns}) VALUES ({params})", tuple(values.values())
    )


def _require_access(conn, project_id):
    if not conn.execute(
        "SELECT 1 FROM projects WHERE project_id=? AND authorized AND status='active'",
        (project_id,),
    ).fetchone():
        raise PermissionError(project_id)


def append_episode(conn: sqlite3.Connection, episode: Episode) -> str:
    """Append a redacted event or return the existing ID without consuming a sequence.

    Within each project and source, retries match by session and event ID or
    by file generation, offset and content hash. The writer lock serializes
    per-project ingest_seq allocation. Missing projects go to quarantine.

    Raises:
        PermissionError: An explicit project is unknown, unauthorized or purged.
    """
    project = episode.project_id or UNCLASSIFIED_PROJECT_ID
    data = asdict(episode)
    data.update(
        project_id=project,
        content_hash=episode.content_hash
        or sha256(episode.content.encode()).hexdigest(),
        recorded_at=episode.recorded_at or now(),
        origin=episode.origin
        or (
            episode.source
            if episode.source in ("import", "dropin", "mcp")
            else "cli_jsonl"
        ),
        file_generation=episode.file_generation
        or episode.source_path
        or episode.session_id,
        record_offset=episode.record_offset
        if episode.record_offset is not None
        else episode.line_start,
    )
    # An unlocated event has no replay key beyond its own identity.
    if data["record_offset"] is None:
        data.update(
            record_offset=0,
            file_generation=episode.file_generation or episode.episode_id,
        )
    if episode.event_id is not None:
        identity = "session_id=:session_id AND event_id=:event_id"
    else:
        identity = """event_id IS NULL AND file_generation=:file_generation
                      AND record_offset=:record_offset AND content_hash=:content_hash"""
    with _write(conn):
        if project == UNCLASSIFIED_PROJECT_ID:
            if not conn.execute(
                "SELECT 1 FROM projects WHERE project_id=? AND status='active'",
                (project,),
            ).fetchone():
                raise PermissionError(project)
        else:
            _require_access(conn, project)
        existing = conn.execute(
            "SELECT episode_id FROM l2_episodes WHERE project_id=:project_id AND source=:source AND "
            + identity,
            data,
        ).fetchone()
        if existing:
            return existing[0]
        data["ingest_seq"] = conn.execute(
            "SELECT coalesce(max(ingest_seq),0)+1 FROM l2_episodes WHERE project_id=?",
            (project,),
        ).fetchone()[0]
        _insert(conn, "l2_episodes", data)
        return episode.episode_id


def list_episodes(conn: sqlite3.Connection, project_id: str) -> list[Episode]:
    """Return accessible events in ingest order, or an empty list for hidden projects."""
    rows = conn.execute(
        """SELECT e.* FROM l2_episodes e JOIN projects USING(project_id)
           WHERE project_id=? AND authorized AND status='active' ORDER BY ingest_seq""",
        (project_id,),
    )
    return [Episode(**row) for row in rows]


def get_head_snapshot(conn: sqlite3.Connection, project_id: str) -> Snapshot | None:
    """Return the visible HEAD or None if absent or inaccessible."""
    row = conn.execute(
        """SELECT s.* FROM project_watermarks w JOIN projects USING(project_id)
           JOIN memory_snapshots s USING(project_id)
           WHERE w.project_id=? AND s.snapshot_id=w.head_snapshot_id AND authorized AND status='active'""",
        (project_id,),
    ).fetchone()
    return Snapshot(**row) if row else None


def create_snapshot(
    conn: sqlite3.Connection,
    project_id: str,
    parent_id: str | None,
    trigger: str,
    nodes: Iterable[Node],
    edges: Iterable[Edge],
    l0_entries: Iterable[L0Entry],
    changelog: Iterable[ChangelogEntry],
    watermark: int | None = None,
) -> str:
    """Publish a complete snapshot and return its ID.

    Compare and swap HEAD against parent_id (None for initial publication).
    Replace the project's FTS rows in the same transaction. Rollbacks create
    new versions and preserve the consumed watermark regardless of input.

    Raises:
        PermissionError: The project is inaccessible.
        StaleParentError: HEAD changed or the watermark would decrease.
        sqlite3.IntegrityError: Snapshot data violates a schema constraint.
    """
    with _write(conn):
        _require_access(conn, project_id)
        head = get_head_snapshot(conn, project_id)
        if (head.snapshot_id if head else None) != parent_id:
            raise StaleParentError(project_id)
        sid = new_id()
        scope = {"project_id": project_id, "snapshot_id": sid}
        created = now()
        conn.execute(
            """INSERT INTO memory_snapshots
               (project_id,snapshot_id,version,parent_snapshot_id,created_at,"trigger")
               VALUES(?,?,?,?,?,?)""",
            (
                project_id,
                sid,
                head.version + 1 if head else 1,
                parent_id,
                created,
                trigger,
            ),
        )
        for node in nodes:
            data = asdict(node)
            evidence = data.pop("episode_ids")
            _insert(conn, "l1_nodes", data | scope)
            conn.executemany(
                "INSERT INTO l1_provenance(project_id,snapshot_id,node_id,episode_id) VALUES(?,?,?,?)",
                ((project_id, sid, node.node_id, eid) for eid in evidence),
            )
        for table, items in (
            ("l1_edges", edges),
            ("l0_hot_index", l0_entries),
            ("memory_changelog", changelog),
        ):
            for item in items:
                _insert(conn, table, asdict(item) | scope)

        if trigger == "rollback":
            watermark = None
        updated = conn.execute(
            """UPDATE project_watermarks SET head_snapshot_id=?, updated_at=?,
                   consumed_ingest_seq=coalesce(?,consumed_ingest_seq)
               WHERE project_id=? AND head_snapshot_id IS ?
                 AND (? IS NULL OR consumed_ingest_seq<=?)""",
            (sid, created, watermark, project_id, parent_id, watermark, watermark),
        )
        if updated.rowcount != 1:
            raise StaleParentError("HEAD or watermark changed")
        conn.execute(
            "UPDATE memory_snapshots SET is_head=0 WHERE project_id=? AND is_head=1",
            (project_id,),
        )
        conn.execute(
            "UPDATE memory_snapshots SET is_head=1 WHERE snapshot_id=?", (sid,)
        )
        conn.execute("DELETE FROM l1_fts WHERE project_id=?", (project_id,))
        conn.execute(
            """INSERT INTO l1_fts(subject,predicate,object,text,project_id,snapshot_id,node_id)
               SELECT subject,predicate,object,text,project_id,snapshot_id,node_id
               FROM l1_nodes WHERE project_id=? AND snapshot_id=?""",
            (project_id, sid),
        )
        return sid


def search_l1(
    conn: sqlite3.Connection, project_id: str, query: str
) -> list[sqlite3.Row]:
    """Find literal substrings in accessible HEAD nodes, ordered by node ID.

    Python len counts Unicode code points. SQLite FTS5 needs at least three
    to form a trigram, so shorter inputs use escaped LIKE patterns.
    """
    if not query or project_id == UNCLASSIFIED_PROJECT_ID:
        return []
    if len(query) >= 3:
        match = "l1_fts MATCH ?"
        args = ['"' + query.replace('"', '""') + '"']
    else:
        escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        match = r"""f.subject LIKE ? ESCAPE '\' OR f.predicate LIKE ? ESCAPE '\'
                   OR f.object LIKE ? ESCAPE '\' OR f.text LIKE ? ESCAPE '\'"""
        args = [f"%{escaped}%"] * 4
    return conn.execute(
        f"""SELECT f.* FROM l1_fts f JOIN project_watermarks w USING(project_id)
            JOIN projects USING(project_id)
            WHERE f.project_id=? AND f.snapshot_id=w.head_snapshot_id
              AND authorized AND status='active' AND ({match}) ORDER BY f.node_id""",
        (project_id, *args),
    ).fetchall()


def purge_project(conn: sqlite3.Connection, project_id: str) -> None:
    """Erase project memory atomically and retain a revoked project tombstone.

    Call only after explicit confirmation and stopping the project's jobs.
    Repeated calls are safe. Source files and backups remain untouched.
    """
    with _write(conn):
        result = conn.execute(
            """UPDATE projects SET authorized=0,status='purged',name='',root_path=NULL
               WHERE project_id=?""",
            (project_id,),
        )
        if not result.rowcount:
            return
        conn.execute("INSERT INTO purge_guard VALUES(?)", (project_id,))
        for table in (
            "l1_fts",
            "suppressed_evidence",
            "dream_runs",
            "project_watermarks",
            *SNAPSHOT_TABLES,
            "memory_snapshots",
            "l2_episodes",
            "purge_guard",
        ):
            conn.execute(f"DELETE FROM {table} WHERE project_id=?", (project_id,))
