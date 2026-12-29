"""H020: `nerva approvals test COMMAND` says how the checks read a command, what they answer and which
rule could cover it, without running it, asking anybody or keeping anything. The rules mined from
approvals, on a real hub: tests/test_h482_command_rules.py."""
from __future__ import annotations

import io
import json

import pytest

from agents.cli.client import HubError, HubUnavailable
from agents.cli.nerva import EXIT_OK, EXIT_USAGE, Context, main
from agents.core.environments.execution import _MAX_COMMAND_CHARS


class Hub:
    """The hub's list of rules, or what stands in the way of it."""

    def __init__(self, answer):
        self.answer, self.calls = answer, []

    def get(self, path):
        self.calls.append(("GET", path))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def ask(command, answer=None, *more):
    hub = Hub({"rules": [], "waiting": []} if answer is None else answer)
    out, err = io.StringIO(), io.StringIO()
    code = main(["approvals", "test", command, *more], context=Context(environ={}, client_factory=lambda _env: hub, out=out, err=err))
    assert all(verb == "GET" for verb, _path in hub.calls)
    return code, out.getvalue(), err.getvalue()


@pytest.mark.parametrize("command, reads_as", [
    ("git push origin main", ["git push origin main"]),
    ("/usr/bin/git  push origin main", ["git push origin main"]),
    ("g''it push origin main", ["git push origin main"]),
    ("ｇｉｔ push origin main", ["git push origin main"]),
    ("sudo -u root g\\it push", ["sudo -u root git push", "git push"]),
    ("sh -c 'cd app && cargo test'", ["sh -c 'cd app && cargo test'", "cd app", "cargo test"]),
    ("CI=1 cargo test", ["CI=1 cargo test", "cargo test"]),
    ("echo $(cat notes.txt)", ["echo '$(cat notes.txt)'", "cat notes.txt"]),
])
def test_every_spelling_shows_the_commands_it_comes_down_to(command, reads_as):
    code, out, _err = ask(command, None, "--json")
    assert code == EXIT_OK and json.loads(out)["normalized"] == reads_as
    lines = [line.strip() for line in ask(command)[1].splitlines()]
    assert all(f"reads as: {line}" in lines for line in reads_as)


@pytest.mark.parametrize("command", ["rm -rf /", "r''m -rf /", "/bin/rm -rf /", "sudo sh -c 'rm -rf /'"])
def test_what_no_approval_can_run_is_said_first_and_no_rule_is_offered(command):
    _code, out, _err = ask(command)
    assert "DENY" in out and "approvals allow" not in out and "no rule can cover it" in out


@pytest.mark.parametrize("command, line", [
    ("cargo test parser", "nerva approvals allow 'cargo test *'"),
    ("/usr/bin/cargo test parser", "nerva approvals allow 'cargo test *'"),
    ("cargo build", "nerva approvals allow 'cargo build'"),
    ("cargo test && ls", "no rule can cover it"),
    ("sudo make", "no rule can cover it"),
    ("git reset --hard", "no rule can cover it"),
    ("rm notes.txt", "no rule can cover it"),
])
def test_it_names_the_rule_to_ask_for_or_why_there_is_none(command, line):
    assert line in ask(command)[1]


def test_the_owners_own_deny_pattern_leaves_no_rule_to_ask_for(monkeypatch):
    monkeypatch.setenv("JARVIS_SMART_APPROVAL_DENY", "cargo test *")
    assert "no rule can cover it" in ask("cargo test parser")[1]


@pytest.mark.parametrize("failure, said", [(HubUnavailable("http://127.0.0.1:9", "refused"), "the hub is not reachable"),
                                           (HubError(403, "admin only"), "HTTP 403")])
def test_without_the_hubs_rules_it_still_answers_and_says_what_is_missing(failure, said):
    code, out, _err = ask("cargo test parser", failure)
    assert code == EXIT_OK and "QUEUE" in out and said in out and "rules in force were not read" in out
    assert json.loads(ask("cargo test parser", failure, "--json")[1])["rules"] is None


def test_a_paused_rule_and_text_that_could_repaint_the_terminal_are_shown_plainly():
    rule = {"id": "a" * 32, "pattern": "cargo test *", "target": "local-host", "agent": "jarvis",
            "folder": "/srv/\x1b[2Jwork", "paused": "the mode is not auto"}
    broken = {"id": "b" * 32, "pattern": "cargo *; rm x", "target": "local-host", "agent": "jarvis", "folder": ""}
    _code, out, _err = ask("cargo test 'a\x1b[31m'", {"rules": [rule, broken], "waiting": []})
    assert "\x1b" not in out
    _code, out, _err = ask("cargo test a", {"rules": [rule, broken], "waiting": []})
    assert "rule aaaaaaaa: cargo test *" in out and "not used now, so it asks: the mode is not auto" in out
    assert "bbbbbbbb" not in out and "\x1b" not in out


def test_an_empty_an_endless_and_a_nested_command_are_answered():
    assert "empty_command" in ask("   ")[1]
    assert "command_too_long" in ask("x " * _MAX_COMMAND_CHARS)[1]
    many = "; ".join(f"echo {n}" for n in range(60))
    _code, out, _err = ask(many)
    assert out.count("reads as:") <= 13 and "and 48 more" in out
    assert ask("$(" * 200 + "ls" + ")" * 200)[0] == EXIT_OK
    assert ask("cargo", None, "--unknown")[0] == EXIT_USAGE


def test_kernel_explain_shows_the_same_reading():
    out = io.StringIO()
    main(["kernel", "explain", "terminal.exec", "--command", "g''it push"], context=Context(
        environ={}, client_factory=lambda _env: Hub({}), out=out, err=out))
    assert "reads as: git push" in out.getvalue()
