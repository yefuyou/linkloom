"""Inference backends for LinkLoom v2. CLI is the default; API is opt-in only."""

from __future__ import annotations

import os
from collections.abc import Mapping

from linkloom.v2.inference.api_runner import ApiRunner, Transport
from linkloom.v2.inference.base import (
    ApiNotConfiguredError,
    ApiRequestError,
    CLIError,
    CLIInvalidJSONError,
    CLINonZeroExitError,
    CLINotInstalledError,
    CLINotLoggedInError,
    CLITimeoutError,
    DreamRunner,
    RunnerError,
    RunResult,
)
from linkloom.v2.inference.cli_runner import CliDreamRunner, CliRunner, select_runner
from linkloom.v2.inference.fake_runner import FakeRunner

RUNNER_ENV = "LINKLOOM_V2_RUNNER"


def get_runner(
    env: Mapping[str, str] | None = None,
    *,
    cli_runner: DreamRunner | None = None,
    transport: Transport | None = None,
) -> DreamRunner:
    """Return the API runner only if ``LINKLOOM_V2_RUNNER=api``; otherwise the CLI runner.

    There is no automatic fallback: CLI errors propagate to the caller.
    """
    env = os.environ if env is None else env
    if env.get(RUNNER_ENV, "").strip().lower() == "api":
        runner = ApiRunner(env=env, transport=transport)
        if not runner.available():
            raise ApiNotConfiguredError("LINKLOOM_V2_RUNNER=api but API key/model are not configured")
        return runner
    return cli_runner if cli_runner is not None else CliDreamRunner(env=env)


__all__ = [
    "ApiNotConfiguredError", "ApiRequestError", "ApiRunner", "CLIError", "CLIInvalidJSONError",
    "CLINonZeroExitError", "CLINotInstalledError", "CLINotLoggedInError", "CLITimeoutError",
    "CliDreamRunner", "CliRunner", "DreamRunner", "FakeRunner", "RunResult", "RunnerError",
    "get_runner", "select_runner",
]
