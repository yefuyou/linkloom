"""Console entry point with transparent delegation to legacy commands."""

import argparse
import sqlite3
import sys
import webbrowser


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    command = args[1:] if args[:1] == ["v2"] else args
    if not command or command[0] not in ("web", "dashboard"):
        from linkloom.cli import main as legacy

        return legacy(args)
    from ..dashboard import DashboardAPI, make_server
    from .api import ProductAPI

    parser = argparse.ArgumentParser(prog="linkloom " + command[0])
    parser.add_argument("--host", choices=["127.0.0.1"], default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--db")
    parser.add_argument("--project")
    parser.add_argument("--no-browser", action="store_true")
    try:
        options = parser.parse_args(command[1:])
        server = make_server(
            DashboardAPI(options.db),
            host=options.host,
            port=options.port,
            default_project=options.project,
            product_api=ProductAPI(options.db),
        )
    except SystemExit as exc:
        return exc.code
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    except (OSError, sqlite3.Error) as exc:
        print(exc, file=sys.stderr)
        return 1
    with server:
        url = f"http://127.0.0.1:{server.port}/"
        print(url, flush=True)
        if not options.no_browser:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
