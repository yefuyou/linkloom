"""Snapshot inputs inherit project and snapshot identity from publication."""

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal
from uuid import uuid4


def now() -> str:
    """Return an ISO 8601 timestamp in UTC."""
    return datetime.now(UTC).isoformat()


def new_id() -> str:
    """Generate an opaque record identifier."""
    return uuid4().hex


@dataclass(frozen=True)
class Episode:
    """Redacted append-only event. Storage assigns the per-project ingest sequence."""

    project_id: str | None
    source: str
    content: str
    episode_id: str = field(default_factory=new_id)
    session_id: str = ""
    source_path: str | None = None
    line_start: int | None = None
    line_end: int | None = None
    content_hash: str | None = None
    occurred_at: str | None = None
    recorded_at: str | None = None
    redaction_count: int = 0
    actor: str = "unknown"
    origin: str = ""
    event_id: str | None = None
    file_generation: str | None = None
    record_offset: int | None = None
    run_id: str | None = None
    ingest_seq: int | None = None


@dataclass(frozen=True)
class Node:
    """L1 fact. Both l1 and l0 protect it from overwrite. Only l0 requests L0 pinning."""

    node_id: str
    text: str
    kind: str = "fact"
    epistemic_status: str = "unverified"
    code_ref_json: str | None = None
    subject: str = ""
    predicate: str = ""
    object: str = ""
    valid_from: str | None = None
    valid_to: str | None = None
    recorded_at: str = field(default_factory=now)
    superseded_by: str | None = None
    status: str = "active"
    pin_scope: Literal["none", "l1", "l0"] = "none"
    heat: float = 0
    in_l0: bool = False
    episode_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class Edge:
    """Directed relation between nodes in one snapshot."""

    src_node_id: str
    dst_node_id: str
    relation: str
    edge_id: str = field(default_factory=new_id)
    recorded_at: str = field(default_factory=now)


@dataclass(frozen=True)
class L0Entry:
    """Ordered hot-index entry referencing a node in this snapshot."""

    node_id: str
    section: str
    text: str
    token_estimate: int
    position: int
    entry_id: str = field(default_factory=new_id)


@dataclass(frozen=True)
class ChangelogEntry:
    """One publication decision and its supporting evidence."""

    action: str
    node_id: str | None = None
    before_json: str | None = None
    after_json: str | None = None
    reason: str = ""
    episode_ids_json: str = "[]"
    change_id: str = field(default_factory=new_id)


@dataclass(frozen=True)
class Snapshot:
    """Published project version with its parent and current HEAD flag."""

    snapshot_id: str
    project_id: str
    version: int
    parent_snapshot_id: str | None
    created_at: str
    trigger: str
    dream_run_id: str | None
    is_head: bool
    summary: str
