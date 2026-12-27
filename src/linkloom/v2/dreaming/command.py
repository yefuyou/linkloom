"""CLI commands ``dream``, ``rollback``, ``pin``, ``unpin``, ``log`` and ``diff``.

Importing this module registers them with ``linkloom.v2.cli``. Pin and rollback
are trusted-surface operations (Spec §3.5) and must never be exposed over MCP.

Handlers take ``argv`` and return the exit code: 0 on success (including
``noop`` and ``locked``), 1 if a dream failed or went stale or the request was
refused, 2 for usage errors. Messages for errors go to stderr.
"""

import argparse
import json
import sqlite3
import sys
from collections.abc import Callable, Sequence
from contextlib import closing
from dataclasses import asdict
from typing import Any

from ..cli import register_command
from ..schema import UNCLASSIFIED_PROJECT_ID
from ..store import connect, init_db
from . import versions
from .pipeline import DreamReport, DreamRunner, run_dream


class CommandError(Exception):
    """A usage problem that should end the command with exit code 2."""


def _default_runner() -> DreamRunner:
    """The #154 runner. The inference package is imported lazily so it may be absent."""
    try:
        from linkloom.v2.inference import get_runner
    except ImportError as exc:
        raise CommandError(
            "the inference backend (linkloom.v2.inference) is not installed"
        ) from exc
    try:
        return get_runner()
    except Exception as exc:
        raise CommandError(f"cannot start the model runner: {exc}") from exc


runner_factory: Callable[[], DreamRunner] = _default_runner
"""Replaceable in tests."""


def _parser(name: str, description: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=f"linkloom {name}", description=description)
    parser.add_argument(
        "--db",
        help="database path (default: LINKLOOM_V2_DB or ~/.linkloom/v2/memory.db)",
    )
    parser.add_argument(
        "--project", help="project id (optional if exactly one project is authorized)"
    )
    parser.add_argument("--json", action="store_true", help="print JSON")
    return parser


def _projects(conn: sqlite3.Connection) -> list[str]:
    return [
        r[0]
        for r in conn.execute(
            "SELECT project_id FROM projects WHERE authorized AND status='active' AND project_id<>? "
            "ORDER BY project_id",
            (UNCLASSIFIED_PROJECT_ID,),
        )
    ]


def _single_project(conn: sqlite3.Connection, args: argparse.Namespace) -> str:
    if args.project:
        return args.project
    projects = _projects(conn)
    if len(projects) == 1:
        return projects[0]
    raise CommandError(
        "--project is required"
        + (f" (one of: {', '.join(projects)})" if projects else "")
    )


def _emit(args: argparse.Namespace, payload: Any, lines: Sequence[str]) -> None:
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    elif lines:
        print("\n".join(lines))


def _execute(
    parser: argparse.ArgumentParser,
    argv: Sequence[str],
    body: Callable[[argparse.Namespace, sqlite3.Connection], int],
) -> int:
    """Parse ``argv``, open the database, run ``body`` and map errors to exit codes."""
    try:
        args = parser.parse_args(list(argv))
    except SystemExit as exc:  # argparse exits on --help and on usage errors
        return exc.code if isinstance(exc.code, int) else 2
    try:
        with closing(connect(args.db)) as conn:
            init_db(conn)
            return body(args, conn)
    except CommandError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except (
        LookupError,
        ValueError,
        PermissionError,
        RuntimeError,
        sqlite3.Error,
        OSError,
    ) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


# --- dream ---------------------------------------------------------------------


def _report_lines(report: DreamReport) -> list[str]:
    lines = [f"status: {report.status}"]
    if report.project_id:
        lines.append(f"project: {report.project_id}")
    for label, value in (
        ("dream_run", report.dream_run_id),
        ("input_snapshot", report.input_snapshot_id),
        ("output_snapshot", report.output_snapshot_id),
    ):
        if value:
            lines.append(f"{label}: {value}")
    if report.changes:
        lines.append(
            "changes: "
            + " ".join(f"{k}={v}" for k, v in sorted(report.changes.items()))
        )
    if report.error and not report.reports:
        lines.append(f"error: {report.error}")
    for child in report.reports:
        lines.append("")
        lines.extend(_report_lines(child))
    return lines


