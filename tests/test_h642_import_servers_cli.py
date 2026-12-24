"""H642: `nerva import` reads the MCP servers of Claude Code, Codex and OpenClaw too, switched off and without a value."""
from __future__ import annotations

import io
import json

import pytest

from agents.cli import nerva
from agents.core import settings_db
from tests.test_h642_migration_plan import SECRETS, claude_code, codex, hashes, put


def openclaw(home):
    return put(home / ".openclaw" / "openclaw.json", {"mcp": {"servers": {
        "shelf": {"command": "shelf-server", "env": {"SHELF_TOKEN": SECRETS["openclaw"]}},
        "far": {"url": "https://far.example.invalid/mcp", "transport": "sse"}}}})


@pytest.mark.parametrize(("source", "make", "names"), [
    ("claude-code", claude_code, ["notes", "tracker"]), ("codex", codex, ["docs"]), ("openclaw", openclaw, ["shelf"])])
def test_the_command_brings_the_servers_over_once_and_not_connected(tmp_path, monkeypatch, source, make, names):
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("JARVIS_PROFILE", "")
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "data" / "settings.db")
    make(tmp_path / "copy")
    before = hashes(tmp_path / "copy")

    def run(verb: str) -> str:
        out = io.StringIO()
        code = nerva.main(["import", verb, "--from", source, "--home", str(tmp_path / "copy"), "--only", "mcp"],
                          context=nerva.Context(environ={"JARVIS_HOME": str(tmp_path / "data")}, out=out, err=out))
        assert code == 0, out.getvalue()
        return out.getvalue()

    said = run("plan") + run("apply")
    rows = settings_db.read_raw_setting("mcp", "servers")[1]
    assert [row["name"] for row in rows] == names
    assert all(row["imported"] == source and row["trust"] == "read-only" and row["tools_selected"] == [] for row in rows)
    assert not [value for value in SECRETS.values() if value in said + json.dumps(rows)]
    if source == "openclaw":
        assert "far" in said and "does not speak its transport" in said
    if source == "codex":
        assert rows[0]["tools_allow"] == ["search"]
    assert f"{len(names)} already_there" in run("apply")
    assert settings_db.read_raw_setting("mcp", "servers")[1] == rows and hashes(tmp_path / "copy") == before
