"""Offline tests for the cold-start export prompt and ``linkloom import`` (#155)."""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import sys
from dataclasses import asdict
from pathlib import Path

import pytest

from linkloom.v2.coldstart import import_cmd, redaction, tokens
from linkloom.v2.coldstart.importer import confirm_imported, preview_import, run_import
from linkloom.v2.coldstart.l0 import render_l0
from linkloom.v2.coldstart.models import (
    UNCLASSIFIED_PROJECT_ID,
    ColdstartError,
    ImportedL0Entry,
    ImportedNode,
    SnapshotDraft,
)
from linkloom.v2.coldstart.parser import parse_export
from linkloom.v2.coldstart.storage import FileStore, MemoryStore, open_sqlite_store
from linkloom.v2.coldstart.summary import (
    SECTION_DECISIONS,
    SECTION_PENDING,
    build_summary,
    render_summary,
)

FIXTURES = Path(__file__).parent / "fixtures" / "coldstart"
CLOCK = "2025-01-02T03:04:05+00:00"
SECRETS = ("sk-TESTFAKE0123456789abcdefghij", "hunter2-fake-pw", "AKIAIOSFODNN7EXAMPLE", "MIIFAKEFAKEFAKE")
SECTIONS = ("Profile", "Preferences", "Projects", "Decisions", "Timeline")


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def do_import(store, name: str, **kwargs):
    return run_import(store, fixture(name), clock=lambda: CLOCK, **kwargs)


def episodes_of(store, project: str):
    return store.list_episodes(project)


def dump_everything(store, project: str) -> str:
    """Serialize all persisted data of a project (episodes, nodes, L0, changelog)."""
    payload: dict = {"episodes": [asdict(e) for e in store.list_episodes(project)], "snapshots": []}
    for snap in store.list_snapshots(project):
        head = store.get_head(project)
        payload["snapshots"].append(
            {"head": asdict(head) if head else None, "changelog": [asdict(c) for c in store.list_changelog(project, snap.snapshot_id)]}
        )
    return json.dumps(payload, ensure_ascii=False)


# --------------------------------------------------------------------------- prompt


@pytest.mark.parametrize(
    ("lang", "no_fabrication", "unknown_rule", "code_block"),
    [("zh", "不要编造", "unknown", "代码块"), ("en", "Do not fabricate", "unknown", "code block")],
)
def test_prompt_is_complete(capsys, lang, no_fabrication, unknown_rule, code_block):
    assert import_cmd.prompt_main(["--lang", lang]) == 0
    out = capsys.readouterr().out
    for section in SECTIONS:
        assert f"## {section}" in out
    assert no_fabrication in out and unknown_rule in out and code_block in out
    for field in ("time:", "valid:", "source:"):
        assert field in out
    assert ("<!--" not in out) and out.endswith("\n")


def test_prompt_default_is_chinese_and_bad_lang_rejected(capsys):
    assert import_cmd.prompt_main([]) == 0
    assert "不要编造" in capsys.readouterr().out
    assert import_cmd.prompt_main(["--lang", "fr"]) == 2


def test_prompt_example_round_trips_through_parser():
    """The format the prompt asks for is exactly what the parser understands."""
    for lang in ("zh", "en"):
        result = parse_export(import_cmd.load_prompt(lang))
        assert {i.section for i in result.items} >= set(SECTIONS)


# --------------------------------------------------------------------------- parser


def test_parser_structured_fenced_english():
    result = parse_export(fixture("structured_en.md"))
    assert result.format == "structured"
    sections = [i.section for i in result.items]
    assert sections == ["Profile"] * 2 + ["Preferences"] * 2 + ["Projects"] * 2 + ["Decisions"] * 2 + ["Timeline"]
    assert [f.reason for f in result.failures] == ["text outside any section"]
    old = next(i for i in result.items if i.content == "Old blog engine")
    assert (old.still_valid, old.time_text, old.source_note) == ("no", "2019", "stated in chat")
    assert {i.kind for i in result.items} == {"profile", "preference", "project_state", "code_decision", "fact"}


def test_parser_chinese_aliases_inside_fence():
    result = parse_export(fixture("structured_zh.md"))
    assert [i.section for i in result.items] == list(SECTIONS)
    assert not result.failures
    assert result.items[3].valid_from == "2024-04-02"


def test_parser_loose_markdown_and_plain_text():
    loose = parse_export(fixture("loose.md"))
    assert loose.format == "loose" and not loose.failures
    texts = [i.content for i in loose.items]
    assert "I mostly write Python and some Go." in texts
    assert "Dark themes especially on terminals" in texts  # nested bullet joins its parent
    assert "Prefers tabs over spaces. Also dislikes long meetings." in texts
    assert {"Wakes up early", "Runs on weekends"} <= set(texts)
    plain = parse_export(fixture("plain.txt"))
    assert [i.content for i in plain.items] == [
        "I am a data engineer in Berlin. I use dbt and Airflow every day.",
        "Currently migrating a warehouse from Redshift to BigQuery.",
        "Decided last spring to drop Hadoop.",
    ]
    assert {i.section for i in plain.items} == {"Unsorted"}


