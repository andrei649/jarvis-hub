"""H697: a terminal chat whose conversation was deleted in another window.

The desktop learns of it from the presence watch and from the refused send, and recovers
(``frontend/e2e/routing-consent.spec.ts``). The terminal learns of it from the refusal alone.
It used to take that 404 for a hub without a stream route, send the question a second time
over ``POST /chat``, lose it, and stay bound to the dead conversation for every later line.

A real server serves the hub on loopback, the deletion is the desktop's own route, and the
terminal is ``nerva chat -i``'s own client and keyboard loop. Only the model is a stand-in.
"""
from __future__ import annotations

import asyncio
import contextlib
import io
import queue
import threading

import httpx
import pytest

from agents import web
from agents.cli import repl
from agents.cli.client import HubClient, HubError
from agents.cli.nerva import Context
from tests.test_h177_reconnect_replay import hub  # noqa: F401  (a fixture)
from tests.test_h224_terminal_interaction import _repl

ADMIN = {"X-Admin-Token": "h697-admin"}


class Terminal:
    """``nerva chat -i`` in its own thread; lines are typed, what it prints is read."""

    def __init__(self, base_url, session_id, tmp_path):
        self.sent, self.keys = [], queue.Queue()
        terminal = self

        class Recorded(HubClient):
            def stream(self, path, body=None, **options):
                terminal.sent.append((path, body.get("session_id"), body["message"]))
                return super().stream(path, body, **options)

            def post(self, path, body=None, **options):
                if path == "/chat":
                    terminal.sent.append((path, body.get("session_id"), body["message"]))
                return super().post(path, body, **options)

        self.out, self.err = io.StringIO(), io.StringIO()
        client = Recorded(base_url, timeout=5)
        ctx = Context(environ={"JARVIS_CHAT_HISTORY": "0", "XDG_CONFIG_HOME": str(tmp_path)}, out=self.out, err=self.err,
                      inp=io.StringIO(), client_factory=lambda env: client)
        self.chat = repl.Repl(ctx, session_id=session_id, reader=self._read, history=False)
        self.thread = threading.Thread(target=self.chat.run, daemon=True)
        self.thread.start()

    def _read(self, _prompt):
        line = self.keys.get(timeout=30)
        if line is None:
            raise EOFError
        return line

    async def type(self, line, until):
        self.keys.put(line)
        for _ in range(500):
            if until():
                return
            await asyncio.sleep(0.01)
        pytest.fail(f"after {line!r}: sent {self.sent}, said {self.err.getvalue()!r}")

    async def close(self):
        self.keys.put(None)
        await asyncio.to_thread(self.thread.join, 10)
        assert not self.thread.is_alive()


@pytest.fixture
async def shared(hub, monkeypatch, tmp_path):  # noqa: F811
    """The hub's own conversation, a second one, and a terminal that has the second open."""
    from agents.core import session_archive

    @contextlib.asynccontextmanager
    async def turn_lease(_session, **_):
        yield True

    orch = web.orch
    orch.turn_lease = turn_lease
    orch.autonomy_queue = orch.forget_channel_session = None
    monkeypatch.setattr(web, "ADMIN_TOKEN", ADMIN["X-Admin-Token"])
    monkeypatch.setattr(session_archive, "default_backup_dir", lambda: tmp_path / "backups")
    await orch.memory.new_session("chosen", startup_placeholder=True)
    orch.memory.conversation._save_snapshot("chosen")
    terminal = Terminal(hub.relay.http, "chosen", tmp_path)

    async def delete(name):
        async with httpx.AsyncClient(base_url=hub.relay.http, trust_env=False) as http:
            assert (await http.delete(f"/sessions/{name}?confirm=DELETE")).status_code in (401, 403)
            reply = await http.delete(f"/sessions/{name}?confirm=DELETE", headers=ADMIN)
        assert reply.status_code == 200, reply.text

    hub.terminal, hub.delete = terminal, delete
    yield hub
    if terminal.thread.is_alive():
        await terminal.close()


