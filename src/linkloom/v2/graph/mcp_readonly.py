"""Default read-only #172 MCP server plus one read-only tool, ``memory_links``.

``memory_links`` returns the user-confirmed links that touch the bound project,
with the counterpart's quote, project, session, time and reason. The counterpart
is returned only while its project is still active and authorized; otherwise
the whole link is left out. The server reuses #172's project binding, so a
``project_id`` argument that differs from the bound project is refused there.
Write tools stay denied because no ``allow_*`` flag is ever passed on.
"""

import argparse
import sqlite3
from contextlib import closing
from pathlib import Path

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from .. import retrieval
from ..mcp.server import NOTICE, _guard, build_v2_server
from ..mcp.tools import Memory
from ..retrieval.temporal import _snapshot
from . import queries
from . import store as dt

TOOL = "memory_links"
MAX_LIMIT = 50


class LinkReader(Memory):
    """Same binding and per-call authorization check as the #172 tools."""

    def memory_links(
        self,
        node_id: str | None = None,
        limit: int = 20,
        project_id: str | None = None,
    ) -> dict:
        """List confirmed links from this project to other projects' memories."""
        if limit < 0:
            raise ValueError
        with self.connection() as db:
            if node_id is not None and not _owns(db, self.project, node_id):
                # Foreign and missing ids look the same, so this is no existence oracle.
                raise retrieval.NodeNotFoundError(
                    "node_not_found", project_id=self.project
                )
            found = []
            for link in queries.confirmed_links(db, self.project):
                mine, other = queries.counterpart_for(link, self.project)
                if node_id is not None and mine["gid"] != dt.gid(self.project, node_id):
                    continue
                found.append(
                    {
                        "link_id": link["link_id"],
                        "relation": link["relation"],
                        "reason": link["reason"],
                        "method": link["method_text"],
                        "confirmed_at": link["decided_at"],
                        "this_side": _public(mine),
                        "counterpart": _public(other),
                        "counterpart_changed": link["changed"],
                    }
                )
            return {"links": found[: min(limit, MAX_LIMIT)], "total": len(found)}


def _owns(db: sqlite3.Connection, project: str, node_id: str) -> bool:
    if node_id == dt.project_ref(project):
        return True
    return (
        db.execute(
            """SELECT 1 FROM l1_nodes n JOIN project_watermarks w
                 ON w.project_id=n.project_id AND w.head_snapshot_id=n.snapshot_id
               WHERE n.project_id=? AND n.node_id=?""",
            (project, node_id),
        ).fetchone()
        is not None
    )


def _public(side: dict) -> dict:
    keys = [
        "project_id",
        "project_name",
        "type",
        "text",
        "quote",
        "quote_is_original",
        "quote_session",
        "quote_source",
        "quote_source_path",
        "quote_speaker",
        "quote_time",
        "node_id",
    ]
    return {k: side.get(k) for k in keys}


def build_readonly_server(db_path: str | Path, project_id: str) -> MCPServer:
    """Real #172 server in its default read-only mode, plus ``memory_links``.

    Raises:
        FileNotFoundError: the database does not exist.
        PermissionError: the project is unknown, purged or unauthorized.
    """
    server = build_v2_server(db_path, project_id)
    path = Path(db_path).expanduser().resolve()
    reader = LinkReader(path, project_id)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        try:
            _snapshot(db, project_id, None)
        except retrieval.ProjectAccessError:
            raise PermissionError("project is not available to agents") from None
    server.add_tool(
        _guard(reader, reader.memory_links, False),
        name=TOOL,
        description=f"{reader.memory_links.__doc__} {NOTICE}",
        annotations=ToolAnnotations(read_only_hint=True),
        structured_output=False,
    )
    server.names = server.names | {TOOL}
    return server


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--db", required=True)
    parser.add_argument("--project", required=True)
    args = parser.parse_args(argv)
    try:
        server = build_readonly_server(args.db, args.project)
    except (OSError, ValueError, PermissionError) as exc:
        parser.error(str(exc))
    server.run(transport="stdio")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
