"""H223 — a terminal chat that was killed is found again and goes on, on every host Nerva supports.

The program runs in a real terminal (a pseudo-console on Windows) against a real hub on a loopback
port; only the model is a stand-in. ``.github/workflows/h223-terminal-native.yml`` runs this file on
Linux, macOS and Windows and fails on a skipped case.
"""
from __future__ import annotations

import contextlib
import json
import os
import select
import signal
import subprocess
import sys
import threading
import time

import pytest

from agents.cli import open_chats, repl
from agents.core.exec_cache import _start_token
from tests.platform_marks import make_reparse_link, pseudo_terminal_posix
from tests.private_file_permissions import assert_private_file
from tests.terminal_chat_rig import OWNER, Chat, Model, served, until
from tests.test_h224_terminal_interaction import FakeHub, _repl

HOLD = Model.HOLD
LEFT = "ended without closing"


@pytest.fixture(scope="module")
def hub(tmp_path_factory):
    with served(tmp_path_factory.mktemp("h223")) as hub:
        yield hub


@pytest.fixture(autouse=True)
def its_own_conversation(hub):
    """Each test starts where no other has spoken."""
    hub.model.play()
    answer = hub.client.post("/chat", headers=OWNER, json={"message": "/new"})
    assert answer.status_code == 200, answer.text


def files(config):
    folder = config / "nerva" / open_chats.FOLDER
    return sorted(folder.glob("*")) if folder.exists() else []


def said(hub, session):
    answer = hub.client.get(f"/sessions/{session}/view", headers=OWNER)
    assert answer.status_code == 200, answer.text
    return [(turn["role"], turn["content"]) for turn in answer.json()["turns"]]


def test_a_chat_killed_in_its_first_turn_is_offered_and_reads_its_reply_on_to_the_end(hub, tmp_path):
    """The whole of it: killed while the answer is written, with a message waiting behind it."""
    hub.model.play(["The first half, ", HOLD, "and the second."], ["The next answer."])
    with Chat(hub, tmp_path) as chat:
        chat.send("a long question")
        assert hub.model.held.wait(20), chat.screen
        chat.send("typed behind it")
        chat.shows("queued: 1 waiting")
        until(lambda: files(tmp_path) and json.loads(files(tmp_path)[0].read_text())["waiting"] == 1)
        chat.kill()
    (left,) = files(tmp_path)
    kept = left.read_text(encoding="utf-8")
    session = json.loads(kept)["session"]
    assert "question" not in kept and "typed" not in kept
    assert_private_file(left)

    with Chat(hub, tmp_path) as chat:                                     # started as always
        chat.shows(f"a chat here {LEFT}: /switch {session} goes on with it. 1 message(s) typed")
        chat.send(f"/switch {session}")
        chat.shows("the hub is still writing the reply to: a long question")
        hub.model.go.set()
        chat.shows("The first half, and the second.")
        chat.send("and now?")
        chat.shows("The next answer.")
        chat.send("/exit")
        assert chat.leaves() == 0
        assert chat.screen.count("The first half") == 1
    assert files(tmp_path) == []
    # Nothing ran twice, and the message that never left the terminal was not sent by itself.
    assert said(hub, session) == [("user", "a long question"), ("assistant", "The first half, and the second."),
                                  ("user", "and now?"), ("assistant", "The next answer.")]


def test_after_a_kill_between_two_turns_the_chat_resumes_by_its_id_and_is_offered_once(hub, tmp_path):
    hub.model.play(["Noted."], ["The word was heron."])
    with Chat(hub, tmp_path) as chat:
        chat.send("remember the word heron")
        chat.shows("Noted.")
        until(lambda: files(tmp_path))
        chat.kill()
    session = json.loads(files(tmp_path)[0].read_text())["session"]
    with Chat(hub, tmp_path, "-r", session) as chat:
        chat.shows(f"the last chat here {LEFT}")
        chat.send("which word?")
        chat.shows("The word was heron.")
        assert "remember the word heron" in hub.model.asked[-1]
        chat.type("\x04" if os.name != "nt" else "\x1a\r")
        assert chat.leaves() == 0
        chat.shows(f"resume this conversation: nerva chat -i -r {session}")
    with Chat(hub, tmp_path) as chat:                                     # that one was closed
        chat.send("/exit")
        assert chat.leaves() == 0 and LEFT not in chat.screen


