"""H224 — every key and mouse action of ``nerva chat -i`` works and none of them loses what was typed.

Three layers of proof. The editor reads the bytes a terminal sends and draws on a small terminal
that is looked at (``screen_of_a_terminal``); the same chat object the program runs is driven key by
key against a hub that answers; and the program itself runs in a real terminal on a real hub.
"""
from __future__ import annotations

import base64
import collections
import io
import json
import os
import random
import re
import sys
import threading
import time
import wave
from pathlib import Path

import pytest

from agents.cli import line_editor as L
from agents.cli import repl as R
from agents.cli import talk
from agents.cli.client import HubError
from agents.cli.nerva import Context
from tests.platform_marks import pseudo_terminal_posix
from tests.screen_of_a_terminal import Screen
from tests.terminal_chat_rig import OWNER, Chat, Model, served, until
from tests.test_h224_terminal_interaction import FakeHub

HOLD = Model.HOLD
PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 64


PAUSE = object()                                                          # nothing is typed for a moment


class Terminal:
    """A terminal under test: *keys* come piece by piece, what is written goes on a screen."""

    def __init__(self, *keys, columns=60, lines=16, answers=True):
        self.keys, self.screen = collections.deque(keys), Screen(columns, lines, answers=answers)
        self.woken, self.open = threading.Event(), False
        self.more = threading.Event()

    def enter(self, mouse=False):
        self.open = True

    def leave(self):
        self.open = False

    def write(self, text):
        self.screen.write(text)

    def size(self):
        return self.screen.columns, self.screen.lines

    def wake(self):
        self.woken.set()
        self.more.set()

    def type(self, *keys):
        self.keys.extend(keys)
        self.more.set()

    waits = False

    def read(self, timeout):
        assert self.open, "a key was read while the terminal had its own settings"
        while True:
            self.more.clear()
            if self.screen.typed:
                return self.screen.typed.pop(0)
            if self.woken.is_set():
                self.woken.clear()
                return None
            if self.keys:
                key = self.keys.popleft()
                if key is PAUSE:
                    if timeout is None:
                        continue
                    # Longer than asked: on Windows the editor's clock moves in 16 ms steps, and a
                    # pause that is a little short would hand it the next key as part of what waits.
                    time.sleep(timeout + 0.05)
                    return None
                if callable(key):
                    key()
                    continue
                return key
            if timeout is not None:
                time.sleep(timeout)
                return None
            if not self.waits:
                return b""                                                # the terminal is gone
            assert self.more.wait(10), "nobody typed"


def editor(*keys, history=(), columns=60, lines=16, answers=True, mouse=False, **more):
    made = L.LineEditor(Terminal(*keys, columns=columns, lines=lines, answers=answers), threading.RLock(), **more)
    made.history, made.mouse = list(history), mouse
    return made


def line_of(*keys, **more):
    """What Enter sends after *keys*."""
    return editor(*keys, b"\r", **more).read("> ")


def pieces(data):
    """*data* whole, and one byte at a time."""
    return [(data,), tuple(data[at:at + 1] for at in range(len(data)))]


UP, DOWN, LEFT, RIGHT, HOME, END = b"\x1b[A", b"\x1b[B", b"\x1b[D", b"\x1b[C", b"\x1b[H", b"\x1b[F"


@pytest.mark.parametrize(("keys", "sent"), [
    (b"plain", "plain"),
    ("șină 漢字 🎉".encode(), "șină 漢字 🎉"),
    (b"one\x1b\rtwo", "one\ntwo"),                                        # Alt+Enter
    (b"one\x1b[13;2utwo", "one\ntwo"),                                    # Shift+Enter: kitty's way
    (b"one\x1b[27;2;13~two", "one\ntwo"),                                 # and xterm's
    (b"one\\\rtwo", "one\ntwo"),
    (b"\x1b[200~one\r\ntwo\rthree\x1b[201~", "one\ntwo\nthree"),
    (b"bc" + HOME + b"a" + END + b"d", "abcd"),
    (b"ac" + LEFT + b"b" + RIGHT + b"d", "abcd"),
    (b"bc\x01a\x05d\x02\x06", "abcd"),
    (b"abX\x7f", "ab"), (b"Xab\x1b[H\x1b[3~", "ab"), (b"Xab\x01\x04", "ab"),
    (b"one two\x1b[1;5D\x1b[1;5D1 \x1b[1;5C!", "1 one! two"),
    (b"one two\x1bb\x1bb1 \x1bf!", "1 one! two"),
    (b"one two\x17three", "one three"), (b"one t.w\x1b\x7fx", "one t.x"), (b"one two\x01\x1bdx", "x two"),
    (b"one two\x15\x19", "one two"), (b"one two\x01\x0b\x19!", "one two!"),
    (b"a b\x17\x17\x19", "a b"),                                          # cuts in a row are one piece
    (b"one\x15two\x15\x19\x1by", "one"),                                  # Alt+Y: the cut before
    (b"ba\x14", "ab"), (b"one two\x1bb\x1bu", "one TWO"), (b"ONE\x01\x1bl", "one"), (b"one\x01\x1bc", "One"),
    (b"one\x15\x1f", "one"), (b"one\x15\x18\x15", "one"),                 # undo, both ways
    (b"a\x1b[Zb", "ab"),                                                  # Shift+Tab: nothing, and no approval
    (b"a\x18b", "ab"), (b"a\x18\x1bb", "a"),                              # a chord that is none keeps the letter
    (b"a\x1b[15~\x1b[24;5~\x1bOP\x1b[57399;5ub", "ab"),                   # keys that do nothing here
    (b"a\x1b]11;rgb:0000/0000/0000\x1b\\\x1b[?64;1;2c\x1b[Ib", "ab"),     # answers nobody asked for
    (b"a\x1b[<0;3;4M\x1b[<0;3;4m\x1b[<64;1;1M\x1b[M !!\x1b[35;5;7Mb", "ab"),  # a mouse left on by another program
    (b"zz\x1b\x1bq", "q"), (b"zz\x1b\x1b\x19", "zz"), (b"zz\x1b\x1b" + UP, "zz"),
    (b"abc\x1b[1;2D\x1b[1;2DX", "aX"), (b"abc\x1b[1;2D\x18\x19", "abc"),  # a selection: typed over, cut, put back
    (b"two\x1b\rone" + UP + b"X" + DOWN + b"Y", "tXwo\noneY"),           # Up and Down go by what is seen
])
def test_every_key_leaves_exactly_this_draft_however_its_bytes_come(keys, sent):
    for typed in pieces(keys):
        assert line_of(*typed) == sent, typed


