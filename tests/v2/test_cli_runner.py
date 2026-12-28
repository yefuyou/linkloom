"""Offline tests for the CLI inference backend (uses fixture fake CLI)."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from linkloom.v2.inference import (
    ApiNotConfiguredError,
    ApiRunner,
    CliDreamRunner,
    CLIInvalidJSONError,
    CLINonZeroExitError,
    CLINotInstalledError,
    CLINotLoggedInError,
    CliRunner,
    CLITimeoutError,
    FakeRunner,
    RunnerError,
    get_runner,
)
from linkloom.v2.inference.cli_runner import parse_order, sanitized_env

FAKE = Path(__file__).parent / "fixtures" / "fake_cli" / "fake_cli.py"
SCHEMA = {"type": "object", "properties": {"answer": {"type": "integer"}}}


def make(cli: str = "claude", mode: str = "success", record: Path | None = None) -> CliRunner:
    extra = {"FAKE_CLI_MODE": mode}
    if record:
        extra["FAKE_CLI_RECORD"] = str(record)
    return CliRunner(cli, executable=FAKE, extra_env=extra)


def test_fixture_exists_and_resolves() -> None:
    assert FAKE.is_file()
    assert CliRunner("claude", executable=FAKE).resolve_executable() == str(FAKE)


def test_py_executable_runs_via_current_interpreter(tmp_path: Path) -> None:
    rec = tmp_path / "rec.json"
    make("claude", record=rec).run("x")
    assert json.loads(rec.read_text())["argv"][0] == "-p"


def test_extra_env_cannot_inject_secrets(tmp_path: Path) -> None:
    rec = tmp_path / "rec.json"
    extra = {
        "OPENAI_API_KEY": "leak",
        "FAKE_CLI_API_KEY": "leak",
        "FAKE_CLI_MODE": "success",
        "FAKE_CLI_RECORD": str(rec),
    }
    CliRunner("claude", executable=FAKE, extra_env=extra).run("x")
    env = json.loads(rec.read_text())["env"]
    assert "OPENAI_API_KEY" not in env and "FAKE_CLI_API_KEY" not in env
    assert env["FAKE_CLI_MODE"] == "success"


@pytest.mark.parametrize(
    ("stderr", "logged_in"),
    [
        ("failed to write login cache", True),
        ("authentication header malformed", True),
        ("Not logged in", False),
        ("Please log in again", False),
        ("Error: not authenticated", False),
        ("HTTP 401", False),
        ("Authentication required", False),
        ("invalid API key", False),
    ],
)
def test_login_markers(stderr: str, logged_in: bool) -> None:
    runner = CliRunner("claude", executable=FAKE)
    expected = CLINonZeroExitError if logged_in else CLINotLoggedInError
    with pytest.raises(expected):
        runner._raise_failure("", stderr, 1)


def test_claude_envelope_success() -> None:
    result = make("claude").run("hi", json_schema=SCHEMA)
    assert result.parsed_json == {"answer": 42}
    assert result.runner == "claude"
    assert result.usage == {"input_tokens": 5, "output_tokens": 7}
    assert result.duration_ms >= 0


def test_claude_structured_output_field() -> None:
    result = make("claude", "structured").run("hi", json_schema=SCHEMA)
    assert result.parsed_json == {"answer": 42}
    assert result.text == "done"


def test_codex_success_has_no_usage(tmp_path: Path) -> None:
    rec = tmp_path / "rec.json"
    result = make("codex", record=rec).run("hi", json_schema=SCHEMA)
    assert result.parsed_json == {"answer": 42}
    assert result.usage is None
    data = json.loads(rec.read_text())
    assert data["argv"][0] == "exec" and data["argv"][-1] == "-"
    assert json.loads(data["schema_text"]) == SCHEMA
    assert not os.path.exists(data["schema_file"])  # temp schema cleaned up


def test_claude_passes_schema_flag(tmp_path: Path) -> None:
    rec = tmp_path / "rec.json"
    make("claude", record=rec).run("hi", json_schema=SCHEMA)
    argv = json.loads(rec.read_text())["argv"]
    assert argv[:3] == ["-p", "--output-format", "json"]
    assert json.loads(argv[argv.index("--json-schema") + 1]) == SCHEMA


@pytest.mark.parametrize("cli", ["claude", "codex"])
def test_plain_json_and_fenced(cli: str) -> None:
    assert make(cli, "plain_json").run("x").parsed_json == {"answer": 42}
    assert make(cli, "fenced").run("x", json_schema=SCHEMA).parsed_json == {"answer": 42}


def test_plain_text_without_schema_is_allowed() -> None:
    result = make("codex", "text").run("x")
    assert result.text == "plain text answer"
    assert result.parsed_json is None


@pytest.mark.parametrize("cli", ["claude", "codex"])
def test_invalid_json_with_schema(cli: str) -> None:
    with pytest.raises(CLIInvalidJSONError):
        make(cli, "invalid_json").run("x", json_schema=SCHEMA)
    with pytest.raises(CLIInvalidJSONError):
        make(cli, "text").run("x", json_schema=SCHEMA)


def test_timeout_raises_and_kills() -> None:
    with pytest.raises(CLITimeoutError):
        make(mode="timeout").run("x", timeout_s=0.5)


def test_nonzero_exit_has_code_and_redacted_excerpt() -> None:
    with pytest.raises(CLINonZeroExitError) as info:
        make(mode="nonzero").run("x")
    assert info.value.exit_code == 3
    assert "boom" in info.value.stderr_excerpt
    assert "sk-abcdefghijklmnopqrstuvwxyz123456" not in str(info.value)


def test_not_logged_in() -> None:
    with pytest.raises(CLINotLoggedInError) as info:
        make(mode="not_logged_in").run("x")
    assert info.value.exit_code == 1


def test_envelope_error_not_logged_in() -> None:
    with pytest.raises(CLINotLoggedInError):
        make("claude", "envelope_not_logged_in").run("x")


def test_errors_share_base() -> None:
    for exc in (CLINotInstalledError, CLINotLoggedInError, CLITimeoutError, CLINonZeroExitError, CLIInvalidJSONError):
        assert issubclass(exc, RunnerError)


def test_prompt_via_stdin_not_argv(tmp_path: Path) -> None:
    rec = tmp_path / "rec.json"
    make("claude", record=rec).run("SECRET-PROMPT-ΩΩ", json_schema=SCHEMA)
    data = json.loads(rec.read_text(encoding="utf-8"))
    assert data["stdin"] == "SECRET-PROMPT-ΩΩ"
    assert data["env"].get("PYTHONUTF8") == "1"
    assert data["env"].get("PYTHONIOENCODING") == "utf-8"
    assert all("SECRET-PROMPT" not in a for a in data["argv"])


def test_sensitive_env_not_inherited(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for k in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GITHUB_TOKEN", "MY_SECRET"):
        monkeypatch.setenv(k, "leak")
    monkeypatch.setenv("LC_ALL", "C.UTF-8")
    rec = tmp_path / "rec.json"
    make(record=rec).run("x")
    env = json.loads(rec.read_text())["env"]
    for k in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GITHUB_TOKEN", "MY_SECRET"):
        assert k not in env
    assert env.get("LC_ALL") == "C.UTF-8"
    assert "PATH" in env


def test_sanitized_env_allowlist() -> None:
    src = {"PATH": "/bin", "CODEX_HOME": "/c", "LC_CTYPE": "x", "FOO_TOKEN": "t", "OPENAI_API_KEY": "k"}
    assert sanitized_env(src) == {"PATH": "/bin", "CODEX_HOME": "/c", "LC_CTYPE": "x"}


def test_not_installed(tmp_path: Path) -> None:
    runner = CliRunner("claude", executable=tmp_path / "missing")
    assert not runner.available()
    with pytest.raises(CLINotInstalledError):
        runner.run("x")
    with pytest.raises(CLINotInstalledError):
        CliDreamRunner(executables={"claude": tmp_path / "a", "codex": tmp_path / "b"}).run("x")


def test_detection_order_configurable(tmp_path: Path) -> None:
    both = {"claude": FAKE, "codex": FAKE}
    assert CliDreamRunner("codex,claude", executables=both).select().name == "codex"
    assert CliDreamRunner(["claude", "codex"], executables=both).select().name == "claude"
    assert CliDreamRunner(env={"LINKLOOM_V2_CLI_ORDER": "codex,claude"}, executables=both).select().name == "codex"
    only_claude = {"claude": FAKE, "codex": tmp_path / "missing"}
    assert CliDreamRunner("codex,claude", executables=only_claude).select().name == "claude"
    with pytest.raises(ValueError):
        parse_order("gemini")


def test_dispatcher_runs_selected() -> None:
    runner = CliDreamRunner("codex", executables={"codex": FAKE}, extra_env={"FAKE_CLI_MODE": "plain_json"})
    assert runner.available()
    assert runner.run("x").runner == "codex"


def test_no_silent_api_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(ApiRunner, "run", lambda self, prompt, **kw: calls.append(prompt))
    env = {"LINKLOOM_V2_API_KEY": "k", "LINKLOOM_V2_API_MODEL": "m"}  # configured but not selected
    runner = get_runner(env, cli_runner=make(mode="not_logged_in"))
    assert not isinstance(runner, ApiRunner)
    with pytest.raises(CLINotLoggedInError):
        runner.run("x")
    assert calls == []


def test_get_runner_defaults_to_cli() -> None:
    assert isinstance(get_runner({}), CliDreamRunner)


def test_api_selected_but_unconfigured() -> None:
    with pytest.raises(ApiNotConfiguredError):
        get_runner({"LINKLOOM_V2_RUNNER": "api"})
    with pytest.raises(ApiNotConfiguredError):
        ApiRunner(env={}).run("x")


def test_api_runner_with_fake_transport() -> None:
    seen: dict = {}

    def transport(url: str, headers: dict, body: bytes, timeout: float) -> bytes:
        seen.update(url=url, headers=headers, body=json.loads(body))
        return json.dumps({"choices": [{"message": {"content": '{"a": 1}'}}], "usage": {"total_tokens": 3}}).encode()

    env = {"LINKLOOM_V2_RUNNER": "api", "LINKLOOM_V2_API_KEY": "k", "LINKLOOM_V2_API_MODEL": "m"}
    runner = get_runner(env, transport=transport)
    result = runner.run("hello", json_schema={"type": "object"})
    assert isinstance(runner, ApiRunner)
    assert result.parsed_json == {"a": 1} and result.usage == {"total_tokens": 3} and result.runner == "api"
    assert seen["url"].endswith("/chat/completions")
    assert seen["body"]["messages"][0]["content"] == "hello"


def test_fake_runner() -> None:
    fake = FakeRunner(['{"a": 1}', RuntimeError("x")], by_prompt={"p": {"b": 2}})
    assert fake.run("p").parsed_json == {"b": 2}
    assert fake.run("q", json_schema={}).parsed_json == {"a": 1}
    with pytest.raises(RuntimeError):
        fake.run("r")
    assert [c.prompt for c in fake.calls] == ["p", "q", "r"]


def test_internal_run_id_passes_allowlist_but_secrets_stay_stripped(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("LINKLOOM_V2_INTERNAL_RUN_ID", "dream-from-env")
    monkeypatch.setenv("LINKLOOM_V2_INTERNAL_TOKEN", "leak")
    rec = tmp_path / "rec.json"
    extra = {
        "LINKLOOM_V2_INTERNAL_RUN_ID": "dream-42",
        "LINKLOOM_V2_OTHER": "drop",
        "OPENAI_API_KEY": "leak",
        "FAKE_CLI_MODE": "success",
        "FAKE_CLI_RECORD": str(rec),
    }
    CliRunner("claude", executable=FAKE, extra_env=extra).run("x")
    env = json.loads(rec.read_text())["env"]
    assert env["LINKLOOM_V2_INTERNAL_RUN_ID"] == "dream-42"
    for k in ("LINKLOOM_V2_INTERNAL_TOKEN", "LINKLOOM_V2_OTHER", "OPENAI_API_KEY"):
        assert k not in env
    assert sanitized_env({"LINKLOOM_V2_INTERNAL_RUN_ID": "r", "GITHUB_TOKEN": "t"}) == {
        "LINKLOOM_V2_INTERNAL_RUN_ID": "r"
    }


def test_internal_run_id_inherited_from_environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("LINKLOOM_V2_INTERNAL_RUN_ID", "dream-env")
    rec = tmp_path / "rec.json"
    make(record=rec).run("x")
    assert json.loads(rec.read_text())["env"]["LINKLOOM_V2_INTERNAL_RUN_ID"] == "dream-env"


def test_cwd_defaults_to_parent_process(tmp_path: Path) -> None:
    rec = tmp_path / "rec.json"
    make(record=rec).run("x")
    assert Path(json.loads(rec.read_text())["cwd"]).resolve() == Path.cwd().resolve()


def test_cwd_constructor_and_run_override(tmp_path: Path) -> None:
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    rec = tmp_path / "rec.json"
    runner = CliRunner(
        "codex", executable=FAKE, extra_env={"FAKE_CLI_MODE": "success", "FAKE_CLI_RECORD": str(rec)}, cwd=a
    )
    runner.run("x")
    assert Path(json.loads(rec.read_text())["cwd"]).resolve() == a.resolve()
    runner.run("x", cwd=b)
    assert Path(json.loads(rec.read_text())["cwd"]).resolve() == b.resolve()


def test_dispatcher_forwards_cwd(tmp_path: Path) -> None:
    work = tmp_path / "isolated"
    work.mkdir()
    rec = tmp_path / "rec.json"
    runner = CliDreamRunner(
        "claude",
        executables={"claude": FAKE},
        extra_env={"FAKE_CLI_MODE": "plain_json", "FAKE_CLI_RECORD": str(rec)},
        cwd=work,
    )
    runner.run("x")
    assert Path(json.loads(rec.read_text())["cwd"]).resolve() == work.resolve()


NO_PERSIST = {"claude": "--no-session-persistence", "codex": "--ephemeral"}


_BOTH_NO_PERSIST = set(NO_PERSIST.values())


@pytest.mark.parametrize("cli", ["claude", "codex"])
def test_no_persist_flag_only_when_requested(cli: str, tmp_path: Path) -> None:
    rec = tmp_path / "rec.json"
    make(cli, record=rec).run("x", json_schema=SCHEMA)
    argv = json.loads(rec.read_text())["argv"]
    assert not _BOTH_NO_PERSIST & set(argv)
    assert argv[-1] == "-" if cli == "codex" else argv[:3] == ["-p", "--output-format", "json"]

    make(cli, record=rec).run("x", json_schema=SCHEMA, no_persist=True)
    argv = json.loads(rec.read_text())["argv"]
    assert NO_PERSIST[cli] in argv
    if cli == "codex":
        assert argv[0] == "exec" and argv[-1] == "-"

    CliRunner(cli, executable=FAKE, extra_env={"FAKE_CLI_RECORD": str(rec)}, no_persist=True).run("x")
    assert NO_PERSIST[cli] in json.loads(rec.read_text())["argv"]
