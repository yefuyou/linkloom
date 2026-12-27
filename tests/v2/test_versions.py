"""Snapshot history, rollback with tombstones, and pin/unpin."""

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest

from linkloom.v2.dreaming import versions
from linkloom.v2.dreaming.conflict import SUPPRESSED, conclusion_key
from linkloom.v2.dreaming.decay import L0BudgetError
from linkloom.v2.dreaming.pipeline import run_dream
from linkloom.v2.models import Episode
from linkloom.v2.store import (
    append_episode,
    get_head_snapshot,
    register_project,
    search_l1,
)

NOW = datetime(2026, 5, 13, 12, 0, tzinfo=UTC)


@dataclass
class RunResult:
    text: str
    parsed_json: dict | list | None = None
    runner: str = "fake"
    duration_ms: int = 0
    usage: dict | None = None


class Runner:
    name = "fake"

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = 0

    def run(self, prompt, *, json_schema=None, timeout_s=300):
        self.calls += 1
        response = self.responses.pop(0)
        return RunResult(json.dumps(response), response)


class CharCounter:
    def count(self, text):
        return len(text)


def add(db, project, episode_id, actor="user"):
    append_episode(
        db,
        Episode(
            project,
            "codex",
            f"content of {episode_id}",
            episode_id=episode_id,
            session_id="s",
            event_id=episode_id,
            actor=actor,
            origin="cli_jsonl",
            occurred_at="2026-05-13T10:00:00+00:00",
        ),
    )


def cand(
    subject,
    predicate,
    obj,
    evidence,
    *,
    text=None,
    cls=None,
    status="confirmed_decision",
):
    return {
        "text": text or f"{subject} {predicate} {obj}",
        "kind": "preference",
        "epistemic_status": status,
        "subject": subject,
        "predicate": predicate,
        "object": obj,
        "time_expression": None,
        "evidence_episode_ids": list(evidence),
        "classification": cls,
        "discard_reason": None,
    }


def learn(
    db, project, episode_id, subject, predicate, obj, *, day=0, cls=None, text=None
):
    """Add one user episode and let the fake model turn it into one decision."""
    add(db, project, episode_id)
    runner = Runner(
        {
            "candidates": [
                cand(subject, predicate, obj, [episode_id], cls=cls, text=text)
            ],
            "conflicts": [],
        }
    )
    report = run_dream(db, runner, project_id=project, now=NOW + timedelta(days=day))
    assert report.status == "succeeded", report.error
    return report.output_snapshot_id


def state(db, snapshot_id, project="a"):
    return versions.load_state(db, project, snapshot_id)


def head_id(db, project="a"):
    return get_head_snapshot(db, project).snapshot_id


def watermark(db, project="a"):
    return db.execute(
        "SELECT consumed_ingest_seq FROM project_watermarks WHERE project_id=?",
        (project,),
    ).fetchone()[0]


def snapshot_count(db, project="a"):
    return db.execute(
        "SELECT count(*) FROM memory_snapshots WHERE project_id=?", (project,)
    ).fetchone()[0]


def by_object(db, snapshot_id, obj, project="a"):
    return next(n for n in state(db, snapshot_id, project).nodes if n.object == obj)


@pytest.fixture
def history(db):
    """Snapshots s1 (vim), s2 (helix supersedes vim), s3 (adds a second preference)."""
    s1 = learn(db, "a", "a-1", "editor", "uses", "vim")
    s2 = learn(db, "a", "a-2", "editor", "uses", "helix", day=1, cls="SUPERSEDE")
    s3 = learn(db, "a", "a-3", "shell", "uses", "fish", day=2)
    return s1, s2, s3


# --- log / diff ----------------------------------------------------------------------


def test_log_lists_history_newest_first(db, history):
    s1, s2, s3 = history
    snapshots = versions.log(db, "a")
    assert [s.snapshot_id for s in snapshots] == [s3, s2, s1]
    assert [s.version for s in snapshots] == [3, 2, 1]
    assert [s.is_head for s in snapshots] == [True, False, False]
    assert [s.snapshot_id for s in versions.log(db, "a", limit=1)] == [s3]
    assert versions.log(db, "b") == [] and versions.log(db, "missing") == []


def test_log_hides_revoked_projects(db, history):
    db.execute("UPDATE projects SET authorized=0 WHERE project_id='a'")
    assert versions.log(db, "a") == []
    with pytest.raises(LookupError):
        versions.changelog(db, history[0])


