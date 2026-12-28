"""Track 1 product data handed to a new agent over the read-only #172 MCP server (real stdio)."""

import asyncio
import json
import os
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest
from mcp import Client, StdioServerParameters

from linkloom.v2.store import connect, init_db
from linkloom.v2.web.api import ProductAPI
from tests.v2.fixtures.dreamtapir_seed import MOUSE, SECRET, SECRET_TEXT, seed
from tests.v2.fixtures.dreamtapir_track1 import (
    GOAL,
    METHOD,
    GroundedRunner,
    conversation_files,
)
from tests.v2.test_dreamtapir_track1_contract import Server

ROOT = Path(__file__).resolve().parents[2]
ENV = {"PYTHONPATH": str(ROOT / "src"), "PATH": os.environ.get("PATH", "/usr/bin:/bin")}


@pytest.fixture
def accepted(tmp_path):
    """A database with legacy neighbours plus Track 1 data whose suggestion was accepted over HTTP."""
    db = tmp_path / "handoff.db"
    with closing(connect(str(db))) as conn:
        init_db(conn)
        seed(conn)
    ProductAPI(db, GroundedRunner).handle("POST", "/api/v2/import/commit", {}, conversation_files())
    server = Server(db, GroundedRunner)
    server.post("dream/run")
    (s,) = server.get("suggestions?status=pending")
    server.post(f"suggestions/{s['suggestion_id']}/accept")
    server.stop()
    return db, s


def params(db, project):
    return StdioServerParameters(
        command=sys.executable,
        args=["-m", "linkloom.v2.graph.mcp_readonly", "--db", str(db), "--project", project],
        env=ENV,
    )


async def call(client, name, **args):
    return (await client.call_tool(name, args)).structured_content


def test_new_agent_reads_the_accepted_method_after_restart(accepted):
    db, s = accepted
    restarted = Server(db, GroundedRunner)  # the dashboard restarted before the agent connects
    try:
        assert restarted.get(f"links?id={s['target_id']}")[0]["method"] == METHOD
    finally:
        restarted.stop()

    async def agent():
        async with Client(params(db, "workspace")) as client:
            names = {t.name for t in (await client.list_tools()).tools}
            assert "memory_links" in names and not names & {"memory_record_episode", "memory_collect", "memory_dream"}
            data = await call(client, "memory_links")
            (link,) = data["links"]
            assert data["status"] == "OK" and link["method"] == METHOD
            assert link["counterpart"]["quote"] == METHOD and link["counterpart"]["quote_speaker"] == "assistant"
            assert link["counterpart"]["quote_session"] and link["counterpart"]["quote_time"]
            assert link["this_side"]["quote"] == GOAL and link["this_side"]["quote_speaker"] == "user"
            assert METHOD in link["reason"] and GOAL in link["reason"]
            own = await call(client, "memory_links", node_id=s["target_id"])
            assert len(own["links"]) == 1

    asyncio.run(agent())


def test_isolation_and_write_tools_stay_blocked(accepted):
    db, _ = accepted

    def counts():
        with closing(connect(str(db))) as conn:
            return [conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in ("l2_episodes", "memory_snapshots", "dt_links")]

    async def agent():
        async with Client(params(db, "workspace")) as client:
            assert (await call(client, "memory_links", project_id=MOUSE))["error_code"] == "PROJECT_NOT_AUTHORIZED"
            assert (await call(client, "memory_index", project_id=SECRET))["error_code"] == "PROJECT_NOT_AUTHORIZED"
            for node in ("m1", "g1", "s1"):
                result = await call(client, "memory_links", node_id=node)
                assert result["error_code"] == "NODE_NOT_FOUND"
            for node in ("m1", "s1"):
                blame = await call(client, "memory_blame", node_id=node)
                assert blame["status"] != "OK" and SECRET_TEXT not in json.dumps(blame, ensure_ascii=False)
            before = counts()
            for name, args in (("memory_record_episode", {"content": "x"}), ("memory_collect", {}), ("memory_dream", {})):
                denied = await client.call_tool(name, args)
                assert denied.is_error and denied.structured_content["status"] == "REFUSED"
            assert counts() == before
            everything = json.dumps([await call(client, n) for n in ("memory_index", "memory_log", "memory_links")], ensure_ascii=False)
            assert SECRET_TEXT not in everything

    asyncio.run(agent())


def test_unauthorized_binding_is_refused_and_revocation_hides_links(accepted):
    db, _ = accepted
    for project in (SECRET, "no-such-project"):
        run = subprocess.run(
            [sys.executable, "-m", "linkloom.v2.graph.mcp_readonly", "--db", str(db), "--project", project],
            capture_output=True, text=True, timeout=60, env=ENV, check=False,
        )
        assert run.returncode != 0 and "not available" in run.stderr

    async def agent():
        async with Client(params(db, "workspace")) as client:
            with closing(connect(str(db))) as conn:
                conn.execute("UPDATE projects SET authorized=0 WHERE project_id='workspace'")
            data = await call(client, "memory_links")
            assert data["error_code"] == "PROJECT_NOT_AUTHORIZED" and METHOD not in json.dumps(data, ensure_ascii=False)

    asyncio.run(agent())


def test_legacy_project_binding_still_works_next_to_track1_tables(accepted):
    db, _ = accepted

    async def agent():
        async with Client(params(db, MOUSE)) as client:
            data = await call(client, "memory_links")
            assert data["status"] == "OK" and data["links"] == []

    asyncio.run(agent())


def test_verify_script_passes():
    run = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "verify_dreamtapir_mcp_handoff.py")],
        capture_output=True, text=True, timeout=240, env=ENV, check=False,
    )
    assert run.returncode == 0, run.stdout[-1500:] + run.stderr[-500:]
    assert "FAIL" not in run.stdout
