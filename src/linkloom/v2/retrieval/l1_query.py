"""Literal retrieval with one hop of evidence or evolution context."""

from dataclasses import dataclass, field, fields
from datetime import datetime
from math import atan, pi
from sqlite3 import Connection, Row

from .temporal import _current, _node, _snapshot, _utc, _valid

_FIELDS = ("subject", "predicate", "object", "text")


@dataclass(frozen=True)
class Neighbor:
    src_node_id: str
    dst_node_id: str
    relation: str
    project_id: str
    snapshot_id: str


@dataclass(frozen=True)
class SearchHit:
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


def _links(conn: Connection, row: Row) -> list[Neighbor]:
    project, sid, nid = row["project_id"], row["snapshot_id"], row["node_id"]
    scope = (project, sid)
    links = conn.execute(
        """
        SELECT node_id,'superseded_by' AS relation FROM l1_nodes
        WHERE project_id=? AND snapshot_id=? AND node_id=?
        UNION SELECT node_id,'supersedes' FROM l1_nodes
        WHERE project_id=? AND snapshot_id=? AND superseded_by=?
        UNION SELECT b.node_id,'provenance' FROM l1_provenance a
        JOIN l1_provenance b USING(project_id,snapshot_id,episode_id)
        WHERE a.project_id=? AND a.snapshot_id=? AND a.node_id=?
        ORDER BY 1,2""",
        (*scope, row["superseded_by"], *scope, nid, *scope, nid),
    )
    return [Neighbor(nid, dst, rel, project, sid) for dst, rel in links if dst != nid]


def neighbors(
    conn: Connection,
    node_id: str,
    *,
    project_id: str,
    relation: str | None = None,
    snapshot_id: str | None = None,
) -> list[Neighbor]:
    """Return only direct evolution and shared-episode relations."""
    row = _node(conn, project_id, snapshot_id, node_id)
    return [e for e in _links(conn, row) if relation is None or e.relation == relation]


@dataclass
class _Match:
    row: Row
    mode: str
    terms: list[str] = field(default_factory=list)
    columns: set[str] = field(default_factory=set)
    relevance: float = 0
    via: str | None = None


def _matches(
    conn: Connection, snap: Row, terms: list[str], entity: str | None
) -> dict[str, _Match]:
    """Only HEAD has FTS rows. Historical searches use literal LIKE for all lengths."""
    scope = (snap["project_id"], snap["snapshot_id"])
    result: dict[str, _Match] = {}
    if not terms and entity:
        for row in conn.execute(
            "SELECT * FROM l1_nodes WHERE project_id=? AND snapshot_id=?", scope
        ):
            columns = {
                k
                for k in ("subject", "object")
                if row[k].casefold() == entity.casefold()
            }
            if columns:
                result[row["node_id"]] = _Match(
                    row, "entity", columns=columns, relevance=1
                )
    for term in terms:
        trigram = snap["is_head"] and len(term) >= 3
        if trigram:
            phrase = '"' + term.replace('"', '""') + '"'
            rows = conn.execute(
                """SELECT n.*, -bm25(l1_fts) AS weight FROM l1_fts
                JOIN l1_nodes n USING(project_id,snapshot_id,node_id)
                WHERE l1_fts.project_id=? AND l1_fts.snapshot_id=? AND l1_fts MATCH ?""",
                (*scope, phrase),
            )
        else:
            literal = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            predicate = " OR ".join(f"{k} LIKE ? ESCAPE '\\'" for k in _FIELDS)
            rows = conn.execute(
                f"""SELECT * FROM l1_nodes WHERE project_id=? AND snapshot_id=?
                AND ({predicate})""",
                (*scope, *([f"%{literal}%"] * 4)),
            )
        for row in rows:
            match = result.setdefault(row["node_id"], _Match(row, "like"))
            match.terms.append(term)
            match.columns.update(
                k for k in _FIELDS if term.casefold() in row[k].casefold()
            )
            if trigram:
                match.mode = "trigram"
                match.relevance += 0.5 + 0.5 * row["weight"] / (1 + row["weight"])
            else:
                match.relevance += 0.5
    return result