def test_a_lone_escape_waits_a_moment_and_eats_nothing():
    assert line_of(b"a\x1b", b"b") == "a"                                 # Alt+B, at once: a word back
    assert line_of(b"a\x1b", PAUSE, b"b") == "ab"
    assert line_of(b"a\x1b[<0;1", PAUSE, b"b") == "ab"                                         # a report that never ended


@pytest.mark.parametrize(("keys", "sent"), [
    ((b"ab\x1b[<0;1", PAUSE, b"2;4Mc", b"d"), "abcd"),                    # a mouse report whose rest came late
    ((b"ab\x1b", PAUSE, b"[<0;12;4M\x1b[<0;12;4mc"), "abc"),
    ((b"ab\x1b[M ", PAUSE, b"!!c"), "abc"),
    ((b"ab\x1b[1;", PAUSE, b"5DX"), "Xab"), ((b"ab\x1b", PAUSE, b"[D", b"X"), "aXb"),        # a key: it still counts
    ((b"ab\x1b[20", PAUSE, b"0~c\rd\x1b[201~"), "abc\nd"),               # and a paste
    ((b"ab\x1b[1;5", PAUSE, b"yes"), "abyes"), ((b"ab\x1b", PAUSE, b"[", b"D"), "ab[D"),     # what is typed stays
])
def test_a_sequence_that_a_slow_line_tore_apart_is_not_text(keys, sent):
    assert line_of(*keys) == sent


@pytest.mark.parametrize("answer", [
    b"\x1bP>|xterm(388)\x1b\\", b"\x1bP1+r5463=31\x1b\\", b"\x1bP1$r0m\x1b\\", b"\x1b_Gi=31;OK\x1b\\",
    b"\x1b]52;c;" + b"QUJD" * 40 + b"\x07", b"\x1b]11;rgb:0000/0000/0000\x07",
])
def test_an_answer_that_an_editor_asked_the_terminal_for_never_comes_into_the_draft(answer):
    for typed in pieces(answer):
        assert line_of(b"a", *typed, b"b") == "ab", typed
    assert line_of(b"a" + answer[:7], PAUSE, answer[7:] + b"b") == "ab", "torn by a slow line"
    assert line_of(b"a" + answer[:-2], PAUSE, b"b") == "ab"
    assert line_of(b"a" + answer[:-2] + b"\r") == "a", "a control key ends an answer that never does"


def test_a_paste_is_one_draft_with_nothing_a_terminal_would_obey():
    paste = "\x1b[200~first\r\n\x1b[31mred\x1b[0m\x1b]52;c;AAAA\x07 \x08\x9b2J👨\u200d👩\x1b[201~".encode()
    for typed in pieces(paste):
        assert line_of(*typed) == "first\nred 2J👨\u200d👩"
    never_ends = editor(b"\x1b[200~kept", b"\x03", b" too\r")             # Ctrl+C ends a paste, not the draft
    assert never_ends.read("> ") == "kept too"
    big = "x" * 300_000
    began = time.process_time()
    assert line_of(b"\x1b[200~" + big.encode() + b"\x1b[201~", *[b"y"] * 20) == big + "y" * 20
    assert time.process_time() - began < 4


def test_what_is_typed_after_enter_waits_for_the_next_prompt():
    made = editor(b"one\rtwo", b"\rthr", b"ee\r")
    assert [made.read("> ") for _ in range(3)] == ["one", "two", "three"]


# ── the screen ───────────────────────────────────────────────────────────────

def seen(made):
    screen = made.terminal.screen
    return screen.shown(), (screen.row, screen.col)


@pytest.mark.parametrize("keys", [
    b"a draft that is longer than one row of this small terminal",
    "漢字漢字漢字漢字漢字漢字漢字 and more 漢字漢字漢字漢字".encode(),
    b"one\x1b\rtwo\x1b\r\x1b\rfour" + UP * 2 + b"x" + HOME + RIGHT,
    b"tab\there" + LEFT * 6,
    b"word " * 12 + UP + b"\x17\x17" + b"\x1f",
])
def test_the_screen_shows_the_draft_and_the_cursor_after_every_key(keys):
    """Drawn a little at a time or at once, it is the same picture, and it is the draft."""
    slow = editor(*pieces(keys)[1], columns=24)
    pictures = []

    def look():
        pictures.append(seen(slow))

    slow.terminal.keys.append(look)
    with pytest.raises(EOFError):
        slow.read("> ")
    whole = editor(keys, look2 := lambda: pictures.append(seen(whole)), columns=24)
    with pytest.raises(EOFError):
        whole.read("> ")
    assert pictures[0] == pictures[1] and look2
    text = "> " + slow.draft.text
    for part in text.replace("\t", "    ").split("\n"):
        assert part.replace(" ", "") in "".join(pictures[0][0]).replace(" ", "")


def test_output_while_a_person_types_goes_above_the_draft_and_the_draft_stays():
    made = editor(b"half of", lambda: written("The answer\nin two lines"), b" a line", lambda: shot.append(seen(made)), b"\r")
    shot = []

    def written(text):
        with made.above():
            made.terminal.write(text + "\n")

    made.terminal.screen.lines = 16
    assert made.read("> ") == "half of a line"
    assert shot == [(["The answer", "in two lines", "> half of a line"], (2, 16))]


def test_a_window_that_changes_its_size_and_a_draft_taller_than_it_keep_every_letter():
    long = "\n".join(f"line {n}" for n in range(30))
    made = editor(b"\x1b[200~" + long.encode() + b"\x1b[201~", lines=8, columns=40)
    shots = []

    def narrower():
        shots.append(seen(made))
        screen = made.terminal.screen
        screen.columns, screen.cells = 20, [row[:20] for row in screen.cells]
        made.terminal.wake()

    made.terminal.keys.extend([narrower, b"!", lambda: shots.append(seen(made)), b"\r"])
    assert made.read("> ") == long + "!"
    assert shots[0][0][-1] == "line 29" and shots[1][0][-1] == "line 29!"
    screen = made.terminal.screen
    sent = [*screen.scrolled, *screen.shown()]
    assert [row for row in sent if row.endswith("line 0")] and sent[-1] == "line 29!"     # whole, above the next prompt


# ── menus, history, search ───────────────────────────────────────────────────

NAMES = ["/recap", "/reset", "/resume"]


def names(word, line, begin):
    return [name for name in NAMES if name.startswith(word)] if word else []


@pytest.mark.parametrize(("keys", "sent"), [
    (b"\t", "/recap"), (b"\t\t", "/reset"), (b"\t" + DOWN, "/reset"), (b"\t" + UP, "/resume"),
    (b"\t\x1b[Z", "/resume"), (b"\t\t\x1b[Z", "/recap"), (b"\t" + DOWN + b"\r now", "/reset now"),
    (b"\t" + DOWN + b" now", "/reset now"), (b"\t\x1b[6~", "/resume"),
    (b"c\t", "/recap"), (b"x\t", "/rex"),
])
def test_tab_opens_a_menu_that_keys_walk_and_the_draft_follows(keys, sent):
    made = editor(b"/re" + keys, b"\r", b"\r", complete=names)
    text = made.read("> ")
    assert (text or made.read("> ")) == sent


