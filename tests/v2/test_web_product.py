import json
from contextlib import closing
from pathlib import Path

import pytest

from linkloom.v2.coldstart.parser import parse_export
from linkloom.v2.inference import FakeRunner
from linkloom.v2.store import connect
from linkloom.v2.web.api import ProductAPI


def call(api, path, body=None, **query):
    status, data = api.handle(
        "GET" if body is None else "POST", "/api/v2/" + path, query, body
    )
    assert status == 200, data
    return data


def upload(data):
    return {"files": [{"filename": "conversations.json", "content": json.dumps(data)}]}


def conversations(method, goal, role="assistant"):
    return [
        {
            "id": sid,
            "messages": [{"role": speaker, "content": content, "create_time": stamp}],
        }
        for sid, speaker, content, stamp in [
            ("old", role, method, 100),
            ("new", "user", goal, 200),
        ]
    ]


class Grounded(FakeRunner):
    def run(self, prompt, **kwargs):
        sessions = json.loads(prompt.split("Sessions grouped by session_id:\n")[1])

        def entry(ep):
            return {
                "title": "unsupported",
                "summary": "unsupported",
                "method": "unsupported",
                "evidence": [{"episode_id": ep["episode_id"], "quote": ep["content"]}],
            }

        old = sessions["old"][0]
        invented = entry(old)
        invented["evidence"][0]["quote"] = "使用不存在的方法"
        return FakeRunner(
            [
                {
                    "knowledge": [entry(old), invented],
                    "projects": [entry(sessions["new"][0])],
                    "ideas": [],
                }
            ]
        ).run(prompt)


def test_import(tmp_path):
    def node(parent, children, role, content):
        return {
            "parent": parent,
            "children": children,
            "message": {
                "author": {"role": role},
                "content": {"parts": [{}, content]},
                "create_time": 1600000000.5,
            },
        }

    secret = "sk-" + "x" * 25
    tree = [
        {
            "conversation_id": "session",
            "title": "问答",
            "current_node": "c",
            "mapping": {
                "root": node(None, ["a"], "system", "skip"),
                "a": node("root", ["b", "c"], "user", secret),
                "c": node("a", [], "assistant", "regen"),
                "b": node("a", [], "assistant", "initial"),
            },
        }
    ]

    def contents(conversation):
        return [i.content for i in parse_export(json.dumps([conversation])).items]

    assert contents(tree[0]) == [secret, "regen"]
    assert contents(dict(tree[0], current_node="b")) == [secret, "initial"]
    assert contents({"mapping": tree[0]["mapping"]}) == [secret, "regen"]
    assert contents(dict(tree[0], current_node="missing")) == [secret, "regen"]

    db = tmp_path / "memory.db"
    api = ProductAPI(db, Grounded)
    assert call(api, "workspace/status")["is_empty"]
    files = upload(tree)
    for name in ("claude_session.jsonl", "codex_session.jsonl"):
        content = (
            (Path(__file__).parent / "fixtures/collect" / name)
            .read_text()
            .replace("@@A@@", str(tmp_path))
            .replace("@@B@@", str(tmp_path))
        )
        files["files"].append({"filename": name, "content": content})
    before = db.read_bytes()
    preview = call(api, "import/preview", files)
    assert before == db.read_bytes()
    assert preview["formats"] == ["chatgpt", "claude_code", "codex"]
    assert preview["new_count"] == 7 and preview["redaction_count"] == 1
    assert secret not in str(preview)
    assert call(api, "import/commit", files)["imported_count"] == 7
    again = call(api, "import/commit", files)
    assert again["imported_count"] == 0 and again["skipped_duplicates"] == 7
    assert call(api, "import/preview", files)["duplicate_count"] == 7
    eps = call(api, "episodes")
    assert "initial" not in {e["content"] for e in eps}
    assert {e["speaker"] for e in eps} == {"user", "assistant"}
    assert (
        eps[0]["title"] == "问答"
        and eps[0]["date"] == "2020-09-13T12:26:40.500000+00:00"
    )
    with closing(connect(db)) as conn:
        assert all(
            secret not in r[0] for r in conn.execute("SELECT content FROM l2_episodes")
        )
        assert "REDACTED" in eps[0]["content"]
    invalid = {
        "files": [
            {"filename": "note.md", "content": "rollback"},
            {"filename": "bad.json", "content": "?"},
        ]
    }
    assert api.handle("POST", "/api/v2/import/commit", {}, invalid)[0] == 400
    assert len(call(api, "episodes")) == 7


