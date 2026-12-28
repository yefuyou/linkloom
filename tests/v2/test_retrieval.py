"""Offline retrieval, time boundaries and command integration."""

import importlib
import json
import sys
from contextlib import closing

import pytest

from linkloom.v2 import cli, store
from linkloom.v2.retrieval import (
    FallbackCounter,
    ProjectAccessError,
    SnapshotNotFoundError,
    blame,
    clear_l0_cache,
    default_token_counter,
    load_l0,
    render_handoff_summary,
    search_l1,
)
from linkloom.v2.schema import UNCLASSIFIED_PROJECT_ID
from tests.v2.fixtures.retrieval_seed import seed


@pytest.fixture
def memory(db):
    seed(db)
    return db


@pytest.mark.parametrize(
    ("query", "mode", "nid"),
    [
        ("滚", "like", "idea"),
        ("回滚", "like", "idea"),
        ("日常查", "trigram", "v2"),
        ("KEYWORD", "trigram", "impl"),
        ("%", "like", "late"),
        ("_", "like", "late"),
        ("\\", "like", "late"),
        ('a"b', "trigram", "late"),
    ],
)
def test_literal(memory, query, mode, nid):
    hits = search_l1(memory, query, project_id="a")
    assert hits[0].node_id == nid
    assert hits[0].explain["match_mode"] == mode
    assert hits[0].explain["matched_fields"] == ["text"]
    assert all(h.project_id == "a" for h in hits)


def test_times(memory):
    def lookup(**kwargs):
        return search_l1(memory, "日常查询", project_id="a", **kwargs)

    assert {h.node_id for h in lookup()} == {"v2", "impl"}
    (old,) = lookup(as_of_valid="2025-01-31T23:59:59Z")
    assert old.node_id == "v1" and old.is_historical
    assert lookup(as_of_valid="2025-02-01T08:00:00+08:00") == lookup(
        as_of_valid="2025-02-01"
    )
    assert lookup(as_of_valid="2025-02-01")[0].node_id == "v2"
    assert {h.node_id for h in lookup(include_superseded=True)} == {"v1", "v2", "impl"}
    assert lookup(as_of_recorded="2024-12-31") == []
    (past,) = lookup(as_of_recorded="2025-01-30")
    assert (past.snapshot_id, past.explain["match_mode"]) == ("a1", "like")
    assert lookup(snapshot_id="a1")[0].node_id == "v1"
    assert not search_l1(memory, "late", project_id="a", as_of_recorded="2025-02-02")
    assert not search_l1(memory, "向量检索", project_id="a")
    assert search_l1(memory, "向量检索", project_id="b")[0].node_id == "foreign"


def test_rank_and_explain(memory):
    hits = search_l1(memory, "日常 FTS5 回滚", project_id="a")
    assert hits == search_l1(memory, "日常 FTS5 回滚", project_id="a")
    assert hits == sorted(hits, key=lambda h: (-h.score, h.node_id))
    assert hits[0].explain["matched_terms"] == ["日常", "FTS5"]
    assert {h.node_id: h.explain["via"] for h in hits} == {
        "v2": None,
        "idea": None,
        "impl": "provenance",
    }
    assert (
        search_l1(memory, "", project_id="a", entity="SEARCH")[0].explain["match_mode"]
        == "entity"
    )
    assert not search_l1(memory, "FTS5", project_id="a", entity="sea")
    chain = search_l1(memory, "FTS5", project_id="a", include_superseded=True)
    assert next(h for h in chain if h.node_id == "v1").explain["via"] == "supersedes"


def test_index(memory):
    index = load_l0(memory, project_id="a")
    assert [e.node_id for e in index.entries] == ["v2", "idea"]
    assert index.truncated_pinned_count == index.truncated_count == 1
    assert index.pinned_token_count <= 1400
    assert index.token_count == default_token_counter().count(index.text)
    assert (
        load_l0(memory, project_id="a", token_budget=index.pinned_token_count).entries
        == index.entries[:1]
    )
    assert load_l0(memory, project_id="a") is index
    assert load_l0(memory, project_id="b").text == "向量检索"
    assert load_l0(memory, project_id="a", snapshot_id="a1").entries[0].node_id == "v1"
    clear_l0_cache()
    assert load_l0(memory, project_id="a") is not index
    store.register_project(memory, "empty")
    assert not load_l0(memory, project_id="empty").entries


def test_fallback(monkeypatch):
    monkeypatch.setitem(sys.modules, "tiktoken", None)
    counter = default_token_counter()
    assert isinstance(counter, FallbackCounter)
    assert (
        counter.count("中文 abcde! x") == FallbackCounter().count("中文 abcde! x") == 6
    )


