"""H225 — a message that waits in the terminal chat is edited where it stands, and what an external
editor saved is what is sent.

The first test runs the program in a real terminal on a real hub; the others drive the same ``Repl``
with its worker running and a hub that answers when the test lets it.
"""
from __future__ import annotations

import json
import sys
import threading

import pytest

from agents.cli import repl as R
from tests.terminal_chat_rig import OWNER, Chat, Model, served, until
from tests.test_h224_terminal_interaction import FakeHub, FakeReadline, _repl

HOLD = Model.HOLD


@pytest.fixture(scope="module")
def hub(tmp_path_factory):
    with served(tmp_path_factory.mktemp("h225")) as hub:
        yield hub


def an_editor(folder, body):
    """``$EDITOR`` for a test: a program that gets the file's path as its last argument."""
    script = folder / "editor.py"
    script.write_text("import pathlib, sys\npath = pathlib.Path(sys.argv[1])\n" + body, encoding="utf-8")
    return f'"{sys.executable}" "{script}"'


def asked(hub, session):
    view = hub.client.get(f"/sessions/{session}/view", headers=OWNER).json()
    return [turn["content"] for turn in view["turns"] if turn["role"] == "user"]


def test_a_waiting_message_changed_in_the_editor_is_sent_in_its_own_place(hub, tmp_path):
    """Three messages wait; the second goes through the editor while the first of them is sent."""
    editor = an_editor(tmp_path, "path.write_text(path.read_text(encoding='utf-8') + ' and\\nthe jam', encoding='utf-8')\n")
    hub.model.play(["The first ", HOLD, "is done."], ["Second is done."], ["Third is done."], ["Fourth is done."])
    with Chat(hub, tmp_path, "--no-history", EDITOR=editor) as chat:
        chat.send("/new")
        chat.shows("new conversation")
        chat.send("buy milk")
        assert hub.model.held.wait(20), chat.screen
        for number, line in enumerate(("buy bread", "buy buter", "buy tea"), 1):
            chat.send(line)
            chat.shows(f"queued: {number} waiting")
        chat.send("/queue edit 2")
        chat.shows("message 2 is in your draft")
        chat.shows("> buy buter")
        chat.type("\x7f\x7fter")
        chat.type("\x18\x05")                                             # Ctrl+X Ctrl+E
        chat.shows("the jam")
        hub.model.go.set()
        chat.shows("Second is done.")                                     # what stood before it goes on its own
        until(lambda: len(hub.model.asked) == 2)
        assert "Third is done." not in chat.screen, "the message being edited was sent"
        chat.send("")
        chat.shows("(message 1 is changed and keeps its place)")
        chat.shows("Fourth is done.")
        chat.send("/exit")
        assert chat.leaves() == 0
        session = chat.screen.split("nerva chat -i -r ")[1].split()[0]
    assert asked(hub, session) == ["buy milk", "buy bread", "buy butter and\nthe jam", "buy tea"]


@pytest.fixture
def busy(tmp_path, monkeypatch):
    """A chat whose first turn runs until ``go`` and that has three messages waiting."""
    sent, go = [], threading.Event()

    def chat(body):
        sent.append(body)
        if body["message"] == "zero":
            go.wait(10)
        return {"reply": "ok"}

    repl, _hub, _out, err = _repl(tmp_path, monkeypatch, FakeHub({("POST", "/chat"): chat}),
                                  readline_module=FakeReadline())
    worker = threading.Thread(target=repl._work, daemon=True)
    worker.start()
    repl.submit("zero")
    until(lambda: sent)
    for text in ("one", "two", "three"):
        repl.submit(text)
    repl.go, repl.sent = go, lambda: [body["message"] for body in sent]
    repl.bodies, repl.said = sent, err.getvalue
    yield repl
    go.set()
    with repl._wake:
        repl.stopped = True
        repl._wake.notify_all()
    worker.join(5)
    assert not worker.is_alive()


def types(repl, line):
    repl._reader = lambda prompt: line
    if line is KeyboardInterrupt:
        def reader(prompt):
            repl._draft_at_interrupt = repl._prefill
            raise KeyboardInterrupt
        repl._reader = reader
    assert repl.step()


def drained(repl, *expected):
    until(lambda: len(repl.sent()) == len(expected) or repl.stopped, said=repl.said)
    assert repl.sent() == list(expected)


def test_enter_saves_the_edit_in_its_place_and_what_is_behind_waits_for_it(busy):
    types(busy, "/queue edit 2")
    assert busy._prefill == "two"
    busy.go.set()
    drained(busy, "zero", "one")
    until(lambda: not busy.running)
    assert [item.message for item in busy.queue] == ["two", "three"]
    types(busy, "two, better")
    drained(busy, "zero", "one", "two, better", "three")