def test_escape_in_a_menu_puts_the_word_back_and_the_menu_is_drawn_under_the_draft():
    shots = []
    made = editor(b"/re\t" + DOWN, lambda: shots.append(seen(made)[0]), b"\x1b", PAUSE, b"!", complete=names)
    with pytest.raises(EOFError):
        made.read("> ")
    assert shots == [["> /reset", "  /recap", "› /reset", "  /resume"]]
    assert made.draft.text == "/re!" and seen(made)[0] == ["> /re!"]


def test_a_completion_that_fails_costs_nothing():
    def fails(word, line, begin):
        raise RuntimeError("the hub went away")

    assert line_of(b"/re\tcap", complete=fails) == "/recap"


def test_up_and_down_walk_the_history_and_come_back_to_the_draft():
    past = ["first", "second\nline"]
    assert line_of(b"dra" + UP * 2 + UP + b"!", history=past) == "first!"
    assert line_of(b"dra" + UP * 3 + DOWN * 4 + b"ft", history=past) == "draft"
    made = editor(b"dra" + UP + b"\r", b"ft\r", history=past)
    assert made.read("> ") == "second\nline"
    assert made.read("> ") == "draft", "the draft a message from the history was sent over is there again"


@pytest.mark.parametrize("keys", [
    (UP * 2 + b"\x1b\x1b", b"other\r"),                                  # the history, and Esc Esc there
    (b"\x12buy\r\r",),                                                   # found with Ctrl+R, and sent
])
def test_the_draft_comes_back_after_another_text_was_shown_in_its_place(keys):
    sent = editor(b"half a thought", *keys, b"\x19\r", history=["buy bread", "call home"])
    sent.read("> ")
    assert "half a thought" in sent.read("> ")


def test_control_r_finds_a_message_and_does_not_send_it():
    past = ["buy bread", "call home", "buy tea"]
    made = editor(b"dra\x12buy\x12\r", b", now\r", history=past)
    assert made.read("> ") == "buy bread, now"
    assert line_of(b"dra\x12buy\x1b", PAUSE, b"ft", history=past) == "draft"
    assert line_of(b"dra\x12zzz\x07ft", history=past) == "draft"


def test_what_control_c_takes_away_control_y_brings_back():
    made = editor(b"half a thought\x03", b"\x19\r")
    with pytest.raises(KeyboardInterrupt):
        made.read("> ")
    assert made.dropped == "half a thought" and not made.terminal.open
    assert made.read("> ") == "half a thought"


def test_a_draft_that_looks_like_a_key_is_not_kept_for_up():
    made = editor(b"sk-abc\x1b\x1b", b"x", UP, b"\r", keep=lambda text: not text.startswith("sk-"))
    assert made.read("> ") == "x" and made.history == []


# ── the mouse ────────────────────────────────────────────────────────────────

def mouse(button, row, col, end=b"M"):
    return b"\x1b[<%d;%d;%d" % (button, col + 1, row + 1) + end


def click(row, col):
    return mouse(0, row, col) + mouse(0, row, col, b"m")


def test_a_click_places_the_cursor_also_in_a_wrapped_draft_and_beside_wide_letters():
    # the prompt is on the first row of the screen, two columns wide
    assert line_of(b"hello", click(0, 4), b"X", mouse=True) == "heXllo"
    assert line_of(b"hello", click(0, 0), b"X", mouse=True) == "Xhello"
    assert line_of(b"hello", click(0, 50), b"X", mouse=True) == "helloX"
    assert line_of("漢字x".encode(), click(0, 4), b"X", mouse=True) == "漢X字x"
    long = "".join(chr(97 + n % 26) for n in range(50))
    typed = line_of(long.encode(), click(1, 3), b"X", mouse=True, columns=24)
    assert typed == long[:21 + 3] + "X" + long[21 + 3:]                   # 23 columns, two of them the prompt's
    assert line_of(b"hello", click(9, 3), b"X", mouse=True) == "helloX"   # beside the draft: nothing moves


def test_dragging_selects_and_what_is_selected_can_be_copied_cut_and_put_back():
    drag = [mouse(0, 0, 2), mouse(32, 0, 4), mouse(32, 0, 7), mouse(0, 0, 7, b"m")]
    assert line_of(b"hello world", *drag, b"bye", mouse=True) == "bye world"
    assert line_of(b"hello world", *drag, b"\x18" + END + b"\x19", mouse=True) == " worldhello"
    copies = []
    made = editor(b"hello world", *drag, b"\x1bw", b"\r", mouse=True,
                  actions={"copy": lambda: copies.append(made.copied)})
    assert made.read("> ") == "hello world" and copies == ["hello"]


def test_a_click_takes_a_line_of_a_menu_and_the_wheel_moves_in_it():
    assert line_of(b"/re\t", click(3, 4), mouse=True, complete=names) == "/resume"
    held = 4                                                              # Shift: one row a step
    assert line_of(b"/re\t", mouse(65 + held, 0, 0) * 2 + mouse(64 + held, 0, 0), b"\r", mouse=True,
                   complete=names) == "/reset"


def test_a_fast_wheel_goes_three_rows_and_a_held_key_makes_it_go_one():
    clock = iter([0.0, 10.0, 10.01, 20.0, 20.01, *[99.0] * 99])
    many = [f"/{n:02}" for n in range(30)]
    made = editor(b"/\t" + mouse(65, 0, 0), mouse(65, 0, 0), mouse(65, 0, 0), mouse(65 + 4, 0, 0), mouse(65 + 4, 0, 0),
                  b"\r\r", mouse=True, complete=lambda *_: many, clock=lambda: next(clock))
    assert made.read("> ") == "/07"                                       # 1, 1 and 3; then 1 and 1


def test_the_wheel_walks_a_long_draft_and_else_the_history_and_never_what_waits():
    picked = []
    kept = {"queued": lambda step, text: picked.append(step), "mouse": True}
    assert line_of(b"one\x1b\rtwo\x1b\rthree", mouse(68, 0, 0), mouse(68, 0, 0), b"X", **kept) == "oneX\ntwo\nthree"
    assert line_of(b"dra", mouse(64, 0, 0), b"!", history=["past"], **kept) == "past!"
    assert line_of(b"dra", mouse(68, 0, 0), mouse(69, 0, 0), b"ft", history=["past"], **kept) == "draft"
    assert picked == []


