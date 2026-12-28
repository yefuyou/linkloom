"""JSON API behind the local memory-evolution dashboard (Spec §6.1).

``DashboardAPI.handle`` maps ``(method, path, query, body)`` to
``(status, payload)`` and knows nothing about HTTP. Every route is scoped to
one project; a node or snapshot id of another project is reported exactly like
a missing one (404), so ids never leak across projects.

Reads go through the #157 retrieval package (``linkloom.v2.retrieval``) when it
is importable and through ``DashboardRetrievalAdapter`` otherwise. The adapter
has the same signatures and equivalent semantics but only uses the #153 store
and the #158 snapshot helpers. Writes (pin, unpin, rollback, authorization,
purge) always go through ``versions`` and ``store``.
"""

import importlib
import json
import logging
import os
import re
import sqlite3
import tempfile
import threading
from collections import defaultdict
from collections.abc import Callable, Iterator, Mapping
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass, fields, is_dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..dreaming import versions
from ..dreaming.decay import L0BudgetError, TokenCounter, default_counter
from ..graph import api as graph_api
from ..graph import sample as graph_sample
from ..graph import store as graph_store
from ..models import Episode, Node, Snapshot
from ..schema import L0_PINNED_TOKEN_CAP, L0_TOKEN_BUDGET, UNCLASSIFIED_PROJECT_ID
from ..store import connect, get_head_snapshot, init_db, purge_project
from ..store import search_l1 as store_search

log = logging.getLogger(__name__)

KINDS = ("idea", "code_decision", "preference", "project_state", "profile", "fact")
PIN_SCOPES = ("l1", "l0")
L0_SECTIONS = ("profile", "active", "directory")
EVIDENCE_SNIPPET_CHARS = 2000
ERROR_CHARS = 500
SEARCH_LIMIT = 20

HANDOFF_SECTIONS = (
    ("decisions", "当前决定"),
    ("reasons", "保留旧方案的原因"),
    ("progress", "实现进度"),
    ("conflicts", "未决冲突"),
    ("imported", "待确认迁移记忆（Imported / Unverified）"),
    ("evidence", "依据"),
)


# --- #157 compatible adapter ---------------------------------------------------


def _utc(value: str | None) -> datetime | None:
    """Parse an ISO timestamp. Naive values and date-only values mean UTC."""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.removesuffix("Z"))
    except ValueError:
        return None
    return parsed.astimezone(UTC) if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _is_current(node: Node) -> bool:
    return node.status == "active" and node.superseded_by is None


def _is_valid(node: Node, at: datetime) -> bool:
    start, end = _utc(node.valid_from), _utc(node.valid_to)
    return (start is None or start <= at) and (end is None or at < end)


@dataclass(frozen=True)
class L0Index:
    """Same shape as ``linkloom.v2.retrieval.L0Index``."""

    project_id: str
    snapshot_id: str | None
    entries: tuple[Any, ...]
    text: str
    token_count: int
    token_budget: int
    truncated_count: int
    truncated_pinned_count: int
    pinned_token_count: int
    counter_name: str


@dataclass(frozen=True)
class SearchHit:
    """Subset of ``linkloom.v2.retrieval.SearchHit`` the dashboard relies on."""

    node_id: str
    project_id: str
    snapshot_id: str
    text: str
    kind: str
    epistemic_status: str
    subject: str
    predicate: str
    object: str
    valid_from: str | None
    valid_to: str | None
    recorded_at: str
    status: str
    superseded_by: str | None
    pin_scope: str
    heat: float
    score: float
    is_historical: bool
    explain: dict[str, object]


@dataclass(frozen=True)
class BlameVersion(Node):
    """A node plus its publication history across the project."""

    snapshots: tuple[dict[str, object], ...] = ()
    changelog: tuple[dict[str, object], ...] = ()
    episodes: tuple[Episode, ...] = ()


@dataclass(frozen=True)
class BlameReport:
    project_id: str
    snapshot_id: str
    node_id: str
    versions: tuple[BlameVersion, ...]


@dataclass(frozen=True)
class HandoffSummary:
    project_id: str
    snapshot_id: str | None
    decisions: tuple[str, ...]
    reasons: tuple[str, ...]
    progress: tuple[str, ...]
    conflicts: tuple[str, ...]
    imported: tuple[str, ...]
    evidence: tuple[str, ...]


