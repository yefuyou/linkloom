"""Shared types and helpers for the v2 collectors."""

from __future__ import annotations

import os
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

# Layer 3 sentinel: internal Dream prompts start with this fixed marker (content header).
INTERNAL_DREAM_SENTINEL = "[LINKLOOM_INTERNAL_DREAM_RUN]"
INTERNAL_RUNNER_DIRNAME = "internal-runner"  # Layer 1 default: <home>/internal-runner
_RUN_ID_KEYS = ("run_id", "linkloom_run_id", "linkloom_internal_run_id", INTERNAL_RUN_ID_ENV)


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


def has_internal_sentinel(text: str) -> bool:
    """True when ``text`` starts (after leading whitespace / BOM) with the sentinel."""
    return text.lstrip("\ufeff \t\r\n").startswith(INTERNAL_DREAM_SENTINEL)


def canonical_path(path: str | os.PathLike[str]) -> str:
    """Absolute, symlink-resolved, platform-normalised path (works for missing paths)."""
    expanded = os.path.expanduser(os.fspath(path))
    return os.path.normcase(os.path.realpath(expanded))


def is_under(path: str | os.PathLike[str], root: str | os.PathLike[str]) -> bool:
    """Component-wise prefix test on canonical paths (case-insensitive on Windows)."""
    p = PurePath(canonical_path(path)).parts
    r = PurePath(canonical_path(root)).parts
    return len(p) >= len(r) and p[: len(r)] == r


def path_parts(path: str | os.PathLike[str]) -> tuple[str, ...]:
    """Normalised path components; case-insensitive where the OS is (Windows)."""
    return PurePath(os.path.normcase(os.path.normpath(os.fspath(path)))).parts


def is_within(path: str | os.PathLike[str], root: str | os.PathLike[str]) -> bool:
    p, r = path_parts(path), path_parts(root)
    return len(p) >= len(r) and p[: len(r)] == r
