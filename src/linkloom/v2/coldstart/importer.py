"""Import pipeline: redact, parse, persist L2, publish the initial snapshot, confirm.

Order matters. The whole input is redacted first, so parsing, hashing, L2
content, node text, L0, changelog, summary and report only ever see redacted
text. Line numbers therefore refer to the redacted text (a redacted multi-line
private key collapses to one line).
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace

from .l0 import build_l0, mark_in_l0, render_l0
from .models import (
    ACTOR_UNKNOWN,
    CONFIRMED_DECISION,
    ORIGIN_IMPORT,
    PREDICATE_IMPORTED,
    SESSION_OK,
    SESSION_PARSE_FAILED,
    SOURCE_IMPORT,
    TRIGGER_IMPORT,
    UNCLASSIFIED_PROJECT_ID,
    UNVERIFIED,
    ColdstartError,
    ImportedChangelog,
    ImportedEpisode,
    ImportedNode,
    ImportReport,
    ParsedItem,
    SnapshotDraft,
    now_iso,
    sha256_hex,
)
from .parser import parse_export
from .redaction import redact_secrets
from .storage import ColdstartStore
from .summary import is_pending_imported
from .tokens import count_tokens

Clock = Callable[[], str]
FAILED_SECTION = "parse_failed"


@dataclass(frozen=True)
class PlannedRecord:
    """An episode to write and, for parsed items, the item behind it."""

    episode: ImportedEpisode
    item: ParsedItem | None


@dataclass(frozen=True)
class ConfirmResult:
    """Outcome of :func:`confirm_imported`."""

    snapshot_id: str | None
    confirmed: tuple[str, ...]
    unchanged: tuple[str, ...]


def _digest(*parts: str) -> str:
    return sha256_hex("\0".join(parts))


def plan_import(
    text: str, *, source: str, project_id: str, source_name: str | None, recorded_at: str
) -> tuple[ImportReport, list[PlannedRecord]]:
    """Redact and parse ``text``; return a report skeleton and the planned L2 records.

    Event ids derive from (section, redacted content hash, occurrence number), so
    replays and partially edited re-imports never duplicate unchanged items.
    """
    redacted = redact_secrets(text)
    parsed = parse_export(redacted.text)
    report = ImportReport(
        project_id=project_id,
        source=source,
        dry_run=False,
        format=parsed.format,
        items=list(parsed.items),
        failures=list(parsed.failures),
        warnings=list(parsed.warnings),
        skipped_placeholders=parsed.skipped_placeholders,
        redaction_count=redacted.total,
    )
    entries: list[tuple[int, str, str, ParsedItem | None, int]] = [
        (i.line_start, i.section, i.raw, i, i.line_end) for i in parsed.items
    ] + [(f.line_start, FAILED_SECTION, f.raw, None, f.line_end) for f in parsed.failures]
    seen: dict[tuple[str, str], int] = {}
    records: list[PlannedRecord] = []
    for start, section, raw, item, end in sorted(entries, key=lambda e: (e[0], e[1])):
        content_hash = sha256_hex(raw)
        nth = seen[(section, content_hash)] = seen.get((section, content_hash), -1) + 1
        base = _digest(section, content_hash)[:32]
        event_id = f"imp_{base}" + (f"~{nth}" if nth else "")
        episode = ImportedEpisode(
            project_id=project_id,
            content=raw,
            content_hash=content_hash,
            episode_id="ep_" + _digest(project_id, event_id)[:32],
            event_id=event_id,
            source=SOURCE_IMPORT,
            origin=ORIGIN_IMPORT,
            actor=ACTOR_UNKNOWN,
            session_id=SESSION_OK if item else SESSION_PARSE_FAILED,
            source_path=source_name,
            line_start=start,
            line_end=end,
            occurred_at=item.valid_from if item else None,
            recorded_at=recorded_at,
            redaction_count=raw.count("[REDACTED"),
            record_offset=start,
        )
        records.append(PlannedRecord(episode, item))
    return report, records


def preview_import(text: str, *, source: str = "other", project_id: str | None = None) -> ImportReport:
    """Dry run: parse and redact only. Touches no storage."""
    report, _records = plan_import(
        text, source=source, project_id=project_id or UNCLASSIFIED_PROJECT_ID, source_name=None, recorded_at=""
    )
    report.dry_run = True
    return report


def _node_for(record: PlannedRecord, episode_id: str, source: str, recorded_at: str) -> ImportedNode:
    item = record.item
    assert item is not None
    event_id = record.episode.event_id or ""
    return ImportedNode(
        node_id="nd_" + event_id[4:],
        text=item.display_text(),
        kind=item.kind,
        epistemic_status=UNVERIFIED,
        subject=item.section,
        predicate=PREDICATE_IMPORTED,
        object=source,
        valid_from=item.valid_from,
        recorded_at=recorded_at,
        episode_ids=(episode_id,),
    )


def _add_entry(project_id: str, node: ImportedNode) -> ImportedChangelog:
    after = {
        "node_id": node.node_id,
        "kind": node.kind,
        "epistemic_status": node.epistemic_status,
        "text": node.text,
        "valid_from": node.valid_from,
    }
    return ImportedChangelog(
        action="ADD",
        node_id=node.node_id,
        reason="cold-start import",
        change_id="chg_" + _digest(project_id, node.node_id, "ADD")[:24],
        after_json=json.dumps(after, ensure_ascii=False, sort_keys=True),
        episode_ids_json=json.dumps(list(node.episode_ids)),
    )


def run_import(
    store: ColdstartStore,
    text: str,
    *,
    source: str = "other",
    project_id: str | None = None,
    source_name: str | None = None,
    clock: Clock = now_iso,
) -> ImportReport:
    """Import ``text`` into ``store``.

    Always appends L2 episodes (idempotent). Without a HEAD it publishes the
    initial ``import`` snapshot. On top of an ``import`` HEAD it publishes a new
    snapshot only when the export brings nodes not yet in HEAD, carrying every
    existing node over unchanged. A HEAD from another trigger (e.g. Dreaming)
    is never replaced. Raises :class:`ColdstartError` for unusable projects.
    """
    pid = project_id or UNCLASSIFIED_PROJECT_ID
    recorded_at = clock()
    report, records = plan_import(text, source=source, project_id=pid, source_name=source_name, recorded_at=recorded_at)
    store.ensure_project(pid, explicit=project_id is not None)

    stored_ids: dict[str, str] = {}
    for record in records:
        existed = store.has_episode(record.episode)
        stored_ids[record.episode.episode_id] = store.append_episode(record.episode)
        if existed:
            report.episodes_existing += 1
        else:
            report.episodes_created += 1

    nodes = tuple(
        _node_for(r, stored_ids[r.episode.episode_id], source, recorded_at) for r in records if r.item is not None
    )
    head = store.get_head(pid)
    if head is not None and head.trigger != TRIGGER_IMPORT:
        report.snapshot_skipped_reason = "head_exists"  # never overwrite e.g. Dreaming output
        return report
    known = {n.node_id for n in head.nodes} if head else set()
    new_nodes = tuple(n for n in nodes if n.node_id not in known)
    if not new_nodes:
        report.snapshot_skipped_reason = "no_new_items" if head else "no_items"
        return report
    all_nodes = (*head.nodes, *new_nodes) if head else new_nodes
    entries = build_l0(pid, all_nodes)
    draft = SnapshotDraft(
        trigger=TRIGGER_IMPORT,
        nodes=mark_in_l0(all_nodes, entries),
        edges=head.edges if head else (),
        l0_entries=entries,
        changelog=tuple(_add_entry(pid, n) for n in new_nodes),
        summary=f"cold-start import: {len(new_nodes)} new items",
    )
    report.snapshot_id = store.publish_snapshot(pid, head.snapshot_id if head else None, draft)
    report.nodes_created = len(new_nodes)
    report.changelog_added = len(draft.changelog)
    report.l0_text = render_l0(entries)
    report.l0_tokens = count_tokens(report.l0_text)
    return report


def confirm_imported(
    store: ColdstartStore,
    project_id: str | None,
    node_ids: Iterable[str] | None = None,

) -> ConfirmResult:
    """Promote pending imported nodes to ``confirmed_decision`` in a new snapshot.

    ``node_ids=None`` confirms every pending imported node of the project's HEAD;
    otherwise only the given ids. Ids that exist but are not pending are reported
    as ``unchanged``; unknown ids raise :class:`ColdstartError` and nothing is
    published. Calling again with nothing left to confirm publishes nothing.
    """
    pid = project_id or UNCLASSIFIED_PROJECT_ID
    head = store.get_head(pid)
    if head is None:
        raise ColdstartError(f"project {pid!r} has no snapshot to confirm")
    wanted = None if node_ids is None else list(dict.fromkeys(node_ids))
    known = {n.node_id for n in head.nodes}
    if wanted is not None and (missing := [i for i in wanted if i not in known]):
        raise ColdstartError("unknown node id(s): " + ", ".join(missing))
    episodes = {e.episode_id: e for e in store.list_episodes(pid)}
    pending = [n for n in head.nodes if is_pending_imported(n, episodes)]
    targets = [n.node_id for n in pending if wanted is None or n.node_id in wanted]
    unchanged = tuple(i for i in (wanted or []) if i not in targets)
    if not targets:
        return ConfirmResult(None, (), unchanged)

    chosen = set(targets)
    nodes = tuple(replace(n, epistemic_status=CONFIRMED_DECISION) if n.node_id in chosen else n for n in head.nodes)
    entries = head.l0_entries
    if head.trigger == TRIGGER_IMPORT:
        entries = build_l0(pid, nodes)
        nodes = mark_in_l0(nodes, entries)
    changelog = tuple(
        ImportedChangelog(
            action="PROMOTE",
            node_id=n.node_id,
            reason="user confirmed imported item",
            change_id="chg_" + _digest(pid, head.snapshot_id, n.node_id, "PROMOTE")[:24],
            before_json=json.dumps({"epistemic_status": UNVERIFIED}),
            after_json=json.dumps({"epistemic_status": CONFIRMED_DECISION}),
            episode_ids_json=json.dumps(list(n.episode_ids)),
        )
        for n in head.nodes
        if n.node_id in chosen
    )
    draft = SnapshotDraft(
        trigger=TRIGGER_IMPORT,
        nodes=nodes,
        edges=head.edges,
        l0_entries=entries,
        changelog=changelog,
        summary=f"confirmed {len(targets)} imported items",
    )
    return ConfirmResult(store.publish_snapshot(pid, head.snapshot_id, draft), tuple(targets), unchanged)