def test_a_closed_terminal_window_ends_the_program_and_the_reply_is_there_afterwards(hub, tmp_path):
    hub.model.play(["Written ", HOLD, "while nobody looked."])
    with Chat(hub, tmp_path) as chat:
        chat.send("go on without me")
        assert hub.model.held.wait(20), chat.screen
        until(lambda: files(tmp_path))
        chat.close_window()
        assert chat._ended.is_set(), "the program outlived its terminal"
        assert chat.code != 0                                             # it was not left by a person
    session = json.loads(files(tmp_path)[0].read_text())["session"]
    hub.model.go.set()
    until(lambda: len(said(hub, session)) == 2)
    with Chat(hub, tmp_path, "-r", session) as chat:
        chat.shows("the reply came to: go on without me")
        chat.shows("Written while nobody looked.")
        chat.send("/exit")
        assert chat.leaves() == 0


def test_lines_continue_keys_edit_and_two_ctrl_c_leave_on_this_host(hub, tmp_path):
    hub.model.play(["Two lines came."])
    with Chat(hub, tmp_path) as chat:
        chat.type("never sent")
        chat.shows("never sent")
        chat.type("\x03")
        chat.shows("(draft cleared)" if os.name != "nt" else "press Ctrl+C again")
        assert chat.screen.count("never sent") == 1                       # and it is not drawn again
        chat.send("first\\")
        chat.send("second")
        chat.shows("Two lines came.")
        assert "first\\nsecond" in hub.model.asked[-1] and "never sent" not in hub.model.asked[-1]
        armed = chat.screen.count("press Ctrl+C again")
        for attempt in range(1, 20):                                      # the turn's last step may still be open
            chat.type("\x03")
            until(lambda n=attempt: chat.screen.count("press Ctrl+C again") > armed
                  or chat.screen.count("(nothing to stop") >= n)
            if chat.screen.count("press Ctrl+C again") > armed:
                break
        chat.type("\x03")
        assert chat.leaves() == 0


def test_keys_lists_what_the_line_editor_of_this_terminal_can_do():
    listed = {editor: "\n".join(repl.key_help(editor)) for editor in ("readline", "libedit", "none")}
    assert "Alt+Enter" in listed["readline"] and "Ctrl+X" in listed["readline"]
    for editor in ("libedit", "none"):                                    # macOS's own, and the console of Windows
        assert "Alt+Enter" not in listed[editor] and "Ctrl+X" not in listed[editor]
        assert "\\ and Enter" in listed[editor] and "/edit" in listed[editor]
    assert "Esc Esc" in listed["libedit"] and "Tab / Shift+Tab" in listed["libedit"]
    assert "Esc Esc" not in listed["none"] and "Tab / Shift+Tab" not in listed["none"]


@pseudo_terminal_posix
@pytest.mark.parametrize("number", [signal.SIGTERM, getattr(signal, "SIGHUP", signal.SIGTERM)])
def test_a_program_told_to_end_leaves_the_terminal_as_it_found_it(hub, tmp_path, number):
    """The terminal is a shell's: its settings and its paste mode are as before, whatever ended the chat."""
    import termios

    with Chat(hub, tmp_path, from_a_shell=True) as chat:
        before = chat.modes
        chat.send("hello")
        chat.shows("done")
        assert termios.tcgetattr(chat.terminal._master)[3] != before[3]   # the editor reads key by key
        until(lambda: files(tmp_path))
        pid = json.loads(files(tmp_path)[0].read_text())["pid"]
        os.kill(pid, number)
        chat.shows("resume this conversation: nerva chat -i -r")
        try:
            chat.shows("ENDED")
        except AssertionError:
            with contextlib.suppress(OSError):
                os.kill(pid, signal.SIGABRT)                              # faulthandler writes where each thread is
            time.sleep(2)
            raise AssertionError(f"the program did not end:\n{chat.screen}") from None
        assert termios.tcgetattr(chat.terminal._master) == before
        assert "Traceback" not in chat.screen
        assert chat.text.rfind("\x1b[?2004l") >= chat.text.rfind("\x1b[?2004h")
        assert f"ENDED {128 + number}" in chat.screen
    assert len(files(tmp_path)) == 1                                      # it was cut off, so it is offered