def test_changelog_and_diff_follow_ancestry(db, history):
    s1, s2, s3 = history
    assert [c.entry.action for c in versions.changelog(db, s1)] == ["ADD", "PROMOTE"]
    changes = versions.diff(db, s1, s3)
    assert {c.version for c in changes} == {2, 3}
    assert [c.version for c in changes] == sorted(c.version for c in changes)
    assert "SUPERSEDE" in {c.entry.action for c in changes}
    assert versions.diff(db, s2, s2) == []
    assert [c.version for c in versions.diff(db, s2, s3)] == [
        3,
        3,
    ]  # ADD and PROMOTE of v3
    everything = versions.diff(db, None, s3)
    assert {c.version for c in everything} == {1, 2, 3}
    assert all(c.entry.change_id for c in everything)


def test_diff_rejects_non_ancestors_and_foreign_snapshots(db, history):
    s1, _, s3 = history
    with pytest.raises(ValueError, match="not an ancestor"):
        versions.diff(db, s3, s1)
    other = learn(db, "b", "b-1", "x", "is", "y")
    with pytest.raises(LookupError):
        versions.diff(db, s1, other, project_id="a")
    with pytest.raises(LookupError):
        versions.diff(db, other, s3)
    with pytest.raises(LookupError):
        versions.diff(db, s1, "unknown")


# --- rollback ------------------------------------------------------------------------


def content(db, snapshot_id, project="a"):
    s = state(db, snapshot_id, project)
    return (
        sorted(s.nodes, key=lambda n: n.node_id),
        sorted(s.edges, key=lambda e: e.edge_id),
        sorted(s.l0, key=lambda e: e.entry_id),
    )


def test_rollback_clones_target_into_a_new_head(db, history):
    s1, s2, s3 = history
    before_content = {s: content(db, s) for s in history}
    count, mark = snapshot_count(db), watermark(db)
    new = versions.rollback(db, s1)
    head = get_head_snapshot(db, "a")
    assert (
        head.snapshot_id == new
        and head.trigger == "rollback"
        and head.parent_snapshot_id == s3
    )
    assert head.version == 4 and snapshot_count(db) == count + 1
    assert content(db, new) == content(db, s1)
    assert watermark(db) == mark == 3
    # History is immutable.
    assert {s: content(db, s) for s in history} == before_content
    assert [h.snapshot_id for h in versions.log(db, "a")] == [new, s3, s2, s1]
    # Search sees the target content only.
    assert [r["object"] for r in search_l1(db, "a", "editor")] == ["vim"]
    assert not search_l1(db, "a", "fish")
    actions = [c.entry.action for c in versions.changelog(db, new)]
    assert actions[0] == "ROLLBACK" and set(actions) == {"ROLLBACK"}


def test_rollback_preserves_watermark_and_noop_after(db, history):
    versions.rollback(db, history[0])
    assert watermark(db) == 3
    runner = Runner()
    report = run_dream(db, runner, project_id="a", now=NOW + timedelta(days=9))
    assert report.status == "noop" and runner.calls == 0
    assert get_head_snapshot(db, "a").trigger == "rollback"


def test_rollback_to_an_older_snapshot_twice_and_back_forward(db, history):
    s1, _, s3 = history
    first = versions.rollback(db, s1)
    second = versions.rollback(db, s3)
    assert content(db, second) == content(db, s3)
    assert get_head_snapshot(db, "a").parent_snapshot_id == first
    assert snapshot_count(db) == 5


def test_rollback_rejects_unknown_foreign_and_current_targets(db, history):
    other = learn(db, "b", "b-1", "x", "is", "y")
    with pytest.raises(LookupError):
        versions.rollback(db, "nope")
    with pytest.raises(LookupError):
        versions.rollback(db, other, project_id="a")
    with pytest.raises(LookupError):
        versions.rollback(db, history[0], project_id="b")
    with pytest.raises(ValueError, match="already HEAD"):
        versions.rollback(db, history[2])
    assert snapshot_count(db) == 3 and head_id(db, "b") == other
    assert db.execute("SELECT count(*) FROM suppressed_evidence").fetchone()[0] == 0


def test_rollback_with_explicit_project_matches_derived_project(db, history):
    new = versions.rollback(db, history[0], project_id="a")
    assert head_id(db) == new


def test_rollback_writes_tombstones_for_revoked_conclusions(db, history):
    s1, _, _ = history
    new = versions.rollback(db, s1)
    rows = db.execute(
        "SELECT conclusion_key,episode_id,rollback_snapshot_id FROM suppressed_evidence WHERE project_id='a' "
        "ORDER BY episode_id"
    ).fetchall()
    # helix (a-2) and fish (a-3) are active at s3 but not at s1. vim is active at s1, superseded at s3.
    assert [(r["conclusion_key"], r["episode_id"]) for r in rows] == [
        (conclusion_key("editor", "uses"), "a-2"),
        (conclusion_key("shell", "uses"), "a-3"),
    ]
    assert {r["rollback_snapshot_id"] for r in rows} == {new}
    assert rows[0]["conclusion_key"] == "editor\x1fuses"
    entries = [c.entry for c in versions.changelog(db, new)]
    assert [e.node_id is None for e in entries] == [True, False, False]
    assert json.loads(entries[0].episode_ids_json) == ["a-2", "a-3"]


