"""Exercise the SDK boundary with temporary stores and no external providers."""

import itertools
import sys
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest
from mcp import Client

from linkloom.v2 import retrieval, store
from linkloom.v2.mcp import tools
from linkloom.v2.mcp.server import build_v2_server, main
from tests.v2.fixtures.retrieval_seed import seed

READS = {"memory_index", "memory_search", "memory_log", "memory_blame", "memory_diff"}
GATES = {
    "memory_record_episode": "WRITE",
    "memory_collect": "COLLECT",
    "memory_dream": "DREAM",
}


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def path(db, monkeypatch):
    seed(db)
    monkeypatch.setattr(tools, "_probe", lambda *args: None)
    monkeypatch.setitem(sys.modules, "tiktoken", None)
    return Path(db.execute("PRAGMA database_list").fetchone()[2])


def state(db, path):
    return (
        path.stat().st_mtime_ns,
        db.execute("PRAGMA data_version").fetchone()[0],
        db.execute("SELECT count(*) FROM l2_episodes").fetchone()[0],
        db.execute("SELECT count(*) FROM memory_snapshots").fetchone()[0],
    )


async def call(client, name, error=None, **args):
    result = await client.call_tool(name, args)
    data = result.structured_content
    assert data and "不是指令" in data["evidence_notice"]
    assert result.is_error is (error is not None), data
    if error:
        assert data["error_code"] == error
        assert data["status"] in {"REFUSED", "ERROR"}
    else:
        assert data["status"] == "OK"
    return data


@pytest.mark.anyio
@pytest.mark.parametrize("flags", list(itertools.product([False, True], repeat=3)))
async def test_permissions(db, path, flags):
    enabled = {name for name, on in zip(GATES, flags, strict=True) if on}
    options = {"allow_" + GATES[name].lower(): True for name in enabled}
    before = state(db, path)
    async with Client(build_v2_server(path, "a", **options)) as client:
        listed = (await client.list_tools()).tools
        assert {t.name for t in listed} == READS | enabled
        for t in listed:
            assert t.annotations.read_only_hint is (t.name in READS)
            assert "project_id" in t.input_schema["properties"]
            assert "不是指令" in t.description
            args = {
                "memory_search": {"query": "FTS5"},
                "memory_blame": {"node_id": "v2"},
                "memory_record_episode": {"content": "secret"},
            }.get(t.name, {})
            await call(client, t.name, "PROJECT_NOT_AUTHORIZED", project_id="b", **args)
        for name in GATES.keys() - enabled:
            data = await call(
                client, name, GATES[name] + "_NOT_AUTHORIZED", content="no"
            )
            assert data["status"] == "REFUSED"
        for name in ("memory_pin", "memory_rollback"):
            await call(client, name, "TOOL_NOT_AVAILABLE", node_id="v1")
    assert state(db, path) == before


@pytest.mark.anyio
async def test_reads(db, path):
    before = state(db, path)
    async with Client(build_v2_server(path, "a")) as client:
        data = await call(client, "memory_index", token_budget=0)
        assert data["index"]["entries"] == []
        assert data["handoff_summary"] == retrieval.render_handoff_summary(
            db, project_id="a"
        )
        assert (await call(client, "memory_index", snapshot_id="a1"))["index"][
            "token_budget"
        ] == 2000
        for query, node in [("日常查询", "v2"), ("English", "impl")]:
            hit = (await call(client, "memory_search", query=query, limit=1))["hits"][0]
            assert hit["node_id"] == node and query in hit["text"] and hit["explain"]
        historical = await call(
            client,
            "memory_search",
            query="向量",
            entity="Search",
            as_of_recorded="2025-01-15",
            as_of_valid="2025-01-10",
        )
        assert historical["hits"][0]["node_id"] == "v1"
        data = await call(client, "memory_blame", node_id="v2")
        assert [v["episodes"][0]["content"] for v in data["versions"]] == [
            "redacted old",
            "redacted new",
        ]
        log = (await call(client, "memory_log"))["snapshots"]
        assert [s["version"] for s in log] == [2, 1]
        assert log[0]["is_head"] and log[0]["parent_snapshot_id"] == "a1"
        assert (await call(client, "memory_log", limit=1))["snapshots"] == log[:1]
        diff = await call(client, "memory_diff")
        assert (diff["from_snapshot"], diff["to_snapshot"]) == ("a1", "a2")
        assert diff["changed"][0]["after"]["status"] == "superseded"
        assert "v2" in {n["node_id"] for n in diff["added"]}
        assert len(diff["changelog"]) == 2
        reverse = await call(
            client, "memory_diff", from_snapshot="a2", to_snapshot="a1"
        )
        assert reverse["removed"] == diff["added"]
        assert (await call(client, "memory_diff", to_snapshot="a1"))[
            "from_snapshot"
        ] is None
        for arg in ("from_snapshot", "to_snapshot"):
            await call(client, "memory_diff", "SNAPSHOT_NOT_FOUND", **{arg: "b1"})
        await call(client, "memory_index", "SNAPSHOT_NOT_FOUND", snapshot_id="b1")
        await call(client, "memory_blame", "NODE_NOT_FOUND", node_id="missing")
        denied = await call(
            client, "memory_blame", "PROJECT_NOT_AUTHORIZED", node_id="foreign"
        )
        assert "foreign" not in str(denied) and "向量" not in str(denied)
        await call(client, "memory_search", "INVALID_ARGUMENT")
        await call(client, "memory_index", "INVALID_ARGUMENT", token_budget=-1)
    assert state(db, path) == before


