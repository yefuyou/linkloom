"""Offline tests for the v2 local CLI session log collector (#156)."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import sqlite3
import sys
import types
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from linkloom.v2.collect import (
    UNCLASSIFIED_PROJECT_ID,
    AuthorizedProject,
    CollectConfig,
    JsonlSink,
    MemorySink,
    collect_once,
    command,
    redaction,
)
from linkloom.v2.collect import collector as collector_mod
from linkloom.v2.collect import sink as sink_mod
from linkloom.v2.collect.config import ProjectResolver
from linkloom.v2.collect.offsets import OffsetStore, file_identity

FIXTURES = Path(__file__).parent / "fixtures" / "collect"
FIXED_NOW = datetime(2025, 6, 1, 12, 0, 0, tzinfo=UTC)
CLAUDE, CODEX, DROPIN = "claude_code", "codex", "dropin"


def _json_path(path: Path) -> str:
    """Path as it appears inside a JSON string (escaped backslashes on Windows)."""
    return json.dumps(str(path))[1:-1]


def _lines(text: str) -> list[str]:
    return text.splitlines()


def _write(path: Path, lines: list[str], *, newline: str = "\n", final_newline: bool = True) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    body = newline.join(lines) + (newline if final_newline else "")
    path.write_bytes(body.encode("utf-8"))


def _append(path: Path, lines: list[str], newline: str = "\n") -> None:
    with path.open("ab") as fh:
        fh.write((newline.join(lines) + newline).encode("utf-8"))


class Env:
    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.root_a = tmp / "work" / "proj-a"
        self.root_b = tmp / "work" / "proj-b"
        self.root_a.mkdir(parents=True)
        self.root_b.mkdir(parents=True)
        self.home = tmp / "home"
        self.claude_dir = tmp / "claude" / "projects"
        self.codex_dir = tmp / "codex" / "sessions"
        self.inbox = self.home / "inbox"
        self.sink = MemorySink()
        self.projects = [
            AuthorizedProject("proj-a", str(self.root_a)),
            AuthorizedProject("proj-b", str(self.root_b)),
        ]
        self.background_enabled = False
        self.internal_log_paths: tuple[Path, ...] = ()
        self.internal_run_ids: frozenset[str] = frozenset()
        self.internal_runner_dir: Path | None = None

    @property
    def config(self) -> CollectConfig:
        return CollectConfig(
            home=self.home,
            claude_dir=self.claude_dir,
            codex_dir=self.codex_dir,
            projects=self.projects,
            background_enabled=self.background_enabled,
            internal_log_paths=self.internal_log_paths,
            internal_run_ids=self.internal_run_ids,
            internal_runner_dir=self.internal_runner_dir,
        )

    @property
    def claude_file(self) -> Path:
        return self.claude_dir / "-work-proj-a" / "cc-sess-1.jsonl"

    @property
    def codex_file(self) -> Path:
        return self.codex_dir / "2025" / "03" / "02" / "rollout-2025-03-02T08-00-00-cx-sess-1.jsonl"

    def fixture_lines(self, name: str) -> list[str]:
        text = (FIXTURES / name).read_text(encoding="utf-8")
        text = text.replace("@@A@@", _json_path(self.root_a)).replace("@@B@@", _json_path(self.root_b))
        return _lines(text)

    def put_claude(self, **kw) -> Path:
        _write(self.claude_file, self.fixture_lines("claude_session.jsonl"), **kw)
        return self.claude_file

    def put_codex(self, **kw) -> Path:
        _write(self.codex_file, self.fixture_lines("codex_session.jsonl"), **kw)
        return self.codex_file

    def run(self, sources=None, **kw):
        kw.setdefault("sink", self.sink)
        kw.setdefault("clock", lambda: FIXED_NOW)
        kw.setdefault("env", {})
        return collect_once(self.config, sources=sources, **kw)


@pytest.fixture
def env(tmp_path: Path) -> Env:
    return Env(tmp_path)


def claude_line(uuid: str | None, text: str, *, role: str = "user", cwd: str | None, ts: str = "2025-03-01T11:00:00.000Z", **extra) -> str:
    obj: dict = {"type": role, "sessionId": "cc-sess-1", "timestamp": ts, "message": {"role": role, "content": text}}
    if uuid:
        obj["uuid"] = uuid
    if cwd:
        obj["cwd"] = cwd
    obj.update(extra)
    return json.dumps(obj, ensure_ascii=False)


def codex_msg(text: str, *, role: str = "user", ts: str = "2025-03-02T09:00:00.000Z", id_: str | None = None, **extra) -> str:
    payload: dict = {"type": "message", "role": role, "content": [{"type": "input_text", "text": text}]}
    if id_:
        payload["id"] = id_
    payload.update(extra)
    return json.dumps({"timestamp": ts, "type": "response_item", "payload": payload})


# ---------------------------------------------------------------- parsing & counts


def test_claude_counts_lines_hashes_timestamps(env: Env) -> None:
    path = env.put_claude()
    raw_lines = path.read_bytes().split(b"\n")
    report = env.run([CLAUDE])

    assert report.written == 4
    assert report.skipped_system == 2  # file-history-snapshot + system line
    assert report.malformed == 0
    eps = env.sink.episodes
    assert [e["line_start"] for e in eps] == [2, 3, 4, 5]
    assert all(e["line_start"] == e["line_end"] for e in eps)
    assert [e["actor"] for e in eps] == ["user", "assistant", "tool", "assistant"]
    assert [e["event_id"] for e in eps] == ["cc-u1", "cc-a1", "cc-t1", "cc-a2"]
    assert [e["occurred_at"] for e in eps] == [
        "2025-03-01T10:00:00.000Z",
        "2025-03-01T10:00:05.000Z",
        "2025-03-01T10:00:06.000Z",
        "2025-03-01T10:00:20.000Z",
    ]
    assert eps[0]["content"] == "请把 parser 的错误处理改成返回 Result，不要抛异常。"
    assert eps[1]["content"] == "好的，我先读一下 parser.py。"  # thinking / tool_use dropped
    assert eps[2]["content"].startswith("def parse(text):")
    # record_offset = byte offset of the line start
    assert eps[0]["record_offset"] == len(raw_lines[0]) + 1
    for e in eps:
        assert e["content_hash"] == hashlib.sha256(e["content"].encode("utf-8")).hexdigest()
        assert Path(e["source_path"]) == path
        assert e["project_id"] == "proj-a"
        assert e["source"] == CLAUDE and e["origin"] == "cli_jsonl"
        assert e["session_id"] == "cc-sess-1"
        assert e["recorded_at"] == "2025-06-01T12:00:00Z"
        assert e["file_generation"] == 0
        assert e["redaction_count"] == 0
        assert e["run_id"] is None
        assert set(e) == set(sink_mod.EPISODE_FIELDS)
    assert len({e["episode_id"] for e in eps}) == 4


def test_codex_parsing(env: Env) -> None:
    path = env.put_codex()
    report = env.run([CODEX])
    assert report.written == 3
    eps = env.sink.episodes
    assert [e["actor"] for e in eps] == ["user", "assistant", "tool"]
    assert [e["line_start"] for e in eps] == [3, 5, 7]
    assert [e["event_id"] for e in eps] == [None, "msg_cx_a1", None]
    assert {e["session_id"] for e in eps} == {"cx-sess-1"}
    assert {e["project_id"] for e in eps} == {"proj-b"}
    assert {e["source"] for e in eps} == {CODEX}
    assert {e["origin"] for e in eps} == {"cli_jsonl"}
    assert eps[0]["occurred_at"] == "2025-03-02T08:00:01.000Z"
    assert eps[0]["content"] == "Add a --dry-run flag to the exporter."
    assert eps[2]["content"] == "exporter.py\nREADME.md"
    assert all(Path(e["source_path"]) == path for e in eps)


def test_crlf_files_are_tolerated(env: Env) -> None:
    env.put_claude(newline="\r\n")
    report = env.run([CLAUDE])
    assert report.written == 4 and report.malformed == 0
    assert env.sink.episodes[0]["content"].endswith("不要抛异常。")


def test_actor_unknown_role_is_not_guessed(env: Env) -> None:
    _write(
        env.claude_file,
        [claude_line("w1", "odd role", role="user", cwd=str(env.root_a), message={"role": "reviewer", "content": "odd role"})],
    )
    _write(env.codex_file, [
        json.dumps({"timestamp": "2025-03-02T08:00:00Z", "type": "session_meta", "payload": {"id": "s", "cwd": str(env.root_a)}}),
        codex_msg("who am I", role="critic"),
    ])
    env.run()
    assert [e["actor"] for e in env.sink.episodes] == ["unknown", "unknown"]


# ---------------------------------------------------------------- incremental


def test_second_run_writes_nothing_and_append_collects_only_new(env: Env) -> None:
    path = env.put_claude()
    assert env.run([CLAUDE]).written == 4
    again = env.run([CLAUDE])
    assert (again.written, again.duplicates, again.lines_read) == (0, 0, 0)

    _append(path, [claude_line("cc-u2", "下一个问题", cwd=str(env.root_a))])
    third = env.run([CLAUDE])
    assert third.written == 1 and third.duplicates == 0
    assert env.sink.episodes[-1]["line_start"] == 7  # lines 1-6 existed
    assert len(env.sink.episodes) == 5


def test_half_line_is_kept_for_next_run(env: Env) -> None:
    path = env.claude_file
    full = claude_line("cc-u1", "first", cwd=str(env.root_a))
    second = claude_line("cc-u2", "second", cwd=str(env.root_a))
    cut = len(second) // 2
    _write(path, [full], final_newline=True)
    with path.open("ab") as fh:
        fh.write(second[:cut].encode("utf-8"))  # writer is mid-line

    r1 = env.run([CLAUDE])
    assert r1.written == 1 and r1.malformed == 0
    state = OffsetStore(env.config.offsets_path).get(path)
    assert state is not None and state.last_line == 1

    with path.open("ab") as fh:
        fh.write((second[cut:] + "\n").encode("utf-8"))
    r2 = env.run([CLAUDE])
    assert r2.written == 1 and r2.malformed == 0
    assert env.sink.episodes[-1]["content"] == "second"
    assert env.sink.episodes[-1]["line_start"] == 2


def test_corrupt_json_line_is_warned_and_skipped(env: Env) -> None:
    ok1 = claude_line("c1", "before", cwd=str(env.root_a))
    ok2 = claude_line("c2", "after", cwd=str(env.root_a))
    _write(env.claude_file, [ok1, "{this is not json", "[1, 2]", ok2])
    report = env.run([CLAUDE])
    assert report.written == 2
    assert report.malformed == 2 and len(report.warnings) == 2
    assert "malformed" in report.warnings[0] and ":2:" in report.warnings[0]
    assert [e["line_start"] for e in env.sink.episodes] == [1, 4]
    assert env.run([CLAUDE]).malformed == 0  # offset moved past the bad lines


def test_truncation_restarts_with_new_generation(env: Env) -> None:
    path = env.put_claude()
    env.run([CLAUDE])
    _write(path, [claude_line("cc-n1", "after truncation", cwd=str(env.root_a))])
    assert path.stat().st_size < OffsetStore(env.config.offsets_path).get(path).byte_offset

    report = env.run([CLAUDE])
    assert report.resets == 1 and report.written == 1
    last = env.sink.episodes[-1]
    assert last["file_generation"] == 1 and last["line_start"] == 1 and last["content"] == "after truncation"
    assert env.run([CLAUDE]).written == 0


def test_same_inode_rewrite_with_changed_prefix_is_detected(env: Env) -> None:
    path = env.put_claude()
    env.run([CLAUDE])
    # Rewrite in place, longer than before so size never drops below the offset.
    old_size = path.stat().st_size
    _write(path, [claude_line(f"rw{i}", "x" * 300 + str(i), cwd=str(env.root_a)) for i in range(4)] + ["{}"] * 8)
    assert path.stat().st_size > old_size
    report = env.run([CLAUDE])
    assert report.resets == 1
    assert report.written == 4
    assert {e["file_generation"] for e in env.sink.episodes[-4:]} == {1}


def _rotate(env: Env, path: Path, new_lines: list[str]) -> None:
    os.replace(path, env.tmp / (path.name + ".1"))  # old file stays: a new file identity
    _write(path, new_lines)


def test_rotation_replay_with_event_id_creates_no_duplicates(env: Env) -> None:
    path = env.put_claude()
    env.run([CLAUDE])
    before = len(env.sink.episodes)
    header = json.dumps({"type": "file-history-snapshot", "note": "new file after rotation"})
    new_extra = claude_line("cc-u9", "only in the new file", cwd=str(env.root_a))
    _rotate(env, path, [header, *env.fixture_lines("claude_session.jsonl"), new_extra])

    report = env.run([CLAUDE])
    assert report.resets == 1
    assert report.duplicates == 4  # all replayed events recognised by event_id
    assert report.written == 1
    assert len(env.sink.episodes) == before + 1
    assert env.sink.episodes[-1]["file_generation"] == 1
    assert env.sink.episodes[-1]["content"] == "only in the new file"


def test_rotation_replay_without_event_id_is_documented_behaviour(env: Env) -> None:
    """Records without a source event_id are keyed by file_generation, so a rotated file
    that replays old lines re-stores those records under the new generation. Records with
    an event_id (the assistant message here) are still deduplicated."""
    path = env.put_codex()
    env.run([CODEX])
    assert len(env.sink.episodes) == 3
    header = json.dumps({"timestamp": "2025-03-02T08:30:00Z", "type": "world_state", "payload": {"full": True}})
    _rotate(env, path, [header, *env.fixture_lines("codex_session.jsonl")])

    report = env.run([CODEX])
    assert report.resets == 1
    assert report.duplicates == 1  # msg_cx_a1 (has event_id)
    assert report.written == 2  # user + tool output (no event_id) replayed
    assert {e["file_generation"] for e in env.sink.episodes[3:]} == {1}
    assert env.run([CODEX]).written == 0  # but the new generation is itself idempotent


def test_offset_state_identity_helpers(tmp_path: Path) -> None:
    assert file_identity(SimpleNamespace(st_dev=1, st_ino=0)) == ""  # no inode: not compared
    assert file_identity(SimpleNamespace(st_dev=1, st_ino=7)) == "1:7"
    store = OffsetStore(tmp_path / "off.json")
    f = tmp_path / "a.jsonl"
    f.write_text("x", encoding="utf-8")
    from linkloom.v2.collect.offsets import FileState

    store.put(FileState(path=str(f), byte_offset=5, last_line=2, file_generation=3, context={"cwd": "x"}))
    store.internal_sessions.add("s1")
    store.save()
    loaded = OffsetStore(tmp_path / "off.json")
    state = loaded.get(f)
    assert (state.byte_offset, state.last_line, state.file_generation, state.context) == (5, 2, 3, {"cwd": "x"})
    assert loaded.internal_sessions == {"s1"}
    (tmp_path / "off.json").write_text("{corrupt", encoding="utf-8")
    assert OffsetStore(tmp_path / "off.json").files == {}


# ---------------------------------------------------------------- redaction & read-only


SK = "sk-" + "Ab3dE6gH9jK2mN5pQ8sT1vW4"
GH = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3"
AKIA = "AKIA" + "IOSFODNN7EXAMPLE"
PEM_BODY = "MIIEvQIBADANBgkqhkiG9w0BAQEFAASC"
PEM = f"-----BEGIN PRIVATE KEY-----\n{PEM_BODY}\n-----END PRIVATE KEY-----"


def test_secrets_are_redacted_before_storage(env: Env) -> None:
    text = f"keys: {SK} {GH} {AKIA} Authorization: Bearer abc.DEF-123_xyz456 password=hunter2hunter2\n{PEM}"
    _write(env.claude_file, [claude_line("sec1", text, cwd=str(env.root_a))])
    report = env.run([CLAUDE])
    assert report.redactor == redaction.REDACTION_IMPL
    ep = env.sink.episodes[0]
    for secret in (SK, GH, AKIA, PEM_BODY, "hunter2hunter2", "abc.DEF-123_xyz456"):
        assert secret not in ep["content"]
    assert ep["redaction_count"] >= 5
    assert report.redactions == ep["redaction_count"]
    # hash is over the redacted content
    assert ep["content_hash"] == hashlib.sha256(ep["content"].encode("utf-8")).hexdigest()
    assert ep["content_hash"] != hashlib.sha256(text.encode("utf-8")).hexdigest()


def test_builtin_redactor_covers_required_patterns() -> None:
    text = f"{SK} {GH} {AKIA} Bearer abcdefgh12345678 api_key=zzzz1234 {PEM}"
    result = redaction.builtin_redact_secrets(text)
    assert result.total == 6
    for secret in (SK, GH, AKIA, "abcdefgh12345678", "zzzz1234", PEM_BODY):
        assert secret not in result.text
    again = redaction.builtin_redact_secrets(result.text)
    assert again.text == result.text and again.total == 0  # idempotent
    assert redaction.REDACTION_IMPL in ("builtin", "linkloom.v2.security.redaction")


def test_tool_output_is_redacted_before_truncation(env: Env) -> None:
    out = "x" * 490 + " " + SK + " tail"
    line = json.dumps({
        "type": "user", "uuid": "t9", "sessionId": "cc-sess-1", "cwd": str(env.root_a),
        "timestamp": "2025-03-01T10:00:00Z",
        "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t", "content": out}]},
    })  # fmt: skip
    _write(env.claude_file, [line])
    env.run([CLAUDE])
    content = env.sink.episodes[0]["content"]
    assert "sk-" not in content and content.endswith("...[truncated]")
    assert len(content) <= 500 + len("...[truncated]")


def test_injected_redactor_is_used(env: Env) -> None:
    env.put_claude()
    seen: list[str] = []

    def fake(text: str):
        seen.append(text)
        return SimpleNamespace(text=text.upper(), findings=[1, 2])

    report = env.run([CLAUDE], redactor=fake)
    assert report.redactor == "injected"
    assert len(seen) == 4
    assert all(e["redaction_count"] == 2 for e in env.sink.episodes)
    assert env.sink.episodes[1]["content"] == env.sink.episodes[1]["content"].upper()


def test_source_logs_are_unchanged_after_collection(env: Env) -> None:
    paths = [env.put_claude(), env.put_codex()]
    for p in paths:
        os.utime(p, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))
    before = [(p.read_bytes(), p.stat().st_mtime_ns, p.stat().st_size) for p in paths]
    env.run()
    env.run()
    after = [(p.read_bytes(), p.stat().st_mtime_ns, p.stat().st_size) for p in paths]
    assert before == after
    assert sorted(p.name for p in env.claude_file.parent.iterdir()) == [env.claude_file.name]


# ---------------------------------------------------------------- drop-in


def _stage_inbox(env: Env) -> list[str]:
    env.inbox.mkdir(parents=True, exist_ok=True)
    names = ["note_with_project.md", "loose_note.txt", "chat_export.json"]
    for name in names:
        text = (FIXTURES / name).read_text(encoding="utf-8").replace("@@B@@", _json_path(env.root_b))
        (env.inbox / name).write_bytes(text.encode("utf-8"))
    return names


def test_dropin_files_are_collected_and_moved_idempotently(env: Env) -> None:
    names = _stage_inbox(env)
    outside = env.tmp / "outside.md"
    outside.write_text("not in the inbox\n", encoding="utf-8")

    report = env.run([DROPIN])
    assert report.dropin_files == 3 and report.written == 4
    assert sorted(p.name for p in env.inbox.iterdir()) == ["processed"]
    assert sorted(p.name for p in (env.inbox / "processed").iterdir()) == sorted(names)
    assert outside.read_text(encoding="utf-8") == "not in the inbox\n"

    by_content = {e["content"]: e for e in env.sink.episodes}
    note = by_content["Decision: keep SQLite as the only store."]
    assert note["project_id"] == "proj-a" and note["source"] == DROPIN and note["origin"] == "dropin"
    assert note["actor"] == "unknown" and note["event_id"] is None
    assert note["occurred_at"] == "2025-03-03T09:00:00Z" and note["session_id"] == "dropin-note"
    assert note["line_start"] == 6
    loose = by_content["Loose scratch note without any project metadata."]
    assert loose["project_id"] == UNCLASSIFIED_PROJECT_ID
    q, a = by_content["Exported question"], by_content["Exported answer"]
    assert (q["actor"], a["actor"]) == ("user", "assistant")
    assert (q["event_id"], q["project_id"]) == ("ex-1", "proj-b")
    assert report.unclassified == 1

    # Re-dropping the same files stores nothing new and still files them away.
    _stage_inbox(env)
    again = env.run([DROPIN])
    assert again.written == 0 and again.duplicates == 4 and again.dropin_files == 3
    assert sorted(p.name for p in env.inbox.iterdir()) == ["processed"]
    assert len(list((env.inbox / "processed").iterdir())) == 6
    assert len(env.sink.episodes) == 4


def test_dropin_jsonl_malformed_line_and_unparseable_json(env: Env) -> None:
    env.inbox.mkdir(parents=True)
    (env.inbox / "log.jsonl").write_text(
        '{"role": "user", "content": "one"}\nnot json\n{"role": "assistant", "content": "two"}\n', encoding="utf-8"
    )
    (env.inbox / "broken.json").write_text("{nope", encoding="utf-8")
    (env.inbox / "ignored.pdf").write_bytes(b"%PDF")
    report = env.run([DROPIN])
    assert report.written == 2 and report.malformed == 1 and report.dropin_failed == 1
    assert [e["line_start"] for e in env.sink.episodes] == [1, 3]
    assert sorted(p.name for p in env.inbox.iterdir()) == ["broken.json", "ignored.pdf", "processed"]


def test_dropin_unauthorized_project_is_not_stored(env: Env) -> None:
    env.inbox.mkdir(parents=True)
    (env.inbox / "x.md").write_text("---\nproject_id: someone-else\n---\nsecret plans\n", encoding="utf-8")
    report = env.run([DROPIN])
    assert report.written == 0 and report.skipped_unauthorized == 1 and env.sink.episodes == []


# ---------------------------------------------------------------- authorization & attribution


def test_background_collection_is_off_by_default(env: Env) -> None:
    env.put_claude()
    assert CollectConfig().background_enabled is False
    report = env.run(background=True)
    assert report.disabled_reason == "background_disabled"
    assert report.written == 0 and env.sink.episodes == []
    assert not env.config.offsets_path.exists()

    env.background_enabled = True
    assert env.run([CLAUDE], background=True).written == 4
    env.background_enabled = False
    assert env.run([CLAUDE]).duplicates == 0  # explicit (non-background) runs are still allowed


def test_unauthorized_projects_are_never_stored(env: Env) -> None:
    other = env.tmp / "work" / "not-authorized"
    paused_root = env.tmp / "work" / "paused"
    revoked_root = env.tmp / "work" / "revoked"
    env.projects += [
        AuthorizedProject("paused", str(paused_root), paused=True),
        AuthorizedProject("revoked", str(revoked_root), revoked=True),
    ]
    env.projects[0] = AuthorizedProject("proj-a", str(env.root_a), excluded=("private",))
    cwds = [other, paused_root, revoked_root / "sub", env.root_a / "private" / "deep", env.root_a / "src"]
    _write(env.claude_file, [claude_line(f"u{i}", f"msg {i}", cwd=str(c)) for i, c in enumerate(cwds)])
    report = env.run([CLAUDE])
    assert report.skipped_unauthorized == 4
    assert [(e["project_id"], e["content"]) for e in env.sink.episodes] == [("proj-a", "msg 4")]


def test_no_authorized_projects_means_no_scanning(env: Env) -> None:
    env.put_claude()
    env.projects = [AuthorizedProject("gone", str(env.root_a), revoked=True)]
    report = env.run([CLAUDE])
    assert report.disabled_reason == "no_authorized_projects"
    assert report.files_scanned == 0 and env.sink.episodes == []


def test_unidentifiable_project_goes_to_unclassified(env: Env) -> None:
    _write(env.claude_file, [
        claude_line("n1", "no cwd here", cwd=None),
        claude_line("n2", "relative cwd", cwd="some/relative/dir"),
        claude_line("n3", "known", cwd=str(env.root_a)),
    ])  # fmt: skip
    report = env.run([CLAUDE])
    got = {e["content"]: e["project_id"] for e in env.sink.episodes}
    assert got == {"no cwd here": UNCLASSIFIED_PROJECT_ID, "relative cwd": UNCLASSIFIED_PROJECT_ID, "known": "proj-a"}
    assert report.unclassified == 2
    assert UNCLASSIFIED_PROJECT_ID == "__unclassified__"


def test_longest_prefix_and_platform_case_rules(tmp_path: Path) -> None:
    outer, inner = tmp_path / "w" / "outer", tmp_path / "w" / "outer" / "inner"
    resolver = ProjectResolver([AuthorizedProject("outer", str(outer)), AuthorizedProject("inner", str(inner))])
    assert resolver.resolve(str(inner / "x")).project_id == "inner"
    assert resolver.resolve(str(outer / "y")).project_id == "outer"
    assert resolver.resolve(str(tmp_path / "w" / "outer-sibling")).denied  # prefix of a name is not a match
    upper = str(outer).upper()
    if os.name == "nt":
        assert resolver.resolve(upper).project_id == "outer"
    else:
        assert resolver.resolve(upper).denied
    # a revoked nested project is never attributed to its parent
    nested = ProjectResolver([AuthorizedProject("outer", str(outer)), AuthorizedProject("inner", str(inner), revoked=True)])
    assert nested.resolve(str(inner / "x")).denied


def test_codex_project_comes_from_session_meta_cwd_across_runs(env: Env) -> None:
    path = env.put_codex()
    env.run([CODEX])
    _append(path, [codex_msg("later message", ts="2025-03-02T09:00:00.000Z")])  # no cwd on this line
    env.run([CODEX])
    last = env.sink.episodes[-1]
    assert last["project_id"] == "proj-b" and last["session_id"] == "cx-sess-1" and last["line_start"] == 8


# ---------------------------------------------------------------- dedup keys


def test_same_text_different_actor_time_project_is_not_merged(env: Env) -> None:
    a, b = str(env.root_a), str(env.root_b)
    _write(env.claude_file, [
        claude_line("d1", "ok", role="user", cwd=a, ts="2025-03-01T10:00:00Z"),
        claude_line("d2", "ok", role="assistant", cwd=a, ts="2025-03-01T10:00:01Z"),
        claude_line("d3", "ok", role="user", cwd=a, ts="2025-03-01T10:05:00Z"),
        claude_line("d4", "ok", role="user", cwd=b, ts="2025-03-01T10:00:00Z"),
        claude_line(None, "same without id", cwd=a),
        claude_line(None, "same without id", cwd=a),
    ])  # fmt: skip
    report = env.run([CLAUDE])
    assert report.written == 6 and report.duplicates == 0
    assert {(e["project_id"], e["actor"]) for e in env.sink.episodes if e["content"] == "ok"} == {
        ("proj-a", "user"), ("proj-a", "assistant"), ("proj-b", "user"),
    }  # fmt: skip
    assert len({e["episode_id"] for e in env.sink.episodes}) == 6


def test_dedup_key_definitions() -> None:
    base = {
        "project_id": "p", "source": CLAUDE, "session_id": "s", "event_id": "e",
        "file_generation": 0, "record_offset": 10, "content_hash": "h",
    }  # fmt: skip
    k = sink_mod.dedup_key
    # event_id key ignores content / offsets / generation
    assert k(base) == k({**base, "content_hash": "other", "record_offset": 99, "file_generation": 4})
    assert k(base) != k({**base, "project_id": "q"})
    assert k(base) != k({**base, "source": CODEX})
    assert k(base) != k({**base, "session_id": "t"})
    assert k(base) != k({**base, "event_id": "f"})
    # without event_id: (project, source, generation, offset, content_hash)
    nb = {**base, "event_id": None}
    assert k(nb) != k({**nb, "file_generation": 1})
    assert k(nb) != k({**nb, "record_offset": 11})
    assert k(nb) != k({**nb, "content_hash": "x"})
    assert k(nb) != k({**nb, "project_id": "q"})
    assert k(nb) == k({**nb, "session_id": "any", "actor": "tool"})


# ---------------------------------------------------------------- internal runs


def test_internal_run_id_from_env_is_excluded(env: Env) -> None:
    _write(env.claude_file, [
        claude_line("i1", "internal prompt", cwd=str(env.root_a), run_id="run-live", sessionId="s-live"),
        claude_line("i2", "other run id", cwd=str(env.root_a), run_id="run-unrelated", sessionId="s-other"),
        claude_line("i3", "normal", cwd=str(env.root_a)),
    ])  # fmt: skip
    report = env.run([CLAUDE], env={"LINKLOOM_V2_INTERNAL_RUN_ID": "run-live"})
    assert report.skipped_internal == 1
    assert [e["content"] for e in env.sink.episodes] == ["other run id", "normal"]
    assert env.sink.episodes[0]["run_id"] == "run-unrelated"  # kept as provenance, not excluded


def test_registered_internal_ids_and_flags_are_excluded(env: Env) -> None:
    env.internal_run_ids = frozenset({"run-cfg"})
    a = str(env.root_a)
    _write(env.claude_file, [
        claude_line("m1", "from config", cwd=a, run_id="run-cfg", sessionId="s1"),
        claude_line("m2", "from param", cwd=a, run_id="run-param", sessionId="s2"),
        claude_line("m4", "flagged", cwd=a, linkloom_internal=True, sessionId="s4"),
        claude_line("m5", "kept", cwd=a),
    ])  # fmt: skip
    report = env.run([CLAUDE], internal_run_ids=["run-param"])
    assert report.skipped_internal == 3
    assert [e["content"] for e in env.sink.episodes] == ["kept"]


def test_internal_session_stays_excluded_across_incremental_runs(env: Env) -> None:
    path = env.put_codex()
    meta = json.loads(env.fixture_lines("codex_session.jsonl")[0])
    meta["payload"]["run_id"] = "run-dream-1"
    lines = env.fixture_lines("codex_session.jsonl")
    lines[0] = json.dumps(meta)
    _write(path, lines)
    report = env.run([CODEX], env={"LINKLOOM_V2_INTERNAL_RUN_ID": "run-dream-1"})
    assert report.written == 0 and report.skipped_internal == 3

    _append(path, [codex_msg("appended later, no run id on the line")])
    later = env.run([CODEX], env={})  # env no longer set: the session is remembered
    assert later.written == 0 and later.skipped_internal == 1


def test_isolated_internal_log_path_is_skipped(env: Env) -> None:
    isolated = env.claude_dir / "-internal-dream"
    env.internal_log_paths = (isolated,)
    env.put_claude()
    _write(isolated / "dream.jsonl", [claude_line("z1", "dream chatter", cwd=str(env.root_a))])
    report = env.run([CLAUDE])
    assert report.skipped_internal_files == 1
    assert "dream chatter" not in {e["content"] for e in env.sink.episodes}
    assert report.written == 4


# ---------------------------------------------------------------- sinks & dependencies


def test_jsonl_sink_persists_and_dedups_across_instances(tmp_path: Path) -> None:
    ep = {
        "episode_id": "e1", "project_id": "p", "source": CODEX, "session_id": "s", "event_id": None,
        "file_generation": 0, "record_offset": 0, "content_hash": "h", "content": "你好",
    }  # fmt: skip
    path = tmp_path / "sub" / "episodes.jsonl"
    assert JsonlSink(path).append(ep) is True
    assert JsonlSink(path).append(dict(ep)) is False
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1 and json.loads(lines[0])["content"] == "你好"


def test_default_sink_falls_back_to_jsonl_without_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "linkloom.v2.store", None)
    monkeypatch.setitem(sys.modules, "linkloom.v2.models", None)
    sink = sink_mod.default_sink(tmp_path)
    assert isinstance(sink, JsonlSink) and sink.path == tmp_path / "collected_episodes.jsonl"


def test_default_sink_adapts_store_module(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    @dataclasses.dataclass
    class Episode:
        episode_id: str
        project_id: str
        content: str

    models = types.ModuleType("linkloom.v2.models")
    models.Episode = Episode
    store = types.ModuleType("linkloom.v2.store")

    def connect(db_path=None):
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE TABLE l2_episodes (episode_id TEXT PRIMARY KEY, project_id TEXT, content TEXT)")
        return conn

    def append_episode(conn, ep):
        conn.execute("INSERT OR IGNORE INTO l2_episodes VALUES (?, ?, ?)", (ep.episode_id, ep.project_id, ep.content))
        return ep.episode_id

    store.connect, store.init_db, store.append_episode = connect, lambda conn: None, append_episode
    monkeypatch.setitem(sys.modules, "linkloom.v2.store", store)
    monkeypatch.setitem(sys.modules, "linkloom.v2.models", models)

    sink = sink_mod.default_sink(tmp_path)
    assert isinstance(sink, sink_mod.StoreSink)
    ep = {"episode_id": "e1", "project_id": "p", "content": "c", "unknown_extra_field": 1}
    assert sink.append(ep) is True
    assert sink.append(dict(ep)) is False
    sink.close()


# ---------------------------------------------------------------- command


def test_collect_command_runs_once_and_reports(env: Env, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    env.put_claude()
    cfg = env.tmp / "collect.json"
    cfg.write_text(
        json.dumps({
            "home": str(env.home), "claude_dir": str(env.claude_dir), "codex_dir": str(env.codex_dir),
            "projects": [{"project_id": "proj-a", "root_path": str(env.root_a)}],
        }),
        encoding="utf-8",
    )  # fmt: skip
    episodes = env.tmp / "cli_episodes.jsonl"
    monkeypatch.setattr(collector_mod, "default_sink", lambda home: JsonlSink(episodes))

    assert command.main(["--once", "--source", "claude_code", "--config", str(cfg), "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["written"] == 4 and out["disabled_reason"] == ""
    assert len(episodes.read_text(encoding="utf-8").splitlines()) == 4

    assert command.main(["--once", "--config", str(cfg)]) == 0
    assert "collected 0 new" in capsys.readouterr().out

    assert command.main(["--once", "--background", "--config", str(cfg), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["disabled_reason"] == "background_disabled"


def test_command_registers_only_when_cli_module_exists(monkeypatch: pytest.MonkeyPatch) -> None:
    # Once #153 is integrated, ``linkloom.v2.cli`` exists and importing the collect
    # package binds it as an attribute of ``linkloom.v2``. ``from linkloom.v2 import cli``
    # returns that attribute before consulting ``sys.modules``, so simulate the
    # pre-#153 world by removing both the module entry and the package attribute.
    import linkloom.v2 as v2_pkg

    monkeypatch.delattr(v2_pkg, "cli", raising=False)
    monkeypatch.setitem(sys.modules, "linkloom.v2.cli", None)  # import fails
    assert command.register() is False

    registered: dict = {}
    fake_cli = types.ModuleType("linkloom.v2.cli")
    fake_cli.register_command = lambda name, handler: registered.__setitem__(name, handler)
    monkeypatch.setitem(sys.modules, "linkloom.v2.cli", fake_cli)
    assert command.register() is True
    assert registered["collect"] is command.main


def test_unknown_source_is_rejected(env: Env) -> None:
    with pytest.raises(ValueError, match="unknown source"):
        env.run(["nope"])


# ---------------------------------------------------------------- review fixes


def test_missing_session_timestamp_stays_unknown(env: Env) -> None:
    line = json.dumps({
        "type": "user", "uuid": "no-ts", "sessionId": "cc-sess-1", "cwd": str(env.root_a),
        "message": {"role": "user", "content": "message without a timestamp"},
    })  # fmt: skip
    _write(env.claude_file, [line])
    env.run([CLAUDE])
    (ep,) = env.sink.episodes
    assert ep["occurred_at"] is None
    assert ep["recorded_at"] == "2025-06-01T12:00:00Z"


def test_same_text_same_offset_in_two_files_is_not_merged(env: Env) -> None:
    body = "identical note dropped under two names"
    env.inbox.mkdir(parents=True)
    (env.inbox / "one.txt").write_text(body, encoding="utf-8")
    (env.inbox / "two.txt").write_text(body, encoding="utf-8")
    report = env.run([DROPIN])
    assert report.written == 2
    assert sorted(Path(e["source_path"]).name for e in env.sink.episodes) == ["one.txt", "two.txt"]
    # Re-dropping the same names is still idempotent.
    (env.inbox / "one.txt").write_text(body, encoding="utf-8")
    assert env.run([DROPIN]).written == 0



# ---------------------------------------------------------------- 3-layer self-collection defense


def _internal_env(env: Env) -> Path:
    runner = env.home / "internal-runner"
    runner.mkdir(parents=True, exist_ok=True)
    return runner


def test_layer1_path_internal_runner_dir_and_session_cwd(env: Env) -> None:
    from linkloom.v2.collect.common import INTERNAL_DREAM_SENTINEL  # noqa: F401

    runner = _internal_env(env)
    a = str(env.root_a)
    # (a) a log file physically under the default internal runner dir is never read
    _write(runner / "logs" / "dream.jsonl", [claude_line("p0", "dream log under runner", cwd=a)])
    saved_claude_dir = env.claude_dir
    env.claude_dir = runner / "logs"
    report = env.run([CLAUDE])
    assert report.skipped_internal_files == 1 and report.written == 0
    env.claude_dir = saved_claude_dir

    # (b) a session whose cwd is the internal runner dir (Dream CLI cwd) is excluded
    _write(env.claude_file, [
        claude_line("p1", "dream prompt run in runner cwd", cwd=str(runner / "work")),
        claude_line("p2", "normal", cwd=a, sessionId="s-normal"),
    ])  # fmt: skip
    report = env.run([CLAUDE])
    assert report.skipped_internal_by_layer == {"path": 1}
    assert [e["content"] for e in env.sink.episodes] == ["normal"]

    # (c) a sibling directory sharing the prefix string is NOT internal
    sibling = env.claude_dir / "internal-runner"
    _write(sibling / "s.jsonl", [claude_line("p3", "sibling dir name", cwd=a, sessionId="s-sib")])
    report = env.run([CLAUDE])
    assert report.skipped_internal_files == 0 and report.written == 1


def test_layer1_path_is_normalised_across_dotdot_and_symlinks(env: Env, tmp_path: Path) -> None:
    runner = _internal_env(env)
    _write(env.claude_file, [
        claude_line("d1", "dotdot cwd", cwd=str(env.home / "inbox" / ".." / "internal-runner" / "x")),
    ])
    assert env.run([CLAUDE]).skipped_internal_by_layer == {"path": 1}

    link = tmp_path / "runner-link"
    try:
        link.symlink_to(runner, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks not available")
    _write(env.claude_file, [
        claude_line("d1", "dotdot cwd", cwd=str(env.home / "inbox" / ".." / "internal-runner" / "x")),
        claude_line("d2", "symlink cwd", cwd=str(link / "y"), sessionId="s-link"),
    ])
    report = env.run([CLAUDE])
    assert report.written == 0 and report.skipped_internal_by_layer == {"path": 1}


def test_layer1_configured_internal_runner_dir(env: Env) -> None:
    a = str(env.root_a)
    custom = env.tmp / "custom-internal"
    env.internal_runner_dir = custom
    _write(env.claude_file, [
        claude_line("c1", "custom runner", cwd=str(custom)),
        claude_line("c2", "normal", cwd=a, sessionId="s2"),
    ])
    report = env.run([CLAUDE])
    assert report.skipped_internal_by_layer == {"path": 1}
    assert [e["content"] for e in env.sink.episodes] == ["normal"]
    # the default location is no longer internal once a custom dir is configured
    default_runner = env.home / "internal-runner"
    _write(default_runner / "d.jsonl", [claude_line("c3", "under default dir", cwd=a, sessionId="s3")])
    saved = env.claude_dir
    env.claude_dir = default_runner
    report = env.run([CLAUDE])
    env.claude_dir = saved
    assert report.skipped_internal_files == 0 and report.written == 1
    loaded = CollectConfig.from_dict({"home": str(env.home), "internal_runner_dir": str(custom)})
    assert loaded.internal_runner_dir == custom
    assert CollectConfig(home=env.home).internal_runner_dir == env.home / "internal-runner"


def test_layer2_metadata_run_id_only(env: Env) -> None:
    a = str(env.root_a)
    _write(env.claude_file, [
        claude_line("r1", "env run", cwd=a, run_id="run-live", sessionId="s1"),
        claude_line("r2", "metadata key", cwd=a, sessionId="s2", LINKLOOM_V2_INTERNAL_RUN_ID="run-live"),
        claude_line("r3", "flag", cwd=a, linkloom_internal=True, sessionId="s3"),
        claude_line("r4", "unrelated run", cwd=a, run_id="run-other", sessionId="s4"),
    ])
    report = env.run([CLAUDE], env={"LINKLOOM_V2_INTERNAL_RUN_ID": "run-live"})
    assert report.skipped_internal_by_layer == {"metadata": 3}
    assert [e["content"] for e in env.sink.episodes] == ["unrelated run"]


def test_layer3_content_sentinel_only_at_header(env: Env) -> None:
    from linkloom.v2.collect.common import INTERNAL_DREAM_SENTINEL

    assert INTERNAL_DREAM_SENTINEL == "[LINKLOOM_INTERNAL_DREAM_RUN]"
    a = str(env.root_a)
    _write(env.claude_file, [
        claude_line("s1", INTERNAL_DREAM_SENTINEL + " consolidate project memory", cwd=a, sessionId="s1"),
        claude_line("s2", "assistant reply in dream session", cwd=a, role="assistant", sessionId="s1"),
        claude_line("s3", "\n  " + INTERNAL_DREAM_SENTINEL + " leading whitespace", cwd=a, sessionId="s3"),
        claude_line("s4", "user quoting " + INTERNAL_DREAM_SENTINEL + " mid text", cwd=a, sessionId="s4"),
        claude_line("s5", "normal", cwd=a, sessionId="s5"),
    ])
    report = env.run([CLAUDE])
    assert report.skipped_internal_by_layer == {"sentinel": 2, "session": 1}
    assert sorted(e["content"] for e in env.sink.episodes) == sorted(
        ["user quoting " + INTERNAL_DREAM_SENTINEL + " mid text", "normal"]
    )

    # Codex: sentinel in the first user message excludes the whole session, across runs.
    codex = env.put_codex()
    lines = env.fixture_lines("codex_session.jsonl")
    lines[2] = codex_msg(INTERNAL_DREAM_SENTINEL + " dream")
    _write(codex, lines)
    sink2 = MemorySink()
    rep = env.run([CODEX], sink=sink2)
    assert rep.written == 0 and rep.skipped_internal == 3
    _append(codex, [codex_msg("later assistant output", role="assistant")])
    assert env.run([CODEX], sink=sink2).written == 0


def test_three_layers_together(env: Env) -> None:
    from linkloom.v2.collect.common import INTERNAL_DREAM_SENTINEL

    runner = env.claude_dir / "internal-runner"
    runner.mkdir(parents=True)
    a = str(env.root_a)
    _write(runner / "dream.jsonl", [claude_line("x0", "file under runner", cwd=a)])
    _write(env.claude_file, [
        claude_line("t1", INTERNAL_DREAM_SENTINEL + " all layers", cwd=str(runner), run_id="run-x", sessionId="all"),
        claude_line("t2", "path only", cwd=str(runner), sessionId="p"),
        claude_line("t3", "metadata only", cwd=a, run_id="run-x", sessionId="m"),
        claude_line("t4", INTERNAL_DREAM_SENTINEL + " sentinel only", cwd=a, sessionId="s"),
        claude_line("t5", "ordinary", cwd=a, sessionId="o"),
    ])
    env.internal_runner_dir = runner
    # the scanned tree contains the runner dir as a sub-directory
    report = env.run([CLAUDE], env={"LINKLOOM_V2_INTERNAL_RUN_ID": "run-x"})
    assert report.skipped_internal_files == 1
    assert report.skipped_internal_by_layer == {"path": 2, "metadata": 1, "sentinel": 1}
    assert [e["content"] for e in env.sink.episodes] == ["ordinary"]
    assert env.run([CLAUDE]).written == 0


def test_dropin_internal_sentinel_and_run_id_are_excluded(env: Env) -> None:
    from linkloom.v2.collect.common import INTERNAL_DREAM_SENTINEL

    env.inbox.mkdir(parents=True)
    (env.inbox / "dream.txt").write_text(INTERNAL_DREAM_SENTINEL + "\ndream output", encoding="utf-8")
    (env.inbox / "note.txt").write_text("ordinary drop-in note", encoding="utf-8")
    report = env.run([DROPIN])
    assert report.skipped_internal_by_layer == {"sentinel": 1}
    assert [e["content"] for e in env.sink.episodes] == ["ordinary drop-in note"]
