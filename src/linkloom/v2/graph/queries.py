"""Read-only views over real HEAD snapshots plus ``dt_*`` link decisions.

Every function here only reads, so it also works on a read-only SQLite
connection (the MCP handoff relies on that). Only active, authorized projects
are visible; links touching any other project are dropped.
"""

import hashlib
import json
import sqlite3
from collections import Counter, defaultdict
from datetime import UTC, datetime
from typing import Any

from ..schema import UNCLASSIFIED_PROJECT_ID
from . import store as dt
from .classify import OBJECT_TYPES, TYPE_LABELS, object_type
from .text import is_intent_only, key_sentence, method_sentence, window

QUOTE_CHARS = 500
LABEL_CHARS = 36
DETAIL_QUOTE_CHARS = 2000
LIBRARY_LIMIT = 200
SEARCH_LIMIT = 50


# -- helpers -------------------------------------------------------------------------


def short(text: str | None, limit: int = LABEL_CHARS) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.removesuffix("Z"))
    except ValueError:
        return None
    return parsed.astimezone(UTC) if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def sort_time(value: str | None) -> float:
    parsed = parse_time(value)
    return parsed.timestamp() if parsed else float("-inf")


# -- items ---------------------------------------------------------------------------

RAW_LIMIT_PER_PROJECT = 500
MIN_RAW_CHARS = 6
VIRTUAL_PREFIX = "unclassified:"
SPEAKERS = {"user": "你", "assistant": "助手", "tool": "工具"}
SPECIAL_KEYS = {
    "raw": False,
    "readonly": False,
    "method": None,
    "intent_only": False,
    "quote_actor": None,
    "quote_speaker": None,
    "quote_source_path": None,
}


def speaker(actor: str | None) -> str:
    """Plain-language name of who said something (from ``l2_episodes.actor``)."""
    return SPEAKERS.get(actor or "", "未知")


def is_virtual(project_id: str) -> bool:
    return project_id.startswith(VIRTUAL_PREFIX)


def virtual_id(session_id: str) -> str:
    return VIRTUAL_PREFIX + hashlib.sha256(session_id.encode()).hexdigest()[:10]


