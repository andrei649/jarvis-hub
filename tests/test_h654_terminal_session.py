"""H654 — one terminal chat that stays open: replies as they are written, approvals, a Stop, a lost connection.

The program, its terminal, the hub, its tools and the network between them are real; only the model
is a stand-in. The network is a small relay that can drop a connection or stay dead for a while.
"""
from __future__ import annotations

import asyncio
import io
import re
import threading

import pytest

from agents.cli import chat_prompts
from agents.cli.client import HubClient, HubError, HubUnavailable
from agents.core import chat_reconnect, settings_db
from tests.terminal_chat_rig import OWNER, Chat, Model, served, tool, until
from tests.test_h177_reconnect_replay import Relay
from tests.test_h224_terminal_interaction import FakeHub, _repl

HOLD = Model.HOLD
PICKED_UP = "the connection dropped; picking up the same reply (nothing is sent again)"


class Line:
    """The network between the terminal and the hub, run beside the test. ``url`` is what the terminal dials."""

    def __init__(self, hub):
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True)
        self._relay = Relay(int(hub.url.rsplit(":", 1)[1]))

    def _run(self, work):
        return asyncio.run_coroutine_threadsafe(work, self._loop).result(10)

    def __enter__(self):
        self._thread.start()
        self._run(self._relay.__aenter__())
        self.url = self._relay.http
        return self

    def __exit__(self, *_):
        self._run(self._relay.__aexit__())
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(10)
        self._loop.close()

    def down(self, dead: bool = True):
        """Drop what is connected; with *dead*, nothing connects again until ``up``."""
        async def drop():
            self._relay.down = dead
            self._relay.cut()
        self._run(drop())

    def up(self):
        self._relay.down = False


@pytest.fixture(scope="module")
def hub(tmp_path_factory):
    with served(tmp_path_factory.mktemp("h654")) as hub:
        yield hub


@pytest.fixture
def line(hub):
    hub.model.play()
    settings_db.put_category("llm", {"tool_loop_enabled": True})
    assert hub.client.post("/chat", headers=OWNER, json={"message": "/new"}).status_code == 200
    with Line(hub) as line:
        yield line
    hub.client.portal.call(chat_reconnect.cancel)              # a failed test leaves no turn to wait for


def carry_out(hub):
    """The hub's next round of approved work, which comes once a minute."""
    hub.client.portal.call(hub.orch.autonomy.tick)


def test_one_open_chat_streams_picks_a_lost_reply_up_approves_and_stops(hub, line, tmp_path):
    """The acceptance, in one chat that is never left. A local model's words come one by one while
    tools are off, as shipped; the owner turns them on in between."""
    written = hub.folder / "list.txt"
    hub.model.play(["The first line.\nThen the ", HOLD, "second line."],
                   tool("file_write", path=str(written), content="milk"),
                   ["It is on your list."],
                   ["Never ", HOLD, "finished."],
                   ["Still the same chat."])
    settings_db.put_category("llm", {"tool_loop_enabled": False})
    with Chat(line, tmp_path) as chat:
        chat.send("write two lines")
        chat.shows("The first line.")                          # on the screen while the rest is not written
        assert hub.model.held.is_set() and "second" not in chat.screen
        line.down(dead=False)
        chat.shows(PICKED_UP)
        hub.model.go.set()
        assert chat.shows("second line.").count("The first line.") == 1
        assert len(hub.model.asked) == 1                       # the question went out once

        settings_db.put_category("llm", {"tool_loop_enabled": True})
        hub.model.go.clear()
        hub.model.held.clear()
        chat.send("write my list")
        chat.shows("the turn waits for your approval of an action")
        assert not written.exists()
        chat.send("")
        chat.shows("Enter to leave it queued>")
        chat.send("a")
        chat.shows("accepted → approved")
        chat.shows("It is on your list.")                      # the same turn went on with what was done
        assert written.read_text(encoding="utf-8") == "milk"
        assert "queued 1 approval(s)" not in chat.screen       # nothing is left to decide after it
        chat.send("now something long")
        assert hub.model.held.wait(20), chat.screen

        chat.type("\x03")
        chat.shows("Interrupted. Nothing more was done for this message.")
        chat.send("/queue resume")
        chat.send("are you there?")
        assert "finished." not in chat.shows("Still the same chat.")
        assert "write two lines" in hub.model.asked[-1]        # one conversation from the first word on
        chat.send("/exit")
        assert chat.leaves() == 0
    assert not chat_reconnect._live