def test_parser_json_array_with_line_ranges():
    result = parse_export(fixture("export.json"))
    assert result.format == "json"
    assert [i.content for i in result.items] == [
        "Likes concise answers",
        "Maintains the LinkLoom project",
        "Chose SQLite over Postgres",
        "Plays guitar",
    ]
    assert [i.section for i in result.items][1:] == ["Projects", "Decisions", "Profile"]
    assert result.items[1].still_valid == "yes" and result.items[1].valid_from == "2024-03-05"
    assert result.items[0].line_start == 2
    assert [f.reason for f in result.failures] == ["missing content", "unsupported JSON element (int)"]
    assert "role" in result.items[1].display_text()  # kept only as an untrusted note


def test_parser_json_wrapped_in_object_with_one_list():
    text = '{\n  "version": 1,\n  "memories": [\n    "first",\n    {"content": "second", "section": "Profile"}\n  ]\n}'
    result = parse_export(text)
    assert result.format == "json" and not result.failures
    assert [(i.content, i.line_start, i.line_end) for i in result.items] == [("first", 4, 4), ("second", 5, 5)]
    assert [i.content for i in parse_export('{"items": ["x"]}').items] == ["x"]
    ambiguous = parse_export('{"a": ["x"], "b": ["y"]}')
    assert not ambiguous.items and [f.reason for f in ambiguous.failures] == ["missing content"]
    plain_object = parse_export('{"note": "hello"}')
    assert [i.content for i in plain_object.items] == ["hello"]


def test_parser_malformed_export_never_drops_fragments():
    result = parse_export(fixture("malformed.md"))
    reasons = sorted(f.reason for f in result.failures)
    assert reasons == [
        "garbled text (control or replacement characters)",
        "missing content (metadata only)",
        "text outside any section",
    ]
    assert result.skipped_placeholders == 1
    assert any("unclosed code fence" in w for w in result.warnings)
    assert [i.content for i in result.items if i.section == "Decisions"] == ["Prefers Rust", "unclosed fence kept going"]


def test_parser_invalid_json_falls_back_to_text_with_warning():
    result = parse_export('[{"content": "a", ]')
    assert any("invalid" in w for w in result.warnings)
    assert result.items or result.failures


def test_parser_is_deterministic():
    text = fixture("loose.md")
    assert parse_export(text) == parse_export(text)


# --------------------------------------------------------------------------- import: L2 / L1 / L0


def test_import_counts_snapshot_and_changelog():
    store = MemoryStore()
    report = do_import(store, "structured_en.md", source="chatgpt", project_id="proj-a")
    assert (len(report.items), len(report.failures)) == (9, 1)
    eps = episodes_of(store, "proj-a")
    assert len(eps) == 10 and report.episodes_created == 10
    snaps = store.list_snapshots("proj-a")
    assert [(s.version, s.trigger) for s in snaps] == [(1, "import")]
    head = store.get_head("proj-a")
    assert len(head.nodes) == 9 == report.nodes_created
    adds = store.list_changelog("proj-a", head.snapshot_id)
    assert [c.action for c in adds] == ["ADD"] * 9
    assert {c.node_id for c in adds} == {n.node_id for n in head.nodes}
    assert all(n.recorded_at == CLOCK for n in head.nodes)
    ep_ids = {e.episode_id for e in eps}
    assert all(set(n.episode_ids) <= ep_ids and n.episode_ids for n in head.nodes)


def test_every_node_is_unverified_import_and_episodes_are_unknown_actor():
    store = MemoryStore()
    do_import(store, "export.json", source="claude", project_id="p")
    head = store.get_head("p")
    assert head.nodes and {n.epistemic_status for n in head.nodes} == {"unverified"}
    assert {"profile", "code_decision", "project_state", "fact"} >= {n.kind for n in head.nodes}
    for ep in episodes_of(store, "p"):
        assert (ep.source, ep.origin, ep.actor) == ("import", "import", "unknown")
        assert ep.content_hash == hashlib.sha256(ep.content.encode()).hexdigest()
        assert ep.line_start is not None and ep.line_end >= ep.line_start
    assert all(n.object == "claude" for n in head.nodes)  # source label kept on the node


def test_decisions_section_is_never_a_confirmed_decision():
    store = MemoryStore()
    do_import(store, "structured_en.md", project_id="p")
    decisions = [n for n in store.get_head("p").nodes if n.kind == "code_decision"]
    assert len(decisions) == 2
    assert {n.epistemic_status for n in decisions} == {"unverified"}