@pseudo_terminal_posix
@pytest.mark.parametrize("how", ["dropped", "elsewhere"])
def test_a_signal_that_does_not_reach_the_open_prompt_still_ends_the_program(tmp_path, monkeypatch, how):
    """Readline drops an exception raised while it calls back into the client, and waits for a key."""
    repl, _hub, _out, err = _repl(tmp_path, monkeypatch, session_id="web_abc")

    def reader(prompt):
        with contextlib.suppress(BaseException):
            os.kill(os.getpid(), signal.SIGTERM)
            time.sleep(5)
        time.sleep(20)
        return ""

    def elsewhere(prompt):
        """The signal reaches another thread, and this one goes on waiting for a key."""
        idle = threading.Thread(target=time.sleep, args=(3,), daemon=True)
        idle.start()
        signal.pthread_kill(idle.ident, signal.SIGTERM)
        select.select([], [], [], 20)
        return ""

    repl._reader = {"dropped": reader, "elsewhere": elsewhere}[how]
    began = time.monotonic()
    assert repl.run() == 128 + signal.SIGTERM
    assert "resume this conversation: nerva chat -i -r web_abc" in err.getvalue()
    assert time.monotonic() - began < 4
    assert signal.getsignal(signal.SIGTERM) is signal.SIG_DFL and signal.set_wakeup_fd(-1) == -1


def test_no_history_keeps_no_file_of_an_open_chat(hub, tmp_path):
    for more in ({"args": ("--no-history",)}, {"NERVA_CHAT_HISTORY": "off"}):
        hub.model.play(["Here."])
        with Chat(hub, tmp_path, *more.pop("args", ()), **more) as chat:
            chat.send("anyone?")
            chat.shows("Here.")
            chat.kill()
        assert files(tmp_path) == [] and not (tmp_path / "nerva" / "chat_history.jsonl").exists()


# ── the file ─────────────────────────────────────────────────────────────────

@pytest.fixture
def ended():
    """The pid and start of a program that ran and is gone."""
    program = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE)
    pid, start = program.pid, _start_token(program.pid)
    program.communicate(b"\n")
    return pid, start


def left(folder, ended, name, session, *, hub="http://hub", at=1.0, **more):
    chat = open_chats.OpenChat(folder, hub)
    chat.path = folder / f"{name:016x}.json"
    chat.row.update(pid=ended[0], start=ended[1])
    chat.note(session, more.pop("waiting", 0))
    chat.path.write_text(json.dumps({**chat.row, "at": at, **more}), encoding="utf-8")
    return chat.path


def test_only_a_chat_of_this_hub_whose_program_is_gone_is_offered_the_newest_first(tmp_path, ended):
    folder = tmp_path / "open_chats"
    left(folder, ended, 1, "old", at=1)
    left(folder, ended, 2, "new", at=9)
    left(folder, ended, 3, "old", at=5)
    left(folder, ended, 4, "other-hub", hub="http://elsewhere", at=10)
    left(folder, ended, 5, "other-computer", host="somewhere-else", at=11)
    alive = open_chats.OpenChat(folder, "http://hub")
    alive.note("still-open")
    reused = left(folder, (os.getpid(), "1"), 6, "pid-came-back", at=2)    # this very pid, another start
    found = open_chats.left_open(folder, "http://hub")
    assert [row["session"] for row in found] == ["new", "old", "pid-came-back"]
    open_chats.forget(found)
    assert alive.path.exists() and not reused.exists()
    assert sorted(json.loads(p.read_text())["session"] for p in folder.glob("*.json")) == [
        "other-computer", "other-hub", "still-open"]


@pytest.mark.parametrize("text", ["", "not json", "[]", "{}", '{"pid": 0}', "[" * 5000, "x" * 5000,
                                  '{"hub":"http://hub","session":"ok","host":"h","start":"","pid":99999999999999,"at":1}',
                                  '{"hub":"http://hub","session":"a b\\u001b[2J","host":"h","start":"","pid":1,"at":1}'])
def test_a_file_that_is_no_such_record_is_passed_over(tmp_path, ended, text):
    folder = tmp_path / "open_chats"
    left(folder, ended, 1, "good")
    (folder / "00000000000000ff.json").write_text(text, encoding="utf-8")
    assert [row["session"] for row in open_chats.left_open(folder, "http://hub")] == ["good"]


