"""``linkloom prompt`` and ``linkloom import`` command handlers.

Handlers take ``argv`` (without the command name) and return an exit code.
``register_commands`` wires them into ``linkloom.v2.cli`` when that module has
``register_command``; importing this module attempts the registration.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable, Sequence
from importlib import import_module
from importlib.resources import files
from pathlib import Path

from .importer import confirm_imported, preview_import, run_import
from .models import UNCLASSIFIED_PROJECT_ID, ColdstartError, ImportReport
from .storage import ColdstartStore, open_store
from .summary import build_summary, render_summary
from .tokens import ruler_name

PROMPT_RESOURCE = "export_prompt.md"
DEFAULT_LANG = "zh"
SOURCES = ("chatgpt", "claude", "other")
_REASONS = {
    "head_exists": "项目 HEAD 不是导入快照（如 Dreaming 产出），未新建快照，仅追加 L2 原文（既有记忆不会被覆盖）",
    "no_items": "没有可导入的条目，未新建快照",
    "no_new_items": "没有新增条目（重复导入），未新建快照",
}


def load_prompt(lang: str = DEFAULT_LANG) -> str:
    """Return the export prompt for ``lang`` (``zh`` or ``en``) from the bundled file."""
    text = files(__package__).joinpath(PROMPT_RESOURCE).read_text(encoding="utf-8")
    start, end = f"<!-- lang:{lang} -->", f"<!-- /lang:{lang} -->"
    if start not in text or end not in text:
        raise ValueError(f"unsupported prompt language: {lang}")
    return text.split(start, 1)[1].split(end, 1)[0].strip("\n") + "\n"


def prompt_main(argv: Sequence[str]) -> int:
    """``linkloom prompt [--lang zh|en]``: print the export prompt. Default language: zh."""
    parser = argparse.ArgumentParser(prog="linkloom prompt", description="Print the memory export prompt.")
    parser.add_argument("--lang", choices=("zh", "en"), default=DEFAULT_LANG)
    try:
        args = parser.parse_args(list(argv))
    except SystemExit as exc:
        return int(exc.code or 0)
    sys.stdout.write(load_prompt(args.lang))
    return 0


def _import_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="linkloom import", description="Import a memory export as L2 episodes and an initial snapshot."
    )
    parser.add_argument("file", nargs="?", help="path of the export file, or - for stdin (optional with --confirm)")
    parser.add_argument("--source", choices=SOURCES, default="other", help="where the export came from")
    parser.add_argument("--project", metavar="ID", help="target project; omitted = unclassified area")
    parser.add_argument("--dry-run", action="store_true", help="print what would be imported; write nothing")
    parser.add_argument(
        "--confirm",
        nargs="?",
        const="all",
        metavar="IDS",
        help="confirm all pending imported items, or only the comma-separated node ids; put FILE before it",
    )
    return parser


def _read_input(name: str) -> tuple[str, str | None]:
    if name == "-":
        data = sys.stdin.buffer.read() if hasattr(sys.stdin, "buffer") else sys.stdin.read().encode()
        return data.decode("utf-8", errors="replace"), None
    path = Path(name)
    return path.read_bytes().decode("utf-8", errors="replace"), path.name


def _plural(report: ImportReport) -> str:
    counts: dict[str, int] = {}
    for item in report.items:
        counts[item.section] = counts.get(item.section, 0) + 1
    return "、".join(f"{k} {v}" for k, v in counts.items()) or "无"


def render_report(report: ImportReport) -> str:
    """Render an import or dry-run report as text (redacted content only)."""
    unclassified = report.project_id == UNCLASSIFIED_PROJECT_ID
    head = "[dry-run] 将导入（不会写入任何数据）" if report.dry_run else "导入完成"
    lines = [f"{head}：项目 {report.project_id}，来源 {report.source}，格式 {report.format}"]
    if unclassified:
        lines.append("- 未指定 --project：条目进入待归类区，不参与任何项目检索")
    lines.append(f"- 条目 {len(report.items)}（{_plural(report)}）")
    lines.append(f"- 解析失败 {len(report.failures)}（原文保留到 L2，标记 parse_failed）")
    if report.skipped_placeholders:
        lines.append(f"- 跳过空占位 {report.skipped_placeholders}（unknown/无）")
    lines.append(f"- 脱敏 {report.redaction_count} 处")
    if report.dry_run:
        for item in report.items:
            lines.append(f"  + L{item.line_start}-{item.line_end} [{item.section}] {item.display_text()}")
        for fail in report.failures:
            lines.append(f"  ! L{fail.line_start}-{fail.line_end} 解析失败（{fail.reason}）：{fail.raw[:80]!r}")
    else:
        lines.append(f"- L2：新增 {report.episodes_created}，已存在 {report.episodes_existing}")
        if report.snapshot_id:
            lines.append(
                f"- 初始快照 {report.snapshot_id}（trigger=import，节点 {report.nodes_created}，"
                f"changelog ADD {report.changelog_added}）"
            )
            lines.append(f"- L0：{report.l0_tokens} tokens（标尺 {ruler_name()}，上限 2000）")
        else:
            lines.append(f"- 快照：{_REASONS.get(report.snapshot_skipped_reason or '', '已跳过')}")
    lines.extend(f"- 警告：{w}" for w in report.warnings)
    return "\n".join(lines) + "\n"


def run_import_command(
    args: argparse.Namespace, store_factory: Callable[[], ColdstartStore] = open_store
) -> int:
    """Execute a parsed ``import`` invocation. ``store_factory`` is injectable for tests."""
    if args.file is None:
        return _confirm_only(args, store_factory)
    text, name = _read_input(args.file)
    if args.dry_run:
        report = preview_import(text, source=args.source, project_id=args.project)
        sys.stdout.write(render_report(report))
        return 0
    store = store_factory()
    try:
        report = run_import(store, text, source=args.source, project_id=args.project, source_name=name)
        sys.stdout.write(render_report(report))
        _confirm_and_summarize(store, args)
    finally:
        store.close()
    return 0


def _confirm_and_summarize(store: ColdstartStore, args: argparse.Namespace) -> None:
    if args.confirm is not None:
        ids = None if args.confirm == "all" else [i.strip() for i in args.confirm.split(",") if i.strip()]
        result = confirm_imported(store, args.project, ids)
        if result.snapshot_id:
            sys.stdout.write(f"已确认 {len(result.confirmed)} 条，新快照 {result.snapshot_id}\n")
        else:
            sys.stdout.write("没有需要确认的条目（已确认或不是待确认导入项）\n")
    summary = build_summary(store, args.project or UNCLASSIFIED_PROJECT_ID)
    if summary is not None:
        sys.stdout.write("\n" + render_summary(summary))


def _confirm_only(args: argparse.Namespace, store_factory: Callable[[], ColdstartStore]) -> int:
    """``import --confirm`` without a file: confirm pending items already in the project."""
    store = store_factory()
    try:
        _confirm_and_summarize(store, args)
    finally:
        store.close()
    return 0


def import_main(argv: Sequence[str], store_factory: Callable[[], ColdstartStore] = open_store) -> int:
    """``linkloom import <file|-> [options]``. Returns 0 on success, 1 on failure, 2 on bad usage."""
    parser = _import_parser()
    try:
        args = parser.parse_args(list(argv))
    except SystemExit as exc:
        return int(exc.code or 0)
    if args.file is None and args.confirm is None:
        sys.stderr.write("linkloom import: FILE is required unless --confirm is given\n")
        return 2
    if args.dry_run and args.confirm is not None:
        sys.stderr.write("linkloom import: --dry-run cannot be combined with --confirm\n")
        return 2
    if args.project is not None and not args.project.strip():
        sys.stderr.write("linkloom import: --project must not be empty\n")
        return 2
    try:
        return run_import_command(args, store_factory)
    except (ColdstartError, OSError) as exc:
        sys.stderr.write(f"linkloom import: {exc}\n")
        return 1


def main(argv: Sequence[str] | None = None) -> int:
    """Standalone entry: ``python -m linkloom.v2.coldstart.import_cmd prompt|import ...``."""
    args = list(sys.argv[1:] if argv is None else argv)
    commands = {"prompt": prompt_main, "import": import_main}
    if not args or args[0] not in commands:
        sys.stderr.write("usage: import_cmd {prompt|import} [options]\n")
        return 2
    return commands[args[0]](args[1:])


def register_commands(register: Callable[[str, Callable[[list[str]], int]], None]) -> None:
    """Register ``prompt`` and ``import`` with a ``register_command``-style callable."""
    register("prompt", prompt_main)
    register("import", import_main)


def _auto_register() -> None:
    try:
        register = getattr(import_module("linkloom.v2.cli"), "register_command", None)
    except ImportError:
        return
    if register is not None:
        try:
            register_commands(register)
        except ValueError:  # already registered (module reloaded)
            pass


_auto_register()

if __name__ == "__main__":
    raise SystemExit(main())
