"""DreamTapir knowledge-graph layer over the v2 memory store.

Additive ``dt_*`` tables hold user decisions (confirmed or ignored links and
per-project next steps). Everything else is derived from the real HEAD
snapshots of authorized, active projects.
"""

from .classify import OBJECT_TYPES, TYPE_LABELS, object_type

__all__ = ["OBJECT_TYPES", "TYPE_LABELS", "object_type"]
