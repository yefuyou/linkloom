"""Per-file incremental offset state (path, identity, byte offset, last line, generation)."""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

PREFIX_BYTES = 256


@dataclass
class FileState:
    path: str
    identity: str = ""  # "dev:ino"; empty when the platform gives no usable id
    byte_offset: int = 0  # end of the last complete line processed
    last_line: int = 0
    file_generation: int = 0  # incremented on truncation / rotation
    prefix_len: int = 0
    prefix_sha256: str = ""
    context: dict[str, Any] = field(default_factory=dict)  # parser context (session, cwd, ...)


def file_identity(st: os.stat_result) -> str:
    """Inode / file id. ``st_ino == 0`` means unavailable, so identity is not compared."""
    return f"{st.st_dev}:{st.st_ino}" if st.st_ino else ""


def prefix_digest(head: bytes) -> str:
    return hashlib.sha256(head).hexdigest()


def detect_reset(state: FileState, st: os.stat_result, head: bytes) -> str | None:
    """Why the file must be re-read from byte 0, or None. ``head`` = first prefix_len bytes."""
    ident = file_identity(st)
    if ident and state.identity and ident != state.identity:
        return "rotated"
    if st.st_size < state.byte_offset:
        return "truncated"
    if state.prefix_len and prefix_digest(head) != state.prefix_sha256:
        return "prefix_changed"
    return None


class OffsetStore:
    """JSON-backed offset state, saved atomically."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.files: dict[str, FileState] = {}
        self.internal_sessions: set[str] = set()
        self._load()

    def _load(self) -> None:
        if not self.path.is_file():
            return
        try:
            with self.path.open("r", encoding="utf-8") as fh:
                data = json.load(fh)
            for key, raw in data.get("files", {}).items():
                self.files[key] = FileState(**raw)
            self.internal_sessions = set(data.get("internal_sessions", []))
        except (ValueError, TypeError, OSError):
            # Corrupt state: start over; dedup keeps the re-scan idempotent.
            self.files, self.internal_sessions = {}, set()

    @staticmethod
    def key(path: Path) -> str:
        return os.path.normcase(str(path))

    def get(self, path: Path) -> FileState | None:
        return self.files.get(self.key(path))

    def put(self, state: FileState) -> None:
        self.files[self.key(Path(state.path))] = state

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 1,
            "files": {k: asdict(v) for k, v in self.files.items()},
            "internal_sessions": sorted(self.internal_sessions),
        }
        tmp = self.path.with_name(self.path.name + ".tmp")
        with tmp.open("w", encoding="utf-8", newline="\n") as fh:
            json.dump(payload, fh, ensure_ascii=False, sort_keys=True)
        os.replace(tmp, self.path)
