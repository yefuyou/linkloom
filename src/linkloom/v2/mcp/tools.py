"""Project-scoped operations and optional synchronous backend contracts."""

import importlib
import json
import re
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any, Literal, Protocol

from pydantic_core import to_jsonable_python

from .. import retrieval, store
from ..models import Episode
from ..retrieval.temporal import _snapshot


class Redactor(Protocol):
    def __call__(self, text: str, /) -> tuple[str, int]: ...


class Collector(Protocol):
    def __call__(self, conn: sqlite3.Connection, *, project_id: str) -> object: ...


class Dream(Protocol):
    def __call__(
        self, conn: sqlite3.Connection, *, project_id: str, runner: object
    ) -> object: ...


class BackendUnavailable(Exception):
    """No compatible backend is installed."""


def _probe(name: str, *modules: str) -> Any:
    for suffix in modules:
        path = f"linkloom.v2.{suffix}"
        try:
            module = importlib.import_module(path)
        except ModuleNotFoundError as exc:
            if exc.name and (path == exc.name or path.startswith(exc.name + ".")):
                continue
            raise
        candidate = getattr(module, name, None)
        if callable(candidate):
            return candidate
    return None


_SECRET = re.compile(
    r"""(?ix)
    (?:password|passwd|api[_-]?key|secret|token)["']?\s*[:=]\s*(?:"[^"]*"|'[^']*'|[^\s,;]+)
    |bearer\s+[^\s,;]+
    |(?:sk-|gh[pousr]_|github_pat_|AKIA|ASIA)[\w-]+
    """
)


def fallback_redact(text: str) -> tuple[str, int]:
    """Best-effort local masking when the redaction package is absent."""
    return _SECRET.subn("[REDACTED]", text)


