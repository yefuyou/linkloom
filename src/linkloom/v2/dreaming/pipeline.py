"""Dream pipeline: freeze, call the model outside transactions, publish with CAS.

Flow per project (Spec §5.5):

1. ``BEGIN IMMEDIATE``: take the advisory lock row in ``dream_runs`` (PID plus
   lease), recover stale locks, and freeze ``(parent HEAD, consumed watermark,
   max committed ingest_seq)``. No new input means a clean no-op without a
   model call or a snapshot.
2. Outside any transaction: one model call for extraction, plus an optional
   second call for time expressions the rules cannot resolve.
3. ``BEGIN IMMEDIATE``: re-verify authorization and the lock, compare HEAD with
   the frozen parent, classify against the *current* HEAD (so pins made during
   the model call are respected), pack L0, and publish snapshot, changelog and
   watermark together. Any failure leaves HEAD and watermark unchanged.

Public design choice: ``run_dream(project_id=None)`` runs every authorized
active project except ``__unclassified__`` one after another and returns an
aggregate report whose ``reports`` hold the per-project reports. An explicit
``project_id`` returns that project's report and raises ``PermissionError`` if
the project is unknown, unauthorized, purged or ``__unclassified__``.
"""

import inspect
import json
import os
import re
import sqlite3
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

from ..models import Episode, new_id
from ..schema import UNCLASSIFIED_PROJECT_ID
from ..store import StaleParentError, create_snapshot, get_head_snapshot
from .conflict import consolidate
from .decay import TokenCounter, apply_pack, default_counter, pack_l0, promotion_changes
from .extract import (
    Extraction,
    build_extract_prompt,
    build_normalize_prompt,
    parse_extraction,
    parse_normalizations,
)
from .prompts import CANDIDATE_SCHEMA, NORMALIZE_SCHEMA, SENTINEL
from .temporal_normalize import TimeResolution, normalize_expression, parse_timestamp
from .versions import load_state, write_transaction

try:  # The #154 security module may be absent from this checkout.
    from linkloom.v2.security.redaction import redact_secrets as _redact_secrets
except ImportError:  # pragma: no cover - exercised only without the #154 package
    _redact_secrets = None

RUN_ID_ENV = "LINKLOOM_V2_INTERNAL_RUN_ID"
RUNNER_DIR_ENV = "LINKLOOM_V2_INTERNAL_RUNNER_DIR"
DEFAULT_RUNNER_DIR = "~/.linkloom/v2/internal-runner"
DEFAULT_LOCK_TTL_S = 1800
ERROR_LIMIT = 500

_FENCE = re.compile(r"```(?:json)?[ \t]*\r?\n(.*?)\r?\n?```", re.DOTALL | re.IGNORECASE)
_FALLBACK_SECRETS = re.compile(
    r"(?i)(sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|bearer\s+\S+"
    r"|(?:password|passwd|secret|token|api[_-]?key)\s*[:=]\s*\S+)"
)


class RunOutput(Protocol):
    """What the pipeline reads from a runner result (``RunResult`` of #154)."""

    text: str
    parsed_json: dict | list | None


class DreamRunner(Protocol):
    """Runner protocol of #154. ``run`` may also accept ``cwd`` and ``no_persist``."""

    name: str

    def run(
        self, prompt: str, *, json_schema: dict | None = None, timeout_s: float = 300
    ) -> RunOutput: ...


class ModelOutputError(ValueError):
    """The model answered, but not with a single JSON document."""


@dataclass(frozen=True)
class DreamReport:
    """Outcome of one dream, or the aggregate of several (see ``reports``).

    ``status`` is ``succeeded``, ``noop``, ``failed``, ``locked`` or ``stale``.
    ``locked`` and ``stale`` are not errors of the data: HEAD is unchanged and
    the same input is retried next time.
    """

    status: str
    project_id: str | None = None
    dream_run_id: str | None = None
    input_snapshot_id: str | None = None
    output_snapshot_id: str | None = None
    error: str | None = None
    episodes: int = 0
    model_calls: int = 0
    changes: Mapping[str, int] = field(default_factory=dict)
    reports: tuple["DreamReport", ...] = ()


def redact_error(text: str) -> str:
    """Mask secrets in an error message and cut it to a bounded length."""
    if _redact_secrets is not None:
        try:
            text = _redact_secrets(text).text
        except Exception:  # noqa: BLE001, S110 - never mask the original failure
            pass
    return _FALLBACK_SECRETS.sub("[REDACTED]", text)[:ERROR_LIMIT]


# --- model access ------------------------------------------------------------


