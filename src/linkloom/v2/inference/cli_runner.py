"""Zero-API-key backend that drives a locally installed claude/codex CLI."""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Mapping, Sequence
from pathlib import Path

from linkloom.v2.inference.base import (
    CLIError,
    CLIInvalidJSONError,
    CLINonZeroExitError,
    CLINotInstalledError,
    CLINotLoggedInError,
    CLITimeoutError,
    RunResult,
)
from linkloom.v2.security.redaction import redact_secrets

SUPPORTED_CLIS = ("claude", "codex")
ORDER_ENV = "LINKLOOM_V2_CLI_ORDER"
_ENV_ALLOW = frozenset(
    {
        "PATH", "HOME", "USER", "LOGNAME", "LANG", "TERM", "TMPDIR", "SHELL",
        "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME",
        "CLAUDE_CONFIG_DIR", "CODEX_HOME",
        # Internal Dream run marker so collectors can skip LinkLoom's own CLI sessions.
        "LINKLOOM_V2_INTERNAL_RUN_ID",
        # UTF-8 stdio settings so child Python CLIs match our UTF-8 pipes on Windows.
        "PYTHONUTF8", "PYTHONIOENCODING",
        # Windows basics needed to start processes (no secrets).
        "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP",
        "USERPROFILE", "APPDATA", "LOCALAPPDATA",
    }
)
_TEST_ENV_PREFIX = "FAKE_CLI_"
_SECRET_NAME = re.compile(r"key|token|secret|passw|pwd|credential", re.IGNORECASE)
_IS_WINDOWS = os.name == "nt"
_LOGIN_MARKERS = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"\bnot\s+logged\s+in\b",
        r"\bnot\s+authenticated\b",
        r"\bplease\s+log\s?in\b",
        r"\brun\s+/login\b",
        r"\bunauthorized\b",
        r"\bauthentication\s+required\b",
        r"\binvalid\s+api[\s_-]?key\b",
        r"\b401\b",
    )
)
_FENCE = re.compile(r"```(?:json)?\s*\n?(.*?)\n?```", re.DOTALL | re.IGNORECASE)
_EXCERPT_LIMIT = 300
# Flags that stop the CLI from writing this internal session to disk (print/exec mode only).
_NO_PERSIST_FLAGS = {"claude": "--no-session-persistence", "codex": "--ephemeral"}


def sanitized_env(source: Mapping[str, str] | None = None) -> dict[str, str]:
    """Return only allowlisted variables (no API keys, tokens or secrets)."""
    source = os.environ if source is None else source
    return {k: v for k, v in source.items() if _allowed_name(k)}


def _allowed_name(name: str, *, allow_test_prefix: bool = False) -> bool:
    if allow_test_prefix and name.startswith(_TEST_ENV_PREFIX):
        return not _SECRET_NAME.search(name)
    key = name.upper() if _IS_WINDOWS else name
    return key in _ENV_ALLOW or key.startswith("LC_")


def _kill_tree(proc: subprocess.Popen) -> None:
    """Kill the process and its children (process group on POSIX, taskkill /T on Windows)."""
    if _IS_WINDOWS:
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        proc.kill()
        return
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        proc.kill()


def parse_order(raw: str | Sequence[str] | None, env: Mapping[str, str] | None = None) -> tuple[str, ...]:
    """Resolve detection order from an argument, ``LINKLOOM_V2_CLI_ORDER`` or the default."""
    if raw is None:
        raw = (os.environ if env is None else env).get(ORDER_ENV) or SUPPORTED_CLIS
    items = raw.split(",") if isinstance(raw, str) else list(raw)
    order = tuple(i.strip().lower() for i in items if i.strip())
    unknown = [i for i in order if i not in SUPPORTED_CLIS]
    if unknown or not order:
        raise ValueError(f"Invalid CLI order {raw!r}; supported: {', '.join(SUPPORTED_CLIS)}")
    return order


def _excerpt(*streams: str) -> str:
    redacted = redact_secrets("\n".join(s for s in streams if s).strip()).text
    return redacted[:_EXCERPT_LIMIT]


