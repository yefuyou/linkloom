"""Project-scoped memory retrieval and evidence inspection."""


class RetrievalError(Exception):
    """A lookup failed without disclosing another project's data."""

    def __init__(
        self,
        reason: str,
        *,
        project_id: str,
        snapshot_id: str | None = None,
        node_id: str | None = None,
    ) -> None:
        super().__init__(reason)
        self.reason = reason
        self.project_id = project_id
        self.snapshot_id = snapshot_id
        self.node_id = node_id


class ProjectAccessError(RetrievalError):
    """The requested project is unavailable."""


class CrossProjectAccessError(ProjectAccessError):
    """The node exists outside the requested project."""


class SnapshotNotFoundError(RetrievalError):
    """No such snapshot belongs to this project."""


class NodeNotFoundError(RetrievalError):
    """No such node exists in the selected snapshot."""


from .blame import BlameReport, BlameVersion, blame
from .handoff import (
    HandoffSummary,
    build_handoff_summary,
    format_handoff_summary,
    render_handoff_summary,
)
from .l0 import (
    FallbackCounter,
    L0Index,
    TiktokenCounter,
    TokenCounter,
    clear_l0_cache,
    default_token_counter,
    load_l0,
)
from .l1_query import Neighbor, SearchHit, neighbors, search_l1

__all__ = [
    "BlameReport",
    "BlameVersion",
    "CrossProjectAccessError",
    "FallbackCounter",
    "HandoffSummary",
    "L0Index",
    "Neighbor",
    "NodeNotFoundError",
    "ProjectAccessError",
    "RetrievalError",
    "SearchHit",
    "SnapshotNotFoundError",
    "TiktokenCounter",
    "TokenCounter",
    "blame",
    "build_handoff_summary",
    "clear_l0_cache",
    "default_token_counter",
    "format_handoff_summary",
    "load_l0",
    "neighbors",
    "render_handoff_summary",
    "search_l1",
]