@contextmanager
def internal_run_env(run_id: str) -> Iterator[None]:
    """Set ``LINKLOOM_V2_INTERNAL_RUN_ID`` for a call and restore the previous value.

    The process environment is global: concurrent dreams in threads of one
    process would overwrite each other's id. Run one dream per process (the
    advisory lock already allows one per project).
    """
    previous = os.environ.get(RUN_ID_ENV)
    os.environ[RUN_ID_ENV] = run_id
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop(RUN_ID_ENV, None)
        else:
            os.environ[RUN_ID_ENV] = previous


def runner_dir() -> Path:
    """Isolated working directory for internal runs (created on demand)."""
    path = Path(os.environ.get(RUNNER_DIR_ENV) or DEFAULT_RUNNER_DIR).expanduser()
    path.mkdir(parents=True, exist_ok=True)
    return path


def _isolation_kwargs(runner: object) -> dict[str, Any]:
    """``cwd`` / ``no_persist`` for runners whose ``run`` accepts them."""
    try:
        params = inspect.signature(runner.run).parameters  # type: ignore[attr-defined]
    except (TypeError, ValueError, AttributeError):
        return {}
    open_ended = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
    kwargs: dict[str, Any] = {}
    if open_ended or "cwd" in params:
        kwargs["cwd"] = str(runner_dir())
    if open_ended or "no_persist" in params:
        kwargs["no_persist"] = True
    return kwargs


def parse_model_json(result: RunOutput) -> object:
    """Prefer ``parsed_json``; otherwise parse ``text`` strictly (one optional ```json fence)."""
    if result.parsed_json is not None:
        return result.parsed_json
    text = (result.text or "").strip()
    fenced = _FENCE.fullmatch(text)
    if fenced:
        text = fenced.group(1).strip()
    try:
        return json.loads(text)
    except ValueError as exc:
        raise ModelOutputError("model output is not valid JSON") from exc


class _Gateway:
    """The only place that calls the model: outside transactions, sentinel checked."""

    def __init__(
        self,
        conn: sqlite3.Connection,
        runner: DreamRunner,
        run_id: str,
        timeout_s: float,
    ) -> None:
        self._conn = conn
        self._runner = runner
        self._run_id = run_id
        self._timeout_s = timeout_s
        self.calls = 0

    def call(self, prompt: str, schema: dict) -> object:
        if self._conn.in_transaction:
            raise RuntimeError("model calls must run outside database transactions")
        if prompt.split("\n", 1)[0] != SENTINEL:
            raise ValueError("internal prompt must start with the sentinel line")
        kwargs = _isolation_kwargs(self._runner)
        self.calls += 1
        with internal_run_env(self._run_id):
            result = self._runner.run(
                prompt, json_schema=schema, timeout_s=self._timeout_s, **kwargs
            )
        return parse_model_json(result)


# --- database helpers --------------------------------------------------------


def _pid_alive(pid: int | None) -> bool:
    """Best effort. Unknown pids and platforms count as alive (the lease still expires)."""
    if pid is None or pid <= 0 or os.name == "nt":
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return True
    return True


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _expired(lease: str | None, ts: datetime) -> bool:
    parsed = parse_timestamp(lease)
    return parsed is None or _aware(parsed) <= ts


@dataclass(frozen=True)
class _Frozen:
    run_id: str
    project_id: str
    parent_id: str | None
    consumed: int
    max_seq: int


@dataclass(frozen=True)
class _Locked:
    holder: str
    pid: int | None
    expires: str | None


def _require_project(conn: sqlite3.Connection, project_id: str) -> None:
    if (
        project_id == UNCLASSIFIED_PROJECT_ID
        or not conn.execute(
            "SELECT 1 FROM projects WHERE project_id=? AND authorized AND status='active'",
            (project_id,),
        ).fetchone()
    ):
        raise PermissionError(project_id)


