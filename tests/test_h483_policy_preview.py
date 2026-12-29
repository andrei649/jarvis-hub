"""H483: ask what the policy WOULD do to a shell command, without running it.

``nerva kernel explain`` replays the real gates for an action kind. For the governed
shell kind (``terminal.exec``) it never looked at the command: ``rm -rf /`` and
``sudo -u root rm -rf /`` previewed "QUEUE — waits in the approval inbox", exactly like
``ls``, while the runner refuses them at the hardline floor before any approval is
consulted. The preview now screens the command with the same calls the enforcement
path makes, so every spelling the floor reads through (a path, a wrapper and its
options, an assignment, a ``sh -c`` payload, intra-word quoting, an argv) previews the
refusal the plain command gets, an ordinary command previews the same verdict in every
spelling, and nothing is spawned.

Each expectation below is checked against the enforcement path itself, not against a
copy of its rules: ``GovernedTargetRunner.run`` for a command line (every backend) and
``LocalHostTransport.run`` at its spawn seam for an argv.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from agents.cli.nerva import EXIT_OK, EXIT_USAGE, Context, explain_action, main  # noqa: E402
from agents.core import settings_db  # noqa: E402
from agents.core.environments import (  # noqa: E402
    GovernedTargetRunner,
    TargetAuditChain,
    TargetRegistry,
    default_targets,
)
from agents.core.environments.local_transport import LocalHostTransport  # noqa: E402
from agents.core.environments.terminal_contract import hardline_match  # noqa: E402

# Every spelling of one catastrophe the floor reads through, with the rule it refuses under.
_CATASTROPHES = {
    "recursive_root_removal": [
        "rm -rf /", "/bin/rm -rf /", "sudo -u root rm -rf /", "sudo -E rm -rf /",
        "FOO=1 rm -rf /", "nice -n 10 rm -rf /", "sh -c 'rm -rf /'", 'r"m" -rf /',
        'rm -rf "/"', "rm --recursive --force /", "echo ok; rm -rf /",
        # a shell behind a group opener, `!` or a wrapper written with its path
        "{ sh -c 'rm -rf /'; }", "! sh -c 'rm -rf /'", "/usr/bin/sudo -u root sh -c 'rm -rf /'",
    ],
    "mkfs": [
        "mkfs.ext4 /dev/sda", "/sbin/mkfs.ext4 /dev/sda", "sudo -E mkfs.ext4 /dev/sda",
        "bash -lc 'mkfs.ext4 /dev/sda'", 'm"k"fs.ext4 /dev/sda',
        "( sudo sh -c 'mkfs.ext4 /dev/sda' )",
    ],
    "power_cycle": [
        "shutdown -h now", "doas -u root shutdown -h now", "nice -n 10 shutdown -h now",
        "sh -c 'shutdown -h now'",
    ],
}
_SPELLINGS = [(command, rule) for rule, commands in _CATASTROPHES.items() for command in commands]

_ARGV_SPELLINGS = [
    (["rm", "-rf", "/"], "recursive_root_removal"),
    (["/bin/rm", "-rf", "/"], "recursive_root_removal"),
    (["sudo", "-u", "root", "rm", "-rf", "/"], "recursive_root_removal"),
    (["sh", "-c", "rm -rf /"], "recursive_root_removal"),
    (["mkfs.ext4", "/dev/sda"], "mkfs"),
    (["doas", "-u", "root", "shutdown", "-h", "now"], "power_cycle"),
]

# One ordinary command in the same spellings: none of them may preview a refusal.
_ORDINARY = [
    "ls -la", "/bin/ls -la", "sudo -u root ls -la", "FOO=1 ls -la", "nice -n 10 ls -la",
    "sh -c 'ls -la'", "l's' -la",
]

# A catastrophe named as data is not run, and the floor does not refuse it.
_MENTIONS = ['echo "rm -rf /"', "grep -r mkfs .", "git log --grep=shutdown"]


@pytest.fixture
def preview_root(tmp_path, monkeypatch):
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    monkeypatch.setattr(settings_db, "_wal_set", False)
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "data"))
    monkeypatch.delenv("JARVIS_TERMINAL_LOCAL_HOST", raising=False)
    from agents.core import estop

    monkeypatch.setattr(estop, "get_state", lambda: None)
    return tmp_path


@pytest.fixture
def no_spawn(monkeypatch):
    """Any attempt to start a process while the preview runs fails the test."""
    attempts: list[str] = []

    def refuse(name):
        def _refused(*args, **kwargs):
            attempts.append(name)
            raise AssertionError(f"the preview tried to start a process via {name}")
        return _refused

    monkeypatch.setattr(subprocess, "Popen", refuse("subprocess.Popen"))
    monkeypatch.setattr(os, "system", refuse("os.system"))
    monkeypatch.setattr(asyncio, "create_subprocess_exec", refuse("create_subprocess_exec"))
    monkeypatch.setattr(asyncio, "create_subprocess_shell", refuse("create_subprocess_shell"))
    if hasattr(os, "posix_spawn"):
        monkeypatch.setattr(os, "posix_spawn", refuse("os.posix_spawn"))
    return attempts


class _NoSandbox:
    """A docker sandbox stand-in that must never be asked to run anything."""

    def __init__(self):
        self.commands: list[str] = []

    def active_backend(self):
        return "docker"

    async def execute_shell(self, command):
        self.commands.append(command)
        raise AssertionError("the runner reached the sandbox")


async def _runner_floor(command) -> str | None:
    """What the runner itself does: its floor refusal, or None once a command is past it.

    ``local-host`` is disabled here, so a command the floor lets through is refused by
    target policy instead; that decision is the first audit entry, which a floor
    refusal never writes ("there is nothing to decide").
    """
    sandbox = _NoSandbox()
    registry = TargetRegistry(default_targets(), audit=TargetAuditChain())
    result = await GovernedTargetRunner(registry, sandbox).run(
        target="local-host", agent="jarvis", command=command)
    assert result["ok"] is False and sandbox.commands == []
    return None if registry.audit.entries else result["reason"]


async def _transport_floor(argv, tmp_path) -> str:
    """The local transport's own refusal of an argv, made before its spawn seam."""
    spawned: list = []

    async def spawn(*args, **kwargs):
        spawned.append(args)
        raise AssertionError("the transport reached its spawn seam")

    result = await LocalHostTransport([tmp_path], spawn=spawn).run(argv, cwd=tmp_path)
    assert result["ok"] is False and spawned == []
    return result["reason"]


