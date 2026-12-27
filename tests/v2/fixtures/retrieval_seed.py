"""Small fixed publications using the real store, including its HEAD-only FTS."""

from dataclasses import replace
from sqlite3 import Connection
from unittest.mock import patch

from linkloom.v2 import store
from linkloom.v2.models import ChangelogEntry, Edge, Episode, L0Entry, Node

JAN = "2025-01-01"
FEB = "2025-02-01T00:00:00Z"


def seed(db: Connection, *, old_text: str = "日常查询使用向量检索") -> None:
    """Populate a fresh initialized database."""
    for project in ("a", "b"):
        store.register_project(db, project)
    for i, eid in enumerate(("old", "new", "imported"), 1):
        source = "import" if i == 3 else "codex"
        store.append_episode(
            db,
            Episode(
                "a",
                source,
                "redacted " + eid,
                episode_id=eid,
                actor="unknown" if i == 3 else "user",
                source_path="events.jsonl",
                line_start=i,
                line_end=i + 1,
                record_offset=100 * i,
                recorded_at=JAN if i == 1 else FEB,
            ),
        )
    old = Node(
        "v1",
        old_text,
        subject="Search",
        epistemic_status="confirmed_decision",
        recorded_at=JAN,
        valid_from=JAN,
        episode_ids=("old",),
    )
    hot = L0Entry("v1", "active", old.text, 1, 0, "entry")
    with (
        patch.object(store, "new_id", return_value="a1"),
        patch.object(store, "now", return_value=JAN),
    ):
        store.create_snapshot(
            db,
            "a",
            None,
            "dream",
            [old],
            [],
            [hot],
            [ChangelogEntry("ADD", "v1", change_id="add")],
        )
    new = replace(
        old,
        node_id="v2",
        text="日常查询用 FTS5，旧向量方案只留作评测",
        recorded_at=FEB,
        valid_from=FEB,
        pin_scope="l0",
        episode_ids=("new",),
    )
    nodes = [
        replace(old, status="superseded", superseded_by="v2", valid_to=FEB),
        new,
        Node(
            "impl",
            "English keyword lookup",
            recorded_at=FEB,
            epistemic_status="implementation_observation",
            code_ref_json='{"commit":"abc"}',
            episode_ids=("new",),
        ),
        Node("import", "迁移内容", recorded_at=FEB, episode_ids=("imported",)),
        Node("idea", "回滚？", recorded_at=FEB, epistemic_status="idea"),
        Node("late", 'late 100% _ \\ a"b', recorded_at="2025-03-01"),
        Node("pin", "甲" * 1400, recorded_at=FEB, pin_scope="l0"),
    ]
    entries = [
        replace(hot, node_id="v2", text=new.text),
        L0Entry("pin", "active", "甲" * 1400, 1, 1, "big"),
        L0Entry("idea", "directory", "回滚", 9999, 2, "small"),
    ]
    with (
        patch.object(store, "new_id", return_value="a2"),
        patch.object(store, "now", return_value=FEB),
    ):
        store.create_snapshot(
            db,
            "a",
            "a1",
            "dream",
            nodes,
            [Edge("v2", "idea", "related", "edge", FEB)],
            entries,
            [
                ChangelogEntry(
                    "SUPERSEDE",
                    "v1",
                    reason="保留评测基线",
                    episode_ids_json='["new"]',
                    change_id="change",
                ),
                ChangelogEntry(
                    "SUPERSEDE",
                    "v2",
                    reason="向量检索可作为离线评测的对照组",
                    episode_ids_json='["new"]',
                    change_id="replacement",
                ),
            ],
        )
    with (
        patch.object(store, "new_id", return_value="b1"),
        patch.object(store, "now", return_value=FEB),
    ):
        store.create_snapshot(
            db,
            "b",
            None,
            "dream",
            [Node("foreign", "向量检索", recorded_at=FEB)],
            [],
            [replace(hot, node_id="foreign", text="向量检索")],
            [],
        )
