import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
from threading import Barrier

import pytest

from linkloom.v2 import cli
from linkloom.v2.models import ChangelogEntry, Edge, Episode, L0Entry, Node
from linkloom.v2.schema import SCHEMA_VERSION, UNCLASSIFIED_PROJECT_ID
from linkloom.v2.store import (
    StaleParentError,
    append_episode,
    connect,
    create_snapshot,
    get_head_snapshot,
    init_db,
    list_episodes,
    purge_project,
    register_project,
    search_l1,
)


def test_init(db):
    before = db.execute("SELECT * FROM sqlite_schema ORDER BY name").fetchall()
    init_db(db)
    assert db.execute("SELECT * FROM sqlite_schema ORDER BY name").fetchall() == before
    with closing(connect()) as other:
        for conn in (db, other):
            assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
            assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
            assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
            assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


def test_append_only(db):
    append_episode(db, Episode("a", "import", "original"))
    for sql in ("UPDATE l2_episodes SET content='changed'", "DELETE FROM l2_episodes"):
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(sql)
    assert list_episodes(db, "a")[0].content == "original"


def test_identity(db):
    event = Episode("a", "codex", "相同", event_id="one", actor="user")
    first = append_episode(db, event)
    assert append_episode(db, replace(event, episode_id="retry")) == first
    second = append_episode(db, replace(event, event_id="two", episode_id="second"))
    located = Episode(
        "a", "codex", "相同", file_generation="log1", record_offset=0, actor="user"
    )
    third = append_episode(db, located)
    assert append_episode(db, replace(located, episode_id="again")) == third
    fourth = append_episode(
        db, replace(located, record_offset=1, actor="assistant", episode_id="fourth")
    )
    other = append_episode(db, replace(event, project_id="b", episode_id="other"))
    assert len({first, second, third, fourth, other}) == 5
    rows = list_episodes(db, "a")
    assert [r.episode_id for r in rows] == [first, second, third, fourth]
    assert [r.ingest_seq for r in rows] == [1, 2, 3, 4]
    assert rows[0].content_hash == sha256("相同".encode()).hexdigest()
    assert [(r.episode_id, r.ingest_seq) for r in list_episodes(db, "b")] == [
        (other, 1)
    ]


def test_unclassified(db):
    for project in (None, ""):
        append_episode(db, Episode(project, "import", "private"))
    assert (
        db.execute(
            "SELECT count(*) FROM l2_episodes WHERE project_id=?",
            (UNCLASSIFIED_PROJECT_ID,),
        ).fetchone()[0]
        == 2
    )
    for project in ("a", "b", UNCLASSIFIED_PROJECT_ID):
        assert not list_episodes(db, project)
        assert not search_l1(db, project, "private")


def test_writers(db):
    start = Barrier(4, timeout=10)

    def write(worker):
        with closing(connect()) as conn:
            start.wait()
            for i in range(15):
                append_episode(
                    conn, Episode("a", "mcp", "same", event_id=f"{worker}-{i}")
                )

    with ThreadPoolExecutor(4) as pool:
        list(pool.map(write, range(4)))
    assert [e.ingest_seq for e in list_episodes(db, "a")] == list(range(1, 61))


def publish(db, project, parent, node, action="ADD", watermark=None):
    return create_snapshot(
        db,
        project,
        parent,
        "rollback" if action == "ROLLBACK" else "dream",
        [node, Node("ref", "reference")],
        [Edge(node.node_id, "ref", "about")],
        [L0Entry(node.node_id, "active", node.text, 10, 0)],
        [ChangelogEntry(action, node.node_id)],
        watermark,
    )


