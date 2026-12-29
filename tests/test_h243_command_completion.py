"""H243: the words of a slash line complete from the live command catalog, names and arguments.

Everything is asked at ``POST /api/commands/complete`` of one booted hub, the route the message box,
the quickbar and ``nerva chat -i`` ask.
"""

from __future__ import annotations

import io
import re

import pytest

from agents.core.command_completion import _MARK, arguments
from agents.core.commands import SlashCommand, build_default_registry
from tests.slash_hub import GUEST, OWNER, booted, real_doors


@pytest.fixture(scope="module")
def hub(tmp_path_factory):
    with booted(tmp_path_factory.mktemp("h243")) as client:
        yield client


@pytest.fixture(autouse=True)
def nothing_ran(hub, monkeypatch):
    """The hub's own doors, and no handler entered by any completion."""
    from agents.core.commands import CommandRegistry

    ran: list[str] = []
    monkeypatch.setattr(CommandRegistry, "_started", staticmethod(lambda command: ran.append(command.name)))
    real_doors()
    yield
    assert ran == []


def items(hub, line, who=OWNER, **more):
    reply = hub.post("/api/commands/complete", json={"line": line, **more}, headers=who)
    assert reply.status_code == 200, reply.text
    return reply.json()["items"]


def values(hub, line, who=OWNER):
    return [item["value"] for item in items(hub, line, who)]


def test_names_and_arguments_come_from_the_live_registry(hub):
    assert values(hub, "/voi") == ["/voice"]
    assert values(hub, "/voice ") == ["off", "voice", "always"]
    assert values(hub, "/voice al") == ["always"]
    assert values(hub, "/shelve") == []
    added = hub.orch.commands.register(SlashCommand("shelve", "put a thing away", lambda _ctx: "done",
                                                    usage="[top|bottom] [--label <text>]"))
    try:
        assert values(hub, "/shel") == ["/shelve"]
        assert values(hub, "/shelve ") == ["top", "bottom", "--label"]
        assert values(hub, "/shelve top --") == ["--label"]
    finally:
        hub.orch.commands.unregister(added)
    assert values(hub, "/shelve ") == []


@pytest.mark.parametrize("line,expected", [
    ("/approvals ", ["auto", "ask", "off", "expire"]),
    ("/approvals expire ", ["30m", "off"]),
    ("/memory reject ", ["all"]),
    ("/goal ", ["status", "pause", "resume", "stop"]),
    ("/goal fix the st", []),                                   # the owner's own words
    ("/loop 10m water the plants --", ["--times", "--until"]),
    ("/loop 10m water --times 3 --", ["--until"]),              # not the one already typed
    ("/worktree new kitchen --f", ["--from", "--fetch"]),
    ("/verify run ", ["bootstrap", "build", "test", "all"]),
    ("/verify on-stop ", ["failed", "on", "off"]),
    ("/pet roam ", ["on", "off"]),
    ("/reload-mcp ", ["confirm", "cancel"]),                    # an alias is its command
    ("/nerva voice al", ["always"]),
    ("/VOICE AL", ["always"]),
    ("/voice always", []),                                      # whole already
    ("/title ", []), ("/remind ", []),                          # only the owner knows
])
def test_the_arguments_are_the_ones_help_shows(hub, line, expected):
    assert values(hub, line) == expected


@pytest.mark.parametrize("line,expected", [
    ("/bundle mor", "morning"), ("/personality co", "concise"), ("/personality global no", "none"),
    ("/skin use ", None), ("/platform pause w", "web"), ("/blueprint morn", "morning_brief"),
    ("/kanban li", "list"), ("/project li", "list")])
def test_a_value_the_hub_holds_completes_too(hub, line, expected):
    found = items(hub, line)
    assert found if expected is None else expected in [item["value"] for item in found]


