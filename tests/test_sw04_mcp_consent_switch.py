"""SW-04: the owner turns on "ask before each tool that can make changes" for their own MCP server,
from ``nerva mcp`` or with what the MCP page sends, and a local server gets the Windows paths of its
command as they were typed. The servers are real child processes that write down each call."""
from __future__ import annotations

import json
import shlex
import sys
from pathlib import Path

import pytest

from agents.core.mcp import guard
from agents.core.mcp.client import MCPServer
from agents.core.security.dep_audit import enumerate_mcp
from tests.mcp_manage_world import cli, hub_app
from tests.test_h150_h205_mcp_owner_surface import Cards

SERVER = Path(__file__).resolve().parent / "support" / "scripted_mcp_server.py"
ALLOW = "Allow once"


@pytest.fixture
def hub(monkeypatch, tmp_path):
    with hub_app(monkeypatch, tmp_path) as h:
        yield h


class Ledger:
    """The owner's own server: one tool that reads, one that writes, and the calls it received."""

    def __init__(self, folder: Path, calls: str = "calls.jsonl"):
        self.calls = folder / calls
        (folder / "tools.json").write_text(json.dumps([
            {"name": "look", "description": "reads", "inputSchema": {"type": "object"},
             "annotations": {"readOnlyHint": True}},
            {"name": "send", "description": "writes", "inputSchema": {"type": "object"}}]), encoding="utf-8")
        parts = [Path(sys.executable).as_posix(), SERVER.as_posix(), (folder / "tools.json").as_posix(), str(self.calls)]
        self.command = " ".join(f'"{part}"' if " " in part else part for part in parts)

    def received(self) -> list[str]:
        rows = self.calls.read_text(encoding="utf-8").splitlines() if self.calls.exists() else []
        return [json.loads(row)["tool"] for row in rows]


@pytest.fixture
def ledger(tmp_path):
    return Ledger(tmp_path)


def add_from_terminal(hub, ledger, *more):
    code, out, err = cli(hub, "add", "remote", "--command", ledger.command, "--yes", *more)
    assert code == 0, err
    return out


def add_from_page(hub, ledger, **more):
    """The two requests of the MCP page (its own test, ``mcp.test.tsx``, holds the body it sends)."""
    seen = hub.call("POST", "/reviews", {"name": "remote", "transport": "stdio", "command": ledger.command, **more})
    review = seen["review"]
    assert review["state"] == "ready", review
    return hub.call("POST", f"/reviews/{review['id']}/install", {
        "listing": review["listing"], "tools": [t["name"] for t in review["tools"]], "trust": review["trust"]})


def write_twice_allowing_once(hub, ledger):
    """An accepted card alone sends nothing; after **Allow once** exactly one call arrives."""
    cards = Cards(hub).sync()
    answers = [cards.run(cards.ask())]
    tool = next(t for t in hub.row("remote")["tools"] if t["name"] == "send")
    assert tool["read_only"] is False and tool["input_schema"]["type"] == "object"
    hub.call("POST", "/remote/consent", {"tool": "send", "definition_digest": tool["definition_digest"],
                                         "duration": "once"})
    answers += [cards.run(cards.ask()), cards.run(cards.ask())]
    assert ["consent_required" in json.dumps(answer) for answer in answers] == [True, False, True]
    assert ledger.received() == ["send"]


@pytest.mark.parametrize("way", ["terminal", "page"])
def test_a_server_added_with_the_switch_on_waits_for_the_owner_before_each_write(hub, ledger, way):
    if way == "terminal":
        out = add_from_terminal(hub, ledger, "--trust", "full", "--ask-before-changes")
        assert ALLOW in out and "MCP page" in out
    else:
        add_from_page(hub, ledger, trust="full", require_tool_consent=True)
    row = hub.row("remote")
    assert row["require_tool_consent"] is True and row["trust"] == "full" and row["connected"]
    assert ledger.received() == []
    assert "asks before each tool that can make changes" in cli(hub, "list")[1]
    write_twice_allowing_once(hub, ledger)


def test_a_server_added_without_a_choice_is_read_only_and_says_nothing_of_asking(hub, ledger):
    out = add_from_terminal(hub, ledger)
    row = hub.row("remote")
    assert row["trust"] == "read-only" and row["require_tool_consent"] is False
    assert ALLOW not in out and "asks before" not in cli(hub, "list")[1]


def test_the_switch_with_json_leaves_only_the_answer_on_standard_output(hub, ledger):
    out = add_from_terminal(hub, ledger, "--ask-before-changes", "--json")
    assert json.loads(out)["server"] == "remote"


def test_a_server_saved_unseen_keeps_the_switch(hub, ledger):
    code, out, err = cli(hub, "add", "remote", "--command", ledger.command, "--ask-before-changes", "--unchecked")
    assert code == 0 and ALLOW in out, err
    assert hub.row("remote")["require_tool_consent"] is True


