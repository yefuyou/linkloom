"""Dashboard API, loopback security model and static UI (offline, real store)."""

import http.client
import importlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
from dataclasses import dataclass
from pathlib import Path

import pytest

from linkloom.v2.dashboard import DashboardAPI, DashboardRetrievalAdapter, make_server
from linkloom.v2.dashboard import api as dashboard_api
from linkloom.v2.dashboard import server as dashboard_server
from linkloom.v2.dashboard.server import STATIC_DIR, DashboardServer
from linkloom.v2.dreaming import versions
from linkloom.v2.dreaming.decay import default_counter
from linkloom.v2.models import ChangelogEntry, Episode, L0Entry, Node
from linkloom.v2.store import append_episode, create_snapshot, register_project

XSS = "<script>alert(1)</script>"
T1, T2, T3, T4, T5, T6 = (f"2026-05-0{d}T10:00:00+00:00" for d in range(1, 7))


def dumps(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


class CharCounter:
    """One token per character: makes the 1400-token pin cap easy to hit."""

    def count(self, text):
        return len(text)


def episode(project, eid, **kw):
    defaults = {
        "source": "codex",
        "content": f"原文 {eid}",
        "session_id": f"sess-{eid}",
        "source_path": f"/notes/{eid}.md",
        "line_start": 3,
        "line_end": 9,
        "occurred_at": T1,
        "actor": "user",
        "origin": "cli_jsonl",
        "event_id": eid,
        "redaction_count": 0,
    }
    return Episode(project, episode_id=eid, **{**defaults, **kw})


def node(nid, text, kind, epistemic, evidence, recorded, **kw):
    return Node(
        nid,
        text,
        kind,
        epistemic,
        subject=kw.pop("subject", nid),
        predicate=kw.pop("predicate", "is"),
        object=kw.pop("object", text),
        recorded_at=recorded,
        episode_ids=tuple(evidence),
        **kw,
    )


def add_entry(n, action="ADD", reason="新增", before=None, after=None):
    return ChangelogEntry(
        action,
        n.node_id,
        dumps(before) if before is not None else None,
        dumps(after if after is not None else {"object": n.object}),
        reason,
        dumps(list(n.episode_ids)),
    )


@dataclass
class Seed:
    s1: str
    s2: str


@pytest.fixture
def seeded(db):
    """Project a: s1 has vim; s2 supersedes it by helix. Project b: one private node."""
    for eid, kw in {
        "e-vim": {"content": "我决定用 vim", "redaction_count": 2},
        "e-helix": {"content": "改用 helix，因为内置 LSP", "occurred_at": T2},
        "e-idea": {"content": "也许可以试试 GraphQL"},
        "e-impl": {"content": "代码里已经接了 helix 配置"},
        "e-imp": {
            "source": "import",
            "origin": "import",
            "actor": "unknown",
            "content": "导入的旧笔记",
        },
        "e-xss": {"content": XSS},
    }.items():
        append_episode(db, episode("a", eid, **kw))
    append_episode(db, episode("b", "b-ep", content="b 项目的秘密"))

    vim = node(
        "n-vim",
        "编辑器使用 vim",
        "preference",
        "confirmed_decision",
        ["e-vim"],
        T1,
        subject="editor",
        predicate="uses",
        object="vim",
    )
    idea = node("n-idea", "也许试试 GraphQL", "idea", "idea", ["e-idea"], T3)
    impl = node(
        "n-impl",
        "helix 配置已落地",
        "code_decision",
        "implementation_observation",
        ["e-impl"],
        T4,
        code_ref_json='{"file":"hx.toml"}',
    )
    imported = node("n-imp", "导入：喜欢深色主题", "fact", "unverified", ["e-imp"], T5)
    xss = node("n-xss", XSS, "idea", "idea", ["e-xss"], T6)
    s1 = create_snapshot(
        db,
        "a",
        None,
        "dream",
        [vim, idea, impl, imported, xss],
        [],
        [L0Entry("n-vim", "active", vim.text, 7, 0)],
        [add_entry(n) for n in (vim, idea, impl, imported, xss)],
    )
    old = node(
        "n-vim",
        vim.text,
        "preference",
        "confirmed_decision",
        ["e-vim"],
        T1,
        subject="editor",
        predicate="uses",
        object="vim",
        status="superseded",
        superseded_by="n-helix",
    )
    helix = node(
        "n-helix",
        "编辑器使用 helix",
        "preference",
        "confirmed_decision",
        ["e-helix"],
        T2,
        subject="editor",
        predicate="uses",
        object="helix",
        valid_from=T2,
    )
    s2 = create_snapshot(
        db,
        "a",
        s1,
        "dream",
        [old, helix, idea, impl, imported, xss],
        [],
        [
            L0Entry("n-helix", "active", helix.text, 8, 0),
            L0Entry("n-idea", "directory", idea.text, 6, 1),
        ],
        [
            add_entry(
                old,
                "SUPERSEDE",
                "切换到 helix，因为内置 LSP",
                {"object": "vim"},
                {"object": "helix"},
            ),
            add_entry(helix),
        ],
    )
    secret = node(
        "b-node", "b 项目的秘密决定", "preference", "confirmed_decision", ["b-ep"], T1
    )
    create_snapshot(db, "b", None, "dream", [secret], [], [], [add_entry(secret)])

    db.execute(
        """INSERT INTO dream_runs(dream_run_id,project_id,started_at,finished_at,status,runner,
           input_snapshot_id,output_snapshot_id) VALUES('r1','a',?,?,'succeeded','fake',?,?)""",
        (T2, T2, s1, s2),
    )
    return Seed(s1, s2)


class Client:
    def __init__(self, port):
        self.port = port
        self.origin = f"http://127.0.0.1:{port}"

    def raw(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            res = conn.getresponse()
            return res.status, dict(res.getheaders()), res.read()
        finally:
            conn.close()

    def get(self, path, headers=None):
        status, _, body = self.raw("GET", path, headers=headers)
        return status, json.loads(body)

    def post(self, path, payload=None, headers=None):
        base = {"Content-Type": "application/json", "Origin": self.origin}
        status, _, body = self.raw(
            "POST", path, json.dumps(payload or {}), {**base, **(headers or {})}
        )
        return status, json.loads(body)


def serve(api):
    server = make_server(api, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


@pytest.fixture
def client(db, seeded):
    server, thread = serve(DashboardAPI(backend="adapter", counter=CharCounter()))
    yield Client(server.port)
    server.shutdown()
    server.server_close()
    thread.join(5)


def node_entry(client, nid, pid="a"):
    _, data = client.get(f"/api/projects/{pid}/timeline")
    return next(e for e in data["entries"] if e["node_id"] == nid)


# --- projects and overview -------------------------------------------------------


def test_projects_list_hides_unclassified_and_purged(client, db):
    register_project(db, "gone")
    db.execute("UPDATE projects SET status='purged' WHERE project_id='gone'")
    status, data = client.get("/api/projects")
    assert status == 200
    assert data["backend"] == "adapter"
    by_id = {p["project_id"]: p for p in data["projects"]}
    assert set(by_id) == {"a", "b"}
    assert by_id["a"]["authorized"] is True
    assert by_id["a"]["head"]["version"] == 2
    assert by_id["a"]["last_dream"]["status"] == "succeeded"
    assert by_id["b"]["last_dream"] is None


def test_unclassified_and_unknown_projects_are_404(client):
    assert client.get("/api/projects/__unclassified__/overview")[0] == 404
    assert client.get("/api/projects/nope/overview")[0] == 404


def test_overview_reports_head_dream_and_handoff(client, seeded):
    _, data = client.get("/api/projects/a/overview")
    assert data["has_memory"] is True
    assert data["head"]["snapshot_id"] == seeded.s2
    assert data["dream"]["latest"]["status"] == "succeeded"
    assert data["dream"]["latest_failed"] is False
    assert data["dream"]["last_success"]["snapshot"]["changes"] == {
        "ADD": 1,
        "SUPERSEDE": 1,
    }
    assert data["handoff"]["snapshot_id"] == seeded.s2


def test_empty_project_overview(db, seeded):
    register_project(db, "empty")
    server, thread = serve(DashboardAPI(backend="adapter"))
    try:
        data = Client(server.port).get("/api/projects/empty/overview")[1]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)
    assert (
        data["has_memory"] is False and data["handoff"] is None and data["head"] is None
    )
    assert data["dream"] == {
        "latest": None,
        "last_success": None,
        "latest_failed": False,
    }


def test_failed_dream_keeps_last_success(client, db, seeded):
    db.execute(
        """INSERT INTO dream_runs(dream_run_id,project_id,started_at,finished_at,status,runner,error)
           VALUES('r2','a',?,?,'failed','fake','model timeout')""",
        (T3, T3),
    )
    _, data = client.get("/api/projects/a/overview")
    dream = data["dream"]
    assert (
        dream["latest"]["status"] == "failed"
        and dream["latest"]["error"] == "model timeout"
    )
    assert dream["latest"]["finished_at"] == T3
    assert dream["last_success"]["finished_at"] == T2
    assert dream["last_success"]["snapshot"]["version"] == 2
    assert dream["latest_failed"] is True
    assert data["handoff"]["snapshot_id"] == seeded.s2  # HEAD is untouched


def test_handoff_sections_separate_imported_from_decisions(client):
    _, data = client.get("/api/projects/a/overview")
    sections = {s["key"]: s["items"] for s in data["handoff"]["sections"]}
    assert [s["title"] for s in data["handoff"]["sections"]] == [
        "当前决定",
        "保留旧方案的原因",
        "实现进度",
        "未决冲突",
        "待确认迁移记忆（Imported / Unverified）",
        "依据",
    ]
    assert sections["decisions"] == ["编辑器使用 helix"]
    assert sections["reasons"] == ["编辑器使用 vim — 切换到 helix，因为内置 LSP"]
    assert sections["progress"] == ['helix 配置已落地 — {"file":"hx.toml"}']
    assert set(sections["conflicts"]) == {"也许试试 GraphQL", XSS}
    assert sections["imported"] == ["导入：喜欢深色主题"]
    assert "导入：喜欢深色主题" not in sections["decisions"]
    assert any("/notes/e-imp.md:3-9" in item for item in sections["evidence"])
    text = data["handoff"]["text"]
    assert text.startswith("## 当前决定\n- 编辑器使用 helix")
    assert "## 待确认迁移记忆（Imported / Unverified）\n- 导入：喜欢深色主题" in text


def test_handoff_without_evidence_shows_unknown(db, seeded):
    adapter = DashboardRetrievalAdapter()
    summary = adapter.build_handoff_summary(db, project_id="b", snapshot_id=None)
    text = adapter.render_handoff_summary(summary)
    assert "## 实现进度\n- 未知" in text
    assert "## 当前决定\n- b 项目的秘密决定" in text


# --- timeline and evidence -------------------------------------------------------


def test_timeline_reverse_chronological_with_old_to_new(client, seeded):
    _, data = client.get("/api/projects/a/timeline")
    ids = [e["node_id"] for e in data["entries"]]
    assert ids == [
        "n-xss",
        "n-imp",
        "n-impl",
        "n-idea",
        "n-helix",
    ]  # superseded n-vim folds into n-helix
    helix = data["entries"][-1]
    assert helix["topic"] == "editor · uses"
    assert [p["text"] for p in helix["previous"]] == ["编辑器使用 vim"]
    assert helix["previous"][0]["reason"] == "切换到 helix，因为内置 LSP"
    assert helix["current"]["text"] == "编辑器使用 helix"
    assert helix["status_label"] == "已演进"
    assert helix["effective_at"] == T2 and helix["recorded_at"] == T2
    assert helix["source"]["version"] == 2 and helix["source"]["trigger"] == "dream"
    assert helix["session_ids"] == ["sess-e-helix"] and helix["sources"] == ["codex"]
    assert node_entry(client, "n-idea")["status_label"] == "长期生效"


def test_timeline_kind_filter(client):
    _, data = client.get("/api/projects/a/timeline?kind=idea")
    assert {e["node_id"] for e in data["entries"]} == {"n-idea", "n-xss"}
    assert (
        client.get("/api/projects/a/timeline?kind=preference")[1]["entries"][0][
            "node_id"
        ]
        == "n-helix"
    )
    assert client.get("/api/projects/a/timeline?kind=profile")[1]["entries"] == []
    status, err = client.get("/api/projects/a/timeline?kind=bogus")
    assert status == 400 and "kind" in err["error"]


def test_evidence_returns_l2_episodes_and_chain(client):
    status, data = client.get("/api/projects/a/nodes/n-helix/evidence")
    assert status == 200 and data["backend"] == "adapter"
    (ep,) = data["episodes"]
    assert ep["episode_id"] == "e-helix"
    assert ep["source_path"] == "/notes/e-helix.md" and (
        ep["line_start"],
        ep["line_end"],
    ) == (3, 9)
    assert (
        ep["actor"] == "user"
        and ep["origin"] == "cli_jsonl"
        and ep["session_id"] == "sess-e-helix"
    )
    assert ep["occurred_at"] == T2 and ep["snippet"] == "改用 helix，因为内置 LSP"
    assert [v["node_id"] for v in data["chain"]] == ["n-vim", "n-helix"]
    vim_ep = data["chain"][0]["episodes"][0]
    assert vim_ep["redaction_count"] == 2


def test_evidence_of_unknown_node_is_404(client):
    assert client.get("/api/projects/a/nodes/nope/evidence")[0] == 404


def test_cross_project_node_access_is_404(client, seeded):
    _, b_timeline = client.get("/api/projects/b/timeline")
    assert [e["node_id"] for e in b_timeline["entries"]] == ["b-node"]
    assert "b-node" not in json.dumps(client.get("/api/projects/a/timeline")[1])
    assert client.get("/api/projects/a/nodes/b-node/evidence")[0] == 404
    assert client.post("/api/projects/a/nodes/b-node/pin", {"scope": "l1"})[0] == 404
    assert client.post("/api/projects/a/nodes/b-node/unpin")[0] == 404
    assert client.get("/api/projects/b/nodes/n-helix/evidence")[0] == 404
    assert client.get(f"/api/projects/b/snapshots/{seeded.s2}/diff")[0] == 404
    assert (
        client.post(
            f"/api/projects/b/snapshots/{seeded.s1}/rollback", {"confirm": True}
        )[0]
        == 404
    )
    assert "b 项目" not in json.dumps(client.get("/api/projects/a/search?q=b")[1])


# --- snapshots, diff, L0, search ---------------------------------------------------


def test_snapshots_list_is_git_log_style(client, seeded):
    _, data = client.get("/api/projects/a/snapshots")
    s2, s1 = data["snapshots"]
    assert (
        s2["version"],
        s2["snapshot_id"],
        s2["parent_snapshot_id"],
        s2["is_head"],
    ) == (2, seeded.s2, seeded.s1, True)
    assert s1["is_head"] is False and s1["parent_snapshot_id"] is None
    assert s2["trigger"] == "dream" and s2["created_at"]
    assert s2["changes"] == {"ADD": 1, "SUPERSEDE": 1} and s2["change_count"] == 2
    assert s1["changes"] == {"ADD": 5}


def test_snapshot_diff_actions_before_after_reason(client, seeded):
    _, data = client.get(f"/api/projects/a/snapshots/{seeded.s2}/diff")
    supersede = next(c for c in data["changes"] if c["action"] == "SUPERSEDE")
    assert supersede["node_id"] == "n-vim"
    assert supersede["before"] == {"object": "vim"} and supersede["after"] == {
        "object": "helix"
    }
    assert supersede["reason"] == "切换到 helix，因为内置 LSP"
    assert supersede["episode_ids"] == ["e-vim"]
    assert {c["action"] for c in data["changes"]} == {"SUPERSEDE", "ADD"}
    assert data["snapshot"]["snapshot_id"] == seeded.s2


def test_diff_unknown_snapshot_is_404(client):
    assert client.get("/api/projects/a/snapshots/nope/diff")[0] == 404


def test_l0_budget_sections_and_pin_cap(client):
    _, data = client.get("/api/projects/a/l0")
    assert data["token_budget"] == 2000 and data["pinned_token_cap"] == 1400
    assert [s["section"] for s in data["sections"]] == [
        "profile",
        "active",
        "directory",
    ]
    by_section = {s["section"]: s["entries"] for s in data["sections"]}
    (active,) = by_section["active"]
    assert (
        active["node_id"] == "n-helix"
        and active["token_estimate"] == 8
        and active["pin_scope"] == "none"
    )
    assert by_section["directory"][0]["node_id"] == "n-idea"
    counter = default_counter()
    joined = "\n".join([active["text"], by_section["directory"][0]["text"]])
    assert data["token_count"] == counter.count(joined) <= data["token_budget"]
    assert data["pinned_token_count"] == 0


# adapter vs. default counter: the dashboard works with the production counter too
def test_l0_with_default_counter(db, seeded):
    server, thread = serve(DashboardAPI(backend="adapter"))
    try:
        data = Client(server.port).get("/api/projects/a/l0")[1]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)
    assert 0 < data["token_count"] <= 2000


def test_search_hits_current_nodes_only(client):
    _, data = client.get("/api/projects/a/search?q=helix")
    assert data["backend"] == "adapter"
    assert [h["node_id"] for h in data["hits"]] == ["n-helix"] or "n-helix" in [
        h["node_id"] for h in data["hits"]
    ]
    hit = next(h for h in data["hits"] if h["node_id"] == "n-helix")
    assert hit["provenance"] == ["e-helix"] and "object" in hit["matched_fields"]
    assert "n-vim" not in [
        h["node_id"] for h in client.get("/api/projects/a/search?q=vim")[1]["hits"]
    ]
    assert client.get("/api/projects/a/search?q=")[0] == 400
    assert client.get("/api/projects/a/search")[0] == 400


# --- writes: pin / unpin ----------------------------------------------------------


def test_pin_and_unpin_roundtrip(client, seeded):
    status, data = client.post("/api/projects/a/nodes/n-helix/pin", {"scope": "l0"})
    assert status == 200 and data["pin_scope"] == "l0"
    assert node_entry(client, "n-helix")["status_label"] == "已锁定 Pin"
    l0 = client.get("/api/projects/a/l0")[1]
    profile = next(s for s in l0["sections"] if s["section"] == "profile")["entries"]
    assert profile[0]["node_id"] == "n-helix" and profile[0]["pin_scope"] == "l0"
    pinned = [
        e["text"]
        for sec in l0["sections"]
        for e in sec["entries"]
        if e["pin_scope"] == "l0"
    ]
    assert (
        l0["pinned_token_count"]
        == default_counter().count("\n".join(pinned))
        <= l0["pinned_token_cap"]
    )
    assert (
        client.get("/api/projects/a/snapshots")[1]["snapshots"][0]["trigger"] == "pin"
    )

    status, _ = client.post("/api/projects/a/nodes/n-helix/unpin")
    assert status == 200
    assert node_entry(client, "n-helix")["pin_scope"] == "none"
    assert (
        client.post("/api/projects/a/nodes/n-helix/unpin")[0] == 400
    )  # already unpinned


def test_pin_validates_scope_and_node_state(client):
    assert client.post("/api/projects/a/nodes/n-helix/pin", {"scope": "all"})[0] == 400
    assert client.post("/api/projects/a/nodes/n-helix/pin", {})[0] == 400
    assert (
        client.post("/api/projects/a/nodes/n-vim/pin", {"scope": "l1"})[0] == 400
    )  # superseded


def test_pin_l0_over_budget_is_409(client, db, seeded):
    big = node("n-big", "长" * 1500, "preference", "confirmed_decision", ["e-vim"], T6)
    head = versions.load_state(db, "a", seeded.s2)
    create_snapshot(
        db, "a", seeded.s2, "dream", [*head.nodes, big], [], head.l0, [add_entry(big)]
    )
    status, data = client.post("/api/projects/a/nodes/n-big/pin", {"scope": "l0"})
    assert status == 409 and data["code"] == "l0_budget" and "1400" in data["error"]
    assert client.post("/api/projects/a/nodes/n-big/pin", {"scope": "l1"})[0] == 200


# --- writes: rollback -------------------------------------------------------------


def test_rollback_requires_confirm(client, seeded):
    for payload in ({}, {"confirm": False}, {"confirm": "true"}, {"confirm": 1}):
        status, data = client.post(
            f"/api/projects/a/snapshots/{seeded.s1}/rollback", payload
        )
        assert status == 400 and "confirm" in data["error"]
    assert len(client.get("/api/projects/a/snapshots")[1]["snapshots"]) == 2


def test_rollback_creates_new_snapshot_and_keeps_history(client, seeded):
    status, data = client.post(
        f"/api/projects/a/snapshots/{seeded.s1}/rollback", {"confirm": True}
    )
    assert status == 200 and data["target_snapshot_id"] == seeded.s1
    snaps = client.get("/api/projects/a/snapshots")[1]["snapshots"]
    assert [s["version"] for s in snaps] == [3, 2, 1]
    assert (
        snaps[0]["trigger"] == "rollback"
        and snaps[0]["is_head"]
        and snaps[0]["snapshot_id"] == data["snapshot_id"]
    )
    assert snaps[0]["changes"].get("ROLLBACK", 0) >= 1
    timeline = client.get("/api/projects/a/timeline")[1]["entries"]
    vim = next(e for e in timeline if e["node_id"] == "n-vim")
    assert vim["current"]["text"] == "编辑器使用 vim" and vim["previous"] == []
    assert "n-helix" not in [e["node_id"] for e in timeline]
    sections = {
        s["key"]: s["items"]
        for s in client.get("/api/projects/a/overview")[1]["handoff"]["sections"]
    }
    assert sections["decisions"] == ["编辑器使用 vim"]
    assert (
        client.get(f"/api/projects/a/snapshots/{seeded.s2}/diff")[0] == 200
    )  # history intact


def test_rollback_to_head_is_400(client, seeded):
    status, data = client.post(
        f"/api/projects/a/snapshots/{seeded.s2}/rollback", {"confirm": True}
    )
    assert status == 400 and "HEAD" in data["error"]


# --- settings and purge ------------------------------------------------------------


def test_settings_default_and_toggles(client, db):
    sidecar = Path(os.environ["LINKLOOM_V2_DB"] + ".dashboard-settings.json")
    assert client.get("/api/projects/a/settings")[1] == {
        "project_id": "a",
        "collection_authorized": True,
        "egress_authorized": False,
    }
    assert not sidecar.exists()
    _, data = client.post("/api/projects/a/settings", {"egress_authorized": True})
    assert data["egress_authorized"] is True and data["collection_authorized"] is True
    assert json.loads(sidecar.read_text()) == {"egress": {"a": True}}
    assert client.get("/api/projects/b/settings")[1]["egress_authorized"] is False
    assert client.post("/api/projects/a/settings", {})[0] == 400
    assert (
        client.post("/api/projects/a/settings", {"egress_authorized": "yes"})[0] == 400
    )
    assert client.get("/api/projects/a/settings")[1]["egress_authorized"] is True


def test_revoking_collection_hides_memory_but_allows_reauthorizing(client, db):
    _, data = client.post("/api/projects/a/settings", {"collection_authorized": False})
    assert data["collection_authorized"] is False
    assert (
        db.execute("SELECT authorized FROM projects WHERE project_id='a'").fetchone()[0]
        == 0
    )
    listed = {p["project_id"]: p for p in client.get("/api/projects")[1]["projects"]}
    assert (
        listed["a"]["authorized"] is False
        and listed["a"]["head"] is None
        and listed["a"]["last_dream"] is None
    )
    for path in (
        "overview",
        "timeline",
        "snapshots",
        "l0",
        "search?q=helix",
        "nodes/n-helix/evidence",
    ):
        status, body = client.get(f"/api/projects/a/{path}")
        assert status == 403 and "helix" not in json.dumps(body)
    assert client.post("/api/projects/a/nodes/n-helix/pin", {"scope": "l1"})[0] == 403
    assert client.get("/api/projects/a/settings")[1]["collection_authorized"] is False
    assert (
        client.post("/api/projects/a/settings", {"collection_authorized": True})[1][
            "collection_authorized"
        ]
        is True
    )
    assert client.get("/api/projects/a/overview")[0] == 200


def test_purge_requires_typed_project_id(client, db):
    sidecar = Path(os.environ["LINKLOOM_V2_DB"] + ".dashboard-settings.json")
    client.post("/api/projects/a/settings", {"egress_authorized": True})
    for payload in ({}, {"confirm": True}, {"confirm": "b"}, {"confirm": "A"}):
        assert client.post("/api/projects/a/purge", payload)[0] == 400
    assert client.get("/api/projects/a/overview")[0] == 200

    status, data = client.post("/api/projects/a/purge", {"confirm": "a"})
    assert status == 200 and data["purged"] is True
    assert [p["project_id"] for p in client.get("/api/projects")[1]["projects"]] == [
        "b"
    ]
    assert client.get("/api/projects/a/overview")[0] == 404
    assert (
        db.execute("SELECT count(*) FROM l2_episodes WHERE project_id='a'").fetchone()[
            0
        ]
        == 0
    )
    assert (
        db.execute("SELECT count(*) FROM l2_episodes WHERE project_id='b'").fetchone()[
            0
        ]
        == 1
    )
    assert json.loads(sidecar.read_text()) == {"egress": {}}
    assert client.post("/api/projects/a/purge", {"confirm": "a"})[0] == 404
    assert (
        client.post(
            "/api/projects/__unclassified__/purge", {"confirm": "__unclassified__"}
        )[0]
        == 404
    )


# --- generic API behaviour --------------------------------------------------------


def test_errors_are_json_without_tracebacks(client, monkeypatch):
    assert client.get("/api/nope")[0] == 404
    assert client.get("/api")[0] == 404
    status, _, body = client.raw(
        "POST",
        "/api/projects",
        "{}",
        {"Content-Type": "application/json", "Origin": client.origin},
    )
    assert status == 405 and json.loads(body)["error"]

    def broken(*_):
        raise RuntimeError("secret internal detail")

    monkeypatch.setattr(dashboard_api, "connect", broken)
    status, _, body = client.raw("GET", "/api/projects")
    assert status == 500
    assert "secret" not in body.decode() and "Traceback" not in body.decode()


def test_bad_json_bodies_are_400(client):
    headers = {"Content-Type": "application/json", "Origin": client.origin}
    for body in (b"{not json", b"[1, 2]", b'"text"', b"\xff\xfe"):
        status, _, raw = client.raw("POST", "/api/projects/a/settings", body, headers)
        assert status == 400 and "error" in json.loads(raw)
    big = json.dumps({"x": "y" * 70_000})
    assert client.raw("POST", "/api/projects/a/settings", big, headers)[0] == 413


def test_xss_payload_is_returned_as_json_data(client):
    for path in (
        "/api/projects/a/overview",
        "/api/projects/a/timeline",
        "/api/projects/a/search?q=script",
        "/api/projects/a/nodes/n-xss/evidence",
    ):
        status, headers, body = client.raw("GET", path)
        assert status == 200
        assert headers["Content-Type"].startswith("application/json")
        assert headers["X-Content-Type-Options"] == "nosniff"
        assert XSS in json.loads(body.decode()).__repr__() or XSS in json.dumps(
            json.loads(body), ensure_ascii=False
        )
    entry = node_entry(client, "n-xss")
    assert entry["current"]["text"] == XSS
    _, _, index = client.raw("GET", "/")
    assert XSS.encode() not in index


# --- loopback security -------------------------------------------------------------


@pytest.mark.parametrize(
    "host",
    ["0.0.0.0", "::", "localhost", "192.168.1.20", "", "127.0.0.2", "example.com"],
)
def test_server_rejects_non_loopback_bind(db, host):
    with pytest.raises(ValueError, match="127.0.0.1"):
        make_server(DashboardAPI(), host=host, port=0)


def test_server_rejects_bad_port(db):
    for port in (-1, 70000):
        with pytest.raises(ValueError):
            make_server(DashboardAPI(), port=port)


def test_server_binds_loopback_only(client):
    assert isinstance(client, Client)
    server = make_server(DashboardAPI(), port=0)
    try:
        assert server.server_address[0] == "127.0.0.1"
    finally:
        server.server_close()


def test_host_header_is_validated_on_every_request(client):
    p = client.port
    bad = [
        "evil.example",
        f"evil.example:{p}",
        f"127.0.0.1.evil.example:{p}",
        "127.0.0.1:1",
        f"[::1]:{p}",
        f"localhost.evil.example:{p}",
        "",
    ]
    for host in bad:
        status, _, body = client.raw("GET", "/api/projects", headers={"Host": host})
        assert status == 403, host
        assert "error" in json.loads(body)
        assert client.raw("GET", "/", headers={"Host": host})[0] == 403
    for host in (f"127.0.0.1:{p}", f"localhost:{p}", "127.0.0.1", "localhost"):
        assert client.raw("GET", "/api/projects", headers={"Host": host})[0] == 200, (
            host
        )
    conn = http.client.HTTPConnection("127.0.0.1", p, timeout=5)
    conn.putrequest("GET", "/api/projects", skip_host=True)
    conn.endheaders()
    assert conn.getresponse().status == 403
    conn.close()


def egress(client):
    return client.get("/api/projects/a/settings")[1]["egress_authorized"]


def test_write_origin_checks(client):
    path, body = "/api/projects/a/settings", {"egress_authorized": True}
    for origin in (
        "http://evil.example",
        "null",
        f"https://127.0.0.1:{client.port}",
        "http://127.0.0.1:1",
        f"http://127.0.0.1.evil.example:{client.port}",
        "http://localhost",
        "",
    ):
        status, data = client.post(path, body, {"Origin": origin})
        assert status == 403, origin
        assert "error" in data
    assert egress(client) is False
    assert (
        client.post(path, body, {"Origin": f"http://localhost:{client.port}"})[0] == 200
    )
    assert (
        client.post(path, {"egress_authorized": False}, {"Origin": client.origin})[0]
        == 200
    )


def test_write_without_origin_requires_non_cross_site_fetch_metadata(client):
    path, body = "/api/projects/a/settings", {"egress_authorized": True}
    base = {"Content-Type": "application/json"}
    for site in ("cross-site", "same-site", "bogus"):
        status, _, _ = client.raw(
            "POST", path, json.dumps(body), {**base, "Sec-Fetch-Site": site}
        )
        assert status == 403, site
    assert egress(client) is False
    for extra in ({}, {"Sec-Fetch-Site": "same-origin"}, {"Sec-Fetch-Site": "none"}):
        assert client.raw("POST", path, json.dumps(body), {**base, **extra})[0] == 200
    # a foreign Origin is rejected even when fetch metadata claims same-origin
    assert (
        client.post(
            path,
            body,
            {"Origin": "http://evil.example", "Sec-Fetch-Site": "same-origin"},
        )[0]
        == 403
    )


def test_writes_require_json_content_type(client):
    path = "/api/projects/a/settings"
    payload = json.dumps({"egress_authorized": True})
    for ctype in (
        "application/x-www-form-urlencoded",
        "text/plain",
        "multipart/form-data; boundary=x",
        "",
    ):
        headers = {
            "Origin": client.origin,
            **({"Content-Type": ctype} if ctype else {}),
        }
        status, _, _ = client.raw("POST", path, payload, headers)
        assert status == 415, ctype
    assert egress(client) is False
    ok = {"Origin": client.origin, "Content-Type": "Application/JSON; charset=utf-8"}
    assert client.raw("POST", path, payload, ok)[0] == 200


def test_other_write_methods_are_checked_then_rejected(client):
    for method in ("PUT", "PATCH", "DELETE"):
        assert (
            client.raw(
                method,
                "/api/projects/a/settings",
                "{}",
                {"Origin": "http://evil.example"},
            )[0]
            == 403
        )
        assert (
            client.raw(
                method, "/api/projects/a/settings", "{}", {"Origin": client.origin}
            )[0]
            == 405
        )
    assert (
        client.raw(
            "POST",
            "/",
            "{}",
            {"Origin": client.origin, "Content-Type": "application/json"},
        )[0]
        == 405
    )


def test_security_headers_on_every_response(client):
    for path in ("/", "/app.js", "/api/projects", "/api/missing", "/nope"):
        _, headers, _ = client.raw("GET", path)
        csp = headers["Content-Security-Policy"]
        assert "default-src 'self'" in csp and "frame-ancestors 'none'" in csp
        assert "unsafe-inline" not in csp and "unsafe-eval" not in csp
        assert headers["X-Content-Type-Options"] == "nosniff"
        assert headers["Referrer-Policy"] == "no-referrer"
        assert headers["X-Frame-Options"] == "DENY"
    assert "Access-Control-Allow-Origin" not in client.raw("GET", "/api/projects")[1]


# --- static assets and frontend ----------------------------------------------------


def test_static_assets_are_served_with_content_types(client):
    expected = {
        "/": "text/html",
        "/index.html": "text/html",
        "/app.css": "text/css",
        "/app.js": "text/javascript",
    }
    for path, ctype in expected.items():
        status, headers, body = client.raw("GET", path)
        assert status == 200 and headers["Content-Type"].startswith(ctype) and body
    assert "charset=utf-8" in client.raw("GET", "/")[1]["Content-Type"]


@pytest.mark.parametrize(
    "path",
    [
        "/../api.py",
        "/%2e%2e/api.py",
        "/..%2fapi.py",
        "/static/../../api.py",
        "/%2e%2e%2f%2e%2e%2fschema.py",
        "/..\\api.py",
        "/app.js%00.png",
        "/missing.js",
        "//etc/passwd",
    ],
)
def test_static_path_traversal_is_blocked(client, path):
    status, _, body = client.raw("GET", path)
    assert status == 404
    assert b"DashboardAPI" not in body and b"import" not in body


def test_index_html_has_no_inline_script_style_or_handlers():
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    assert not re.search(r"<script(?![^>]*\bsrc=)", html)
    assert not re.search(r"\son\w+\s*=", html)
    assert not re.search(r"\sstyle\s*=", html) and "<style" not in html
    assert "http://" not in html and "https://" not in html  # no CDN
    css = (STATIC_DIR / "app.css").read_text(encoding="utf-8")
    assert "@import" not in css and "http" not in css


def test_frontend_never_assigns_html_from_data():
    js = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    for forbidden in (
        "innerHTML",
        "outerHTML",
        "insertAdjacentHTML",
        "document.write",
        "eval(",
        "new Function",
    ):
        assert forbidden not in js, forbidden
    for label in (
        "复制到新会话",
        "来自导入，尚未确认",
        "创建回滚快照",
        "永久清除",
        "L0 顶层预算",
    ):
        assert label in js


FAKE_DOM = r"""
const fs = require('fs'), vm = require('vm');
const [appJs, dataFile] = process.argv.slice(2);
const data = JSON.parse(fs.readFileSync(dataFile, 'utf8'));
class TextNode { constructor(d) { this.nodeType = 3; this.data = String(d); } }
class El {
  constructor(tag) { this.nodeType = 1; this.tagName = tag.toUpperCase(); this.children = []; this.attrs = {};
    this.listeners = {}; this.style = {}; this.className = ''; this.hidden = false; }
  get firstChild() { return this.children[0] || null; }
  get textContent() { return this.children.map((c) => (c.nodeType === 3 ? c.data : c.textContent)).join(''); }
  set textContent(v) { this.children = [new TextNode(v)]; }
  appendChild(c) { this.children.push(c); return c; }
  append(...cs) { cs.forEach((c) => this.children.push(typeof c === 'string' ? new TextNode(c) : c)); }
  replaceChildren(...cs) { this.children = []; this.append(...cs); }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
  addEventListener(t, f) { this.listeners[t] = f; }
  remove() {}
}
for (const bad of ['innerHTML', 'outerHTML']) {
  Object.defineProperty(El.prototype, bad, { set() { throw new Error('unsafe ' + bad); }, get() { return ''; } });
}
El.prototype.insertAdjacentHTML = () => { throw new Error('unsafe insertAdjacentHTML'); };
const document = { createElement: (t) => new El(t), createTextNode: (d) => new TextNode(d),
  getElementById: () => null, readyState: 'complete', addEventListener() {} };
const ctx = { document, globalThis: null, console, setTimeout, clearTimeout };
ctx.globalThis = ctx;
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(appJs, 'utf8'), ctx);
const ui = ctx.LinkLoomUI;
const roots = [
  ui.renderHandoff(data.overview.handoff),
  ui.renderDreamStatus(data.overview.dream),
  ui.renderTimelineEntry(data.entry, { pin() {}, unpin() {}, loadEvidence() {} }),
  ui.renderEvidence(data.evidence),
  ui.renderL0(data.l0),
  ...data.diff.changes.map(ui.renderChange),
];
const found = { script: 0, img: 0, handlers: 0, payloadTexts: 0, unsafeAttrs: 0, tags: new Set() };
(function walk(n) {
  if (n.nodeType === 3) { if (n.data.includes(data.payload)) found.payloadTexts++; return; }
  found.tags.add(n.tagName);
  if (n.tagName === 'SCRIPT') found.script++;
  if (n.tagName === 'IMG' || n.tagName === 'IFRAME') found.img++;
  for (const k of Object.keys(n.attrs)) {
    if (/^on/i.test(k) || k === 'srcdoc') found.handlers++;
    if (String(n.attrs[k]).includes('<')) found.unsafeAttrs++;
  }
  n.children.forEach(walk);
})({ nodeType: 1, tagName: 'ROOT', attrs: {}, children: roots });
found.tags = [...found.tags].sort();
const imported = roots[0].children.find((c) => c.attrs['data-section'] === 'imported');
found.importedClass = imported.className;
found.importedText = imported.textContent;
console.log(JSON.stringify(found));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_frontend_renders_hostile_text_as_text_nodes(client, tmp_path):
    _, overview = client.get("/api/projects/a/overview")
    # Put the payload everywhere an untrusted string can appear.
    overview["handoff"]["sections"][3]["items"] = [XSS]
    overview["dream"]["latest"].update(status="failed", error=XSS)
    entry = node_entry(client, "n-xss")
    entry["topic"] = XSS
    evidence = client.get("/api/projects/a/nodes/n-xss/evidence")[1]
    l0 = client.get("/api/projects/a/l0")[1]
    l0["sections"][1]["entries"][0]["text"] = XSS
    diff = client.get(
        f"/api/projects/a/snapshots/{overview['head']['snapshot_id']}/diff"
    )[1]
    diff["changes"][0]["node_text"] = XSS
    diff["changes"][0]["reason"] = XSS
    data_file = tmp_path / "data.json"
    data_file.write_text(
        json.dumps(
            {
                "overview": overview,
                "entry": entry,
                "evidence": evidence,
                "l0": l0,
                "diff": diff,
                "payload": XSS,
            }
        ),
        encoding="utf-8",
    )
    script = tmp_path / "render.js"
    script.write_text(FAKE_DOM, encoding="utf-8")
    run = subprocess.run(
        ["node", str(script), str(STATIC_DIR / "app.js"), str(data_file)],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert run.returncode == 0, run.stderr
    found = json.loads(run.stdout)
    assert found["payloadTexts"] >= 5
    assert (
        found["script"]
        == found["img"]
        == found["handlers"]
        == found["unsafeAttrs"]
        == 0
    )
    assert "SCRIPT" not in found["tags"]
    assert "imported" in found["importedClass"]
    assert "来自导入，尚未确认" in found["importedText"]


# --- #157 retrieval path and CLI ---------------------------------------------------


def test_backend_is_adapter_when_retrieval_is_absent(db, monkeypatch):
    def missing(name, *args):
        raise ImportError(name)

    monkeypatch.setattr(dashboard_api.importlib, "import_module", missing)
    assert DashboardAPI(backend="auto").retrieval.name == "adapter"
    with pytest.raises(ImportError):
        DashboardAPI(backend="retrieval").retrieval.name  # noqa: B018
    with pytest.raises(ValueError):
        DashboardAPI(backend="other")


@pytest.fixture
def retrieval157(monkeypatch):
    """Expose a reference checkout of #157 as ``linkloom.v2.retrieval`` (set LINKLOOM_157_SRC)."""
    src = os.environ.get("LINKLOOM_157_SRC")
    if not src or not (Path(src) / "linkloom/v2/retrieval/__init__.py").exists():
        pytest.skip(
            "set LINKLOOM_157_SRC to a checkout containing linkloom/v2/retrieval to test the #157 path"
        )
    from linkloom import v2

    if hasattr(v2, "retrieval"):
        pytest.skip("linkloom.v2.retrieval is already part of this checkout")
    monkeypatch.setattr(v2, "__path__", [*v2.__path__, str(Path(src) / "linkloom/v2")])
    importlib.invalidate_caches()
    yield importlib.import_module("linkloom.v2.retrieval")
    for name in [n for n in sys.modules if n.startswith("linkloom.v2.retrieval")]:
        del sys.modules[name]
    v2.__dict__.pop("retrieval", None)


def test_real_retrieval_matches_adapter(retrieval157, db, seeded):
    paths = [
        "/api/projects/a/overview",
        "/api/projects/a/search?q=helix",
        "/api/projects/a/nodes/n-helix/evidence",
        "/api/projects/a/l0",
    ]
    results = {}
    for backend in ("adapter", "retrieval"):
        server, thread = serve(DashboardAPI(backend=backend))
        try:
            client = Client(server.port)
            results[backend] = {p: client.get(p) for p in paths}
            assert results[backend][paths[0]][1]["backend"] == backend
            assert client.get("/api/projects/a/nodes/b-node/evidence")[0] == 404
            assert client.get("/api/projects/nope/overview")[0] == 404
        finally:
            server.shutdown()
            server.server_close()
            thread.join(5)
    adapter, real = results["adapter"], results["retrieval"]
    ours, theirs = (r[paths[0]][1]["handoff"]["sections"] for r in (adapter, real))
    for mine, other in zip(ours, theirs, strict=True):
        if (
            mine["key"] == "reasons"
        ):  # #157 words the superseded line differently over time
            assert all(
                "切换到 helix，因为内置 LSP" in item
                for item in (*mine["items"], *other["items"])
            )
        else:
            assert mine == other
    assert real[paths[0]][1]["handoff"]["text"].startswith(
        "## 当前决定\n- 编辑器使用 helix"
    )
    ids = lambda r: [h["node_id"] for h in r["hits"]]
    assert ids(adapter[paths[1]][1]) == ids(real[paths[1]][1])
    assert adapter[paths[2]][1]["chain"] == real[paths[2]][1]["chain"]
    entry_ids = lambda r: [
        (s["section"], [e["node_id"] for e in s["entries"]]) for s in r["sections"]
    ]
    assert entry_ids(adapter[paths[3]][1]) == entry_ids(real[paths[3]][1])


def test_dashboard_command_is_registered_and_rejects_non_loopback(capsys):
    from linkloom.v2 import cli
    from linkloom.v2.dashboard import command

    assert cli._commands["dashboard"] is command.dashboard_command
    for host in ("0.0.0.0", "::", "192.168.1.5"):
        assert cli.dispatch("dashboard", ["--host", host]) == 2
        assert "127.0.0.1" in capsys.readouterr().err
    assert cli.dispatch("dashboard", ["--port", "notanumber"]) == 2


def test_dashboard_command_serves_until_interrupted(db, monkeypatch, capsys):
    from linkloom.v2.dashboard import command

    def interrupt(self, *args):
        raise KeyboardInterrupt

    monkeypatch.setattr(DashboardServer, "serve_forever", interrupt)
    assert (
        command.dashboard_command(
            ["--db", os.environ["LINKLOOM_V2_DB"], "--port", "0", "--project", "a"]
        )
        == 0
    )
    assert re.search(r"http://127\.0\.0\.1:\d+/", capsys.readouterr().out)


def test_dashboard_server_module_exports():
    assert dashboard_server.LOOPBACK_HOST == "127.0.0.1"
    assert DashboardRetrievalAdapter.name == "adapter"
