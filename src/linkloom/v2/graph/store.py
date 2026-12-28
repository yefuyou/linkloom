"""Additive ``dtg_*`` tables (Track 1 owns ``dt_*``). Created lazily; schema.py and user_version stay untouched."""

import hashlib
import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from urllib.parse import quote, unquote

from ..models import now

DDL = (
    """CREATE TABLE IF NOT EXISTS dtg_links (
        link_id TEXT PRIMARY KEY NOT NULL,
        a_project_id TEXT NOT NULL, a_ref TEXT NOT NULL,
        b_project_id TEXT NOT NULL, b_ref TEXT NOT NULL,
        relation TEXT NOT NULL, reason TEXT NOT NULL, score REAL NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('suggested','confirmed','ignored')),
        origin TEXT NOT NULL DEFAULT 'system' CHECK(origin IN ('system','user')),
        created_at TEXT NOT NULL, decided_at TEXT, note TEXT,
        evidence TEXT NOT NULL DEFAULT '{}',
        UNIQUE(a_project_id, a_ref, b_project_id, b_ref),
        CHECK(a_project_id < b_project_id OR (a_project_id = b_project_id AND a_ref < b_ref))
    )""",
    "CREATE INDEX IF NOT EXISTS dtg_links_status ON dtg_links(status)",
    """CREATE TABLE IF NOT EXISTS dtg_project_notes (
        project_id TEXT PRIMARY KEY NOT NULL, next_steps TEXT NOT NULL DEFAULT '',
        updated_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS dtg_meta (key TEXT PRIMARY KEY NOT NULL, value TEXT NOT NULL)""",
)
NEXT_STEPS_LIMIT = 2000
NOTE_LIMIT = 500
Ref = tuple[str, str]  # (project_id, ref): ref is a node id or "project:<project_id>"


def project_ref(project_id: str) -> str:
    return f"project:{project_id}"


def gid(project_id: str, ref: str) -> str:
    """Opaque public node id that survives ids containing any character."""
    return quote(project_id, safe="") + "|" + quote(ref, safe="")


def parse_gid(value: str) -> Ref:
    project_id, sep, ref = value.partition("|")
    if not sep or not project_id or not ref:
        raise ValueError("无效的节点标识")
    return unquote(project_id), unquote(ref)


def link_id_for(a: Ref, b: Ref) -> str:
    a, b = canonical(a, b)
    return hashlib.sha256(json.dumps([a, b]).encode()).hexdigest()[:20]


def canonical(a: Ref, b: Ref) -> tuple[Ref, Ref]:
    return (a, b) if a <= b else (b, a)


def tables_exist(conn: sqlite3.Connection) -> bool:
    return (
        conn.execute(
            "SELECT count(*) FROM sqlite_master WHERE type='table' AND name IN "
            "('dtg_links','dtg_project_notes','dtg_meta')"
        ).fetchone()[0]
        == 3
    )


@contextmanager
def tx(conn: sqlite3.Connection) -> Iterator[None]:
    nested = conn.in_transaction
    conn.execute("SAVEPOINT dt_write" if nested else "BEGIN IMMEDIATE")
    try:
        yield
        conn.execute("RELEASE dt_write" if nested else "COMMIT")
    except BaseException:
        if nested:
            conn.execute("ROLLBACK TO dt_write")
            conn.execute("RELEASE dt_write")
        elif conn.in_transaction:
            conn.rollback()
        raise


def ensure_tables(conn: sqlite3.Connection) -> None:
    if tables_exist(conn):
        return
    with tx(conn):
        for statement in DDL:
            conn.execute(statement)


# -- links ---------------------------------------------------------------------


