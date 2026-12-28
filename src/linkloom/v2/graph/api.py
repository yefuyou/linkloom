"""Dashboard routes for DreamTapir. Handlers share the ``DashboardAPI`` signature.

Each handler is ``handler(conn, query, body, **path_params) -> dict`` and may
raise LookupError (404), PermissionError (403) or ValueError (400).
"""

import shutil
import sqlite3
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from . import importer, queries, sample, suggest
from . import store as dt

Query = Mapping[str, str]
Body = Mapping[str, Any]


def _prepare(conn: sqlite3.Connection) -> None:
    """Materialize pending suggestions for the current memory (idempotent)."""
    suggest.refresh(conn)


def _graph(conn, query, body) -> dict[str, Any]:
    _prepare(conn)
    return queries.build_graph(
        conn,
        focus=query.get("focus") or None,
        link_id=query.get("link") or None,
        project_id=query.get("project") or None,
    )


def _graph_search(conn, query, body) -> dict[str, Any]:
    q = (query.get("q") or "").strip()
    return {"query": q, "nodes": queries.search_nodes(conn, q)}


def _node(conn, query, body, pid, nid) -> dict[str, Any]:
    _prepare(conn)
    return queries.node_detail(conn, pid, nid)


def _discoveries(conn, query, body) -> dict[str, Any]:
    _prepare(conn)
    project = query.get("project") or None
    if project:
        queries.require_project(conn, project)
    return {"discoveries": queries.pending_links(conn, project)}


def _visible_link(conn: sqlite3.Connection, link_id: str) -> dict[str, Any]:
    projects, items = queries.load_items(conn)
    row = dt.get_link(conn, link_id) if dt.tables_exist(conn) else None
    link = queries.link_json(row, queries.item_index(items), projects) if row else None
    if link is None:
        raise LookupError("未找到这条发现")
    return link


def _discovery(conn, query, body, link_id) -> dict[str, Any]:
    _prepare(conn)
    link = _visible_link(conn, link_id)
    graph = queries.build_graph(conn, link_id=link_id)
    return {"discovery": link, "graph": graph}


def _decide(conn, body, link_id, status) -> dict[str, Any]:
    _prepare(conn)
    link = _visible_link(conn, link_id)
    if link["status"] == "suggested" and link["changed"]:
        raise LookupError("这条发现涉及的记忆已经变化")
    dt.decide(conn, link_id, status, body.get("note"))
    decided = _visible_link(conn, link_id)
    return {
        "discovery": decided,
        "target_project_id": target_project(decided),
        "counts": queries.build_graph(conn)["counts"],
    }


def target_project(link: dict[str, Any]) -> str:
    """Where 「接受」 lands: the project that receives the method, else the second one."""
    return link.get("target_project_id") or link["b"]["project_id"]


def _confirm(conn, query, body, link_id) -> dict[str, Any]:
    return _decide(conn, body, link_id, "confirmed")


def _ignore(conn, query, body, link_id) -> dict[str, Any]:
    return _decide(conn, body, link_id, "ignored")


def _library(conn, query, body) -> dict[str, Any]:
    try:
        limit = int(query.get("limit") or queries.LIBRARY_LIMIT)
    except ValueError:
        raise ValueError("limit 必须是整数") from None
    return queries.library(
        conn,
        type_=query.get("type") or None,
        project_id=query.get("project") or None,
        q=query.get("q"),
        limit=limit,
    )


def _projects_overview(conn, query, body) -> dict[str, Any]:
    _prepare(conn)
    return queries.projects_overview(conn)


def _next_steps(conn, query, body, pid) -> dict[str, Any]:
    queries.require_project(conn, pid, writable=True)
    if "next_steps" not in body:
        raise ValueError("缺少 next_steps")
    updated = dt.set_next_steps(conn, pid, body["next_steps"])
    steps, _ = dt.get_next_steps(conn, pid)
    return {"project_id": pid, "next_steps": steps, "updated_at": updated}


