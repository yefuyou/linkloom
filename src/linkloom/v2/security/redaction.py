"""Deterministic, idempotent secret redaction for free text.

Rules run in a fixed order (explicit patterns first, entropy last). Findings
record only the kind of secret, never its value.

Entropy rule: a run of ``[A-Za-z0-9_+=-]`` of length >= 32 that mixes letters
and digits, is not pure hex (git SHAs, sha256 digests are not secrets) and has
Shannon entropy >= 4.0 bits/char. UUIDs, paths, URLs and identifiers fall below
these limits.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field

_NOT_REDACTED = r"(?!\[REDACTED)"


@dataclass(frozen=True)
class Finding:
    """One redacted span; carries the kind only, never the secret."""

    kind: str


@dataclass(frozen=True)
class RedactionResult:
    """Redacted text plus countable findings."""

    text: str
    findings: list[Finding] = field(default_factory=list)

    @property
    def total(self) -> int:
        return len(self.findings)

    @property
    def counts(self) -> dict[str, int]:
        return dict(sorted(Counter(f.kind for f in self.findings).items()))


def _placeholder(kind: str) -> str:
    return f"[REDACTED:{kind}]"


_PRIVATE_KEY = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----.*?-----END [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----",
    re.DOTALL,
)
_CONN_STRING = re.compile(r"(\b[A-Za-z][A-Za-z0-9+.-]*://)[^\s:/@\[]*:[^\s/@]+(?=@)")
_BEARER = re.compile(r"(?i)\bBearer\s+(?=[A-Za-z0-9._~+/=-]*[\d._~+/=-])[A-Za-z0-9._~+/=-]{8,}")
_BASIC = re.compile(r"(?i)(\bAuthorization[\"']?\s*[:=]\s*[\"']?)Basic\s+[A-Za-z0-9+/]{8,}={0,2}")
_AWS = re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")
_API_KEY = re.compile(
    r"(?<![A-Za-z0-9])(?:"
    r"sk-ant-[A-Za-z0-9_-]{16,}|sk-[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9]{20,}"
    r"|github_pat_[A-Za-z0-9_]{20,}|xox[baprs]-[A-Za-z0-9-]{10,}|AIza[0-9A-Za-z_-]{30,}"
    r"|glpat-[A-Za-z0-9_-]{20,}|npm_[A-Za-z0-9]{30,}|hf_[A-Za-z0-9]{30,})"
)
# key[:=]value where the key contains a secret word as a word part (separated by _ . - or at
# either end, so "db_password_prod" and "my_secret_value" match but "max_tokens" does not).
# Quoted values may be any length. Unquoted values need >= 3 chars and must not be a type or
# literal name (str, int, bool, None, null, true, false, ...), so "password: str" stays intact.
_NON_SECRET_SUFFIX = r"(?:count|counts|limit|len|length|size|type|name|path|file|policy|usage|budget)"
_TYPE_NAMES = r"(?:str|int|float|bool|bytes|string|any|none|null|nil|true|false|optional)"
_ASSIGNMENT = re.compile(
    r"""(?ix)
    (?P<head>
        [A-Za-z0-9_.-]*?
        (?:password|passwd|pwd|secret|token|api[_-]?key|apikey|access[_-]?key)
        (?![A-Za-z0-9])
        (?:[_.-](?!""" + _NON_SECRET_SUFFIX + r"""(?![A-Za-z0-9]))[A-Za-z0-9_.-]*)?
        ["']?\s*[:=]\s*
    )
    (?:
        (?P<q>["'])""" + _NOT_REDACTED + r"""(?P<qv>[^"'\n]+)(?P=q)
      | """ + _NOT_REDACTED + r"""(?!""" + _TYPE_NAMES + r"""(?![A-Za-z0-9_]))(?P<pv>[^\s"'(),;\[\]{}<>]{3,})
    )
    """
)
# AWS secret access key: 40 chars of [A-Za-z0-9/+]. Redacted after an aws/secret context word,
# or bare when it mixes upper/lower/digit, contains / or +, and is random-looking.
_AWS_SECRET_CTX = re.compile(
    r"(?i)(\b(?:aws\W+)?secret\W+(?:access\W+)?(?:key\W+)?)(?<![A-Za-z0-9/+])[A-Za-z0-9/+]{40}(?![A-Za-z0-9/+=_.-])"
)
_AWS_SECRET_BARE = re.compile(r"(?<![A-Za-z0-9/+_.:=-])[A-Za-z0-9/+]{40}(?![A-Za-z0-9/+=_.-])")
_ENTROPY_CANDIDATE = re.compile(r"(?<![\w/.+=-])[A-Za-z0-9_+=-]{32,}(?![\w/+=-])")
_ENTROPY_MIN = 4.0


def _shannon(value: str) -> float:
    n = len(value)
    return -sum(c / n * math.log2(c / n) for c in Counter(value).values())


def _looks_random(token: str) -> bool:
    if re.fullmatch(r"[0-9a-fA-F-]+", token):
        return False
    if not (re.search(r"[A-Za-z]", token) and re.search(r"\d", token)):
        return False
    return _shannon(token) >= _ENTROPY_MIN


def _looks_like_aws_secret(token: str) -> bool:
    return (
        bool(re.search(r"[/+]", token))
        and not token.startswith("/")
        and "//" not in token
        and re.search(r"[a-z]", token) is not None
        and re.search(r"[A-Z]", token) is not None
        and re.search(r"\d", token) is not None
        and _shannon(token) >= _ENTROPY_MIN
    )


def redact_secrets(text: str) -> RedactionResult:
    """Replace secrets in ``text`` with stable placeholders."""
    findings: list[Finding] = []

    def simple(kind: str) -> Callable[[re.Match[str]], str]:
        def repl(_m: re.Match[str]) -> str:
            findings.append(Finding(kind))
            return _placeholder(kind)

        return repl

    def conn(m: re.Match[str]) -> str:
        findings.append(Finding("connection_string"))
        return m.group(1) + _placeholder("connection_string")

    def assignment(m: re.Match[str]) -> str:
        findings.append(Finding("password"))
        head = m.group("head")
        if m.group("q"):
            q = m.group("q")
            return f"{head}{q}{_placeholder('password')}{q}"
        return head + _placeholder("password")

    def aws_secret_ctx(m: re.Match[str]) -> str:
        findings.append(Finding("aws_secret"))
        return m.group(1) + _placeholder("aws_secret")

    def aws_secret_bare(m: re.Match[str]) -> str:
        if not _looks_like_aws_secret(m.group(0)):
            return m.group(0)
        findings.append(Finding("aws_secret"))
        return _placeholder("aws_secret")

    def entropy(m: re.Match[str]) -> str:
        if not _looks_random(m.group(0)):
            return m.group(0)
        findings.append(Finding("high_entropy"))
        return _placeholder("high_entropy")

    out = _PRIVATE_KEY.sub(simple("private_key"), text)
    out = _CONN_STRING.sub(conn, out)
    out = _BASIC.sub(lambda m: (findings.append(Finding("bearer")), m.group(1) + _placeholder("bearer"))[1], out)
    out = _BEARER.sub(simple("bearer"), out)
    out = _AWS.sub(simple("aws_key"), out)
    out = _API_KEY.sub(simple("api_key"), out)
    out = _ASSIGNMENT.sub(assignment, out)
    out = _AWS_SECRET_CTX.sub(aws_secret_ctx, out)
    out = _AWS_SECRET_BARE.sub(aws_secret_bare, out)
    out = _ENTROPY_CANDIDATE.sub(entropy, out)
    return RedactionResult(text=out, findings=findings)
