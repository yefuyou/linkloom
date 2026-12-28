"""Redaction entry point for cold-start import.

Uses ``linkloom.v2.security.redaction.redact_secrets`` (#154) when it is
importable. Otherwise a thin fallback with the same signature
(``redact_secrets(text) -> RedactionResult``) applies a small deterministic rule
set. After #154 merges, nothing here needs to change.
"""

from __future__ import annotations

import importlib
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Finding:
    """One redacted span; carries the kind only, never the secret."""

    kind: str


@dataclass(frozen=True)
class RedactionResult:
    """Redacted text plus countable findings (same shape as #154)."""

    text: str
    findings: list[Finding] = field(default_factory=list)

    @property
    def total(self) -> int:
        """Number of redacted spans."""
        return len(self.findings)

    @property
    def counts(self) -> dict[str, int]:
        """Findings per kind, sorted by kind."""
        return dict(sorted(Counter(f.kind for f in self.findings).items()))


_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "private_key",
        re.compile(
            r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----.*?"
            r"-----END [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----",
            re.DOTALL,
        ),
    ),
    ("bearer", re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{12,}")),
    ("aws_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    (
        "api_key",
        re.compile(
            r"(?<![A-Za-z0-9])(?:sk-ant-[A-Za-z0-9_-]{16,}|sk-[A-Za-z0-9_-]{20,}"
            r"|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"
            r"|xox[baprs]-[A-Za-z0-9-]{10,}|AIza[0-9A-Za-z_-]{30,}|glpat-[A-Za-z0-9_-]{20,})"
        ),
    ),
)
_CONN = re.compile(r"(\b[A-Za-z][A-Za-z0-9+.-]*://)[^\s:/@\[]*:[^\s/@]+(?=@)")
_ASSIGN = re.compile(
    r"""(?ix)
    ([A-Za-z0-9_.-]*?(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key)(?![A-Za-z0-9])
     [A-Za-z0-9_.-]*["']?\s*[:=]\s*)
    (["']?)(?!\[REDACTED)([^\s"',;]{3,})\2
    """
)


def _fallback_redact(text: str) -> RedactionResult:
    findings: list[Finding] = []

    def sub_kind(kind: str) -> Callable[[re.Match[str]], str]:
        def repl(_m: re.Match[str]) -> str:
            findings.append(Finding(kind))
            return f"[REDACTED:{kind}]"

        return repl

    out = text
    for kind, pattern in _RULES:
        out = pattern.sub(sub_kind(kind), out)

    def conn(m: re.Match[str]) -> str:
        findings.append(Finding("connection_string"))
        return m.group(1) + "[REDACTED:connection_string]"

    def assign(m: re.Match[str]) -> str:
        findings.append(Finding("password"))
        return f"{m.group(1)}{m.group(2)}[REDACTED:password]{m.group(2)}"

    out = _CONN.sub(conn, out)
    out = _ASSIGN.sub(assign, out)
    return RedactionResult(text=out, findings=findings)


def _load_shared() -> Callable[[str], object] | None:
    try:
        module = importlib.import_module("linkloom.v2.security.redaction")
    except ImportError:
        return None
    return getattr(module, "redact_secrets", None)


def redact_secrets(text: str) -> RedactionResult:
    """Redact secrets in ``text`` with #154's rules if present, else the fallback."""
    shared = _load_shared()
    if shared is None:
        return _fallback_redact(text)
    result = shared(text)
    redacted = str(getattr(result, "text", result))
    findings = list(getattr(result, "findings", []))
    return RedactionResult(text=redacted, findings=[Finding(getattr(f, "kind", "unknown")) for f in findings])
