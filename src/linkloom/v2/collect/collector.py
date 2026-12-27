"""Unified incremental collection entry point: :func:`collect_once`."""

from __future__ import annotations

import hashlib
import json
import logging
import os
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import claude_code, codex, redaction
from .common import (
    ALL_SOURCES,
    INTERNAL_RUN_ID_ENV,
    ORIGIN_CLI_JSONL,
    ORIGIN_DROPIN,
    SOURCE_CLAUDE,
    SOURCE_CODEX,
    SOURCE_DROPIN,
    ParsedRecord,
    has_internal_sentinel,
    is_under,
    is_within,
)
from .config import CollectConfig, ProjectResolver
from .dropin import DROPIN_SUFFIXES, read_dropin
from .offsets import (
    PREFIX_BYTES,
    FileState,
    OffsetStore,
    detect_reset,
    file_identity,
    prefix_digest,
)
from .sink import EpisodeSink, dedup_key, default_sink, make_episode_id

log = logging.getLogger(__name__)

_PARSERS = {SOURCE_CLAUDE: claude_code.parse_line, SOURCE_CODEX: codex.parse_line}


@dataclass
class CollectReport:
    written: int = 0
    duplicates: int = 0
    files_scanned: int = 0
    lines_read: int = 0
    skipped_system: int = 0  # empty / metadata-only lines
    malformed: int = 0
    skipped_internal: int = 0  # records from LinkLoom's own Dream CLI runs
    skipped_internal_files: int = 0  # files under an isolated internal log path (Layer 1)
    skipped_internal_by_layer: dict[str, int] = field(default_factory=dict)
    skipped_unauthorized: int = 0  # unauthorized / paused / revoked / excluded projects
    unclassified: int = 0  # records written to the unclassified project
    resets: int = 0  # files restarted from byte 0 (truncation / rotation)
    dropin_files: int = 0
    dropin_failed: int = 0
    redactions: int = 0
    redactor: str = ""
    disabled_reason: str = ""
    warnings: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat().replace("+00:00", "Z")