def test_node_kinds_are_schema_legal():
    store = MemoryStore()
    for name in ("structured_en.md", "loose.md", "plain.txt", "export.json", "dates.md"):
        do_import(store, name, project_id=name)
        legal = {"profile", "preference", "project_state", "code_decision", "idea", "fact"}
        assert {n.kind for n in store.get_head(name).nodes} <= legal


def test_valid_from_only_when_date_is_explicit():
    store = MemoryStore()
    do_import(store, "dates.md", project_id="p")
    by_text = {n.text.split(" [")[0]: n for n in store.get_head("p").nodes}
    assert by_text["Lives in Lisbon"].valid_from == "2023-06-15"
    assert by_text["Speaks Portuguese"].valid_from is None
    assert by_text["Photo archive tool"].valid_from is None  # "last year"
    assert by_text["Recipe app"].valid_from is None  # year only
    assert by_text["2024-02-29 shipped v1 of the archive tool"].valid_from == "2024-02-29"
    assert by_text["2023-02-30 impossible date stays unknown"].valid_from is None
    assert by_text["Moved cities sometime in spring"].valid_from is None
    assert all(n.valid_from != CLOCK[:10] for n in by_text.values())  # never the import time
    eps = {e.content: e for e in episodes_of(store, "p")}
    assert any(e.occurred_at == "2023-06-15" for e in eps.values())


def test_initial_l0_is_small_labelled_and_points_to_pending_section():
    store = MemoryStore()
    report = do_import(store, "structured_en.md", project_id="p")
    l0 = report.l0_text
    assert "[待确认] Backend engineer" in l0
    assert SECTION_PENDING in l0
    assert "Use SQLite instead of Postgres" not in l0  # unverified decisions are not surfaced as decisions
    assert tokens.count_tokens(l0) == report.l0_tokens <= 2000
    stored = store.get_head("p").l0_entries
    assert render_l0(stored) == l0
    assert {e.section for e in stored} <= {"profile", "active", "directory"}
    assert any(n.in_l0 for n in store.get_head("p").nodes)


@pytest.mark.parametrize("ruler", ["bytes", "words"])
def test_l0_budget_holds_for_large_import(monkeypatch, ruler):
    if ruler == "words":
        monkeypatch.setattr(tokens, "_load_encoder", lambda: (lambda t: t.split()))
    else:
        monkeypatch.setattr(tokens, "_load_encoder", lambda: None)
    lines = ["## Profile"] + [f"- 画像条目 {i} " + "很长的描述 " * 30 + f"| time: unknown | valid: yes | source: s{i}" for i in range(400)]
    lines += ["## Projects"] + [f"- Project {i} " + "details " * 40 for i in range(400)]
    lines += ["## Decisions"] + [f"- Decision {i}" for i in range(100)]
    store = MemoryStore()
    report = run_import(store, "\n".join(lines), project_id="big", clock=lambda: CLOCK)
    assert report.nodes_created == 900
    assert tokens.count_tokens(report.l0_text) <= 2000
    assert "另有" in report.l0_text  # overflow is folded, not silently cut
    again = MemoryStore()
    assert run_import(again, "\n".join(lines), project_id="big", clock=lambda: CLOCK).l0_text == report.l0_text


def test_token_fallback_is_an_upper_bound(monkeypatch):
    monkeypatch.setattr(tokens, "_load_encoder", lambda: None)
    text = "你好 hello"
    assert tokens.count_tokens(text) == len(text.encode())
    cut = tokens.truncate_to_tokens("你好世界" * 50, 40)
    assert tokens.count_tokens(cut) <= 40 and cut.endswith("…")


# --------------------------------------------------------------------------- projects


def test_project_binding_and_unclassified_default():
    store = MemoryStore()
    do_import(store, "structured_en.md", project_id="proj-a")
    do_import(store, "plain.txt")
    assert len(episodes_of(store, "proj-a")) == 10
    unclassified = episodes_of(store, UNCLASSIFIED_PROJECT_ID)
    assert len(unclassified) == 3
    assert all(e.project_id == UNCLASSIFIED_PROJECT_ID for e in unclassified)
    assert all("Berlin" not in e.content for e in episodes_of(store, "proj-a"))
    assert all("Shenzhen" not in e.content for e in unclassified)
    assert build_summary(store, "proj-b") is None


def test_same_file_into_two_projects_is_not_merged():
    store = MemoryStore()
    do_import(store, "structured_en.md", project_id="a")
    do_import(store, "structured_en.md", project_id="b")
    ids_a = {e.episode_id for e in episodes_of(store, "a")}
    ids_b = {e.episode_id for e in episodes_of(store, "b")}
    assert len(ids_a) == len(ids_b) == 10 and not ids_a & ids_b
    nodes_a = {n.node_id for n in store.get_head("a").nodes}
    assert all(set(n.episode_ids) <= ids_b for n in store.get_head("b").nodes)
    assert nodes_a  # node ids may coincide across projects but never reference the other project's L2


