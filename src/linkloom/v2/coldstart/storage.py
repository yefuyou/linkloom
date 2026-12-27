"""Storage for cold-start import: protocol, in-memory/JSONL stores, #153 adapter.

``ColdstartStore`` is the only surface the importer uses. ``open_store`` returns
the #153 SQLite adapter when ``linkloom.v2.store`` is importable and a local
JSONL store otherwise.

The #153 store hides the unclassified project from snapshot calls (it is
registered ``authorized=0``). The adapter therefore persists unclassified L2
episodes through ``append_episode`` and keeps unclassified snapshots in a local
JSONL sidecar next to the database. Unclassified data is never visible to any
authorized project.
"""

from __future__ import annotations

import importlib
import json
import os
import sqlite3
from dataclasses import asdict, fields, replace
from pathlib import Path
from types import ModuleType
from typing import Any, Protocol, TypeVar
from uuid import uuid4

from .models import (
    UNCLASSIFIED_PROJECT_ID,
    ColdstartError,
    HeadSnapshot,
    ImportedChangelog,
    ImportedEdge,
    ImportedEpisode,
    ImportedL0Entry,
    ImportedNode,
    SnapshotDraft,
    now_iso,
)

T = TypeVar("T")


class ColdstartStore(Protocol):
    """Minimal storage surface used by import and confirm."""

    def ensure_project(self, project_id: str, *, explicit: bool) -> None:
        """Make ``project_id`` writable or raise :class:`ColdstartError`."""

    def has_episode(self, episode: ImportedEpisode) -> bool:
        """Return True if an episode with the same replay identity is stored."""

    def append_episode(self, episode: ImportedEpisode) -> str:
        """Store the episode (idempotent) and return its stored id."""

    def list_episodes(self, project_id: str) -> list[ImportedEpisode]:
        """Return the project's episodes in ingest order."""

    def get_head(self, project_id: str) -> HeadSnapshot | None:
        """Return the project's HEAD snapshot with nodes, edges and L0."""

    def list_snapshots(self, project_id: str) -> list[HeadSnapshot]:
        """Return published snapshots (without nodes), oldest first."""

    def list_changelog(self, project_id: str, snapshot_id: str) -> list[ImportedChangelog]:
        """Return the changelog rows of one snapshot."""

    def publish_snapshot(self, project_id: str, parent_id: str | None, draft: SnapshotDraft) -> str:
        """Publish ``draft`` on top of ``parent_id`` and return the new snapshot id."""

    def close(self) -> None:
        """Release resources."""


def default_home() -> Path:
    """Return ``LINKLOOM_V2_HOME`` or ``~/.linkloom/v2``."""
    return Path(os.getenv("LINKLOOM_V2_HOME") or "~/.linkloom/v2").expanduser()


def _identity(ep: ImportedEpisode) -> tuple[str, str, str, str | None]:
    return (ep.project_id, ep.source, ep.session_id, ep.event_id)