class _Collector:
    def __init__(
        self,
        config: CollectConfig,
        sink: EpisodeSink,
        redactor: Callable[[str], Any],
        clock: Callable[[], datetime],
        internal_ids: frozenset[str],
        offsets: OffsetStore,
    ) -> None:
        self.config, self.sink, self.redactor, self.clock = config, sink, redactor, clock
        self.internal_ids, self.offsets = internal_ids, offsets
        self.resolver = ProjectResolver(config.projects)
        self.report = CollectReport()

    # ---- shared record pipeline -------------------------------------------------
    def _internal_layer(
        self, rec: ParsedRecord, ctx: dict[str, Any], session_id: str, source_path: Path
    ) -> str | None:
        """Three-layer deterministic self-collection defense.

        Layer 1 (path): the log file, or the session cwd, lies under the internal runner dir.
        Layer 2 (metadata): run_id / internal flags match a registered internal run.
        Layer 3 (content): the record text starts with INTERNAL_DREAM_SENTINEL.
        A session recognised by any layer stays excluded on later incremental runs.
        Returns the matching layer name, or None for ordinary records.
        """
        roots = self.config.internal_roots
        cwd = rec.cwd or ctx.get("cwd")
        if any(is_under(source_path, r) for r in roots) or (
            isinstance(cwd, str) and os.path.isabs(cwd) and any(is_under(cwd, r) for r in roots)
        ):
            layer = "path"
        elif (
            rec.internal
            or bool(({rec.run_id, ctx.get("run_id")} - {None}) & self.internal_ids)
        ):
            layer = "metadata"
        elif has_internal_sentinel(rec.text):
            layer = "sentinel"
        elif bool(ctx.get("internal")):
            layer = "metadata"  # internal flag seen on an earlier metadata line of this session
        elif session_id in self.offsets.internal_sessions:
            layer = "session"
        else:
            return None
        self.offsets.internal_sessions.add(session_id)
        return layer

    def _emit(
        self,
        rec: ParsedRecord,
        ctx: dict[str, Any],
        *,
        source: str,
        origin: str,
        source_path: Path,
        line_start: int,
        line_end: int,
        record_offset: int,
        file_generation: int,
        project_id: str | None = None,
        default_session: str,
    ) -> None:
        rep = self.report
        session_id = rec.session_id or ctx.get("session_id") or default_session
        layer = self._internal_layer(rec, ctx, session_id, source_path)
        if layer is not None:
            rep.skipped_internal += 1
            rep.skipped_internal_by_layer[layer] = rep.skipped_internal_by_layer.get(layer, 0) + 1
            return
        if project_id is not None:
            res = self.resolver.resolve_id(project_id)
        else:
            res = self.resolver.resolve(rec.cwd or ctx.get("cwd"))
        if res.denied:
            rep.skipped_unauthorized += 1
            return

        result = self.redactor(rec.text)
        content = result.text
        count = redaction.redaction_total(result)
        if rec.limit and len(content) > rec.limit:
            content = content[: rec.limit] + "...[truncated]"
        if not content.strip():
            rep.skipped_system += 1
            return

        recorded_at = _iso(self.clock())
        episode: dict[str, Any] = {
            "episode_id": "",
            "project_id": res.project_id,
            "source": source,
            "session_id": session_id,
            "source_path": str(source_path),
            "line_start": line_start,
            "line_end": line_end,
            "content": content,
            "content_hash": hashlib.sha256(content.encode("utf-8")).hexdigest(),
            "occurred_at": rec.occurred_at or ctx.get("timestamp"),  # missing session time stays unknown
            "recorded_at": recorded_at,
            "redaction_count": count,
            "actor": rec.actor,
            "origin": origin,
            "event_id": rec.event_id,
            "file_generation": file_generation,
            "record_offset": record_offset,
            "run_id": rec.run_id or ctx.get("run_id"),
        }
        episode["episode_id"] = make_episode_id(dedup_key(episode))
        if self.sink.append(episode):
            rep.written += 1
            rep.redactions += count
            if res.project_id == "__unclassified__":
                rep.unclassified += 1
        else:
            rep.duplicates += 1

    # ---- CLI JSONL --------------------------------------------------------------
    def scan_jsonl_tree(self, root: Path, source: str) -> None:
        if not root.is_dir():
            return
        for path in sorted(root.rglob("*.jsonl")):
            if not path.is_file():
                continue
            if any(is_under(path, p) for p in self.config.internal_roots):
                self.report.skipped_internal_files += 1
                continue
            try:
                self.scan_jsonl_file(path, source)
            except OSError as exc:
                self._warn(f"{path}: cannot read ({exc})")

    def _warn(self, message: str) -> None:
        log.warning(message)
        self.report.warnings.append(message)

    def scan_jsonl_file(self, path: Path, source: str) -> None:
        rep = self.report
        parse = _PARSERS[source]
        st = path.stat()
        state = self.offsets.get(path)
        with path.open("rb") as fh:  # read-only; never written or locked exclusively
            reason = None
            if state is not None:
                head = fh.read(state.prefix_len) if state.prefix_len else b""
                reason = detect_reset(state, st, head)
            if state is None or reason:
                generation = state.file_generation + 1 if state else 0
                if reason:
                    rep.resets += 1
                    log.info("%s: %s, restarting from byte 0 (generation %d)", path, reason, generation)
                state = FileState(path=str(path), file_generation=generation)
            fh.seek(state.byte_offset)
            data = fh.read()
            end = data.rfind(b"\n") + 1  # only complete lines; a trailing half line waits
            new_offset = state.byte_offset + end
            fh.seek(0)
            head = fh.read(min(new_offset, PREFIX_BYTES))
        rep.files_scanned += 1

        ctx = state.context
        pos, line_no = 0, state.last_line
        for raw in data[:end].split(b"\n")[:-1]:
            line_start_off = state.byte_offset + pos
            pos += len(raw) + 1
            line_no += 1
            rep.lines_read += 1
            text = raw.rstrip(b"\r").decode("utf-8", errors="replace")
            if line_no == 1:
                text = text.lstrip("\ufeff")
            if not text.strip():
                rep.skipped_system += 1
                continue
            try:
                obj = json.loads(text)
                if not isinstance(obj, dict):
                    raise TypeError("not a JSON object")
            except (ValueError, TypeError) as exc:
                rep.malformed += 1
                self._warn(f"{path}:{line_no}: skipped malformed JSON line ({exc})")
                continue
            rec = parse(obj, ctx)
            if rec is None:
                rep.skipped_system += 1
                continue
            self._emit(
                rec, ctx,
                source=source, origin=ORIGIN_CLI_JSONL, source_path=path,
                line_start=line_no, line_end=line_no, record_offset=line_start_off,
                file_generation=state.file_generation, default_session=path.stem,
            )  # fmt: skip

        state.identity = file_identity(st)
        state.byte_offset, state.last_line = new_offset, line_no
        state.prefix_len, state.prefix_sha256 = len(head), prefix_digest(head)
        self.offsets.put(state)

    # ---- drop-in ----------------------------------------------------------------
    def scan_dropin(self) -> None:
        inbox = self.config.inbox_dir
        if inbox is None or not inbox.is_dir():
            return
        for path in sorted(inbox.iterdir()):
            if path.is_symlink() or not path.is_file() or path.suffix.lower() not in DROPIN_SUFFIXES:
                continue
            self._process_dropin(inbox, path)

    def _process_dropin(self, inbox: Path, path: Path) -> None:
        rep = self.report
        try:
            parsed = read_dropin(path)
            mtime = _iso(datetime.fromtimestamp(path.stat().st_mtime, UTC))
        except (ValueError, TypeError, OSError) as exc:
            rep.dropin_failed += 1
            self._warn(f"{path}: cannot parse drop-in file, left in inbox ({exc})")
            return
        rep.malformed += parsed.malformed
        rep.warnings.extend(parsed.warnings)
        for w in parsed.warnings:
            log.warning(w)
        ctx: dict[str, Any] = {"timestamp": mtime}
        for item in parsed.items:
            rep.lines_read += 1
            self._emit(
                item.record, dict(ctx),
                source=SOURCE_DROPIN, origin=ORIGIN_DROPIN, source_path=path,
                line_start=item.line_start, line_end=item.line_end,
                record_offset=item.record_offset, file_generation=0,
                project_id=item.project_id if item.project_id else None,
                default_session=f"dropin:{path.stem}",
            )  # fmt: skip
        rep.dropin_files += 1
        self._move_processed(inbox, path)

    def _move_processed(self, inbox: Path, path: Path) -> None:
        if not is_within(path, inbox):  # only ever move files inside the inbox
            return
        processed = inbox / "processed"
        processed.mkdir(exist_ok=True)
        dest = processed / path.name
        n = 0
        while dest.exists():
            n += 1
            dest = processed / f"{path.stem}.{n}{path.suffix}"
        path.rename(dest)


