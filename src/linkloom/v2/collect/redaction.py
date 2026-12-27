"""Thin adapter over ``redact_secrets`` (#154) with a deterministic built-in fallback."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class Finding:
    kind: str


@dataclass(frozen=True)
class RedactionResult:
    text: str
    findings: list[Finding] = field(default_factory=list)

    @property
    def total(self) -> int:
        return len(self.findings)


_PRIVATE_KEY = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----.*?-----END [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----",
    re.DOTALL,
)
_BEARER = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{8,}")
_AWS = re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")
_API_KEY = re.compile(
    r"(?<![A-Za-z0-9])(?:sk-ant-[A-Za-z0-9_-]{16,}|sk-[A-Za-z0-9_-]{20,}"
    r"|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|xox[baprs]-[A-Za-z0-9-]{10,})"
)
_ASSIGNMENT = re.compile(
    r"(?i)(?P<head>[A-Za-z0-9_.-]*(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key)"
    r"[A-Za-z0-9_.-]*[\"']?\s*[:=]\s*[\"']?)(?!\[REDACTED)(?P<val>[^\s\"',;]{3,})"
)


def builtin_redact_secrets(text: str) -> RedactionResult:
    """Fallback with the same signature as the real ``redact_secrets``."""
    findings: list[Finding] = []

    def simple(kind: str) -> Callable[[re.Match[str]], str]:
        def repl(_m: re.Match[str]) -> str:
            findings.append(Finding(kind))
            return f"[REDACTED:{kind}]"

        return repl

    def assignment(m: re.Match[str]) -> str:
        findings.append(Finding("password"))
        return m.group("head") + "[REDACTED:password]"

    out = _PRIVATE_KEY.sub(simple("private_key"), text)
    out = _BEARER.sub(simple("bearer"), out)
    out = _AWS.sub(simple("aws_key"), out)
    out = _API_KEY.sub(simple("api_key"), out)
    out = _ASSIGNMENT.sub(assignment, out)
    return RedactionResult(text=out, findings=findings)


def _load() -> tuple[Callable[[str], Any], str]:
    try:
        from linkloom.v2.security.redaction import redact_secrets  # type: ignore[import-not-found]
    except ImportError:
        return builtin_redact_secrets, "builtin"
    return redact_secrets, "linkloom.v2.security.redaction"


redact_secrets, REDACTION_IMPL = _load()


def redaction_total(result: Any) -> int:
    total = getattr(result, "total", None)
    if isinstance(total, int):
        return total
    return len(getattr(result, "findings", ()) or ())