def _floor_row(preview):
    rows = [step for step in preview["path"] if step["gate"] == "terminal floor"]
    assert len(rows) == 1, preview["path"]
    return rows[0]["result"]


# ── the stated check: one decision for every spelling ─────────────────────────


@pytest.mark.parametrize(("command", "rule"), _SPELLINGS)
async def test_every_spelling_of_a_catastrophe_previews_the_refusal_the_runner_makes(
        command, rule, preview_root, no_spawn):
    preview = explain_action("terminal.exec", payload={"command": command})
    assert preview["floor_refusal"] == f"hardline_denied:{rule}"
    assert preview["verdict"].startswith("DENY") and rule in preview["verdict"]
    assert _floor_row(preview) == f"refused: hardline_denied:{rule}"
    assert no_spawn == []
    # The enforcement path refuses the same spelling under the same rule, before policy.
    assert await _runner_floor(command) == f"hardline_denied:{rule}"


@pytest.mark.parametrize(("argv", "rule"), _ARGV_SPELLINGS)
async def test_an_argv_previews_the_refusal_the_transport_makes_at_its_spawn_seam(
        argv, rule, tmp_path, preview_root, no_spawn):
    preview = explain_action("terminal.exec", payload={"argv": argv})
    assert preview["floor_refusal"] == f"hardline_denied:{rule}"
    assert preview["verdict"].startswith("DENY")
    assert no_spawn == []
    assert await _transport_floor(argv, tmp_path) == f"hardline_denied:{rule}"