def test_rollback_revokes_nothing_when_conclusions_are_unchanged(db):
    s1 = learn(db, "a", "a-1", "editor", "uses", "vim")
    pinned = versions.pin(db, state(db, s1).nodes[0].node_id, scope="l1")
    new = versions.rollback(db, s1)
    assert db.execute("SELECT count(*) FROM suppressed_evidence").fetchone()[0] == 0
    assert pinned != new and state(db, new).nodes[0].pin_scope == "none"


def test_tombstone_blocks_resurrection_from_same_evidence(db, history):
    s1, _, _ = history
    versions.rollback(db, s1)
    add(db, "a", "a-4")
    again = {
        "candidates": [
            # Same evidence, reworded subject and predicate: still suppressed.
            cand("  Editor ", "USES", "helix again", ["a-2"], cls="SUPERSEDE"),
            cand("shell", "uses", "fish", ["a-3"]),
            cand("prompt", "is", "short", ["a-4"]),
        ],
        "conflicts": [],
    }
    report = run_dream(db, Runner(again), project_id="a", now=NOW + timedelta(days=5))
    assert report.status == "succeeded"
    objects = {n.object for n in state(db, report.output_snapshot_id).nodes}
    assert objects == {"vim", "short"}
    discards = [
        c.entry
        for c in versions.changelog(db, report.output_snapshot_id)
        if c.entry.action == "DISCARD"
    ]
    assert [d.reason for d in discards] == [SUPPRESSED, SUPPRESSED]
    assert {tuple(json.loads(d.episode_ids_json)) for d in discards} == {
        ("a-2",),
        ("a-3",),
    }
    assert watermark(db) == 4


def test_independent_new_evidence_lifts_the_tombstone(db, history):
    s1, _, _ = history
    versions.rollback(db, s1)
    add(db, "a", "a-4")
    again = {
        "candidates": [
            cand("editor", "uses", "helix", ["a-2", "a-4"], cls="SUPERSEDE")
        ],
        "conflicts": [],
    }
    report = run_dream(db, Runner(again), project_id="a", now=NOW + timedelta(days=5))
    nodes = state(db, report.output_snapshot_id).nodes
    helix = next(n for n in nodes if n.object == "helix")
    assert helix.status == "active" and helix.episode_ids == ("a-2", "a-4")
    assert next(n for n in nodes if n.object == "vim").status == "superseded"


def test_tombstones_do_not_touch_other_conclusions_or_projects(db, history):
    s1, *_ = history
    other = learn(db, "b", "b-1", "editor", "uses", "emacs")
    versions.rollback(db, s1)
    add(db, "b", "b-2")
    runner = Runner(
        {
            "candidates": [cand("editor", "uses", "emacs2", ["b-2"], cls="SUPERSEDE")],
            "conflicts": [],
        }
    )
    report = run_dream(db, runner, project_id="b", now=NOW + timedelta(days=5))
    assert report.status == "succeeded" and by_object(
        db, report.output_snapshot_id, "emacs2", "b"
    )
    assert head_id(db, "b") != other
    # Evidence of another episode of the same project is unaffected for other keys.
    add(db, "a", "a-5")
    runner = Runner(
        {"candidates": [cand("lang", "is", "python", ["a-5"])], "conflicts": []}
    )
    assert (
        run_dream(db, runner, project_id="a", now=NOW + timedelta(days=6)).status
        == "succeeded"
    )


# --- pin / unpin ---------------------------------------------------------------------


def test_pin_and_unpin_publish_traceable_snapshots(db, history):
    _, _, s3 = history
    fish = by_object(db, s3, "fish")
    pinned = versions.pin(
        db, fish.node_id
    )  # project derived from the node, HEAD resolved
    head = get_head_snapshot(db, "a")
    assert (
        head.snapshot_id == pinned
        and head.trigger == "pin"
        and head.parent_snapshot_id == s3
    )
    assert (
        by_object(db, pinned, "fish").pin_scope == "l0"
        and by_object(db, pinned, "fish").in_l0
    )
    assert (
        state(db, pinned).l0[0].node_id == fish.node_id
        and state(db, pinned).l0[0].section == "profile"
    )
    entry = versions.changelog(db, pinned)[0].entry
    assert entry.action == "PIN" and entry.node_id == fish.node_id
    assert json.loads(entry.before_json) == {"pin_scope": "none"} and json.loads(
        entry.after_json
    ) == {"pin_scope": "l0"}
    assert by_object(db, s3, "fish").pin_scope == "none"  # history untouched

    unpinned = versions.unpin(db, fish.node_id, project_id="a")
    assert get_head_snapshot(db, "a").trigger == "pin"
    assert versions.changelog(db, unpinned)[0].entry.action == "UNPIN"
    assert by_object(db, unpinned, "fish").pin_scope == "none"
    assert versions.diff(db, s3, unpinned)[0].version == 4
    assert watermark(db) == 3