def test_unclassified_snapshot_is_not_visible_through_a_project():
    store = MemoryStore()
    do_import(store, "plain.txt")
    assert store.get_head("proj-a") is None
    pending = build_summary(store, UNCLASSIFIED_PROJECT_ID)
    assert pending is not None and len(pending.sections[SECTION_PENDING]) == 3


# --------------------------------------------------------------------------- idempotency / dry run / HEAD


def test_reimport_is_idempotent():
    store = MemoryStore()
    first = do_import(store, "structured_en.md", project_id="p")
    second = do_import(store, "structured_en.md", project_id="p")
    assert (second.episodes_created, second.episodes_existing) == (0, 10)
    assert len(episodes_of(store, "p")) == 10
    assert [s.version for s in store.list_snapshots("p")] == [1]
    assert second.snapshot_id is None and second.snapshot_skipped_reason == "no_new_items"
    assert first.snapshot_id == store.get_head("p").snapshot_id


def test_duplicate_lines_inside_one_file_stay_distinct_and_replay_safe():
    text = "## Profile\n- Likes tea\n- Likes tea\n"
    store = MemoryStore()
    run_import(store, text, project_id="p", clock=lambda: CLOCK)
    run_import(store, text, project_id="p", clock=lambda: CLOCK)
    assert len(episodes_of(store, "p")) == 2
    assert len(store.get_head("p").nodes) == 2


def test_edited_reimport_adds_only_new_nodes_in_a_new_snapshot():
    store = MemoryStore()
    do_import(store, "structured_zh.md", project_id="p")
    head = store.get_head("p")
    edited = fixture("structured_zh.md").replace("## 时间线", "## 偏好\n- 新增偏好 | time: unknown | valid: yes | source: x\n## 时间线")
    report = run_import(store, edited, project_id="p", clock=lambda: CLOCK)
    assert report.episodes_created == 1 and report.nodes_created == 1 and report.snapshot_id
    new_head = store.get_head("p")
    assert (new_head.version, new_head.trigger) == (2, "import")
    assert new_head.nodes[:5] == head.nodes and len(new_head.nodes) == 6 and len(episodes_of(store, "p")) == 6
    assert [c.action for c in store.list_changelog("p", new_head.snapshot_id)] == ["ADD"]
    assert run_import(store, edited, project_id="p", clock=lambda: CLOCK).snapshot_skipped_reason == "no_new_items"
    assert len(store.list_snapshots("p")) == 2


def test_second_distinct_file_adds_nodes_and_keeps_confirmed_status():
    store = MemoryStore()
    do_import(store, "structured_zh.md", project_id="p")
    first = store.get_head("p").nodes[3]
    confirm_imported(store, "p", [first.node_id])
    report = do_import(store, "plain.txt", project_id="p")
    assert report.nodes_created == 3 and report.changelog_added == 3 and report.snapshot_skipped_reason is None
    head = store.get_head("p")
    assert [s.version for s in store.list_snapshots("p")] == [1, 2, 3] and head.trigger == "import"
    status = {n.node_id: n.epistemic_status for n in head.nodes}
    assert status[first.node_id] == "confirmed_decision" and len(status) == 8
    assert list(status.values()).count("unverified") == 7
    summary = build_summary(store, "p")
    pending = " ".join(i.text for i in summary.sections[SECTION_PENDING])
    assert "Berlin" in pending and "BigQuery" in pending and first.text not in pending
    assert [i.node_id for i in summary.sections[SECTION_DECISIONS]] == [first.node_id]
    assert all(c.action == "ADD" for c in store.list_changelog("p", head.snapshot_id))
    assert tokens.count_tokens(report.l0_text) <= 2000
    assert do_import(store, "plain.txt", project_id="p").snapshot_id is None
    assert len(store.list_snapshots("p")) == 3


def test_second_import_into_unclassified_behaves_the_same():
    store = MemoryStore()
    do_import(store, "plain.txt")
    report = do_import(store, "loose.md")
    assert report.snapshot_id and report.nodes_created == len(report.items)
    assert len(store.get_head(UNCLASSIFIED_PROJECT_ID).nodes) == 3 + len(report.items)
    assert do_import(store, "loose.md").snapshot_id is None
    assert len(store.list_snapshots(UNCLASSIFIED_PROJECT_ID)) == 2


def test_non_import_head_is_never_replaced():
    store = MemoryStore()
    keep = ImportedNode(node_id="old", text="old decision", kind="code_decision", epistemic_status="confirmed_decision")
    sid = store.publish_snapshot("p", None, SnapshotDraft("dream", (keep,), (), (), ()))
    report = do_import(store, "structured_en.md", project_id="p")
    assert report.snapshot_skipped_reason == "head_exists" and report.episodes_created == 10
    head = store.get_head("p")
    assert head.snapshot_id == sid and [n.node_id for n in head.nodes] == ["old"]
    assert len(store.list_snapshots("p")) == 1