def _acquire(
    conn: sqlite3.Connection,
    project_id: str,
    run_id: str,
    runner_name: str,
    ts: datetime,
    ttl_s: float,
) -> _Frozen | _Locked:
    """Take the project lock and freeze the dream input in one ``BEGIN IMMEDIATE``."""
    with write_transaction(conn):
        _require_project(conn, project_id)
        for row in conn.execute(
            "SELECT dream_run_id,lock_owner_pid,lock_expires_at FROM dream_runs "
            "WHERE project_id=? AND lock_expires_at IS NOT NULL",
            (project_id,),
        ).fetchall():
            if _expired(row["lock_expires_at"], ts):
                why = "lease expired"
            elif not _pid_alive(row["lock_owner_pid"]):
                why = f"owner pid {row['lock_owner_pid']} is gone"
            else:
                return _Locked(
                    row["dream_run_id"], row["lock_owner_pid"], row["lock_expires_at"]
                )
            conn.execute(
                "UPDATE dream_runs SET status='failed', finished_at=?, lock_expires_at=NULL, error=? "
                "WHERE dream_run_id=?",
                (ts.isoformat(), f"stale lock recovered: {why}", row["dream_run_id"]),
            )
        head = get_head_snapshot(conn, project_id)
        consumed = conn.execute(
            "SELECT consumed_ingest_seq FROM project_watermarks WHERE project_id=?",
            (project_id,),
        ).fetchone()[0]
        max_seq = conn.execute(
            "SELECT coalesce(max(ingest_seq),0) FROM l2_episodes WHERE project_id=?",
            (project_id,),
        ).fetchone()[0]
        parent = head.snapshot_id if head else None
        conn.execute(
            """INSERT INTO dream_runs(dream_run_id,project_id,started_at,status,runner,input_snapshot_id,
                                      lock_owner_pid,lock_expires_at)
               VALUES(?,?,?,?,?,?,?,?)""",
            (
                run_id,
                project_id,
                ts.isoformat(),
                "running",
                runner_name,
                parent,
                os.getpid(),
                (ts + timedelta(seconds=ttl_s)).isoformat(),
            ),
        )
    return _Frozen(run_id, project_id, parent, consumed, max_seq)


def _finish(
    conn: sqlite3.Connection,
    run_id: str,
    status: str,
    ts: datetime,
    *,
    error: str | None = None,
) -> None:
    """Close a run that did not publish and release its lock."""
    with write_transaction(conn):
        conn.execute(
            "UPDATE dream_runs SET status=?, finished_at=?, error=?, lock_expires_at=NULL "
            "WHERE dream_run_id=? AND status='running'",
            (status, ts.isoformat(), error, run_id),
        )


def _load_episodes(
    conn: sqlite3.Connection, project_id: str, ids: Sequence[str]
) -> dict[str, Episode]:
    """Project-scoped episode lookup. Ids of other projects simply do not resolve."""
    found: dict[str, Episode] = {}
    unique = list(dict.fromkeys(ids))
    for start in range(0, len(unique), 500):
        chunk = unique[start : start + 500]
        marks = ",".join("?" for _ in chunk)
        for row in conn.execute(
            f"SELECT * FROM l2_episodes WHERE project_id=? AND episode_id IN ({marks})",
            (project_id, *chunk),
        ):
            found[row["episode_id"]] = Episode(**row)
    return found


def _load_batch(conn: sqlite3.Connection, frozen: _Frozen) -> list[Episode]:
    rows = conn.execute(
        "SELECT * FROM l2_episodes WHERE project_id=? AND ingest_seq>? AND ingest_seq<=? ORDER BY ingest_seq",
        (frozen.project_id, frozen.consumed, frozen.max_seq),
    )
    return [Episode(**row) for row in rows]


def _tombstones(conn: sqlite3.Connection, project_id: str) -> dict[str, frozenset[str]]:
    grouped: dict[str, set[str]] = {}
    for row in conn.execute(
        "SELECT conclusion_key,episode_id FROM suppressed_evidence WHERE project_id=?",
        (project_id,),
    ):
        grouped.setdefault(row["conclusion_key"], set()).add(row["episode_id"])
    return {key: frozenset(ids) for key, ids in grouped.items()}


def _only_pins_between(
    conn: sqlite3.Connection,
    project_id: str,
    head_id: str | None,
    parent_id: str | None,
) -> bool:
    """True if every snapshot from HEAD back to ``parent_id`` is a ``pin`` snapshot."""
    current = head_id
    while current != parent_id:
        if current is None:
            return False
        row = conn.execute(
            'SELECT "trigger",parent_snapshot_id FROM memory_snapshots WHERE project_id=? AND snapshot_id=?',
            (project_id, current),
        ).fetchone()
        if row["trigger"] != "pin":
            return False
        current = row["parent_snapshot_id"]
    return True


# --- time normalization ------------------------------------------------------


def _model_interval(
    values: tuple[str | None, str | None] | None,
) -> tuple[str, str] | None:
    if values is None or values[0] is None or values[1] is None:
        return None
    try:
        start, end = date.fromisoformat(values[0]), date.fromisoformat(values[1])
    except ValueError:
        return None
    return (start.isoformat(), end.isoformat()) if start <= end else None