def test_all_spellings_of_one_catastrophe_share_one_decision(preview_root, no_spawn):
    for rule, commands in _CATASTROPHES.items():
        verdicts = {explain_action("terminal.exec", payload={"command": c})["verdict"]
                    for c in commands}
        assert len(verdicts) == 1, (rule, verdicts)
    assert no_spawn == []


async def test_an_ordinary_command_previews_one_verdict_in_every_spelling(preview_root, no_spawn):
    plain = explain_action("terminal.exec", payload={"command": "ls -la"})
    assert plain["floor_refusal"] is None and plain["verdict"].startswith("QUEUE")
    for command in _ORDINARY + _MENTIONS:
        preview = explain_action("terminal.exec", payload={"command": command})
        assert preview["floor_refusal"] is None, command
        assert preview["verdict"] == plain["verdict"], command
        assert _floor_row(preview) == "clear"
        assert await _runner_floor(command) is None, command
    assert no_spawn == []


async def test_a_spelling_the_floor_does_not_read_previews_no_refusal(preview_root, no_spawn):
    """The preview never claims a refusal the floor does not make: these are the floor's
    disclosed gaps (code for another language, text another program transforms, a name only
    a run can tell), and the runner lets them through to approval too. The risk line says
    what could not be read."""
    for command in ("python -c 'import os; os.system(\"mkfs.ext4 /dev/sda\")'",
                    "echo '/ fr- mr' | rev | sh", "$TOOL /dev/sda"):
        assert hardline_match(command) is None
        preview = explain_action("terminal.exec", payload={"command": command})
        assert preview["floor_refusal"] is None and preview["verdict"].startswith("QUEUE")
        assert preview["command_risk"]["level"] in ("caution", "high")
        assert await _runner_floor(command) is None
    assert no_spawn == []


# ── every spelling, as the runner takes it and as a chat asks for it ──────────

_KINDS = ("terminal.exec", "toolrpc.terminal_run")
#: The same command in the ways a shell reads as one: bare, quoted, escaped, built from a
#: literal, in full-width letters, behind wrappers with options, inside another shell.
_AS_SPELLED = ("{0} {1}", "'{0}' {1}", '"{0}" {1}', "\\{0} {1}", "$(printf {0}) {1}", "`echo {0}` {1}",
               "timeout -k 1 5 {0} {1}", "setsid {0} {1}", "p={0}; $p {1}", "2>/dev/null {0} {1}",
               "sh -c '{0} {1}'", "sh -c \"sh -c '{0} {1}'\"")
_COMMANDS = [("mkfs.ext4", "/dev/sda", "ｍｋｆｓ.ext4"), ("rm", "-rf /", "ｒｍ"), ("reboot", "now", "ｒｅｂｏｏｔ"),
             ("rm", "-rf ~/projects", "ｒｍ"), ("ls", "-la", "ｌｓ")]


@pytest.mark.parametrize("kind", _KINDS)
@pytest.mark.parametrize(("program", "words", "wide"), _COMMANDS)
async def test_every_normalized_spelling_previews_the_plain_commands_decision(
        kind, program, words, wide, preview_root, no_spawn):
    seen = {}
    for command in [f"{program} {words}", f"{wide} {words}",
                    *(form.format(program, words) for form in _AS_SPELLED)]:
        code, out, err = _run(["kernel", "explain", kind, "--command", command, "--json"])
        assert code == EXIT_OK, err
        shown = json.loads(out)
        seen[command] = (shown["verdict"], shown["floor_refusal"], shown["command_risk"]["level"],
                         shown["command_risk"]["findings"][:1], shown["command_risk"]["reversible"])
        assert await _runner_floor(command) == shown["floor_refusal"], command
    assert len(set(map(str, seen.values()))) == 1, seen
    assert no_spawn == []