def test_denied(memory):
    with pytest.raises(SnapshotNotFoundError):
        search_l1(memory, "向量", project_id="a", snapshot_id="b1")
    with pytest.raises(SnapshotNotFoundError):
        render_handoff_summary(memory, project_id="a", snapshot_id="b1")
    index = load_l0(memory, project_id="a")
    store.purge_project(memory, "a")
    with pytest.raises(ProjectAccessError, match="purged"):
        load_l0(memory, project_id="a", snapshot_id=index.snapshot_id)
    store.register_project(memory, "off", authorized=False)
    for project in ("a", "off", "missing", UNCLASSIFIED_PROJECT_ID):
        with pytest.raises(ProjectAccessError):
            blame(memory, "v2", project_id=project)
        with pytest.raises(ProjectAccessError):
            render_handoff_summary(memory, project_id=project)
        with pytest.raises(ProjectAccessError):
            load_l0(memory, project_id=project)
        with pytest.raises(ProjectAccessError):
            search_l1(memory, "向量", project_id=project)


def test_cli(memory, capsys):
    from linkloom.v2.retrieval import command

    importlib.reload(command)
    for name, args in (("index", []), ("recall", ["FTS5"]), ("blame", ["v1"])):
        assert cli.dispatch(name, ["--project", "a", "--json", *args]) == 0
        assert json.loads(capsys.readouterr().out)
    assert cli.dispatch("blame", ["--project", "a", "foreign"]) == 2
    assert json.loads(capsys.readouterr().err)["error"] == "CrossProjectAccessError"
    assert cli.dispatch("index", []) == 2
    assert json.loads(capsys.readouterr().err)["reason"]


def test_pin_boundary_and_heat_order(db):
    from linkloom.v2.models import L0Entry, Node

    nodes = [
        Node("cold", "冷", heat=1),
        Node("pin", "钉" * 1400, pin_scope="l0"),
        Node("over", "超", pin_scope="l0"),
        Node("huge", "大" * 10, heat=100),
        Node("warm", "暖", heat=5),
    ]
    entries = [L0Entry(n.node_id, "active", n.text, 0, i) for i, n in enumerate(nodes)]
    store.create_snapshot(db, "a", None, "dream", nodes, [], entries, [])
    result = load_l0(
        db, project_id="a", token_budget=1401, token_counter=FallbackCounter()
    )
    assert result.pinned_token_count == 1400
    assert result.token_count == 1401
    assert result.truncated_pinned_count == 1
    assert [e.node_id for e in result.entries] == ["pin", "warm"]


def test_archived_and_single_hop(memory):
    from linkloom.v2.models import Node

    nodes = [
        Node("start", "needle", episode_ids=("old",)),
        Node("middle", "middle", episode_ids=("old", "new")),
        Node("end", "end", episode_ids=("new",)),
        Node("archived", "needle", status="archived"),
    ]
    store.create_snapshot(memory, "a", "a2", "dream", nodes, [], [], [])
    hits = search_l1(memory, "needle", project_id="a")
    assert "end" not in {h.node_id for h in hits}
    assert {h.node_id for h in hits} == {"start", "middle"}
    all_hits = search_l1(memory, "needle", project_id="a", include_superseded=True)
    assert {h.node_id for h in all_hits} == {"start", "middle", "archived"}
    assert next(h for h in all_hits if h.node_id == "archived").is_historical


def test_custom_counter_includes_separators(memory):
    class CharacterCounter:
        name = "characters"

        def count(self, text: str) -> int:
            return len(text)

    fallback = load_l0(memory, project_id="a", token_counter=FallbackCounter())
    index = load_l0(memory, project_id="a", token_counter=CharacterCounter())
    assert index.counter_name == "characters"
    assert index.token_count == len(index.text) > fallback.token_count
    assert "\n" in index.text
    smaller = load_l0(
        memory,
        project_id="a",
        token_counter=CharacterCounter(),
        token_budget=index.token_count - 1,
    )
    assert smaller.entries == index.entries[:1]


def test_replaced_database(tmp_path):
    path = tmp_path / "original.db"
    replacement = tmp_path / "replacement.db"
    with closing(store.connect(str(path))) as conn:
        store.init_db(conn)
        seed(conn, old_text="before")
        assert load_l0(conn, project_id="a", snapshot_id="a1").text == "before"
    with closing(store.connect(str(replacement))) as conn:
        store.init_db(conn)
        seed(conn, old_text="after")
    replacement.replace(path)
    with closing(store.connect(str(path))) as conn:
        assert load_l0(conn, project_id="a", snapshot_id="a1").text == "after"
