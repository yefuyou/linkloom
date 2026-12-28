#!/usr/bin/env python3
"""End-to-end check: accept a Track 1 suggestion, restart, then hand off to a read-only MCP agent.

Seeds a temporary store with Track 1 product data (two imported conversations organized by
a fake grounded model) next to three legacy projects (two authorized, one revoked). Then it
drives the real dashboard HTTP server in a subprocess (/api/v2/*), restarts it, and talks to
``python -m linkloom.v2.graph.mcp_readonly`` over stdio, bound to the Track 1 ``workspace``
project. Prints PASS/FAIL per check and exits nonzero on any failure. Never touches a real
note library.
"""

import asyncio
import http.client
import json
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import closing, contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for extra in (ROOT, ROOT / "src"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

from mcp import Client, StdioServerParameters

from linkloom.v2.store import connect, init_db
from linkloom.v2.web.api import ProductAPI
from tests.v2.fixtures.dreamtapir_seed import (
    MOUSE,
    SECRET,
    SECRET_TEXT,
    seed,
)
from tests.v2.fixtures.dreamtapir_track1 import (
    GOAL,
    METHOD,
    GroundedRunner,
    conversation_files,
)

WORKSPACE = "workspace"
DASHBOARD = (
    "import sys; from linkloom.v2.dashboard.command import dashboard_command; "
    "sys.exit(dashboard_command(sys.argv[1:]))"
)
WRITE_TOOLS = ("memory_record_episode", "memory_collect", "memory_dream")
results: list[tuple[str, bool, str]] = []


def check(name: str, condition: bool, detail: str = "") -> bool:
    results.append((name, bool(condition), detail))
    print(f"[{'PASS' if condition else 'FAIL'}] {name}" + (f"  ({detail})" if detail and not condition else ""))
    return bool(condition)


class Dashboard:
    """The real dashboard server as a child process."""

    def __init__(self, db: Path) -> None:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.proc = subprocess.Popen(
            [sys.executable, "-u", "-c", DASHBOARD, "--db", str(db), "--port", str(self.port)],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            env={"PYTHONPATH": str(ROOT / "src"), "PATH": "/usr/bin:/bin"},
        )
        # -u keeps the child's stdout unbuffered, so the banner arrives through the pipe.
        banner = self.proc.stdout.readline()  # banner means the socket is listening
        if "dashboard" not in banner:
            self.stop()
            raise RuntimeError(f"dashboard did not start: {banner!r}")
        self.origin = f"http://127.0.0.1:{self.port}"

    def call(self, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        headers = {"Origin": self.origin, "Content-Type": "application/json"}
        try:
            conn.request(method, path, json.dumps(body or {}) if method != "GET" else None, headers)
            res = conn.getresponse()
            return res.status, json.loads(res.read())
        finally:
            conn.close()

    def stop(self) -> None:
        self.proc.terminate()
        try:
            self.proc.wait(10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        self.proc.stdout.close()


@contextmanager
def dashboard(db: Path):
    server = Dashboard(db)
    try:
        yield server
    finally:
        server.stop()


def mcp_params(db: Path, project: str) -> StdioServerParameters:
    return StdioServerParameters(
        command=sys.executable,
        args=["-m", "linkloom.v2.graph.mcp_readonly", "--db", str(db), "--project", project],
        env={"PYTHONPATH": str(ROOT / "src"), "PATH": "/usr/bin:/bin"},
    )


async def tool(client, name: str, **args) -> dict:
    return (await client.call_tool(name, args)).structured_content


async def agent_session(db: Path) -> None:
    """A brand new agent bound to the Track 1 workspace reads the method the user accepted."""
    async with Client(mcp_params(db, WORKSPACE)) as client:
        names = {t.name for t in (await client.list_tools()).tools}
        check("MCP exposes memory_links next to the read tools", "memory_links" in names)
        check("MCP exposes no write tools", not names & set(WRITE_TOOLS), str(names))

        data = await tool(client, "memory_links")
        links = data.get("links", [])
        check("memory_links returns the accepted link", data["status"] == "OK" and len(links) == 1, str(data)[:300])
        link = links[0] if links else {}
        if links:
            method, goal = link["counterpart"], link["this_side"]
            check("link carries the method text", link["method"] == METHOD, str(link)[:300])
            check("method side is the original assistant quote", method["quote"] == METHOD and method["quote_speaker"] == "assistant" and method["type"] == "knowledge")
            check("method side carries session, source and time", bool(method["quote_session"]) and bool(method["quote_time"]) and method["quote_source"] == "import")
            check("receiving side is the user's own goal", goal["quote"] == GOAL and goal["quote_speaker"] == "user" and goal["type"] == "project")
            check("reason quotes both records", METHOD in link["reason"] and GOAL in link["reason"])
            scoped = await tool(client, "memory_links", node_id=goal["node_id"])
            check("memory_links filters by own item", len(scoped.get("links", [])) == 1)

        # isolation
        foreign = await tool(client, "memory_links", project_id=MOUSE)
        check("memory_links with a foreign project_id is refused", foreign["error_code"] == "PROJECT_NOT_AUTHORIZED")
        for node in ("m1", "g1", "s1"):
            by_node = await tool(client, "memory_links", node_id=node)
            check(f"memory_links for foreign node {node} is NODE_NOT_FOUND", by_node.get("error_code") == "NODE_NOT_FOUND" and "ease-out" not in json.dumps(by_node, ensure_ascii=False))
        for node in ("m1", "s1"):
            blame = await tool(client, "memory_blame", node_id=node)
            check(f"memory_blame on another project's node {node} is rejected", blame["status"] != "OK" and "绝密" not in json.dumps(blame, ensure_ascii=False), str(blame)[:200])
        search = await tool(client, "memory_search", query="缓动")
        check("memory_search stays inside the bound project", search["status"] == "OK" and search["hits"] == [])
        for name in ("memory_index", "memory_log", "memory_diff", "memory_search", "memory_links"):
            args = {"query": "缓动"} if name == "memory_search" else {}
            denied = await tool(client, name, project_id=SECRET, **args)
            check(f"{name} with another project_id is refused", denied["error_code"] == "PROJECT_NOT_AUTHORIZED")
        everything = json.dumps(
            [await tool(client, n) for n in ("memory_index", "memory_log", "memory_diff", "memory_links")],
            ensure_ascii=False,
        )
        check("revoked project's content never appears", SECRET_TEXT not in everything and "秘密项目" not in everything)

        # writes stay blocked
        before = db_counts(db)
        for name, args in (
            ("memory_record_episode", {"content": "不该写入"}),
            ("memory_collect", {}),
            ("memory_dream", {}),
        ):
            result = await client.call_tool(name, args)
            check(f"{name} is denied", result.is_error and result.structured_content["status"] == "REFUSED", str(result.structured_content)[:200])
        check("denied writes changed nothing", db_counts(db) == before)


def db_counts(db: Path) -> tuple[int, int]:
    with closing(connect(str(db))) as conn:
        return (
            conn.execute("SELECT count(*) FROM l2_episodes").fetchone()[0],
            conn.execute("SELECT count(*) FROM memory_snapshots").fetchone()[0],
        )


def binding_refused(db: Path, *projects: str) -> None:
    for project in projects or (SECRET, "no-such-project"):
        run = subprocess.run(
            [sys.executable, "-m", "linkloom.v2.graph.mcp_readonly", "--db", str(db), "--project", project],
            capture_output=True,
            text=True,
            timeout=60,
            env={"PYTHONPATH": str(ROOT / "src"), "PATH": "/usr/bin:/bin"},
            check=False,
        )
        check(f"binding to {project} is refused", run.returncode != 0 and "not available" in run.stderr, run.stderr[-200:])


def run(workdir: Path) -> bool:
    db = workdir / "dreamtapir.db"
    with closing(connect(str(db))) as conn:
        init_db(conn)
        seed(conn)  # legacy projects: the neighbours that must stay invisible
    api = ProductAPI(db, GroundedRunner)
    check("import commits two conversation files", api.handle("POST", "/api/v2/import/commit", {}, conversation_files())[1]["imported_count"] == 2)
    check("fake model organizes them", api.handle("POST", "/api/v2/dream/run", {}, {})[1]["status"] == "succeeded")

    with dashboard(db) as server:
        status, found = server.call("GET", "/api/v2/suggestions?status=pending")
        check("suggestion lists with both quotes", status == 200 and len(found) == 1 and METHOD in found[0]["reason"] and GOAL in found[0]["reason"], str(found)[:300])
        sug = found[0]
        status, done = server.call("POST", f"/api/v2/suggestions/{sug['suggestion_id']}/accept")
        check("accept succeeds", status == 200 and done["status"] == "accepted")
        status, patched = server.call("PATCH", f"/api/v2/projects/{sug['target_id']}", {"next_step": "先发一小批面团"})
        check("next step saved", status == 200 and patched["next_step"] == "先发一小批面团")

    with dashboard(db) as server:  # restarted process, reopened connection
        from_k = server.call("GET", f"/api/v2/links?id={sug['knowledge_id']}")[1]
        from_t = server.call("GET", f"/api/v2/links?id={sug['target_id']}")[1]
        check("link survives restart, visible from both ends", len(from_k) == 1 and from_k == from_t and from_k[0]["method"] == METHOD)
        project = server.call("GET", f"/api/v2/projects/{sug['target_id']}")[1]
        check("project shows the attached method and next step", project["next_step"] == "先发一小批面团" and project["linked_knowledge"][0]["link_method"] == METHOD)
        check("accepted suggestion left the pending list", server.call("GET", "/api/v2/suggestions?status=pending")[1] == [])

    asyncio.run(agent_session(db))
    binding_refused(db)

    # Revoking the workspace while an agent is connected hides everything, and a new binding is refused.
    async def after_revoke() -> None:
        async with Client(mcp_params(db, WORKSPACE)) as client:
            with closing(connect(str(db))) as conn:
                conn.execute("UPDATE projects SET authorized=0 WHERE project_id=?", (WORKSPACE,))
            data = await tool(client, "memory_links")
            check("revoked workspace's content is omitted", data.get("error_code") == "PROJECT_NOT_AUTHORIZED" and METHOD not in json.dumps(data, ensure_ascii=False), str(data)[:200])

    asyncio.run(after_revoke())
    binding_refused(db, WORKSPACE)
    failed = [name for name, ok, _ in results if not ok]
    print(f"\n{'PASS' if not failed else 'FAIL'}: {len(results) - len(failed)}/{len(results)} checks passed")
    for name in failed:
        print(f"  failed: {name}")
    return not failed


def main() -> int:
    start = time.time()
    with tempfile.TemporaryDirectory(prefix="dreamtapir-verify-") as tmp:
        ok = run(Path(tmp))
    print(f"({time.time() - start:.1f}s)")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
