"""The DreamTapir UI contract, exercised against Track 1's real /api/v2/* endpoints.

Every test talks to the real loopback HTTP server. Model output comes from the injected
``Grounded`` runner (or an unavailable one), the same way Track 1's own tests drive it.
"""

import http.client
import json
import re
import threading
from contextlib import closing
from pathlib import Path

import pytest

from linkloom.v2.dashboard import DashboardAPI, make_server
from linkloom.v2.dashboard.server import STATIC_DIR
from linkloom.v2.inference import FakeRunner
from linkloom.v2.store import connect
from linkloom.v2.web.api import ProductAPI
from tests.v2.test_web_product import Grounded, conversations, upload

XSS = "<script>alert(1)</script><img src=x onerror=alert(1)>"
METHOD = "Use sourdough starter and fold the dough"
GOAL = "I want a sourdough bakery"
PAIR_A = (METHOD, GOAL)
PAIR_B = ("Create SQLite indexes on dates", "Build a SQLite index tool")


def no_model():
    return FakeRunner([None], is_available=False)


class Server:
    def __init__(self, db_path, factory=Grounded):
        self.db = Path(db_path)
        api = DashboardAPI(db_path)
        self.server = make_server(api, port=0, product_api=ProductAPI(db_path, factory))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.server.port
        self.origin = f"http://127.0.0.1:{self.port}"

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(5)

    def raw(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            res = conn.getresponse()
            return res.status, dict(res.getheaders()), res.read()
        finally:
            conn.close()

    def call(self, method, path, body=None, expect=200):
        headers = {}
        data = None
        if method != "GET":
            headers = {"Content-Type": "application/json", "Origin": self.origin}
            data = json.dumps({} if body is None else body)
        status, _, raw = self.raw(method, "/api/v2/" + path, data, headers)
        assert status == expect, (path, status, raw[:300])
        return json.loads(raw)

    def get(self, path):
        return self.call("GET", path)

    def post(self, path, body=None, expect=200):
        return self.call("POST", path, body, expect)

    def patch(self, path, body):
        return self.call("PATCH", path, body)


@pytest.fixture
def make(tmp_path):
    started = []

    def start(name="memory.db", factory=Grounded):
        server = Server(tmp_path / name, factory)
        started.append(server)
        return server

    yield start
    for server in started:
        if server.thread.is_alive():
            server.stop()


def restart(server, factory=Grounded):
    server.stop()
    return Server(server.db, factory)


def seeded(server, pair=PAIR_A):
    server.post("import/commit", upload(conversations(*pair)))
    assert server.post("dream/run")["status"] == "succeeded"
    (s,) = server.get("suggestions?status=pending")
    return s


def test_first_open_is_empty_and_guide_is_plain_text(make):
    server = make()
    status = server.get("workspace/status")
    assert status["is_empty"] and status["mode"] == "personal"
    assert status["pending_suggestions"] == status["unorganized_count"] == 0
    assert server.get("knowledge") == [] and server.get("projects") == [] and server.get("ideas") == []
    guide = server.get("import/guide")
    assert {"chatgpt", "claude_code", "codex", "privacy"} <= guide.keys()
    assert all(isinstance(v, str) and v for v in guide.values())
    status, _, body = server.raw("GET", "/")
    assert status == 200 and b"/dt.js" in body


def test_two_files_preview_then_commit(make):
    server = make()
    two = {
        "files": [
            {"filename": "old.json", "content": json.dumps(conversations(*PAIR_A)[:1])},
            {"filename": "new.json", "content": json.dumps(conversations(*PAIR_A)[1:])},
        ]
    }
    before = server.db.read_bytes()
    preview = server.post("import/preview", two)
    assert preview["new_count"] == 2 and preview["sessions"] == 2 and len(preview["files"]) == 2
    assert server.db.read_bytes() == before  # preview never writes
    commit = server.post("import/commit", two)
    assert commit["imported_count"] == 2 and commit["unorganized_count"] == 2
    again = server.post("import/commit", two)
    assert again["imported_count"] == 0 and again["skipped_duplicates"] == 2
    assert not server.get("workspace/status")["is_empty"]


def test_multipart_import_and_bad_file(make):
    server = make()
    boundary = "xBOUNDARYx"
    content = json.dumps(conversations(*PAIR_A))
    body = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="files"; filename="c.json"\r\n'
        f"Content-Type: application/json\r\n\r\n{content}\r\n--{boundary}--\r\n"
    )
    headers = {"Content-Type": f"multipart/form-data; boundary={boundary}", "Origin": server.origin}
    status, _, raw = server.raw("POST", "/api/v2/import/commit", body.encode(), headers)
    assert status == 200 and json.loads(raw)["imported_count"] == 2
    bad = {"files": [{"filename": "bad.json", "content": "?"}]}
    assert server.post("import/preview", bad)["files"][0]["error"]
    error = server.post("import/commit", bad, expect=400)
    assert error["code"] == "invalid_request" and error["error"]