@pytest.mark.parametrize("ended,said", [
    (KeyboardInterrupt, "(message 2 is as it was)"),
    ("", "an empty message is not saved"),
    ("/where", "(message 2 is as it was)"),
])
def test_an_edit_that_is_not_saved_leaves_the_message_as_it_was(busy, ended, said):
    types(busy, "/queue edit 2")
    types(busy, ended)
    assert busy.editing is None and said in busy.said()
    assert ("POST", "/chat/interrupt") not in {call[:2] for call in busy.ctx.client().calls}, "the edit ended, not the turn"
    busy.go.set()
    drained(busy, "zero", "one", "two", "three")


def test_a_second_edit_puts_the_first_message_back(busy):
    types(busy, "/queue edit 1")
    types(busy, "/queue edit 3")
    types(busy, "three, better")
    busy.go.set()
    drained(busy, "zero", "one", "two", "three, better")


def test_new_words_on_the_line_change_a_message_at_once(busy):
    types(busy, "/queue edit 2 two in one go")
    assert busy.editing is None and busy._prefill == ""
    busy.go.set()
    drained(busy, "zero", "one", "two in one go", "three")


def test_an_edited_message_keeps_its_skills_and_images(tmp_path, monkeypatch):
    repl, _hub, _out, _err = _repl(tmp_path, monkeypatch, readline_module=FakeReadline(), skills=["alpha"])
    repl.running = True
    repl.submit("with a skill")
    repl.staged_images = ["/tmp/a.png"]
    repl.submit("with a picture")
    repl.staged_images = ["/tmp/later.png"]
    for number, text in ((1, "with the skill"), (2, "with the picture")):
        types(repl, f"/queue edit {number}")
        types(repl, text)
    first, second = repl.queue
    assert (first.message, first.preload_skills, first.images) == ("with the skill", ["alpha"], [])
    assert (second.message, second.preload_skills, second.images) == ("with the picture", [], ["/tmp/a.png"])
    assert repl.staged_images == ["/tmp/later.png"], "what was attached to the next message stays with it"


def test_messages_held_after_a_stop_are_not_sent_while_one_is_edited(busy):
    busy.queue_held = True
    busy.go.set()
    until(lambda: not busy.running)
    types(busy, "/queue edit 2")
    assert busy.queue_held and busy.sent() == ["zero"]
    types(busy, "two, better")
    drained(busy, "zero", "one", "two, better", "three")


def test_a_message_too_long_to_send_stays_in_the_draft_as_that_messages_edit(busy, monkeypatch):
    monkeypatch.setattr("agents.cli.nerva.CHAT_MAX_CHARS", 20)
    types(busy, "/queue edit 1")
    types(busy, "x" * 21)
    assert busy._prefill == "x" * 21 and busy.editing is busy.queue[0] and busy.queue[0].message == "one"
    types(busy, "x" * 20)
    busy.go.set()
    drained(busy, "zero", "x" * 20, "two", "three")


def test_a_waiting_message_turned_into_guidance_goes_to_the_turn_that_runs(busy):
    busy.ctx.client().answers[("POST", "/chat/steer")] = {"pending": 1}
    busy.inflight["session_id"] = "sess_1"
    types(busy, "/queue edit 1")
    types(busy, "/steer shorter please")
    assert ("POST", "/chat/steer", {"session_id": "sess_1", "message": "shorter please"}) in busy.ctx.client().calls
    busy.go.set()
    drained(busy, "zero", "two", "three")


def test_a_message_that_no_longer_waits_is_sent_as_a_new_one(busy):
    types(busy, "/queue edit 1")
    with busy._wake:
        busy.queue.popleft()
    types(busy, "one, better")
    busy.go.set()
    drained(busy, "zero", "two", "three", "one, better")


def test_a_terminal_without_a_line_editor_opens_the_waiting_message_in_the_editor(tmp_path, monkeypatch):
    saved = an_editor(tmp_path, "assert path.read_text(encoding='utf-8') == 'secnod'\n"
                                "path.write_text('second', encoding='utf-8')\n")
    repl, *_ = _repl(tmp_path, monkeypatch, environ={"EDITOR": saved})
    repl.running = True
    repl.submit("first")
    repl.submit("secnod")
    repl.local("/queue edit 2")
    assert [item.message for item in repl.queue] == ["first", "second"] and repl.editing is None
    repl.ctx.environ["EDITOR"] = an_editor(tmp_path, "sys.exit(3)\n")
    repl.local("/queue edit 2")
    assert [item.message for item in repl.queue] == ["first", "second"] and repl.editing is None


def test_a_failed_editor_gives_the_draft_back(tmp_path, monkeypatch):
    repl, _hub, _out, err = _repl(tmp_path, monkeypatch, readline_module=FakeReadline(),
                                  environ={"EDITOR": an_editor(tmp_path, "sys.exit(3)\n")})
    repl.local("/edit half a thought")
    assert repl._prefill == "half a thought" and "editor exited 3" in err.getvalue()


def test_the_list_and_the_keys_say_how(busy):
    types(busy, "/queue")
    assert "  2. two" in busy.said()
    assert "edit N" in R.LOCAL_COMMANDS["/queue"]
    assert json.dumps(busy.sent()) == '["zero"]'