def test_a_terminal_that_does_not_say_where_the_cursor_is_loses_only_the_click():
    assert line_of(b"hello", click(0, 3), b"!", mouse=True, answers=False) == "hello!"
    assert line_of(b"hello", b"\x1b[3;4R", b"!", mouse=True) == "hello!"  # an answer nobody asked for


def test_the_mouse_is_taken_only_when_asked_and_given_back_with_every_prompt():
    for asked in (False, True):
        made = editor(b"x\r", mouse=asked)
        during = []
        made.terminal.keys.appendleft(lambda m=made, d=during: d.append(dict(m.terminal.screen.modes)))
        made.read("> ")
        after = made.terminal.screen.modes
        assert during[0].get("1002", False) is asked and during[0]["2004"] is True
        assert not any(after.values()), "the shell would get mouse reports as text"


# ── the chat, key by key ─────────────────────────────────────────────────────

class ChatKeys:
    """The chat of the program with this file's terminal: ``keys`` are typed, the hub answers from a table."""

    def __init__(self, tmp_path, answers=None, **more):
        self.hub = FakeHub(answers)
        self.terminal = Terminal(columns=100, lines=40)
        self.terminal.waits = True
        environ = {"XDG_CONFIG_HOME": str(tmp_path / "config"), **more.pop("environ", {})}
        out = SimpleOut(self.terminal)
        self.repl = R.Repl(Context(environ=environ, out=out, err=out, inp=io.StringIO(), client_factory=lambda env: self.hub),
                           terminal=self.terminal, **more)
        self.repl.load_catalog = lambda: None
        self.code = None
        self.thread = threading.Thread(target=lambda: setattr(self, "code", self.repl.run()), daemon=True)

    def __enter__(self):
        self.thread.start()
        self.shows("nerva> ")
        return self

    def __exit__(self, *_):
        self.repl.stopped = True
        self.type(b"\x15\x04", b"\x15\x04")
        self.thread.join(5)
        assert not self.thread.is_alive()

    def type(self, *keys):
        self.terminal.type(*keys)

    @property
    def rows(self):
        return [*self.terminal.screen.scrolled, *self.terminal.screen.shown()]

    def shows(self, text):
        until(lambda: any(text.rstrip() in row for row in self.rows), 5, said=lambda: "\n".join(self.rows))

    def ends(self, text):
        """The last rows of the screen are the open prompt and what is under it."""
        text = "\n".join(row.rstrip() for row in text.split("\n"))      # a screen knows no blanks at an end
        until(lambda: "\n".join(self.rows).endswith(text), 5, said=lambda: "\n".join(self.rows))

    def sent(self):
        return [body["message"] for method, path, body in self.hub.calls if (method, path) == ("POST", "/chat")]


class SimpleOut(io.StringIO):
    def __init__(self, terminal):
        super().__init__()
        self._terminal = terminal

    def write(self, text):
        self._terminal.write(text)
        return len(text)


@pytest.fixture
def busy(tmp_path):
    """A chat whose turn ``zero`` runs until ``go``; ``one`` to ``three`` wait behind it."""
    go = threading.Event()

    def answer(body):
        if body["message"] == "zero":
            go.wait(10)
        return {"reply": "ok", "session_id": "s1"}

    chat = ChatKeys(tmp_path, {("POST", "/chat"): answer, ("POST", "/chat/interrupt"): {"interrupted": 1}}, session_id="s1")
    chat.go = go
    with chat:
        chat.type(b"zero\r")
        until(lambda: chat.sent() == ["zero"], 10)
        chat.type(b"one\rtwo\rthree\r")
        chat.ends("(queued: 3 waiting for the running turn)\nnerva (running)> ")      # and the prompt is open again
        yield chat
        go.set()


def test_up_takes_a_waiting_message_and_the_draft_that_was_open_comes_back(busy):
    busy.type(b"a new idea", UP)
    busy.ends("nerva (running)> three\nmessage 3 waits · Enter saves · Ctrl+C leaves it · "
              "Ctrl+X Ctrl+D removes it")
    busy.type(UP, b", better")
    busy.ends("two, better\nmessage 2 waits · Enter saves · Ctrl+C leaves it · Ctrl+X Ctrl+D removes it")
    busy.type(UP, UP)                                                     # its changes are not saved yet: it stays
    busy.type(b"\r")
    busy.ends("nerva (running)> a new idea")
    assert [item.message for item in busy.repl.queue] == ["one", "two, better", "three"]
    busy.type(UP, UP, b"\x03")                                            # Ctrl+C leaves the message, not the draft
    busy.shows("(message 2 is as it was)")
    busy.ends("nerva (running)> a new idea")
    busy.type(UP, UP, UP, UP)                                             # past the first: the history
    busy.ends("nerva (running)> two, better")
    assert busy.repl.editing is None
    busy.type(DOWN, DOWN, DOWN, DOWN)                                     # and down again through all three
    busy.ends("nerva (running)> a new idea")
    assert busy.repl.editing is None
    busy.go.set()
    until(lambda: busy.sent() == ["zero", "one", "two, better", "three"], 10, said=busy.sent)
    busy.ends("ok\nok\nok\nok\nnerva> a new idea")                        # the answers above it; nothing runs any more, and it says so


@pytest.mark.parametrize("walk", [UP, DOWN, UP * 2, UP * 4 + DOWN * 9])
def test_a_waiting_message_put_in_the_draft_by_its_number_is_never_left_there_as_a_new_one(busy, walk):
    busy.type(b"mine", UP + b"\x15/queue edit 2\r")
    busy.ends("two\nmessage 2 waits · Enter saves · Ctrl+C leaves it · Ctrl+X Ctrl+D removes it")
    busy.type(walk)
    busy.type(b"\x03" if walk == UP else DOWN * 9)
    busy.ends("nerva (running)> mine")
    busy.type(b"\r")
    until(lambda: len(busy.repl.queue) == 4, 10)
    assert [item.message for item in busy.repl.queue] == ["one", "two", "three", "mine"]


def test_a_waiting_message_discarded_in_the_draft_gives_the_open_draft_back(busy):
    busy.type(b"mine", UP * 3)
    busy.ends("one\nmessage 1 waits · Enter saves · Ctrl+C leaves it · Ctrl+X Ctrl+D removes it")
    busy.type(b"\x1b\x1b\r")
    busy.shows("(an empty message is not saved")
    busy.ends("nerva (running)> mine")
    assert [item.message for item in busy.repl.queue] == ["one", "two", "three"]


def test_a_waiting_message_is_removed_from_the_draft_by_its_key(busy):
    busy.type(b"mine", UP, UP, b"\x18\x04")
    busy.shows("dropped queued message 2")
    busy.ends("nerva (running)> mine")
    busy.type(b"\x18\x04")
    busy.shows("no waiting message is in your draft")
    busy.go.set()
    until(lambda: busy.sent() == ["zero", "one", "three"], 10, said=busy.sent)


