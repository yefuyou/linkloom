"""Retrieval backends for the v2 systems.

``real-157`` wraps the #157 retrieval package (``load_l0``, ``search_l1``,
``render_handoff_summary``). ``fallback`` implements the same semantics directly
on the public ``store`` API for checkouts that do not contain #157.
"""

from __future__ import annotations

import importlib
import os
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from linkloom.v2 import store

SRC_ENV = "LINKLOOM_157_SRC"
SECTION_TITLES = (
    "当前决定",
    "保留旧方案的原因",
    "实现进度",
    "未决冲突",
    "待确认迁移记忆（Imported / Unverified）",
    "依据",
)


class BackendUnavailableError(RuntimeError):
    """The requested retrieval backend cannot be imported."""


@dataclass(frozen=True)
class NodeHit:
    """A retrieved L1 node, independent of the backend that produced it."""

    node_id: str
    project_id: str
    text: str
    subject: str
    predicate: str
    object: str
    kind: str
    epistemic_status: str
    status: str
    superseded_by: str | None
    valid_from: str | None
    valid_to: str | None
    score: float
    evidence: tuple[str, ...]


@dataclass(frozen=True)
class L0Result:
    text: str
    entries: tuple[tuple[str, str], ...]  # (node_id, text)


class V2Backend(Protocol):
    name: str

    def load_l0(self, conn: sqlite3.Connection, project_id: str) -> L0Result: ...

    def search(
        self,
        conn: sqlite3.Connection,
        project_id: str,
        query: str,
        *,
        asked_at: str | None,
        temporal_filter: bool,
        limit: int,
    ) -> list[NodeHit]: ...

    def render_handoff(self, conn: sqlite3.Connection, project_id: str) -> str: ...


def head_nodes(conn: sqlite3.Connection, project_id: str) -> dict[str, sqlite3.Row]:
    """All L1 nodes of the project's HEAD snapshot by node id."""
    head = store.get_head_snapshot(conn, project_id)
    if head is None:
        return {}
    rows = conn.execute(
        "SELECT * FROM l1_nodes WHERE project_id=? AND snapshot_id=?",
        (project_id, head.snapshot_id),
    )
    return {r["node_id"]: r for r in rows}


def _utc(value: str) -> datetime:
    dt = datetime.fromisoformat(value.removesuffix("Z"))
    return dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)


def _valid_at(row: sqlite3.Row, at: datetime) -> bool:
    return (not row["valid_from"] or _utc(row["valid_from"]) <= at) and (
        not row["valid_to"] or at < _utc(row["valid_to"])
    )


def _evidence(conn: sqlite3.Connection, row: sqlite3.Row) -> tuple[str, ...]:
    found = conn.execute(
        """SELECT episode_id FROM l1_provenance
           WHERE project_id=? AND snapshot_id=? AND node_id=? ORDER BY episode_id""",
        (row["project_id"], row["snapshot_id"], row["node_id"]),
    )
    return tuple(r[0] for r in found)


def _hit(conn: sqlite3.Connection, row: sqlite3.Row, score: float) -> NodeHit:
    return NodeHit(
        node_id=row["node_id"],
        project_id=row["project_id"],
        text=row["text"],
        subject=row["subject"],
        predicate=row["predicate"],
        object=row["object"],
        kind=row["kind"],
        epistemic_status=row["epistemic_status"],
        status=row["status"],
        superseded_by=row["superseded_by"],
        valid_from=row["valid_from"],
        valid_to=row["valid_to"],
        score=score,
        evidence=_evidence(conn, row),
    )


