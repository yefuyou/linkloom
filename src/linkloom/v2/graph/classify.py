"""Deterministic mapping from L1 nodes to the three DreamTapir object types."""

OBJECT_TYPES = ("project", "knowledge", "inspiration")
TYPE_LABELS = {"project": "项目", "knowledge": "知识", "inspiration": "灵感"}


def object_type(kind: str, epistemic_status: str) -> str:
    """Idea wins, then project state; everything else is knowledge."""
    if kind == "idea" or epistemic_status == "idea":
        return "inspiration"
    if kind == "project_state":
        return "project"
    return "knowledge"