def test_after_a_stop_one_waiting_message_is_sent_and_the_others_stay(busy):
    busy.type(b"\x18\x0e")
    busy.shows("waits for the running turn and goes when it ends")
    busy.type(b"\x03")
    busy.shows("3 queued message(s) held")
    busy.go.set()
    until(lambda: not busy.repl.running, 10)
    busy.type(b"still writing", b"\x18\x0e")
    until(lambda: busy.sent() == ["zero", "one"], 10)
    until(lambda: not busy.repl.running, 10)
    assert [item.message for item in busy.repl.queue] == ["two", "three"]
    busy.ends("nerva> still writing")


def test_the_first_message_that_waits_unsent_on_the_hub_is_sent_by_its_number(tmp_path):
    held = {"paused": True, "items": [{"number": 4, "state": "unconfirmed", "text": "x"},
                                      {"number": 7, "state": "held", "text": "y"}]}
    with ChatKeys(tmp_path, {("GET", "/chat/held"): held, ("POST", "/chat"): {"reply": "ok"}}, session_id="s1") as chat:
        chat.type(b"mine\x18\x0e")
        until(lambda: chat.sent() == ["/queue send 7"], 10, said=chat.sent)
        chat.ends("nerva> mine")


def test_the_menus_for_model_and_session_leave_the_draft_alone(tmp_path):
    models = {"models": [{"id": "small", "provider": "ollama", "active": True}, {"id": "large", "provider": "ollama"},
                         {"id": "cloud", "provider": "openai"}]}
    sessions = {"sessions": [{"session_id": "s1", "title": "Plans"}, {"session_id": "s2", "title": "Trip\x1b[31m"}]}
    hub = {("GET", "/api/models/local"): models, ("POST", "/api/models/local/switch"): {"active": "large"},
           ("GET", "/sessions"): sessions}
    with ChatKeys(tmp_path, hub, session_id="s1") as chat:
        chat.type(b"half a \x0f")
        chat.ends("nerva> half a \nThe hub's local model, for every chat (Enter chooses, Esc closes)\n"
                  "› small  (ollama) · now\n  large  (ollama)")
        chat.type(DOWN, b"\r")
        chat.shows("model: large")
        assert ("POST", "/api/models/local/switch", {"model": "large", "provider": "ollama"}) in chat.hub.calls
        chat.type(b"thought\x18\x13")
        chat.ends("nerva> half a thought\nGo on in another conversation (Enter chooses, Esc closes)\n"
                  "  new  the hub's current conversation\n› s1  Plans · this one\n  s2  Trip [31m")
        chat.type(DOWN, b"\r")
        chat.shows("now in s2")
        chat.ends("nerva> half a thought")
        chat.type(b"\x18\x13", b"\x07")                                   # opened and closed again
        chat.type(b"!")
        chat.ends("nerva> half a thought!")
        assert chat.repl.session_id == "s2" and chat.sent() == []


def test_tab_asks_the_hub_for_a_commands_arguments_and_shows_them_in_the_menu(tmp_path):
    asked = []

    def words(body):
        asked.append(body["line"])
        return {"items": [{"value": "on"}, {"value": "off"}, {"value": "\x1b[2J"}]}

    with ChatKeys(tmp_path, {("POST", "/api/commands/complete"): words, ("POST", "/chat"): {"reply": "ok"}}) as chat:
        chat.type(b"/fast o\t")
        chat.ends("nerva> /fast on\n› on\n  off")
        chat.type(DOWN, b"\r")
        chat.ends("nerva> /fast off")
        chat.type(b"\r")
        until(lambda: chat.sent() == ["/fast off"], 10, said=chat.sent)
        assert asked == ["/fast o"]


def test_leaving_clears_the_line_under_the_prompt_and_writes_below_it(busy):
    busy.type(UP, b"\x15\x04")
    busy.thread.join(5)
    last = max(at for at, row in enumerate(busy.rows) if row.startswith("nerva (running)>"))
    assert busy.rows[last].rstrip() == "nerva (running)>" and not [row for row in busy.rows if row.endswith("ves it")], busy.rows


def test_a_key_that_fails_keeps_the_draft(tmp_path):
    with ChatKeys(tmp_path, {("GET", "/api/models/local"): HubError(403, "x"), ("GET", "/sessions"): RuntimeError("odd")}) as chat:
        chat.type(b"kept\x0f")
        chat.shows("only the owner picks the model")
        chat.type(b"\x18\x13")
        chat.shows("that did not work: odd")
        chat.ends("nerva> kept")


def test_the_editor_gets_the_draft_and_gives_it_back_with_the_answer_after_it(tmp_path):
    script = tmp_path / "editor.py"
    script.write_text("import pathlib, sys, time\np = pathlib.Path(sys.argv[1])\nassert p.read_text() == 'one\\ntwo\\\\'\n"
                      "while not pathlib.Path(sys.argv[0]).with_name('go').exists(): time.sleep(0.01)\n"
                      "p.write_text('three\\n\\n  four\\n')\n", encoding="utf-8")
    with ChatKeys(tmp_path, {("POST", "/chat"): {"reply": "ok"}},
                  environ={"EDITOR": f'"{sys.executable}" "{script}"'}) as chat:
        chat.type(b"one\x1b\rtwo\\" + LEFT + RIGHT, b"\x07")
        until(lambda: chat.repl._unsaid is not None, 10)
        chat.repl.say("the answer")                                       # a turn that ends while the editor is open
        assert "the answer" not in "\n".join(chat.rows)
        (tmp_path / "go").touch()
        chat.ends("the answer\nnerva> three\n\n  four")
        chat.type(b"\r")
        until(lambda: chat.sent() == ["three\n\n  four"], 10, said=chat.sent)
        script.write_text("import pathlib, sys\npathlib.Path(sys.argv[1]).write_text('a\\x1b[2Jb\\u202ec', encoding='utf-8')\n",
                          encoding="utf-8")
        chat.repl.ctx.environ["EDITOR"] = f'"{sys.executable}" "{script}"'
        chat.type(b"\x07")
        chat.ends("nerva> a[2Jbc")                                        # what it saved cannot drive the terminal
        chat.type(b"\x15")
        chat.repl.ctx.environ["EDITOR"] = f'"{sys.executable}" -c "import sys; sys.exit(4)"'
        chat.type(b"not lost\x18\x05")
        chat.shows("editor exited 4; the draft is unchanged")
        chat.ends("nerva> not lost")