@pytest.mark.asyncio
async def test_a_conversation_deleted_elsewhere_keeps_the_question_and_sends_it_once_where_the_owner_says(shared):
    terminal, chat = shared.terminal, shared.terminal.chat
    await terminal.type("before the deletion", lambda: "word39" in terminal.out.getvalue() and not chat.running)
    assert shared.calls == 1

    await shared.delete("chosen")
    await terminal.type("ask exactly once", lambda: "is no longer available" in terminal.err.getvalue())
    # one refused request, no second try by another route, and nothing reached the model
    assert terminal.sent[1:] == [("/chat/stream", "chosen", "ask exactly once")]
    assert shared.calls == 1 and chat._stream_ok is True

    # another line and a bare Enter do not go to the dead conversation, nor to another one
    await terminal.type("and this after it", lambda: len(chat.queue) == 2)
    await terminal.type("", terminal.keys.empty)
    await asyncio.sleep(0.1)
    assert len(terminal.sent) == 2 and [item.message for item in chat.queue] == ["ask exactly once", "and this after it"]

    # the owner says where to go on: each waiting message is sent there once, in order
    await terminal.type("/switch new", lambda: shared.calls == 3 and not chat.running)
    assert terminal.sent[2:] == [("/chat/stream", None, "ask exactly once"),
                                 ("/chat/stream", "test_session", "and this after it")]
    assert shared.messages == ["before the deletion", "ask exactly once", "and this after it"]
    assert chat.session_id == "test_session" and not chat.queue
    await terminal.close()
    assert "chat -i -r test_session" in terminal.err.getvalue()


@pytest.mark.asyncio
async def test_a_waiting_question_can_be_dropped_and_leaving_offers_no_dead_conversation(shared):
    terminal, chat = shared.terminal, shared.terminal.chat
    await shared.delete("chosen")
    await terminal.type("never mind", lambda: "is no longer available" in terminal.err.getvalue())
    await terminal.type("/queue clear", lambda: "dropped 1 queued" in terminal.err.getvalue())
    await terminal.close()
    assert shared.calls == 0 and len(terminal.sent) == 1 and not chat.queue
    assert "chat -i -r chosen" not in terminal.err.getvalue()


@pytest.mark.parametrize("while_waiting", ["", "/new", "/agent athena"])
def test_a_waiting_question_keeps_its_preload_skills_through_the_switch(tmp_path, monkeypatch, while_waiting):
    """A selection of preload skills ends with the conversation, and a switch drops what was queued
    with it. The unsent question is not dropped: it goes out once, with the skills it was written
    with. This hub has no stream route, so the refusal comes from ``POST /chat``."""
    gone = HubError(404, "session_not_found")
    chat, hub_calls, _out, err = _repl(tmp_path, monkeypatch, session_id="chosen", skills=["alpha"])
    hub_calls.answers = {("POST", "/chat"): gone, ("GET", "/sessions"): {"sessions": [{"session_id": "other"}]}}
    chat.submit("ask with a skill")
    chat.run_turn(chat.queue.popleft())
    assert chat.gone and [item.message for item in chat.queue] == ["ask with a skill"]
    if while_waiting:
        chat.submit(while_waiting)
    hub_calls.answers[("POST", "/chat")] = {"reply": "ok", "session_id": "other"}
    chat.local("/switch 1")
    chat.release_queue()
    assert not chat.queue_held and chat.skills == [] and "dropped" not in err.getvalue()
    chat.run_turn(chat.queue.popleft())
    assert [body for method, path, body in hub_calls.calls if path == "/chat"] == [
        {"message": "ask with a skill", "session_id": session, "preload_skills": ["alpha"]}
        for session in ("chosen", "other")]
    chat.submit("the next one")
    assert chat.queue[-1].preload_skills == []


def test_a_question_refused_after_the_owner_moved_on_still_goes_out_with_its_skills(tmp_path, monkeypatch):
    chat, hub_calls, _out, err = _repl(tmp_path, monkeypatch, session_id="chosen", skills=["alpha"])

    def refuse_after_the_switch(_body):
        chat.local("/switch new")
        raise HubError(404, "session_not_found")

    hub_calls.answers = {("POST", "/chat"): refuse_after_the_switch}
    chat.submit("ask with a skill")
    chat.run_turn(chat.queue.popleft())
    assert not chat.gone and "Enter sends to the conversation you are in now" in err.getvalue()
    hub_calls.answers[("POST", "/chat")] = {"reply": "ok", "session_id": "other"}
    chat.release_queue()
    chat.run_turn(chat.queue.popleft())
    assert hub_calls.calls[-1][2] == {"message": "ask with a skill", "preload_skills": ["alpha"]}