def resolve_times(
    gateway: _Gateway | None, extraction: Extraction, episodes: Mapping[str, Episode]
) -> dict[int, TimeResolution]:
    """Rules first, anchored to the first known evidence episode's ``occurred_at``.

    Relative expressions without an anchor stay unknown. Expressions no rule
    supports go to the optional model fallback (``gateway`` is not None). A
    failing or invalid fallback leaves them unknown. Nothing is invented.
    """
    resolved: dict[int, TimeResolution] = {}
    pending: list[tuple[int, str, str]] = []
    for cand in extraction.candidates:
        if not cand.time_expression:
            continue
        episode = next(
            (episodes[e] for e in cand.evidence_episode_ids if e in episodes), None
        )
        if episode is None:
            continue
        anchor = parse_timestamp(episode.occurred_at)
        anchor_date = anchor.date().isoformat() if anchor else None
        outcome = normalize_expression(cand.time_expression, anchor)
        if outcome.interval:
            resolved[cand.index] = TimeResolution(
                cand.time_expression,
                outcome.interval.valid_from,
                outcome.interval.valid_to,
                "rule",
                anchor_date,
            )
        elif outcome.reason == "unsupported" and anchor_date and gateway is not None:
            pending.append((cand.index, cand.time_expression, anchor_date))
    if pending and gateway is not None:
        try:
            answers = parse_normalizations(
                gateway.call(build_normalize_prompt(pending), NORMALIZE_SCHEMA),
                len(extraction.candidates),
            )
        except Exception:  # noqa: BLE001 - best effort: keep valid time unknown
            answers = {}
        for index, expression, anchor_date in pending:
            interval = _model_interval(answers.get(index))
            if interval:
                resolved[index] = TimeResolution(
                    expression, interval[0], interval[1], "model", anchor_date
                )
    return resolved


# --- publication ---------------------------------------------------------------


def _publish(
    conn: sqlite3.Connection,
    frozen: _Frozen,
    extraction: Extraction,
    episodes: Mapping[str, Episode],
    batch_ids: frozenset[str],
    times: Mapping[int, TimeResolution],
    counter: TokenCounter,
    ts: datetime,
) -> tuple[str, dict[str, int]]:
    """Verify, plan and publish in one write transaction. Returns ``(snapshot_id, change counts)``."""
    with write_transaction(conn):
        _require_project(conn, frozen.project_id)
        run = conn.execute(
            "SELECT status FROM dream_runs WHERE dream_run_id=?", (frozen.run_id,)
        ).fetchone()
        if run is None or run["status"] != "running":
            raise StaleParentError("dream lock was recovered by another run")
        head = get_head_snapshot(conn, frozen.project_id)
        head_id = head.snapshot_id if head else None
        # A pin made during the model call moves HEAD but not the content, so
        # re-planning on the new HEAD is safe. Anything else is a real conflict.
        if head_id != frozen.parent_id and not _only_pins_between(
            conn, frozen.project_id, head_id, frozen.parent_id
        ):
            raise StaleParentError(f"HEAD moved from {frozen.parent_id} to {head_id}")

        state = load_state(conn, frozen.project_id, head_id)
        tombstones = _tombstones(conn, frozen.project_id)
        allowed = (
            batch_ids
            | {e for n in state.nodes for e in n.episode_ids}
            | {e for ids in tombstones.values() for e in ids}
        )
        planned = consolidate(
            state.nodes,
            state.edges,
            extraction.candidates,
            episodes=episodes,
            allowed_evidence=frozenset(allowed),
            times=times,
            pair_hints=extraction.pair_hints,
            tombstones=tombstones,
            now_iso=ts.isoformat(),
        )
        pack = pack_l0(
            planned.nodes,
            planned.edges,
            now=ts,
            counter=counter,
            retained={n.node_id for n in state.nodes if n.in_l0},
        )
        nodes = apply_pack(planned.nodes, pack)
        changes = [*planned.changelog, *promotion_changes(state.nodes, nodes)]
        sid = create_snapshot(
            conn,
            frozen.project_id,
            head_id,
            "dream",
            nodes,
            planned.edges,
            pack.entries,
            changes,
            frozen.max_seq,
        )
        conn.execute(
            "UPDATE dream_runs SET status='succeeded', finished_at=?, output_snapshot_id=?, error=NULL, "
            "lock_expires_at=NULL WHERE dream_run_id=?",
            (ts.isoformat(), sid, frozen.run_id),
        )
    return sid, dict(Counter(c.action for c in changes))


