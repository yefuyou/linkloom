"""Evolution and handoff boundary checks."""

import pytest

from linkloom.v2 import store
from linkloom.v2.models import Node
from linkloom.v2.retrieval import (
    CrossProjectAccessError,
    NodeNotFoundError,
    blame,
    build_handoff_summary,
    format_handoff_summary,
    neighbors,
    render_handoff_summary,
)
from tests.v2.fixtures.retrieval_seed import seed


def test_history(db):
    seed(db)
    report = blame(db, "v2", project_id="a")
    assert (report.project_id, report.snapshot_id) == ("a", "a2")
    assert report.versions == blame(db, "v1", project_id="a").versions
    old, new = report.versions
    assert (old.node_id, new.node_id) == ("v1", "v2")
    assert [s["version"] for s in old.snapshots] == [1, 2]
    assert old.snapshots[-1]["superseded_by"] == "v2"
    assert [c["action"] for c in old.changelog] == ["ADD", "SUPERSEDE"]
    assert old.changelog[-1]["episode_ids_json"] == '["new"]'
    (episode,) = new.episodes
    assert (
        episode.line_start,
        episode.line_end,
        episode.record_offset,
        episode.content,
    ) == (2, 3, 200, "redacted new")
    assert len(blame(db, "v1", project_id="a", snapshot_id="a1").versions) == 1


@pytest.mark.parametrize("lookup", [neighbors, blame])
def test_scope(db, lookup):
    seed(db)
    with pytest.raises(CrossProjectAccessError):
        lookup(db, "foreign", project_id="a")
    with pytest.raises(NodeNotFoundError):
        lookup(db, "absent", project_id="a")
    assert [
        (e.dst_node_id, e.relation) for e in neighbors(db, "v2", project_id="a")
    ] == [("impl", "provenance"), ("v1", "supersedes")]


def test_handoff(db):
    seed(db)
    summary = build_handoff_summary(db, project_id="a")
    assert summary.imported == ("迁移内容",)
    assert len(summary.decisions) == 1 and "FTS5" in summary.decisions[0]
    assert summary.reasons == (
        "日常查询使用向量检索 → 日常查询用 FTS5，旧向量方案只留作评测（原因：向量检索可作为离线评测的对照组）",
    )
    assert "abc" in summary.progress[0]
    assert summary.conflicts == ("回滚？",)
    text = format_handoff_summary(summary)
    assert text == render_handoff_summary(db, project_id="a")
    assert "迁移内容" not in text.split("Imported / Unverified")[0]
    assert "events.jsonl:2-3" in text
    assert "## 实现进度\n- 未知" in render_handoff_summary(
        db, project_id="a", snapshot_id="a1"
    )


def test_branching_history(db):
    nodes = [
        Node(key, key, status="superseded", superseded_by="current", recorded_at=at)
        for key, at in [("a", "2025-01-01"), ("z", "2025-01-01T01:00:00+02:00")]
    ]
    nodes.append(Node("current", "current", recorded_at="2025-02-01"))
    store.create_snapshot(db, "a", None, "dream", nodes, [], [], [])
    assert [v.node_id for v in blame(db, "current", project_id="a").versions] == [
        "z",
        "a",
        "current",
    ]
