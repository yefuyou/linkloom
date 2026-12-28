"""Tests for secret redaction."""

from __future__ import annotations

import pytest

from linkloom.v2.security.redaction import redact_secrets

B36 = "abcdefghijklmnopqrstuvwxyz0123456789"

POSITIVE = [
    ("api_key", f"key sk-{B36} end"),
    ("api_key", f"key sk-ant-api03-{B36} end"),
    ("api_key", "token ghp_" + "A1b2C3d4E5" * 4),
    ("api_key", "github_pat_11ABCDEFG0abcdefghijkl_mnopqrstuvwxyz"),
    ("api_key", "slack xoxb-1234567890-abcdefghij"),
    ("api_key", "AIza" + "SyA1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6"),
    ("api_key", "glpat-abcdefghij0123456789"),
    ("api_key", "npm_" + "aB3dE6gH9jK2mN5pQ8sT1vW4yZ7bC0eF3hJ6"),
    ("api_key", "hf_" + "aB3dE6gH9jK2mN5pQ8sT1vW4yZ7bC0eF3hJ6"),
    ("bearer", "Authorization: Bearer abc123.def456-ghi789"),
    ("aws_key", "id AKIAIOSFODNN7EXAMPLE here"),
    ("aws_key", "id ASIAIOSFODNN7EXAMPLE here"),
    ("private_key", "-----BEGIN RSA PRIVATE KEY-----\nMIIEabc\ndef\n-----END RSA PRIVATE KEY-----"),
    ("private_key", "-----BEGIN PRIVATE KEY-----\nxyz\n-----END PRIVATE KEY-----"),
    ("password", "password=hunter22secret"),
    ("password", "api_key: abcd1234efgh"),
    ("password", 'secret="my value"'),
    ("password", '{"password": "p@ss w0rd"}'),
    ("password", "TOKEN=abcdef123456"),
    ("connection_string", "postgres://admin:s3cr3tpw@db.example.com:5432/app"),
    ("connection_string", "redis://:password123@localhost:6379"),
    ("password", "my_secret_value = hunter2hunter2"),
    ("password", "db_password_prod=Zx81qpLm"),
    ("password", "token=abc"),
    ("password", "password: 123"),
    ("bearer", "Authorization: Basic dXNlcjpwYXNzd29yZA=="),
    ("aws_secret", "aws secret wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"),
    ("aws_secret", "key=x wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"),
    ("high_entropy", "value aB3dE6gH9jK2mN5pQ8sT1vW4yZ7bC0eF3hJ6kL9 end"),
]

NEGATIVE = [
    "def get_user_profile_by_identifier(user_id): return load_user_profile(user_id)",
    "const fetchAllActiveCustomerRecords = async () => renderCustomerRecordList();",
    "see /home/user/projects/linkloom/src/linkloom/v2/inference/cli_runner_helpers.py for details",
    "commit 9fceb02d0ae598e95dc970b74767f19372d61af8 fixed it",
    "id 123e4567-e89b-12d3-a456-426614174000 is a uuid",
    "see https://example.com/docs/getting-started/installation-guide?ref=readme",
    "version 1.2.3-rc.1+build.20240101 released, python>=3.11",
    "这是一段普通的中文说明,没有任何密钥;请参考设计文档第三章。",
    "The password policy requires rotation; the token count is 4096 and max_tokens: 100.",
    "bearer instruments are fine, and password: str is a type hint",
    "VERY_LONG_CONSTANT_NAME_FOR_CONFIGURATION_OPTION_VALUE_DEFAULT_SETTING",
    "https://github.com/org/repo.git",
    "password: Optional[str] and token: None, secret: null, password: bool",
    "max_tokens=4096 and token_count: 12 and secrets: list",
    "basic authentication is documented; Basic usage example",
    "src/linkloom/v2/inference/cli_runner_helpers.py and Src/Linkloom/V2/Inference/Runner2/Helpers",
    "https://example.com/aB3dE6gH9jK2mN5pQ8sT1vW4yZ7bC0eF3hJ6kL9/x",
]


@pytest.mark.parametrize(("kind", "text"), POSITIVE)
def test_rule_redacts(kind: str, text: str) -> None:
    result = redact_secrets(text)
    assert result.total >= 1
    assert result.counts.get(kind, 0) >= 1, result.text
    assert f"[REDACTED:{kind}]" in result.text


@pytest.mark.parametrize("text", NEGATIVE)
def test_negative_untouched(text: str) -> None:
    result = redact_secrets(text)
    assert result.text == text
    assert result.total == 0


@pytest.mark.parametrize(("kind", "text"), POSITIVE)
def test_idempotent_and_deterministic(kind: str, text: str) -> None:
    first = redact_secrets(text)
    assert redact_secrets(text) == first
    again = redact_secrets(first.text)
    assert again.text == first.text and again.total == 0


def test_findings_never_contain_secret() -> None:
    secret = f"sk-{B36}"
    result = redact_secrets(f"a {secret} b password=hunter22secret")
    assert secret not in result.text and "hunter22secret" not in result.text
    assert secret not in repr(result.findings) and "hunter22secret" not in repr(result.findings)
    assert result.counts == {"api_key": 1, "password": 1}
    assert result.total == 2


def test_context_preserved() -> None:
    result = redact_secrets("url=postgres://u:pw12345@host/db ok")
    assert result.text == "url=postgres://[REDACTED:connection_string]@host/db ok"
    assert redact_secrets('"password": "abc"').text == '"password": "[REDACTED:password]"'


def test_multiple_secrets() -> None:
    result = redact_secrets(f"sk-{B36} and sk-{B36[::-1]}")
    assert result.counts == {"api_key": 2}
