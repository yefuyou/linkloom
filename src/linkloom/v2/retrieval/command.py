"""Import to register the three read-only v2 CLI handlers."""

import argparse
import json
import sqlite3
import sys
from contextlib import closing
from dataclasses import asdict
from functools import partial
from typing import NoReturn

from .. import cli, store
from . import RetrievalError, blame, load_l0, search_l1


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise ValueError(message)


def _run(name: str, argv: list[str]) -> int:
    parser = _Parser(prog=name)
    parser.add_argument("--project", dest="project_id", required=True)
    parser.add_argument("--snapshot", dest="snapshot_id")
    parser.add_argument("--db")
    parser.add_argument("--json", action="store_true")
    if name == "recall":
        parser.add_argument("query")
        parser.add_argument("--as-of-valid")
        parser.add_argument("--as-of-recorded")
        parser.add_argument("--entity")
        parser.add_argument("--include-superseded", action="store_true")
        parser.add_argument("--limit", type=int, default=10)
    elif name == "blame":
        parser.add_argument("node_id")
    else:
        parser.add_argument("--token-budget", type=int, default=2000)
    try:
        options = vars(parser.parse_args(argv))
        as_json = options.pop("json")
        with closing(store.connect(options.pop("db"))) as conn:
            if name == "recall":
                hits = search_l1(conn, **options)
                data = [asdict(h) for h in hits]
                text = "\n".join(f"{h.node_id} {h.text}" for h in hits)
            elif name == "blame":
                report = blame(conn, **options)
                data = asdict(report)
                lines = []
                for v in report.versions:
                    lines.append(f"{v.node_id} [{v.status}] {v.text}")
                    lines.extend(
                        f"  v{c['version']} {c['action']} {c['reason']}"
                        for c in v.changelog
                    )
                    lines.extend(
                        f"  {e.source_path}:{e.line_start}-{e.line_end} {e.content}"
                        for e in v.episodes
                    )
                text = "\n".join(lines)
            else:
                index = load_l0(conn, **options)
                data = asdict(index)
                text = index.text
        print(json.dumps(data, ensure_ascii=False, sort_keys=True) if as_json else text)
        return 0
    except SystemExit as exc:
        return int(exc.code or 0)
    except (RetrievalError, ValueError, sqlite3.Error, OSError) as exc:
        details = vars(exc) if isinstance(exc, RetrievalError) else {"reason": str(exc)}
        print(
            json.dumps(
                {"error": type(exc).__name__, **details},
                ensure_ascii=False,
                sort_keys=True,
            ),
            file=sys.stderr,
        )
        return 2


for _name in ("recall", "blame", "index"):
    if _name not in cli._commands:
        cli.register_command(_name, partial(_run, _name))