class MemoryStore:
    """In-memory store. Also the base of :class:`FileStore`."""

    def __init__(self) -> None:
        self._episodes: dict[str, list[ImportedEpisode]] = {}
        self._snapshots: dict[str, list[HeadSnapshot]] = {}
        self._changelog: dict[str, tuple[ImportedChangelog, ...]] = {}

    def ensure_project(self, project_id: str, *, explicit: bool) -> None:
        """Accept any non-empty project id."""
        if not project_id:
            raise ColdstartError("project id must not be empty")

    def has_episode(self, episode: ImportedEpisode) -> bool:
        """Check replay identity (project, source, session, event id)."""
        return any(_identity(e) == _identity(episode) for e in self._episodes.get(episode.project_id, []))

    def append_episode(self, episode: ImportedEpisode) -> str:
        """Append unless already stored; return the stored episode id."""
        bucket = self._episodes.setdefault(episode.project_id, [])
        for existing in bucket:
            if _identity(existing) == _identity(episode):
                return existing.episode_id
        bucket.append(replace(episode, ingest_seq=len(bucket) + 1, recorded_at=episode.recorded_at or now_iso()))
        return episode.episode_id

    def list_episodes(self, project_id: str) -> list[ImportedEpisode]:
        """Return episodes of exactly this project."""
        return list(self._episodes.get(project_id, []))

    def get_head(self, project_id: str) -> HeadSnapshot | None:
        """Return the newest snapshot of the project."""
        snaps = self._snapshots.get(project_id)
        return snaps[-1] if snaps else None

    def list_snapshots(self, project_id: str) -> list[HeadSnapshot]:
        """Return snapshots with nodes stripped."""
        return [replace(s, nodes=(), edges=(), l0_entries=()) for s in self._snapshots.get(project_id, [])]

    def list_changelog(self, project_id: str, snapshot_id: str) -> list[ImportedChangelog]:
        """Return the changelog of ``snapshot_id``."""
        return list(self._changelog.get(snapshot_id, ()))

    def publish_snapshot(self, project_id: str, parent_id: str | None, draft: SnapshotDraft) -> str:
        """Publish with compare-and-swap on the parent snapshot."""
        head = self.get_head(project_id)
        if (head.snapshot_id if head else None) != parent_id:
            raise ColdstartError("HEAD changed while publishing; retry")
        snapshot = HeadSnapshot(
            snapshot_id=uuid4().hex,
            project_id=project_id,
            version=head.version + 1 if head else 1,
            trigger=draft.trigger,
            created_at=now_iso(),
            nodes=draft.nodes,
            edges=draft.edges,
            l0_entries=draft.l0_entries,
        )
        self._snapshots.setdefault(project_id, []).append(snapshot)
        self._changelog[snapshot.snapshot_id] = draft.changelog
        return snapshot.snapshot_id

    def close(self) -> None:
        """Nothing to release."""


def _build(cls: type[T], data: dict[str, Any]) -> T:
    names = {f.name for f in fields(cls)}  # type: ignore[arg-type]
    return cls(**{k: v for k, v in data.items() if k in names})


def _node_from_json(data: dict[str, Any]) -> ImportedNode:
    return _build(ImportedNode, {**data, "episode_ids": tuple(data.get("episode_ids", ()))})