def insert_suggestion(
    conn: sqlite3.Connection,
    a: Ref,
    b: Ref,
    *,
    relation: str,
    reason: str,
    score: float,
    evidence: dict,
) -> bool:
    """Insert a pending suggestion. An existing pair in any state is never touched."""
    a, b = canonical(a, b)
    cursor = conn.execute(
        """INSERT OR IGNORE INTO dtg_links(link_id,a_project_id,a_ref,b_project_id,b_ref,
               relation,reason,score,status,origin,created_at,evidence)
           VALUES(?,?,?,?,?,?,?,?, 'suggested','system',?,?)""",
        (
            link_id_for(a, b),
            *a,
            *b,
            relation,
            reason,
            round(score, 4),
            now(),
            json.dumps(evidence, ensure_ascii=False),
        ),
    )
    return cursor.rowcount > 0


def get_link(conn: sqlite3.Connection, link_id: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM dtg_links WHERE link_id=?", (link_id,)).fetchone()


def all_links(conn: sqlite3.Connection, status: str | None = None) -> list[sqlite3.Row]:
    if not tables_exist(conn):
        return []
    sql = "SELECT * FROM dtg_links"
    args: tuple = ()
    if status:
        sql += " WHERE status=?"
        args = (status,)
    return conn.execute(sql + " ORDER BY created_at, link_id", args).fetchall()


def decide(
    conn: sqlite3.Connection, link_id: str, status: str, note: str | None
) -> None:
    """Move a suggestion to confirmed or ignored. Repeating the same decision is a no-op."""
    if status not in ("confirmed", "ignored"):
        raise ValueError("无效的决定")
    if note is not None and (not isinstance(note, str) or len(note) > NOTE_LIMIT):
        raise ValueError(f"备注必须是不超过 {NOTE_LIMIT} 字的文字")
    with tx(conn):
        row = get_link(conn, link_id)
        if row is None:
            raise LookupError("未找到这条发现")
        if row["status"] == status:
            return
        if row["status"] != "suggested":
            raise ValueError("这条发现已经处理过了")
        conn.execute(
            "UPDATE dtg_links SET status=?, decided_at=?, note=? WHERE link_id=?",
            (status, now(), note or None, link_id),
        )


# -- next steps ----------------------------------------------------------------


def get_next_steps(conn: sqlite3.Connection, project_id: str) -> tuple[str, str | None]:
    if not tables_exist(conn):
        return "", None
    row = conn.execute(
        "SELECT next_steps, updated_at FROM dtg_project_notes WHERE project_id=?",
        (project_id,),
    ).fetchone()
    return (row["next_steps"], row["updated_at"]) if row else ("", None)


def set_next_steps(conn: sqlite3.Connection, project_id: str, text: object) -> str:
    if not isinstance(text, str):
        raise ValueError("next_steps 必须是文字")  # noqa: TRY004 - ValueError maps to HTTP 400
    text = text.replace("\r\n", "\n").strip()
    if len(text) > NEXT_STEPS_LIMIT:
        raise ValueError(f"「下一步」不能超过 {NEXT_STEPS_LIMIT} 字")
    ensure_tables(conn)
    stamp = now()
    with tx(conn):
        conn.execute(
            """INSERT INTO dtg_project_notes(project_id,next_steps,updated_at) VALUES(?,?,?)
               ON CONFLICT(project_id) DO UPDATE SET next_steps=excluded.next_steps,
                   updated_at=excluded.updated_at""",
            (project_id, text, stamp),
        )
    return stamp


# -- meta / purge ----------------------------------------------------------------


def get_meta(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM dtg_meta WHERE key=?", (key,)).fetchone()
    return row["value"] if row else None


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO dtg_meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value),
    )


def purge_project_data(conn: sqlite3.Connection, project_id: str) -> None:
    """Remove links (with their stored quotes) and notes that involve a purged project."""
    if not tables_exist(conn):
        return
    with tx(conn):
        conn.execute(
            "DELETE FROM dtg_links WHERE a_project_id=? OR b_project_id=?",
            (project_id, project_id),
        )
        conn.execute("DELETE FROM dtg_project_notes WHERE project_id=?", (project_id,))
        conn.execute("DELETE FROM dtg_meta WHERE key='suggest_fingerprint'")
