"""Product state lives outside the immutable snapshot schema."""

import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import NamedTemporaryFile

from .. import store
from .imports import ingest

DDL = """
CREATE TABLE IF NOT EXISTS dt_episode_org(
 episode_id TEXT PRIMARY KEY REFERENCES l2_episodes ON DELETE CASCADE,
 title TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'unorganized',
 run_id TEXT, organized_at TEXT);
CREATE VIRTUAL TABLE IF NOT EXISTS dt_episode_fts USING fts5(content, episode_id UNINDEXED, tokenize='trigram');
CREATE TABLE IF NOT EXISTS dt_items(
 item_id TEXT PRIMARY KEY, kind TEXT NOT NULL CHECK(kind IN ('knowledge','project','idea')),
 title TEXT NOT NULL, summary TEXT, method TEXT, next_step TEXT, status TEXT,
 created_at TEXT, updated_at TEXT, origin TEXT);
CREATE TABLE IF NOT EXISTS dt_item_evidence(
 item_id TEXT REFERENCES dt_items, episode_id TEXT REFERENCES dt_episode_org ON DELETE CASCADE,
 quote TEXT NOT NULL, PRIMARY KEY(item_id,episode_id,quote));
CREATE TABLE IF NOT EXISTS dt_suggestions(
 suggestion_id TEXT PRIMARY KEY, knowledge_id TEXT REFERENCES dt_items,
 target_id TEXT REFERENCES dt_items, reason TEXT, status TEXT DEFAULT 'pending',
 pair_key TEXT UNIQUE, created_at TEXT, decided_at TEXT);
CREATE TABLE IF NOT EXISTS dt_links(
 link_id TEXT PRIMARY KEY, knowledge_id TEXT REFERENCES dt_items,
 target_id TEXT REFERENCES dt_items, method TEXT, suggestion_id TEXT REFERENCES dt_suggestions,
 created_at TEXT, UNIQUE(knowledge_id,target_id));
CREATE TABLE IF NOT EXISTS dt_organize_runs(
 run_id TEXT PRIMARY KEY, status TEXT, model_status TEXT, organized_count INTEGER DEFAULT 0,
 started_at TEXT, finished_at TEXT, error TEXT);
-- store.purge_project opens this guard only inside its atomic erase.
CREATE TRIGGER IF NOT EXISTS dt_purge AFTER INSERT ON purge_guard
 WHEN NEW.project_id='workspace'
 BEGIN
   DELETE FROM dt_links;
   DELETE FROM dt_suggestions;
   DELETE FROM dt_item_evidence;
   DELETE FROM dt_items;
   DELETE FROM dt_episode_fts;
   DELETE FROM dt_organize_runs;
 END;
CREATE VIEW IF NOT EXISTS dt_episodes AS
 SELECT episode_id,actor AS speaker,coalesce(occurred_at,recorded_at) AS date,
 source,session_id,title,content,ingest_seq,state='organized' AS organized
 FROM l2_episodes JOIN dt_episode_org USING(episode_id) WHERE project_id='workspace';
"""


def initialize(path, demo=False):
    if demo and (path.is_symlink() or (path.exists() and path.stat().st_nlink != 1)):
        raise FileExistsError("演示库路径冲突")
    if demo and path.exists() and path.stat().st_size:
        # Check ownership before opening a WAL writer on a possibly unrelated file.
        try:
            with closing(
                sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
            ) as reader:
                if not reader.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='dt_demo_marker'"
                ).fetchone():
                    raise FileExistsError("演示库文件名已占用")
        except sqlite3.DatabaseError as exc:
            raise FileExistsError("演示库文件名已占用") from exc
    with closing(store.connect(path)) as db:
        store.init_db(db)
        db.executescript(DDL)
        if demo:
            db.execute("CREATE TABLE IF NOT EXISTS dt_demo_marker(id INTEGER)")
            if not db.execute("SELECT 1 FROM dt_episodes LIMIT 1").fetchone():
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    ingest(
                        db,
                        [
                            {
                                "filename": "虚构示例.json",
                                "content": json.dumps(
                                    [
                                        {
                                            "id": "demo-1",
                                            "title": "虚构示例 · 月球花园",
                                            "messages": [
                                                {
                                                    "role": "assistant",
                                                    "content": "虚构示例：先用滴灌管连接月球花园的水箱，再设置定时浇水。",
                                                }
                                            ],
                                        },
                                        {
                                            "id": "demo-2",
                                            "title": "虚构示例 · 花园计划",
                                            "messages": [
                                                {
                                                    "role": "user",
                                                    "content": "虚构示例：我计划给月球花园增加定时浇水系统。",
                                                }
                                            ],
                                        },
                                    ]
                                ),
                            }
                        ],
                        True,
                    )


class Workspace:
    def __init__(self, path):
        self.personal = Path(
            path or os.getenv("LINKLOOM_V2_DB") or "~/.linkloom/v2/memory.db"
        ).expanduser()
        self.demo = self.personal.with_name(
            "demo.db"
            if self.personal.name == "memory.db"
            else self.personal.stem + ".demo.db"
        )
        if self.personal.resolve() == self.demo.resolve():
            raise FileExistsError("个人库和演示库不能指向同一文件")
        self.sidecar = Path(str(self.personal) + ".workspace.json")
        self.mode = "personal"
        if (
            self.sidecar.exists()
            and json.loads(self.sidecar.read_text())["mode"] == "demo"
        ):
            self.mode = "demo"
        initialize(self.active, self.mode == "demo")

    @property
    def active(self):
        return self.demo if self.mode == "demo" else self.personal

    def switch(self, mode, reset=False):
        if mode not in ("personal", "demo"):
            raise ValueError("模式无效")
        if reset:
            # Replace only a recognized demo file, after building a complete seed.
            initialize(self.demo, True)
            with NamedTemporaryFile(dir=self.demo.parent, delete=False) as temp:
                path = Path(temp.name)
            try:
                initialize(path, True)
                path.replace(self.demo)
            finally:
                path.unlink(missing_ok=True)
        else:
            initialize(self.demo if mode == "demo" else self.personal, mode == "demo")
        with NamedTemporaryFile("w", dir=self.sidecar.parent, delete=False) as f:
            json.dump({"mode": mode}, f)
        os.replace(f.name, self.sidecar)
        self.mode = mode
