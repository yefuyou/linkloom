"""Import chat exports from the browser into the v2 store, with no tags and no setup.

Accepted inputs, each sent as one JSON request (``filename`` plus ``content`` text or
``content_base64``):

* ChatGPT ``conversations.json`` (or the ZIP that contains it),
* Claude ``conversations.json`` (or its ZIP),
* Claude Code ``*.jsonl`` and Codex CLI ``*.jsonl`` session logs,
* the LinkLoom export-prompt text (Markdown or JSON list), imported by the #155 coldstart importer.

Each conversation becomes a project named after its title (log files: the working
directory name), so nothing has to be created beforehand. Text is redacted before it
is stored. A project that already exists but was revoked or purged is skipped, never
re-authorized. Chat messages are stored as raw L2 episodes only; the graph shows them
without Dreaming.
"""

import base64
import binascii
import hashlib
import io
import json
import re
import sqlite3
import zipfile
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

from .. import store as store_mod
from ..coldstart.importer import run_import
from ..coldstart.models import ColdstartError
from ..coldstart.redaction import redact_secrets
from ..coldstart.storage import open_sqlite_store
from ..collect import claude_code as claude_code_parser
from ..collect import codex as codex_parser
from ..models import Episode, now

MAX_BYTES = 16 * 1024 * 1024
MAX_BODY_BYTES = 24 * 1024 * 1024  # base64 of MAX_BYTES plus JSON framing
MAX_MEMBER_BYTES = 48 * 1024 * 1024
MAX_TOTAL_BYTES = 96 * 1024 * 1024
MAX_MEMBERS = 200
MAX_RATIO = 1000
MAX_MESSAGES = 50_000
MAX_MESSAGE_CHARS = 8000
TOOL_CHARS = 500
TITLE_CHARS = 40
ZIP_SUFFIXES = (".json", ".jsonl", ".md")
TEXT_SUFFIXES = (".md", ".txt", ".markdown")
GENERIC_TITLES = {"", "new chat", "untitled", "新对话", "新的对话", "未命名", "无标题"}


class ImportRejected(ValueError):
    """The upload cannot be read; the message is shown to the user."""


@dataclass
class Message:
    actor: str
    text: str
    at: str | None = None
    event_id: str | None = None
    limit: int | None = None


@dataclass
class Conversation:
    name: str
    kind: str  # "chat" (named by title) or "dir" (named by directory)
    session_id: str
    source: str  # l2_episodes.source
    origin: str
    path: str
    messages: list[Message] = field(default_factory=list)


@dataclass
class Report:
    filename: str
    format: str = ""
    conversations: list[dict[str, Any]] = field(default_factory=list)
    episodes_created: int = 0
    episodes_existing: int = 0
    skipped: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    redactions: int = 0

    def json(self) -> dict[str, Any]:
        projects = sorted({c["project_id"] for c in self.conversations if not c["skipped"]})
        return {
            "filename": self.filename,
            "format": self.format,
            "conversations": self.conversations,
            "projects": projects,
            "episodes_created": self.episodes_created,
            "episodes_existing": self.episodes_existing,
            "skipped": self.skipped,
            "warnings": self.warnings,
            "redactions": self.redactions,
        }


# -- decoding ----------------------------------------------------------------------------


def decode_upload(body: dict[str, Any]) -> tuple[str, bytes]:
    """(filename, raw bytes) from a request body; raises ImportRejected."""
    name = body.get("filename")
    if not isinstance(name, str) or not name.strip():
        raise ImportRejected("缺少文件名 filename")
    name = PurePosixPath(name.replace("\\", "/")).name[:120] or "import"
    if "content_base64" in body:
        encoded = body["content_base64"]
        if not isinstance(encoded, str):
            raise ImportRejected("content_base64 必须是文字")
        if len(encoded) > MAX_BYTES * 4 // 3 + 8:
            raise ImportRejected(f"文件太大，上限 {MAX_BYTES // 1024 // 1024} MB")
        try:
            data = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError):
            raise ImportRejected("文件内容不是有效的 base64") from None
    elif isinstance(body.get("content"), str):
        data = body["content"].encode("utf-8")
    else:
        raise ImportRejected("缺少文件内容：请提供 content 或 content_base64")
    if len(data) > MAX_BYTES:
        raise ImportRejected(f"文件太大，上限 {MAX_BYTES // 1024 // 1024} MB")
    if not data.strip():
        raise ImportRejected("文件是空的")
    return name, data