def test_dry_run_prints_items_and_writes_nothing(tmp_path, monkeypatch, capsys):
    home = tmp_path / "home"
    monkeypatch.setenv("LINKLOOM_V2_HOME", str(home))
    monkeypatch.setenv("LINKLOOM_V2_DB", str(home / "memory.db"))

    def boom():
        raise AssertionError("dry-run must not open storage")

    path = tmp_path / "in.md"
    shutil.copy(FIXTURES / "malformed.md", path)
    assert import_cmd.import_main([str(path), "--dry-run", "--project", "p"], store_factory=boom) == 0
    out = capsys.readouterr().out
    assert "[dry-run]" in out and "Engineer in Tokyo" in out and "解析失败" in out and "警告" in out
    assert not home.exists()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["in.md"]


def test_preview_import_has_no_side_effects_and_reports_redactions():
    report = preview_import(fixture("secrets.md"))
    assert report.dry_run and report.redaction_count >= 4
    assert not any(s in render_for(report) for s in SECRETS)


def render_for(report) -> str:
    return import_cmd.render_report(report)


# --------------------------------------------------------------------------- failures & redaction


def test_parse_failures_are_counted_and_preserved_in_l2():
    store = MemoryStore()
    report = do_import(store, "malformed.md", project_id="p")
    assert len(report.failures) == 3
    failed = [e for e in episodes_of(store, "p") if e.session_id == "import:parse_failed"]
    assert len(failed) == 3
    contents = "\n".join(e.content for e in failed)
    assert "Hope this helps." in contents and "lost its content" in contents and "\ufffd" in contents
    assert len(episodes_of(store, "p")) == len(report.items) + 3
    assert "解析失败 3" in import_cmd.render_report(report)
    assert all(not n.text.startswith("Here you go") for n in store.get_head("p").nodes)


def test_secrets_are_redacted_before_anything_is_persisted(tmp_path):
    store = FileStore(tmp_path / "v2")
    report = do_import(store, "secrets.md", project_id="p")
    assert report.redaction_count >= 4
    for ep in episodes_of(store, "p"):
        assert ep.content_hash == hashlib.sha256(ep.content.encode()).hexdigest()  # hash of the REDACTED text
    assert any(e.redaction_count for e in episodes_of(store, "p"))
    blobs = [dump_everything(store, "p"), report.l0_text, import_cmd.render_report(report)]
    summary = build_summary(store, "p")
    blobs.append(render_summary(summary))
    blobs.extend(p.read_text(encoding="utf-8") for p in (tmp_path / "v2").iterdir())
    for blob in blobs:
        for secret in SECRETS:
            assert secret not in blob
    assert "[REDACTED" in blobs[0]


def test_shared_redactor_is_preferred_when_available(monkeypatch):
    class Result:
        text = "scrubbed"

        def __init__(self) -> None:
            self.findings = [type("F", (), {"kind": "x"})()]

    monkeypatch.setattr(redaction, "_load_shared", lambda: (lambda text: Result()))
    out = redaction.redact_secrets("anything")
    assert out.text == "scrubbed" and out.total == 1
    store = MemoryStore()
    run_import(store, "very secret thing", project_id="p", clock=lambda: CLOCK)
    assert [e.content for e in episodes_of(store, "p")] == ["scrubbed"]


def test_fallback_redactor_is_idempotent_and_keeps_plain_text():
    text = fixture("secrets.md")
    once = redaction._fallback_redact(text).text
    assert redaction._fallback_redact(once).text == once
    clean = "max_tokens: 4096 and a normal sentence"
    assert redaction._fallback_redact(clean).text == clean


# --------------------------------------------------------------------------- summary & confirmation


def section_block(rendered: str, title: str) -> str:
    parts = rendered.split(f"## {title}\n", 1)[1]
    return parts.split("\n## ", 1)[0]


def test_summary_puts_imported_items_in_pending_section_only():
    store = MemoryStore()
    do_import(store, "structured_en.md", project_id="p")
    summary = build_summary(store, "p")
    assert summary.sections[SECTION_DECISIONS] == ()
    assert len(summary.sections[SECTION_PENDING]) == 9
    rendered = render_summary(summary)
    assert section_block(rendered, SECTION_DECISIONS).strip() == "（无）"
    pending = section_block(rendered, SECTION_PENDING)
    assert "来自导入，尚未确认" in pending and "Use SQLite instead of Postgres" in pending
    assert [t for t in summary.sections] == [
        "当前决定", "保留旧方案的原因", "实现进度", "未决冲突", SECTION_PENDING, "依据",
    ]  # fmt: skip
    assert render_summary(build_summary(store, "p")) == rendered  # deterministic projection
    assert "sha256:" in section_block(rendered, "依据")