class FallbackBackend:
    """Same filters as #157 on top of ``store.py``: HEAD nodes, status, validity, literal search.

    Ranking is simpler than #157: matched-term share, then heat, then recency, then text.
    """

    name = "fallback"

    def load_l0(self, conn: sqlite3.Connection, project_id: str) -> L0Result:
        head = store.get_head_snapshot(conn, project_id)
        if head is None:
            return L0Result("", ())
        rows = conn.execute(
            """SELECT * FROM l0_hot_index WHERE project_id=? AND snapshot_id=?
               ORDER BY position, node_id, entry_id""",
            (project_id, head.snapshot_id),
        ).fetchall()
        groups: dict[str, list[sqlite3.Row]] = {}
        for row in rows:
            groups.setdefault(row["section"], []).append(row)
        ordered = [r for group in groups.values() for r in group]
        return L0Result(
            "\n".join(r["text"] for r in ordered),
            tuple((r["node_id"], r["text"]) for r in ordered),
        )

    def search(
        self,
        conn: sqlite3.Connection,
        project_id: str,
        query: str,
        *,
        asked_at: str | None,
        temporal_filter: bool,
        limit: int,
    ) -> list[NodeHit]:
        terms = list(dict.fromkeys(query.split()))
        matches: dict[str, int] = {}
        for term in terms:
            for found in store.search_l1(conn, project_id, term):
                matches[found["node_id"]] = matches.get(found["node_id"], 0) + 1
        nodes = head_nodes(conn, project_id)
        at = _utc(asked_at) if asked_at else None
        hits = []
        for node_id, count in matches.items():
            row = nodes[node_id]
            if temporal_filter:
                if row["status"] != "active" or row["superseded_by"] is not None:
                    continue
                if at is not None and not _valid_at(row, at):
                    continue
            hits.append(_hit(conn, row, count / max(1, len(terms))))
        hits.sort(key=lambda h: (-h.score, -nodes[h.node_id]["heat"], -_utc(nodes[h.node_id]["recorded_at"]).timestamp(), h.text))
        return hits[:limit]

    def render_handoff(self, conn: sqlite3.Connection, project_id: str) -> str:
        """Six fixed sections of the HEAD snapshot (Spec §0.4), unknown when empty."""
        head = store.get_head_snapshot(conn, project_id)
        sections: list[list[str]] = [[] for _ in SECTION_TITLES]
        if head is not None:
            nodes = head_nodes(conn, project_id)
            evidence: dict[str, str] = {}
            for node_id in sorted(nodes):
                row = nodes[node_id]
                status = row["epistemic_status"]
                episodes = list(_evidence(conn, row))
                if row["status"] == "superseded" and row["superseded_by"]:
                    successor = nodes.get(row["superseded_by"])
                    reason = conn.execute(
                        """SELECT reason FROM memory_changelog
                           WHERE project_id=? AND snapshot_id=? AND action='SUPERSEDE'
                             AND node_id=? AND trim(coalesce(reason,''))<>''""",
                        (project_id, head.snapshot_id, row["superseded_by"]),
                    ).fetchone()
                    sections[1].append(
                        f"{row['text']} → {successor['text'] if successor else '未知'}"
                        f"（原因：{reason[0] if reason else '未知'}）"
                    )
                elif row["status"] != "active" or row["superseded_by"]:
                    continue
                elif status == "confirmed_decision":
                    sections[0].append(row["text"])
                elif status == "implementation_observation" and row["code_ref_json"]:
                    sections[2].append(f"{row['text']} — {row['code_ref_json']}")
                elif status == "idea":
                    sections[3].append(row["text"])
                elif status == "unverified" and _is_unconfirmed_import(conn, project_id, episodes):
                    sections[4].append(row["text"])
                else:
                    continue
                for eid in episodes:
                    ep = conn.execute(
                        "SELECT occurred_at,recorded_at FROM l2_episodes WHERE project_id=? AND episode_id=?",
                        (project_id, eid),
                    ).fetchone()
                    evidence[eid] = f"{eid} · {ep['occurred_at'] or ep['recorded_at']}"
            sections[5].extend(evidence.values())
        return "\n\n".join(
            "## " + title + "\n" + "\n".join("- " + " ".join(i.splitlines()) for i in items or ("未知",))
            for title, items in zip(SECTION_TITLES, sections, strict=True)
        )


