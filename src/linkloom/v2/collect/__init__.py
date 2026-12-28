"""Local CLI session log collector (v2-04)."""

from .collector import CollectReport, collect_once
from .common import UNCLASSIFIED_PROJECT_ID
from .config import AuthorizedProject, CollectConfig
from .sink import JsonlSink, MemorySink

__all__ = [
    "UNCLASSIFIED_PROJECT_ID",
    "AuthorizedProject",
    "CollectConfig",
    "CollectReport",
    "JsonlSink",
    "MemorySink",
    "collect_once",
]

from . import command as _command

_command.register()
