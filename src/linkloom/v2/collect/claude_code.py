"""Claude Code JSONL parser (``~/.claude/projects/**/*.jsonl``).

Assumed line shape (verified against Claude Code transcripts, fields may be absent)::

    {"type": "user"|"assistant"|"system"|"summary"|..., "uuid": "...", "sessionId": "...",
     "timestamp": "2025-01-01T00:00:00.000Z", "cwd": "/abs/project", "isMeta": false,
     "message": {"role": "user", "content": "text" | [{"type": "text"|"tool_use"|"tool_result"|
     "thinking", ...}]}}

Only ``user`` / ``assistant`` lines carry content. Everything else is metadata and skipped.
"""

from __future__ import annotations

from typing import Any

from .common import ParsedRecord, find_run_id, has_internal_flag, normalize_actor

TOOL_SUMMARY_CHARS = 500


def _block_text(block: Any) -> str:
    if isinstance(block, str):
        return block
    if isinstance(block, dict):
        text = block.get("text")
        if isinstance(text, str):
            return text
    return ""


def _tool_result_text(block: dict[str, Any]) -> str:
    content = block.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(t for t in (_block_text(b) for b in content) if t)
    return ""


def parse_line(obj: dict[str, Any], ctx: dict[str, Any]) -> ParsedRecord | None:
    session_id = obj.get("sessionId")
    if isinstance(session_id, str) and session_id:
        if ctx.get("session_id") not in (None, session_id):
            ctx.pop("run_id", None)  # run / internal markers belong to one session
            ctx.pop("internal", None)
            ctx.pop("cwd", None)
        ctx["session_id"] = session_id
    cwd = obj.get("cwd")
    if isinstance(cwd, str) and cwd:
        ctx["cwd"] = cwd
    run_id = find_run_id(obj, obj.get("message"))
    if run_id:
        ctx["run_id"] = run_id
    if has_internal_flag(obj, obj.get("message")):
        ctx["internal"] = True
    ts = obj.get("timestamp")
    if isinstance(ts, str) and ts:
        ctx["timestamp"] = ts

    if obj.get("type") not in ("user", "assistant") or obj.get("isMeta") is True:
        return None
    message = obj.get("message")
    if not isinstance(message, dict):
        return None

    role = message.get("role") or obj.get("type")
    content = message.get("content")
    limit: int | None = None
    if isinstance(content, str):
        actor, text = normalize_actor(role), content
    elif isinstance(content, list):
        results = [b for b in content if isinstance(b, dict) and b.get("type") == "tool_result"]
        texts = [_block_text(b) for b in content if isinstance(b, str) or (isinstance(b, dict) and b.get("type") == "text")]
        texts = [t for t in texts if t]
        if texts:
            actor, text = normalize_actor(role), "\n".join(texts)
        elif results:
            # Key tool result summary: tool output is truncated after redaction.
            actor = "tool"
            text = "\n".join(t for t in (_tool_result_text(b) for b in results) if t)
            limit = TOOL_SUMMARY_CHARS
        else:
            return None  # tool_use / thinking only
    else:
        return None

    if not text.strip():
        return None
    uuid = obj.get("uuid")
    return ParsedRecord(
        actor=actor,
        text=text,
        occurred_at=ts if isinstance(ts, str) and ts else None,
        event_id=uuid if isinstance(uuid, str) and uuid else None,
        session_id=session_id if isinstance(session_id, str) and session_id else None,
        cwd=cwd if isinstance(cwd, str) and cwd else None,
        run_id=run_id,
        internal=has_internal_flag(obj, message),
        limit=limit,
    )
