"""Initial v2 migration. Composite references enforce project ownership."""

import sqlite3

SCHEMA_VERSION = 1
L0_TOKEN_BUDGET = 2000
L0_PINNED_TOKEN_CAP = 1400
UNCLASSIFIED_PROJECT_ID = "__unclassified__"

DDL = """
CREATE TABLE projects (
    project_id TEXT PRIMARY KEY NOT NULL, name TEXT NOT NULL, root_path TEXT,
    created_at TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'active'
        CHECK(status IN ('active','purged')),
    authorized INTEGER NOT NULL DEFAULT 0 CHECK(authorized IN (0,1))
);
CREATE TABLE memory_snapshots (
    snapshot_id TEXT PRIMARY KEY NOT NULL, project_id TEXT NOT NULL REFERENCES projects,
    version INTEGER NOT NULL, parent_snapshot_id TEXT, created_at TEXT NOT NULL,
    "trigger" TEXT NOT NULL CHECK("trigger" IN ('dream','import','rollback','pin')),
    dream_run_id TEXT, is_head INTEGER NOT NULL DEFAULT 0 CHECK(is_head IN (0,1)),
    summary TEXT NOT NULL DEFAULT '',
    UNIQUE(project_id, version), UNIQUE(project_id, snapshot_id),
    FOREIGN KEY(project_id,parent_snapshot_id) REFERENCES memory_snapshots(project_id,snapshot_id)
);
CREATE UNIQUE INDEX one_head ON memory_snapshots(project_id) WHERE is_head=1;
CREATE TABLE project_watermarks (
    project_id TEXT PRIMARY KEY NOT NULL REFERENCES projects,
    head_snapshot_id TEXT, consumed_ingest_seq INTEGER NOT NULL DEFAULT 0
        CHECK(consumed_ingest_seq>=0), updated_at TEXT NOT NULL,
    FOREIGN KEY(project_id,head_snapshot_id) REFERENCES memory_snapshots(project_id,snapshot_id)
);
CREATE TABLE l2_episodes (
    episode_id TEXT PRIMARY KEY NOT NULL, project_id TEXT NOT NULL REFERENCES projects,
    source TEXT NOT NULL CHECK(source IN ('claude_code','codex','grok_build','import','dropin','mcp')),
    session_id TEXT NOT NULL, source_path TEXT, line_start INTEGER, line_end INTEGER,
    content TEXT NOT NULL, content_hash TEXT NOT NULL, occurred_at TEXT, recorded_at TEXT NOT NULL,
    redaction_count INTEGER NOT NULL, ingest_seq INTEGER NOT NULL CHECK(ingest_seq>0),
    actor TEXT NOT NULL CHECK(actor IN ('user','assistant','tool','unknown')),
    origin TEXT NOT NULL, event_id TEXT, file_generation TEXT NOT NULL,
    record_offset INTEGER NOT NULL, run_id TEXT,
    UNIQUE(project_id,ingest_seq), UNIQUE(project_id,episode_id)
);
CREATE UNIQUE INDEX event_identity ON l2_episodes(project_id,source,session_id,event_id)
    WHERE event_id IS NOT NULL;
CREATE UNIQUE INDEX record_identity ON l2_episodes(
    project_id,source,file_generation,record_offset,content_hash) WHERE event_id IS NULL;
CREATE TABLE suppressed_evidence (
    project_id TEXT NOT NULL, conclusion_key TEXT NOT NULL, episode_id TEXT NOT NULL,
    rollback_snapshot_id TEXT NOT NULL, created_at TEXT NOT NULL,
    PRIMARY KEY(project_id,conclusion_key,episode_id,rollback_snapshot_id),
    FOREIGN KEY(project_id,episode_id) REFERENCES l2_episodes(project_id,episode_id),
    FOREIGN KEY(project_id,rollback_snapshot_id) REFERENCES memory_snapshots(project_id,snapshot_id)
);
CREATE TABLE l1_nodes (
    node_id TEXT NOT NULL, project_id TEXT NOT NULL, snapshot_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('profile','preference','project_state','code_decision','idea','fact')),
    epistemic_status TEXT NOT NULL CHECK(epistemic_status IN
        ('idea','confirmed_decision','implementation_observation','unverified')),
    code_ref_json TEXT, subject TEXT NOT NULL, predicate TEXT NOT NULL, object TEXT NOT NULL,
    text TEXT NOT NULL, valid_from TEXT, valid_to TEXT, recorded_at TEXT NOT NULL,
    superseded_by TEXT, status TEXT NOT NULL CHECK(status IN ('active','superseded','archived')),
    pin_scope TEXT NOT NULL DEFAULT 'none' CHECK(pin_scope IN ('none','l1','l0')),
    heat REAL NOT NULL, in_l0 INTEGER NOT NULL,
    PRIMARY KEY(project_id,snapshot_id,node_id),
    FOREIGN KEY(project_id,snapshot_id) REFERENCES memory_snapshots(project_id,snapshot_id)
);
CREATE TABLE l1_edges (
    edge_id TEXT NOT NULL, project_id TEXT NOT NULL, snapshot_id TEXT NOT NULL,
    src_node_id TEXT NOT NULL, dst_node_id TEXT NOT NULL, relation TEXT NOT NULL, recorded_at TEXT NOT NULL,
    PRIMARY KEY(project_id,snapshot_id,edge_id),
    FOREIGN KEY(project_id,snapshot_id,src_node_id) REFERENCES l1_nodes,
    FOREIGN KEY(project_id,snapshot_id,dst_node_id) REFERENCES l1_nodes
);
CREATE TABLE l1_provenance (
    project_id TEXT NOT NULL, snapshot_id TEXT NOT NULL, node_id TEXT NOT NULL, episode_id TEXT NOT NULL,
    PRIMARY KEY(project_id,snapshot_id,node_id,episode_id),
    FOREIGN KEY(project_id,snapshot_id,node_id) REFERENCES l1_nodes,
    FOREIGN KEY(project_id,episode_id) REFERENCES l2_episodes(project_id,episode_id)
);
CREATE VIRTUAL TABLE l1_fts USING fts5(subject,predicate,object,text,
    project_id UNINDEXED,snapshot_id UNINDEXED,node_id UNINDEXED,tokenize='trigram');
INSERT INTO l1_fts(l1_fts, rank) VALUES('secure-delete', 1);
CREATE TABLE l0_hot_index (
    project_id TEXT NOT NULL, snapshot_id TEXT NOT NULL, entry_id TEXT NOT NULL, node_id TEXT NOT NULL,
    section TEXT NOT NULL CHECK(section IN ('profile','active','directory')),
    text TEXT NOT NULL, token_estimate INTEGER NOT NULL CHECK(token_estimate>=0), position INTEGER NOT NULL,
    PRIMARY KEY(project_id,snapshot_id,entry_id),
    FOREIGN KEY(project_id,snapshot_id,node_id) REFERENCES l1_nodes
);
CREATE TABLE memory_changelog (
    change_id TEXT PRIMARY KEY NOT NULL, snapshot_id TEXT NOT NULL, project_id TEXT NOT NULL,
    action TEXT NOT NULL CHECK(action IN ('ADD','SUPERSEDE','COEXIST','DISCARD','NORMALIZE',
        'PROMOTE','DEMOTE','PIN','UNPIN','ROLLBACK')),
    node_id TEXT, before_json TEXT, after_json TEXT, reason TEXT, episode_ids_json TEXT,
    FOREIGN KEY(project_id,snapshot_id) REFERENCES memory_snapshots(project_id,snapshot_id)
);
CREATE TABLE dream_runs (
    dream_run_id TEXT PRIMARY KEY NOT NULL, project_id TEXT NOT NULL REFERENCES projects,
    started_at TEXT NOT NULL, finished_at TEXT, status TEXT NOT NULL, runner TEXT,
    input_snapshot_id TEXT, output_snapshot_id TEXT, error TEXT,
    lock_owner_pid INTEGER, lock_expires_at TEXT,
    FOREIGN KEY(project_id,input_snapshot_id) REFERENCES memory_snapshots(project_id,snapshot_id),
    FOREIGN KEY(project_id,output_snapshot_id) REFERENCES memory_snapshots(project_id,snapshot_id)
);
CREATE INDEX project_runs ON dream_runs(project_id,lock_expires_at);
CREATE TABLE purge_guard (project_id TEXT PRIMARY KEY NOT NULL REFERENCES projects);
"""