def test_head_and_rollback(db):
    old = Node("n", "中文关键词 Memory", in_l0=True)
    first = publish(db, "a", None, old)
    for term in ("关键词", "中文", "memory"):
        assert search_l1(db, "a", term)[0]["snapshot_id"] == first
    append_episode(db, Episode("a", "mcp", "next"))
    second = publish(db, "a", first, replace(old, text="revoked"), watermark=1)
    assert not search_l1(db, "a", "Memory")
    assert search_l1(db, "a", "revoked")[0]["snapshot_id"] == second
    with pytest.raises(StaleParentError):
        publish(db, "a", first, old)
    assert get_head_snapshot(db, "a").snapshot_id == second
    third = publish(db, "a", second, old, "ROLLBACK", 0)
    head = get_head_snapshot(db, "a")
    assert (head.snapshot_id, head.version, head.trigger, head.parent_snapshot_id) == (
        third,
        3,
        "rollback",
        second,
    )
    assert (
        db.execute(
            "SELECT consumed_ingest_seq FROM project_watermarks WHERE project_id='a'"
        ).fetchone()[0]
        == 1
    )
    assert not search_l1(db, "a", "revoked")
    assert search_l1(db, "a", "Memory")[0]["snapshot_id"] == third
    assert {r[0] for r in db.execute("SELECT snapshot_id FROM l1_fts")} == {third}
    assert db.execute("SELECT count(*) FROM memory_snapshots").fetchone()[0] == 3
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("UPDATE l1_nodes SET text='rewrite'")


def test_atomicity(db):
    sid = publish(db, "a", None, Node("n", "original"))
    foreign = append_episode(db, Episode("b", "import", "secret"))
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        publish(db, "a", sid, Node("n", "leak", episode_ids=(foreign,)))
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        publish(db, "a", sid, Node("n", "changed"), "INVALID")
    assert get_head_snapshot(db, "a").snapshot_id == sid
    assert search_l1(db, "a", "original")
    assert not search_l1(db, "a", "changed")
    for table in (
        "memory_snapshots",
        "l1_nodes",
        "l1_edges",
        "l0_hot_index",
        "memory_changelog",
    ):
        assert {r[0] for r in db.execute(f"SELECT snapshot_id FROM {table}")} == {sid}


def test_nested(db):
    db.execute("BEGIN IMMEDIATE")
    append_episode(db, Episode("a", "import", "outer"))
    with pytest.raises(sqlite3.IntegrityError):
        publish(db, "a", None, Node("n", "bad"), "INVALID")
    assert len(list_episodes(db, "a")) == 1
    assert get_head_snapshot(db, "a") is None
    db.rollback()
    assert not list_episodes(db, "a")


def test_purge(db):
    for project in ("a", "b"):
        eid = append_episode(db, Episode(project, "import", "source"))
        node = Node("n", "shared", episode_ids=(eid,))
        parent = publish(db, project, None, node)
        sid = publish(db, project, parent, node, "ROLLBACK")
        db.execute(
            "INSERT INTO suppressed_evidence VALUES(?,?,?,?,?)",
            (project, "key", eid, sid, "today"),
        )
        db.execute(
            "INSERT INTO dream_runs(dream_run_id,project_id,started_at,status) VALUES(?,?,?,?)",
            (project, project, "today", "done"),
        )
    assert len(search_l1(db, "a", "shared")) == 1
    purge_project(db, "a")
    with closing(connect()) as conn:
        init_db(conn)
        register_project(conn, "a")
        with pytest.raises(PermissionError):
            append_episode(conn, Episode("a", "import", "new"))
        assert not get_head_snapshot(conn, "a")
        assert not search_l1(conn, "a", "shared")
        assert search_l1(conn, "b", "shared")[0]["snapshot_id"] == sid
        for table in (
            "l2_episodes",
            "memory_snapshots",
            "l1_nodes",
            "l1_edges",
            "l1_provenance",
            "l0_hot_index",
            "memory_changelog",
            "l1_fts",
            "dream_runs",
            "project_watermarks",
            "suppressed_evidence",
        ):
            expected = (
                {"b", UNCLASSIFIED_PROJECT_ID}
                if table == "project_watermarks"
                else {"b"}
            )
            assert {
                r[0] for r in conn.execute(f"SELECT project_id FROM {table}")
            } == expected
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("DELETE FROM l2_episodes")


def test_bitemporal(db):
    node = Node(
        "n",
        "late",
        valid_from="2025-01-01",
        valid_to="2025-02-01",
        recorded_at="2025-03-01",
    )
    sid = publish(db, "a", None, node)
    row = db.execute(
        """SELECT valid_from<=?1 AND (valid_to IS NULL OR ?1<valid_to), recorded_at<=?1
                        FROM l1_nodes WHERE project_id='a' AND snapshot_id=?2 AND node_id='n'""",
        ("2025-01-10", sid),
    ).fetchone()
    assert tuple(row) == (1, 0)


def test_registry(monkeypatch):
    monkeypatch.setattr(cli, "_commands", {})
    cli.register_command("probe", len)
    assert cli.dispatch("probe", ["arg"]) == 1