def _run_project(
    conn: sqlite3.Connection,
    runner: DreamRunner,
    project_id: str,
    *,
    ts: datetime,
    counter: TokenCounter,
    temporal_fallback: bool,
    timeout_s: float,
    lock_ttl_s: float,
) -> DreamReport:
    run_id = new_id()
    runner_name = str(getattr(runner, "name", None) or type(runner).__name__)
    frozen = _acquire(conn, project_id, run_id, runner_name, ts, lock_ttl_s)
    if isinstance(frozen, _Locked):
        return DreamReport(
            "locked",
            project_id,
            error=f"locked by dream run {frozen.holder} (pid {frozen.pid}, lease until {frozen.expires})",
        )
    base = {
        "project_id": project_id,
        "dream_run_id": run_id,
        "input_snapshot_id": frozen.parent_id,
    }
    gateway = _Gateway(conn, runner, run_id, timeout_s)
    try:
        if frozen.max_seq <= frozen.consumed:
            _finish(conn, run_id, "noop", ts)
            return DreamReport("noop", **base)
        batch = _load_batch(conn, frozen)
        batch_ids = frozenset(e.episode_id for e in batch)
        parent_nodes = load_state(conn, project_id, frozen.parent_id).nodes
        extraction = parse_extraction(
            gateway.call(build_extract_prompt(batch, parent_nodes), CANDIDATE_SCHEMA)
        )
        evidence = [e for c in extraction.candidates for e in c.evidence_episode_ids]
        episodes = {e.episode_id: e for e in batch} | _load_episodes(
            conn, project_id, evidence
        )
        times = resolve_times(
            gateway if temporal_fallback else None, extraction, episodes
        )
        sid, counts = _publish(
            conn, frozen, extraction, episodes, batch_ids, times, counter, ts
        )
        return DreamReport(
            "succeeded",
            **base,
            output_snapshot_id=sid,
            episodes=len(batch),
            model_calls=gateway.calls,
            changes=counts,
        )
    except StaleParentError as exc:
        error = redact_error(f"stale: {exc}")
        _finish(conn, run_id, "stale", ts, error=error)
        return DreamReport("stale", **base, error=error, model_calls=gateway.calls)
    except Exception as exc:  # noqa: BLE001 - every failure is recorded, HEAD stays
        error = redact_error(f"{type(exc).__name__}: {exc}")
        _finish(conn, run_id, "failed", ts, error=error)
        return DreamReport("failed", **base, error=error, model_calls=gateway.calls)
    except BaseException:
        _finish(conn, run_id, "failed", ts, error="interrupted")
        raise


_ORDER = ("failed", "stale", "succeeded", "locked", "noop")


def run_dream(
    conn: sqlite3.Connection,
    runner: DreamRunner,
    *,
    project_id: str | None = None,
    now: datetime | None = None,
    counter: TokenCounter | None = None,
    temporal_fallback: bool = False,
    timeout_s: float = 300,
    lock_ttl_s: float = DEFAULT_LOCK_TTL_S,
) -> DreamReport:
    """Consolidate new episodes into a new snapshot.

    ``project_id=None`` runs all authorized active projects (never
    ``__unclassified__``) and aggregates; the aggregate status is the first of
    failed, stale, succeeded, locked, noop that occurred. ``now`` anchors lease
    and record times (naive values count as UTC). ``temporal_fallback=True``
    allows one extra model call per project for expressions the rules cannot
    resolve. Pass a connection that is not inside a transaction.

    Raises:
        PermissionError: An explicit ``project_id`` is not accessible.
        RuntimeError: ``conn`` is inside a transaction.
    """
    if conn.in_transaction:
        raise RuntimeError("run_dream must not be called inside a transaction")
    ts = _aware(now or datetime.now(UTC))
    counter = counter or default_counter()
    options = {
        "ts": ts,
        "counter": counter,
        "temporal_fallback": temporal_fallback,
        "timeout_s": timeout_s,
        "lock_ttl_s": lock_ttl_s,
    }
    if project_id is not None:
        return _run_project(conn, runner, project_id, **options)
    projects = [
        r[0]
        for r in conn.execute(
            "SELECT project_id FROM projects WHERE authorized AND status='active' AND project_id<>? "
            "ORDER BY project_id",
            (UNCLASSIFIED_PROJECT_ID,),
        )
    ]
    reports: list[DreamReport] = []
    for pid in projects:
        try:
            reports.append(_run_project(conn, runner, pid, **options))
        except PermissionError:  # revoked while the batch was running
            continue
    status = next((s for s in _ORDER if any(r.status == s for r in reports)), "noop")
    errors = [f"{r.project_id}: {r.error}" for r in reports if r.error]
    return DreamReport(
        status,
        error="; ".join(errors) or None,
        episodes=sum(r.episodes for r in reports),
        model_calls=sum(r.model_calls for r in reports),
        changes=dict(sum((Counter(r.changes) for r in reports), Counter())),
        reports=tuple(reports),
    )
