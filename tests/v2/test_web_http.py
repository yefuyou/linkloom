import json
import threading
from contextlib import contextmanager
from http.client import HTTPConnection

import pytest

from linkloom.v2.dashboard import DashboardAPI, make_server
from linkloom.v2.dashboard.server import DashboardServer
from linkloom.v2.web.api import ProductAPI
from linkloom.v2.web.cli import main

from .test_web_product import Grounded, conversations, upload


def http(port, path, body=None, method=None, status=200, **headers):
    c = HTTPConnection("127.0.0.1", port, timeout=5)
    if isinstance(body, dict):
        headers["Content-Type"] = "application/json"
        body = json.dumps(body)
    c.request(method or ("POST" if body is not None else "GET"), path, body, headers)
    r = c.getresponse()
    data = r.read()
    c.close()
    assert r.status == status, data
    assert r.getheader("Content-Security-Policy")
    return json.loads(data) if path.startswith("/api/") else data


@contextmanager
def serving(path):
    with make_server(
        DashboardAPI(path), port=0, product_api=ProductAPI(path, Grounded)
    ) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.02,))
        thread.start()
        try:
            yield server.port
        finally:
            server.shutdown()
            thread.join()


def test_http(tmp_path):
    path = tmp_path / "memory.db"
    prefix = "/api/v2/"
    with serving(path) as port:
        http(port, "/api/projects")
        http(
            port,
            prefix + "import/commit",
            upload(conversations("使用组合索引优化查询", "计划做组合索引工具")),
        )
        assert http(port, prefix + "dream/run", {})["organized_count"] == 2
        (s,) = http(port, prefix + "suggestions?status=pending")
        decision = prefix + "suggestions/" + s["suggestion_id"]
        for _ in range(2):
            assert http(port, decision + "/accept", {})["status"] == "accepted"
        http(port, decision + "/dismiss", {}, status=409)
        detail = prefix + "projects/" + s["target_id"]
        http(port, detail, {}, "PATCH", 403, Origin="https://example.org")
        http(port, detail, {}, "PATCH", 403, **{"Sec-Fetch-Site": "cross-site"})
        http(port, detail, {"next_step": "压测"}, "PATCH")
        http(port, "/api/projects", {}, "PATCH", 405)
        form = {"Content-Type": "multipart/form-data; boundary=x"}
        payload = (
            b'--x\r\nContent-Disposition: form-data; name="files"; filename="a.txt"\r\n\r\n'
            + b"word " * 14000
            + b'\r\n--x\r\nContent-Disposition: form-data; name="files"; filename="b.txt"\r\n\r\ntwo\r\n--x--\r\n'
        )
        assert http(port, prefix + "import/preview", payload, **form)["messages"] == 2
        assert (
            http(port, prefix + "import/commit", payload, **form)["imported_count"] == 2
        )
        http(port, prefix + "projects", payload, status=415, **form)
        http(port, prefix + "projects", {"title": "a" * 66000}, status=413)
    with serving(path) as port:
        project = http(port, detail)
        assert project["next_step"] == "压测"
        (note,) = project["linked_knowledge"]
        assert note["method"] == note["link_method"] == "使用组合索引优化查询"
        for key in ("target_id", "knowledge_id"):
            (link,) = http(port, prefix + "links?id=" + s[key])
            assert link["suggestion_id"] == s["suggestion_id"]


@pytest.mark.parametrize(
    "args", [["web"], ["dashboard"], ["v2", "web"], ["v2", "dashboard"]]
)
def test_cli(tmp_path, monkeypatch, args, capsys):
    assert main([*args, "--host", "0.0.0.0"]) == 2
    original = DashboardServer.serve_forever

    def check(server):
        thread = threading.Thread(target=original, args=(server, 0.02))
        thread.start()
        try:
            assert http(server.port, "/")
            assert http(server.port, "/app.js")
            assert http(server.port, "/api/v2/workspace/status")["is_empty"]
        finally:
            server.shutdown()
            thread.join()

    monkeypatch.setattr(DashboardServer, "serve_forever", check)
    assert (
        main(
            [
                *args,
                "--db",
                str(tmp_path / "new" / "memory.db"),
                "--port",
                "0",
                "--no-browser",
            ]
        )
        == 0
    )
    assert "http://127.0.0.1:" in capsys.readouterr().out


def test_legacy_delegation(monkeypatch):
    from linkloom import cli

    args = ["v2", "collect", "--help"]
    seen = []

    def legacy(argv):
        seen.append(argv)
        return 17

    monkeypatch.setattr(cli, "main", legacy)
    assert main(args) == 17
    assert seen == [args]
