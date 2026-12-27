"""Print repository templates without accessing host configuration."""

import argparse
import json
import sys
from pathlib import Path

from .. import cli

ROOT = Path(__file__).resolve().parents[4] / "plugins"
PARTS = (
    ".claude-plugin/plugin.json",
    ".mcp.json",
    "hooks.optional-collect.json",
    "README.md",
)


def run(argv: list[str]) -> int:
    """Implement plugin list and plugin print in a source checkout."""
    parser = argparse.ArgumentParser(prog="plugin")
    commands = parser.add_subparsers(required=True, dest="action")
    commands.add_parser("list")
    show = commands.add_parser("print")
    show.add_argument("target", choices=["claude-code"])
    show.add_argument("--part", choices=PARTS)
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code)
    if args.action == "list":
        print("claude-code")
        return 0
    folder = ROOT / args.target
    try:
        if args.part:
            print((folder / args.part).read_text(encoding="utf8"), end="")
        else:
            print(
                json.dumps(
                    {
                        part: (folder / part).read_text(encoding="utf8")
                        for part in PARTS
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
    except OSError:
        print(
            "Plugin templates unavailable. Run from a source checkout.", file=sys.stderr
        )
        return 2
    return 0


if "plugin" not in cli._commands:
    cli.register_command("plugin", run)

if __name__ == "__main__":
    raise SystemExit(run(sys.argv[1:]))