def test_a_linked_folder_is_not_followed_and_old_files_do_not_pile_up(tmp_path, ended):
    folder = tmp_path / "open_chats"
    for number in range(30):
        left(folder, ended, number, f"s{number}", at=number)
    for name, at in (("old.tmp", 1), ("now.tmp", time.time())):
        (folder / name).write_text("{", encoding="utf-8")
        os.utime(folder / name, (at, at))
    assert [row["session"] for row in open_chats.left_open(folder, "http://hub")] == [f"s{n}" for n in range(29, 19, -1)]
    assert len(list(folder.glob("*.json"))) == open_chats.KEPT
    assert [path.name for path in folder.glob("*.tmp")] == ["now.tmp"]
    link = tmp_path / "linked" / "open_chats"
    link.parent.mkdir()
    make_reparse_link(link, folder, target_is_directory=True)
    if link.is_symlink():
        assert open_chats.left_open(link, "http://hub") == []
        open_chats.OpenChat(link, "http://hub").note("mine")
        assert len(list(folder.glob("*.json"))) == open_chats.KEPT


def test_a_folder_that_cannot_be_written_never_stops_the_chat(tmp_path, monkeypatch):
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "nerva").write_text("a file, not a folder", encoding="utf-8")
    repl, _hub, _out, err = _repl(tmp_path, monkeypatch, session_id="web_abc", lines=[])
    assert repl.run() == 0
    assert "internal error" not in err.getvalue()


def test_an_internal_error_keeps_the_chat_to_be_offered_and_a_clean_end_does_not(tmp_path, monkeypatch):
    repl, *_ = _repl(tmp_path, monkeypatch, session_id="web_abc")
    with monkeypatch.context() as patch:
        patch.setattr(repl, "step", lambda: 1 / 0)
        assert repl.run() == 1
    (kept,) = files(tmp_path / "config")
    row = json.loads(kept.read_text())
    kept.write_text(json.dumps({**row, "start": "1"}), encoding="utf-8")  # its program is gone
    again, _hub, _out, err = _repl(tmp_path, monkeypatch, lines=[])
    assert again.run() == 0 and "/switch web_abc goes on with it" in err.getvalue()
    assert files(tmp_path / "config") == []


def test_only_the_chats_that_were_named_are_forgotten_when_a_later_one_closes(tmp_path, monkeypatch, ended):
    """A power cut can end more chats at once than one start names."""
    for number in range(5):
        left(tmp_path / "config" / "nerva" / open_chats.FOLDER, ended, number, f"web_{number}",
             hub=FakeHub.base_url, at=number)
    for named in (["web_4", "web_3", "web_2"], ["web_1", "web_0"], []):
        chat, _hub, _out, err = _repl(tmp_path, monkeypatch, lines=[])
        assert chat.run() == 0
        assert [line.split()[7] for line in err.getvalue().splitlines() if LEFT in line] == named


def test_a_turn_that_ends_while_the_chat_closes_notes_nothing_and_does_not_fail(tmp_path, monkeypatch):
    chat, *_ = _repl(tmp_path, monkeypatch, session_id="web_abc")
    chat.offer_left_open()

    class Closing:
        def __enter__(self):
            if chat.open_file is not None:
                chat.open_file.close()
                chat.open_file = None

        def __exit__(self, *_):
            pass

    monkeypatch.setattr(chat, "_lock", Closing())
    chat._note_open()
    assert files(tmp_path / "config") == []


def test_a_reply_another_window_reads_is_left_to_it(tmp_path, monkeypatch):
    turn = {"turn_id": "a" * 32, "session_instance": "i", "question": "q", "attached": True, "done": False}
    hub = FakeHub({("GET", "/chat/stream/live"): {"turns": [turn]}})
    repl, hub, _out, err = _repl(tmp_path, monkeypatch, hub, session_id="web_abc")
    assert repl.go_on_reading() is True and not repl.queue
    assert "another window reads it" in err.getvalue()
    for odd in (None, [], {"turns": "x"}, {"turns": [None, {"turn_id": 3}]}):
        hub.answers[("GET", "/chat/stream/live")] = odd
        assert repl.go_on_reading() is False
