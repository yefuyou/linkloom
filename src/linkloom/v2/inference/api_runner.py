"""Optional API backend. Enabled only by an explicit ``LINKLOOM_V2_RUNNER=api``."""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping

from linkloom.v2.inference.base import ApiNotConfiguredError, ApiRequestError, RunResult
from linkloom.v2.security.redaction import redact_secrets

Transport = Callable[[str, dict[str, str], bytes, float], bytes]

KEY_ENV = "LINKLOOM_V2_API_KEY"
URL_ENV = "LINKLOOM_V2_API_BASE_URL"
MODEL_ENV = "LINKLOOM_V2_API_MODEL"
DEFAULT_BASE_URL = "https://api.openai.com/v1"


def urllib_transport(url: str, headers: dict[str, str], body: bytes, timeout_s: float) -> bytes:
    """Default HTTP transport (stdlib only)."""
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout_s) as response:
            return response.read()
    except urllib.error.HTTPError as exc:
        raise ApiRequestError(f"API returned HTTP {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise ApiRequestError(f"API request failed: {redact_secrets(str(exc)).text}") from exc


class ApiRunner:
    """OpenAI-compatible chat completions runner with an injectable transport."""

    name = "api"

    def __init__(self, *, env: Mapping[str, str] | None = None, transport: Transport | None = None) -> None:
        env = os.environ if env is None else env
        self._key = env.get(KEY_ENV, "")
        self._base_url = env.get(URL_ENV, DEFAULT_BASE_URL).rstrip("/")
        self._model = env.get(MODEL_ENV, "")
        self._transport = transport or urllib_transport

    def available(self) -> bool:
        return bool(self._key and self._model)

    def run(self, prompt: str, *, json_schema: dict | None = None, timeout_s: float = 300) -> RunResult:
        if not self.available():
            raise ApiNotConfiguredError(f"API runner needs {KEY_ENV} and {MODEL_ENV}")
        payload: dict = {"model": self._model, "messages": [{"role": "user", "content": prompt}]}
        if json_schema is not None:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "result", "schema": json_schema},
            }
        headers = {"Content-Type": "application/json", "Authorization": f"Bearer {self._key}"}
        start = time.monotonic()
        raw = self._transport(
            f"{self._base_url}/chat/completions", headers, json.dumps(payload).encode(), timeout_s
        )
        duration_ms = int((time.monotonic() - start) * 1000)
        try:
            data = json.loads(raw)
            text = data["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise ApiRequestError("API response has unexpected shape") from exc
        parsed: dict | list | None = None
        try:
            value = json.loads(text)
            parsed = value if isinstance(value, (dict, list)) else None
        except ValueError:
            pass
        if json_schema is not None and parsed is None:
            raise ApiRequestError("API output is not valid JSON")
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else None
        return RunResult(text=text, parsed_json=parsed, runner=self.name, duration_ms=duration_ms, usage=usage)