def test_a_question_answered_while_the_hub_is_away_is_asked_again_when_it_is_back(hub, line, tmp_path):
    hub.model.play(tool("clarify", question="Which colour?", choices=["red", "blue"]), ["Painted."])
    with Chat(line, tmp_path) as chat:
        chat.send("paint it")
        chat.shows("? the turn asks you something")
        chat.send("")
        chat.shows("answer> ")
        line.down()
        chat.send("2")
        chat.shows("the hub cannot be reached; your answer may not have arrived")
        chat.shows("(press Enter to try again)")
        line.up()
        chat.send("")
        chat.shows("Which colour?", times=2)
        chat.shows("answer> ", times=2)
        chat.send("2")
        chat.shows("Painted.")
        assert "blue" in hub.model.asked[-1] and len(hub.model.asked) == 2
        chat.send("/exit")
        assert chat.leaves() == 0


class OpenedAgain(Chat):
    """A chat opened while its turn still waits: its first prompt may already say "(running)"."""

    def shows(self, text, times=1):
        if text.strip() != "nerva>":
            return super().shows(text, times)
        until(lambda: re.search(r"nerva( \(running\))?>", self.screen), said=lambda: self.screen)
        return self.screen


def test_an_approval_outlives_a_lost_line_and_a_killed_terminal(hub, line, tmp_path):
    written, again = hub.folder / "kept.txt", hub.folder / "again.txt"
    hub.model.play(tool("file_write", path=str(written), content="x"), ["Written."],
                   tool("file_write", path=str(again), content="y"))
    with Chat(line, tmp_path) as chat:
        chat.send("write it")
        chat.shows("the turn waits for your approval of an action")
        line.down()
        chat.send("")
        chat.shows("the hub cannot be reached to show 1 approval(s)")
        line.up()
        chat.send("")
        chat.shows("Enter to leave it queued>")
        line.down()
        chat.send("a")
        chat.shows("your decision may not have arrived")
        chat.kill()
    line.up()
    assert not written.exists()
    session = hub.client.get("/sessions", headers=OWNER).json()["sessions"][0]["resume_id"]
    with OpenedAgain(line, tmp_path, "-r", session) as chat:
        chat.shows("the turn waits for your approval of an action")      # it waited for the terminal to come back
        chat.send("")
        chat.shows("Enter to leave it queued>")
        chat.send("a")
        chat.shows("accepted → approved")
        chat.shows("Written.")
        assert written.exists()
        chat.send("write it again")
        chat.shows("the turn waits for your approval of an action", times=2)
        chat.send("")
        chat.shows("Enter to leave it queued>", times=2)
        chat.send("")
        chat.shows("stays queued — `nerva approvals`")
        chat.shows("I paused the tool loop")
        chat.kill()
    assert not again.exists()
    with Chat(line, tmp_path, "-r", session) as chat:          # left queued: offered when the chat is opened again
        chat.shows("! 1 approval(s) asked for in this conversation still wait: press Enter to decide them here")
        chat.send("")
        chat.shows("Enter to leave it queued>")
        chat.send("a")
        chat.shows("accepted → approved")
        carry_out(hub)
        assert again.exists()
        chat.send("/exit")
        assert chat.leaves() == 0
    with Chat(line, tmp_path, "-r", session) as chat:          # decided: not offered again
        chat.send("/sessions")
        chat.shows(session, times=2)
        assert "still wait" not in chat.screen
        chat.send("/exit")
        assert chat.leaves() == 0


# ── what the hub had, although its answer was lost ─────────────────────────────────

AWAY = HubUnavailable("http://hub", "reset", reached=True)
ASKED = {"id": "a" * 32, "kind": "clarify", "question": "Which colour?", "choices": ["red", "blue"]}


def answering(tmp_path, monkeypatch, answers, typed):
    repl, hub, _out, err = _repl(tmp_path, monkeypatch, FakeHub(answers), session_id="sess_1")
    repl.ctx.inp = io.StringIO(typed)
    return repl, hub, err


