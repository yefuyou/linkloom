"""Episode sinks. The collector only needs ``append(episode) -> bool``."""

from __future__ import annotations

import dataclasses
import hashlib
import importlib
import json
from pathlib import Path
from typing import Any, Protocol

EPISODE_FIELDS = (
    "episode_id", "project_id", "source", "session_id", "source_path", "line_start", "line_end",
    "content", "content_hash", "occurred_at", "recorded_at", "redaction_count", "actor", "origin",
    "event_id", "file_generation", "record_offset", "run_id",
)  # fmt: skip


class EpisodeSink(Protocol):
    def append(self, episode: dict[str, Any]) -> bool:
        """Store the episode. Return True if newly written, False if it was a duplicate."""
        ...


def dedup_key(ep: dict[str, Any]) -> tuple[Any, ...]:
    """#153 idempotency key. Never the bare content hash."""
    if ep.get("event_id"):
        return ("event", ep["project_id"], ep["source"], ep["session_id"], ep["event_id"])
    return (
        # source_path scopes (file_generation, record_offset) to one file, so identical
        # text at the same offset in two different files stays two distinct events.
        "offset", ep["project_id"], ep["source"], ep.get("source_path"), ep["file_generation"],
        ep["record_offset"], ep["content_hash"],
    )  # fmt: skip


def make_episode_id(key: tuple[Any, ...]) -> str:
    digest = hashlib.sha256(json.dumps(key, ensure_ascii=False).encode("utf-8")).hexdigest()
    return "ep_" + digest[:32]


class MemorySink:
    """In-memory sink (tests, dry runs)."""

    def __init__(self) -> None:
        self.episodes: list[dict[str, Any]] = []
        self._keys: set[tuple[Any, ...]] = set()

    def append(self, episode: dict[str, Any]) -> bool:
        key = dedup_key(episode)
        if key in self._keys:
            return False
        self._keys.add(key)
        self.episodes.append(dict(episode))
        return True


class JsonlSink(MemorySink):
    """Append-only JSONL fallback used until the SQLite store (#153) is merged."""

    def __init__(self, path: Path) -> None:
        super().__init__()
        self.path = Path(path)
        if self.path.is_file():
            with self.path.open("r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if line:
                        self._keys.add(dedup_key(json.loads(line)))

    def append(self, episode: dict[str, Any]) -> bool:
        key = dedup_key(episode)
        if key in self._keys:
            return False
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(episode, ensure_ascii=False, sort_keys=True) + "\n")
        self._keys.add(key)
        return True


class StoreSink:
    """Adapter for ``linkloom.v2.store`` (#153): connect / init_db / append_episode."""

    def __init__(self, store: Any, models: Any, db_path: str | None = None) -> None:
        self._store = store
        self._episode_cls = models.Episode
        self._conn = store.connect(db_path)
        store.init_db(self._conn)

    def _count(self) -> int:
        return int(self._conn.execute("SELECT COUNT(*) FROM l2_episodes").fetchone()[0])

    def append(self, episode: dict[str, Any]) -> bool:
        names = {f.name for f in dataclasses.fields(self._episode_cls)}
        obj = self._episode_cls(**{k: v for k, v in episode.items() if k in names})
        before = self._count()
        self._store.append_episode(self._conn, obj)
        return self._count() > before

    def close(self) -> None:
        self._conn.close()


def default_sink(home: Path) -> EpisodeSink:
    """Real store when ``linkloom.v2.store`` + ``models`` exist, else a JSONL file in ``home``."""
    try:
        store = importlib.import_module("linkloom.v2.store")
        models = importlib.import_module("linkloom.v2.models")
        if hasattr(models, "Episode") and dataclasses.is_dataclass(models.Episode):
            return StoreSink(store, models)
    except ImportError:
        pass
    return JsonlSink(Path(home) / "collected_episodes.jsonl")