def test_confirm_promotes_only_chosen_nodes_in_a_new_snapshot():
    store = MemoryStore()
    do_import(store, "structured_en.md", project_id="p")
    head = store.get_head("p")
    pick = next(n for n in head.nodes if n.text.startswith("Use SQLite"))
    result = confirm_imported(store, "p", [pick.node_id])
    assert result.confirmed == (pick.node_id,) and result.snapshot_id != head.snapshot_id
    new_head = store.get_head("p")
    assert (new_head.version, new_head.trigger, new_head.snapshot_id) == (2, "import", result.snapshot_id)
    status = {n.node_id: n.epistemic_status for n in new_head.nodes}
    assert status.pop(pick.node_id) == "confirmed_decision"
    assert set(status.values()) == {"unverified"} and len(status) == 8
    changes = store.list_changelog("p", result.snapshot_id)
    assert [(c.action, c.node_id) for c in changes] == [("PROMOTE", pick.node_id)]
    assert json.loads(changes[0].after_json) == {"epistemic_status": "confirmed_decision"}
    summary = build_summary(store, "p")
    assert [i.node_id for i in summary.sections[SECTION_DECISIONS]] == [pick.node_id]
    assert pick.node_id not in [i.node_id for i in summary.sections[SECTION_PENDING]]
    assert len(summary.sections[SECTION_PENDING]) == 8
    assert store.get_head("p").l0_entries and "Use SQLite" in render_l0(new_head.l0_entries)
    assert [n.epistemic_status for n in head.nodes] == ["unverified"] * 9  # the old snapshot is untouched


def test_confirm_is_idempotent_and_validates_ids():
    store = MemoryStore()
    do_import(store, "structured_en.md", project_id="p")
    ids = [n.node_id for n in store.get_head("p").nodes]
    with pytest.raises(ColdstartError, match="unknown node id"):
        confirm_imported(store, "p", [ids[0], "nope"])
    assert len(store.list_snapshots("p")) == 1  # nothing published on error
    assert confirm_imported(store, "p", [ids[0]]).snapshot_id
    again = confirm_imported(store, "p", [ids[0]])
    assert again.snapshot_id is None and again.unchanged == (ids[0],)
    assert len(store.list_snapshots("p")) == 2
    everything = confirm_imported(store, "p")
    assert len(everything.confirmed) == 8
    assert confirm_imported(store, "p").snapshot_id is None
    assert len(store.list_snapshots("p")) == 3
    assert {n.epistemic_status for n in store.get_head("p").nodes} == {"confirmed_decision"}
    assert build_summary(store, "p").sections[SECTION_PENDING] == ()


def test_nothing_is_confirmed_without_explicit_confirmation():
    store = MemoryStore()
    for name in ("structured_en.md", "export.json", "loose.md"):
        do_import(store, name, project_id=name)
        do_import(store, name, project_id=name)
        assert "confirmed_decision" not in {n.epistemic_status for n in store.get_head(name).nodes}
        assert build_summary(store, name).sections[SECTION_DECISIONS] == ()


def test_confirm_without_snapshot_fails_cleanly():
    with pytest.raises(ColdstartError, match="no snapshot"):
        confirm_imported(MemoryStore(), "p")


def test_confirm_keeps_edges_and_foreign_l0(tmp_path):
    from linkloom.v2.coldstart.models import ImportedEdge

    store = MemoryStore()
    a = ImportedNode(node_id="a", text="a", predicate="imported_from")
    b = ImportedNode(node_id="b", text="b", predicate="imported_from")
    edge = ImportedEdge("a", "b", "relates", "e1")
    l0 = (ImportedL0Entry("a", "profile", "kept", 1, 0, "l0x"),)
    store.publish_snapshot("p", None, SnapshotDraft("dream", (a, b), (edge,), l0, ()))
    confirm_imported(store, "p", ["a"])
    head = store.get_head("p")
    assert head.edges == (edge,) and head.l0_entries == l0  # Dreaming's L0 is copied, not regenerated


# --------------------------------------------------------------------------- CLI


def test_cli_import_prints_report_and_summary(tmp_path, capsys):
    store = FileStore(tmp_path / "v2")
    path = FIXTURES / "structured_zh.md"
    code = import_cmd.import_main(
        [str(path), "--source", "chatgpt", "--project", "proj-a"], store_factory=lambda: store
    )
    out = capsys.readouterr().out
    assert code == 0
    assert "导入完成" in out and "初始快照" in out and "changelog ADD 5" in out and "L0：" in out
    assert f"## {SECTION_PENDING}" in out and "SQLite" in out
    assert section_block(out, SECTION_DECISIONS).strip().startswith("（无）")
    assert set(os.listdir(tmp_path / "v2")) == {"episodes.jsonl", "snapshots.jsonl"}


def test_cli_unclassified_notice_and_reload_idempotency(tmp_path, capsys):
    root = tmp_path / "v2"
    args = [str(FIXTURES / "plain.txt")]
    assert import_cmd.import_main(args, store_factory=lambda: FileStore(root)) == 0
    assert "待归类区" in capsys.readouterr().out
    assert import_cmd.import_main(args, store_factory=lambda: FileStore(root)) == 0
    assert "新增 0，已存在 3" in capsys.readouterr().out
    reopened = FileStore(root)
    assert len(reopened.list_episodes(UNCLASSIFIED_PROJECT_ID)) == 3 and len(reopened.list_snapshots(UNCLASSIFIED_PROJECT_ID)) == 1