def collect_once(
    config: CollectConfig | None = None,
    *,
    sources: Iterable[str] | None = None,
    background: bool = False,
    sink: EpisodeSink | None = None,
    redactor: Callable[[str], Any] | None = None,
    clock: Callable[[], datetime] | None = None,
    env: Mapping[str, str] | None = None,
    internal_run_ids: Iterable[str] = (),
) -> CollectReport:
    """Run one incremental collection pass. Safe to call from hooks.

    ``background=True`` marks an unattended call: it does nothing unless
    ``config.background_enabled`` is set. Source logs are only read.
    """
    config = config or CollectConfig.load()
    report = CollectReport(redactor=redaction.REDACTION_IMPL if redactor is None else "injected")
    if background and not config.background_enabled:
        report.disabled_reason = "background_disabled"
        return report

    wanted = tuple(sources) if sources is not None else ALL_SOURCES
    unknown = [s for s in wanted if s not in ALL_SOURCES]
    if unknown:
        raise ValueError(f"unknown source(s): {', '.join(unknown)}")

    env = os.environ if env is None else env
    ids = set(config.internal_run_ids) | set(internal_run_ids)
    if env.get(INTERNAL_RUN_ID_ENV):
        ids.add(env[INTERNAL_RUN_ID_ENV])

    offsets = OffsetStore(config.offsets_path)  # type: ignore[arg-type]
    col = _Collector(
        config,
        sink if sink is not None else default_sink(config.home),
        redactor or redaction.redact_secrets,
        clock or (lambda: datetime.now(UTC)),
        frozenset(ids),
        offsets,
    )
    col.report = report
    try:
        if SOURCE_CLAUDE in wanted or SOURCE_CODEX in wanted:
            if not col.resolver.has_active:
                report.disabled_reason = "no_authorized_projects"  # CLI logs are not scanned
            else:
                if SOURCE_CLAUDE in wanted:
                    col.scan_jsonl_tree(config.claude_dir, SOURCE_CLAUDE)
                if SOURCE_CODEX in wanted:
                    col.scan_jsonl_tree(config.codex_dir, SOURCE_CODEX)
        if SOURCE_DROPIN in wanted:
            col.scan_dropin()
    finally:
        offsets.save()
    return report
