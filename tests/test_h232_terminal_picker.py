"""H232: ``nerva chat -i`` chooses a conversation, a model and a skill from a list, with the keyboard.

The whole of it runs in a real terminal (a pseudo-terminal, a real ``Repl`` with its own line editor and
with readline, a stand-in hub); the list itself is driven with keys on every platform.
"""

from __future__ import annotations

import contextlib
import io
import os
import re
import sys
import textwrap
import time
from pathlib import Path

import pytest

from agents.cli import picker
from agents.cli import repl as R
from tests.platform_marks import pseudo_terminal_posix
from tests.test_h224_terminal_interaction import FakeHub, _repl

CHOOSE = picker.choose
ROWS = [picker.Row(f"s{n}", f"Chat {n}", f"about {n}", n == 2) for n in range(1, 31)]
SESSIONS = {"sessions": [{"session_id": "aaa", "title": "Kettle"}, {"session_id": "bbb", "title": "Trip"}]}
MODELS = {"local": [{"provider": "lm-studio", "model": "small"}, {"provider": "ollama", "model": "qwen:7b"}],
          "cloud": [{"provider": "anthropic", "name": "Anthropic", "problem": "", "models": [{"model": "claude-x"}]},
                    {"provider": "gemini", "name": "Gemini", "problem": "cloud use is off", "models": [{"model": "g"}]}],
          "committees": [{"provider": "moa", "model": "panel", "problem": ""}, {"provider": "moa", "model": "x y"}]}
SKILLS = {"commands": [{"command": "/recap"}], "shortcuts": [
    {"kind": "skill", "command": "/tidy-desk"}, {"kind": "skill", "command": "/weather"},
    {"kind": "quick", "command": "/standup"}, {"kind": "skill", "command": "/\x1b[31mbad"}]}


def pressing(*keys):
    @contextlib.contextmanager
    def reader(_inp):
        yield iter(keys)

    return reader


def chosen(*keys, rows=ROWS):
    out = io.StringIO()
    value = picker.choose(rows, "Go on in", inp=None, out=out, keys=pressing(*keys))
    return value, out.getvalue()


@pytest.mark.parametrize("keys,value", [
    (["enter"], "s2"),                                          # it starts on the current one
    (["down", "enter"], "s3"), (["up", "up", "enter"], "s30"),  # and goes round
    (["page down", "enter"], "s12"), (["end", "enter"], "s30"), (["home", "enter"], "s1"),
    ([*"chat 7", "enter"], "s7"), ([*"about 1", "down", "enter"], "s10"),
    ([*"zzz", "enter", "erase", "erase", "erase", "enter"], "s1"),   # Enter on an empty list does nothing
    ([*"9", "clear", "enter"], "s1"), (["cancel"], None), ([*"7", "", "cancel"], None)])
def test_the_keys_choose(keys, value):
    assert chosen(*keys)[0] == value


def test_the_list_scrolls_marks_the_choice_and_is_wiped():
    _value, out = chosen("end", "cancel")
    last = out.split("\x1b[J")[-2]
    assert "\x1b[7m>  Chat 30  about 30\x1b[0m" in last and "Chat 20" not in last and "30 of 30" in last
    assert out.endswith("\r\x1b[J")
    assert "nothing matches" in chosen(*"zzz", "cancel")[1]


def test_a_long_label_stays_on_its_line(monkeypatch):
    monkeypatch.setattr(picker.shutil, "get_terminal_size", lambda: os.terminal_size((40, 24)))
    _value, out = chosen("cancel", rows=[picker.Row("a", "名" * 80, "about")])
    assert all(R.display_width(line) < 40 for line in re.sub(r"\x1b\[[0-9;]*[A-Za-z]|\r(?!\n)", "", out).split("\r\n"))


@pytest.mark.parametrize("term,tty,able", [("xterm", True, True), ("dumb", True, False), ("", True, False), ("xterm", False, False)])
def test_a_terminal_that_cannot_draw_gets_the_numbered_list(term, tty, able, monkeypatch):
    class Side(io.StringIO):
        def isatty(self):
            return tty

        def fileno(self):
            return 0

    monkeypatch.setattr(picker, "_windows_terminal", lambda _out: term == "xterm")
    assert picker.usable(Side(), Side(), {"TERM": term}) is able


def test_without_a_terminal_the_three_print_what_there_is(tmp_path, monkeypatch):
    hub = FakeHub({("GET", "/sessions"): SESSIONS, ("GET", "/api/commands"): SKILLS,
                   ("GET", "/api/models/local"): {"models": [{"id": "small", "provider": "lm-studio"}]}})
    repl, hub, _out, err = _repl(tmp_path, monkeypatch, hub)
    for line in ("/switch", "/model", "/skills"):
        repl.local(line)
    assert "1. aaa  Kettle" in err.getvalue() and "1. small  (lm-studio)" in err.getvalue()
    assert "  /tidy-desk\n  /weather\n" in err.getvalue() and "bad" not in err.getvalue()
    assert ("GET", "/api/chat/models", None) not in hub.calls


@pytest.fixture
def asked(tmp_path, monkeypatch):
    """A repl whose lists are answered with the given keys."""
    def make(hub, *keys):
        repl, hub, out, err = _repl(tmp_path, monkeypatch, hub)
        monkeypatch.setattr(picker, "usable", lambda *_a: True)
        monkeypatch.setattr(picker, "choose", lambda rows, title, *, inp, out: CHOOSE(rows, title, inp=inp, out=out, keys=pressing(*keys)))
        return repl, hub, out, err

    return make