def test_no_model_leaves_records_searchable(make):
    server = make(factory=no_model)
    server.post("import/commit", upload(conversations("使用组合索引 50%", "想做索引项目")))
    run = server.post("dream/run")
    assert run["status"] == "pending_model" and not run["model_status"]["available"]
    assert server.get("workspace/status")["unorganized_count"] == 2
    pending = server.get("episodes?organized=false")
    assert len(pending) == 2 and {e["speaker"] for e in pending} == {"user", "assistant"}
    assert all(e["date"] and e["source"] and e["session_id"] for e in pending)
    hits = server.get("search?q=" + "%E7%B4%A2%E5%BC%95")  # 索引
    assert len(hits["episodes"]) == 2 and hits["items"] == []
    assert server.get("suggestions?status=pending") == []


def test_suggestion_carries_both_quotes_and_evidence(make):
    server = make()
    s = seeded(server)
    for side, text, speaker in (("knowledge", METHOD, "assistant"), ("target", GOAL, "user")):
        (evidence,) = s[side]["evidence"]
        assert evidence["quote"] == text and evidence["speaker"] == speaker
        assert evidence["date"] and evidence["source"] == "import" and evidence["session_id"]
        assert text in s["reason"]
    assert s["knowledge"]["kind"] == "knowledge" and s["target"]["kind"] == "project"
    assert s["knowledge"]["method"] == METHOD and s["target"]["method"] == ""


def test_accept_creates_link_visible_from_both_ends_and_in_project(make):
    server = make()
    s = seeded(server)
    accepted = server.post(f"suggestions/{s['suggestion_id']}/accept")
    assert accepted["status"] == "accepted"
    k, t = s["knowledge_id"], s["target_id"]
    (from_k,) = server.get(f"links?id={k}")
    (from_t,) = server.get(f"links?id={t}")
    assert from_k == from_t and from_k["method"] == METHOD
    project = server.get(f"projects/{t}")
    (attached,) = project["linked_knowledge"]
    assert attached["item_id"] == k and attached["link_id"] == from_k["link_id"]
    assert attached["link_method"] == METHOD and attached["evidence"][0]["quote"] == METHOD
    assert server.post(f"suggestions/{s['suggestion_id']}/accept")["status"] == "accepted"
    assert server.post(f"suggestions/{s['suggestion_id']}/dismiss", expect=409)["code"] == "conflict"
    assert server.get("suggestions?status=pending") == []
    assert server.get("review/stats")["accepted_suggestions"] == 1


def test_link_survives_restart(make):
    server = make()
    s = seeded(server)
    server.post(f"suggestions/{s['suggestion_id']}/accept")
    server = restart(server)
    try:
        project = server.get(f"projects/{s['target_id']}")
        assert project["linked_knowledge"][0]["link_method"] == METHOD
        assert len(server.get(f"links?id={s['knowledge_id']}")) == 1
    finally:
        server.stop()


def test_dismiss_persists_and_never_returns(make):
    server = make()
    s = seeded(server)
    assert server.post(f"suggestions/{s['suggestion_id']}/dismiss")["status"] == "dismissed"
    server = restart(server)
    try:
        server.post("dream/run")
        assert server.get("suggestions?status=pending") == []
        assert server.get("suggestions?status=dismissed")[0]["suggestion_id"] == s["suggestion_id"]
        assert server.get("links?id=" + s["knowledge_id"]) == []
    finally:
        server.stop()


def test_next_step_persists_across_restart(make):
    server = make()
    s = seeded(server)
    target = s["target_id"]
    assert server.get(f"projects/{target}")["next_step"] == ""
    assert server.patch(f"projects/{target}", {"next_step": "先发一小批面团"})["next_step"] == "先发一小批面团"
    server = restart(server)
    try:
        assert server.get(f"projects/{target}")["next_step"] == "先发一小批面团"
        assert server.call("PATCH", f"projects/{target}", {}, expect=400)["code"] == "invalid_request"
        assert server.call("PATCH", f"projects/{target}", {"next_step": 5}, expect=400)["code"] == "invalid_request"
    finally:
        server.stop()