class FileStore(MemoryStore):
    """Append-only JSONL store under ``root`` (``episodes.jsonl``, ``snapshots.jsonl``)."""

    def __init__(self, root: Path) -> None:
        super().__init__()
        self.root = Path(root)
        self._load()

    def _load(self) -> None:
        episodes = self.root / "episodes.jsonl"
        if episodes.is_file():
            for line in episodes.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    ep = _build(ImportedEpisode, json.loads(line))
                    self._episodes.setdefault(ep.project_id, []).append(ep)
        snapshots = self.root / "snapshots.jsonl"
        if snapshots.is_file():
            for line in snapshots.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    self._load_snapshot(json.loads(line))

    def _load_snapshot(self, data: dict[str, Any]) -> None:
        snap = data["snapshot"]
        snapshot = HeadSnapshot(
            snapshot_id=snap["snapshot_id"],
            project_id=snap["project_id"],
            version=snap["version"],
            trigger=snap["trigger"],
            created_at=snap["created_at"],
            nodes=tuple(_node_from_json(n) for n in snap["nodes"]),
            edges=tuple(_build(ImportedEdge, e) for e in snap["edges"]),
            l0_entries=tuple(_build(ImportedL0Entry, e) for e in snap["l0_entries"]),
        )
        self._snapshots.setdefault(snapshot.project_id, []).append(snapshot)
        self._changelog[snapshot.snapshot_id] = tuple(_build(ImportedChangelog, c) for c in data["changelog"])

    def _append_line(self, name: str, payload: dict[str, Any]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        with (self.root / name).open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")

    def append_episode(self, episode: ImportedEpisode) -> str:
        """Append to memory and to ``episodes.jsonl`` when new."""
        if self.has_episode(episode):
            return super().append_episode(episode)
        stored = super().append_episode(episode)
        self._append_line("episodes.jsonl", asdict(self._episodes[episode.project_id][-1]))
        return stored

    def publish_snapshot(self, project_id: str, parent_id: str | None, draft: SnapshotDraft) -> str:
        """Publish in memory, then append the snapshot to ``snapshots.jsonl``."""
        sid = super().publish_snapshot(project_id, parent_id, draft)
        head = self.get_head(project_id)
        assert head is not None
        self._append_line(
            "snapshots.jsonl",
            {"snapshot": asdict(head), "changelog": [asdict(c) for c in draft.changelog]},
        )
        return sid


class SqliteStore:
    """Adapter over the #153 modules (``store``, ``models``) given a connection."""

    def __init__(self, store: ModuleType, models: ModuleType, conn: sqlite3.Connection, sidecar: FileStore) -> None:
        self._store = store
        self._models = models
        self._conn = conn
        self._sidecar = sidecar

    @staticmethod
    def _unclassified(project_id: str) -> bool:
        return project_id == UNCLASSIFIED_PROJECT_ID

    def ensure_project(self, project_id: str, *, explicit: bool) -> None:
        """Register an explicitly named, missing project; never revive a revoked one."""
        if self._unclassified(project_id):
            return
        row = self._conn.execute(
            "SELECT authorized, status FROM projects WHERE project_id=?", (project_id,)
        ).fetchone()
        if row is None:
            if not explicit:
                raise ColdstartError(f"project {project_id!r} is not registered")
            self._store.register_project(self._conn, project_id, authorized=True)
        elif not row["authorized"] or row["status"] != "active":
            raise ColdstartError(f"project {project_id!r} is not authorized or was purged")

    def has_episode(self, episode: ImportedEpisode) -> bool:
        """Look up the replay identity directly (also works for the hidden unclassified project)."""
        row = self._conn.execute(
            "SELECT 1 FROM l2_episodes WHERE project_id=? AND source=? AND session_id=? AND event_id=?",
            _identity(episode),
        ).fetchone()
        return row is not None

    def append_episode(self, episode: ImportedEpisode) -> str:
        """Append through #153 ``append_episode``."""
        try:
            return self._store.append_episode(self._conn, self._models.Episode(**asdict(episode)))
        except PermissionError as exc:
            raise ColdstartError(f"project {episode.project_id!r} is not authorized") from exc

    def list_episodes(self, project_id: str) -> list[ImportedEpisode]:
        """Return episodes; empty for the unclassified project (hidden by #153)."""
        return [_build(ImportedEpisode, asdict(e)) for e in self._store.list_episodes(self._conn, project_id)]

    def get_head(self, project_id: str) -> HeadSnapshot | None:
        """Read HEAD with nodes, provenance, edges and L0 entries."""
        if self._unclassified(project_id):
            return self._sidecar.get_head(project_id)
        head = self._store.get_head_snapshot(self._conn, project_id)
        if head is None:
            return None
        scope = (project_id, head.snapshot_id)
        provenance: dict[str, list[str]] = {}
        for row in self._conn.execute(
            "SELECT node_id, episode_id FROM l1_provenance WHERE project_id=? AND snapshot_id=? ORDER BY rowid",
            scope,
        ):
            provenance.setdefault(row["node_id"], []).append(row["episode_id"])
        node_cols = [f.name for f in fields(ImportedNode) if f.name != "episode_ids"]
        nodes = tuple(
            ImportedNode(
                **{c: row[c] for c in node_cols} | {"in_l0": bool(row["in_l0"])},
                episode_ids=tuple(provenance.get(row["node_id"], ())),
            )
            for row in self._conn.execute(
                "SELECT * FROM l1_nodes WHERE project_id=? AND snapshot_id=? ORDER BY rowid", scope
            )
        )
        edges = tuple(
            _build(ImportedEdge, dict(row))
            for row in self._conn.execute(
                "SELECT * FROM l1_edges WHERE project_id=? AND snapshot_id=? ORDER BY rowid", scope
            )
        )
        l0 = tuple(
            _build(ImportedL0Entry, dict(row))
            for row in self._conn.execute(
                "SELECT * FROM l0_hot_index WHERE project_id=? AND snapshot_id=? ORDER BY position", scope
            )
        )
        return HeadSnapshot(
            snapshot_id=head.snapshot_id,
            project_id=project_id,
            version=head.version,
            trigger=head.trigger,
            created_at=head.created_at,
            nodes=nodes,
            edges=edges,
            l0_entries=l0,
        )

    def list_snapshots(self, project_id: str) -> list[HeadSnapshot]:
        """Return snapshots oldest first (nodes omitted)."""
        if self._unclassified(project_id):
            return self._sidecar.list_snapshots(project_id)
        rows = self._conn.execute(
            'SELECT snapshot_id, version, "trigger", created_at FROM memory_snapshots '
            "WHERE project_id=? ORDER BY version",
            (project_id,),
        )
        return [HeadSnapshot(r["snapshot_id"], project_id, r["version"], r["trigger"], r["created_at"]) for r in rows]

    def list_changelog(self, project_id: str, snapshot_id: str) -> list[ImportedChangelog]:
        """Return changelog rows of a snapshot."""
        if self._unclassified(project_id):
            return self._sidecar.list_changelog(project_id, snapshot_id)
        rows = self._conn.execute(
            "SELECT * FROM memory_changelog WHERE project_id=? AND snapshot_id=? ORDER BY rowid",
            (project_id, snapshot_id),
        )
        cols = [f.name for f in fields(ImportedChangelog)]
        return [ImportedChangelog(**{c: row[c] for c in cols}) for row in rows]

    def publish_snapshot(self, project_id: str, parent_id: str | None, draft: SnapshotDraft) -> str:
        """Publish through #153 ``create_snapshot`` (sidecar for unclassified)."""
        if self._unclassified(project_id):
            return self._sidecar.publish_snapshot(project_id, parent_id, draft)
        m = self._models
        try:
            return self._store.create_snapshot(
                self._conn,
                project_id,
                parent_id,
                draft.trigger,
                [m.Node(**asdict(n)) for n in draft.nodes],
                [m.Edge(**asdict(e)) for e in draft.edges],
                [m.L0Entry(**asdict(e)) for e in draft.l0_entries],
                [m.ChangelogEntry(**asdict(c)) for c in draft.changelog],
            )
        except PermissionError as exc:
            raise ColdstartError(f"project {project_id!r} is not authorized") from exc
        except self._store.StaleParentError as exc:
            raise ColdstartError("HEAD changed while publishing; retry") from exc

    def close(self) -> None:
        """Close the SQLite connection."""
        self._conn.close()


def open_sqlite_store(store: ModuleType, models: ModuleType, db_path: Path) -> SqliteStore:
    """Connect, migrate and wrap the #153 modules."""
    conn = store.connect(str(db_path))
    store.init_db(conn)
    return SqliteStore(store, models, conn, FileStore(Path(db_path).parent / "coldstart"))


def open_store(home: Path | None = None) -> ColdstartStore:
    """Open the #153 store if importable, else a local JSONL store under ``home``."""
    root = Path(home) if home else default_home()
    try:
        store = importlib.import_module("linkloom.v2.store")
        models = importlib.import_module("linkloom.v2.models")
    except ImportError:
        return FileStore(root)
    db = Path(os.getenv("LINKLOOM_V2_DB") or root / "memory.db").expanduser()
    return open_sqlite_store(store, models, db)
