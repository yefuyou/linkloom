"""Drop-in inbox parser (``.md`` / ``.txt`` / ``.json`` / ``.jsonl``).

Optional project metadata (all formats): ``project_id`` or ``cwd``; also ``session_id``,
``occurred_at`` / ``timestamp``, ``role`` / ``actor``, ``event_id`` / ``id``, ``run_id``.
``.md`` / ``.txt`` carry it in a leading ``---`` front matter of ``key: value`` lines.
``.json`` is an object, a list of objects, or ``{"messages": [...], <metadata>}``.
``.jsonl`` has one object per line. Without a role the actor is ``unknown`` (not guessed).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .common import ParsedRecord, find_run_id, has_internal_flag, normalize_actor

DROPIN_SUFFIXES = (".md", ".txt", ".json", ".jsonl")
_META_KEYS = ("project_id", "cwd", "session_id", "occurred_at", "timestamp", "role", "actor", "event_id", "id", "run_id")


@dataclass
class DropinItem:
    record: ParsedRecord
    project_id: str | None
    line_start: int
    line_end: int
    record_offset: int


@dataclass
class DropinFile:
    items: list[DropinItem] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    malformed: int = 0


def _text_of(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "\n".join(
            b if isinstance(b, str) else str(b.get("text", ""))
            for b in value
            if isinstance(b, (str, dict))
        ).strip()
    return ""


def _str(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _from_object(obj: dict[str, Any], defaults: dict[str, Any]) -> tuple[ParsedRecord, str | None] | None:
    text = _text_of(obj.get("content", obj.get("text")))
    if not text.strip():
        return None
    run_id = find_run_id(obj) or defaults.get("run_id")
    record = ParsedRecord(
        actor=normalize_actor(obj.get("role", obj.get("actor"))),
        text=text,
        occurred_at=_str(obj.get("occurred_at") or obj.get("timestamp")) or defaults.get("occurred_at"),
        event_id=_str(obj.get("event_id") or obj.get("id")),
        session_id=_str(obj.get("session_id")) or defaults.get("session_id"),
        cwd=_str(obj.get("cwd")) or defaults.get("cwd"),
        run_id=run_id,
        internal=has_internal_flag(obj),
    )
    return record, _str(obj.get("project_id")) or defaults.get("project_id")


def _front_matter(lines: list[str]) -> tuple[dict[str, str], int]:
    if not lines or lines[0].strip() != "---":
        return {}, 0
    meta: dict[str, str] = {}
    for i, line in enumerate(lines[1:], start=1):
        if line.strip() == "---":
            return meta, i + 1
        key, sep, value = line.partition(":")
        if sep and key.strip() in _META_KEYS:
            meta[key.strip()] = value.strip()
        else:
            return {}, 0  # not a metadata block
    return {}, 0


def read_dropin(path: Path) -> DropinFile:
    """Parse one inbox file. Raises ``ValueError``/``TypeError`` if a ``.json`` file is not usable."""
    out = DropinFile()
    raw = path.read_bytes().decode("utf-8", errors="replace").lstrip("\ufeff")
    suffix = path.suffix.lower()

    if suffix in (".md", ".txt"):
        lines = raw.splitlines()
        meta, body_start = _front_matter(lines)
        body = "\n".join(lines[body_start:]).strip()
        if body:
            rec = ParsedRecord(
                actor=normalize_actor(meta.get("role") or meta.get("actor")),
                text=body,
                occurred_at=meta.get("occurred_at") or meta.get("timestamp"),
                event_id=meta.get("event_id") or meta.get("id"),
                session_id=meta.get("session_id"),
                cwd=meta.get("cwd"),
                run_id=meta.get("run_id"),
            )
            out.items.append(DropinItem(rec, meta.get("project_id"), body_start + 1, max(len(lines), 1), 0))
        return out

    if suffix == ".jsonl":
        offset = 0
        for n, line in enumerate(raw.splitlines(keepends=True), start=1):
            start, offset = offset, offset + len(line.encode("utf-8"))
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
                if not isinstance(obj, dict):
                    raise TypeError("not an object")
            except (ValueError, TypeError) as exc:
                out.malformed += 1
                out.warnings.append(f"{path.name}:{n}: skipped malformed JSON line ({exc})")
                continue
            parsed = _from_object(obj, {})
            if parsed:
                out.items.append(DropinItem(parsed[0], parsed[1], n, n, start))
        return out

    data = json.loads(raw)  # .json
    defaults: dict[str, Any] = {}
    if isinstance(data, dict) and isinstance(data.get("messages"), list):
        defaults = {
            "project_id": _str(data.get("project_id")),
            "cwd": _str(data.get("cwd")),
            "session_id": _str(data.get("session_id")),
            "occurred_at": _str(data.get("occurred_at") or data.get("timestamp")),
            "run_id": find_run_id(data),
        }
        objs = data["messages"]
    elif isinstance(data, dict):
        objs = [data]
    elif isinstance(data, list):
        objs = data
    else:
        raise TypeError("unsupported JSON document")
    for index, obj in enumerate(objs):
        if not isinstance(obj, dict):
            out.malformed += 1
            out.warnings.append(f"{path.name}[{index}]: skipped non-object item")
            continue
        parsed = _from_object(obj, defaults)
        if parsed:
            out.items.append(DropinItem(parsed[0], parsed[1], 1, 1, index))
    return out