def test_a_picture_is_taken_when_the_key_is_pressed_and_goes_with_the_next_message(tmp_path, monkeypatch):
    clipboard = [(PNG, ""), (None, "--clipboard-image: the clipboard holds no image"), (PNG + b"2", "")]
    monkeypatch.setattr("agents.cli.nerva._clipboard_image", lambda environ: clipboard.pop(0))
    seen = []
    monkeypatch.setattr("agents.cli.nerva._vision_turn",
                        lambda ns, ctx, message, **kw: seen.append((message, [Path(p).read_bytes() for p in ns.image])))
    with ChatKeys(tmp_path) as chat:
        chat.type(b"what is \x16")
        chat.shows("attached clipboard-")
        chat.type(b"\x16")
        chat.shows("nothing attached: the clipboard holds no image. Text comes with your terminal's own paste key")
        chat.type(b"\x1b[200~\x1b[201~")                                  # a terminal's paste key over a picture
        until(lambda: len(chat.repl.staged_images) == 2, 10)
        folder = Path(chat.repl.staged_images[0]).parent
        if os.name == "posix":
            assert folder.stat().st_mode & 0o777 == 0o700
        chat.type(b"this?\r")
        until(lambda: seen, 10)
        assert seen == [("what is this?", [PNG, PNG + b"2"])]
        until(lambda: not list(folder.iterdir()), 10)                     # gone with its message
    assert not folder.exists()


def test_a_question_of_the_turn_is_answered_with_a_key_and_the_draft_stays(busy, monkeypatch):
    asked = []
    monkeypatch.setattr("agents.cli.chat_prompts._answer_clarify", lambda ctx, client, q, sid=None: asked.append(
        (q["id"], busy.terminal.open)))
    busy.type(b"half a thou")
    busy.ends("half a thou")
    busy.repl.asks.append(("question", {"id": "q1", "kind": "clarify"}, "s1"))
    busy.type(b"\x18\x01")
    until(lambda: asked, 10)
    assert asked == [("q1", False)], "the question reads its answer with the terminal's own settings"
    busy.type(b"ght")
    busy.ends("half a thought")
    busy.type(b"\x18\x01")
    busy.shows("nothing asks you anything now")


def test_no_key_answers_an_approval_that_was_not_opened(busy, monkeypatch):
    decided = []
    monkeypatch.setattr("agents.cli.chat_prompts.decide_queued", lambda *a, **k: decided.append(a))
    busy.repl.asks.append(("approvals", ["42"], None))
    busy.type(b"a\x1b[Z\x1ba\x18\x02")                                    # typing, Shift+Tab, Alt+A, a key of the chat
    busy.type(b"y")
    time.sleep(0.1)
    assert not decided


def test_slash_mouse_turns_it_on_for_the_open_terminal_only(tmp_path):
    with ChatKeys(tmp_path) as chat:
        chat.type(b"/mouse\r")
        chat.shows("the mouse is off")
        chat.type(b"/mouse on\r", b"hello")
        chat.ends("nerva> hello")
        assert chat.terminal.screen.modes["1002"] is True
        row = len(chat.terminal.screen.shown()) - 1
        chat.type(click(row, len("nerva> he")), b"X")
        chat.ends("nerva> heXllo")
        chat.type(b"\x05\x15/mouse off\r")
        chat.shows("the mouse is your terminal's again")
        until(lambda: chat.terminal.open, 10)
        assert chat.terminal.screen.modes["1002"] is False


def test_the_keys_that_are_listed_are_the_keys_that_exist(tmp_path):
    with ChatKeys(tmp_path) as chat:
        listed = "\n".join(R.key_help(chat.repl.editor()))
    for name in ("Ctrl+G", "Ctrl+V", "Ctrl+R", "Ctrl+O", "Ctrl+X Ctrl+S", "Ctrl+X Ctrl+N", "Ctrl+X Ctrl+D",
                 "Ctrl+X Ctrl+A", "Ctrl+X Ctrl+B", "Esc Esc", "/mouse on"):
        assert name in listed
    assert "/mouse" not in "\n".join(R.key_help("readline")) and "/mouse" not in "\n".join(R.key_help("none"))


# ── speaking ─────────────────────────────────────────────────────────────────

VOICE = {("GET", "/api/voice/capabilities"): {"stt": True}, ("POST", "/api/voice/mic/arm"): {"ok": True},
         ("POST", "/api/voice/mic/stop"): {"ok": True}}


class Heard(FakeHub):
    """A hub that turns a recording into words."""

    def __init__(self, answers, words):
        super().__init__(answers)
        self.words, self.sounds = words, []

    def send(self, path, data, *, kind, timeout=None):
        assert (path, kind) == ("/api/voice/stt", "audio/wav")
        self.sounds.append(data)
        if isinstance(self.words, Exception):
            raise self.words
        return self.words


@pytest.fixture
def microphone(monkeypatch):
    """A program that records: it gives one second of sound and goes on until it is ended."""
    code = "import sys,time; o=sys.stdout.buffer; o.write(b'\\1\\0'*16000); o.flush(); time.sleep(30)"
    monkeypatch.setattr(talk, "recorder", lambda platform, which: [sys.executable, "-c", code])
    begun = []
    real = talk.Recording
    monkeypatch.setattr(talk, "Recording", lambda argv: begun.append(real(argv)) or begun[-1])
    yield begun
    assert all(not one.open for one in begun), "a microphone was left open"


@pytest.mark.parametrize(("words", "draft", "said"), [
    ({"text": " buy bread "}, "please buy bread", ""),
    ({"text": "[silence]"}, "please ", "nothing was understood; your draft is as it was"),
    ({"text": "stop", "stop": True}, "please ", ""),
    (HubError(500, "no model"), "please ", "what you said was not turned into words"),
])
def test_what_is_said_comes_into_the_draft_and_is_not_sent(tmp_path, microphone, words, draft, said):
    chat = ChatKeys(tmp_path)
    chat.hub = hub = Heard(VOICE, words)
    with chat:
        chat.type(b"please \x18\x02")
        chat.shows("● the microphone is open")
        until(lambda: len(microphone[0]._sound) == 32000, 10)
        chat.type(b"\x18\x02")
        chat.shows(said or "nerva> please")
        until(lambda: hub.sounds and not chat.repl.talk.busy, 10)
        chat.ends(f"nerva> {draft.rstrip()}")
        with wave.open(io.BytesIO(hub.sounds[0])) as sound:
            assert (sound.getframerate(), sound.getnchannels(), sound.getnframes()) == (16000, 1, 16000)
        name = next(body["client"] for method, path, body in hub.calls if path == "/api/voice/mic/arm")
        assert ("POST", "/api/voice/mic/stop", {"surface": f"hud:{name}"}) in hub.calls
        assert chat.sent() == []