def _text(data: bytes) -> str:
    return data.decode("utf-8-sig", errors="replace")


def zip_members(data: bytes) -> list[tuple[str, bytes]]:
    """Readable members of a ZIP. Nothing is extracted to disk, so names cannot escape."""
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise ImportRejected("这个 ZIP 文件打不开，可能已损坏") from None
    out: list[tuple[str, bytes]] = []
    total = 0
    with archive:
        infos = archive.infolist()
        if len(infos) > MAX_MEMBERS:
            raise ImportRejected("ZIP 里的文件太多")
        for info in infos:
            name = info.filename
            parts = PurePosixPath(name.replace("\\", "/")).parts
            if info.is_dir() or ".." in parts or name.startswith(("/", "\\")):
                continue
            if not name.lower().endswith(ZIP_SUFFIXES) or info.flag_bits & 0x1:
                continue
            if info.file_size > MAX_MEMBER_BYTES or (
                info.compress_size and info.file_size / info.compress_size > MAX_RATIO
            ):
                raise ImportRejected(f"ZIP 里的「{parts[-1]}」解压后过大，已拒绝")
            with archive.open(info) as handle:
                chunk = handle.read(MAX_MEMBER_BYTES + 1)
            total += len(chunk)
            if len(chunk) > MAX_MEMBER_BYTES or total > MAX_TOTAL_BYTES:
                raise ImportRejected("ZIP 解压后过大，已拒绝")
            out.append(("/".join(parts), chunk))
    return out


# -- parsing -----------------------------------------------------------------------------