def test_manual_link_is_two_sided_without_a_suggestion(make):
    server = make(factory=no_model)
    ids = server.post("import/commit", upload(conversations("使用组合索引", "想做索引项目")))["episode_ids"]
    k = server.post("knowledge", {"title": "索引", "method": "组合", "episode_ids": ids[:1]})
    t = server.post("projects", {"title": "查询", "episode_ids": ids[1:]})
    link = server.post("links", {"knowledge_id": k["item_id"], "target_id": t["item_id"]})
    assert server.get(f"links?id={k['item_id']}") == server.get(f"links?id={t['item_id']}") == [link]
    assert server.get(f"projects/{t['item_id']}")["linked_knowledge"][0]["link_method"] == "组合"


def test_demo_never_touches_personal_database(make):
    server = make("mine.db")
    server.post("import/commit", upload([{"role": "user", "content": "personal"}]))
    before = server.db.read_bytes()
    demo = server.post("workspace/mode", {"mode": "demo"})
    assert demo["mode"] == "demo" and demo["db_file"] == "mine.demo.db" and not demo["is_empty"]
    assert server.get("workspace/status")["mode"] == "demo"
    server.post("import/commit", upload([{"role": "user", "content": "inside the demo"}]))
    server.post("workspace/demo/reset")
    assert server.db.read_bytes() == before
    assert all("personal" not in e["content"] for e in server.get("episodes"))
    back = server.post("workspace/mode", {"mode": "personal"})
    assert back["mode"] == "personal" and back["episode_count"] == 1
    assert server.db.read_bytes() == before
    assert server.call("POST", "workspace/mode", {"mode": "other"}, expect=400)["code"] == "invalid_request"


def test_hostile_text_is_stored_and_returned_as_plain_strings(make):
    server = make()
    data = [
        {"id": sid, "title": XSS, "messages": [{"role": role, "content": text, "create_time": stamp}]}
        for sid, role, text, stamp in (
            ("old", "assistant", f"Use sourdough starter {XSS}", 100),
            ("new", "user", f"I want a sourdough bakery {XSS}", 200),
        )
    ]
    server.post("import/commit", upload(data))
    server.post("dream/run")
    (s,) = server.get("suggestions?status=pending")
    assert XSS in s["knowledge"]["evidence"][0]["quote"] and s["knowledge"]["evidence"][0]["title"] == XSS
    for path in ("episodes", "knowledge", "projects", "suggestions?status=pending", "search?q=sourdough"):
        status, headers, body = server.raw("GET", "/api/v2/" + path)
        assert status == 200 and headers["Content-Type"].startswith("application/json")
        assert "Content-Security-Policy" in headers and XSS in json.loads(body).__repr__()
    assert XSS.encode() not in server.raw("GET", "/")[2]


def test_intent_only_record_never_gets_a_method(make):
    server = make()
    server.post("import/commit", upload(conversations("想做小鼠动画", "计划做小鼠动画", "user")))
    assert server.post("dream/run")["status"] == "succeeded"
    assert server.get("knowledge") == []
    assert server.get("suggestions?status=pending") == []
    assert all(not p["method"] for p in server.get("projects") + server.get("ideas"))


def test_different_inputs_give_different_results(make, tmp_path):
    shapes = []
    for name, pair in (("a.db", PAIR_A), ("b.db", PAIR_B)):
        server = make(name)
        s = seeded(server, pair)
        graph = sorted(i["title"] for i in server.get("knowledge") + server.get("projects"))
        shapes.append((s["reason"], graph, s["knowledge"]["method"]))
    (reason_a, graph_a, method_a), (reason_b, graph_b, method_b) = shapes
    assert method_a == PAIR_A[0] and method_b == PAIR_B[0]
    assert reason_a != reason_b and graph_a != graph_b
    assert PAIR_B[0] not in reason_a and PAIR_A[0] not in reason_b