SNAPSHOT_TABLES = (
    "l1_edges",
    "l1_provenance",
    "l0_hot_index",
    "memory_changelog",
    "l1_nodes",
)


def migrate(conn: sqlite3.Connection) -> None:
    """Install append-only tables and publication guards in the caller's transaction.

    Raises ValueError if the database requires a newer schema.
    """
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version > SCHEMA_VERSION:
        raise ValueError("Unsupported newer memory database")
    if version == SCHEMA_VERSION:
        return

    # executescript would commit the caller's transaction.
    for statement in DDL.split(";"):
        if statement.strip():
            conn.execute(statement)
    for table in (*SNAPSHOT_TABLES, "memory_snapshots", "l2_episodes"):
        update = "UPDATE"
        if table == "memory_snapshots":
            update += """ OF snapshot_id,project_id,version,parent_snapshot_id,
                         created_at,"trigger",dream_run_id,summary"""
        conn.execute(f"""
            CREATE TRIGGER immutable_{table} BEFORE {update} ON {table}
            BEGIN SELECT RAISE(ABORT,'immutable record'); END
        """)
        conn.execute(f"""
            CREATE TRIGGER protect_{table} BEFORE DELETE ON {table}
            WHEN NOT EXISTS (SELECT 1 FROM purge_guard WHERE project_id=OLD.project_id)
            BEGIN SELECT RAISE(ABORT,'purge required'); END
        """)
    for table in SNAPSHOT_TABLES:
        conn.execute(f"""
            CREATE TRIGGER sealed_{table} BEFORE INSERT ON {table}
            WHEN EXISTS (
                SELECT 1 FROM memory_snapshots s JOIN memory_snapshots head
                  ON head.project_id=s.project_id AND head.is_head=1
                WHERE s.snapshot_id=NEW.snapshot_id AND s.version<=head.version
            )
            BEGIN SELECT RAISE(ABORT,'published snapshot'); END
        """)
    conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