def _iso(value: Any) -> str | None:
    """ISO text from an epoch number or ISO string; None when unusable."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float) and value > 0:
        try:
            return datetime.fromtimestamp(float(value), UTC).isoformat()
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str) and value.strip():
        try:
            datetime.fromisoformat(value.strip().removesuffix("Z"))
        except ValueError:
            return None
        return value.strip()
    return None


def _digest(*parts: object) -> str:
    return hashlib.sha256("\0".join(str(p) for p in parts).encode()).hexdigest()


def _title(raw: Any, fallback_at: str | None, path: str) -> str:
    title = " ".join(raw.split()) if isinstance(raw, str) else ""
    if title.casefold() in GENERIC_TITLES:
        day = (fallback_at or "")[:10]
        title = f"未命名对话 {day}".strip() if day else f"{Path(path).stem[:20]} 的对话"
    return title[:TITLE_CHARS]


def _chatgpt_text(content: Any) -> str:
    if not isinstance(content, dict):
        return ""
    parts = content.get("parts")
    if isinstance(parts, list):
        texts = [p for p in parts if isinstance(p, str)]
        texts += [p["text"] for p in parts if isinstance(p, dict) and isinstance(p.get("text"), str)]
        return "\n".join(t for t in texts if t.strip())
    text = content.get("text")
    return text if isinstance(text, str) else ""


def parse_chatgpt(conv: dict[str, Any], path: str) -> Conversation | None:
    mapping = conv.get("mapping")
    if not isinstance(mapping, dict):
        return None
    chain: list[dict[str, Any]] = []
    seen: set[str] = set()
    node_id = conv.get("current_node")
    while isinstance(node_id, str) and node_id in mapping and node_id not in seen:
        seen.add(node_id)
        chain.append(mapping[node_id])
        node_id = (mapping[node_id] or {}).get("parent")
    chain.reverse()
    if not chain:  # no current_node: fall back to creation order
        chain = sorted(
            (n for n in mapping.values() if isinstance(n, dict)),
            key=lambda n: ((n.get("message") or {}).get("create_time") or 0),
        )
    messages = []
    for node in chain:
        message = node.get("message") if isinstance(node, dict) else None
        if not isinstance(message, dict):
            continue
        role = (message.get("author") or {}).get("role")
        if role not in ("user", "assistant", "tool"):
            continue
        if (message.get("metadata") or {}).get("is_visually_hidden_from_conversation"):
            continue
        text = _chatgpt_text(message.get("content"))
        if not text.strip():
            continue
        messages.append(
            Message(
                role,
                text,
                _iso(message.get("create_time")),
                message.get("id") if isinstance(message.get("id"), str) else None,
                TOOL_CHARS if role == "tool" else None,
            )
        )
    if not messages:
        return None
    started = _iso(conv.get("create_time")) or messages[0].at
    sid = conv.get("conversation_id") or conv.get("id")
    session = sid if isinstance(sid, str) and sid else _digest(conv.get("title"), started)[:24]
    return Conversation(
        _title(conv.get("title"), started, path), "chat", session, "import", "import", path, messages
    )


def _claude_text(msg: dict[str, Any]) -> str:
    content = msg.get("content")
    if isinstance(content, list):
        texts = [b["text"] for b in content if isinstance(b, dict) and b.get("type") in (None, "text") and isinstance(b.get("text"), str)]
        if any(t.strip() for t in texts):
            return "\n".join(t for t in texts if t.strip())
    text = msg.get("text")
    return text if isinstance(text, str) else ""


def parse_claude(conv: dict[str, Any], path: str) -> Conversation | None:
    raw = conv.get("chat_messages")
    if not isinstance(raw, list):
        return None
    messages = []
    for msg in raw:
        if not isinstance(msg, dict):
            continue
        sender = msg.get("sender") or msg.get("role")
        actor = {"human": "user", "user": "user", "assistant": "assistant"}.get(sender, "unknown")
        text = _claude_text(msg)
        if text.strip():
            uid = msg.get("uuid")
            messages.append(Message(actor, text, _iso(msg.get("created_at")), uid if isinstance(uid, str) else None))
    if not messages:
        return None
    started = _iso(conv.get("created_at")) or messages[0].at
    uid = conv.get("uuid")
    session = uid if isinstance(uid, str) and uid else _digest(conv.get("name"), started)[:24]
    return Conversation(
        _title(conv.get("name") or conv.get("title"), started, path), "chat", session, "import", "import", path, messages
    )


def _dir_name(cwd: str | None, path: str) -> str:
    if cwd:
        name = PurePosixPath(cwd.replace("\\", "/").rstrip("/")).name
        if name:
            return name[:TITLE_CHARS]
    return (Path(path).stem or "对话")[:TITLE_CHARS]


def parse_jsonl(text: str, path: str) -> tuple[str, list[Conversation]]:
    """Claude Code or Codex CLI session log, grouped into one conversation per session."""
    ctx: dict[str, Any] = {}
    kind = ""
    parsed: dict[str, Conversation] = {}
    for number, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        if "payload" in obj and "timestamp" in obj:
            kind, parser, source = "codex", codex_parser, "codex"
        elif obj.get("type") in ("user", "assistant", "summary", "system") or "message" in obj:
            kind, parser, source = "claude_code", claude_code_parser, "claude_code"
        else:
            continue
        record = parser.parse_line(obj, ctx)
        if record is None or record.internal or not record.text.strip():
            continue
        session = record.session_id or ctx.get("session_id") or Path(path).stem
        conv = parsed.get(session)
        if conv is None:
            conv = Conversation(
                _dir_name(record.cwd or ctx.get("cwd"), path), "dir", session, source, "cli_jsonl", path
            )
            parsed[session] = conv
        event = record.event_id or f"{path}#{number}"
        conv.messages.append(Message(record.actor, record.text, record.occurred_at, event, record.limit))
    return kind, [c for c in parsed.values() if c.messages]


def _conversation_objects(value: Any) -> list[dict[str, Any]] | None:
    """Chat objects from a parsed JSON value, or None when it is not a chat export."""
    if isinstance(value, dict) and isinstance(value.get("conversations"), list):
        value = value["conversations"]
    if isinstance(value, dict) and ("mapping" in value or "chat_messages" in value):
        value = [value]
    if isinstance(value, list) and value:
        chats = [v for v in value if isinstance(v, dict) and ("mapping" in v or "chat_messages" in v)]
        if chats:
            return chats
    return None


# -- planning ------------------------------------------------------------------------------


@dataclass
class Plan:
    conversations: list[Conversation] = field(default_factory=list)
    texts: list[tuple[str, str]] = field(default_factory=list)  # (filename, coldstart text)
    formats: set[str] = field(default_factory=set)
    warnings: list[str] = field(default_factory=list)


def plan_file(
    name: str, data: bytes, plan: Plan, label: str | None = None, *, in_zip: bool = False
) -> None:
    label = label or name
    lower = name.lower()
    if lower.endswith(".zip") or data[:4] == b"PK\x03\x04":
        members = zip_members(data)
        before = len(plan.conversations) + len(plan.texts)
        for member, blob in members:
            plan_file(PurePosixPath(member).name, blob, plan, f"{label}/{member}", in_zip=True)
        if len(plan.conversations) + len(plan.texts) == before:
            raise ImportRejected("ZIP 里没有找到可以读的对话文件（conversations.json、*.jsonl 或 *.md）")
        return
    text = _text(data)
    if lower.endswith(".jsonl"):
        kind, found = parse_jsonl(text, label)
        if not found:
            plan.warnings.append(f"「{label}」里没有读到对话内容")
        plan.formats.add({"codex": "Codex CLI 日志", "claude_code": "Claude Code 日志"}.get(kind, "日志"))
        plan.conversations.extend(found)
        return
    if lower.endswith(".json"):
        try:
            value = json.loads(text)
        except ValueError:
            raise ImportRejected(f"「{label}」不是有效的 JSON 文件") from None
        chats = _conversation_objects(value)
        if chats is not None:
            for chat in chats:
                is_chatgpt = "mapping" in chat
                conv = parse_chatgpt(chat, label) if is_chatgpt else parse_claude(chat, label)
                if conv:
                    plan.conversations.append(conv)
            plan.formats.add("ChatGPT 导出" if "mapping" in chats[0] else "Claude 导出")
            return
        if isinstance(value, list) and not in_zip:
            plan.texts.append((Path(name).stem, text))
            plan.formats.add("LinkLoom 记忆清单")
            return
        plan.warnings.append(f"「{label}」不是对话导出，已跳过")
        return
    if lower.endswith(TEXT_SUFFIXES):
        plan.texts.append((Path(name).stem, text))
        plan.formats.add("LinkLoom 导出文字")
        return
    raise ImportRejected("不认识这种文件。请选 conversations.json、ZIP、*.jsonl 或 *.md 文件")


# -- writing -------------------------------------------------------------------------------


def project_id_for(conv_kind: str, name: str) -> str:
    return f"imp-{_digest(conv_kind, name.casefold())[:12]}"


def _writable(conn: sqlite3.Connection, project_id: str) -> bool | None:
    """True if usable, False if revoked or purged, None if absent."""
    row = conn.execute(
        "SELECT authorized, status FROM projects WHERE project_id=?", (project_id,)
    ).fetchone()
    if row is None:
        return None
    return bool(row["authorized"]) and row["status"] == "active"


def _write_conversation(conn: sqlite3.Connection, conv: Conversation, report: Report) -> None:
    pid = project_id_for(conv.kind, conv.name)
    entry: dict[str, Any] = {
        "project_id": pid,
        "name": conv.name,
        "session_id": conv.session_id,
        "messages": len(conv.messages),
        "new": 0,
        "skipped": False,
    }
    report.conversations.append(entry)
    if _writable(conn, pid) is False:
        entry["skipped"] = True
        report.skipped.append(f"「{conv.name}」所在的项目已撤销授权，没有导入")
        return
    created = now()
    conn.execute("BEGIN IMMEDIATE")
    try:
        if _writable(conn, pid) is None:
            store_mod.register_project(conn, pid, conv.name, authorized=True)
        for index, message in enumerate(conv.messages[:MAX_MESSAGES]):
            redacted = redact_secrets(message.text)
            report.redactions += redacted.total
            content = redacted.text.strip()[: message.limit or MAX_MESSAGE_CHARS]
            if not content:
                continue
            event = message.event_id or _digest(conv.session_id, index, message.actor, content)[:32]
            known = conn.execute(
                "SELECT 1 FROM l2_episodes WHERE project_id=? AND source=? AND session_id=? AND event_id=?",
                (pid, conv.source, conv.session_id, event),
            ).fetchone()
            store_mod.append_episode(
                conn,
                Episode(
                    pid,
                    conv.source,
                    content,
                    session_id=conv.session_id,
                    source_path=conv.path[:200],
                    line_start=index + 1,
                    line_end=index + 1,
                    occurred_at=message.at,
                    recorded_at=created,
                    redaction_count=redacted.total,
                    actor=message.actor,
                    origin=conv.origin,
                    event_id=event,
                    record_offset=index,
                ),
            )
            if known:
                report.episodes_existing += 1
            else:
                report.episodes_created += 1
                entry["new"] += 1
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


def _import_text(db_path: str, conn: sqlite3.Connection, name: str, text: str, report: Report) -> None:
    """Hand LinkLoom export text to the #155 importer, one project per file."""
    label = " ".join(name.split())[:TITLE_CHARS] or "导入的记忆"
    pid = project_id_for("file", label)
    entry: dict[str, Any] = {
        "project_id": pid, "name": label, "session_id": "", "messages": 0, "new": 0, "skipped": False,
    }
    report.conversations.append(entry)
    if _writable(conn, pid) is False:
        entry["skipped"] = True
        report.skipped.append(f"「{label}」所在的项目已撤销授权，没有导入")
        return
    if _writable(conn, pid) is None:
        store_mod.register_project(conn, pid, label, authorized=True)
    from .. import models as models_mod  # noqa: PLC0415 - mirrors coldstart's lazy module pair

    adapter = open_sqlite_store(store_mod, models_mod, Path(db_path))
    try:
        result = run_import(adapter, text, source="other", project_id=pid, source_name=name[:200])
    except ColdstartError as exc:
        raise ImportRejected(f"「{label}」没能导入：{exc}") from None
    finally:
        adapter.close()
    entry["messages"] = result.episodes_created + result.episodes_existing
    entry["new"] = result.episodes_created
    report.episodes_created += result.episodes_created
    report.episodes_existing += result.episodes_existing
    report.redactions += result.redaction_count
    report.warnings.extend(str(w) for w in result.warnings)


