"""Local web dashboard for memory evolution (Spec §6.1).

``DashboardAPI`` serves project-scoped JSON, ``make_server`` exposes it on
127.0.0.1 together with the static UI. The ``dashboard`` CLI command lives in
``linkloom.v2.dashboard.command`` and registers itself on import.
"""

from .api import DashboardAPI, DashboardRetrievalAdapter
from .server import DashboardServer, make_server

__all__ = [
    "DashboardAPI",
    "DashboardRetrievalAdapter",
    "DashboardServer",
    "make_server",
]