def test_isolation(tmp_path):
    db = tmp_path / "mine.db"
    api = ProductAPI(db, Grounded)
    data = upload([{"role": "user", "content": "personal"}])
    call(api, "import/commit", data)
    before = db.read_bytes()
    demo = call(api, "workspace/mode", {"mode": "demo"})
    assert demo["db_file"] == "mine.demo.db" and demo["episode_count"] == 2
    call(api, "import/commit", data)
    api = ProductAPI(db, Grounded)
    assert len(call(api, "episodes")) == 3
    assert call(api, "workspace/demo/reset", {})["episode_count"] == 2
    assert db.read_bytes() == before
    assert call(api, "workspace/mode", {"mode": "personal"})["episode_count"] == 1


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("Use sourdough starter and fold the dough", "I want a sourdough bakery"),
        ("Create SQLite indexes on dates", "Build a SQLite index tool"),
    ],
)
def test_grounded(tmp_path, a, b):
    db = tmp_path / "db"
    api = ProductAPI(db, Grounded)
    call(api, "import/commit", upload(conversations(a, b)))
    assert call(api, "dream/run", {})["status"] == "succeeded"
    assert [i["summary"] for i in call(api, "knowledge")] == [a]
    assert call(api, "projects")[0]["title"] == b
    (s,) = call(api, "suggestions")
    for field, text, speaker in [("knowledge", a, "assistant"), ("target", b, "user")]:
        (e,) = s[field]["evidence"]
        assert e["speaker"] == speaker and e["date"] and e["source"] == "import"
        assert e["quote"] == text and text in s["reason"]
    call(api, "suggestions/" + s["suggestion_id"] + "/dismiss", {})
    api = ProductAPI(db, Grounded)
    call(api, "dream/run", {})
    assert call(api, "suggestions") == []
    assert (
        call(api, "suggestions", status="dismissed")[0]["suggestion_id"]
        == s["suggestion_id"]
    )


@pytest.mark.parametrize(
    ("text", "role"), [("想做小鼠动画", "user"), ("Use sourdough starter", "assistant")]
)
def test_no_invention(tmp_path, text, role):
    api = ProductAPI(tmp_path / "db", Grounded)
    call(api, "import/commit", upload(conversations(text, "计划做小鼠动画", role)))
    assert call(api, "dream/run", {})["status"] == "succeeded"
    assert len(call(api, "knowledge")) == int(role == "assistant")
    assert not call(api, "suggestions")


@pytest.mark.parametrize(
    "failure", [None, TimeoutError(), RuntimeError(), "not JSON", {}]
)
def test_pending(tmp_path, failure):
    api = ProductAPI(
        tmp_path / "db", lambda: FakeRunner([failure], is_available=failure is not None)
    )
    ids = call(
        api, "import/commit", upload(conversations("使用组合索引 50%", "想做索引项目"))
    )["episode_ids"]
    assert call(api, "dream/run", {})["status"] == "pending_model"
    assert not call(api, "dream/status")["model_status"]["available"]
    assert call(api, "review/stats")["unorganized_count"] == 2
    assert len(call(api, "episodes", organized="false")) == 2
    for term, n in [("组合索引", 1), ("索引", 2), ("%", 1), ("_", 0)]:
        assert len(call(api, "search", q=term)["episodes"]) == n
    k = call(
        api,
        "knowledge",
        {
            "title": "索引",
            "summary": "数据库",
            "method": "组合",
            "episode_ids": ids[:1],
        },
    )
    t = call(api, "projects", {"kind": "idea", "title": "查询", "episode_ids": ids[1:]})
    link = call(
        api,
        "links",
        {"knowledge_id": k["item_id"], "target_id": t["item_id"], "method": "组合"},
    )
    assert call(api, "ideas") == [t]
    assert (
        call(api, "links", id=k["item_id"])
        == call(api, "links", id=t["item_id"])
        == [link]
    )
    assert call(api, "review/stats")["organized_count"] == 2


def test_workspace_purge(tmp_path):
    from linkloom.v2.store import purge_project, register_project

    path = tmp_path / "db"
    api = ProductAPI(path, Grounded)
    call(
        api,
        "import/commit",
        upload(conversations("Use SQLite indexes", "Build SQLite tools")),
    )
    call(api, "dream/run", {})
    (s,) = call(api, "suggestions")
    call(api, "suggestions/" + s["suggestion_id"] + "/accept", {})
    with closing(connect(path)) as db:
        register_project(db, "other")
        purge_project(db, "other")
        assert db.execute("SELECT count(*) FROM dt_episode_fts").fetchone()[0] == 2
        purge_project(db, "workspace")
        for table in (
            "dt_episode_fts",
            "dt_items",
            "dt_links",
            "dt_suggestions",
            "dt_episode_org",
            "dt_item_evidence",
            "dt_organize_runs",
        ):
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0


def test_demo_collision(tmp_path):
    path = tmp_path / "demo.db"
    path.write_bytes(b"unrelated")
    api = ProductAPI(tmp_path / "memory.db", Grounded)
    assert api.handle("POST", "/api/v2/workspace/demo/reset", {}, {})[0] == 409
    assert path.read_bytes() == b"unrelated"


def test_snapshot_failure_isolated(tmp_path, monkeypatch):
    from linkloom.v2.web import organize

    calls = []

    def fail(db, runner, project_id):
        calls.append((db.in_transaction, project_id))
        raise RuntimeError

    monkeypatch.setattr(organize, "get_runner", Grounded)
    monkeypatch.setattr(organize, "run_dream", fail)
    api = ProductAPI(tmp_path / "db")
    call(
        api,
        "import/commit",
        upload(conversations("Use SQLite indexes", "Build SQLite tools")),
    )
    assert call(api, "dream/run", {})["status"] == "succeeded"
    assert calls == [(False, "workspace")]
    assert len(call(api, "suggestions")) == 1