def import_upload(db_path: str, body: dict[str, Any]) -> dict[str, Any]:
    """Parse and store one uploaded file. Raises ImportRejected for unusable input."""
    name, data = decode_upload(body)
    report = Report(name)
    plan = Plan()
    plan_file(name, data, plan)
    if not plan.conversations and not plan.texts:
        raise ImportRejected("没有在文件里读到对话。请确认选的是导出的 conversations.json 或日志文件")
    report.format = "、".join(sorted(plan.formats))
    report.warnings.extend(plan.warnings)
    with closing(store_mod.connect(db_path)) as conn:
        store_mod.init_db(conn)
        for conv in plan.conversations:
            _write_conversation(conn, conv, report)
        for filename, text in plan.texts:
            _import_text(db_path, conn, filename, text, report)
    if not any(not c["skipped"] for c in report.conversations):
        raise ImportRejected("；".join(report.skipped) or "没有可以导入的内容")
    return report.json()


# -- guidance ------------------------------------------------------------------------------

LOCATIONS = (
    {
        "title": "ChatGPT",
        "steps": "设置 → 数据控制 → 导出数据。几分钟后邮箱会收到下载链接，下载得到的 ZIP 里有 conversations.json。ZIP 可以直接选。",
        "files": "ZIP 或 conversations.json",
    },
    {
        "title": "Claude（网页版）",
        "steps": "Settings → Privacy → Export data。邮件里的下载链接是 ZIP，里面有 conversations.json。",
        "files": "ZIP 或 conversations.json",
    },
    {
        "title": "Claude Code（本机日志）",
        "steps": "在文件选择框里按 Ctrl+H（Mac 按 Cmd+Shift+.）显示隐藏文件夹，打开 ~/.claude/projects/<项目名>/，选里面的 *.jsonl。",
        "files": "~/.claude/projects/<项目名>/*.jsonl",
    },
    {
        "title": "Codex CLI（本机日志）",
        "steps": "打开 ~/.codex/sessions/年/月/日/，选里面的 *.jsonl。",
        "files": "~/.codex/sessions/YYYY/MM/DD/*.jsonl",
    },
    {
        "title": "LinkLoom 导出提示词",
        "steps": "把导出提示词发给你常用的 AI，让它把记得的内容整理成清单，保存成 .md 或 .json 文件再导入。",
        "files": "*.md、*.txt 或 *.json 清单",
    },
)