def _review(conn, query, body) -> dict[str, Any]:
    _prepare(conn)
    return queries.review(conn)


def _links(conn, query, body) -> dict[str, Any]:
    """Confirmed links touching one project, or all visible ones without ``project``."""
    project = query.get("project") or ""
    if project:
        return queries.links_for_project(conn, project)
    return {"project_id": None, "links": queries.confirmed_links(conn)}


def _db_file(conn: sqlite3.Connection) -> str:
    return conn.execute("PRAGMA database_list").fetchone()[2]


def _status(conn, query, body) -> dict[str, Any]:
    """What the first screen needs: which space this is and whether it holds anything."""
    path = _db_file(conn)
    in_sample = sample.is_sample_db(path)
    projects = {**queries.visible_projects(conn), **queries.unclassified_projects(conn)}
    pending = queries.pending_records(conn)
    owners = [p for p in projects if not queries.is_virtual(p)]
    if any(queries.is_virtual(p) for p in projects):
        owners.append(queries.UNCLASSIFIED_PROJECT_ID)
    records = (
        conn.execute(
            f"SELECT count(*) FROM l2_episodes WHERE project_id IN ({','.join('?' for _ in owners)})",
            owners,
        ).fetchone()[0]
        if owners
        else 0
    )
    return {
        "mode": sample.MODE_SAMPLE if in_sample else sample.MODE_PERSONAL,
        "empty": not projects,
        "projects": len(projects),
        "records": records,
        "pending": pending["total"],
        "sample_exists": True if in_sample else Path(sample.sample_db_path(path)).exists(),
        "model_available": model_available(),
    }


def model_available() -> bool:
    """True when a local model command that can organize memories is on PATH."""
    return any(shutil.which(name) for name in ("claude", "codex"))


def _pending(conn, query, body) -> dict[str, Any]:
    return queries.pending_records(conn) | {"model_available": model_available()}


def _records_search(conn, query, body) -> dict[str, Any]:
    q = (query.get("q") or "").strip()
    return {"query": q, "records": queries.search_records(conn, q)}


def _import(conn, query, body) -> dict[str, Any]:
    try:
        return importer.import_upload(_db_file(conn), body)
    except importer.ImportRejected as exc:
        raise ValueError(str(exc)) from None


def _import_guide(conn, query, body) -> dict[str, Any]:
    return {"locations": list(importer.LOCATIONS)}


def _sample_load(conn, query, body) -> dict[str, Any]:
    path = _db_file(conn)
    if not sample.is_sample_db(path):
        raise PermissionError("示例只能载入「示例模式」，不会写入你的个人记忆")
    return sample.load_sample(path)


def _project_view(conn, query, body, pid) -> dict[str, Any]:
    _prepare(conn)
    return queries.project_view(conn, pid)


ROUTES: tuple[tuple[str, str, Callable[..., dict[str, Any]]], ...] = (
    ("GET", "/api/graph", _graph),
    ("GET", "/api/graph/search", _graph_search),
    ("GET", "/api/graph/nodes/{pid}/{nid}", _node),
    ("GET", "/api/discoveries", _discoveries),
    ("GET", "/api/discoveries/{link_id}", _discovery),
    ("POST", "/api/discoveries/{link_id}/confirm", _confirm),
    ("POST", "/api/discoveries/{link_id}/ignore", _ignore),
    ("GET", "/api/library", _library),
    ("GET", "/api/projects-overview", _projects_overview),
    ("POST", "/api/projects/{pid}/next-steps", _next_steps),
    ("GET", "/api/review", _review),
    ("GET", "/api/links", _links),
    ("GET", "/api/status", _status),
    ("GET", "/api/pending", _pending),
    ("GET", "/api/records/search", _records_search),
    ("GET", "/api/import/guide", _import_guide),
    ("POST", "/api/import", _import),
    ("POST", "/api/sample/load", _sample_load),
    ("GET", "/api/project-view/{pid}", _project_view),
)