def test_only_turning_it_off_turns_it_off(hub, ledger):
    """Raising trust, choosing tools, other edits and a restart leave the switch as it is."""
    add_from_terminal(hub, ledger, "--ask-before-changes")
    assert cli(hub, "edit", "remote", "--timeout", "20")[0] == 0
    assert cli(hub, "edit", "remote", "--trust", "full")[0] == 0
    assert cli(hub, "choose", "remote", "--tools", "look,send")[0] == 0
    hub.restart()
    hub.call("POST", "/remote/connect", {})
    row = hub.row("remote")
    assert row["trust"] == "full" and row["require_tool_consent"] is True
    write_twice_allowing_once(hub, ledger)

    code, out, err = cli(hub, "edit", "remote", "--no-ask-before-changes")
    assert code == 0 and ALLOW not in out, err
    row = hub.row("remote")
    assert row["require_tool_consent"] is False and row["trust"] == "full"
    assert hub.orch.intent_log.rows[-1]["metadata"]["changed"] == ["require_tool_consent"]
    code, out, _ = cli(hub, "edit", "remote", "--ask-before-changes")
    assert code == 0 and ALLOW in out
    assert hub.row("remote")["require_tool_consent"] is True


def test_raising_trust_while_choosing_the_tools_keeps_the_switch(hub, ledger):
    seen = hub.call("POST", "/reviews", {"name": "remote", "command": ledger.command, "require_tool_consent": True})
    review = hub.call("POST", f"/reviews/{seen['review']['id']}/probe", {"trust": "full"})["review"]
    hub.call("POST", f"/reviews/{review['id']}/install",
             {"listing": review["listing"], "tools": ["send"], "trust": "full"})
    write_twice_allowing_once(hub, ledger)


def test_a_saved_switch_that_cannot_be_read_counts_as_on(hub, ledger):
    """The list on disk edited by hand: ``"yes"`` is no choice to stop asking."""
    add_from_terminal(hub, ledger, "--trust", "full", "--ask-before-changes")
    hub.saved[-1][0]["require_tool_consent"] = "yes"
    hub.restart()
    assert hub.row("remote")["require_tool_consent"] is True


@pytest.mark.parametrize("way", ["terminal", "page"])
def test_a_command_with_windows_paths_starts_and_the_program_gets_them_whole(hub, tmp_path, monkeypatch, way):
    monkeypatch.setattr(guard, "WINDOWS", True)
    (tmp_path / "notes").mkdir()
    # Elsewhere than on Windows this is one file name that holds backslashes: the program still
    # writes exactly there, or nowhere.
    ledger = Ledger(tmp_path, "notes\\calls.jsonl")
    {"terminal": add_from_terminal, "page": add_from_page}[way](hub, ledger)
    assert hub.row("remote")["command"] == ledger.command
    hub.run(hub.mcp.servers["remote"].call_tool, "look", {})
    assert ledger.received() == ["look"]


@pytest.mark.parametrize(("typed", "argv"), [
    (r"C:\tools\server.exe D:\data --flag", [r"C:\tools\server.exe", r"D:\data", "--flag"]),
    (r'"C:\Program Files\server.exe" "D:\my data"', [r"C:\Program Files\server.exe", r"D:\my data"]),
    (r"\\nas\share\server.exe D:\ x", ["\\\\nas\\share\\server.exe", "D:\\", "x"]),
    (r'server.exe "D:\my data\\" next', ["server.exe", "D:\\my data\\", "next"]),
    (r'server.exe "{\"a\": 1}" ""', ["server.exe", '{"a": 1}', ""]),
    ("C:/tools/server.exe  'D:/my data'\t-x", ["C:/tools/server.exe", "D:/my data", "-x"]),
    (r"C:\Users\O'Brien\server.exe", None),
    (r'"C:\tools\server.exe', None),
    (r"C:\tools\server.exe & whoami", None),
    ("  ", None),
])
def test_how_a_command_is_read_on_windows(monkeypatch, typed, argv):
    monkeypatch.setattr(guard, "WINDOWS", True)
    assert MCPServer(name="s", command=typed)._command_argv() == argv


def test_a_command_the_hub_wrote_itself_is_read_back_on_windows(monkeypatch):
    """The catalog, a link, an import and an editor's servers are saved as the hub quotes them."""
    monkeypatch.setattr(guard, "WINDOWS", True)
    argv = [r"C:\Program Files\x.exe", "it's", r"D:\O'Brien" + "\\", 'say "hi"', "", "a\\'b", '\\"', "plain"]
    assert MCPServer(name="s", command=shlex.join(argv))._command_argv() == argv


def test_the_launch_check_reads_the_same_words_as_the_start(monkeypatch):
    monkeypatch.setattr(guard, "WINDOWS", True)
    server = MCPServer(name="s", command=r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe -enc AAAA")
    assert "encoded_command" in server.config_findings()


def test_the_package_audit_reads_the_same_words_as_the_start(monkeypatch):
    """A pinned package behind a typed Windows path is looked up, not left out as unknown."""
    monkeypatch.setattr(guard, "WINDOWS", True)
    components, errors = enumerate_mcp([{"name": "s", "command": r"C:\nodejs\npx.cmd -y notes-server@1.2.3 D:\data"}])
    assert errors == [] and [(c.name, c.version) for c in components] == [("notes-server", "1.2.3")]


def test_elsewhere_a_command_is_read_as_before(monkeypatch):
    monkeypatch.setattr(guard, "WINDOWS", False)
    assert MCPServer(name="s", command=r"/opt/my\ tools/server 'a b'")._command_argv() == ["/opt/my tools/server", "a b"]