def _eligible(
    row: Row,
    valid: datetime | None,
    recorded: datetime | None,
    include: bool,
    entity: str | None,
) -> bool:
    if recorded and _utc(row["recorded_at"]) > recorded:
        return False
    if entity and entity.casefold() not in (
        row["subject"].casefold(),
        row["object"].casefold(),
    ):
        return False
    if include:
        return True
    if valid:
        return row["status"] != "archived" and _valid(row, valid)
    return _current(row)


def search_l1(
    conn: Connection,
    query: str,
    *,
    project_id: str,
    as_of_valid: str | None = None,
    as_of_recorded: str | None = None,
    entity: str | None = None,
    include_superseded: bool = False,
    limit: int = 10,
    snapshot_id: str | None = None,
) -> list[SearchHit]:
    """OR whitespace terms, with an exact case-folded subject/object filter.

    Only eligible direct hits seed expansion. Recency is relative to publication.
    """
    valid = _utc(as_of_valid) if as_of_valid is not None else None
    recorded = _utc(as_of_recorded) if as_of_recorded is not None else None
    snap = _snapshot(conn, project_id, snapshot_id, recorded)
    if not snap or limit <= 0:
        return []
    sid = snap["snapshot_id"]
    terms = list(dict.fromkeys(query.split()))
    matches = _matches(conn, snap, terms, entity)

    def eligible(row: Row) -> bool:
        return _eligible(row, valid, recorded, include_superseded, entity)

    direct = {key: m for key, m in matches.items() if eligible(m.row)}
    expanded: dict[str, str] = {}
    for match in direct.values():
        for edge in _links(conn, match.row):
            dst = edge.dst_node_id
            if dst not in direct:
                if edge.relation == "provenance":
                    expanded.setdefault(dst, "provenance")
                else:
                    expanded[dst] = "supersedes"
    for nid, via in expanded.items():
        row = conn.execute(
            "SELECT * FROM l1_nodes WHERE project_id=? AND snapshot_id=? AND node_id=?",
            (project_id, sid, nid),
        ).fetchone()
        if row and eligible(row):
            direct[nid] = _Match(row, "expansion", via=via)

    hits = []
    reference = _utc(snap["created_at"])
    for nid, m in direct.items():
        row = m.row
        historical = (
            not snap["is_head"]
            or not _current(row)
            or not _valid(row, valid or reference)
        )
        reasons = ["head" if snap["is_head"] else "historical_snapshot", row["status"]]
        if recorded:
            reasons.append("recorded_at_or_before")
        if valid:
            reasons.append(
                "valid_at" if _valid(row, valid) else "outside_valid_interval"
            )
        if include_superseded:
            reasons.append("include_superseded")
        exact = any(
            t.casefold() in (row["subject"].casefold(), row["object"].casefold())
            for t in ([entity] if entity else m.terms)
        )
        days = max(0, (reference - _utc(row["recorded_at"])).total_seconds() / 86400)
        components = {
            "lexical": 0.65 * m.relevance / max(1, len(terms)),
            "entity": 0.15 * exact,
            "heat": 0.1 * atan(row["heat"]) * 2 / pi,
            "recency": 0.1 / (1 + days / 30),
        }
        evidence = conn.execute(
            """SELECT episode_id FROM l1_provenance
            WHERE project_id=? AND snapshot_id=? AND node_id=? ORDER BY episode_id""",
            (project_id, sid, nid),
        )
        explain = {
            "matched_terms": m.terms,
            "matched_fields": sorted(m.columns),
            "match_mode": m.mode,
            "temporal_reasons": reasons,
            "historical": historical,
            "score_components": components,
            "via": m.via,
            "provenance": [r[0] for r in evidence],
        }
        data = {
            f.name: row[f.name]
            for f in fields(SearchHit)
            if f.name not in {"score", "is_historical", "explain"}
        }
        hits.append(
            SearchHit(
                **data,
                score=sum(components.values()),
                is_historical=historical,
                explain=explain,
            )
        )
    return sorted(hits, key=lambda h: (-h.score, h.node_id))[:limit]
