"""H651: the MCP guide works as it is written: its tutorial runs, and what it names exists."""

from __future__ import annotations

import re
import shlex
import sys
from pathlib import Path

import pytest

from agents.core import settings_db
from agents.core.settings_db import validate_category
from tests.mcp_manage_world import cli, hub_app

DOCS = Path(__file__).resolve().parents[1] / "docs"
GUIDE = (DOCS / "MCP_GUIDE.md").read_text(encoding="utf-8")
TUTORIAL = GUIDE.split("\n## Tutorial")[1].split("\n## ")[0]


def _blocks(kind: str, text: str) -> list[str]:
    return re.findall(rf"```{kind}\n(.*?)```", text, re.S)


@pytest.fixture
def hub(monkeypatch, tmp_path):
    with hub_app(monkeypatch, tmp_path) as h:
        yield h


def _call(hub, tool: str, **given) -> dict:
    async def go():
        return await hub.mcp.call_tool(f"notes/{tool}", given)

    return hub.run(go)


def test_the_tutorial_runs_from_its_first_command_to_its_last(hub, tmp_path):
    [program] = _blocks("python", TUTORIAL)
    (tmp_path / "notes_server.py").write_text(program, encoding="utf-8")
    notes = tmp_path / "notes"
    notes.mkdir()
    (notes / "milk.txt").write_text("Buy milk.", encoding="utf-8")
    said = []
    for n, step in enumerate(_blocks("sh", TUTORIAL)):
        for line in step.replace("python3", Path(sys.executable).as_posix()).replace("/path/to", tmp_path.as_posix()).splitlines():
            code, out, err = cli(hub, *shlex.split(line)[2:])
            assert code == 0, (line, out, err)
            said.append(out)
        if n == 0:      # connected with the two tools that read
            assert hub.row("notes")["connected"] and hub.row("notes")["tools_selected"] == ["list_notes", "read_note"]
            assert _call(hub, "list_notes")["content"][0]["text"] == "milk.txt"
            assert _call(hub, "read_note", name="milk.txt")["content"][0]["text"] == "Buy milk."
            assert "error" in _call(hub, "add_note", name="tea.txt", text="Buy tea.")
        elif n == 1:    # it may write now, and only after Allow once
            assert _call(hub, "add_note", name="tea.txt", text="Buy tea.")["error"] == "consent_required"
            digest = next(t["definition_digest"] for t in hub.row("notes")["tools"] if t["name"] == "add_note")
            hub.call("POST", "/notes/consent", {"tool": "add_note", "definition_digest": digest, "duration": "once"})
            assert _call(hub, "add_note", name="../tea.txt", text="Buy tea.")["content"][0]["text"] == "wrote tea.txt"
            assert _call(hub, "add_note", name="cup.txt", text="Buy a cup.")["error"] == "consent_required"
    assert n == 2 and "no MCP servers" in said[-1] and hub.mcp.servers == {}
    assert sorted(path.name for path in notes.iterdir()) == ["milk.txt", "tea.txt"] and not (tmp_path / "tea.txt").exists()


def test_every_command_setting_and_page_the_guide_names_exists(hub):
    from agents.cli.nerva import build_parser

    parser, tried = build_parser(), 0
    for line in re.findall(r"nerva mcp [^`|\n]+", GUIDE):
        words = shlex.split(line.split("#")[0].rstrip(",;. "))
        if "…" in line or len(words) < 3:
            continue
        parser.parse_args(words[1:])           # an unknown verb or option ends the test
        tried += 1
    assert tried > 15
    rows = {f"{row['category']}.{row['key']}" for row in settings_db.DEFAULTS}
    named = set(re.findall(r"\b((?:llm|mcp|security)\.[a-z_]+)\b", GUIDE))
    assert named and named <= rows
    for link in re.findall(r"\]\(([^)#]+\.md)(?:#[^)]*)?\)", GUIDE):
        assert (DOCS / link).is_file(), link
    for flag in set(re.findall(r"JARVIS_MCP_\w+", GUIDE)):
        assert flag in (DOCS / "FLAGS.md").read_text(encoding="utf-8")


@pytest.mark.parametrize(("value", "good"), [
    (None, True), ([], True), (["jarvis", "friday"], True),
    ("jarvis", False), ({"jarvis": True}, False), ([1], False), (["a b"], False), (["x"] * 65, False)])
def test_the_list_of_offered_agents_is_a_list_of_ids_or_nothing(value, good):
    assert (validate_category("mcp", {"exposed_agents": value}) == []) is good


@pytest.mark.parametrize(("chosen", "offered"), [
    (None, ["jarvis", "friday"]), (["frigga"], ["frigga"]), ([], []), ("jarvis", []), ({"jarvis": 1}, [])])
def test_agents_that_stay_on_this_machine_are_offered_only_by_name(hub, monkeypatch, chosen, offered):
    from types import SimpleNamespace

    agents = {name: SimpleNamespace(config={}) for name in ("jarvis", "friday", "frigga", "ultron", "howard")}
    settings = {"mcp.exposed_agents": chosen}
    monkeypatch.setattr(hub.web, "orch", SimpleNamespace(
        agents=agents, audit=None, get_setting=lambda key, default=None: settings.get(key, default)))
    reply = hub.call("GET", "/inbound")
    assert [row["id"] for row in reply["agents"] if row["offered"]] == offered
    assert reply["tools"] == [f"ask_{name}" for name in offered] and reply["enabled"] is False
    hub.call("GET", "/inbound", status=401, headers={})


@pytest.mark.parametrize("argv", [["on", "x"], ["off", "--agents", "jarvis"], ["token"], ["token", "x", "--days", "91"],
                                  ["revoke"], ["on", "--agents", " "], ["on", "--may", "read"],
                                  ["token", "x", "--may", "events", "--days", "31"]])
def test_wrong_use_of_the_command_changes_nothing(hub, argv, monkeypatch):
    before = settings_db.get_value("mcp", "server_enabled")
    code, _out, err = cli(hub, "inbound", *argv)
    assert code == 2 and err
    assert settings_db.get_value("mcp", "server_enabled") == before