@dataclass(frozen=True)
class Memory:
    """One binding, rechecked in the database on every operation."""

    path: Path
    project: str
    redactor: Redactor | None = None
    collect_once: Collector | None = None
    run_dream: Dream | None = None
    runner: object = None

    @contextmanager
    def connection(self, *, write: bool = False):
        # Keep reads on one SQLite snapshot. Never initialize a missing store.
        if not self.path.is_file():
            raise FileNotFoundError
        if write:
            db = store.connect(str(self.path))
        else:
            db = sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)
            db.row_factory = sqlite3.Row
        with closing(db):
            if not write:
                db.execute("BEGIN")
            _snapshot(db, self.project, None)
            yield db

    def memory_index(
        self,
        snapshot_id: str | None = None,
        token_budget: int = 2000,
        project_id: str | None = None,
    ) -> dict:
        """Read the budgeted L0 index and startup handoff."""
        with self.connection() as db:
            index = retrieval.load_l0(
                db,
                project_id=self.project,
                snapshot_id=snapshot_id,
                token_budget=token_budget,
            )
            summary = retrieval.render_handoff_summary(
                db, project_id=self.project, snapshot_id=snapshot_id
            )
            return {"index": asdict(index), "handoff_summary": summary}

    def memory_search(
        self,
        query: str,
        entity: str | None = None,
        as_of_valid: str | None = None,
        as_of_recorded: str | None = None,
        include_superseded: bool = False,
        limit: int = 10,
        snapshot_id: str | None = None,
        project_id: str | None = None,
    ) -> dict:
        """Search L1 by keyword, entity and time."""
        with self.connection() as db:
            hits = retrieval.search_l1(
                db,
                query,
                project_id=self.project,
                entity=entity,
                as_of_valid=as_of_valid,
                as_of_recorded=as_of_recorded,
                include_superseded=include_superseded,
                limit=limit,
                snapshot_id=snapshot_id,
            )
            return {"hits": [asdict(hit) for hit in hits]}

    def memory_blame(
        self,
        node_id: str,
        snapshot_id: str | None = None,
        project_id: str | None = None,
    ) -> dict:
        """Trace node versions and their L2 evidence."""
        with self.connection() as db:
            return asdict(
                retrieval.blame(
                    db, node_id, project_id=self.project, snapshot_id=snapshot_id
                )
            )

    def memory_log(
        self, limit: int | None = None, project_id: str | None = None
    ) -> dict:
        """List publications newest first."""
        if limit is not None and limit < 0:
            raise ValueError
        with self.connection() as db:
            rows = db.execute(
                """SELECT version,snapshot_id,parent_snapshot_id,created_at,"trigger",is_head,summary
                FROM memory_snapshots WHERE project_id=? ORDER BY version DESC LIMIT ?""",
                (self.project, limit if limit is not None else -1),
            )
            return {
                "snapshots": [dict(row, is_head=bool(row["is_head"])) for row in rows]
            }

    def memory_diff(
        self,
        from_snapshot: str | None = None,
        to_snapshot: str | None = None,
        project_id: str | None = None,
    ) -> dict:
        """Compare L1 publications and show intervening changes."""
        with self.connection() as db:
            if to_snapshot is None:
                head = store.get_head_snapshot(db, self.project)
                if head is None:
                    raise retrieval.SnapshotNotFoundError("no_head")
                to_snapshot = head.snapshot_id
            end = _snapshot(db, self.project, to_snapshot)
            if from_snapshot is None:
                from_snapshot = end["parent_snapshot_id"]
            start = (
                _snapshot(db, self.project, from_snapshot)
                if from_snapshot is not None
                else None
            )

            def nodes(sid):
                return {
                    row["node_id"]: {
                        k: value for k, value in dict(row).items() if k != "snapshot_id"
                    }
                    for row in db.execute(
                        "SELECT * FROM l1_nodes WHERE project_id=? AND snapshot_id=? ORDER BY node_id",
                        (self.project, sid),
                    )
                }

            before, after = nodes(from_snapshot), nodes(to_snapshot)
            low, high = sorted((start["version"] if start else 0, end["version"]))
            changes = db.execute(
                """SELECT c.* FROM memory_changelog c JOIN memory_snapshots s USING(project_id,snapshot_id)
                WHERE c.project_id=? AND s.version>? AND s.version<=? ORDER BY s.version,c.change_id""",
                (self.project, low, high),
            )
            return {
                "from_snapshot": from_snapshot,
                "to_snapshot": to_snapshot,
                "added": [after[k] for k in after if k not in before],
                "removed": [before[k] for k in before if k not in after],
                "changed": [
                    {"node_id": k, "before": before[k], "after": after[k]}
                    for k in after
                    if k in before and before[k] != after[k]
                ],
                "changelog": [dict(row) for row in changes],
            }

    def memory_record_episode(
        self,
        content: str,
        session_id: str = "",
        actor: Literal["user", "assistant", "tool", "unknown"] = "unknown",
        event_id: str | None = None,
        occurred_at: str | None = None,
        source_path: str | None = None,
        project_id: str | None = None,
    ) -> dict:
        """Redact and append one MCP event."""
        redact = (
            self.redactor
            or _probe("redact", "redaction", "redact", "privacy.redaction")
            or fallback_redact
        )
        clean, count = redact(content)
        identity = json.dumps([session_id, actor, occurred_at, source_path])
        episode = Episode(
            self.project,
            "mcp",
            clean,
            origin="mcp",
            session_id=session_id,
            actor=actor,
            event_id=event_id,
            occurred_at=occurred_at,
            source_path=source_path,
            redaction_count=count,
            file_generation=sha256(identity.encode()).hexdigest(),
        )
        with self.connection(write=True) as db:
            eid = store.append_episode(db, episode)
        return {
            "episode_id": eid,
            "duplicate": eid != episode.episode_id,
            "redaction_count": count,
        }

    def memory_collect(self, project_id: str | None = None) -> dict:
        """Collect once for the bound project."""
        collect = self.collect_once or _probe(
            "collect_once", "collect", "collection", "collector", "collect.service"
        )
        if collect is None:
            raise BackendUnavailable
        with self.connection(write=True) as db:
            return {"result": to_jsonable_python(collect(db, project_id=self.project))}

    def memory_dream(self, project_id: str | None = None) -> dict:
        """Run consolidation and return the dream report."""
        dream = self.run_dream or _probe(
            "run_dream", "dream", "dream.runner", "dream.service"
        )
        if dream is None:
            raise BackendUnavailable
        with self.connection(write=True) as db:
            return {
                "report": to_jsonable_python(
                    dream(db, project_id=self.project, runner=self.runner)
                )
            }
