"""Check the printable Claude Code bundle without touching user configuration."""

import importlib
import json
import re

from linkloom.v2 import cli
from linkloom.v2.plugins import command


def test_templates():
    folder = command.ROOT / "claude-code"
    files = {
        p.relative_to(folder).as_posix(): p.read_text()
        for p in folder.rglob("*")
        if p.is_file()
    }
    assert set(files) == set(command.PARTS)
    parsed = {k: json.loads(v) for k, v in files.items() if k.endswith(".json")}
    assert parsed[".claude-plugin/plugin.json"]["name"] == "linkloom"
    fragment = parsed[".mcp.json"]["linkloom"]
    assert fragment["command"] == "${LINKLOOM_PYTHON}"
    assert fragment["args"] == [
        "-m",
        "linkloom.v2.mcp.server",
        "--db",
        "${LINKLOOM_V2_DB}",
        "--project",
        "${LINKLOOM_PROJECT_ID}",
    ]
    hooks = parsed["hooks.optional-collect.json"]["hooks"]
    assert set(hooks) == {"SessionEnd", "Stop"}
    for event in hooks.values():
        line = event[0]["hooks"][0]["command"]
        assert line.startswith('if [ "${LINKLOOM_COLLECT_CONSENT}" = yes ]; then')
        assert 'cd -- "${LINKLOOM_PROJECT_PATH}" && linkloom collect --once; fi' in line
    readme = files.pop("README.md")
    assert "hooks.optional-collect.json" in readme and "同意" in readme
    for placeholder in re.findall(r"\$\{\w+\}", str(files)):
        assert placeholder in readme
    for forbidden in (
        "--allow-",
        "memory_pin",
        "memory_rollback",
        "/home/",
        "/Users/",
        "~/",
        "/workspace/",
    ):
        assert forbidden not in str(files) + readme


def test_print(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    importlib.reload(command)
    assert cli.dispatch("plugin", ["list"]) == 0
    assert capsys.readouterr().out == "claude-code\n"
    assert cli.dispatch("plugin", ["print", "claude-code"]) == 0
    bundle = json.loads(capsys.readouterr().out)
    assert set(bundle) == set(command.PARTS)
    for part in command.PARTS:
        assert cli.dispatch("plugin", ["print", "claude-code", "--part", part]) == 0
        assert capsys.readouterr().out == bundle[part]
    assert cli.dispatch("plugin", ["print", "other"]) == 2
    assert "other" in capsys.readouterr().err
    assert cli.dispatch("plugin", ["print", "claude-code", "--part", "../secret"]) == 2
    assert not list(tmp_path.iterdir())