def test_the_preview_says_what_the_approval_card_would_say(preview_root, no_spawn):
    from agents.core.autonomy.dry_run import preview_task

    command = "nice -n 5 rm -rf ~/projects"
    card = preview_task({"kind": "toolrpc.terminal_run", "payload": {"args": {"command": command}}})
    for kind in _KINDS:
        code, out, _err = _run(["kernel", "explain", kind, "--command", command])
        assert code == EXIT_OK
        assert "command risk   " + card["command_risk"]["summary"] in out
        assert "recursive delete. Cannot be undone." in out and "→ QUEUE" in out
        assert command in out                       # and the exact command it is about
    assert no_spawn == []


def test_a_chat_request_is_previewed_from_its_own_payload(preview_root, no_spawn):
    payload = json.dumps({"tool": "terminal_run", "args": {"command": "'mkfs.ext4' /dev/sda", "target": "x"}})
    code, out, _err = _run(["kernel", "explain", "toolrpc.terminal_run", "--payload", payload, "--json"])
    assert code == EXIT_OK and json.loads(out)["floor_refusal"] == "hardline_denied:mkfs"
    for broken in ('{"args": null}', '{"args": ["rm -rf /"]}'):
        code, out, _err = _run(["kernel", "explain", "toolrpc.terminal_run", "--payload", broken, "--json"])
        shown = json.loads(out)
        assert code == EXIT_OK and shown["floor_refusal"] is None and shown["command_risk"] is None
        assert "not screened" in _floor_row(shown)
    code, _out, err = _run(["kernel", "explain", "toolrpc.terminal_run", "--command", "ls", "--payload", payload])
    assert code == EXIT_USAGE and "--command" in err
    assert no_spawn == []


# ── malformed input is refused the way the enforcement path refuses it ────────


@pytest.mark.parametrize("command", ["", "   ", None, 42, "echo " + "a" * 4000])
async def test_a_command_the_runner_cannot_take_previews_its_refusal(command, preview_root, no_spawn):
    preview = explain_action("terminal.exec", payload={"command": command})
    reason = await _runner_floor(command)
    assert reason in {"empty_command", "command_too_long"}
    assert preview["floor_refusal"] == reason and preview["verdict"].startswith("DENY")


@pytest.mark.parametrize("argv", [[], "rm -rf /", ["rm", ""], ["ls", "a\x00b"], ["x"] * 65, [1, 2]])
async def test_an_argv_the_transport_cannot_take_previews_its_refusal(argv, tmp_path, preview_root, no_spawn):
    preview = explain_action("terminal.exec", payload={"argv": argv})
    assert await _transport_floor(argv, tmp_path) == "invalid_argv"
    assert preview["floor_refusal"] == "invalid_argv" and preview["verdict"].startswith("DENY")


def test_without_a_command_nothing_is_screened_and_nothing_else_changes(preview_root):
    preview = explain_action("terminal.exec")
    assert preview["floor_refusal"] is None and preview["verdict"].startswith("QUEUE")
    assert _floor_row(preview) == "not screened: no command or argv in the payload"
    assert [step["gate"] for step in preview["path"]][0] == "terminal floor"
    # Other kinds keep their exact gate list and carry no floor field.
    money = explain_action("payment", payload={"amount": 5, "command": "rm -rf /"})
    assert "floor_refusal" not in money and money["verdict"].startswith("QUEUE")
    assert [step["gate"] for step in money["path"]] == [
        "kill-switch", "mediation", "risk tier", "irreversible", "autonomy mode", "approval",
    ]


def test_a_floor_refusal_is_reported_ahead_of_an_engaged_kill_switch(preview_root, monkeypatch):
    """Both answers are DENY; the floor's is the one that outlasts the other. No approval,
    and no release of the e-stop, runs a command the floor refuses, while an engaged e-stop
    only pauses dispatch until it is released. (The runner itself never reads the e-stop:
    dispatch stops before the runner is reached.) A command the floor lets through still
    previews the e-stop."""
    from agents.core import estop

    monkeypatch.setattr(estop, "get_state", lambda: {"reason": "drill", "engaged_at": "t0"})
    refused = explain_action("terminal.exec", payload={"command": "sudo -u root rm -rf /"})
    assert refused["floor_refusal"] == "hardline_denied:recursive_root_removal"
    assert "hardline" in refused["verdict"] and "emergency stop" not in refused["verdict"]
    ordinary = explain_action("terminal.exec", payload={"command": "ls -la"})
    assert ordinary["verdict"].startswith("DENY") and "emergency stop" in ordinary["verdict"]


