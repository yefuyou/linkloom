"""Runners for the evaluation: a recorded fake, a counting wrapper, and infra classification."""

from __future__ import annotations

import functools
import importlib
import json
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any


class RunnerNotLoggedInError(RuntimeError):
    """The model CLI has no valid login. An infrastructure failure, never a wrong answer."""


# OSError covers TimeoutError, ConnectionError and a missing CLI binary.
INFRA_EXCEPTIONS: tuple[type[BaseException], ...] = (
    OSError,
    subprocess.SubprocessError,
    RunnerNotLoggedInError,
    ImportError,
)


def infra_reason(exc: BaseException) -> str | None:
    """Return a short reason if ``exc`` is an infrastructure failure, else ``None``.

    Anything else (a bug, or a model that answers badly) must not be hidden as infra.
    """
    if isinstance(exc, INFRA_EXCEPTIONS):
        return f"{type(exc).__name__}: {str(exc)[:200]}"
    return None


@dataclass
class RunResult:
    """Shape of #154's ``RunResult`` as read by the Dreaming pipeline."""

    text: str
    parsed_json: dict | list | None = None
    runner: str = "recorded-fake"


class RecordedRunner:
    """Replays recorded extraction responses in order. Its output is system input, not gold."""

    name = "recorded-fake"

    def __init__(self, responses: list[Any]) -> None:
        self._responses = list(responses)
        self.prompts: list[str] = []

    def run(self, prompt: str, *, json_schema: dict | None = None, timeout_s: float = 300) -> RunResult:
        self.prompts.append(prompt)
        if not self._responses:
            raise RuntimeError("recorded runner has no response left")
        response = self._responses.pop(0)
        return RunResult(json.dumps(response, ensure_ascii=False), response)


class CountingRunner:
    """Counts model calls and remembers the last exception. Never retries.

    ``run`` mirrors the wrapped runner's signature so the pipeline passes the same
    keyword arguments it would pass to the wrapped runner.
    """

    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self.name = str(getattr(inner, "name", type(inner).__name__))
        self.calls = 0
        self.last_exception: BaseException | None = None

        def run(prompt: str, **kwargs: Any) -> Any:
            self.calls += 1
            try:
                return inner.run(prompt, **kwargs)
            except BaseException as exc:
                self.last_exception = exc
                raise

        self.run = functools.wraps(inner.run)(run)


RunnerFactory = Callable[[], Any]


def resolve_runner_factory(spec: str | None) -> RunnerFactory | None:
    """Resolve ``module:callable`` to a zero-argument runner factory, or ``None`` if unset."""
    if not spec:
        return None
    module_name, _, attr = spec.partition(":")
    if not module_name or not attr:
        raise ValueError("runner spec must look like 'package.module:factory'")
    return getattr(importlib.import_module(module_name), attr)