def test_an_answer_that_had_arrived_is_not_asked_for_twice(tmp_path, monkeypatch):
    path = f"/chat/pending/{ASKED['id']}/answer"
    repl, hub, err = answering(tmp_path, monkeypatch, {("POST", path): AWAY, ("GET", "/chat/pending"): AWAY}, "2\n2\n")
    repl.asks.append(("question", ASKED, "sess_1"))
    repl.answer_asks()
    repl.answer_asks()                                         # still away: it cannot know, so it asks
    assert err.getvalue().count("Which colour?") == 2 and err.getvalue().count("may not have arrived") == 2
    assert "declined" not in err.getvalue() and len(repl.asks) == 1
    hub.answers[("GET", "/chat/pending")] = {"questions": []}
    repl.answer_asks()
    assert "the question is no longer waiting" in err.getvalue() and not repl.asks
    assert [call for call in hub.calls if call[0] == "POST"] == [("POST", path, {"answer": "2"})] * 2


def test_a_key_whose_storing_nobody_confirmed_is_not_said_to_be_refused(tmp_path, monkeypatch):
    asked = {"id": "b" * 32, "kind": "secret", "name": "WEATHER_API_KEY", "question": "for the forecast"}
    repl, hub, err = answering(tmp_path, monkeypatch, {("POST", "/api/secrets/broker"): AWAY}, "")
    repl.ctx.secret_reader = lambda _prompt: "sunny-value"
    repl.asks.append(("question", asked, "sess_1"))
    repl.answer_asks()
    assert "the value of WEATHER_API_KEY may not have arrived" in err.getvalue()
    assert "refused" not in err.getvalue() and "sunny-value" not in err.getvalue()
    assert len(repl.asks) == 1 and "sunny-value" not in repr(repl.asks)
    assert not any("cancel" in str(call[2]) for call in hub.calls)          # the turn still waits for it


def test_a_decision_nobody_confirmed_is_offered_again_only_while_the_card_waits(tmp_path, monkeypatch):
    card = {"id": 7, "title": "write", "kind": "tool.file_write", "asked_in_chat": "sess_1"}
    repl, hub, err = answering(tmp_path, monkeypatch, {("GET", "/autonomy/approvals"): {"pending": [card]},
                                                       ("POST", "/autonomy/tasks/7/decision"): AWAY}, "a\n")
    repl.asks.append(("approvals", [7], None))
    repl.answer_asks()
    assert "#7: the hub cannot be reached; your decision may not have arrived" in err.getvalue()
    assert "it stays queued" not in err.getvalue()
    repl._offer_approvals("sess_1", 0)                         # it is being asked here already
    assert list(repl.asks) == [("approvals", [7], None)]
    hub.answers[("GET", "/autonomy/approvals")] = {"pending": []}
    repl.answer_asks()
    assert "#7 no longer waits for a decision" in err.getvalue()
    assert not repl.asks and sum(call[0] == "POST" for call in hub.calls) == 1


def test_a_card_behind_a_hundred_others_is_offered_and_not_said_to_be_decided(tmp_path, monkeypatch):
    """The plain list ends after a hundred cards. The longer one also has those put off, which are decided here."""
    put_off = {"id": 3, "status": "deferred", "asked_in_chat": "sess_1"}
    card = {"id": 107, "status": "blocked", "title": "write", "kind": "tool.file_write", "asked_in_chat": "sess_1"}
    repl, hub, err = answering(tmp_path, monkeypatch, {}, "\n")
    monkeypatch.setattr(hub, "get", lambda path: {"pending": [put_off, card] if "postponed=true" in path else [put_off]})
    repl._offer_approvals("sess_1", 0)
    assert list(repl.asks) == [("approvals", [107], None)]
    repl.asks[0] = ("approvals", [3, 107], None)
    repl.answer_asks()
    assert "#3 no longer waits for a decision" in err.getvalue()
    assert "#107 no longer waits" not in err.getvalue() and "#107 stays queued" in err.getvalue()