def test_a_name_takes_one_value_and_a_sentence_goes_on(hub):
    assert "--once" in values(hub, "/personality concise ") and "none" not in values(hub, "/personality concise ")
    assert values(hub, "/kanban list ") == []
    # A word of the usage is that word, not a preset with its name: --once is refused after these two.
    assert values(hub, "/personality global ")[0] == "none" and "--once" not in values(hub, "/personality global ")
    assert values(hub, "/personality default ") == []


@pytest.mark.parametrize("line,first", [
    ("/sesion", "/sessions"), ("/quota", "/usage"), ("/stand", "/standup"), ("/tidy", "/tidy-desk"),
    ("/morn", "/bundle morning"), ("/est", "/pause")])
def test_a_name_is_found_as_the_chat_would_suggest_it(hub, line, first):
    assert values(hub, line)[0] == first


def test_a_guest_completes_only_what_they_may_run(hub):
    assert values(hub, "/", GUEST) == ["/help", "/whoami"]
    for line in ("/approvals ", "/approv", "/bundle ", "/tidy", "/kanban ", "/voice "):
        assert values(hub, line, GUEST) == [], line


@pytest.mark.parametrize("line", ["", "voice ", " /voice ", "hello /voi", "/voice \nal", "/xyzzy ", "/goal " + "a " * 300,
                                  "/voice " + "[" * 300, "/etc/pass"])
def test_anything_else_completes_to_nothing(hub, line):
    assert items(hub, line) == []


def test_the_list_is_short_and_says_what_each_is(hub):
    found = items(hub, "/")
    assert len(found) == 20
    [voice] = items(hub, "/voi")
    assert voice == {"value": "/voice", "description": "spoken replies in this chat: off, voice-for-voice, or always",
                     "kind": "command", "usage": "[off|voice|always]"}


def test_a_value_source_that_fails_leaves_the_words(hub):
    def broken(_orch):
        raise RuntimeError("private")

    added = hub.orch.commands.register(SlashCommand("shelve", "x", lambda _ctx: "", usage="top | <place>", fills={"place": broken}))
    try:
        assert values(hub, "/shelve ") == ["top"]
    finally:
        hub.orch.commands.unregister(added)


def test_a_hub_without_its_commands_says_so(hub, monkeypatch):
    monkeypatch.setattr(hub.orch, "commands", None)
    reply = hub.post("/api/commands/complete", json={"line": "/voi"}, headers=OWNER)
    assert (reply.status_code, reply.json()["reason"]) == (503, "commands_unavailable")


def test_the_owners_language_is_read_once_for_a_list(hub, monkeypatch):
    """It is a read of the settings file, and every key asks for a list."""
    from agents.core import appearance

    reads, read = [], appearance.read_appearance
    monkeypatch.setattr(appearance, "read_appearance", lambda: reads.append(1) or read())
    assert values(hub, "/sesion")[0] == "/sessions" and len(reads) == 1
    hub.post("/api/quickbar/resolve", json={"text": "/sesion"}, headers=OWNER)
    assert len(reads) == 2


def test_the_usage_of_memory_keeps_its_romanian_words():
    from agents.core.commands import _MEMORY_USAGE
    from agents.core.romanian_words import ANSWERS

    assert _MEMORY_USAGE in ANSWERS


def test_the_line_is_kept_out_of_the_log(hub, caplog):
    with caplog.at_level("DEBUG"):
        items(hub, "/goal ring-the-harbour-bell ")
    assert "harbour" not in caplog.text


