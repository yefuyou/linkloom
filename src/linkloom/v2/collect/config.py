"""Collector configuration, project authorization and project attribution."""

from __future__ import annotations

import json
import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .common import (
    INTERNAL_RUNNER_DIRNAME,
    UNCLASSIFIED_PROJECT_ID,
    is_within,
    path_parts,
)

HOME_ENV = "LINKLOOM_V2_HOME"
CONFIG_FILENAME = "collect.json"


def default_home() -> Path:
    env = os.environ.get(HOME_ENV)
    return Path(env) if env else Path.home() / ".linkloom" / "v2"


@dataclass(frozen=True)
class AuthorizedProject:
    project_id: str
    root_path: str
    excluded: tuple[str, ...] = ()  # sub-directories (absolute, or relative to root_path)
    paused: bool = False
    revoked: bool = False

    @property
    def active(self) -> bool:
        return not (self.paused or self.revoked)

    def is_excluded(self, path: str) -> bool:
        for sub in self.excluded:
            full = sub if os.path.isabs(sub) else os.path.join(self.root_path, sub)
            if is_within(path, full):
                return True
        return False


@dataclass
class CollectConfig:
    home: Path = field(default_factory=default_home)
    claude_dir: Path = field(default_factory=lambda: Path.home() / ".claude" / "projects")
    codex_dir: Path = field(default_factory=lambda: Path.home() / ".codex" / "sessions")
    inbox_dir: Path | None = None  # default: <home>/inbox
    projects: list[AuthorizedProject] = field(default_factory=list)
    background_enabled: bool = False  # background collection is OFF by default
    internal_run_ids: frozenset[str] = frozenset()
    internal_log_paths: tuple[Path, ...] = ()  # extra isolated Dream CLI log locations
    internal_runner_dir: Path | None = None  # Layer 1 prefix; default: <home>/internal-runner
    offsets_path: Path | None = None  # default: <home>/collect_offsets.json

    def __post_init__(self) -> None:
        self.home = Path(self.home)
        self.claude_dir = Path(self.claude_dir)
        self.codex_dir = Path(self.codex_dir)
        if self.inbox_dir is None:
            self.inbox_dir = self.home / "inbox"
        self.inbox_dir = Path(self.inbox_dir)
        if self.offsets_path is None:
            self.offsets_path = self.home / "collect_offsets.json"
        self.offsets_path = Path(self.offsets_path)
        self.internal_log_paths = tuple(Path(p) for p in self.internal_log_paths)
        self.internal_run_ids = frozenset(self.internal_run_ids)
        if self.internal_runner_dir is None:
            self.internal_runner_dir = self.home / INTERNAL_RUNNER_DIRNAME
        self.internal_runner_dir = Path(os.path.expanduser(str(self.internal_runner_dir)))

    @property
    def internal_roots(self) -> tuple[Path, ...]:
        """Layer 1 path prefixes: the dedicated internal runner dir plus extra isolated paths."""
        return (self.internal_runner_dir, *self.internal_log_paths)  # type: ignore[misc]

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> CollectConfig:
        kwargs: dict[str, Any] = {}
        for key in ("home", "claude_dir", "codex_dir", "inbox_dir", "offsets_path"):
            if data.get(key):
                kwargs[key] = Path(os.path.expanduser(str(data[key])))
        kwargs["background_enabled"] = bool(data.get("background_enabled", False))
        kwargs["internal_run_ids"] = frozenset(data.get("internal_run_ids", ()))
        kwargs["internal_log_paths"] = tuple(
            Path(os.path.expanduser(str(p))) for p in data.get("internal_log_paths", ())
        )
        if data.get("internal_runner_dir"):
            kwargs["internal_runner_dir"] = Path(os.path.expanduser(str(data["internal_runner_dir"])))
        kwargs["projects"] = [
            AuthorizedProject(
                project_id=str(p["project_id"]),
                root_path=str(p["root_path"]),
                excluded=tuple(p.get("excluded", ())),
                paused=bool(p.get("paused", False)),
                revoked=bool(p.get("revoked", False)),
            )
            for p in data.get("projects", ())
        ]
        return cls(**kwargs)

    @classmethod
    def load(cls, path: Path | None = None) -> CollectConfig:
        """Load JSON config; a missing file gives the safe defaults (nothing authorized)."""
        path = path or default_home() / CONFIG_FILENAME
        if not path.is_file():
            return cls()
        with path.open("r", encoding="utf-8") as fh:
            return cls.from_dict(json.load(fh))


@dataclass(frozen=True)
class Resolution:
    """Outcome of attributing a record: a project, the unclassified area, or denied."""

    project_id: str | None
    reason: str = ""  # set when denied: unauthorized / paused / revoked / excluded

    @property
    def denied(self) -> bool:
        return self.project_id is None


class ProjectResolver:
    def __init__(self, projects: Iterable[AuthorizedProject]) -> None:
        self._projects = list(projects)

    @property
    def has_active(self) -> bool:
        return any(p.active for p in self._projects)

    def by_id(self, project_id: str) -> AuthorizedProject | None:
        return next((p for p in self._projects if p.project_id == project_id), None)

    def resolve_id(self, project_id: str) -> Resolution:
        project = self.by_id(project_id)
        if project is None:
            return Resolution(None, "unauthorized")
        return self._check(project, None)

    def resolve(self, cwd: str | None) -> Resolution:
        """Longest-prefix match on root_path. No cwd -> unclassified, never guessed."""
        if not cwd or (not os.path.isabs(cwd) and not cwd.startswith(("/", "\\"))):
            return Resolution(UNCLASSIFIED_PROJECT_ID)
        best: AuthorizedProject | None = None
        for project in self._projects:
            if is_within(cwd, project.root_path) and (
                best is None or len(path_parts(project.root_path)) > len(path_parts(best.root_path))
            ):
                best = project
        if best is None:
            return Resolution(None, "unauthorized")
        return self._check(best, cwd)

    @staticmethod
    def _check(project: AuthorizedProject, cwd: str | None) -> Resolution:
        if project.revoked:
            return Resolution(None, "revoked")
        if project.paused:
            return Resolution(None, "paused")
        if cwd is not None and project.is_excluded(cwd):
            return Resolution(None, "excluded")
        return Resolution(project.project_id)