def test_cli_confirm_all_and_by_id(tmp_path, capsys):
    root = tmp_path / "v2"
    base = [str(FIXTURES / "structured_zh.md"), "--project", "p"]
    assert import_cmd.import_main([*base, "--confirm"], store_factory=lambda: FileStore(root)) == 0
    assert "已确认 5 条" in capsys.readouterr().out
    store = FileStore(root)
    assert {n.epistemic_status for n in store.get_head("p").nodes} == {"confirmed_decision"}
    assert len(store.list_snapshots("p")) == 2
    assert import_cmd.import_main([*base, "--confirm"], store_factory=lambda: FileStore(root)) == 0
    assert "没有需要确认" in capsys.readouterr().out and len(FileStore(root).list_snapshots("p")) == 2

    other = tmp_path / "other"
    pid = [str(FIXTURES / "structured_zh.md"), "--project", "q"]
    import_cmd.import_main(pid, store_factory=lambda: FileStore(other))
    capsys.readouterr()
    first = FileStore(other).get_head("q").nodes[0].node_id
    assert import_cmd.import_main([*pid, "--confirm", first], store_factory=lambda: FileStore(other)) == 0
    statuses = [n.epistemic_status for n in FileStore(other).get_head("q").nodes]
    assert statuses.count("confirmed_decision") == 1 and statuses.count("unverified") == 4


def test_cli_confirm_without_file(tmp_path, capsys):
    root = tmp_path / "v2"
    factory = lambda: FileStore(root)
    assert import_cmd.import_main([str(FIXTURES / "structured_zh.md"), "--project", "p"], store_factory=factory) == 0
    capsys.readouterr()
    first = FileStore(root).get_head("p").nodes[0].node_id
    assert import_cmd.import_main(["--project", "p", "--confirm", first], store_factory=factory) == 0
    out = capsys.readouterr().out
    assert "已确认 1 条" in out and SECTION_PENDING in out
    assert import_cmd.import_main(["--project", "p", "--confirm"], store_factory=factory) == 0
    assert "已确认 4 条" in capsys.readouterr().out
    assert import_cmd.import_main(["--project", "p", "--confirm"], store_factory=factory) == 0
    assert "没有需要确认" in capsys.readouterr().out
    assert {n.epistemic_status for n in FileStore(root).get_head("p").nodes} == {"confirmed_decision"}
    assert len(FileStore(root).list_snapshots("p")) == 3


def test_cli_confirm_without_file_errors(tmp_path, capsys):
    assert import_cmd.import_main(["--confirm", "--project", "none"], store_factory=MemoryStore) == 1
    assert "no snapshot" in capsys.readouterr().err
    assert import_cmd.import_main(["--project", "p"], store_factory=MemoryStore) == 2
    assert "FILE is required" in capsys.readouterr().err
    assert import_cmd.import_main(["--dry-run", "--confirm"], store_factory=MemoryStore) == 2


def test_cli_errors(tmp_path, capsys):
    store = MemoryStore
    assert import_cmd.import_main([str(tmp_path / "missing.md")], store_factory=store) == 1
    assert import_cmd.import_main([str(FIXTURES / "plain.txt"), "--dry-run", "--confirm"], store_factory=store) == 2
    assert import_cmd.import_main([str(FIXTURES / "plain.txt"), "--source", "bing"], store_factory=store) == 2
    assert import_cmd.import_main([str(FIXTURES / "plain.txt"), "--project", " "], store_factory=store) == 2
    assert import_cmd.import_main([str(FIXTURES / "plain.txt"), "--confirm", "nope", "--project", "p"], store_factory=store) == 1
    assert "unknown node id" in capsys.readouterr().err


def test_cli_reads_stdin(monkeypatch, capsys):
    data = fixture("plain.txt").encode()
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(data), encoding="utf-8"))
    assert import_cmd.import_main(["-", "--dry-run"], store_factory=MemoryStore) == 0
    assert "Berlin" in capsys.readouterr().out


def test_register_commands_uses_registry_signature():
    registry: dict = {}
    import_cmd.register_commands(registry.__setitem__)
    assert set(registry) == {"prompt", "import"}
    assert registry["prompt"] is import_cmd.prompt_main and registry["import"] is import_cmd.import_main


def test_main_dispatches_subcommands(capsys):
    assert import_cmd.main(["prompt", "--lang", "en"]) == 0
    assert "## Timeline" in capsys.readouterr().out
    assert import_cmd.main([]) == 2


# --------------------------------------------------------------------------- real #153 store (optional)


