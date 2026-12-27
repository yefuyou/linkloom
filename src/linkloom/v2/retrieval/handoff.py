"""Reproducible handoff at the publication instant, with ideas treated as open issues."""

from dataclasses import dataclass
from sqlite3 import Connection

from .blame import _episodes
from .l0 import TokenCounter, load_l0
from .temporal import _current, _snapshot, _utc, _valid

_TITLES = (
    "当前决定",
    "保留旧方案的原因",
    "实现进度",
    "未决冲突",
    "待确认迁移记忆（Imported / Unverified）",
    "依据",
)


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


def build_handoff_summary(
    conn: Connection,
    *,
    project_id: str,
    snapshot_id: str | None = None,
    token_counter: TokenCounter | None = None,
) -> HandoffSummary:
    """Show L0 nodes first within each section, then remaining L1 nodes by ID."""
    snap = _snapshot(conn, project_id, snapshot_id)
    if not snap:
        return HandoffSummary(project_id, None, (), (), (), (), (), ())
    sid = snap["snapshot_id"]
    at = _utc(snap["created_at"])
    hot = load_l0(
        conn, project_id=project_id, snapshot_id=sid, token_counter=token_counter
    )
    order = {entry.node_id: i for i, entry in enumerate(hot.entries)}
    rows = conn.execute(
        "SELECT * FROM l1_nodes WHERE project_id=? AND snapshot_id=? ORDER BY node_id",
        (project_id, sid),
    )
    nodes = {r["node_id"]: r for r in rows}
    sections: list[list[str]] = [[] for _ in _TITLES]
    evidence: dict[str, str] = {}
    for row in sorted(
        nodes.values(), key=lambda r: order.get(r["node_id"], len(hot.entries))
    ):
        status = row["epistemic_status"]
        text = row["text"]
        episodes = _episodes(conn, row)
        if row["status"] == "superseded" and row["superseded_by"]:
            target = row["superseded_by"]
            replacement = nodes.get(target)
            replacement_text = replacement["text"] if replacement else "未知"
            reason = conn.execute(
                """WITH candidates AS (
                    SELECT reason, version, change_id,
                        CASE WHEN c.node_id=:target THEN 0
                             WHEN c.node_id=:old THEN 2
                             ELSE 1 END AS priority
                    FROM memory_changelog c JOIN memory_snapshots USING(project_id,snapshot_id)
                    WHERE project_id=:project AND version<=:version
                      AND action='SUPERSEDE' AND trim(reason)<>''
                      AND (c.node_id IN (:target,:old) OR EXISTS (
                          SELECT 1 FROM l1_provenance p
                          JOIN json_each(CASE WHEN json_valid(c.episode_ids_json)
                              THEN c.episode_ids_json ELSE '[]' END) e ON e.value=p.episode_id
                          WHERE p.project_id=:project AND p.snapshot_id=:sid
                            AND p.node_id=:target
                      ))
                ) SELECT reason FROM candidates
                ORDER BY priority,version DESC,change_id LIMIT 1""",
                {
                    "project": project_id,
                    "version": snap["version"],
                    "sid": sid,
                    "target": target,
                    "old": row["node_id"],
                },
            ).fetchone()
            sections[1].append(
                f"{text} → {replacement_text}（原因：{reason[0] if reason else '未知'}）"
            )
        elif not _current(row) or not _valid(row, at):
            continue
        elif status == "confirmed_decision":
            sections[0].append(text)
        elif status == "implementation_observation" and row["code_ref_json"]:
            sections[2].append(f"{text} — {row['code_ref_json']}")
        elif status == "idea":
            sections[3].append(text)
        elif status == "unverified" and any(
            e.origin == "import" or e.actor == "unknown" for e in episodes
        ):
            sections[4].append(text)
        else:
            continue
        for e in episodes:
            location = f"{e.source_path or '未知'}:{e.line_start or '未知'}-{e.line_end or '未知'}"
            evidence[e.episode_id] = (
                f"{e.episode_id} · {location} · {e.occurred_at or e.recorded_at}"
            )
    sections[5].extend(evidence.values())
    return HandoffSummary(project_id, sid, *(tuple(s) for s in sections))


def render_handoff_summary(
    conn: Connection,
    *,
    project_id: str,
    snapshot_id: str | None = None,
    token_counter: TokenCounter | None = None,
) -> str:
    return format_handoff_summary(
        build_handoff_summary(
            conn,
            project_id=project_id,
            snapshot_id=snapshot_id,
            token_counter=token_counter,
        )
    )


def format_handoff_summary(summary: HandoffSummary) -> str:
    """Render all six sections, keeping stored multiline text inside list items."""
    sections = (
        summary.decisions,
        summary.reasons,
        summary.progress,
        summary.conflicts,
        summary.imported,
        summary.evidence,
    )
    return "\n\n".join(
        "## "
        + title
        + "\n"
        + "\n".join("- " + " ".join(item.splitlines()) for item in items or ("未知",))
        for title, items in zip(_TITLES, sections, strict=True)
    )