def dream_command(argv: list[str]) -> int:
    """``linkloom dream [--project ID]``: consolidate new episodes into a new snapshot."""
    parser = _parser("dream", "Consolidate new episodes into a new memory snapshot.")
    parser.add_argument(
        "--temporal-fallback",
        action="store_true",
        help="let the model resolve unknown time phrases",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=300,
        help="seconds per model call (default: 300)",
    )

    def body(args: argparse.Namespace, conn: sqlite3.Connection) -> int:
        report = run_dream(
            conn,
            runner_factory(),
            project_id=args.project,
            temporal_fallback=args.temporal_fallback,
            timeout_s=args.timeout,
        )
        _emit(args, asdict(report), _report_lines(report))
        if report.error and report.status in ("failed", "stale"):
            print(f"error: {report.error}", file=sys.stderr)
        return 1 if report.status in ("failed", "stale") else 0

    return _execute(parser, argv, body)


# --- versions ------------------------------------------------------------------


def rollback_command(argv: list[str]) -> int:
    """``linkloom rollback SNAPSHOT_ID``: publish a new HEAD equal to an older snapshot."""
    parser = _parser("rollback", "Copy an earlier snapshot into a new HEAD snapshot.")
    parser.add_argument("snapshot_id")

    def body(args: argparse.Namespace, conn: sqlite3.Connection) -> int:
        new_id = versions.rollback(conn, args.snapshot_id, project_id=args.project)
        _emit(
            args,
            {"snapshot_id": new_id, "target": args.snapshot_id},
            [f"rolled back to {args.snapshot_id}", f"new head: {new_id}"],
        )
        return 0

    return _execute(parser, argv, body)


def pin_command(argv: list[str]) -> int:
    """``linkloom pin NODE_ID [--scope l1|l0]``."""
    parser = _parser(
        "pin",
        "Protect a node from automatic changes (l0 also pins it to the hot index).",
    )
    parser.add_argument("node_id")
    parser.add_argument("--scope", choices=versions.PIN_SCOPES, default="l0")

    def body(args: argparse.Namespace, conn: sqlite3.Connection) -> int:
        new_id = versions.pin(
            conn, args.node_id, project_id=args.project, scope=args.scope
        )
        _emit(
            args,
            {"snapshot_id": new_id, "node_id": args.node_id, "scope": args.scope},
            [f"pinned {args.node_id} ({args.scope})", f"new head: {new_id}"],
        )
        return 0

    return _execute(parser, argv, body)


def unpin_command(argv: list[str]) -> int:
    """``linkloom unpin NODE_ID``."""
    parser = _parser("unpin", "Remove the pin from a node.")
    parser.add_argument("node_id")

    def body(args: argparse.Namespace, conn: sqlite3.Connection) -> int:
        new_id = versions.unpin(conn, args.node_id, project_id=args.project)
        _emit(
            args,
            {"snapshot_id": new_id, "node_id": args.node_id},
            [f"unpinned {args.node_id}", f"new head: {new_id}"],
        )
        return 0

    return _execute(parser, argv, body)


def log_command(argv: list[str]) -> int:
    """``linkloom log``: snapshot history of a project, newest first."""
    parser = _parser("log", "List snapshots of a project, newest first.")
    parser.add_argument("--limit", type=int, help="show at most this many snapshots")

    def body(args: argparse.Namespace, conn: sqlite3.Connection) -> int:
        project = _single_project(conn, args)
        snapshots = versions.log(conn, project, limit=args.limit)
        lines = [
            f"{'*' if s.is_head else ' '} v{s.version} {s.snapshot_id} {s.trigger} {s.created_at}"
            for s in snapshots
        ]
        _emit(args, [asdict(s) for s in snapshots], lines)
        return 0

    return _execute(parser, argv, body)


def diff_command(argv: list[str]) -> int:
    """``linkloom diff FROM TO``: changelog of the snapshots after FROM up to TO."""
    parser = _parser(
        "diff",
        "Show changelog entries between two snapshots (FROM must be an ancestor of TO).",
    )
    parser.add_argument("from_snapshot")
    parser.add_argument("to_snapshot")

    def body(args: argparse.Namespace, conn: sqlite3.Connection) -> int:
        changes = versions.diff(
            conn, args.from_snapshot, args.to_snapshot, project_id=args.project
        )
        payload = [
            {"snapshot_id": c.snapshot_id, "version": c.version, **asdict(c.entry)}
            for c in changes
        ]
        lines = [
            f"v{c.version} {c.entry.action} {c.entry.node_id or '-'} {c.entry.reason}"
            for c in changes
        ]
        _emit(args, payload, lines)
        return 0

    return _execute(parser, argv, body)


for _name, _handler in (
    ("dream", dream_command),
    ("rollback", rollback_command),
    ("pin", pin_command),
    ("unpin", unpin_command),
    ("log", log_command),
    ("diff", diff_command),
):
    register_command(_name, _handler)