def test_graph_tables_do_not_collide_in_either_order(make, tmp_path):
    # Track 1 first, then the legacy graph routes.
    server = make("one.db")
    s = seeded(server)
    server.post(f"suggestions/{s['suggestion_id']}/accept")
    status, _, body = server.raw("GET", "/api/graph")
    assert status == 200 and json.loads(body)["nodes"] is not None
    assert server.raw("GET", "/api/discoveries")[0] == 200
    status, _, body = server.raw(
        "POST",
        "/api/projects/workspace/next-steps",
        json.dumps({"next_steps": "旧版下一步"}),
        {"Content-Type": "application/json", "Origin": server.origin},
    )
    assert status == 200, body
    assert server.get(f"projects/{s['target_id']}")["linked_knowledge"]
    server.stop()
    with closing(connect(server.db)) as db:
        columns = {r[1] for r in db.execute("PRAGMA table_info(dt_links)")}
        assert columns == {"link_id", "knowledge_id", "target_id", "method", "suggestion_id", "created_at"}
        assert db.execute("SELECT count(*) FROM dtg_project_notes").fetchone()[0] == 1

    # The legacy graph first, then Track 1.
    two = make("two.db")
    assert two.raw("GET", "/api/graph")[0] == 200
    two.raw(
        "POST",
        "/api/projects/workspace/next-steps",
        json.dumps({"next_steps": "x"}),
        {"Content-Type": "application/json", "Origin": two.origin},
    )
    s2 = seeded(two, PAIR_B)
    assert two.post(f"suggestions/{s2['suggestion_id']}/accept")["status"] == "accepted"
    assert two.raw("GET", "/api/graph")[0] == 200


def test_v2_writes_keep_server_guards(make):
    server = make()
    path = "/api/v2/workspace/mode"
    body = json.dumps({"mode": "demo"})
    ok = {"Content-Type": "application/json"}
    assert server.raw("POST", path, body, {**ok, "Origin": "http://evil.example"})[0] == 403
    assert server.raw("POST", path, body, {**ok, "Host": "evil.example"})[0] == 403
    assert server.raw("POST", path, body, {"Content-Type": "text/plain"})[0] == 415
    assert server.get("workspace/status")["mode"] == "personal"


# --- static front end ---------------------------------------------------------------------


def js():
    return (STATIC_DIR / "dt.js").read_text(encoding="utf-8")


def test_frontend_uses_track1_endpoints_only():
    code = js()
    for bad in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function"):
        assert bad not in code, bad
    assert '"/api/v2"' in code
    for endpoint in (
        "/workspace/status", "/workspace/mode", "/workspace/demo/reset", "/import/guide", "/import/preview",
        "/import/commit", "/projects", "/knowledge", "/ideas", "/episodes?organized=false", "/suggestions?status=",
        "/links?id=", "/search?q=", "/review/stats", "/dream/run", "/dream/status",
    ):
        assert endpoint in code, endpoint
    for legacy in ('"/api/graph', '"/api/discoveries', '"/api/library', '"/api/status', "mode=sample", "/api/import\""):
        assert legacy not in code, legacy
    assert "next_step" in code and "PATCH" in code and "link_method" in code


def test_frontend_flow_labels_and_speakers():
    code = js()
    for label in ("导入对话", "试用示例", "接受", "忽略", "下一步", "哪些记录还没整理", "回到我的记忆"):
        assert f'"{label}"' in code or f"「{label}」" in code, label
    assert '{ user: "你", assistant: "助手", tool: "工具" }' in code and '"未知"' in code
    assert "#project/" in code and "(max-width: 600px)" in code


def test_images_are_png_and_slots_are_single_path(make):
    server = make()
    css = server.raw("GET", "/assets/dreamtapir/assets.css")[2].decode()
    urls = re.findall(r'url\("([^"]+)"\)', re.sub(r"/\*.*?\*/", "", css, flags=re.DOTALL))
    assert len(urls) == 5
    for url in urls:
        status, headers, body = server.raw("GET", url)
        assert status == 200 and headers["Content-Type"] == "image/png" and body[:4] == b"\x89PNG", url
    for slot in ("--dt-mascot-image", "--dt-empty-image"):
        assert len(re.findall(rf"{slot}:\s*url", css)) == 1
        for name in ("dt.css", "index.html", "dt.js"):
            assert not re.search(rf"{slot}:\s*url", (STATIC_DIR / name).read_text(encoding="utf-8")), name


@pytest.mark.parametrize(
    "path", ["/assets/../app.js.py", "/assets/%2e%2e/%2e%2e/api.py", "/assets/dreamtapir/..%2f..%2f..%2fapi.py", "/assets/dreamtapir/missing.png"]
)
def test_traversal_is_blocked(make, path):
    status, _, body = make().raw("GET", path)
    assert status == 404 and b"DashboardAPI" not in body
