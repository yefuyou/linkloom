"""DreamTapir's HTTP-independent product API."""

import sqlite3
from contextlib import closing, nullcontext
from threading import Lock

from ..models import new_id, now
from ..store import connect
from . import organize
from .imports import GUIDE, ingest
from .storage import Workspace

KINDS = {"knowledge": "knowledge", "projects": "project", "ideas": "idea"}


class Conflict(Exception):
    pass


def required(body, key):
    value = body.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(key)
    return value


def rows(db, sql, args=()):
    return [dict(row) for row in db.execute(sql, args)]


def one(db, sql, args):
    row = db.execute(sql, args).fetchone()
    if not row:
        raise LookupError
    return dict(row)


def stats(db, factory):
    counts = dict(db.execute("SELECT kind,count(*) FROM dt_items GROUP BY kind"))
    suggestions = dict(
        db.execute("SELECT status,count(*) FROM dt_suggestions GROUP BY status")
    )
    total, done, sessions = db.execute(
        "SELECT count(*),coalesce(sum(organized),0),count(distinct session_id) FROM dt_episodes"
    ).fetchone()
    last = organize.last_run(db, factory)
    model = (
        last["model_status"]
        if last["status"] == "pending_model"
        else organize.model(factory)[1]
    )
    return dict(
        episode_count=total,
        organized_count=done,
        unorganized_count=total - done,
        sessions=sessions,
        model_status=model,
        **{k + "_count": counts.get(k, 0) for k in KINDS.values()},
        **{
            s + "_suggestions": suggestions.get(s, 0)
            for s in ("pending", "accepted", "dismissed")
        },
    )


def hydrate(db, item):
    item["evidence"] = rows(
        db,
        """SELECT episode_id,quote,speaker,date,source,session_id,title FROM dt_item_evidence
        JOIN dt_episodes USING(episode_id) WHERE item_id=? ORDER BY ingest_seq""",
        (item["item_id"],),
    )
    return item


def item(db, iid):
    return hydrate(db, one(db, "SELECT * FROM dt_items WHERE item_id=?", (iid,)))


def target(db, iid):
    result = item(db, iid)
    if result["kind"] == "knowledge":
        raise LookupError
    return result


def manual(db, route, body):
    kind = "knowledge" if route == "knowledge" else body.get("kind", "project")
    if route == "projects" and kind not in ("project", "idea"):
        raise ValueError
    ids = body.get("episode_ids", [])
    if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
        raise ValueError
    required(body, "title")
    fields = {k: body.get(k, "") for k in ("title", "summary", "method", "next_step")}
    if not all(isinstance(v, str) for v in fields.values()):
        raise ValueError
    evidence = [
        (
            eid,
            one(db, "SELECT content FROM dt_episodes WHERE episode_id=?", (eid,))[
                "content"
            ],
        )
        for eid in ids
    ]
    return item(db, organize.save(db, kind, fields, evidence, "manual"))


def link(db, k, t, method=None):
    note = item(db, k)
    if note["kind"] != "knowledge":
        raise ValueError
    target(db, t)
    suggestion = db.execute(
        "SELECT suggestion_id,status FROM dt_suggestions WHERE knowledge_id=? AND target_id=?",
        (k, t),
    ).fetchone()
    sid = None
    if suggestion and suggestion["status"] != "dismissed":
        sid = suggestion["suggestion_id"]
        db.execute(
            "UPDATE dt_suggestions SET status='accepted',decided_at=? WHERE suggestion_id=? AND status='pending'",
            (now(), sid),
        )
    db.execute(
        "INSERT OR IGNORE INTO dt_links VALUES(?,?,?,?,?,?)",
        (new_id(), k, t, method or note["method"], sid, now()),
    )
    return one(
        db, "SELECT * FROM dt_links WHERE knowledge_id=? AND target_id=?", (k, t)
    )


def decide(db, sid, action):
    s = one(db, "SELECT * FROM dt_suggestions WHERE suggestion_id=?", (sid,))
    status = "accepted" if action == "accept" else "dismissed"
    if s["status"] not in ("pending", status):
        raise Conflict
    if action == "accept":
        link(db, s["knowledge_id"], s["target_id"])
    elif s["status"] == "pending":
        db.execute(
            "UPDATE dt_suggestions SET status='dismissed',decided_at=? WHERE suggestion_id=?",
            (now(), sid),
        )
    return one(db, "SELECT * FROM dt_suggestions WHERE suggestion_id=?", (sid,))


def episodes(db, where, args, tail=""):
    result = rows(
        db, f"SELECT * FROM dt_episodes WHERE {where} ORDER BY ingest_seq {tail}", args
    )
    for ep in result:
        ep["organized"] = bool(ep["organized"])
    return result


