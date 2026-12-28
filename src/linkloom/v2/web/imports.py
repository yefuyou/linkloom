"""Decode only request bytes. Never interpret filenames as local paths."""

import json
import re
from email.parser import BytesParser
from email.policy import default
from hashlib import sha256

from .. import store
from ..collect import claude_code, codex
from ..models import Episode
from ..security.redaction import redact_secrets
from .chatgpt import Message, messages

GUIDE = {
    "chatgpt": "Settings > Data controls > Export data. Unzip the archive and select conversations.json.",
    "claude_code": "~/.claude/projects/<project>/*.jsonl",
    "codex": "~/.codex/sessions/**/*.jsonl",
    "privacy": "You must pick files explicitly. LinkLoom never scans the disk.",
}


def multipart(content_type, raw):
    msg = BytesParser(policy=default).parsebytes(
        f"Content-Type: {content_type}\r\n\r\n".encode() + raw
    )
    if msg.defects or not msg.is_multipart():
        raise ValueError
    return {
        "files": [
            {
                "filename": p.get_filename(),
                "content": p.get_payload(decode=True).decode("utf-8-sig"),
            }
            for p in msg.iter_parts()
            if p.get_param("name", header="content-disposition") == "files"
            and not p.is_multipart()
        ]
    }


def parse(name, text):
    text = text.lstrip("\ufeff")
    if name.lower().endswith((".md", ".txt")):
        return "note", [
            Message(name, name, "user", p.strip(), None, str(i))
            for i, p in enumerate(re.split(r"\n\s*\n", text))
            if p.strip()
        ]
    if not name.lower().endswith(".jsonl"):
        return "chatgpt", list(messages(json.loads(text), name))
    rows = [json.loads(line) for line in text.splitlines() if line.strip()]
    parser = (
        codex
        if any(
            "payload" in r and r.get("type") in ("session_meta", "response_item")
            for r in rows
        )
        else claude_code
    )
    ctx = {}
    records = []
    for i, row in enumerate(rows):
        record = parser.parse_line(row, ctx)
        if record and record.actor in ("user", "assistant") and record.text.strip():
            records.append(
                Message(
                    record.session_id or ctx.get("session_id") or name,
                    name,
                    record.actor,
                    record.text,
                    record.occurred_at,
                    record.event_id or str(i),
                )
            )
    return ("codex" if parser is codex else "claude_code"), records


def ingest(db, files, commit=False):
    if not isinstance(files, list) or not files:
        raise ValueError("需要 files")
    details = []
    sessions = set()
    seen = set()
    redactions = []
    ids = []
    count = duplicates = total = 0
    for file in files:
        if (
            not isinstance(file, dict)
            or not isinstance(file.get("content"), str)
            or not isinstance(file.get("filename"), str)
            or not file["filename"]
        ):
            raise ValueError("文件格式错误")
        name = redact_secrets(file["filename"]).text
        try:
            fmt, records = parse(name, file["content"])
            if not records:
                raise ValueError
        except (
            ValueError,
            TypeError,
            AttributeError,
            OverflowError,
            OSError,
            RecursionError,
        ):
            if commit:
                raise ValueError("文件无法解析或没有对话") from None
            details.append(
                {
                    "filename": name,
                    "format": "unknown",
                    "sessions": 0,
                    "messages": 0,
                    "error": "文件无法解析或没有对话",
                }
            )
            continue
        local = set()
        source = fmt if fmt in ("codex", "claude_code") else "import"
        if commit:
            store.register_project(db, "workspace", "个人知识库")
        for index, m in enumerate(records):
            sid = redact_secrets(m.session).text
            local.add(sid)
            result = redact_secrets(m.text)
            total += result.total
            if result.total:
                redactions.append(
                    {
                        "filename": name,
                        "session": sid,
                        "index": index,
                        "kinds": list(result.counts),
                        "preview": result.text[:180],
                    }
                )
            event = sha256(
                json.dumps([fmt, sid, m.key, result.text], ensure_ascii=False).encode()
            ).hexdigest()
            if (
                event in seen
                or db.execute(
                    "SELECT 1 FROM l2_episodes WHERE project_id='workspace' AND source=? AND session_id=? AND event_id=?",
                    (source, sid, event),
                ).fetchone()
            ):
                duplicates += 1
                continue
            seen.add(event)
            if commit:
                ep = Episode(
                    "workspace",
                    source,
                    result.text,
                    session_id=sid,
                    actor=m.role,
                    occurred_at=redact_secrets(m.date).text if m.date else None,
                    event_id=event,
                    record_offset=index,
                    redaction_count=result.total,
                )
                eid = store.append_episode(db, ep)
                db.execute(
                    "INSERT INTO dt_episode_org(episode_id,title) VALUES (?,?)",
                    (eid, redact_secrets(m.title).text),
                )
                db.execute(
                    "INSERT INTO dt_episode_fts(content,episode_id) VALUES (?,?)",
                    (result.text, eid),
                )
                ids.append(eid)
        count += len(records)
        sessions.update(local)
        details.append(
            {
                "filename": name,
                "format": fmt,
                "sessions": len(local),
                "messages": len(records),
            }
        )
    if commit:
        pending = db.execute(
            "SELECT count(*) FROM dt_episode_org WHERE state='unorganized'"
        ).fetchone()[0]
        return {
            "imported_count": len(ids),
            "skipped_duplicates": duplicates,
            "sessions": len(sessions),
            "redaction_count": total,
            "episode_ids": ids,
            "unorganized_count": pending,
        }
    return {
        "files": details,
        "sessions": len(sessions),
        "messages": count,
        "formats": sorted({d["format"] for d in details if "error" not in d}),
        "redaction_count": total,
        "redactions": redactions,
        "new_count": len(seen),
        "duplicate_count": duplicates,
    }