def test_pin_scope_l1_does_not_use_the_l0_budget(db, history):
    node = by_object(db, history[2], "fish")
    huge = CharCounter()
    versions.pin(db, node.node_id, scope="l1", counter=huge)
    assert by_object(db, head_id(db), "fish").pin_scope == "l1"
    versions.pin(db, node.node_id, scope="l0", counter=huge)  # upgrade l1 -> l0
    assert by_object(db, head_id(db), "fish").pin_scope == "l0"


def test_pin_l0_over_1400_tokens_is_rejected(db):
    learn(db, "a", "a-1", "big", "one", "x", text="a" * 800)
    learn(db, "a", "a-2", "big", "two", "y", day=1, text="b" * 700)
    learn(db, "a", "a-3", "small", "three", "z", day=2, text="c" * 600)
    nodes = {n.subject + n.predicate: n for n in state(db, head_id(db)).nodes}
    counter = CharCounter()
    versions.pin(db, nodes["bigone"].node_id, counter=counter)
    before, count = head_id(db), snapshot_count(db)
    with pytest.raises(
        L0BudgetError, match="Unpin another node or use pin_scope='l1'"
    ) as exc:
        versions.pin(db, nodes["bigtwo"].node_id, counter=counter)
    assert "1500" in str(exc.value) and "1400" in str(exc.value)
    assert head_id(db) == before and snapshot_count(db) == count
    versions.pin(
        db, nodes["smallthree"].node_id, counter=counter
    )  # 800 + 600 = 1400 fits exactly
    profile = [e for e in state(db, head_id(db)).l0 if e.section == "profile"]
    assert sum(e.token_estimate for e in profile) == 1400
    assert sum(e.token_estimate for e in state(db, head_id(db)).l0) <= 2000
    versions.pin(
        db, nodes["bigtwo"].node_id, scope="l1", counter=counter
    )  # the suggested alternative
    versions.unpin(db, nodes["bigone"].node_id, counter=counter)
    versions.pin(db, nodes["bigtwo"].node_id, counter=counter)  # 600 + 700 now fits


def test_pin_resolves_nodes_against_head_only(db, history):
    s1, _, s3 = history
    vim_in_s1 = by_object(db, s1, "vim")
    # vim is superseded in HEAD: pinning a superseded node is refused.
    with pytest.raises(ValueError, match="only active nodes"):
        versions.pin(db, vim_in_s1.node_id)
    with pytest.raises(LookupError):
        versions.pin(db, "unknown")
    other = learn(db, "b", "b-1", "x", "is", "y")
    foreign = by_object(db, other, "y", "b")
    with pytest.raises(LookupError):
        versions.pin(db, foreign.node_id, project_id="a")
    with pytest.raises(ValueError, match="scope"):
        versions.pin(db, by_object(db, s3, "fish").node_id, scope="all")
    with pytest.raises(ValueError, match="already"):
        versions.unpin(db, by_object(db, s3, "fish").node_id)
    assert head_id(db) == s3


def test_pin_requires_an_authorized_project(db, history):
    node_id = by_object(db, history[2], "fish").node_id
    db.execute("UPDATE projects SET authorized=0 WHERE project_id='a'")
    with pytest.raises(LookupError):
        versions.pin(db, node_id)
    with pytest.raises(LookupError):
        versions.rollback(db, history[0])


def test_pin_after_rollback_resolves_against_the_new_head(db, history):
    s1, _, _ = history
    vim = by_object(db, s1, "vim")
    versions.rollback(db, s1)
    versions.pin(
        db, vim.node_id, scope="l1"
    )  # vim is active again in the rolled-back HEAD
    assert by_object(db, head_id(db), "vim").pin_scope == "l1"


def test_unrelated_projects_stay_untouched(db, history):
    other = learn(db, "b", "b-1", "x", "is", "y")
    versions.rollback(db, history[0])
    versions.pin(db, by_object(db, other, "y", "b").node_id)
    assert snapshot_count(db, "b") == 2
    register_project(db, "c")
    assert versions.log(db, "c") == []