def test_an_approval_is_offered_also_while_another_window_reads_the_reply(tmp_path, monkeypatch):
    turn = {"turn_id": "c" * 32, "session_instance": "one", "attached": True}
    repl, _hub, err = answering(tmp_path, monkeypatch, {
        ("GET", "/chat/stream/live"): {"turns": [turn]},
        ("GET", "/autonomy/approvals"): {"pending": [{"id": 7, "asked_in_chat": "sess_1"}]}}, "")
    assert repl.go_on_reading() is True
    until(lambda: repl.asks)
    assert list(repl.asks) == [("approvals", [7], None)] and "another window reads it" in err.getvalue()


def test_a_single_question_names_the_cards_it_could_not_show_any_more(tmp_path, monkeypatch):
    repl, _hub, err = answering(tmp_path, monkeypatch, {
        ("GET", "/autonomy/approvals"): {"pending": [{"id": 7}, {"id": 8}]},
        ("POST", "/autonomy/tasks/7/decision"): AWAY}, "a\na\n")
    chat_prompts.decide_queued(repl.ctx, [7, 8])
    assert "1 more approval(s) not shown" in err.getvalue()


def test_a_hub_that_cannot_keep_keys_is_not_called_out_of_reach(tmp_path, monkeypatch):
    asked = {"id": "b" * 32, "kind": "secret", "name": "WEATHER_API_KEY", "question": "for the forecast"}
    repl, hub, err = answering(tmp_path, monkeypatch, {
        ("POST", "/api/secrets/broker"): HubError(503, "secret broker not available")}, "")
    repl.ctx.secret_reader = lambda _prompt: "sunny-value"
    repl.asks.append(("question", asked, "sess_1"))
    repl.answer_asks()
    assert "not stored: the hub refused (HTTP 503)" in err.getvalue() and not repl.asks
    assert any(call[2] == {"cancel": True} for call in hub.calls)               # the turn goes on without it


def test_an_approval_of_another_conversation_or_for_another_person_is_not_offered(tmp_path, monkeypatch):
    rows = [{"id": 7, "asked_in_chat": "sess_2"}, {"id": 8, "asked_in_chat": None}, {"id": 9}, {"id": "10", "asked_in_chat": "sess_1"}]
    repl, hub, err = answering(tmp_path, monkeypatch, {("GET", "/autonomy/approvals"): {"pending": rows}}, "")
    for answer in ({"pending": rows}, {"pending": "x"}, None, HubError(403, "admin only"), AWAY):
        hub.answers[("GET", "/autonomy/approvals")] = answer
        repl._offer_approvals("sess_1", 0)
    hub.answers[("GET", "/autonomy/approvals")] = {"pending": [{"id": 7, "asked_in_chat": "sess_1"}]}
    repl._offer_approvals("sess_1", 1)                         # the person went to another conversation meanwhile
    assert not repl.asks and err.getvalue() == ""


def test_a_terminal_without_the_owners_sign_in_does_not_ask_the_hub_for_cards(tmp_path, monkeypatch):
    repl, _hub, err = answering(tmp_path, monkeypatch, {}, "")
    asked = []
    for url, admin, listed in (("http://127.0.0.1:1", None, 0), ("http://hub.example", "owner", 0),
                               ("http://127.0.0.1:1", "owner", 1)):
        client = HubClient(url, admin_token=admin, user_token="guest")
        monkeypatch.setattr(client, "get", asked.append)
        monkeypatch.setattr(repl.ctx, "client", lambda client=client: client)
        repl._offer_approvals("sess_1", 0)
        assert len(asked) == listed, url
    assert err.getvalue() == ""


def test_a_question_is_still_seen_after_the_hub_asked_for_fewer_requests(tmp_path, monkeypatch):
    replies = iter([HubError(429, "slow down"), {"questions": [ASKED]}])
    repl, hub, err = answering(tmp_path, monkeypatch, {}, "")
    monkeypatch.setattr(hub, "get", lambda _path: _next(replies))

    class Clock:
        waits = []

        def wait(self, seconds):
            self.waits.append(seconds)
            return bool(repl.asks) or len(self.waits) > 5
    repl._watch_questions(hub, "sess_1", "sess_1", Clock())
    assert list(repl.asks) == [("question", ASKED, "sess_1")]
    assert Clock.waits[:2] == [chat_prompts.POLL_SECONDS, 10.0]


def _next(replies):
    answer = next(replies)
    if isinstance(answer, Exception):
        raise answer
    return answer