def search(db, q):
    pattern = (
        "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    )
    if len(q) < 3:
        hits = episodes(db, "content LIKE ? ESCAPE '\\'", (pattern,))
    else:
        hits = episodes(
            db,
            "episode_id IN (SELECT episode_id FROM dt_episode_fts WHERE dt_episode_fts MATCH ?)",
            ('"' + q.replace('"', '""') + '"',),
        )
    where = " OR ".join(
        f"{field} LIKE ? ESCAPE '\\'"
        for field in ("title", "summary", "method", "next_step")
    )
    items = rows(db, "SELECT * FROM dt_items WHERE " + where, (pattern,) * 4)
    return {"query": q, "episodes": hits, "items": [hydrate(db, i) for i in items]}


def dispatch(db, method, route, q, b):
    match method, route.split("/"):
        case "POST", ["import", action] if action in ("preview", "commit"):
            return ingest(db, b.get("files"), action == "commit")
        case "GET", [name] if name in KINDS:
            return [
                hydrate(db, r)
                for r in rows(
                    db,
                    "SELECT * FROM dt_items WHERE kind=? ORDER BY rowid",
                    (KINDS[name],),
                )
            ]
        case "POST", ["projects" | "knowledge" as name]:
            return manual(db, name, b)
        case (("GET" | "PATCH"), ["projects", iid]):
            result = target(db, iid)
            if method == "PATCH":
                if (
                    not b
                    or b.keys() - {"title", "status", "next_step"}
                    or not all(isinstance(v, str) for v in b.values())
                ):
                    raise ValueError
                result.update(b)
                db.execute(
                    "UPDATE dt_items SET title=?,status=?,next_step=?,updated_at=? WHERE item_id=?",
                    (
                        required(result, "title"),
                        required(result, "status"),
                        result["next_step"],
                        now(),
                        iid,
                    ),
                )
                result = target(db, iid)
            result["linked_knowledge"] = [
                hydrate(db, r)
                for r in rows(
                    db,
                    """SELECT i.*,l.method AS link_method,l.link_id FROM dt_links l
              JOIN dt_items i ON i.item_id=l.knowledge_id WHERE target_id=?""",
                    (iid,),
                )
            ]
            return result
        case "GET", ["episodes"]:
            flag = q.get("organized", "")
            if flag not in ("", "true", "false"):
                raise ValueError
            limit, offset = int(q.get("limit", 100)), int(q.get("offset", 0))
            if not 0 <= limit <= 1000 or not 0 <= offset < 2**63:
                raise ValueError
            sid = q.get("session_id", "")
            return episodes(
                db,
                "(?='' OR session_id=?) AND (?='' OR organized=?)",
                (sid, sid, flag, flag == "true", limit, offset),
                "LIMIT ? OFFSET ?",
            )
        case "GET", ["search"]:
            return search(db, required(q, "q"))
        case "GET", ["suggestions"]:
            status = q.get("status", "pending")
            if status not in ("pending", "accepted", "dismissed"):
                raise ValueError
            result = rows(db, "SELECT * FROM dt_suggestions WHERE status=?", (status,))
            for s in result:
                s.update(
                    knowledge=item(db, s["knowledge_id"]),
                    target=item(db, s["target_id"]),
                )
            return result
        case "POST", ["suggestions", sid, action] if action in ("accept", "dismiss"):
            return decide(db, sid, action)
        case "POST", ["links"]:
            return link(
                db,
                required(b, "knowledge_id"),
                required(b, "target_id"),
                required(b, "method") if "method" in b else None,
            )
        case "GET", ["links"]:
            iid = required(q, "id")
            return rows(
                db,
                "SELECT * FROM dt_links WHERE knowledge_id=? OR target_id=?",
                (iid, iid),
            )
    raise LookupError


class ProductAPI:
    def __init__(self, db_path=None, runner_factory=None):
        self.workspace = Workspace(db_path)
        self.factory = runner_factory
        self.writer = Lock()
        self.mode_lock = Lock()

    def handle(self, method, path, query=None, body=None):
        try:
            route = path.removeprefix("/api/v2/")
            if method == "GET" and route == "import/guide":
                return 200, GUIDE
            with self.writer if method != "GET" else nullcontext():
                return 200, self.request(method, route, query or {}, body or {})
        except LookupError:
            return 404, {"error": "未找到", "code": "not_found"}
        except (ValueError, TypeError):
            return 400, {"error": "请求参数或文件无效", "code": "invalid_request"}
        except (Conflict, PermissionError, FileExistsError, sqlite3.IntegrityError):
            return 409, {"error": "资源状态冲突", "code": "conflict"}

    def request(self, method, route, q, b):
        w = self.workspace
        # Writes are serialized. Reads can observe a running model without
        # racing a mode change or replacement of an open demo database.
        with (
            self.mode_lock
            if method == "GET" or route.startswith("workspace/")
            else nullcontext()
        ):
            if method == "POST" and route in ("workspace/mode", "workspace/demo/reset"):
                reset = route.endswith("reset")
                w.switch("demo" if reset else required(b, "mode"), reset)
                method, route = "GET", "workspace/status"
            with closing(connect(w.active)) as db:
                if db.execute(
                    "SELECT 1 FROM projects WHERE project_id='workspace' AND (NOT authorized OR status!='active')"
                ).fetchone():
                    raise Conflict
                if (method, route) == ("POST", "dream/run"):
                    return organize.run(db, self.factory)
                with db:
                    db.execute(
                        "BEGIN"
                        if method == "GET" or route == "import/preview"
                        else "BEGIN IMMEDIATE"
                    )
                    if method == "GET":
                        if route == "dream/status":
                            return organize.last_run(db, self.factory)
                        if route == "review/stats":
                            return stats(db, self.factory)
                        if route == "workspace/status":
                            result = stats(db, self.factory)
                            return dict(
                                **result,
                                mode=w.mode,
                                is_empty=not any(
                                    result[k + "_count"]
                                    for k in ("episode", "knowledge", "project", "idea")
                                ),
                                suggestion_count=result["pending_suggestions"],
                                db_file=w.active.name,
                                personal_db_file=w.personal.name,
                                demo_db_file=w.demo.name,
                            )
                    return dispatch(db, method, route, q, b)