@pytest.fixture
def real_store(tmp_path, monkeypatch):
    src = os.environ.get("LL_V2_STORE_PATH")
    if not src or not (Path(src) / "store.py").is_file():
        pytest.skip("set LL_V2_STORE_PATH to a #153 linkloom/v2 directory to run the real-store test")
    pkg = tmp_path / "pkgs" / "v2real"
    pkg.mkdir(parents=True)
    for name in ("__init__.py", "store.py", "models.py", "schema.py"):
        shutil.copy(Path(src) / name, pkg / name)
    monkeypatch.syspath_prepend(str(tmp_path / "pkgs"))
    import importlib

    store_mod = importlib.import_module("v2real.store")
    models_mod = importlib.import_module("v2real.models")
    adapter = open_sqlite_store(store_mod, models_mod, tmp_path / "db" / "memory.db")
    yield adapter, store_mod
    adapter.close()
    for name in [m for m in sys.modules if m.startswith("v2real")]:
        del sys.modules[name]


def test_real_153_store_roundtrip(real_store):
    adapter, store_mod = real_store
    conn = adapter._conn
    report = do_import(adapter, "structured_en.md", project_id="proj-a")
    assert report.episodes_created == 10 and report.nodes_created == 9
    assert len(store_mod.list_episodes(conn, "proj-a")) == 10
    head = store_mod.get_head_snapshot(conn, "proj-a")
    assert (head.version, head.trigger) == (1, "import")
    assert conn.execute("SELECT count(*) FROM memory_changelog WHERE action='ADD'").fetchone()[0] == 9
    assert conn.execute("SELECT count(*) FROM l1_provenance").fetchone()[0] == 9
    again = do_import(adapter, "structured_en.md", project_id="proj-a")
    assert again.episodes_created == 0 and len(store_mod.list_episodes(conn, "proj-a")) == 10
    assert len(adapter.list_snapshots("proj-a")) == 1

    node = next(n for n in adapter.get_head("proj-a").nodes if n.text.startswith("Use SQLite"))
    assert confirm_imported(adapter, "proj-a", [node.node_id]).snapshot_id
    assert confirm_imported(adapter, "proj-a", [node.node_id]).snapshot_id is None
    summary = build_summary(adapter, "proj-a")
    assert [i.node_id for i in summary.sections[SECTION_DECISIONS]] == [node.node_id]
    assert len(adapter.list_snapshots("proj-a")) == 2


def test_real_153_store_unclassified_and_unknown_project(real_store):
    adapter, store_mod = real_store
    conn = adapter._conn
    report = do_import(adapter, "plain.txt")
    assert report.episodes_created == 3 and report.snapshot_id
    count = conn.execute("SELECT count(*) FROM l2_episodes WHERE project_id=?", (UNCLASSIFIED_PROJECT_ID,)).fetchone()[0]
    assert count == 3
    assert store_mod.get_head_snapshot(conn, UNCLASSIFIED_PROJECT_ID) is None  # #153 hides it
    assert store_mod.search_l1(conn, UNCLASSIFIED_PROJECT_ID, "Berlin") == []
    assert build_summary(adapter, UNCLASSIFIED_PROJECT_ID) is not None  # sidecar snapshot
    assert do_import(adapter, "plain.txt").episodes_created == 0
    assert len(adapter.list_snapshots(UNCLASSIFIED_PROJECT_ID)) == 1
    assert store_mod.list_episodes(conn, "other-project") == []
    do_import(adapter, "plain.txt", project_id="other-project")  # explicit project is registered
    assert conn.execute("SELECT authorized FROM projects WHERE project_id='other-project'").fetchone()[0] == 1
    conn.execute("UPDATE projects SET authorized=0 WHERE project_id='other-project'")
    with pytest.raises(ColdstartError, match="not authorized"):
        do_import(adapter, "plain.txt", project_id="other-project")


def test_real_153_store_second_import_publishes_on_top_of_head(real_store):
    adapter, store_mod = real_store
    do_import(adapter, "structured_zh.md", project_id="p")
    node = adapter.get_head("p").nodes[3]
    confirm_imported(adapter, "p", [node.node_id])
    report = do_import(adapter, "plain.txt", project_id="p")
    assert report.nodes_created == 3 and report.snapshot_id
    head = store_mod.get_head_snapshot(adapter._conn, "p")
    assert head.version == 3 and head.parent_snapshot_id
    status = {n.node_id: n.epistemic_status for n in adapter.get_head("p").nodes}
    assert status[node.node_id] == "confirmed_decision" and len(status) == 8
    assert do_import(adapter, "plain.txt", project_id="p").snapshot_id is None
    do_import(adapter, "plain.txt")
    second = do_import(adapter, "loose.md")
    assert second.snapshot_id and len(adapter.get_head(UNCLASSIFIED_PROJECT_ID).nodes) == 3 + len(second.items)
    assert len(adapter.list_snapshots(UNCLASSIFIED_PROJECT_ID)) == 2