def _loads_structured(text: str) -> dict | list | None:
    """Parse JSON object/array from text, tolerating a ```json fence."""
    candidates = [text.strip()]
    candidates += [m.strip() for m in _FENCE.findall(text)]
    for cand in candidates:
        try:
            value = json.loads(cand)
        except ValueError:
            continue
        if isinstance(value, (dict, list)):
            return value
    return None


class CliRunner:
    """Runs one specific CLI (``claude`` or ``codex``) in non-interactive mode."""

    def __init__(
        self,
        cli: str,
        *,
        executable: str | os.PathLike[str] | None = None,
        extra_env: Mapping[str, str] | None = None,
        env: Mapping[str, str] | None = None,
        cwd: str | os.PathLike[str] | None = None,
        no_persist: bool = False,
    ) -> None:
        if cli not in SUPPORTED_CLIS:
            raise ValueError(f"Unsupported CLI {cli!r}")
        self.name = cli
        self._executable = str(executable) if executable is not None else None
        self._extra_env = dict(extra_env or {})
        self._env = env
        self._cwd = cwd
        self._no_persist = no_persist

    def resolve_executable(self) -> str | None:
        """Absolute path of the executable, or None if not installed."""
        if self._executable is not None:
            p = self._executable
            if os.path.isfile(p) and (p.lower().endswith(".py") or os.access(p, os.X_OK)):
                return p
            return shutil.which(p)
        return shutil.which(self.name, path=(self._env or os.environ).get("PATH"))

    def available(self) -> bool:
        return self.resolve_executable() is not None

    def run(
        self,
        prompt: str,
        *,
        json_schema: dict | None = None,
        timeout_s: float = 300,
        cwd: str | os.PathLike[str] | None = None,
        no_persist: bool | None = None,
    ) -> RunResult:
        """Run the CLI. ``cwd`` overrides the constructor value; ``no_persist=True`` adds the CLI's no-disk-session flag."""
        exe = self.resolve_executable()
        if exe is None:
            raise CLINotInstalledError(f"{self.name} CLI is not installed or not executable")
        run_cwd = self._cwd if cwd is None else cwd
        persist_off = self._no_persist if no_persist is None else no_persist
        schema_file: str | None = None
        try:
            if json_schema is not None and self.name == "codex":
                fd, schema_file = tempfile.mkstemp(prefix="linkloom-schema-", suffix=".json")
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump(json_schema, fh)
            argv = self._argv(exe, json_schema, schema_file, no_persist=persist_off)
            start = time.monotonic()
            stdout, stderr, code = self._execute(argv, prompt, timeout_s, cwd=run_cwd)
            duration_ms = int((time.monotonic() - start) * 1000)
        finally:
            if schema_file:
                Path(schema_file).unlink(missing_ok=True)
        if code != 0:
            self._raise_failure(stdout, stderr, code)
        return self._parse(stdout, stderr, json_schema is not None, duration_ms)

    def _argv(
        self, exe: str, json_schema: dict | None, schema_file: str | None, *, no_persist: bool = False
    ) -> list[str]:
        # A .py file cannot be executed directly on Windows (and may lack +x elsewhere).
        prefix = [sys.executable, exe] if exe.lower().endswith(".py") else [exe]
        return prefix + self._cli_args(json_schema, schema_file, no_persist=no_persist)

    def _cli_args(
        self, json_schema: dict | None, schema_file: str | None, *, no_persist: bool = False
    ) -> list[str]:
        if self.name == "claude":
            argv = ["-p", "--output-format", "json"]
            if json_schema is not None:
                argv += ["--json-schema", json.dumps(json_schema)]
            if no_persist:
                argv.append(_NO_PERSIST_FLAGS["claude"])
            return argv
        argv = ["exec"]
        if no_persist:
            argv.append(_NO_PERSIST_FLAGS["codex"])
        if schema_file:
            argv += ["--output-schema", schema_file]
        return argv + ["-"]

    def _execute(
        self, argv: list[str], prompt: str, timeout_s: float, *, cwd: str | os.PathLike[str] | None = None
    ) -> tuple[str, str, int]:
        extra = {k: v for k, v in self._extra_env.items() if _allowed_name(k, allow_test_prefix=True)}
        env = sanitized_env(self._env) | extra
        # CliRunner always writes/reads UTF-8 on stdio pipes; ensure Python CLIs on Windows use UTF-8 too.
        env.setdefault("PYTHONUTF8", "1")
        env.setdefault("PYTHONIOENCODING", "utf-8")
        popen_kwargs: dict = (
            {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if _IS_WINDOWS else {"start_new_session": True}
        )
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=None if cwd is None else os.fspath(cwd),
            **popen_kwargs,
        )
        try:
            stdout, stderr = proc.communicate(prompt, timeout=timeout_s)
        except subprocess.TimeoutExpired as exc:
            _kill_tree(proc)
            _, err = proc.communicate()
            raise CLITimeoutError(
                f"{self.name} timed out after {timeout_s}s",
                exit_code=proc.returncode,
                stderr_excerpt=_excerpt(err or ""),
            ) from exc
        return stdout, stderr, proc.returncode

    def _raise_failure(self, stdout: str, stderr: str, code: int) -> None:
        combined = f"{stderr}\n{stdout}"
        if any(marker.search(combined) for marker in _LOGIN_MARKERS):
            raise CLINotLoggedInError(f"{self.name} is not logged in", exit_code=code, stderr_excerpt=_excerpt(stderr, stdout))
        raise CLINonZeroExitError(f"{self.name} exited with an error", exit_code=code, stderr_excerpt=_excerpt(stderr))

    def _parse(self, stdout: str, stderr: str, want_json: bool, duration_ms: int) -> RunResult:
        text = stdout.strip()
        usage: dict | None = None
        parsed = _loads_structured(text)
        if isinstance(parsed, dict) and ("structured_output" in parsed or parsed.get("type") == "result"):
            envelope = parsed
            if envelope.get("is_error"):
                self._raise_failure(str(envelope.get("result", "")), stderr, 0)
            usage = envelope["usage"] if isinstance(envelope.get("usage"), dict) else None
            result = envelope.get("result")
            structured = envelope.get("structured_output")
            text = result if isinstance(result, str) else (json.dumps(structured) if structured is not None else "")
            parsed = structured if isinstance(structured, (dict, list)) else _loads_structured(text)
        if want_json and parsed is None:
            raise CLIInvalidJSONError(
                f"{self.name} output is not valid JSON", exit_code=0, stderr_excerpt=_excerpt(stderr, text[:_EXCERPT_LIMIT])
            )
        return RunResult(text=text, parsed_json=parsed, runner=self.name, duration_ms=duration_ms, usage=usage)