class DashboardRetrievalAdapter:
    """Stand-in for ``linkloom.v2.retrieval`` built on the #153 store and #158 versions.

    Method names, keyword arguments and result attributes follow #157, so the
    API layer treats the module and this object interchangeably.
    """

    name = "adapter"

    @staticmethod
    def _snapshot(
        conn: sqlite3.Connection, project_id: str, snapshot_id: str | None
    ) -> Snapshot | None:
        """The requested snapshot or HEAD (None if the project has none)."""
        if project_id == UNCLASSIFIED_PROJECT_ID:
            raise LookupError(f"Unknown project: {project_id}")
        row = conn.execute(
            "SELECT status, authorized FROM projects WHERE project_id=?", (project_id,)
        ).fetchone()
        if row is None or row["status"] != "active":
            raise LookupError(f"Unknown project: {project_id}")
        if not row["authorized"]:
            raise PermissionError(project_id)
        if snapshot_id is None:
            return get_head_snapshot(conn, project_id)
        found = conn.execute(
            "SELECT * FROM memory_snapshots WHERE project_id=? AND snapshot_id=?",
            (project_id, snapshot_id),
        ).fetchone()
        if found is None:
            raise LookupError(f"Unknown snapshot: {snapshot_id}")
        return Snapshot(**found)

    def load_l0(
        self,
        conn: sqlite3.Connection,
        *,
        project_id: str,
        snapshot_id: str | None = None,
        token_budget: int = L0_TOKEN_BUDGET,
        token_counter: TokenCounter | None = None,
    ) -> L0Index:
        """Pinned entries first, then by heat and recency; oversized entries are skipped."""
        if token_budget < 0:
            raise ValueError("negative token budget")
        counter = token_counter or default_counter()
        name = type(counter).__name__
        snap = self._snapshot(conn, project_id, snapshot_id)
        if snap is None:
            return L0Index(project_id, None, (), "", 0, token_budget, 0, 0, 0, name)
        sid = snap.snapshot_id
        state = versions.load_state(conn, project_id, sid)
        nodes = {n.node_id: n for n in state.nodes}

        def rank(entry) -> tuple[int, float, float]:
            node = nodes[entry.node_id]
            recorded = _utc(node.recorded_at)
            return (
                node.pin_scope != "l0",
                -node.heat,
                -(recorded.timestamp() if recorded else 0.0),
            )

        ranked = sorted(
            (e for e in state.l0 if e.node_id in nodes),
            key=lambda e: (*rank(e), e.position, e.node_id),
        )
        budget = min(token_budget, L0_TOKEN_BUDGET)
        selected, total, pinned, skipped_pins = [], 0, 0, 0
        for entry in ranked:
            is_pin = nodes[entry.node_id].pin_scope == "l0"
            size = counter.count("\n".join(e.text for e in (*selected, entry)))
            if size > budget or (is_pin and size > L0_PINNED_TOKEN_CAP):
                skipped_pins += is_pin
                continue
            selected.append(entry)
            total = size
            if is_pin:
                pinned = size
        grouped: dict[str, list] = {}
        for entry in sorted(selected, key=lambda e: (e.position, e.node_id)):
            grouped.setdefault(entry.section, []).append(entry)
        entries = tuple(e for group in grouped.values() for e in group)
        return L0Index(
            project_id,
            sid,
            entries,
            "\n".join(e.text for e in entries),
            total,
            token_budget,
            len(state.l0) - len(entries),
            skipped_pins,
            pinned,
            name,
        )

    def search_l1(
        self,
        conn: sqlite3.Connection,
        query: str,
        *,
        project_id: str,
        include_superseded: bool = False,
        limit: int = 10,
        snapshot_id: str | None = None,
    ) -> list[SearchHit]:
        """Literal search over HEAD; whitespace separated terms are OR-ed."""
        snap = self._snapshot(conn, project_id, snapshot_id)
        if snap is None or limit <= 0:
            return []
        if snap.snapshot_id != getattr(
            get_head_snapshot(conn, project_id), "snapshot_id", None
        ):
            raise ValueError("The dashboard adapter only searches HEAD")
        terms = list(dict.fromkeys(query.split()))
        matched: dict[str, list[str]] = defaultdict(list)
        for term in terms:
            for row in store_search(conn, project_id, term):
                matched[row["node_id"]].append(term)
        nodes = {
            n.node_id: n
            for n in versions.load_state(conn, project_id, snap.snapshot_id).nodes
        }
        hits = []
        for node_id, hit_terms in matched.items():
            node = nodes.get(node_id)
            if node is None or not (include_superseded or _is_current(node)):
                continue
            fields_hit = sorted(
                f
                for f in ("subject", "predicate", "object", "text")
                if any(t.casefold() in getattr(node, f).casefold() for t in hit_terms)
            )
            hits.append(
                SearchHit(
                    node_id=node.node_id,
                    project_id=project_id,
                    snapshot_id=snap.snapshot_id,
                    text=node.text,
                    kind=node.kind,
                    epistemic_status=node.epistemic_status,
                    subject=node.subject,
                    predicate=node.predicate,
                    object=node.object,
                    valid_from=node.valid_from,
                    valid_to=node.valid_to,
                    recorded_at=node.recorded_at,
                    status=node.status,
                    superseded_by=node.superseded_by,
                    pin_scope=node.pin_scope,
                    heat=node.heat,
                    score=len(hit_terms) / max(1, len(terms)),
                    is_historical=not _is_current(node),
                    explain={
                        "matched_terms": hit_terms,
                        "matched_fields": fields_hit,
                        "provenance": list(node.episode_ids),
                    },
                )
            )
        return sorted(hits, key=lambda h: (-h.score, h.node_id))[:limit]

    def blame(
        self,
        conn: sqlite3.Connection,
        node_id: str,
        *,
        project_id: str,
        snapshot_id: str | None = None,
    ) -> BlameReport:
        """Evolution chain of a node (predecessors, then successors) with L2 episodes."""
        snap = self._snapshot(conn, project_id, snapshot_id)
        if snap is None:
            raise LookupError(f"Unknown node: {node_id}")
        sid = snap.snapshot_id
        nodes = {n.node_id: n for n in versions.load_state(conn, project_id, sid).nodes}
        if node_id not in nodes:
            raise LookupError(f"Unknown node: {node_id}")
        parents: dict[str, list[str]] = defaultdict(list)
        for key, node in nodes.items():
            if node.superseded_by:
                parents[node.superseded_by].append(key)
        seen: set[str] = set()
        stack, chain = [node_id], []
        while stack:
            key = stack.pop()
            if key not in seen:
                seen.add(key)
                chain.append(nodes[key])
                stack.extend(sorted(parents[key]))
        chain.reverse()
        key = nodes[node_id].superseded_by
        while key in nodes and key not in seen:
            seen.add(key)
            chain.append(nodes[key])
            key = nodes[key].superseded_by
        return BlameReport(
            project_id,
            sid,
            node_id,
            tuple(self._version(conn, project_id, node) for node in chain),
        )

    @staticmethod
    def _version(conn: sqlite3.Connection, project_id: str, node: Node) -> BlameVersion:
        appearances = conn.execute(
            """SELECT s.snapshot_id, s.version, s.created_at, n.status, n.superseded_by
               FROM memory_snapshots s JOIN l1_nodes n USING(project_id, snapshot_id)
               WHERE s.project_id=? AND n.node_id=? ORDER BY s.version""",
            (project_id, node.node_id),
        )
        changes = conn.execute(
            """SELECT c.*, s.version FROM memory_changelog c
               JOIN memory_snapshots s USING(project_id, snapshot_id)
               WHERE c.project_id=? AND c.node_id=? ORDER BY s.version, c.rowid""",
            (project_id, node.node_id),
        )
        episodes = []
        for episode_id in node.episode_ids:
            row = conn.execute(
                "SELECT * FROM l2_episodes WHERE project_id=? AND episode_id=?",
                (project_id, episode_id),
            ).fetchone()
            if row:
                episodes.append(Episode(**row))
        episodes.sort(key=lambda e: e.ingest_seq or 0)
        data = {f.name: getattr(node, f.name) for f in fields(Node)}
        data["episode_ids"] = tuple(e.episode_id for e in episodes)
        return BlameVersion(
            **data,
            snapshots=tuple(map(dict, appearances)),
            changelog=tuple(map(dict, changes)),
            episodes=tuple(episodes),
        )

    def build_handoff_summary(
        self,
        conn: sqlite3.Connection,
        *,
        project_id: str,
        snapshot_id: str | None = None,
        token_counter: TokenCounter | None = None,
    ) -> HandoffSummary:
        """Spec §0.4 projection of one snapshot (HEAD by default)."""
        snap = self._snapshot(conn, project_id, snapshot_id)
        if snap is None:
            return HandoffSummary(project_id, None, (), (), (), (), (), ())
        sid = snap.snapshot_id
        at = _utc(snap.created_at) or datetime.now(UTC)
        state = versions.load_state(conn, project_id, sid)
        hot = self.load_l0(
            conn, project_id=project_id, snapshot_id=sid, token_counter=token_counter
        )
        order = {e.node_id: i for i, e in enumerate(hot.entries)}
        episodes = {
            r["episode_id"]: Episode(**r)
            for r in conn.execute(
                "SELECT * FROM l2_episodes WHERE project_id=?", (project_id,)
            )
        }
        reasons = {
            r["node_id"]: r["reason"]
            for r in conn.execute(
                """SELECT c.node_id, c.reason FROM memory_changelog c
                   JOIN memory_snapshots s USING(project_id, snapshot_id)
                   WHERE c.project_id=? AND c.action='SUPERSEDE' AND c.reason<>''
                   ORDER BY s.version, c.rowid""",
                (project_id,),
            )
        }
        sections: list[list[str]] = [[] for _ in HANDOFF_SECTIONS]
        evidence: dict[str, str] = {}
        for node in sorted(
            state.nodes, key=lambda n: (order.get(n.node_id, len(order)), n.node_id)
        ):
            own = [episodes[e] for e in node.episode_ids if e in episodes]
            if node.status == "superseded" and node.superseded_by:
                sections[1].append(f"{node.text} — {reasons.get(node.node_id, '未知')}")
            elif not _is_current(node) or not _is_valid(node, at):
                continue
            elif node.epistemic_status == "confirmed_decision":
                sections[0].append(node.text)
            elif (
                node.epistemic_status == "implementation_observation"
                and node.code_ref_json
            ):
                sections[2].append(f"{node.text} — {node.code_ref_json}")
            elif node.epistemic_status == "idea":
                sections[3].append(node.text)
            elif node.epistemic_status == "unverified" and any(
                e.origin == "import" or e.actor == "unknown" for e in own
            ):
                sections[4].append(node.text)
            else:
                continue
            for e in own:
                where = f"{e.source_path or '未知'}:{e.line_start or '未知'}-{e.line_end or '未知'}"
                evidence[e.episode_id] = (
                    f"{e.episode_id} · {where} · {e.occurred_at or e.recorded_at}"
                )
        sections[5].extend(evidence.values())
        return HandoffSummary(project_id, sid, *(tuple(s) for s in sections))

    @staticmethod
    def render_handoff_summary(summary: HandoffSummary) -> str:
        """``## title`` followed by ``- item`` lines; an empty section shows ``- 未知``."""
        return "\n\n".join(
            "## "
            + title
            + "\n"
            + "\n".join(
                "- " + " ".join(item.splitlines())
                for item in getattr(summary, key) or ("未知",)
            )
            for key, title in HANDOFF_SECTIONS
        )


