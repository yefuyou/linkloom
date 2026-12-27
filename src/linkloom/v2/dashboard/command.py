"""CLI command ``dashboard``: serve the local memory-evolution dashboard.

Importing this module registers the command with ``linkloom.v2.cli``. Exit
codes: 0 after a clean stop, 1 if the server cannot start, 2 for usage errors.
"""

import argparse
import sys
from collections.abc import Sequence
from contextlib import closing

from ..cli import register_command
from ..store import connect, init_db
from .api import DashboardAPI
from .server import LOOPBACK_HOST, make_server

DEFAULT_PORT = 8765


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="linkloom dashboard",
        description="Serve the local memory-evolution dashboard (loopback only).",
    )
    parser.add_argument(
        "--db",
        help="database path (default: LINKLOOM_V2_DB or ~/.linkloom/v2/memory.db)",
    )
    parser.add_argument(
        "--port", type=int, default=DEFAULT_PORT, help="TCP port (default: 8765)"
    )
    parser.add_argument(
        "--host",
        default=LOOPBACK_HOST,
        help=f"bind address; only {LOOPBACK_HOST} is accepted",
    )
    parser.add_argument("--project", help="project to open first")
    return parser


def dashboard_command(argv: Sequence[str]) -> int:
    """``linkloom dashboard [--db PATH] [--port N] [--host 127.0.0.1] [--project ID]``."""
    try:
        args = _parser().parse_args(list(argv))
    except SystemExit as exc:  # argparse exits on --help and on usage errors
        return exc.code if isinstance(exc.code, int) else 2
    try:
        api = DashboardAPI(args.db)
        server = make_server(
            api, host=args.host, port=args.port, default_project=args.project
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(
            f"error: cannot listen on {args.host}:{args.port}: {exc}", file=sys.stderr
        )
        return 1
    with server:
        try:
            with closing(connect(api.db_path)) as conn:
                init_db(conn)
        except Exception as exc:  # noqa: BLE001 - report any storage problem as a start failure
            print(f"error: cannot open database {api.db_path}: {exc}", file=sys.stderr)
            return 1
        print(
            f"LinkLoom dashboard: http://{LOOPBACK_HOST}:{server.port}/  (Ctrl+C to stop)"
        )
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print()
    return 0


register_command("dashboard", dashboard_command)