def unclassified_projects(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    """Read-only pseudo projects: quarantined records grouped by conversation."""
    out: dict[str, dict[str, Any]] = {}
    rows = conn.execute(
        """SELECT session_id, min(coalesce(occurred_at, recorded_at)) first_at, count(*) n,
                  (SELECT content FROM l2_episodes f WHERE f.project_id=e.project_id
                     AND f.session_id=e.session_id AND f.actor<>'tool' ORDER BY ingest_seq LIMIT 1) head
           FROM l2_episodes e WHERE project_id=? GROUP BY session_id ORDER BY first_at, session_id""",
        (UNCLASSIFIED_PROJECT_ID,),
    ).fetchall()
    for row in rows:
        vid = virtual_id(row["session_id"])
        gist = short(row["head"], 14) or "对话"
        out[vid] = {
            "project_id": vid,
            "name": f"未归类：{gist}",
            "created_at": row["first_at"],
            "session_id": row["session_id"],
            "status": "active",
            "authorized": 1,
            "readonly": True,
        }
    return out


def visible_projects(conn: sqlite3.Connection) -> dict[str, sqlite3.Row]:
    """Active, authorized, non-quarantine projects keyed by id."""
    rows = conn.execute(
        "SELECT * FROM projects WHERE status='active' AND authorized=1 AND project_id<>?",
        (UNCLASSIFIED_PROJECT_ID,),
    )
    return {row["project_id"]: row for row in rows}


def require_project(
    conn: sqlite3.Connection, project_id: str, *, writable: bool = False
) -> Any:
    """Same 404/403 semantics as the existing dashboard routes."""
    if is_virtual(project_id):
        found = unclassified_projects(conn).get(project_id)
        if found is None:
            raise LookupError("项目不存在")
        if writable:
            raise PermissionError("这些记录还没有归入任何项目，只能查看")
        return found
    row = conn.execute(
        "SELECT * FROM projects WHERE project_id=?", (project_id,)
    ).fetchone()
    if (
        row is None
        or row["status"] != "active"
        or project_id == UNCLASSIFIED_PROJECT_ID
    ):
        raise LookupError("项目不存在")
    if not row["authorized"]:
        raise PermissionError("该项目已撤销采集授权，请先在「高级管理」中重新授权")
    return row


def _hub(project: Any) -> dict[str, Any]:
    ref = dt.project_ref(project["project_id"])
    return {
        "gid": dt.gid(project["project_id"], ref),
        "project_id": project["project_id"],
        "ref": ref,
        "node_id": None,
        "project_name": project["name"] or project["project_id"],
        "type": "project",
        "type_label": TYPE_LABELS["project"],
        "is_hub": True,
        "kind": "project",
        "subject": "",
        "text": project["name"] or project["project_id"],
        "label": short(project["name"] or project["project_id"]),
        "recorded_at": project["created_at"],
        "valid_from": None,
        "valid_to": None,
        "time": project["created_at"],
        "sessions": [],
        "quote": None,
        "quote_time": None,
        "quote_session": None,
        "quote_source": None,
        "quote_is_original": False,
        "evidence_count": 0,
        **SPECIAL_KEYS,
        "readonly": is_virtual(project["project_id"]),
    }


def _raw_item(project_id: str, name: str, row: sqlite3.Row, readonly: bool) -> dict[str, Any]:
    """A not-yet-organized original record, shown as it was said."""
    content = row["content"]
    gist = key_sentence(content)
    method = method_sentence(content)
    intent = is_intent_only(content)
    kind_type = "inspiration" if intent else "knowledge"
    when = row["occurred_at"] or row["recorded_at"]
    ref = f"ep:{row['episode_id']}"
    return {
        "gid": dt.gid(project_id, ref),
        "project_id": project_id,
        "ref": ref,
        "node_id": None,
        "project_name": name,
        "type": kind_type,
        "type_label": TYPE_LABELS[kind_type],
        "is_hub": False,
        "kind": "idea" if intent else "fact",
        "subject": "",
        "text": gist,
        "label": short(gist),
        "recorded_at": row["recorded_at"],
        "valid_from": None,
        "valid_to": None,
        "time": when,
        "sessions": [
            {"session_id": row["session_id"], "source": row["source"], "time": when}
        ],
        "quote": window(content, method or gist, QUOTE_CHARS),
        "quote_time": when,
        "quote_session": row["session_id"],
        "quote_source": row["source"],
        "quote_source_path": row["source_path"],
        "quote_actor": row["actor"],
        "quote_speaker": speaker(row["actor"]),
        "quote_is_original": True,
        "evidence_count": 1,
        "raw": True,
        "readonly": readonly,
        "method": method,
        "intent_only": intent,
    }


def pending_filter(alias: str = "e") -> str:
    """SQL: episodes the current memory has not organized (needs the watermark join)."""
    return f"""{alias}.actor<>'tool' AND length(trim({alias}.content))>={MIN_RAW_CHARS}
        AND {alias}.ingest_seq>coalesce(w.consumed_ingest_seq,0)
        AND NOT EXISTS (SELECT 1 FROM l1_provenance pr
              WHERE pr.project_id={alias}.project_id AND pr.episode_id={alias}.episode_id
                AND pr.snapshot_id=w.head_snapshot_id)"""


def raw_items(
    conn: sqlite3.Connection, project_id: str, name: str
) -> list[dict[str, Any]]:
    rows = conn.execute(
        f"""SELECT e.* FROM l2_episodes e JOIN project_watermarks w ON w.project_id=e.project_id
            WHERE e.project_id=? AND {pending_filter()} ORDER BY e.ingest_seq DESC LIMIT ?""",
        (project_id, RAW_LIMIT_PER_PROJECT),
    ).fetchall()
    return [_raw_item(project_id, name, row, False) for row in reversed(rows)]


def virtual_raw_items(
    conn: sqlite3.Connection, vid: str, project: dict[str, Any]
) -> list[dict[str, Any]]:
    rows = conn.execute(
        """SELECT * FROM l2_episodes WHERE project_id=? AND session_id=? AND actor<>'tool'
           AND length(trim(content))>=? ORDER BY ingest_seq LIMIT ?""",
        (UNCLASSIFIED_PROJECT_ID, project["session_id"], MIN_RAW_CHARS, RAW_LIMIT_PER_PROJECT),
    ).fetchall()
    return [_raw_item(vid, project["name"], row, True) for row in rows]


def load_items(
    conn: sqlite3.Connection, project_ids: set[str] | None = None
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Visible projects and their items.

    One hub per project, the current HEAD nodes, and the original records the
    memory has not organized yet (so imported chats show up before Dreaming).
    """
    projects: dict[str, Any] = {**visible_projects(conn), **unclassified_projects(conn)}
    if project_ids is not None:
        projects = {k: v for k, v in projects.items() if k in project_ids}
    items: list[dict[str, Any]] = []
    for pid, project in projects.items():
        items.append(_hub(project))
        name = project["name"] or pid
        if is_virtual(pid):
            items.extend(virtual_raw_items(conn, pid, project))
            continue
        items.extend(raw_items(conn, pid, name))
        nodes = conn.execute(
            """SELECT n.* FROM l1_nodes n JOIN project_watermarks w
                 ON w.project_id=n.project_id AND w.head_snapshot_id=n.snapshot_id
               WHERE n.project_id=? AND n.status='active' AND n.superseded_by IS NULL""",
            (pid,),
        ).fetchall()
        if not nodes:
            continue
        evidence: dict[str, list[sqlite3.Row]] = defaultdict(list)
        for row in conn.execute(
            """SELECT pr.node_id, e.episode_id, e.session_id, e.source, e.source_path, e.actor,
                      e.content, e.occurred_at, e.recorded_at, e.ingest_seq
               FROM l1_provenance pr JOIN project_watermarks w
                 ON w.project_id=pr.project_id AND w.head_snapshot_id=pr.snapshot_id
               JOIN l2_episodes e ON e.project_id=pr.project_id AND e.episode_id=pr.episode_id
               WHERE pr.project_id=? ORDER BY e.ingest_seq""",
            (pid,),
        ):
            evidence[row["node_id"]].append(row)
        for node in nodes:
            eps = evidence.get(node["node_id"], [])
            # Prefer something the user said; fall back to the earliest evidence.
            chosen = next(
                (e for e in eps if e["actor"] == "user"), eps[0] if eps else None
            )
            seen: set[str] = set()
            sessions = []
            for e in eps:
                if e["session_id"] not in seen:
                    seen.add(e["session_id"])
                    sessions.append(
                        {
                            "session_id": e["session_id"],
                            "source": e["source"],
                            "time": e["occurred_at"] or e["recorded_at"],
                        }
                    )
            kind_type = object_type(node["kind"], node["epistemic_status"])
            evidence_text = chosen["content"] if chosen else node["text"]
            method = method_sentence(evidence_text) or method_sentence(node["text"])
            items.append(
                {
                    "gid": dt.gid(pid, node["node_id"]),
                    "project_id": pid,
                    "ref": node["node_id"],
                    "node_id": node["node_id"],
                    "project_name": name,
                    "type": kind_type,
                    "type_label": TYPE_LABELS[kind_type],
                    "is_hub": False,
                    "kind": node["kind"],
                    "subject": node["subject"],
                    "text": node["text"],
                    "label": short(node["text"]),
                    "recorded_at": node["recorded_at"],
                    "valid_from": node["valid_from"],
                    "valid_to": node["valid_to"],
                    "time": node["valid_from"] or node["recorded_at"],
                    "sessions": sessions,
                    "quote": window(chosen["content"], method or "", QUOTE_CHARS)
                    if chosen
                    else node["text"],
                    "quote_time": (chosen["occurred_at"] or chosen["recorded_at"])
                    if chosen
                    else node["recorded_at"],
                    "quote_session": chosen["session_id"] if chosen else None,
                    "quote_source": chosen["source"] if chosen else None,
                    "quote_source_path": chosen["source_path"] if chosen else None,
                    "quote_actor": chosen["actor"] if chosen else None,
                    "quote_speaker": speaker(chosen["actor"]) if chosen else None,
                    "quote_is_original": chosen is not None,
                    "evidence_count": len(eps),
                    "raw": False,
                    "readonly": False,
                    "method": method if kind_type != "inspiration" else None,
                    "intent_only": kind_type == "inspiration"
                    and method_sentence(evidence_text) is None,
                }
            )
    return projects, items


def side(item: dict[str, Any]) -> dict[str, Any]:
    """Compact, self-contained description of one end of a link."""
    keys = [
        "gid",
        "project_id",
        "project_name",
        "type",
        "type_label",
        "is_hub",
        "text",
        "quote",
        "quote_time",
        "quote_session",
        "quote_source",
        "quote_source_path",
        "quote_actor",
        "quote_speaker",
        "quote_is_original",
        "time",
        "method",
        "raw",
    ]
    return {k: item[k] for k in keys} | {"node_id": item["node_id"]}


def item_index(items: list[dict[str, Any]]) -> dict[tuple[str, str], dict[str, Any]]:
    return {(i["project_id"], i["ref"]): i for i in items}


def link_json(
    row: sqlite3.Row, index: dict[tuple[str, str], dict[str, Any]], projects: dict
) -> dict[str, Any] | None:
    """Resolve a stored link against live data; None if a project is not visible."""
    a_key, b_key = (
        (row["a_project_id"], row["a_ref"]),
        (row["b_project_id"], row["b_ref"]),
    )
    if a_key[0] not in projects or b_key[0] not in projects:
        return None
    try:
        saved = json.loads(row["evidence"] or "{}")
    except ValueError:
        saved = {}
    sides, changed = [], False
    for key, name in ((a_key, "a"), (b_key, "b")):
        live = index.get(key)
        if live is not None:
            sides.append(side(live))
        else:
            changed = True
            old = dict(saved.get(name) or {})
            old.setdefault("project_id", key[0])
            old.setdefault("project_name", projects[key[0]]["name"] or key[0])
            old.setdefault("gid", dt.gid(*key))
            sides.append(old)
    return {
        "link_id": row["link_id"],
        "status": row["status"],
        "relation": row["relation"],
        "reason": row["reason"],
        "score": row["score"],
        "origin": row["origin"],
        "created_at": row["created_at"],
        "decided_at": row["decided_at"],
        "note": row["note"],
        "cross_project": a_key[0] != b_key[0],
        "changed": changed,
        "a": sides[0],
        "b": sides[1],
        "terms": saved.get("terms", []),
        "method_gid": saved.get("method_gid"),
        "method_text": saved.get("method_text"),
        "target_project_id": saved.get("target_project_id"),
    }


def resolve_links(
    conn: sqlite3.Connection,
    status: str | None,
    projects: dict,
    items: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    index = item_index(items)
    out = []
    for row in dt.all_links(conn, status):
        link = link_json(row, index, projects)
        if link is not None:
            out.append(link)
    return out


def confirmed_links(
    conn: sqlite3.Connection, project_id: str | None = None
) -> list[dict[str, Any]]:
    projects, items = load_items(conn)
    links = resolve_links(conn, "confirmed", projects, items)
    if project_id:
        links = [
            link
            for link in links
            if project_id in (link["a"]["project_id"], link["b"]["project_id"])
        ]
    links.sort(key=lambda link: sort_time(link["decided_at"]), reverse=True)
    return links


def pending_links(
    conn: sqlite3.Connection, project_id: str | None = None
) -> list[dict[str, Any]]:
    """Pending suggestions whose both ends still exist in the current memory."""
    projects, items = load_items(conn)
    links = [
        link
        for link in resolve_links(conn, "suggested", projects, items)
        if not link["changed"]
    ]
    if project_id:
        links = [
            link
            for link in links
            if project_id in (link["a"]["project_id"], link["b"]["project_id"])
        ]
    links.sort(
        key=lambda link: (not link["cross_project"], -link["score"], link["link_id"])
    )
    return links


def counterpart_for(link: dict[str, Any], project_id: str) -> tuple[dict, dict]:
    """(own side, other side) of a link relative to one project."""
    if link["a"]["project_id"] == project_id:
        return link["a"], link["b"]
    return link["b"], link["a"]


# -- graph ---------------------------------------------------------------------------


def _node_json(item: dict[str, Any], degree: int) -> dict[str, Any]:
    keys = [
        "gid",
        "project_id",
        "project_name",
        "node_id",
        "type",
        "type_label",
        "is_hub",
        "kind",
        "subject",
        "text",
        "label",
        "time",
        "recorded_at",
        "raw",
        "readonly",
    ]
    return {k: item[k] for k in keys} | {
        "id": item["gid"],
        "confirmed_links": degree,
        "has_method": bool(item["method"]),
    }


def build_graph(
    conn: sqlite3.Connection,
    *,
    focus: str | None = None,
    link_id: str | None = None,
    project_id: str | None = None,
) -> dict[str, Any]:
    projects, items = load_items(conn)
    by_gid = {i["gid"]: i for i in items}
    edges: list[dict[str, Any]] = []
    for item in items:
        if not item["is_hub"]:
            hub = dt.gid(item["project_id"], dt.project_ref(item["project_id"]))
            edges.append(
                {
                    "id": f"m:{item['gid']}",
                    "source": hub,
                    "target": item["gid"],
                    "kind": "member",
                }
            )
    for pid in projects:
        for row in conn.execute(
            """SELECT e.* FROM l1_edges e JOIN project_watermarks w
                 ON w.project_id=e.project_id AND w.head_snapshot_id=e.snapshot_id
               WHERE e.project_id=?""",
            (pid,),
        ):
            src, dst = dt.gid(pid, row["src_node_id"]), dt.gid(pid, row["dst_node_id"])
            if src in by_gid and dst in by_gid:
                edges.append(
                    {
                        "id": f"e:{pid}:{row['edge_id']}",
                        "source": src,
                        "target": dst,
                        "kind": "evolution",
                        "relation": row["relation"],
                    }
                )
    links = resolve_links(conn, None, projects, items)
    degree: Counter[str] = Counter()
    for link in links:
        if link["status"] == "ignored" or (
            link["status"] == "suggested" and link["changed"]
        ):
            continue
        if link["status"] == "confirmed":
            degree[link["a"]["gid"]] += 1
            degree[link["b"]["gid"]] += 1
        if link["a"]["gid"] in by_gid and link["b"]["gid"] in by_gid:
            edges.append(
                {
                    "id": f"l:{link['link_id']}",
                    "source": link["a"]["gid"],
                    "target": link["b"]["gid"],
                    "kind": "confirmed"
                    if link["status"] == "confirmed"
                    else "suggested",
                    "link_id": link["link_id"],
                    "relation": link["relation"],
                    "reason": link["reason"],
                }
            )
    keep: set[str] | None = None
    if link_id:
        link = next((x for x in links if x["link_id"] == link_id), None)
        if link is None:
            raise LookupError("未找到这条发现")
        seeds = {link["a"]["gid"], link["b"]["gid"]}
    elif focus:
        if focus not in by_gid:
            raise LookupError("节点不存在")
        seeds = {focus}
    else:
        seeds = set()
    if seeds:
        keep = set(seeds)
        for edge in edges:
            if edge["kind"] != "member" and (
                edge["source"] in seeds or edge["target"] in seeds
            ):
                keep.update((edge["source"], edge["target"]))
        keep.update(
            dt.gid(by_gid[g]["project_id"], dt.project_ref(by_gid[g]["project_id"]))
            for g in list(keep)
            if g in by_gid
        )
    if project_id:
        require_project(conn, project_id)
        scope = {g for g, i in by_gid.items() if i["project_id"] == project_id}
        keep = scope if keep is None else keep & scope
    if keep is not None:
        edges = [e for e in edges if e["source"] in keep and e["target"] in keep]
        items = [i for i in items if i["gid"] in keep]
    counts = counts_for(conn, projects, [i for i in by_gid.values()], links)
    return {
        "nodes": [_node_json(i, degree[i["gid"]]) for i in items],
        "edges": edges,
        "counts": counts,
        "focus": sorted(seeds),
    }


def counts_for(
    conn: sqlite3.Connection,
    projects: dict,
    items: list[dict[str, Any]],
    links: list[dict[str, Any]],
) -> dict[str, int]:
    by_type = Counter(i["type"] for i in items if not i["is_hub"])
    status = Counter(
        link["status"]
        for link in links
        if not (link["status"] == "suggested" and link["changed"])
    )
    return {
        "knowledge": by_type["knowledge"],
        "inspiration": by_type["inspiration"],
        "project": by_type["project"],
        "projects": len(projects),
        "unorganized": sum(1 for i in items if i["raw"]),
        "confirmed": status["confirmed"],
        "suggested": status["suggested"],
        "ignored": status["ignored"],
    }


def matches(item: dict[str, Any], needle: str) -> bool:
    haystack = " ".join(
        str(item.get(k) or "") for k in ("text", "subject", "project_name", "quote")
    ).casefold()
    return needle.casefold() in haystack


def search_nodes(conn: sqlite3.Connection, query: str) -> list[dict[str, Any]]:
    query = (query or "").strip()
    if not query:
        raise ValueError("缺少搜索词 q")
    _, items = load_items(conn)
    hits = [i for i in items if matches(i, query)]
    hits.sort(key=lambda i: (i["is_hub"], -sort_time(i["time"]), i["gid"]))
    return [_node_json(i, 0) for i in hits[:SEARCH_LIMIT]]


# -- library, node detail ----------------------------------------------------------------


def _link_counts(links: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    per: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for link in links:
        if link["status"] != "confirmed":
            continue
        for mine, other in ((link["a"], link["b"]), (link["b"], link["a"])):
            per[mine["gid"]].append(
                {
                    "link_id": link["link_id"],
                    "reason": link["reason"],
                    "cross_project": link["cross_project"],
                    "counterpart": {
                        "gid": other["gid"],
                        "project_name": other["project_name"],
                        "type": other.get("type"),
                        "type_label": other.get("type_label"),
                        "text": short(other.get("text"), 80),
                    },
                }
            )
    return per


def library(
    conn: sqlite3.Connection,
    *,
    type_: str | None,
    project_id: str | None,
    q: str | None,
    limit: int = LIBRARY_LIMIT,
) -> dict[str, Any]:
    if type_ and type_ not in OBJECT_TYPES:
        raise ValueError(f"type 必须是 {', '.join(OBJECT_TYPES)} 之一")
    if project_id:
        require_project(conn, project_id)
    projects, items = load_items(conn)
    links = resolve_links(conn, "confirmed", projects, items)
    per = _link_counts(links)
    needle = (q or "").strip()
    rows = [
        i
        for i in items
        if not i["is_hub"]
        and (not type_ or i["type"] == type_)
        and (not project_id or i["project_id"] == project_id)
        and (not needle or matches(i, needle))
    ]
    rows.sort(key=lambda i: (-sort_time(i["time"]), i["gid"]))
    total = len(rows)
    out = []
    for item in rows[: max(1, min(limit, LIBRARY_LIMIT))]:
        mine = per.get(item["gid"], [])
        out.append(
            {
                k: item[k]
                for k in (
                    "gid",
                    "project_id",
                    "project_name",
                    "node_id",
                    "type",
                    "type_label",
                    "subject",
                    "text",
                    "time",
                    "quote",
                    "quote_is_original",
                    "quote_speaker",
                    "quote_source",
                    "quote_session",
                    "raw",
                    "method",
                )
            }
            | {"confirmed_links": len(mine), "links": mine[:5]}
        )
    return {"items": out, "total": total}


def node_detail(conn: sqlite3.Connection, project_id: str, ref: str) -> dict[str, Any]:
    require_project(conn, project_id)
    _, items = load_items(conn, {project_id})
    item = next((i for i in items if i["ref"] == ref), None)
    if item is None:
        raise LookupError("记忆不存在")
    quotes = []
    if item["raw"]:
        quotes.append(
            {
                "session_id": item["quote_session"],
                "source": item["quote_source"],
                "source_path": item["quote_source_path"],
                "actor": item["quote_actor"],
                "speaker": item["quote_speaker"],
                "time": item["quote_time"],
                "content": raw_content(conn, project_id, item["ref"]),
            }
        )
    elif not item["is_hub"]:
        for row in conn.execute(
            """SELECT e.episode_id, e.session_id, e.source, e.source_path, e.actor, e.content,
                      e.occurred_at, e.recorded_at
               FROM l1_provenance pr JOIN project_watermarks w
                 ON w.project_id=pr.project_id AND w.head_snapshot_id=pr.snapshot_id
               JOIN l2_episodes e ON e.project_id=pr.project_id AND e.episode_id=pr.episode_id
               WHERE pr.project_id=? AND pr.node_id=? ORDER BY e.ingest_seq""",
            (project_id, ref),
        ):
            quotes.append(
                {
                    "session_id": row["session_id"],
                    "source": row["source"],
                    "source_path": row["source_path"],
                    "actor": row["actor"],
                    "speaker": speaker(row["actor"]),
                    "time": row["occurred_at"] or row["recorded_at"],
                    "content": short(row["content"], DETAIL_QUOTE_CHARS),
                }
            )
    all_projects, all_items = load_items(conn)
    links = [
        link
        for link in resolve_links(conn, None, all_projects, all_items)
        if link["status"] != "ignored"
        and item["gid"] in (link["a"]["gid"], link["b"]["gid"])
        and not (link["status"] == "suggested" and link["changed"])
    ]
    detail = {k: v for k, v in item.items() if k != "gid"} | {"id": item["gid"]}
    return {"node": detail, "quotes": quotes, "links": links}


def raw_content(conn: sqlite3.Connection, project_id: str, ref: str) -> str:
    """Full text (capped) of the original record behind a raw item."""
    episode_id = ref.removeprefix("ep:")
    owner = UNCLASSIFIED_PROJECT_ID if is_virtual(project_id) else project_id
    row = conn.execute(
        "SELECT content FROM l2_episodes WHERE project_id=? AND episode_id=?",
        (owner, episode_id),
    ).fetchone()
    return short(row["content"], DETAIL_QUOTE_CHARS) if row else ""


# -- records the memory has not organized yet ---------------------------------------------

PENDING_SAMPLES = 5


def pending_records(conn: sqlite3.Connection) -> dict[str, Any]:
    """Which original records are still unorganized, grouped by project or conversation."""
    groups: list[dict[str, Any]] = []
    total = 0
    projects = {**visible_projects(conn), **unclassified_projects(conn)}
    for pid, project in projects.items():
        if is_virtual(pid):
            rows = conn.execute(
                """SELECT * FROM l2_episodes WHERE project_id=? AND session_id=? AND actor<>'tool'
                   AND length(trim(content))>=? ORDER BY ingest_seq""",
                (UNCLASSIFIED_PROJECT_ID, project["session_id"], MIN_RAW_CHARS),
            ).fetchall()
        else:
            rows = conn.execute(
                f"""SELECT e.* FROM l2_episodes e JOIN project_watermarks w ON w.project_id=e.project_id
                    WHERE e.project_id=? AND {pending_filter()} ORDER BY e.ingest_seq""",
                (pid,),
            ).fetchall()
        if not rows:
            continue
        total += len(rows)
        groups.append(
            {
                "project_id": pid,
                "project_name": project["name"] or pid,
                "readonly": is_virtual(pid),
                "count": len(rows),
                "records": [record_json(r) for r in rows[:PENDING_SAMPLES]],
            }
        )
    groups.sort(key=lambda g: (-g["count"], g["project_id"]))
    return {"total": total, "groups": groups}


def record_json(row: sqlite3.Row, needle: str = "") -> dict[str, Any]:
    content = row["content"]
    return {
        "episode_id": row["episode_id"],
        "speaker": speaker(row["actor"]),
        "time": row["occurred_at"] or row["recorded_at"],
        "source": row["source"],
        "session_id": row["session_id"],
        "source_path": row["source_path"],
        "quote": window(content, needle or key_sentence(content), QUOTE_CHARS),
    }


def search_records(conn: sqlite3.Connection, query: str) -> list[dict[str, Any]]:
    """Plain text search over original quotes. Needs no model and no organized memory."""
    query = (query or "").strip()
    if not query:
        raise ValueError("缺少搜索词 q")
    projects = {**visible_projects(conn), **unclassified_projects(conn)}
    owners: dict[tuple[str, str | None], tuple[str, Any]] = {}
    for pid, project in projects.items():
        if is_virtual(pid):
            owners[(UNCLASSIFIED_PROJECT_ID, project["session_id"])] = (pid, project)
    out: list[dict[str, Any]] = []
    needle = query.casefold()
    rows = conn.execute(
        """SELECT * FROM l2_episodes WHERE actor<>'tool'
           ORDER BY coalesce(occurred_at, recorded_at) DESC, ingest_seq DESC"""
    )
    for row in rows:
        if needle not in row["content"].casefold():
            continue
        if row["project_id"] == UNCLASSIFIED_PROJECT_ID:
            owner = owners.get((UNCLASSIFIED_PROJECT_ID, row["session_id"]))
        else:
            owner = (row["project_id"], projects[row["project_id"]]) if row["project_id"] in projects else None
        if owner is None:
            continue
        hit = record_json(row, query) | {
            "project_id": owner[0],
            "project_name": owner[1]["name"] or owner[0],
        }
        out.append(hit)
        if len(out) >= SEARCH_LIMIT:
            break
    return out


# -- projects, review ---------------------------------------------------------------------


def projects_overview(conn: sqlite3.Connection) -> dict[str, Any]:
    projects, items = load_items(conn)
    links = resolve_links(conn, None, projects, items)
    out = []
    for pid, project in projects.items():
        mine = [i for i in items if i["project_id"] == pid and not i["is_hub"]]
        by_type = Counter(i["type"] for i in mine)
        confirmed = [
            link
            for link in links
            if link["status"] == "confirmed"
            and pid in (link["a"]["project_id"], link["b"]["project_id"])
        ]
        pending = [
            link
            for link in links
            if link["status"] == "suggested"
            and not link["changed"]
            and pid in (link["a"]["project_id"], link["b"]["project_id"])
        ]
        notes, updated = dt.get_next_steps(conn, pid)
        times = [i["time"] for i in mine if i["time"]]
        out.append(
            {
                "project_id": pid,
                "name": project["name"] or pid,
                "readonly": is_virtual(pid),
                "counts": {t: by_type[t] for t in OBJECT_TYPES},
                "memories": len(mine),
                "confirmed_links": len(confirmed),
                "reused_links": sum(1 for link in confirmed if link["cross_project"]),
                "pending": len(pending),
                "next_steps": notes,
                "next_steps_updated_at": updated,
                "last_activity": max(times, key=sort_time) if times else None,
            }
        )
    out.sort(key=lambda p: (-sort_time(p["last_activity"]), p["project_id"]))
    return {"projects": out}


def review(conn: sqlite3.Connection) -> dict[str, Any]:
    projects, items = load_items(conn)
    links = resolve_links(conn, None, projects, items)
    counts = counts_for(conn, projects, items, links)
    confirmed = [link for link in links if link["status"] == "confirmed"]
    cross = [link for link in confirmed if link["cross_project"]]
    overview = projects_overview(conn)["projects"]

    milestones: list[dict[str, Any]] = []
    for link in confirmed:
        names = sorted({link["a"]["project_name"], link["b"]["project_name"]})
        where = (
            f"「{names[0]}」与「{names[1]}」"
            if len(names) == 2
            else f"「{names[0]}」内部"
        )
        milestones.append(
            {
                "kind": "link",
                "at": link["decided_at"],
                "text": f"你把{where}的两段记录连在了一起：{short(link['a']['text'], 24)} ⇄ {short(link['b']['text'], 24)}",
            }
        )
    for run in conn.execute(
        """SELECT r.*, p.name FROM dream_runs r JOIN projects p USING(project_id)
           WHERE p.status='active' AND p.authorized=1 AND p.project_id<>? AND r.status='succeeded'
           ORDER BY r.finished_at DESC, r.rowid DESC LIMIT 5""",
        (UNCLASSIFIED_PROJECT_ID,),
    ):
        added = 0
        if run["output_snapshot_id"]:
            added = conn.execute(
                """SELECT count(*) FROM memory_changelog
                   WHERE project_id=? AND snapshot_id=? AND action='ADD'""",
                (run["project_id"], run["output_snapshot_id"]),
            ).fetchone()[0]
        tail = f"，新记下 {added} 条" if added else "，没有新增内容"
        milestones.append(
            {
                "kind": "organize",
                "at": run["finished_at"] or run["started_at"],
                "text": f"整理了「{run['name'] or run['project_id']}」的记忆{tail}",
            }
        )
    fresh = sorted(
        (i for i in items if not i["is_hub"]),
        key=lambda i: -sort_time(i["recorded_at"]),
    )
    for item in fresh[:5]:
        milestones.append(
            {
                "kind": "memory",
                "at": item["recorded_at"],
                "text": f"「{item['project_name']}」记下了一条{item['type_label']}：{short(item['text'], 40)}",
            }
        )
    milestones.sort(key=lambda m: -sort_time(m["at"]))

    first = last = None
    if projects:
        marks = ",".join("?" for _ in projects)
        row = conn.execute(
            f"""SELECT min(coalesce(occurred_at,recorded_at)) lo, max(coalesce(occurred_at,recorded_at)) hi
                FROM l2_episodes WHERE project_id IN ({marks})""",
            tuple(projects),
        ).fetchone()
        first, last = row["lo"], row["hi"]
    start, end = parse_time(first), parse_time(last)
    days = (end.date() - start.date()).days + 1 if start and end else 0

    yearly = None
    if end:
        year = end.year
        added = [
            i
            for i in items
            if not i["is_hub"] and (parse_time(i["recorded_at"]) or end).year == year
        ]
        yearly = {
            "year": year,
            "memories_added": len(added),
            "links_confirmed": sum(
                1
                for link in confirmed
                if (parse_time(link["decided_at"]) or end).year == year
            ),
        }
    return {
        "counts": counts,
        "links": {
            "confirmed": len(confirmed),
            "cross_project": len(cross),
            "pending": counts["suggested"],
            "ignored": counts["ignored"],
        },
        "projects": overview,
        "milestones": milestones[:10],
        "span": {"first_at": first, "last_at": last, "days": days},
        "yearly": yearly,
    }


def links_for_project(conn: sqlite3.Connection, project_id: str) -> dict[str, Any]:
    require_project(conn, project_id)
    out = []
    for link in confirmed_links(conn, project_id):
        mine, other = counterpart_for(link, project_id)
        out.append(link | {"mine": mine, "counterpart": other})
    return {"project_id": project_id, "links": out}


def project_view(conn: sqlite3.Connection, project_id: str) -> dict[str, Any]:
    """One project: its next steps, the methods it received, and its recent memories."""
    require_project(conn, project_id)
    overview = next(
        (p for p in projects_overview(conn)["projects"] if p["project_id"] == project_id),
        None,
    )
    if overview is None:
        raise LookupError("项目不存在")
    attached = []
    for link in links_for_project(conn, project_id)["links"]:
        other = link["counterpart"]
        attached.append(
            {
                "link_id": link["link_id"],
                "reason": link["reason"],
                "decided_at": link["decided_at"],
                "cross_project": link["cross_project"],
                "method_text": link["method_text"],
                "from_other": bool(link["method_gid"]) and link["method_gid"] == other["gid"],
                "counterpart": {
                    k: other.get(k)
                    for k in (
                        "project_id",
                        "project_name",
                        "type",
                        "type_label",
                        "text",
                        "quote",
                        "quote_time",
                        "quote_speaker",
                        "quote_source",
                        "quote_session",
                        "quote_source_path",
                        "method",
                    )
                },
            }
        )
    _, items = load_items(conn, {project_id})
    memories = sorted(
        (i for i in items if not i["is_hub"]), key=lambda i: -sort_time(i["time"])
    )
    return {
        "project": overview,
        "attached": attached,
        "memories": [
            {
                k: i[k]
                for k in ("gid", "type", "type_label", "text", "time", "quote", "quote_speaker", "raw")
            }
            for i in memories[:20]
        ],
    }