def test_control_c_throws_a_recording_away_and_leaves_the_draft(tmp_path, microphone):
    chat = ChatKeys(tmp_path)
    chat.hub = hub = Heard(VOICE, {"text": "never"})
    with chat:
        chat.type(b"mine\x18\x02")
        chat.shows("● the microphone is open")
        chat.type(b"\x03")
        until(lambda: not microphone[0].open, 10)
        chat.type(b"!")
        chat.ends("nerva> mine!")
        assert hub.sounds == []


@pytest.mark.parametrize(("change", "said"), [
    ({("GET", "/api/voice/capabilities"): {"stt": False}}, "nothing that turns speech into text"),
    ({("POST", "/api/voice/mic/arm"): HubError(403, "not_consented")}, "voice.mic_surfaces"),
    ({("POST", "/api/voice/mic/arm"): HubError(409, "mic_busy")}, "another page or program has the microphone"),
])
def test_the_microphone_stays_closed_when_the_hub_says_no(tmp_path, microphone, change, said):
    with ChatKeys(tmp_path, {**VOICE, **change}) as chat:
        chat.type(b"mine\x18\x02")
        chat.shows(said)
        chat.ends("nerva> mine")
    assert microphone == []


def test_the_chat_closes_the_microphone_when_it_ends(tmp_path, microphone):
    with ChatKeys(tmp_path, VOICE) as chat:
        chat.type(b"\x18\x02")
        chat.shows("● the microphone is open")
        chat.type(b"\x04")
        chat.thread.join(5)
        assert not microphone[0].open and chat.code == 0


def test_a_recording_ends_by_itself_and_a_computer_without_a_recorder_says_what_to_install():
    code = "import sys\nwhile True: sys.stdout.buffer.write(b'\\1\\0'*4000)"
    one = talk.Recording([sys.executable, "-c", code], longest=0.5)
    until(lambda: not one.open, 10)
    with wave.open(io.BytesIO(one.stop())) as sound:
        assert 8000 <= sound.getnframes() < 8000 + 4096
    has = lambda *names: lambda name: f"/usr/bin/{name}" if name in names else None  # noqa: E731
    assert talk.recorder("linux", has("rec", "arecord"))[0] == "/usr/bin/arecord"
    assert talk.recorder("darwin", has("ffmpeg"))[0] == "/usr/bin/ffmpeg" and talk.recorder("win32", has("rec")) is None
    told = []
    made = talk.Talk(FakeHub, told.append, told.append)
    made.press("linux", has())
    assert told == ["this computer has no program that records here: install arecord (package alsa-utils) or SoX"]


# ── the program, in a real terminal on a real hub ────────────────────────────

@pytest.fixture(scope="module")
def hub(tmp_path_factory):
    with served(tmp_path_factory.mktemp("h224")) as hub:
        yield hub


def said(hub, chat):
    session = chat.screen.split("nerva chat -i -r ")[1].split()[0]
    view = hub.client.get(f"/sessions/{session}/view", headers=OWNER).json()
    return [turn["content"] for turn in view["turns"] if turn["role"] == "user"]


def cursor_row(text: str) -> int:
    if os.name == "nt":
        text = re.sub(r"\x1b\]0;[^\x07]*\x07|\x1b\[\d*X", "", text)
        text = re.sub(r"\x1b\[(\d+);(\d+)H",
                      lambda m: "\x1b[H" + "\n" * (int(m[1]) - 1) + (f"\x1b[{int(m[2]) - 1}C" if int(m[2]) > 1 else ""),
                      text)
        text = re.sub(r"\x1b\[(\d*)G",
                      lambda m: "\r" + (f"\x1b[{int(m[1] or 1) - 1}C" if int(m[1] or 1) > 1 else ""),
                      text)
    screen = Screen(160, 40)
    screen.write(text)
    return screen.row


def answer_where(chat, before: int = 0, col: int = 0):
    """What a terminal says when it is asked where the cursor is; the console of Windows answers itself."""
    if os.name == "nt":
        until(lambda: f";{col + 1}H" in chat.text[before:], said=lambda: chat.screen)
        return
    until(lambda: L.WHERE in chat.text, said=lambda: chat.screen)
    screen = Screen(160, 40)
    screen.write(chat.text.rpartition(L.WHERE)[0] + L.WHERE)
    chat.type(screen.typed[-1].decode())


def test_the_keys_and_the_mouse_in_the_program_while_an_answer_is_written(hub, tmp_path):
    """Typing, a menu, a click, an answer above the draft and the editor: each message arrives as it was meant."""
    script = tmp_path / "editor.py"
    script.write_text("import pathlib, sys\np = pathlib.Path(sys.argv[1])\n"
                      "p.write_text(p.read_text(encoding='utf-8') + ', and\\nthat is all', encoding='utf-8')\n", encoding="utf-8")
    hub.model.play(["Noted ", HOLD, "in full."], ["Second."], ["Third."])
    with Chat(hub, tmp_path, EDITOR=f'"{sys.executable}" "{script}"') as chat:
        chat.send("/new")
        chat.shows("Started a new conversation")
        assert "\x1b[?1002h" not in chat.text, "the mouse was taken without being asked for"
        chat.send("/mouse on")
        chat.shows("the mouse works in the draft")
        chat.send("one\\")
        chat.send("two")
        assert hub.model.held.wait(20), chat.screen
        chat.shows("nerva (running)> ")
        chat.type("hello world")
        chat.shows("hello world")
        row, col, before = cursor_row(chat.text), len("nerva (running)> hello"), len(chat.text)
        chat.type(click(row, col).decode())
        answer_where(chat, before, col)
        chat.type(", dear")
        chat.shows("hello, dear world")
        hub.model.go.set()
        chat.shows("Noted in full.")
        until(lambda: "nerva> hello, dear world" in chat.screen.split("Noted in full.")[-1], said=lambda: chat.screen)
        chat.type("\x05!\r")
        chat.shows("Second.")
        chat.type("the list\x07")
        chat.shows("that is all")
        chat.type("\r")
        chat.shows("Third.")
        chat.type("/reca\t")
        chat.shows("/recap")
        chat.type("\x1b\x1b")
        chat.shows("(discarded; Ctrl+Y or Up brings it back)")
        chat.type("\x04")
        assert chat.leaves() == 0
        assert chat.text.rfind("\x1b[?1002l") > chat.text.rfind("\x1b[?1002h")
        assert said(hub, chat) == ["one\ntwo", "hello, dear world!", "the list, and\nthat is all"]


