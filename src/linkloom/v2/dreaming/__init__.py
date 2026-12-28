"""Git-style offline Dreaming consolidation engine (Spec §3, §5.5).

``run_dream`` turns new L2 episodes into a new immutable snapshot. ``rollback``,
``pin`` and ``unpin`` publish further snapshots. The CLI commands live in
``linkloom.v2.dreaming.command`` and register themselves on import.
"""

from .decay import L0BudgetError, TokenCounter, default_counter
from .pipeline import DreamReport, DreamRunner, run_dream
from .versions import SnapshotChange, changelog, diff, log, pin, rollback, unpin

__all__ = [
    "DreamReport",
    "DreamRunner",
    "L0BudgetError",
    "SnapshotChange",
    "TokenCounter",
    "changelog",
    "default_counter",
    "diff",
    "log",
    "pin",
    "rollback",
    "run_dream",
    "unpin",
]
