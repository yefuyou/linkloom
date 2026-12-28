"""DreamTapir graph layer, discovery flow and dashboard routes (offline, real store)."""

import http.client
import json
import re
import threading
from contextlib import closing
from urllib.parse import quote

import pytest

from linkloom.v2.dashboard import DashboardAPI, make_server
from linkloom.v2.dashboard.server import STATIC_DIR
from linkloom.v2.graph import object_type
from linkloom.v2.graph import store as dt
from linkloom.v2.models import Episode, Node
from linkloom.v2.store import append_episode, connect, create_snapshot, register_project
from tests.v2.fixtures.dreamtapir_seed import GARDEN, MOUSE, SECRET, SECRET_TEXT, seed

XSS = "<script>alert(1)</script><img src=x onerror=alert(1)>"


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

    def get(self, path):
        status, _, body = self.raw("GET", quote(path, safe="/?&=:%|"))
        return status, json.loads(body)

    def post(self, path, payload=None, headers=None):
        base = {"Content-Type": "application/json", "Origin": self.origin}
        status, _, body = self.raw(
            "POST", path, json.dumps(payload or {}), {**base, **(headers or {})}
        )
        return status, json.loads(body)


def serve(db_path):
    server = make_server(DashboardAPI(db_path), port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def stop(server, thread):
    server.shutdown()
    server.server_close()
    thread.join(5)


@pytest.fixture
def seeded(db):
    seed(db)
    # conftest registers two empty projects; keep them out of the picture.
    db.execute("UPDATE projects SET authorized=0 WHERE project_id IN ('a','b')")
    return db.execute("PRAGMA database_list").fetchone()[2]


@pytest.fixture
def client(seeded):
    server, thread = serve(seeded)
    yield Client(server.port)
    stop(server, thread)


def cross_suggestion(client):
    _, data = client.get("/api/discoveries")
    return next(
        d for d in data["discoveries"] if d["relation"] == "reuse" and "角色动画" in d["reason"]
    )


def test_type_mapping():
    assert object_type("idea", "unverified") == "inspiration"
    assert object_type("fact", "idea") == "inspiration"
    assert object_type("project_state", "unverified") == "project"
    assert object_type("project_state", "idea") == "inspiration"
    for kind in ("fact", "code_decision", "preference", "profile"):
        assert object_type(kind, "unverified") == "knowledge"


def test_graph_nodes_types_and_current_only(client):
    _, graph = client.get("/api/graph")
    by_id = {n["node_id"]: n for n in graph["nodes"] if n["node_id"]}
    assert by_id["g1"]["type"] == "knowledge" and by_id["g2"]["type"] == "inspiration"
    assert by_id["g3"]["type"] == "project"
    assert "g-old" not in by_id  # superseded nodes are not current
    hubs = [n for n in graph["nodes"] if n["is_hub"]]
    assert {n["project_name"] for n in hubs} == {"梦境花园", "小鼠职场记"}
    assert {"member", "suggested", "evolution"} <= {e["kind"] for e in graph["edges"]}
    assert graph["counts"]["knowledge"] == 2 and graph["counts"]["suggested"] >= 1


def test_unauthorized_project_never_appears(client):
    urls = ("/api/graph", "/api/discoveries", "/api/library", "/api/review", "/api/projects-overview")
    blob = json.dumps([client.get(u)[1] for u in urls], ensure_ascii=False)
    assert SECRET_TEXT not in blob and "秘密项目" not in blob
    assert client.get(f"/api/library?project={SECRET}")[0] == 403
    assert client.get(f"/api/graph/nodes/{SECRET}/s1")[0] == 403
    assert client.get("/api/library?project=nope")[0] == 404
    assert client.post(f"/api/projects/{SECRET}/next-steps", {"next_steps": "x"})[0] == 403


def test_cross_project_suggestion_is_explained_and_two_sided(client):
    d = cross_suggestion(client)
    assert d["cross_project"] and d["status"] == "suggested"
    assert "梦境花园里记录了一个" in d["reason"] and "ease-out" in d["reason"]
    assert "小鼠职场记的角色动画" in d["reason"]  # built from the stored method sentence and shared terms
    garden_side = d["a"] if d["a"]["project_id"] == GARDEN else d["b"]
    assert d["method_gid"] == garden_side["gid"]
    sides = {d["a"]["project_id"]: d["a"], d["b"]["project_id"]: d["b"]}
    assert set(sides) == {GARDEN, MOUSE}
    assert "ease-out" in sides[GARDEN]["quote"]
    assert sides[GARDEN]["quote_session"] == "session-garden-1"
    assert "缓动" in sides[MOUSE]["quote"] and sides[MOUSE]["quote_session"] == "session-mouse-1"
    assert sides[GARDEN]["quote_is_original"] and sides[GARDEN]["quote_time"]
    found = client.get("/api/discoveries")[1]["discoveries"]
    mentions = [x for x in found if x["relation"] == "mention"]
    assert mentions and "梦境花园" in mentions[0]["reason"]


def test_suggestions_are_idempotent(client):
    first = client.get("/api/discoveries")[1]["discoveries"]
    second = client.get("/api/discoveries")[1]["discoveries"]
    assert [d["link_id"] for d in first] == [d["link_id"] for d in second]


def test_confirm_persists_bidirectionally_across_reconnect(seeded, client):
    link = cross_suggestion(client)
    status, res = client.post(
        f"/api/discoveries/{link['link_id']}/confirm", {"note": "同一套缓动"}
    )
    assert status == 200 and res["discovery"]["status"] == "confirmed"
    with closing(connect(seeded)) as conn:
        rows = conn.execute("SELECT * FROM dtg_links WHERE status='confirmed'").fetchall()
    assert len(rows) == 1 and rows[0]["note"] == "同一套缓动"
    assert (rows[0]["a_project_id"], rows[0]["a_ref"]) < (rows[0]["b_project_id"], rows[0]["b_ref"])
    server, thread = serve(seeded)  # a fresh server on the same file
    try:
        fresh = Client(server.port)
        for pid in (GARDEN, MOUSE):
            links = fresh.get(f"/api/links?project={pid}")[1]["links"]
            assert [x["link_id"] for x in links] == [link["link_id"]]
            assert links[0]["counterpart"]["project_id"] != pid
        pending = fresh.get("/api/discoveries")[1]["discoveries"]
        assert link["link_id"] not in [d["link_id"] for d in pending]
        edges = fresh.get("/api/graph")[1]["edges"]
        assert next(e for e in edges if e.get("link_id") == link["link_id"])["kind"] == "confirmed"
        assert fresh.get("/api/review")[1]["links"]["cross_project"] == 1
        assert fresh.post(f"/api/discoveries/{link['link_id']}/ignore")[0] == 400
    finally:
        stop(server, thread)


def test_ignore_persists_and_never_returns(seeded, client):
    ignored = [d["link_id"] for d in client.get("/api/discoveries")[1]["discoveries"]]
    assert ignored
    for link_id in ignored:
        assert client.post(f"/api/discoveries/{link_id}/ignore")[0] == 200
    assert client.get("/api/discoveries")[1]["discoveries"] == []
    # New memory changes the fingerprint; ignored pairs must not be resurrected.
    with closing(connect(seeded)) as conn:
        append_episode(
            conn,
            Episode(GARDEN, "codex", "新的想法", episode_id="g-e9", session_id="s9", event_id="g-e9"),
        )
    server, thread = serve(seeded)
    try:
        again = Client(server.port).get("/api/discoveries")[1]["discoveries"]
        assert not {d["link_id"] for d in again} & set(ignored)
    finally:
        stop(server, thread)
    with closing(connect(seeded)) as conn:
        n = conn.execute("SELECT count(*) FROM dtg_links WHERE status='ignored'").fetchone()[0]
    assert n == len(ignored)


def test_unknown_discovery_is_404(client):
    assert client.get("/api/discoveries/nope")[0] == 404
    assert client.post("/api/discoveries/nope/confirm")[0] == 404


def test_next_steps_persist_and_validate(seeded, client):
    path = f"/api/projects/{GARDEN}/next-steps"
    assert client.post(path, {"next_steps": "  先做第二关\r\n再调缓动 "})[0] == 200
    with closing(connect(seeded)) as conn:
        assert dt.get_next_steps(conn, GARDEN)[0] == "先做第二关\n再调缓动"
    projects = {p["project_id"]: p for p in client.get("/api/projects-overview")[1]["projects"]}
    assert projects[GARDEN]["next_steps"] == "先做第二关\n再调缓动"
    assert projects[MOUSE]["next_steps"] == ""
    assert client.post(path, {"next_steps": "x" * 2001})[0] == 400
    assert client.post(path, {"next_steps": 5})[0] == 400
    assert client.post(path, {})[0] == 400
    assert client.post("/api/projects/missing/next-steps", {"next_steps": "x"})[0] == 404


def test_library_filters_and_search(client):
    def lib(query):
        return client.get("/api/library" + query)

    assert lib("")[1]["total"] == 6
    knowledge = lib("?type=knowledge")[1]["items"]
    assert {i["type"] for i in knowledge} == {"knowledge"} and len(knowledge) == 2
    mouse = lib(f"?type=inspiration&project={MOUSE}")[1]["items"]
    assert {i["node_id"] for i in mouse} == {"m2"}
    assert [i["node_id"] for i in lib("?q=ease-out")[1]["items"]] == ["g1"]
    assert [i["node_id"] for i in lib("?q=粒子")[1]["items"]] == ["g2"]
    assert lib("?q=没有这个词")[1]["items"] == []
    assert lib("?type=bogus")[0] == 400


def test_search_and_node_detail(client):
    _, found = client.get("/api/graph/search?q=缓动")
    assert {n["node_id"] for n in found["nodes"]} == {"g1", "m1"}
    assert client.get("/api/graph/search?q=")[0] == 400
    status, detail = client.get(f"/api/graph/nodes/{GARDEN}/g1")
    assert status == 200 and "ease-out" in detail["quotes"][0]["content"]
    assert detail["quotes"][0]["session_id"] == "session-garden-1"
    assert any(link["status"] == "suggested" for link in detail["links"])
    assert client.get(f"/api/graph/nodes/{GARDEN}/m1")[0] == 404  # another project's node
    assert client.get(f"/api/graph/nodes/{GARDEN}/project:{GARDEN}")[0] == 200


def test_graph_focus_on_discovery(client):
    link = cross_suggestion(client)
    _, graph = client.get(f"/api/graph?link={link['link_id']}")
    ids = {n["id"] for n in graph["nodes"]}
    assert link["a"]["gid"] in ids and link["b"]["gid"] in ids
    assert len(ids) < len(client.get("/api/graph")[1]["nodes"])
    assert client.get("/api/graph?focus=nope")[0] == 404


def test_review_reflects_database(client):
    link = cross_suggestion(client)
    client.post(f"/api/discoveries/{link['link_id']}/confirm")
    _, review = client.get("/api/review")
    assert review["counts"]["knowledge"] == 2 and review["counts"]["inspiration"] == 2
    assert review["links"]["confirmed"] == 1 and review["links"]["cross_project"] == 1
    assert review["span"]["days"] == 9
    assert {"link", "organize", "memory"} <= {m["kind"] for m in review["milestones"]}
    assert review["yearly"]["year"] == 2026 and review["yearly"]["links_confirmed"] == 1


def test_purge_removes_links_and_notes(seeded, client):
    link = cross_suggestion(client)
    client.post(f"/api/discoveries/{link['link_id']}/confirm")
    client.post(f"/api/projects/{GARDEN}/next-steps", {"next_steps": "秘密计划"})
    assert client.post(f"/api/projects/{GARDEN}/purge", {"confirm": GARDEN})[0] == 200
    with closing(connect(seeded)) as conn:
        assert conn.execute("SELECT count(*) FROM dtg_links").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM dtg_project_notes").fetchone()[0] == 0
    assert "ease-out" not in json.dumps(client.get("/api/review")[1], ensure_ascii=False)


def test_revoked_project_hides_links(client):
    link = cross_suggestion(client)
    client.post(f"/api/discoveries/{link['link_id']}/confirm")
    client.post(f"/api/projects/{MOUSE}/settings", {"collection_authorized": False})
    assert client.get(f"/api/links?project={GARDEN}")[1]["links"] == []
    assert "小鼠" not in json.dumps(client.get("/api/graph")[1], ensure_ascii=False)


def test_write_routes_inherit_server_guards(client):
    link = cross_suggestion(client)
    for path, payload in (
        (f"/api/discoveries/{link['link_id']}/confirm", {}),
        (f"/api/discoveries/{link['link_id']}/ignore", {}),
        (f"/api/projects/{GARDEN}/next-steps", {"next_steps": "x"}),
    ):
        assert client.post(path, payload, {"Origin": "http://evil.example"})[0] == 403
        cross = {"Sec-Fetch-Site": "cross-site"}
        assert client.post(path, payload, cross)[0] == 403
        status, _, _ = client.raw("POST", path, json.dumps(payload), {"Origin": client.origin})
        assert status == 415
        json_type = {"Content-Type": "application/json", "Host": "evil.example"}
        assert client.raw("POST", path, "{}", json_type)[0] == 403
        assert client.raw("GET", path)[0] == 405
    assert client.get("/api/discoveries")[1]["discoveries"]  # nothing was applied


def test_hostile_text_is_plain_json(db):
    seed(db)
    register_project(db, "xss", f"项目 {XSS}")
    append_episode(db, Episode("xss", "codex", XSS, episode_id="x1", session_id=XSS, event_id="x1"))
    nodes = [Node("x", f"角色动画 {XSS}", subject="角色动画", episode_ids=("x1",))]
    create_snapshot(db, "xss", None, "dream", nodes, [], [], [])
    path = db.execute("PRAGMA database_list").fetchone()[2]
    server, thread = serve(path)
    try:
        c = Client(server.port)
        for url in ("/api/graph", "/api/discoveries", "/api/library", "/api/review", "/api/projects-overview"):
            status, headers, _ = c.raw("GET", url)
            assert status == 200 and headers["Content-Type"].startswith("application/json")
            assert "Content-Security-Policy" in headers
        assert XSS in c.get("/api/library?q=alert")[1]["items"][0]["text"]
        assert c.get("/api/graph/nodes/xss/x")[1]["quotes"][0]["content"] == XSS
    finally:
        stop(server, thread)


# --- static assets ---------------------------------------------------------------------


def read(name):
    return (STATIC_DIR / name).read_text(encoding="utf-8")


def test_no_html_injection_apis_in_any_script():
    scripts = sorted(STATIC_DIR.rglob("*.js"))
    assert {p.name for p in scripts} >= {"app.js", "dt.js"}
    for path in scripts:
        code = path.read_text(encoding="utf-8")
        for bad in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function"):
            assert bad not in code, (path.name, bad)
    assert "createElementNS" in read("dt.js")


def test_index_and_styles_are_csp_safe():
    html = read("index.html")
    assert not re.search(r"<script(?![^>]*\bsrc=)", html)
    assert not re.search(r"\son\w+\s*=", html) and not re.search(r"\sstyle\s*=", html)
    assert "<style" not in html and "DreamTapir 食梦貘" in html
    css = read("dt.css")
    for token in (
        "bg-canvas", "bg-card", "bg-drawer", "text-primary", "text-inverse", "accent-gold",
        "node-project-stroke", "node-knowledge-stroke", "node-inspiration-stroke",
        "edge-pending-dash", "edge-confirmed-color", "radius-card", "radius-panel", "radius-btn",
        "radius-drawer-mobile", "ease-standard", "mode-demo-bg", "mode-personal-bg", "degraded-bg",
        "mascot-image", "empty-image", "organizing-image",
    ):
        assert f"--dt-{token}:" in css, token
    assert "#fff9ec" in css.lower() and "#0d152b" not in css.lower() and "planetarium" not in css and "@import" not in css and "http" not in css


def test_primary_nav_and_daily_views_avoid_jargon():
    js = read("dt.js")
    for label in ("首页", "导入", "整理", "图谱", "关联依据", "记忆库", "项目", "回顾", "高级管理", "接受", "忽略", "导入对话", "试用示例"):
        assert f'"{label}"' in js
    strings = re.findall(r'"([^"\n]*[\u4e00-\u9fff][^"\n]*)"|`([^`\n]*[\u4e00-\u9fff][^`\n]*)`', js)
    text = " ".join(a or b for a, b in strings)
    for word in ("HEAD", "L0", "L1", "L2", "JSON", "快照", "ingest_seq", "epistemic_status", "node_id", "diff", "snapshot"):
        assert word not in text, word


def test_admin_keeps_all_original_views():
    js = read("app.js")
    for label in ("工作台", "想法与代码时间线", "Dream 快照 Diff", "L0 顶层预算", "设置", "永久清除", "创建回滚快照", "复制到新会话"):
        assert label in js


def test_asset_slots_are_served(client):
    for path, ctype in (
        ("/dt.js", "text/javascript"),
        ("/dt.css", "text/css"),
        ("/assets/dreamtapir/assets.css", "text/css"),
        ("/assets/dreamtapir/README.md", ""),
    ):
        status, headers, body = client.raw("GET", path)
        assert status == 200 and body and headers["Content-Type"].startswith(ctype), path
        assert "default-src 'self'" in headers["Content-Security-Policy"]
    readme = client.raw("GET", "/assets/dreamtapir/README.md")[2].decode()
    for name in ("tapir-mascot-transparent", "empty-state", "frame-1-gather", "frame-2-weave"):
        assert name in readme
    css = client.raw("GET", "/assets/dreamtapir/assets.css")[2].decode()
    urls = re.findall(r'url\("([^"]+)"\)', re.sub(r"/\*.*?\*/", "", css, flags=re.DOTALL))
    assert len(urls) == 5
    for url in urls:  # every mounted image exists and is served as PNG
        status, headers, body = client.raw("GET", url)
        assert status == 200 and headers["Content-Type"] == "image/png" and body[:4] == b"\x89PNG", url


@pytest.mark.parametrize(
    "path",
    [
        "/assets/../app.js.py",
        "/assets/%2e%2e/%2e%2e/api.py",
        "/assets/dreamtapir/..%2f..%2f..%2fapi.py",
        "/assets/dreamtapir/",
        "/assets/dreamtapir/..\\..\\api.py",
        "/assets/dreamtapir/missing.png",
    ],
)
def test_asset_traversal_is_blocked(client, path):
    status, _, body = client.raw("GET", path)
    assert status == 404 and b"DashboardAPI" not in body