@pseudo_terminal_posix
def test_the_program_is_suspended_like_any_other_and_comes_back_with_the_draft(hub, tmp_path):
    import termios

    hub.model.play(["Here."])
    chat = Chat(hub, tmp_path, from_a_shell=True)
    # macOS /bin/sh is Bash 3.2 --posix, where `set -m` inside `-c` is a no-op (`if (interactive_shell)`),
    # leaving the child in the session leader's orphaned process group so XNU discards SIGTSTP. Drive real
    # POSIX job control (dedicated pgrp + tcsetpgrp + WUNTRACED + SIGCONT) identically on Linux and macOS.
    shell = (
        "import contextlib, os, signal, sys\n"
        "for s in (signal.SIGTTOU, signal.SIGTTIN, signal.SIGTSTP):\n"
        "    signal.signal(s, signal.SIG_IGN)\n"
        "me = os.getpgrp()\n"
        "print('READY', flush=True); sys.stdin.readline()\n"
        "pid = os.fork()\n"
        "if pid == 0:\n"
        "    os.setpgid(0, 0)\n"
        "    os.tcsetpgrp(0, os.getpid())\n"
        "    for s in (signal.SIGTTOU, signal.SIGTTIN, signal.SIGTSTP):\n"
        "        signal.signal(s, signal.SIG_DFL)\n"
        "    os.execvp(sys.argv[1], sys.argv[1:])\n"
        "with contextlib.suppress(OSError):\n"
        "    os.setpgid(pid, pid)\n"
        "_, status = os.waitpid(pid, os.WUNTRACED)\n"
        "os.tcsetpgrp(0, me)\n"
        "assert os.WIFSTOPPED(status), status\n"
        "print('STOPPED', flush=True); sys.stdin.readline()\n"
        "os.tcsetpgrp(0, pid)\n"
        "os.killpg(pid, signal.SIGCONT)\n"
        "_, status = os.waitpid(pid, 0)\n"
        "os.tcsetpgrp(0, me)\n"
        "print(f'ENDED {os.waitstatus_to_exitcode(status)}', flush=True)\n"
        "sys.stdin.readline()\n"
    )
    chat._argv = [chat.python, "-c", shell, *chat._argv[4:]]
    with chat:
        before = chat.modes
        chat.type("half a \x1a")
        chat.shows("STOPPED")
        assert termios.tcgetattr(chat.terminal._master) == before
        assert chat.text.rfind("\x1b[?2004l") > chat.text.rfind("\x1b[?2004h")
        chat.send("")
        chat.shows("nerva> half a", times=2)                              # left on the screen, and back again
        chat.send("thought")
        chat.shows("Here.")
        assert "half a thought" in hub.model.asked[-1]
        chat.send("/exit")
        chat.shows("ENDED 0")


@pseudo_terminal_posix
def test_a_program_told_to_end_while_it_gives_the_terminal_back_still_gives_it_back(tmp_path):
    import contextlib
    import pty
    import termios

    master, slave = pty.openpty()
    os.set_blocking(master, False)
    with os.fdopen(slave, encoding="utf-8") as inp:
        started, told, typed = termios.tcgetattr(slave), [], []
        terminal = L.PosixTerminal(inp, io.StringIO())

        class Told:
            """termios, with the signal at the worst moment: just before the settings are put back."""

            def __getattr__(self, name):
                return getattr(termios, name)

            def tcsetattr(self, fd, when, modes):
                # Drain any pending slave->master bytes so BSD/macOS TCSADRAIN (`ttywait`) does not block,
                # and only inject `/keys` once raw mode has turned ECHO off.
                with contextlib.suppress(BlockingIOError, OSError):
                    while os.read(master, 4096):
                        pass
                if when == termios.TCSADRAIN and not told:
                    told.append(termios.tcgetattr(fd)[3])
                    raise R._Ended(15)
                termios.tcsetattr(fd, when, modes)
                if when == termios.TCSANOW and not typed:
                    typed.append(os.write(master, b"/keys\r"))

        terminal._termios = Told()
        out = io.StringIO()
        chat = R.Repl(Context(environ={"XDG_CONFIG_HOME": str(tmp_path)}, inp=inp, out=out, err=out,
                              client_factory=lambda env: FakeHub()), terminal=terminal, history=False)
        assert chat.run() == 128 + 15
        assert told and told[0] != started[3]
        assert termios.tcgetattr(slave) == started
    os.close(master)


def test_readline_can_be_chosen_and_a_dumb_terminal_gets_it(hub, tmp_path):
    for env in ({"NERVA_CHAT_EDITOR": "readline"}, {"TERM": "dumb"}):
        ctx = Context(environ=env, inp=sys.stdin, out=io.StringIO(), err=io.StringIO())
        assert R.load_terminal(ctx) is None
    hub.model.play(["Here."])
    with Chat(hub, tmp_path, NERVA_CHAT_EDITOR="readline") as chat:
        chat.send("/keys")
        shown = chat.shows("/quit")
        assert ("what you typed in this window" if os.name == "nt" else "history") in shown
        assert "/mouse on" not in shown
        chat.send("anyone?")
        chat.shows("Here.")
        chat.send("/exit")
        assert chat.leaves() == 0


def test_any_mix_of_keys_and_noise_leaves_an_editor_that_works_and_a_picture_that_is_its_draft():
    parts = [b"\x1b", b"[", b"<", b"M", b"5;3", b"\x1b[<0;9;1M", b"\x1b[<32;4;2M", b"\x1b[<0;4;2m", b"\x1b[<65;1;1M",
             b"\x1b[200~", b"\x1b[201~", b"\x1b[2;5R", b"\xf0\x9f", b"\xff", "漢a\u0301 word".encode(), b"\r", b"\t", b"\\",
             UP, DOWN, LEFT, RIGHT, b"\x12", b"\x07", b"\x15", b"\x19", b"\x1by", b"\x17", b"\x1f", b"\x0c", b"\x1b\r", b"\x18", PAUSE]
    dice = random.Random(224)
    for number in range(150):
        keys = [dice.choice(parts) for _ in range(40)]
        if number % 2:
            keys = [key for key in keys if key != b"\r"]
        made = editor(*keys, b"\x1b[201~", b"\x1b[201~", PAUSE, b"\x07", columns=22, lines=8, mouse=True, complete=names,
                      history=["one", "two\nrows"], actions={"editor": lambda: None})
        made.terminal.waits = False
        shots = []
        made.terminal.keys.append(lambda m=made, s=shots: s.append(seen(m)))
        sent = 0
        with pytest.raises(EOFError):
            while True:
                made.read("> ")
                sent += 1
        made._last = None                                                 # drawn from nothing, it is the same
        fresh = editor(columns=22, lines=8)
        fresh.draft, fresh._prompt, fresh._top = made.draft, "> ", made._top
        fresh.draw()
        rows, (_, col) = shots[0]
        drawn, (_, wanted) = seen(fresh)
        assert "\n".join(rows).endswith("\n".join(drawn)) and col == wanted, (keys, rows, drawn)
        assert sent or rows == drawn, (keys, rows, drawn)                 # nothing is left of an earlier drawing
        assert not re.search(r"[\x00-\x08\x0b-\x1f]", made.draft.text)
