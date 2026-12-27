"""``linkloom collect [--once] [--source ...]`` and its guarded registration."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from .collector import collect_once
from .common import ALL_SOURCES
from .config import CollectConfig


def build_parser(prog: str = "linkloom collect") -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog=prog, description="Incrementally collect local CLI session logs.")
    p.add_argument("--once", action="store_true", help="run a single pass (the only mode today)")
    p.add_argument("--source", action="append", choices=ALL_SOURCES + ("all",), help="repeatable; default all")
    p.add_argument("--config", type=Path, help="collect.json (default: <LinkLoom v2 home>/collect.json)")
    p.add_argument("--background", action="store_true", help="unattended call; no-op unless enabled in config")
    p.add_argument("--json", action="store_true", dest="as_json", help="print the report as JSON")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(list(argv) if argv is not None else None)
    sources = None if not args.source or "all" in args.source else tuple(args.source)
    config = CollectConfig.load(args.config)
    report = collect_once(config, sources=sources, background=args.background)
    if args.as_json:
        print(json.dumps(report.as_dict(), ensure_ascii=False, sort_keys=True))
    else:
        note = f" ({report.disabled_reason})" if report.disabled_reason else ""
        print(
            f"collected {report.written} new, {report.duplicates} duplicate, "
            f"{report.skipped_internal} internal skipped, {len(report.warnings)} warning(s){note}"
        )
    return 0


def register() -> bool:
    """Register with ``linkloom.v2.cli`` if that module exists; otherwise do nothing."""
    try:
        from linkloom.v2 import cli  # type: ignore[attr-defined]

        cli.register_command("collect", main)
    except (ImportError, AttributeError):
        return False
    return True


if __name__ == "__main__":
    sys.exit(main())