def _is_unconfirmed_import(conn: sqlite3.Connection, project_id: str, episode_ids: Sequence[str]) -> bool:
    for eid in episode_ids:
        row = conn.execute(
            "SELECT origin, actor FROM l2_episodes WHERE project_id=? AND episode_id=?",
            (project_id, eid),
        ).fetchone()
        if row and (row["origin"] == "import" or row["actor"] == "unknown"):
            return True
    return False


class Real157Backend:
    """Thin adapter over ``linkloom.v2.retrieval`` (#157)."""

    name = "real-157"

    def __init__(self, module: Any) -> None:
        self._m = module

    def load_l0(self, conn: sqlite3.Connection, project_id: str) -> L0Result:
        index = self._m.load_l0(conn, project_id=project_id)
        return L0Result(index.text, tuple((e.node_id, e.text) for e in index.entries))

    def search(
        self,
        conn: sqlite3.Connection,
        project_id: str,
        query: str,
        *,
        asked_at: str | None,
        temporal_filter: bool,
        limit: int,
    ) -> list[NodeHit]:
        hits = self._m.search_l1(
            conn,
            query,
            project_id=project_id,
            as_of_valid=asked_at if temporal_filter else None,
            include_superseded=not temporal_filter,
            limit=limit,
        )
        nodes = head_nodes(conn, project_id)
        return [
            NodeHit(
                node_id=h.node_id,
                project_id=h.project_id,
                text=h.text,
                subject=h.subject,
                predicate=h.predicate,
                object=h.object,
                kind=h.kind,
                epistemic_status=h.epistemic_status,
                status=h.status,
                superseded_by=h.superseded_by,
                valid_from=h.valid_from,
                valid_to=h.valid_to,
                score=h.score,
                evidence=tuple(h.explain.get("provenance", ())) if nodes.get(h.node_id) is not None else (),
            )
            for h in hits
        ]

    def render_handoff(self, conn: sqlite3.Connection, project_id: str) -> str:
        return self._m.render_handoff_summary(conn, project_id=project_id)


def _import_retrieval(src: str | os.PathLike[str] | None) -> Any | None:
    """Import ``linkloom.v2.retrieval``, optionally mounting a read-only #157 checkout.

    ``linkloom`` is already imported from this checkout, so prepending ``src`` to
    ``sys.path`` cannot add a subpackage to ``linkloom.v2``. The mounted
    ``linkloom/v2`` directory is appended to the package ``__path__`` instead; the
    modules of this checkout stay first on the path.
    """

    def attempt() -> Any | None:
        try:
            module = importlib.import_module("linkloom.v2.retrieval")
        except ImportError:
            return None
        needed = ("load_l0", "search_l1", "render_handoff_summary")
        return module if all(hasattr(module, name) for name in needed) else None

    found = attempt()
    if found is not None or not src:
        return found
    extra = Path(src) / "linkloom" / "v2"
    if not (extra / "retrieval").is_dir():
        return None
    package = importlib.import_module("linkloom.v2")
    if str(extra) not in package.__path__:
        package.__path__.append(str(extra))
    return attempt()


def detect_backend(
    preference: str = "auto", src: str | os.PathLike[str] | None = None
) -> V2Backend:
    """Pick ``real-157`` when importable, else ``fallback``.

    ``preference`` is ``auto``, ``real-157`` (fail if unavailable) or ``fallback``.
    ``src`` defaults to the ``LINKLOOM_157_SRC`` environment variable.
    """
    if preference not in {"auto", "real-157", "fallback"}:
        raise ValueError(f"unknown retrieval backend preference: {preference}")
    if preference != "fallback":
        module = _import_retrieval(src if src is not None else os.environ.get(SRC_ENV))
        if module is not None:
            return Real157Backend(module)
        if preference == "real-157":
            raise BackendUnavailableError("linkloom.v2.retrieval (#157) is not importable")
    return FallbackBackend()