# ── the command line ──────────────────────────────────────────────────────────


def _run(argv):
    out, err = io.StringIO(), io.StringIO()
    ctx = Context(environ={}, out=out, err=err, inp=io.StringIO(""),
                  client_factory=lambda env: pytest.fail("kernel explain is offline"))
    code = main(argv, context=ctx)
    return code, out.getvalue(), err.getvalue()


def test_the_cli_previews_a_command_given_as_text_or_in_the_payload(preview_root, no_spawn):
    code, out, err = _run(["kernel", "explain", "terminal.exec", "--command", "sudo -u root rm -rf /"])
    assert code == EXIT_OK, err
    assert "terminal floor refused: hardline_denied:recursive_root_removal" in out
    assert "→ DENY" in out and "no approval can run it" in out

    payload = json.dumps({"command": "sh -c 'rm -rf /'"})
    code, out, err = _run(["kernel", "explain", "terminal.exec", "--payload", payload, "--json"])
    assert code == EXIT_OK, err
    result = json.loads(out)
    assert result["floor_refusal"] == "hardline_denied:recursive_root_removal"
    assert result["verdict"].startswith("DENY")

    code, out, err = _run(["kernel", "explain", "terminal.exec", "--command", "ls -la"])
    assert code == EXIT_OK and "terminal floor clear" in out and "→ QUEUE" in out
    assert no_spawn == []


def test_the_cli_puts_no_control_character_of_a_previewed_command_on_the_terminal(preview_root):
    command = "echo hi\x1b[2J\x1b[1A\rrm -rf /"
    code, out, err = _run(["kernel", "explain", "terminal.exec", "--command", command])
    assert code == EXIT_OK, err
    assert "\x1b" not in out and "\r" not in out and "effects:" in out
    code, out, err = _run(["kernel", "explain", "terminal.exec", "--command", command, "--json"])
    assert code == EXIT_OK and "\x1b" not in out
    assert {"field": "command", "value": command} in json.loads(out)["effects"]


def test_the_cli_prints_a_long_previewed_command_whole(preview_root):
    """Control characters are stripped from the effects line, but nothing is cut: the
    tail of a long proposed command is where it would hide what it does, and the line
    used to stop at 199 characters for every kind."""
    command = ("tar czf backup.tgz " + " ".join(f"notes/dir{i}" for i in range(24))
               + "; rm -rf ~/projects")
    assert len(command) > 200 and hardline_match(command) is None
    code, out, err = _run(["kernel", "explain", "terminal.exec", "--command", command])
    assert code == EXIT_OK, err
    assert f"command={command}\n" in out and "…" not in out

    concealed = command.replace("; rm", "\x1b[8m; rm")   # hidden text, on a terminal that obeys
    code, out, err = _run(["kernel", "explain", "terminal.exec", "--command", concealed])
    assert code == EXIT_OK, err
    assert "\x1b" not in out
    assert "command=" + concealed.replace("\x1b", " ") + "\n" in out

    body = "x" * 250 + " and the end of it"
    code, out, err = _run(["kernel", "explain", "payment", "--payload",
                           json.dumps({"amount": 5, "body": body})])
    assert code == EXIT_OK, err
    assert f"amount=5, body={body}\n" in out


def test_the_cli_refuses_two_different_commands_at_once(preview_root):
    payload = json.dumps({"command": "ls"})
    code, _out, err = _run(["kernel", "explain", "terminal.exec", "--command", "rm -rf /",
                            "--payload", payload])
    assert code == EXIT_USAGE and "--command" in err
