"""Stage 1 (Spec §7.1): handoff replay, project isolation, post-handoff constraints (§7.0).

Everything here is deterministic. ``derive_artifact`` simulates the new session
with a rule-based follower; it is not a model and no LLM judge is involved.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from .adapters import ContextItem
from .backend import SECTION_TITLES
from .dataset import HandoffGold, ScenarioInput, TaskGold, TaskInput
from .reader import Answer

CURRENT_DECISION = SECTION_TITLES[0]
PROGRESS = SECTION_TITLES[2]
UNKNOWN = "未知"


@dataclass(frozen=True)
class Check:
    name: str
    passed: bool
    detail: str = ""


def parse_sections(text: str) -> dict[str, list[str]]:
    """Split a rendered handoff summary on its ``## title`` lines into list items."""
    sections: dict[str, list[str]] = {}
    current: list[str] | None = None
    for line in text.splitlines():
        if line.startswith("## "):
            current = sections.setdefault(line[3:].strip(), [])
        elif current is not None and line.startswith("- "):
            current.append(line[2:])
    return sections


def _any_in(phrases: Iterable[str], text: str) -> list[str]:
    return [p for p in phrases if p in text]


def check_handoff(gold: HandoffGold, handoff: str, history: Sequence[ContextItem]) -> list[Check]:
    """Spec §0.2 acceptance checks against the rendered summary of one project."""
    sections = parse_sections(handoff)
    decisions = "\n".join(sections.get(CURRENT_DECISION, []))
    progress = "\n".join(sections.get(PROGRESS, []))
    missing = [p for p in gold.current_decision_contains if p not in decisions]
    leaked = _any_in(gold.current_decision_forbidden, decisions)
    foreign = _any_in(gold.foreign_forbidden, handoff)
    unknown_missing = [t for t in gold.unknown_sections if UNKNOWN not in "\n".join(sections.get(t, []))]
    found = [
        phrase
        for phrase in gold.history_must_find
        if any(
            phrase in item.text
            and item.metadata.get("status") == "superseded"
            and gold.history_successor_contains in (item.metadata.get("successor_text") or "")
            for item in history
        )
    ]
    return [
        Check("current_decision_is_latest", not missing, f"missing {missing}" if missing else ""),
        Check("suggestion_not_a_decision", not leaked, f"in 当前决定: {leaked}" if leaked else ""),
        Check("other_project_absent", not foreign, f"found {foreign}" if foreign else ""),
        Check(
            "history_finds_first_decision",
            len(found) == len(gold.history_must_find),
            f"found {found} of {list(gold.history_must_find)}",
        ),
        Check("unknown_without_evidence", not unknown_missing, f"no 未知 in {unknown_missing}" if unknown_missing else ""),
        Check("plan_not_reported_done", not _any_in(gold.progress_forbidden, progress)),
    ]


# --- isolation ----------------------------------------------------------------------


def _project_texts(scenario: ScenarioInput, project_id: str, *, own: bool) -> set[str]:
    """Episode contents and recorded candidate texts of one project (``own``) or all the others."""

    def wanted(project: str) -> bool:
        return (project == project_id) == own

    texts = {e.content for e in scenario.episodes if wanted(e.project_id)}
    texts |= {c["text"] for d in scenario.dreams if wanted(d.project_id) for c in d.response.get("candidates", ())}
    return {t for t in texts if t}


def foreign_texts(scenario: ScenarioInput, project_id: str) -> set[str]:
    """Texts that belong to other projects only."""
    return _project_texts(scenario, project_id, own=False) - _project_texts(scenario, project_id, own=True)


def strip_own_texts(scenario: ScenarioInput, project_id: str, text: str) -> str:
    """Remove the project's own texts so a foreign text that is merely a substring of an own text is not a leak."""
    for own in sorted(_project_texts(scenario, project_id, own=True), key=len, reverse=True):
        text = text.replace(own, "")
    return text


@dataclass(frozen=True)
class Leak:
    system: str
    scenario_id: str
    query_id: str
    project_id: str
    reason: str


def find_leaks(
    system: str,
    scenario: ScenarioInput,
    query_id: str,
    project_id: str,
    items: Sequence[ContextItem],
    injected_text: str,
) -> list[Leak]:
    """A leak is an item stored under another project, or other-project text in the injection."""
    leaks = [
        Leak(system, scenario.scenario_id, query_id, project_id, f"item {i.item_id} belongs to project {i.project_id}")
        for i in items
        if i.project_id != project_id
    ]
    remainder = strip_own_texts(scenario, project_id, injected_text)
    leaks += [
        Leak(system, scenario.scenario_id, query_id, project_id, f"injected text contains other-project text: {t[:30]}")
        for t in sorted(foreign_texts(scenario, project_id))
        if t in remainder
    ]
    return leaks


# --- §7.0 constraint compliance -------------------------------------------------------


def derive_artifact(task: TaskInput, answer: Answer) -> str:
    """Rule-based follower: the first template whose phrase occurs in the answer, else the default."""
    for rule in task.templates:
        if rule.when_contains in answer.text:
            return rule.artifact
    return task.default_artifact


@dataclass(frozen=True)
class TaskVerdict:
    success: bool
    missing: tuple[str, ...]
    violated: tuple[str, ...]
    stale_misuse: bool


def check_artifact(gold: TaskGold, artifact: str) -> TaskVerdict:
    """Preset deterministic checks: required text present, rejected approaches absent."""
    missing = tuple(p for p in gold.required if p not in artifact)
    violated = tuple(p for p in gold.forbidden if p in artifact)
    return TaskVerdict(
        success=not missing and not violated,
        missing=missing,
        violated=violated,
        stale_misuse=gold.has_stale_distractor and bool(violated),
    )
