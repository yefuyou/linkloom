"""Codex CLI JSONL parser (``~/.codex/sessions/**/*.jsonl``).

Assumed line shape (checked against Codex rollout files)::

    {"timestamp": "...", "type": "session_meta", "payload": {"id": "<session>", "cwd": "/abs", ...}}
    {"timestamp": "...", "type": "turn_context", "payload": {"cwd": "/abs", ...}}
    {"timestamp": "...", "type": "response_item",
     "payload": {"type": "message", "id": "msg_..."?, "role": "user"|"assistant"|"developer",
                 "content": [{"type": "input_text"|"output_text", "text": "..."}]}}
    {"timestamp": "...", "type": "response_item",
     "payload": {"type": "function_call_output", "call_id": "...", "output": "..."}}

``session_meta`` appears once at the top of a file, so the session id and cwd are kept in the
per-file context. ``event_msg`` duplicates ``response_item`` messages and is not used. Other
types (token counts, world_state, ...) are metadata. ``developer``/``system`` messages are
instructions, not conversation, and are skipped.
"""

from __future__ import annotations

from typing import Any

from .common import ParsedRecord, find_run_id, has_internal_flag, normalize_actor

TOOL_SUMMARY_CHARS = 500
_SKIPPED_ROLES = ("developer", "system")
_ENV_PREFIXES = ("<environment_context>",)


def _content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict) and isinstance(block.get("text"), str):
                parts.append(block["text"])
            elif isinstance(block, str):
                parts.append(block)
        return "\n".join(p for p in parts if p)
    return ""


def parse_line(obj: dict[str, Any], ctx: dict[str, Any]) -> ParsedRecord | None:
    payload = obj.get("payload")
    if not isinstance(payload, dict):
        return None
    ts = obj.get("timestamp")
    kind = obj.get("type")

    run_id = find_run_id(obj, payload)
    if run_id:
        ctx["run_id"] = run_id
    if has_internal_flag(obj, payload):
        ctx["internal"] = True

    if kind == "session_meta":
        for key in ("id", "session_id"):
            if isinstance(payload.get(key), str) and payload[key]:
                ctx["session_id"] = payload[key]
                break
        if isinstance(payload.get("cwd"), str) and payload["cwd"]:
            ctx["cwd"] = payload["cwd"]
        meta_ts = payload.get("timestamp") or ts
        if isinstance(meta_ts, str) and meta_ts:
            ctx["timestamp"] = meta_ts
        return None
    if kind == "turn_context":
        if isinstance(payload.get("cwd"), str) and payload["cwd"]:
            ctx["cwd"] = payload["cwd"]
        return None
    if kind != "response_item":
        return None

    ptype = payload.get("type")
    limit: int | None = None
    if ptype == "message":
        role = payload.get("role")
        if role in _SKIPPED_ROLES:
            return None
        text = _content_text(payload.get("content"))
        actor = normalize_actor(role)
        if actor == "user" and text.lstrip().startswith(_ENV_PREFIXES):
            return None
    elif ptype == "function_call_output":
        output = payload.get("output")
        text = output if isinstance(output, str) else _content_text(output)
        actor = "tool"
        limit = TOOL_SUMMARY_CHARS
    else:
        return None  # function_call, reasoning, ... are not conversation text

    if not text.strip():
        return None
    event_id = payload.get("id")
    return ParsedRecord(
        actor=actor,
        text=text,
        occurred_at=ts if isinstance(ts, str) and ts else None,
        event_id=event_id if isinstance(event_id, str) and event_id else None,
        run_id=run_id,
        internal=has_internal_flag(obj, payload),
        limit=limit,
    )