class CliDreamRunner:
    """Dispatcher: runs the first available CLI in the configured order."""

    name = "cli"

    def __init__(
        self,
        order: str | Sequence[str] | None = None,
        *,
        executables: Mapping[str, str | os.PathLike[str]] | None = None,
        extra_env: Mapping[str, str] | None = None,
        env: Mapping[str, str] | None = None,
        cwd: str | os.PathLike[str] | None = None,
        no_persist: bool = False,
    ) -> None:
        self.order = parse_order(order, env)
        executables = executables or {}
        self._runners = {
            cli: CliRunner(
                cli, executable=executables.get(cli), extra_env=extra_env, env=env, cwd=cwd, no_persist=no_persist
            )
            for cli in self.order
        }

    def select(self) -> CliRunner:
        """Return the first available CLI runner or raise CLINotInstalledError."""
        for cli in self.order:
            if self._runners[cli].available():
                return self._runners[cli]
        raise CLINotInstalledError(f"No supported CLI installed (tried: {', '.join(self.order)})")

    def available(self) -> bool:
        return any(r.available() for r in self._runners.values())

    def run(
        self,
        prompt: str,
        *,
        json_schema: dict | None = None,
        timeout_s: float = 300,
        cwd: str | os.PathLike[str] | None = None,
        no_persist: bool | None = None,
    ) -> RunResult:
        return self.select().run(prompt, json_schema=json_schema, timeout_s=timeout_s, cwd=cwd, no_persist=no_persist)


def select_runner(
    order: str | Sequence[str] | None = None,
    *,
    executables: Mapping[str, str | os.PathLike[str]] | None = None,
    env: Mapping[str, str] | None = None,
) -> CliRunner:
    """Pick the first available CLI runner."""
    return CliDreamRunner(order, executables=executables, env=env).select()


__all__ = ["CLIError", "CliDreamRunner", "CliRunner", "parse_order", "sanitized_env", "select_runner"]