class _Terminal:
    """``nerva chat -i`` at the prompt: its real Tab completer, over the booted hub."""

    base_url = "http://127.0.0.1:8080"

    def __init__(self, hub, tmp_path, who=OWNER):
        from agents.cli.nerva import Context
        from agents.cli.repl import Repl

        self.hub, self.who = hub, who
        ctx = Context(environ={"XDG_CONFIG_HOME": str(tmp_path)}, out=io.StringIO(), err=io.StringIO(),
                      inp=io.StringIO(), client_factory=lambda _env: self)
        self.repl = Repl(ctx, reader=lambda _prompt: None, history=False)
        self.repl._rl = self
        self.repl.load_catalog()
        self.repl.install_readline()

    def request(self, method, path, body=None, *, timeout=None):
        from agents.cli.client import HubError

        reply = self.hub.request(method, path, json=body, headers=self.who)
        if reply.status_code != 200:
            raise HubError(reply.status_code, "refused")
        return reply.json()

    def get(self, path):
        return self.request("GET", path)

    # what the terminal's line editor is asked and told
    def set_completer(self, completer):
        self.completer = completer

    def get_line_buffer(self):
        return self.line

    def get_begidx(self):
        return max(self.line.rfind(" "), 0) + (" " in self.line)

    def __getattr__(self, name):
        return lambda *args: None

    def tab(self, line):
        self.line, found = line, []
        while (word := self.completer(line[self.get_begidx():], len(found))) is not None:
            found.append(word)
        return found


def test_tab_in_the_terminal_completes_the_same_words(hub, tmp_path):
    terminal = _Terminal(hub, tmp_path)
    assert terminal.tab("/voi") == ["/voice"] and terminal.tab("/voice al") == ["always"]
    assert terminal.tab("/approvals expire ") == ["30m", "off"]
    assert terminal.tab("/tidy") == ["/tidy-desk"]                      # a skill: the start's list had none
    added = hub.orch.commands.register(SlashCommand("shelve", "put away", lambda _ctx: "", usage="top|bottom"))
    try:                                                                # learned after the terminal started
        assert terminal.tab("/shel") == ["/shelve"] and terminal.tab("/shelve t") == ["top"]
    finally:
        hub.orch.commands.unregister(added)
    assert terminal.tab("/queue d") == ["drop"] and terminal.tab("/switch n") == ["new"]     # this client's own
    assert terminal.tab("/model st") == ["status"]                      # the hub's words of a name both have
    assert terminal.tab("tell me about /voi") == [] == terminal.tab("a voice al")


def test_a_guests_terminal_offers_nothing_of_the_owners(hub, tmp_path):
    terminal = _Terminal(hub, tmp_path, GUEST)
    assert terminal.tab("/approvals ") == [] == terminal.tab("/tidy") and terminal.tab("/who") == ["/whoami"]


def test_the_terminal_keeps_its_own_list_when_the_hub_does_not_answer(hub, tmp_path):
    from agents.cli.client import HubUnavailable

    terminal, asked = _Terminal(hub, tmp_path), []

    def gone(method, path, body=None, *, timeout=None):
        asked.append(timeout)
        raise HubUnavailable("http://127.0.0.1:8080", "refused")

    terminal.request = gone
    assert terminal.tab("/voi") == ["/voice"] and terminal.tab("/voice al") == []
    assert asked == [1.0]                                               # once: Tab does not wait again and again


def test_every_usage_marks_what_is_filled_in(hub):
    """A bare word in a usage is offered as something to type. A new one is looked at here once: if
    the person has to put something of theirs in its place, it is written ``<word>``."""
    typed = {word for command in build_default_registry().commands()
             for word in _MARK.findall(command.usage) if re.fullmatch(r"[A-Za-z]{1,}", word)}
    assert not typed & {"id", "title", "words", "page", "N", "reason", "focus", "path", "text", "days", "task",
                        "prompt", "filter", "value", "field", "code", "instruction", "arguments", "interval", "message"}
    for command in build_default_registry().commands():
        assert command.usage.count("[") == command.usage.count("]"), command.name
        assert set(command.fills) <= {text for _kind, text in _every_fill(command.usage)}, command.name


def _every_fill(usage):
    return {("fill", part[1:].partition(">")[0].split("|")[0]) for part in _MARK.findall(usage) if part.startswith("<")}


def test_the_words_come_in_the_order_of_the_usage():
    assert arguments("[a|b <x>] [--c]", []) == [("word", "a"), ("word", "b"), ("word", "--c")]
    assert arguments("[a|b <x>] [--c]", ["b"]) == [("fill", "x")]
    assert arguments("[a|b <x>] [--c]", ["b", "1", "2"]) == [("word", "--c"), ("fill", "x")]
