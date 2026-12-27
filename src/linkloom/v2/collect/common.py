"""Shared types and helpers for the v2 collectors."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import PurePath
from typing import Any

UNCLASSIFIED_PROJECT_ID = "__unclassified__"

SOURCE_CLAUDE = "claude_code"
SOURCE_CODEX = "codex"
SOURCE_DROPIN = "dropin"
ALL_SOURCES = (SOURCE_CLAUDE, SOURCE_CODEX, SOURCE_DROPIN)

ORIGIN_CLI_JSONL = "cli_jsonl"
ORIGIN_DROPIN = "dropin"

ACTORS = ("user", "assistant", "tool", "unknown")

INTERNAL_RUN_ID_ENV = "LINKLOOM_V2_INTERNAL_RUN_ID"

# Marker an internal Dream CLI call embeds in its prompt (assumption, see docs of the module).
_INTERNAL_MARKER = re.compile(
    r"(?:linkloom-internal-run:|LINKLOOM_V2_INTERNAL_RUN_ID=)\s*([A-Za-z0-9_.-]+)"
)
_RUN_ID_KEYS = ("run_id", "linkloom_run_id", "linkloom_internal_run_id")


@dataclass
class ParsedRecord:
    """One log record reduced to what L2 needs (text is NOT yet redacted)."""

    actor: str
    text: str
    occurred_at: str | None = None
    event_id: str | None = None
    session_id: str | None = None
    cwd: str | None = None
    run_id: str | None = None
    internal: bool = False
    limit: int | None = None  # truncate AFTER redaction
    extra: dict[str, Any] = field(default_factory=dict)


def normalize_actor(role: Any) -> str:
    """Map a role to an actor. Unrecognised roles stay ``unknown`` (never guessed)."""
    if isinstance(role, str) and role in ("user", "assistant", "tool"):
        return role
    return "unknown"


def find_run_id(*objs: Any) -> str | None:
    for obj in objs:
        if isinstance(obj, dict):
            for key in _RUN_ID_KEYS:
                value = obj.get(key)
                if isinstance(value, str) and value:
                    return value
    return None


def has_internal_flag(*objs: Any) -> bool:
    for obj in objs:
        if isinstance(obj, dict) and (
            obj.get("linkloom_internal") is True or obj.get("origin") == "linkloom_internal"
        ):
            return True
    return False


def marker_run_id(text: str) -> str | None:
    match = _INTERNAL_MARKER.search(text)
    return match.group(1) if match else None


def path_parts(path: str | os.PathLike[str]) -> tuple[str, ...]:
    """Normalised path components; case-insensitive where the OS is (Windows)."""
    return PurePath(os.path.normcase(os.path.normpath(os.fspath(path)))).parts


def is_within(path: str | os.PathLike[str], root: str | os.PathLike[str]) -> bool:
    p, r = path_parts(path), path_parts(root)
    return len(p) >= len(r) and p[: len(r)] == r