def test_the_models_are_the_ones_a_conversation_may_use(asked):
    repl, _hub, _out, err = asked(FakeHub({("GET", "/api/chat/models"): MODELS}), "cancel")
    repl.local("/model")
    shown = err.getvalue()
    assert "small  lm-studio" in shown and "qwen:7b  ollama" in shown and "panel  several models together" in shown
    assert "claude-x  Anthropic, the message leaves this machine" in shown
    assert "  g" not in shown and "x y" not in shown            # one that cannot answer, one that cannot be typed
    assert not repl.queue


def test_an_older_hub_or_a_guest_gets_the_local_models(asked):
    from agents.cli.client import HubError

    repl, _hub, _out, err = asked(FakeHub({("GET", "/api/chat/models"): HubError(404, "no"),
                                           ("GET", "/api/models/local"): {"models": [{"id": "small", "provider": "ollama"}]}}))
    repl.local("/model")
    assert "1. small  (ollama)" in err.getvalue()


def test_what_a_reply_prints_waits_for_the_list_to_close(asked, monkeypatch):
    repl, _hub, out, err = asked(FakeHub({("GET", "/sessions"): SESSIONS}))

    @contextlib.contextmanager
    def busy(_inp):
        def keys():
            repl.answer("a line of the reply")
            repl.say("a tool ran")
            assert "a line" not in out.getvalue() and "a tool" not in err.getvalue()
            yield "cancel"
        yield keys()

    monkeypatch.setattr(picker, "choose", lambda rows, title, *, inp, out: CHOOSE(rows, title, inp=inp, out=out, keys=busy))
    repl.local("/switch")
    assert out.getvalue() == "a line of the reply\n" and err.getvalue().endswith("\r\x1b[Ja tool ran\n")


_CHILD = textwrap.dedent("""
    import json, sys
    sys.path.insert(0, {root!r})
    from agents.cli import repl as R
    from agents.cli.nerva import Context
    from tests.test_h232_terminal_picker import MODELS, SESSIONS, SKILLS

    class Hub:
        base_url = "http://127.0.0.1:8080"
        def get(self, path):
            return ({{"/sessions": SESSIONS, "/api/chat/models": MODELS, "/api/commands": SKILLS}}.get(path.split("?")[0])
                    or {{"questions": []}})
        def post(self, path, body=None, *, timeout=None):
            if path == "/chat":
                print("SENT", body.get("session_id"), json.dumps(body["message"]), flush=True)
                return {{"reply": "ok"}}
            return {{}}

    ctx = Context(environ={{"XDG_CONFIG_HOME": {home!r}, "TERM": "xterm"}}, out=sys.stdout, err=sys.stdout, inp=sys.stdin,
                  client_factory=lambda env: Hub())
    editor = {{"readline_module": R.load_readline()}} if sys.argv[1] == "readline" else {{"terminal": R.load_terminal(ctx)}}
    chat = R.Repl(ctx, history=False, **editor)
    assert chat.editor() in (sys.argv[1], "libedit")
    print("EXITED", chat.run(), flush=True)
""")


@pseudo_terminal_posix
@pytest.mark.parametrize("editor", ["own", "readline"])
def test_a_conversation_a_model_and_a_skill_are_chosen_in_a_real_terminal(tmp_path, editor):
    import pty
    import select
    import termios

    if editor == "readline" and R.load_readline() is None:
        pytest.skip("readline is not available")
    script = tmp_path / "child.py"
    script.write_text(_CHILD.format(root=str(Path(__file__).resolve().parents[1]), home=str(tmp_path)), encoding="utf-8")
    env = {**os.environ, "JARVIS_HOME": str(tmp_path / "home"), "TERM": "xterm", "INPUTRC": "/dev/null"}
    pid, fd = pty.fork()
    if pid == 0:  # pragma: no cover — the child
        os.execve(sys.executable, [sys.executable, str(script), editor], env)
    seen = ""

    def until(text, again=b""):
        nonlocal seen
        since, deadline = len(seen), time.monotonic() + 30
        while text not in seen[since:]:
            assert time.monotonic() < deadline, f"no {text!r} in {seen[since:]!r}"
            if select.select([fd], [], [], 0.2)[0]:
                with contextlib.suppress(OSError):
                    seen += os.read(fd, 4096).decode("utf-8", "replace")
            elif again:
                os.write(fd, again)

    def press(keys, text):
        os.write(fd, keys)
        until(text)

    try:
        until("/keys for the rest")
        press(b"/switch\r", "1 of 2")
        assert not termios.tcgetattr(fd)[3] & termios.ECHO
        press(b"\x1b[B", "2 of 2")
        press(b"\r", "now in bbb")
        press(b"hello\r", 'SENT bbb "hello"')
        press(b"/model\r", "1 of 4")
        press(b"qwen", "1 of 1")
        press(b"\r", 'SENT bbb "/model ollama:qwen:7b"')
        press(b"/skills\r", "1 of 2")
        press(b"\x1bOB\r", "/weather ")
        press(b"tomorrow\r", 'SENT bbb "/weather tomorrow"')
        press(b"/switch\r", "2 of 2")                            # on the one that is open
        press(b"\x1b", "\x1b[J")
        press(b"still here\r", 'SENT bbb "still here"')
        press(b"/switch\r", "2 of 2")
        os.write(fd, b"\x03")                                    # leaves the list, not the chat
        press(b"and here\r", 'SENT bbb "and here"')
        until("EXITED 0", again=b"\x04")                         # one typed before the prompt is back is lost
        assert termios.tcgetattr(fd)[3] & termios.ISIG
    finally:
        os.close(fd)
        with contextlib.suppress(ChildProcessError):
            os.waitpid(pid, 0)