class _RetrievalBackend:
    """Uniform access to #157 (when importable) or the adapter."""

    def __init__(self, preference: str = "auto") -> None:
        if preference not in ("auto", "adapter", "retrieval"):
            raise ValueError("backend must be auto, adapter or retrieval")
        self.preference = preference
        self._adapter = DashboardRetrievalAdapter()

    def _target(self) -> tuple[str, Any]:
        if self.preference != "adapter":
            try:
                module = importlib.import_module("linkloom.v2.retrieval")
            except ImportError:
                if self.preference == "retrieval":
                    raise
            else:
                return "retrieval", module
        return "adapter", self._adapter

    @property
    def name(self) -> str:
        """``"retrieval"`` or ``"adapter"``, decided at call time."""
        return self._target()[0]

    @contextmanager
    def use(self) -> Iterator[Any]:
        """Yield the active backend and translate #157 errors to builtin ones."""
        name, target = self._target()
        try:
            yield target
        except Exception as exc:
            if name == "retrieval" and isinstance(exc, target.RetrievalError):
                if exc.reason == "unauthorized":
                    raise PermissionError(str(exc.reason)) from exc
                raise LookupError(exc.reason) from exc
            raise


# --- helpers ---------------------------------------------------------------------


def _json_or_text(value: str | None) -> Any:
    if value is None:
        return None
    try:
        return json.loads(value)
    except ValueError:
        return value