@pytest.mark.parametrize(
    ("term", "operator"), [("词", "LIKE"), ("中文", "LIKE"), ("关键词", "MATCH")]
)
def test_chinese_search(db, term, operator):
    node = Node("n", "中文关键词")
    first = publish(db, "a", None, node)
    other = publish(db, "b", None, node)
    statements = []
    db.set_trace_callback(statements.append)
    try:
        rows = search_l1(db, "a", term)
    finally:
        db.set_trace_callback(None)
    assert any(f" {operator} " in sql for sql in statements)
    assert [row["snapshot_id"] for row in rows] == [first]
    publish(db, "a", first, Node("next", "新内容"))
    assert not search_l1(db, "a", term)
    assert [row["snapshot_id"] for row in search_l1(db, "b", term)] == [other]
    db.execute("UPDATE projects SET authorized=0 WHERE project_id='b'")
    assert not search_l1(db, "b", term)


@pytest.mark.parametrize(
    ("field", "term"),
    [("subject", "%"), ("predicate", "_"), ("object", "\\"), ("text", "中%")],
)
def test_short_literal(db, field, term):
    node = replace(Node("literal", "plain"), **{field: f"x{term}y"})
    publish(db, "a", None, node)
    assert [row["node_id"] for row in search_l1(db, "a", term)] == ["literal"]


@pytest.mark.parametrize("scope", ["none", "l1", "l0"])
def test_pin_scope(db, scope):
    publish(db, "a", None, Node("n", "text", pin_scope=scope))
    row = db.execute(
        "SELECT pin_scope,in_l0 FROM l1_nodes WHERE node_id='n'"
    ).fetchone()
    assert tuple(row) == (scope, 0)


def test_pin_scope_sql(db):
    db.execute("""INSERT INTO memory_snapshots
        (project_id,snapshot_id,version,created_at,"trigger") VALUES('a','s',1,'today','dream')""")
    db.execute("""INSERT INTO l1_nodes
        (project_id,snapshot_id,node_id,kind,epistemic_status,subject,predicate,object,
         text,recorded_at,status,heat,in_l0)
        VALUES('a','s','n','fact','unverified','','','','text','today','active',0,0)""")
    assert db.execute("SELECT pin_scope FROM l1_nodes").fetchone()[0] == "none"
    with pytest.raises(sqlite3.IntegrityError, match="CHECK.*pin_scope"):
        db.execute("""INSERT INTO l1_nodes
            (project_id,snapshot_id,node_id,kind,epistemic_status,subject,predicate,object,
             text,recorded_at,status,heat,in_l0,pin_scope)
            VALUES('a','s','bad','fact','unverified','','','','text','today','active',0,0,'pinned')""")


def test_failed_publications_preserve_head(db):
    append_episode(db, Episode("a", "import", "source"))
    sid = publish(db, "a", None, Node("original", "原文"), watermark=1)
    with pytest.raises(sqlite3.IntegrityError, match="CHECK.*pin_scope"):
        publish(db, "a", sid, Node("bad", "invalid", pin_scope="pinned"))
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        publish(db, "a", sid, Node("ref", "duplicate"))
    with pytest.raises(StaleParentError, match="watermark"):
        publish(db, "a", sid, Node("back", "older"), watermark=0)
    assert get_head_snapshot(db, "a").snapshot_id == sid
    assert db.execute("SELECT count(*) FROM memory_snapshots").fetchone()[0] == 1
    assert (
        db.execute(
            "SELECT consumed_ingest_seq FROM project_watermarks WHERE project_id='a'"
        ).fetchone()[0]
        == 1
    )
    assert search_l1(db, "a", "原文")[0]["snapshot_id"] == sid


def test_unknown_project_needs_registration(db):
    with pytest.raises(PermissionError):
        append_episode(db, Episode("unknown", "import", "private"))
    assert not db.execute(
        "SELECT 1 FROM projects WHERE project_id='unknown'"
    ).fetchone()


def test_purged_quarantine_rejects_append(db):
    purge_project(db, UNCLASSIFIED_PROJECT_ID)
    init_db(db)
    with pytest.raises(PermissionError):
        append_episode(db, Episode(None, "import", "private"))
    assert not db.execute("SELECT 1 FROM l2_episodes").fetchone()
