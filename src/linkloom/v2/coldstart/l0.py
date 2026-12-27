"""Deterministic initial L0 (hot index) builder with a hard token budget.

Order: confirmed decisions, active projects, profile, then a directory with a
pointer to the pending-imported section. Unverified imported items are always
labelled "[待确认]" and are never placed in the decisions position.
Truncation is deterministic: entries are added in order until the next one
would exceed the budget; the rest are folded into one "另有 N 条" line.
"""

from __future__ import annotations

from dataclasses import replace

from .models import (
    CONFIRMED_DECISION,
    L0_TOKEN_BUDGET,
    ImportedL0Entry,
    ImportedNode,
    sha256_hex,
)
from .summary import SECTION_PENDING, is_pending_imported
from .tokens import count_tokens, truncate_to_tokens

ENTRY_TOKEN_CAP = 300
_TITLE = "# L0 记忆索引（冷启动导入）"
_HEADINGS = {"profile": "## 画像", "active": "## 活跃项目与当前决定", "directory": "## 目录"}
_KIND_LABELS = {
    "profile": "画像",
    "preference": "偏好",
    "project_state": "项目",
    "code_decision": "决定类条目",
    "idea": "想法",
    "fact": "事实与时间线",
}


def render_l0(entries: tuple[ImportedL0Entry, ...] | list[ImportedL0Entry]) -> str:
    """Render entries grouped by section; this is the text the budget applies to."""
    lines = [_TITLE]
    for section, heading in _HEADINGS.items():
        group = [e for e in entries if e.section == section]
        if group:
            lines.append(heading)
            lines.extend(f"- {e.text}" for e in sorted(group, key=lambda e: e.position))
    return "\n".join(lines)


def _entry(project_id: str, node: ImportedNode, section: str, text: str, position: int) -> ImportedL0Entry:
    text = truncate_to_tokens(text, ENTRY_TOKEN_CAP)
    digest = sha256_hex(f"{project_id}\0{node.node_id}\0{section}\0{text}")[:24]
    return ImportedL0Entry(node.node_id, section, text, count_tokens(text), position, f"l0_{digest}")


def _directory(nodes: list[ImportedNode]) -> list[tuple[ImportedNode, str]]:
    lines: list[tuple[ImportedNode, str]] = []
    pending = [n for n in nodes if is_pending_imported(n)]
    if pending:
        lines.append((pending[0], f"待确认迁移记忆：{len(pending)} 条，见交接摘要「{SECTION_PENDING}」分区"))
    for kind, label in _KIND_LABELS.items():
        of_kind = [n for n in nodes if n.kind == kind]
        if of_kind:
            lines.append((of_kind[0], f"{label}：{len(of_kind)} 条 → memory_index"))
    return lines


def _label(node: ImportedNode) -> str:
    return f"[待确认] {node.text}" if is_pending_imported(node) else node.text


def build_l0(
    project_id: str, nodes: tuple[ImportedNode, ...], budget: int = L0_TOKEN_BUDGET
) -> tuple[ImportedL0Entry, ...]:
    """Build L0 entries for ``nodes`` so that ``render_l0`` fits ``budget`` tokens."""
    active = [n for n in nodes if n.status == "active"]
    if not active:
        return ()
    decisions = [n for n in active if n.epistemic_status == CONFIRMED_DECISION]
    projects = [n for n in active if n.kind == "project_state" and n not in decisions]
    profile = [n for n in active if n.kind == "profile" and n not in decisions]
    candidates = [("active", n) for n in decisions + projects] + [("profile", n) for n in profile]
    directory = _directory(active)

    def assemble(chosen: list[tuple[str, ImportedNode]]) -> list[ImportedL0Entry]:
        folded = len(candidates) - len(chosen)
        lines = list(directory)
        if folded:
            lines.append((active[0], f"另有 {folded} 条未列入 L0，可通过 memory_index 或检索展开"))
        entries = [_entry(project_id, n, s, _label(n), i) for i, (s, n) in enumerate(chosen)]
        base = len(entries)
        entries += [_entry(project_id, n, "directory", t, base + i) for i, (n, t) in enumerate(lines)]
        return entries

    chosen: list[tuple[str, ImportedNode]] = []
    for cand in candidates:
        if count_tokens(render_l0(assemble([*chosen, cand]))) > budget:
            break
        chosen.append(cand)
    while chosen and count_tokens(render_l0(assemble(chosen))) > budget:
        chosen.pop()
    return tuple(assemble(chosen))


def mark_in_l0(nodes: tuple[ImportedNode, ...], entries: tuple[ImportedL0Entry, ...]) -> tuple[ImportedNode, ...]:
    """Set ``in_l0`` on nodes that have a profile/active entry."""
    listed = {e.node_id for e in entries if e.section in ("profile", "active")}
    return tuple(replace(n, in_l0=n.node_id in listed) for n in nodes)
