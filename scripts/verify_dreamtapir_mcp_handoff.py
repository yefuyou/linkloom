#!/usr/bin/env python3
"""End-to-end check: confirm a discovery, restart, then hand off to a read-only MCP agent.

Seeds a temporary store (two authorized projects, one revoked), drives the real
dashboard HTTP server in a subprocess, restarts it, then talks to
``python -m linkloom.v2.graph.mcp_readonly`` over stdio. Prints PASS/FAIL per
check and exits nonzero on any failure. Never touches a real note library.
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

from mcp import Client, StdioServerParameters  # noqa: E402

from linkloom.v2.store import connect, init_db  # noqa: E402
from tests.v2.fixtures.dreamtapir_seed import (  # noqa: E402
    GARDEN,
    MOUSE,
    SECRET,
    SECRET_TEXT,
    seed,
)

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
            conn.request(method, path, json.dumps(body or {}) if method == "POST" else None, headers)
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
    """A brand new agent bound to 小鼠职场记 continues the task with 梦境花园's experience."""
    async with Client(mcp_params(db, MOUSE)) as client:
        names = {t.name for t in (await client.list_tools()).tools}
        check("MCP exposes memory_links next to the read tools", "memory_links" in names)
        check("MCP exposes no write tools", not names & set(WRITE_TOOLS), str(names))

        data = await tool(client, "memory_links")
        links = data.get("links", [])
        check("memory_links returns the confirmed link", data["status"] == "OK" and len(links) == 1, str(data)[:300])
        if links:
            link = links[0]
            other = link["counterpart"]
            check("counterpart is 梦境花园 with its original quote", other["project_name"] == "梦境花园" and "ease-out" in other["quote"], str(other)[:300])
            check("counterpart carries session and time", other["quote_session"] == "session-garden-1" and bool(other["quote_time"]))
            check("reason explains the link", "角色动画" in link["reason"])
            check("own side is 小鼠职场记", link["this_side"]["project_name"] == "小鼠职场记")
        scoped = await tool(client, "memory_links", node_id="m1")
        check("memory_links can filter by own node", len(scoped.get("links", [])) == 1)

        # isolation
        foreign = await tool(client, "memory_links", project_id=GARDEN)
        check("memory_links with a foreign project_id is refused", foreign["error_code"] == "PROJECT_NOT_AUTHORIZED")
        for node in ("g1", "s1"):
            by_node = await tool(client, "memory_links", node_id=node)
            check(f"memory_links for foreign node {node} is NODE_NOT_FOUND", by_node.get("error_code") == "NODE_NOT_FOUND" and "ease-out" not in json.dumps(by_node, ensure_ascii=False))
        blame = await tool(client, "memory_blame", node_id="g1")
        check("memory_blame on another project's node is rejected", blame["status"] != "OK" and "ease-out" not in json.dumps(blame, ensure_ascii=False), str(blame)[:200])
        blame = await tool(client, "memory_blame", node_id="s1")
        check("memory_blame on the revoked project's node is rejected", blame["status"] != "OK" and "绝密" not in json.dumps(blame, ensure_ascii=False))
        search = await tool(client, "memory_search", query="ease-out")
        check("memory_search stays inside the bound project", search["status"] == "OK" and search["hits"] == [])
        search = await tool(client, "memory_search", query="缓动")
        check("memory_search finds only own nodes", {h["node_id"] for h in search["hits"]} == {"m1"}, str(search)[:200])
        for name in ("memory_index", "memory_log", "memory_diff", "memory_search"):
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


def binding_refused(db: Path) -> None:
    for project in (SECRET, "no-such-project"):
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
        seed(conn)

    with dashboard(db) as server:
        status, found = server.call("GET", "/api/discoveries")
        pending = found["discoveries"]
        cross = [d for d in pending if d["relation"] == "reuse" and "角色动画" in d["reason"]]
        check("discovery lists the cross-project suggestion", status == 200 and len(cross) == 1, str(pending)[:300])
        other = [d for d in pending if d["link_id"] != cross[0]["link_id"]]
        status, done = server.call("POST", f"/api/discoveries/{cross[0]['link_id']}/confirm")
        check("confirm succeeds", status == 200 and done["discovery"]["status"] == "confirmed")
        if other:
            status, _ = server.call("POST", f"/api/discoveries/{other[0]['link_id']}/ignore")
            check("ignore succeeds", status == 200)

    with dashboard(db) as server:  # restarted process, reopened connection
        link_id = cross[0]["link_id"]
        links = server.call("GET", f"/api/links?project={MOUSE}")[1]["links"]
        check("confirmed link survives restart, from both projects", [x["link_id"] for x in links] == [link_id] and len(server.call("GET", f"/api/links?project={GARDEN}")[1]["links"]) == 1)
        edges = server.call("GET", "/api/graph")[1]["edges"]
        check("link is a solid confirmed edge", any(e.get("link_id") == link_id and e["kind"] == "confirmed" for e in edges))
        still = [d["link_id"] for d in server.call("GET", "/api/discoveries")[1]["discoveries"]]
        check("confirmed link left the pending list", link_id not in still)
        if other:
            check("ignored suggestion never returns after restart", other[0]["link_id"] not in still)

    asyncio.run(agent_session(db))
    binding_refused(db)

    # Revoking the counterpart hides its content from the handoff.
    with closing(connect(str(db))) as conn:
        conn.execute("UPDATE projects SET authorized=0 WHERE project_id=?", (GARDEN,))

    async def after_revoke() -> None:
        async with Client(mcp_params(db, MOUSE)) as client:
            data = await tool(client, "memory_links")
            check("revoked counterpart's content is omitted", data["links"] == [] and "ease-out" not in json.dumps(data, ensure_ascii=False))

    asyncio.run(after_revoke())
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
