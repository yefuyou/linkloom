"""HandoffSummary-shaped projection with the pending-imported section (Spec §0.4).

Rendering is a pure function of ``(project_id, snapshot_id)`` data. The
"当前决定" section only holds ``confirmed_decision`` nodes, so right after an
import it is empty and the imported items appear under
"待确认迁移记忆（Imported / Unverified）".
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from .models import (
    ACTOR_UNKNOWN,
    CONFIRMED_DECISION,
    ORIGIN_IMPORT,
    PREDICATE_IMPORTED,
    UNVERIFIED,
    HeadSnapshot,
    ImportedEpisode,
    ImportedNode,
)
from .storage import ColdstartStore

SECTION_DECISIONS = "当前决定"
SECTION_REASONS = "保留旧方案的原因"
SECTION_PROGRESS = "实现进度"
SECTION_CONFLICTS = "未决冲突"
SECTION_PENDING = "待确认迁移记忆（Imported / Unverified）"
SECTION_EVIDENCE = "依据"
SECTION_ORDER = (
    SECTION_DECISIONS,
    SECTION_REASONS,
    SECTION_PROGRESS,
    SECTION_CONFLICTS,
    SECTION_PENDING,
    SECTION_EVIDENCE,
)
DEFAULT_RENDER_LIMIT = 50


@dataclass(frozen=True)
class SummaryItem:
    """One line of a summary section."""

    node_id: str
    text: str
    kind: str = ""
    epistemic_status: str = ""
    valid_from: str | None = None
    episode_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class HandoffSummary:
    """Structured summary of one project HEAD. ``sections`` follows ``SECTION_ORDER``."""

    project_id: str
    snapshot_id: str
    version: int
    sections: Mapping[str, tuple[SummaryItem, ...]]


def is_pending_imported(node: ImportedNode, episodes: Mapping[str, ImportedEpisode] | None = None) -> bool:
    """True for an active, still-unverified node that came from import or unknown actor."""
    if node.epistemic_status != UNVERIFIED or node.status != "active":
        return False
    if node.predicate == PREDICATE_IMPORTED:
        return True
    return any(
        (ep := (episodes or {}).get(eid)) is not None and (ep.origin == ORIGIN_IMPORT or ep.actor == ACTOR_UNKNOWN)
        for eid in node.episode_ids
    )


def _item(node: ImportedNode) -> SummaryItem:
    return SummaryItem(
        node_id=node.node_id,
        text=node.text,
        kind=node.kind,
        epistemic_status=node.epistemic_status,
        valid_from=node.valid_from,
        episode_ids=node.episode_ids,
    )


def _evidence(node: ImportedNode, episodes: Mapping[str, ImportedEpisode]) -> SummaryItem:
    parts = []
    for eid in node.episode_ids:
        ep = episodes.get(eid)
        if ep is None:
            parts.append(eid)
        else:
            where = f"第{ep.line_start}-{ep.line_end}行 " if ep.line_start is not None else ""
            parts.append(f"{where}sha256:{ep.content_hash[:12]}")
    return SummaryItem(node.node_id, "；".join(parts) or "未知", episode_ids=node.episode_ids)


def project_head(head: HeadSnapshot, episodes: Mapping[str, ImportedEpisode]) -> HandoffSummary:
    """Project a HEAD snapshot into the fixed summary sections."""
    nodes = head.nodes
    decisions = [n for n in nodes if n.epistemic_status == CONFIRMED_DECISION and n.status == "active"]
    pending = [n for n in nodes if is_pending_imported(n, episodes)]
    sections: dict[str, tuple[SummaryItem, ...]] = {
        SECTION_DECISIONS: tuple(_item(n) for n in decisions),
        SECTION_REASONS: tuple(
            SummaryItem(n.node_id, f"{n.text} → {n.superseded_by}") for n in nodes if n.status == "superseded"
        ),
        SECTION_PROGRESS: tuple(
            _item(n) for n in nodes if n.epistemic_status == "implementation_observation" and n.status == "active"
        ),
        SECTION_CONFLICTS: (),
        SECTION_PENDING: tuple(_item(n) for n in pending),
        SECTION_EVIDENCE: tuple(_evidence(n, episodes) for n in [*decisions, *pending]),
    }
    return HandoffSummary(head.project_id, head.snapshot_id, head.version, sections)


def build_summary(store: ColdstartStore, project_id: str) -> HandoffSummary | None:
    """Build the summary of the project's HEAD, or None when it has no snapshot."""
    head = store.get_head(project_id)
    if head is None:
        return None
    episodes = {e.episode_id: e for e in store.list_episodes(project_id)}
    return project_head(head, episodes)


def render_summary(summary: HandoffSummary, limit: int = DEFAULT_RENDER_LIMIT) -> str:
    """Render the summary as text with fixed sections; long sections are folded."""
    lines = [f"# 交接摘要 · 项目 {summary.project_id} · v{summary.version}"]
    for name in SECTION_ORDER:
        items = summary.sections.get(name, ())
        lines += ["", f"## {name}"]
        if name == SECTION_PENDING and items:
            lines.append("来自导入，尚未确认。用 `linkloom import <文件> --confirm [id,...]` 确认。")
        if not items:
            lines.append("未知" if name == SECTION_PROGRESS else "（无）")
            continue
        for item in items[:limit]:
            lines.append(f"- [{item.node_id}] {item.text}")
        if len(items) > limit:
            lines.append(f"- …另有 {len(items) - limit} 条")
    return "\n".join(lines) + "\n"