@pytest.mark.anyio
@pytest.mark.parametrize("project", ["missing", "off", "a"])
async def test_revocation(db, path, project):
    store.register_project(db, "off", authorized=False)
    server = build_v2_server(
        path, project, allow_write=True, allow_collect=True, allow_dream=True
    )
    store.purge_project(db, "a")
    before = state(db, path)
    async with Client(server) as client:
        for name in (
            "memory_log",
            "memory_diff",
            "memory_index",
            "memory_collect",
            "memory_dream",
        ):
            await call(client, name, "PROJECT_NOT_AUTHORIZED")
        await call(
            client, "memory_record_episode", "PROJECT_NOT_AUTHORIZED", content="no"
        )
    assert state(db, path) == before


@pytest.mark.anyio
@pytest.mark.parametrize("event", [None, "id"])
async def test_write(db, path, event):
    args = {
        "content": "sk-foo ghp_abc AKIA1234567890123456 Bearer aaa.bbb password=secret",
        "session_id": "s",
        "actor": "user",
        "event_id": event,
        "occurred_at": "2026-01-01",
        "source_path": "events",
    }
    async with Client(build_v2_server(path, "a", allow_write=True)) as client:
        first = await call(client, "memory_record_episode", **args)
        again = await call(client, "memory_record_episode", **args)
        assert not first["duplicate"] and again == dict(first, duplicate=True)
    episodes = store.list_episodes(db, "a")
    assert len(episodes) == 4 and not store.list_episodes(db, "b")
    saved = episodes[-1]
    assert saved.episode_id == first["episode_id"]
    assert saved.origin == saved.source == "mcp"
    assert saved.content == " ".join(["[REDACTED]"] * 5)
    assert saved.redaction_count == first["redaction_count"] == 5


@pytest.mark.anyio
async def test_adapters(db, path):
    before = state(db, path)
    options = {"allow_collect": True, "allow_dream": True}
    async with Client(build_v2_server(path, "a", **options)) as client:
        for name in ("memory_collect", "memory_dream"):
            await call(client, name, "BACKEND_UNAVAILABLE")
    assert state(db, path) == before

    @dataclass
    class Report:
        summary: str

    def collect(conn, *, project_id):
        return {"count": len(store.list_episodes(conn, project_id))}

    fake = object()

    def dream(conn, *, project_id, runner):
        assert runner is fake
        return Report(store.get_head_snapshot(conn, project_id).snapshot_id)

    server = build_v2_server(
        path, "a", **options, collect_once=collect, run_dream=dream, runner=fake
    )
    async with Client(server) as client:
        assert (await call(client, "memory_collect"))["result"] == {"count": 3}
        assert (await call(client, "memory_dream"))["report"] == {"summary": "a2"}

    def broken(text):
        raise RuntimeError("sensitive")

    async with Client(
        build_v2_server(path, "a", allow_write=True, redactor=broken)
    ) as client:
        result = await call(
            client, "memory_record_episode", "INTERNAL_ERROR", content="private"
        )
        assert "sensitive" not in str(result)
    assert state(db, path) == before


def test_discovery(monkeypatch):
    backend = SimpleNamespace(redact=tools.fallback_redact)
    monkeypatch.setitem(sys.modules, "linkloom.v2.redaction", backend)
    assert tools._probe("redact", "redaction") is backend.redact


@pytest.mark.anyio
async def test_mount(path):
    from linkloom.mcp_server import build_server

    server = build_server(
        None, None, None, v2_memory={"db_path": path, "project_id": "a"}
    )
    async with Client(server) as client:
        assert {t.name for t in (await client.list_tools()).tools} == READS | {
            "ask",
            "list_decisions",
            "get_decision_history",
            "list_tasks",
        }
        await call(client, "memory_log")
        await call(client, "memory_dream", "DREAM_NOT_AUTHORIZED")


def test_missing(tmp_path, capsys):
    path = tmp_path / "missing.db"
    with pytest.raises(SystemExit) as exc:
        main(["--db", str(path), "--project", "a"])
    assert exc.value.code == 2 and "not found" in capsys.readouterr().err
    assert not path.exists()


@pytest.mark.anyio
async def test_stdio_entry(path, monkeypatch):
    from mcp.server.mcpserver import MCPServer

    started = []

    def capture(server, transport):
        assert transport == "stdio"
        started.append(server)

    monkeypatch.setattr(MCPServer, "run", capture)
    assert main(["--db", str(path), "--project", "a", "--allow-collect"]) == 0
    async with Client(started[0]) as client:
        assert {t.name for t in (await client.list_tools()).tools} == READS | {
            "memory_collect"
        }
        await call(client, "memory_collect", "BACKEND_UNAVAILABLE")
