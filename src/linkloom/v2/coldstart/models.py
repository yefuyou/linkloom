"""Standalone data types for cold-start import.

The record types mirror the field names of the #153 storage models
(``Episode``, ``Node``, ``Edge``, ``L0Entry``, ``ChangelogEntry``) so an adapter
can convert with ``Model(**dataclasses.asdict(record))``. They do not import
``linkloom.v2.models``; the cold-start path therefore works before #153 lands.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import UTC, datetime

UNCLASSIFIED_PROJECT_ID = "__unclassified__"
L0_TOKEN_BUDGET = 2000

SOURCE_IMPORT = "import"
ORIGIN_IMPORT = "import"
ACTOR_UNKNOWN = "unknown"
TRIGGER_IMPORT = "import"

UNVERIFIED = "unverified"
CONFIRMED_DECISION = "confirmed_decision"

#: Session ids double as a queryable flag on L2 episodes (no metadata column exists).
SESSION_OK = "import"
SESSION_PARSE_FAILED = "import:parse_failed"

#: Node ``predicate`` marking a node as created by cold-start import.
PREDICATE_IMPORTED = "imported_from"


def now_iso() -> str:
    """Return the current UTC time as an ISO 8601 string."""
    return datetime.now(UTC).isoformat()


def sha256_hex(text: str) -> str:
    """Return the SHA-256 hex digest of ``text`` encoded as UTF-8."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class ImportedEpisode:
    """One redacted L2 event (field-compatible with #153 ``Episode``)."""

    project_id: str
    content: str
    content_hash: str
    episode_id: str
    event_id: str
    source: str = SOURCE_IMPORT
    origin: str = ORIGIN_IMPORT
    actor: str = ACTOR_UNKNOWN
    session_id: str = SESSION_OK
    source_path: str | None = None
    line_start: int | None = None
    line_end: int | None = None
    occurred_at: str | None = None
    recorded_at: str | None = None
    redaction_count: int = 0
    file_generation: str | None = None
    record_offset: int | None = None
    run_id: str | None = None
    ingest_seq: int | None = None


@dataclass(frozen=True)
class ImportedNode:
    """One L1 node (field-compatible with #153 ``Node``)."""

    node_id: str
    text: str
    kind: str = "fact"
    epistemic_status: str = UNVERIFIED
    code_ref_json: str | None = None
    subject: str = ""
    predicate: str = ""
    object: str = ""
    valid_from: str | None = None
    valid_to: str | None = None
    recorded_at: str = ""
    superseded_by: str | None = None
    status: str = "active"
    pin_scope: str = "none"
    heat: float = 0
    in_l0: bool = False
    episode_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class ImportedEdge:
    """Directed relation between two nodes of one snapshot."""

    src_node_id: str
    dst_node_id: str
    relation: str
    edge_id: str
    recorded_at: str = ""


@dataclass(frozen=True)
class ImportedL0Entry:
    """One ordered L0 hot-index entry. ``section`` is profile, active or directory."""

    node_id: str
    section: str
    text: str
    token_estimate: int
    position: int
    entry_id: str


@dataclass(frozen=True)
class ImportedChangelog:
    """One changelog row of a snapshot."""

    action: str
    node_id: str | None
    reason: str
    change_id: str
    before_json: str | None = None
    after_json: str | None = None
    episode_ids_json: str = "[]"


@dataclass(frozen=True)
class SnapshotDraft:
    """Everything a store needs to publish a snapshot; the store assigns id and version."""

    trigger: str
    nodes: tuple[ImportedNode, ...]
    edges: tuple[ImportedEdge, ...]
    l0_entries: tuple[ImportedL0Entry, ...]
    changelog: tuple[ImportedChangelog, ...]
    summary: str = ""


@dataclass(frozen=True)
class HeadSnapshot:
    """A published snapshot read back from a store."""

    snapshot_id: str
    project_id: str
    version: int
    trigger: str
    created_at: str
    nodes: tuple[ImportedNode, ...] = ()
    edges: tuple[ImportedEdge, ...] = ()
    l0_entries: tuple[ImportedL0Entry, ...] = ()


@dataclass(frozen=True)
class ParsedItem:
    """One memory item extracted from an export."""

    content: str
    section: str
    kind: str
    raw: str
    line_start: int
    line_end: int
    time_text: str = ""
    still_valid: str = "unknown"
    source_note: str = ""
    notes: tuple[str, ...] = ()
    valid_from: str | None = None

    def display_text(self) -> str:
        """Return the content plus a compact annotation of the known metadata."""
        parts: list[str] = []
        if self.time_text:
            parts.append(f"time: {self.time_text}")
        if self.still_valid != "unknown":
            parts.append(f"valid: {self.still_valid}")
        if self.source_note:
            parts.append(f"source: {self.source_note}")
        parts.extend(self.notes)
        return f"{self.content} [{'; '.join(parts)}]" if parts else self.content


@dataclass(frozen=True)
class ParseFailure:
    """A fragment that could not become a memory item. It is stored raw, never dropped."""

    raw: str
    line_start: int
    line_end: int
    reason: str


@dataclass(frozen=True)
class ParseResult:
    """Output of :func:`linkloom.v2.coldstart.parser.parse_export`."""

    items: tuple[ParsedItem, ...]
    failures: tuple[ParseFailure, ...]
    warnings: tuple[str, ...]
    format: str
    skipped_placeholders: int = 0


@dataclass
class ImportReport:
    """Outcome of one import run. Holds only redacted text."""

    project_id: str
    source: str
    dry_run: bool
    format: str = ""
    items: list[ParsedItem] = field(default_factory=list)
    failures: list[ParseFailure] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    skipped_placeholders: int = 0
    redaction_count: int = 0
    episodes_created: int = 0
    episodes_existing: int = 0
    nodes_created: int = 0
    changelog_added: int = 0
    snapshot_id: str | None = None
    snapshot_skipped_reason: str | None = None
    l0_tokens: int = 0
    l0_text: str = ""


class ColdstartError(Exception):
    """A user-facing cold-start failure (bad project, stale HEAD, unknown node ids)."""