def _short(text: str | None, limit: int) -> str | None:
    if text is None or len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


def _snapshot_json(row: Any, counts: Mapping[str, int] | None = None) -> dict[str, Any]:
    if is_dataclass(row):
        row = asdict(row)
    changes = dict(counts or {})
    return {
        "snapshot_id": row["snapshot_id"],
        "version": row["version"],
        "parent_snapshot_id": row["parent_snapshot_id"],
        "created_at": row["created_at"],
        "trigger": row["trigger"],
        "dream_run_id": row["dream_run_id"],
        "is_head": bool(row["is_head"]),
        "summary": row["summary"],
        "changes": changes,
        "change_count": sum(changes.values()),
    }


def _episode_json(episode: Episode) -> dict[str, Any]:
    content = episode.content or ""
    return {
        "episode_id": episode.episode_id,
        "source": episode.source,
        "session_id": episode.session_id,
        "source_path": episode.source_path,
        "line_start": episode.line_start,
        "line_end": episode.line_end,
        "occurred_at": episode.occurred_at,
        "recorded_at": episode.recorded_at,
        "actor": episode.actor,
        "origin": episode.origin,
        "snippet": _short(content, EVIDENCE_SNIPPET_CHARS),
        "truncated": len(content) > EVIDENCE_SNIPPET_CHARS,
        "redaction_count": episode.redaction_count,
    }


def _hit_json(hit: Any) -> dict[str, Any]:
    names = (
        "node_id",
        "kind",
        "epistemic_status",
        "subject",
        "predicate",
        "object",
        "text",
        "status",
        "superseded_by",
        "pin_scope",
        "valid_from",
        "valid_to",
        "recorded_at",
        "score",
        "is_historical",
    )
    explain = getattr(hit, "explain", {}) or {}
    return {
        **{name: getattr(hit, name) for name in names},
        "matched_fields": list(explain.get("matched_fields", [])),
        "provenance": list(explain.get("provenance", [])),
    }


def _status_label(node: Node, evolved: bool) -> tuple[str, str]:
    if node.pin_scope != "none":
        return "pinned", "已锁定 Pin"
    if node.status == "archived":
        return "archived", "已归档"
    if evolved:
        return "evolved", "已演进"
    return "stable", "长期生效"


def _sort_time(value: str | None) -> float:
    parsed = _utc(value)
    return parsed.timestamp() if parsed else float("-inf")


# --- API -------------------------------------------------------------------------

Body = Mapping[str, Any]
Query = Mapping[str, str]


