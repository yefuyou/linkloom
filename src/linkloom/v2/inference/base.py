"""Runner protocol, result type and typed errors for v2 inference."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable


@dataclass
class RunResult:
    """Outcome of one model run. ``usage`` is only set if the backend reported it."""

    text: str
    parsed_json: dict | list | None
    runner: str
    duration_ms: int
    usage: dict | None = None


@runtime_checkable
class DreamRunner(Protocol):
    """A backend able to run a prompt and return text and optional JSON."""

    name: str

    def available(self) -> bool: ...

    def run(self, prompt: str, *, json_schema: dict | None = None, timeout_s: float = 300) -> RunResult: ...


class RunnerError(Exception):
    """Base class of all runner failures."""


class CLINotInstalledError(RunnerError):
    """No usable CLI executable was found."""


class CLIError(RunnerError):
    """A CLI was started but failed; carries exit code and a redacted stderr excerpt."""

    def __init__(self, message: str, *, exit_code: int | None = None, stderr_excerpt: str = "") -> None:
        detail = f"{message} (exit_code={exit_code}"
        detail += f", stderr={stderr_excerpt!r})" if stderr_excerpt else ")"
        super().__init__(detail)
        self.exit_code = exit_code
        self.stderr_excerpt = stderr_excerpt


class CLINotLoggedInError(CLIError):
    """The CLI reported that it is not logged in."""


class CLITimeoutError(CLIError):
    """The CLI did not finish within the timeout and was killed."""


class CLINonZeroExitError(CLIError):
    """The CLI exited with a non-zero status."""


class CLIInvalidJSONError(CLIError):
    """Structured output was requested or expected, but the output was not valid JSON."""


class ApiNotConfiguredError(RunnerError):
    """The API backend was selected without the required configuration."""


class ApiRequestError(RunnerError):
    """The API request failed."""
