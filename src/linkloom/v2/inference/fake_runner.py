"""Deterministic fake DreamRunner for tests."""

from __future__ import annotations

import json
from collections import deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from linkloom.v2.inference.base import RunResult


@dataclass(frozen=True)
class FakeCall:
    prompt: str
    json_schema: dict | None
    timeout_s: float


class FakeRunner:
    """Returns queued or prompt-mapped responses, records calls, can raise.

    A response is a string, a dict/list (serialised as JSON), a ``RunResult``
    or an exception instance (raised).
    """

    name = "fake"

    def __init__(
        self,
        responses: Iterable[object] = (),
        *,
        by_prompt: Mapping[str, object] | None = None,
        default: object | None = None,
        is_available: bool = True,
    ) -> None:
        self._queue = deque(responses)
        self._by_prompt = dict(by_prompt or {})
        self._default = default
        self._available = is_available
        self.calls: list[FakeCall] = []

    def available(self) -> bool:
        return self._available

    def run(self, prompt: str, *, json_schema: dict | None = None, timeout_s: float = 300) -> RunResult:
        self.calls.append(FakeCall(prompt, json_schema, timeout_s))
        if prompt in self._by_prompt:
            response = self._by_prompt[prompt]
        elif self._queue:
            response = self._queue.popleft()
        elif self._default is not None:
            response = self._default
        else:
            raise AssertionError(f"FakeRunner has no response for prompt {prompt!r}")
        if isinstance(response, BaseException):
            raise response
        if isinstance(response, RunResult):
            return response
        if isinstance(response, (dict, list)):
            return RunResult(json.dumps(response), response, self.name, 0, None)
        text = str(response)
        parsed: dict | list | None = None
        try:
            value = json.loads(text)
            parsed = value if isinstance(value, (dict, list)) else None
        except ValueError:
            pass
        return RunResult(text, parsed, self.name, 0, None)