class DashboardAPI:
    """Project-scoped JSON API over one memory database."""

    def __init__(
        self,
        db_path: str | os.PathLike[str] | None = None,
        *,
        backend: str = "auto",
        counter: TokenCounter | None = None,
        _sample_of: str | None = None,
    ) -> None:
        resolved = Path(
            db_path or os.getenv("LINKLOOM_V2_DB") or "~/.linkloom/v2/memory.db"
        ).expanduser()
        self.db_path = str(resolved)
        # Sample mode is a second, independent API on a sibling database file.
        self._sample_of = _sample_of
        self._sample_api: DashboardAPI | None = None
        self._sample_lock = threading.Lock()
        self.settings_path = Path(self.db_path + ".dashboard-settings.json")
        self.retrieval = _RetrievalBackend(backend)
        self.counter = counter
        self._settings_lock = threading.Lock()
        self._routes: list[tuple[str, re.Pattern[str], Callable[..., Any]]] = []
        for method, template, handler in (
            ("GET", "/api/projects", self._projects),
            ("GET", "/api/projects/{pid}/overview", self._overview),
            ("GET", "/api/projects/{pid}/timeline", self._timeline),
            ("GET", "/api/projects/{pid}/nodes/{nid}/evidence", self._evidence),
            ("GET", "/api/projects/{pid}/snapshots", self._snapshots),
            ("GET", "/api/projects/{pid}/snapshots/{sid}/diff", self._diff),
            ("GET", "/api/projects/{pid}/l0", self._l0),
            ("GET", "/api/projects/{pid}/search", self._search),
            ("GET", "/api/projects/{pid}/settings", self._get_settings),
            ("POST", "/api/projects/{pid}/nodes/{nid}/pin", self._pin),
            ("POST", "/api/projects/{pid}/nodes/{nid}/unpin", self._unpin),
            ("POST", "/api/projects/{pid}/snapshots/{sid}/rollback", self._rollback),
            ("POST", "/api/projects/{pid}/settings", self._post_settings),
            ("POST", "/api/projects/{pid}/purge", self._purge),
            *graph_api.ROUTES,
        ):
            pattern = re.compile(
                "^" + re.sub(r"\{(\w+)\}", r"(?P<\1>[^/]+)", template) + "$"
            )
            self._routes.append((method, pattern, handler))

    # -- dispatch

    def handle(
        self,
        method: str,
        path: str,
        query: Query | None = None,
        body: Body | None = None,
    ) -> tuple[int, dict[str, Any]]:
        """Run one request. Never raises; failures become ``{"error": message}``.

        ``query["mode"] == "sample"`` serves the request from the separate sample
        database; the personal database is not opened at all.
        """
        mode = (query or {}).get("mode", graph_sample.MODE_PERSONAL)
        if mode == graph_sample.MODE_SAMPLE and self._sample_of is None:
            rest = {k: v for k, v in (query or {}).items() if k != "mode"}
            return self._sample().handle(method, path, rest, body)
        if mode not in ("", graph_sample.MODE_PERSONAL, graph_sample.MODE_SAMPLE):
            return 400, {"error": "mode 必须是 personal 或 sample"}
        query = {k: v for k, v in (query or {}).items() if k != "mode"}
        allowed = False
        for route_method, pattern, handler in self._routes:
            match = pattern.match(path)
            if match is None:
                continue
            if route_method != method:
                allowed = True
                continue
            try:
                with closing(connect(self.db_path)) as conn:
                    if not conn.execute(
                        "SELECT 1 FROM sqlite_master WHERE name='projects'"
                    ).fetchone():
                        init_db(conn)  # first use of a brand new file
                    return 200, handler(
                        conn, query or {}, body or {}, **match.groupdict()
                    )
            except L0BudgetError as exc:
                return 409, {"error": str(exc), "code": "l0_budget"}
            except LookupError as exc:
                return 404, {"error": str(exc.args[0]) if exc.args else "未找到"}
            except PermissionError as exc:
                return 403, {"error": str(exc.args[0]) if exc.args else "无权访问"}
            except ValueError as exc:
                return 400, {"error": str(exc)}
            except sqlite3.Error:
                log.exception("dashboard database error")
                return 500, {"error": "数据库错误，请查看终端日志"}
            except Exception:
                log.exception("dashboard internal error")
                return 500, {"error": "内部错误，请查看终端日志"}
        if allowed:
            return 405, {"error": "不支持的请求方法"}
        return 404, {"error": "未找到"}

    def _sample(self) -> "DashboardAPI":
        with self._sample_lock:
            if self._sample_api is None:
                self._sample_api = DashboardAPI(
                    graph_sample.sample_db_path(self.db_path),
                    backend=self.retrieval.preference,
                    counter=self.counter,
                    _sample_of=self.db_path,
                )
            return self._sample_api

    # -- project access

    @staticmethod
    def _project(
        conn: sqlite3.Connection, pid: str, *, memory: bool = True
    ) -> sqlite3.Row:
        """Active project row. ``memory=True`` also requires collection authorization."""
        row = conn.execute(
            "SELECT * FROM projects WHERE project_id=?", (pid,)
        ).fetchone()
        if row is None or row["status"] != "active" or pid == UNCLASSIFIED_PROJECT_ID:
            raise LookupError("项目不存在")
        if memory and not row["authorized"]:
            raise PermissionError("该项目已撤销采集授权，请先在「设置」中重新授权")
        return row

    @staticmethod
    def _require(condition: bool, message: str) -> None:
        if not condition:
            raise ValueError(message)

    # -- dream status

    @staticmethod
    def _dream_status(conn: sqlite3.Connection, pid: str) -> dict[str, Any]:
        def run_json(row: sqlite3.Row) -> dict[str, Any]:
            return {
                "dream_run_id": row["dream_run_id"],
                "status": row["status"],
                "started_at": row["started_at"],
                "finished_at": row["finished_at"],
                "runner": row["runner"],
                "output_snapshot_id": row["output_snapshot_id"],
                "error": _short(row["error"], ERROR_CHARS),
            }

        order = "ORDER BY started_at DESC, rowid DESC LIMIT 1"
        latest = conn.execute(
            f"SELECT * FROM dream_runs WHERE project_id=? {order}", (pid,)
        ).fetchone()
        success = conn.execute(
            f"SELECT * FROM dream_runs WHERE project_id=? AND status='succeeded' {order}",
            (pid,),
        ).fetchone()
        last_success = None
        if success is not None:
            last_success = run_json(success)
            snap = conn.execute(
                "SELECT * FROM memory_snapshots WHERE project_id=? AND snapshot_id=?",
                (pid, success["output_snapshot_id"]),
            ).fetchone()
            if snap is not None:
                counts = {
                    r["action"]: r["n"]
                    for r in conn.execute(
                        """SELECT action, count(*) n FROM memory_changelog
                           WHERE project_id=? AND snapshot_id=? GROUP BY action""",
                        (pid, snap["snapshot_id"]),
                    )
                }
                last_success["snapshot"] = _snapshot_json(snap, counts)
        return {
            "latest": run_json(latest) if latest else None,
            "last_success": last_success,
            "latest_failed": bool(
                latest and latest["status"] in ("failed", "stale") and last_success
            ),
        }

    # -- handoff

    def _handoff(self, conn: sqlite3.Connection, pid: str) -> dict[str, Any]:
        with self.retrieval.use() as retrieval:
            summary = retrieval.build_handoff_summary(conn, project_id=pid)
            # #157 later renamed the summary formatter; accept both shapes.
            render = getattr(retrieval, "format_handoff_summary", None)
            text = (
                render(summary) if render else retrieval.render_handoff_summary(summary)
            )
        return {
            "snapshot_id": summary.snapshot_id,
            "sections": [
                {"key": key, "title": title, "items": list(getattr(summary, key))}
                for key, title in HANDOFF_SECTIONS
            ],
            "text": text,
        }

    # -- reads

    def _projects(self, conn, query, body) -> dict[str, Any]:
        rows = conn.execute(
            "SELECT * FROM projects WHERE status='active' AND project_id<>? ORDER BY project_id",
            (UNCLASSIFIED_PROJECT_ID,),
        ).fetchall()
        projects = []
        for row in rows:
            authorized = bool(row["authorized"])
            head = get_head_snapshot(conn, row["project_id"]) if authorized else None
            latest = (
                conn.execute(
                    """SELECT status, started_at, finished_at FROM dream_runs WHERE project_id=?
                       ORDER BY started_at DESC, rowid DESC LIMIT 1""",
                    (row["project_id"],),
                ).fetchone()
                if authorized
                else None
            )
            projects.append(
                {
                    "project_id": row["project_id"],
                    "name": row["name"],
                    "authorized": authorized,
                    "head": {
                        "snapshot_id": head.snapshot_id,
                        "version": head.version,
                        "created_at": head.created_at,
                    }
                    if head
                    else None,
                    "last_dream": dict(latest) if latest else None,
                }
            )
        return {"backend": self.retrieval.name, "projects": projects}

    def _overview(self, conn, query, body, pid) -> dict[str, Any]:
        row = self._project(conn, pid)
        head = get_head_snapshot(conn, pid)
        return {
            "backend": self.retrieval.name,
            "project": {"project_id": pid, "name": row["name"], "authorized": True},
            "head": _snapshot_json(head) if head else None,
            "has_memory": head is not None,
            "dream": self._dream_status(conn, pid),
            "handoff": self._handoff(conn, pid) if head else None,
        }

    def _timeline(self, conn, query, body, pid) -> dict[str, Any]:
        self._project(conn, pid)
        kind = query.get("kind") or None
        self._require(
            kind is None or kind in KINDS, f"kind 必须是 {', '.join(KINDS)} 之一"
        )
        head = get_head_snapshot(conn, pid)
        if head is None:
            return {"snapshot_id": None, "entries": []}
        nodes = list(versions.load_state(conn, pid, head.snapshot_id).nodes)
        by_id = {n.node_id: n for n in nodes}
        predecessors: dict[str, list[Node]] = defaultdict(list)
        for node in nodes:
            if node.superseded_by in by_id:
                predecessors[node.superseded_by].append(node)
        reasons = {
            r["node_id"]: r["reason"]
            for r in conn.execute(
                """SELECT c.node_id, c.reason FROM memory_changelog c
                   JOIN memory_snapshots s USING(project_id, snapshot_id)
                   WHERE c.project_id=? AND c.action='SUPERSEDE' ORDER BY s.version, c.rowid""",
                (pid,),
            )
        }
        introduced = {
            r["node_id"]: r
            for r in conn.execute(
                """SELECT n.node_id, min(s.version) AS version, s.snapshot_id,
                          s."trigger" AS trigger, s.created_at
                   FROM l1_nodes n JOIN memory_snapshots s USING(project_id, snapshot_id)
                   WHERE n.project_id=? GROUP BY n.node_id""",
                (pid,),
            )
        }
        sessions = {
            r["episode_id"]: (r["session_id"], r["source"])
            for r in conn.execute(
                "SELECT episode_id, session_id, source FROM l2_episodes WHERE project_id=?",
                (pid,),
            )
        }

        def ancestors(tip: Node) -> list[Node]:
            seen, stack, found = {tip.node_id}, [tip], []
            while stack:
                for prev in predecessors[stack.pop().node_id]:
                    if prev.node_id not in seen:
                        seen.add(prev.node_id)
                        found.append(prev)
                        stack.append(prev)
            return sorted(
                found, key=lambda n: _sort_time(n.valid_from or n.recorded_at)
            )

        entries = []
        for node in nodes:
            if node.superseded_by in by_id or (kind and node.kind != kind):
                continue
            history = ancestors(node)
            key, label = _status_label(node, bool(history))
            origin = introduced.get(node.node_id)
            own = [sessions[e] for e in node.episode_ids if e in sessions]
            entries.append(
                {
                    "node_id": node.node_id,
                    "topic": " · ".join(p for p in (node.subject, node.predicate) if p),
                    "subject": node.subject,
                    "predicate": node.predicate,
                    "kind": node.kind,
                    "epistemic_status": node.epistemic_status,
                    "pin_scope": node.pin_scope,
                    "status": node.status,
                    "status_key": key,
                    "status_label": label,
                    "current": {"text": node.text, "object": node.object},
                    "previous": [
                        {
                            "node_id": p.node_id,
                            "text": p.text,
                            "object": p.object,
                            "valid_from": p.valid_from,
                            "recorded_at": p.recorded_at,
                            "reason": reasons.get(p.node_id),
                        }
                        for p in history
                    ],
                    "effective_at": node.valid_from or node.recorded_at,
                    "valid_from": node.valid_from,
                    "valid_to": node.valid_to,
                    "recorded_at": node.recorded_at,
                    "source": {
                        "version": origin["version"],
                        "snapshot_id": origin["snapshot_id"],
                        "trigger": origin["trigger"],
                        "created_at": origin["created_at"],
                    }
                    if origin
                    else None,
                    "session_ids": sorted({s for s, _ in own}),
                    "sources": sorted({src for _, src in own}),
                    "evidence_count": len(node.episode_ids),
                }
            )
        entries.sort(
            key=lambda e: (_sort_time(e["effective_at"]), e["node_id"]), reverse=True
        )
        return {"snapshot_id": head.snapshot_id, "entries": entries}

    def _evidence(self, conn, query, body, pid, nid) -> dict[str, Any]:
        self._project(conn, pid)
        with self.retrieval.use() as retrieval:
            report = retrieval.blame(conn, nid, project_id=pid)
        chain = [
            {
                "node_id": v.node_id,
                "text": v.text,
                "object": v.object,
                "status": v.status,
                "superseded_by": v.superseded_by,
                "recorded_at": v.recorded_at,
                "valid_from": v.valid_from,
                "episodes": [_episode_json(e) for e in v.episodes],
            }
            for v in report.versions
        ]
        own = next((c for c in chain if c["node_id"] == nid), None)
        return {
            "backend": self.retrieval.name,
            "node_id": nid,
            "snapshot_id": report.snapshot_id,
            "episodes": own["episodes"] if own else [],
            "chain": chain,
        }

    def _snapshots(self, conn, query, body, pid) -> dict[str, Any]:
        self._project(conn, pid)
        counts: dict[str, dict[str, int]] = defaultdict(dict)
        for r in conn.execute(
            """SELECT snapshot_id, action, count(*) n FROM memory_changelog
               WHERE project_id=? GROUP BY snapshot_id, action""",
            (pid,),
        ):
            counts[r["snapshot_id"]][r["action"]] = r["n"]
        return {
            "snapshots": [
                _snapshot_json(s, counts[s.snapshot_id])
                for s in versions.log(conn, pid)
            ]
        }

    def _diff(self, conn, query, body, pid, sid) -> dict[str, Any]:
        self._project(conn, pid)
        changes = versions.changelog(conn, sid, project_id=pid)
        snap = conn.execute(
            "SELECT * FROM memory_snapshots WHERE project_id=? AND snapshot_id=?",
            (pid, sid),
        ).fetchone()
        labels = {
            r["node_id"]: r["text"]
            for r in conn.execute(
                "SELECT node_id, text FROM l1_nodes WHERE project_id=? AND snapshot_id=?",
                (pid, sid),
            )
        }
        counts: dict[str, int] = defaultdict(int)
        for c in changes:
            counts[c.entry.action] += 1
        return {
            "snapshot": _snapshot_json(snap, counts),
            "changes": [
                {
                    "change_id": c.entry.change_id,
                    "action": c.entry.action,
                    "node_id": c.entry.node_id,
                    "node_text": labels.get(c.entry.node_id or ""),
                    "before": _json_or_text(c.entry.before_json),
                    "after": _json_or_text(c.entry.after_json),
                    "reason": c.entry.reason,
                    "episode_ids": _json_or_text(c.entry.episode_ids_json) or [],
                }
                for c in changes
            ],
        }

    def _l0(self, conn, query, body, pid) -> dict[str, Any]:
        self._project(conn, pid)
        with self.retrieval.use() as retrieval:
            index = retrieval.load_l0(conn, project_id=pid)
        pins = (
            {
                n.node_id: n.pin_scope
                for n in versions.load_state(conn, pid, index.snapshot_id).nodes
            }
            if index.snapshot_id
            else {}
        )
        sections: dict[str, list[dict[str, Any]]] = {name: [] for name in L0_SECTIONS}
        for entry in index.entries:
            sections.setdefault(entry.section, []).append(
                {
                    "entry_id": entry.entry_id,
                    "node_id": entry.node_id,
                    "text": entry.text,
                    "token_estimate": entry.token_estimate,
                    "position": entry.position,
                    "pin_scope": pins.get(entry.node_id, "none"),
                }
            )
        return {
            "backend": self.retrieval.name,
            "snapshot_id": index.snapshot_id,
            "sections": [{"section": s, "entries": e} for s, e in sections.items()],
            "token_count": index.token_count,
            "token_budget": L0_TOKEN_BUDGET,
            "pinned_token_count": index.pinned_token_count,
            "pinned_token_cap": L0_PINNED_TOKEN_CAP,
            "truncated_count": index.truncated_count,
            "counter": index.counter_name,
        }

    def _search(self, conn, query, body, pid) -> dict[str, Any]:
        self._project(conn, pid)
        text = (query.get("q") or "").strip()
        self._require(bool(text), "缺少搜索词 q")
        with self.retrieval.use() as retrieval:
            hits = retrieval.search_l1(conn, text, project_id=pid, limit=SEARCH_LIMIT)
        return {
            "backend": self.retrieval.name,
            "query": text,
            "hits": [_hit_json(h) for h in hits],
        }

    # -- settings

    def _read_egress(self) -> dict[str, bool]:
        try:
            data = json.loads(self.settings_path.read_text(encoding="utf-8"))
            egress = data.get("egress", {})
            return {k: v for k, v in egress.items() if isinstance(v, bool)}
        except (OSError, ValueError, AttributeError):
            return {}

    def _write_egress(self, egress: Mapping[str, bool]) -> None:
        """Atomically replace the sidecar file (owner read/write only)."""
        self.settings_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(
            dir=self.settings_path.parent, prefix=".dashboard-settings-"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(
                    {"egress": dict(egress)}, handle, ensure_ascii=False, indent=2
                )
            os.replace(tmp, self.settings_path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def _settings_json(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "project_id": row["project_id"],
            "collection_authorized": bool(row["authorized"]),
            "egress_authorized": self._read_egress().get(row["project_id"], False),
        }

    def _get_settings(self, conn, query, body, pid) -> dict[str, Any]:
        return self._settings_json(self._project(conn, pid, memory=False))

    def _post_settings(self, conn, query, body, pid) -> dict[str, Any]:
        self._project(conn, pid, memory=False)
        wanted = {
            k: body[k]
            for k in ("collection_authorized", "egress_authorized")
            if k in body
        }
        self._require(bool(wanted), "需要 collection_authorized 或 egress_authorized")
        self._require(
            all(isinstance(v, bool) for v in wanted.values()), "授权开关必须是布尔值"
        )
        if "collection_authorized" in wanted:
            conn.execute(
                "UPDATE projects SET authorized=? WHERE project_id=? AND status='active'",
                (int(wanted["collection_authorized"]), pid),
            )
        if "egress_authorized" in wanted:
            with self._settings_lock:
                egress = self._read_egress()
                egress[pid] = wanted["egress_authorized"]
                self._write_egress(egress)
        return self._settings_json(self._project(conn, pid, memory=False))

    def _purge(self, conn, query, body, pid) -> dict[str, Any]:
        self._project(conn, pid, memory=False)
        self._require(body.get("confirm") == pid, "确认令牌必须等于项目 ID")
        purge_project(conn, pid)
        graph_store.purge_project_data(conn, pid)
        with self._settings_lock:
            egress = self._read_egress()
            if egress.pop(pid, None) is not None:
                self._write_egress(egress)
        return {"purged": True, "project_id": pid}

    # -- writes

    def _pin(self, conn, query, body, pid, nid) -> dict[str, Any]:
        self._project(conn, pid)
        scope = body.get("scope")
        self._require(scope in PIN_SCOPES, "scope 必须是 l0 或 l1")
        sid = versions.pin(conn, nid, project_id=pid, scope=scope, counter=self.counter)
        return {"snapshot_id": sid, "node_id": nid, "pin_scope": scope}

    def _unpin(self, conn, query, body, pid, nid) -> dict[str, Any]:
        self._project(conn, pid)
        sid = versions.unpin(conn, nid, project_id=pid, counter=self.counter)
        return {"snapshot_id": sid, "node_id": nid, "pin_scope": "none"}

    def _rollback(self, conn, query, body, pid, sid) -> dict[str, Any]:
        self._project(conn, pid)
        self._require(body.get("confirm") is True, "回滚需要 confirm: true")
        new_sid = versions.rollback(conn, sid, project_id=pid)
        return {"snapshot_id": new_sid, "target_snapshot_id": sid}


__all__ = [
    "KINDS",
    "BlameReport",
    "BlameVersion",
    "DashboardAPI",
    "DashboardRetrievalAdapter",
    "HandoffSummary",
    "L0Index",
    "SearchHit",
]
