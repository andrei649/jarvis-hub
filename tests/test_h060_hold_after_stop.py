"""H060 — after Stop, what a person writes waits on the hub and is sent once, when they say so.

The doors are the real ones: ``POST /chat``, ``POST /chat/stream``, ``POST /chat/interrupt``,
``/chat/held`` and Telegram (``TelegramChannel`` → ``Gateway`` → ``channel_handler``), over a real
orchestrator with real checkpoints and transcripts. Only the model and Telegram's HTTP API are
stand-ins. A restart is a second orchestrator on the same files.
"""
import asyncio
import io
import json
import threading
import types

import httpx
import pytest

import agents.web as web
from agents.cli import repl as repl_module
from agents.cli.client import HubError, HubUnavailable
from agents.cli.nerva import Context, main
from agents.cli.repl import Repl
from agents.core import chat_reconnect as relay
from agents.core import code_interruptions, estop, held_input
from agents.core.channels.chat_lanes import ChatLanes
from agents.core.orchestrator import Orchestrator
from agents.core.security import store_seal
from agents.core.security.anchor import IntentLog
from tests.test_h026_skill_bundles import _hub
from tests.test_h064_lifecycle_commands import Telegram, rig, users  # noqa: F401 - rig is a fixture
from tests.test_h140_reattach_after_reload import instance_of, send_then_lose_the_page

SID, LONG = "s", "LONG question"
OWNER, GUEST = {"X-Admin-Token": "owner-secret"}, {"X-User-Token": "guest-secret"}


class Hub:
    """One hub, its model (``LONG`` is answered only once it is let go) and its HTTP door."""

    def __init__(self, rig):
        self.tmp, self.patch, self.asked = rig.tmp, rig.monkeypatch, []
        self.patch.setenv("JARVIS_ADMIN_TOKEN", "owner-secret")
        self.patch.setenv("JARVIS_USER_TOKEN", "guest-secret")
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=web.app, client=("192.0.2.10", 4000)),
                                        base_url="http://localhost")
        self.serve(rig.orch)

    def serve(self, orch):
        self.orch, self.running, self.finish = orch, asyncio.Event(), asyncio.Event()
        orch._turn_lease_max_wait = 5
        orch.intent_log = IntentLog(self.tmp / "intent.json", secret_key="k")
        backend = orch.llm_router.select_backend("athena", "")[0]

        async def generate(model, prompt, system="", max_tokens=0, temperature=0):
            asked = [turn.content for turn in orch.memory.conversation.sessions[orch.session_id] if turn.role == "user"][-1]
            assert asked in prompt
            self.asked.append(asked)
            if asked == LONG:
                self.running.set()
                await self.finish.wait()
            return "answer"

        backend.generate = generate
        self.patch.setattr(web, "orch", orch)

    def restart(self):
        """The hub process ends and another starts on the same files."""
        self.orch.checkpoints.close()
        orch, _ = _hub(self.tmp, self.patch)
        orch._complete_llm_turn = types.MethodType(Orchestrator._complete_llm_turn, orch)
        orch._telegram_owner_settings = lambda: {"autonomy.owner_chat_id": "", "autonomy.owner_user_ids": [42]}
        self.patch.setattr(held_input, "RUN", "another-process")
        held_input._unsaved.clear()
        held_input._stopped_at.clear()
        self.serve(orch)

    async def post(self, path, body, turn=None, who=OWNER):
        headers = {**who, **({"X-Nerva-Turn-Id": turn} if turn else {})}
        return await asyncio.wait_for(self.client.post(path, headers=headers, json=body), 8)

    async def say(self, text, *, session=SID, turn=None, who=OWNER, **more):
        answer = await self.post("/chat", {"message": text, "session_id": session, **more}, turn, who)
        assert answer.status_code == 200, answer.text
        return answer.json()

    async def held(self, session=SID, who=OWNER):
        answer = await self.client.get("/chat/held", params={"session_id": session}, headers=who)
        assert answer.status_code == 200, answer.text
        return answer.json()

    async def stop(self, **named):
        return (await self.post("/chat/interrupt", {"hold": True, **named})).json()

    async def begin(self, text=LONG, turn="1" * 32, who=OWNER):
        task = asyncio.create_task(self.say(text, turn=turn, who=who))
        await asyncio.wait_for(self.running.wait(), 4)
        return task

    async def paused(self):
        """A chat whose reply was stopped."""
        task = await self.begin()
        assert (await self.stop(turn_id="1" * 32)) == {"ok": True, "interrupted": 1, "held": True}
        assert (await task)["reply"].startswith("Interrupted")


@pytest.fixture
async def hub(rig):  # noqa: F811 - the imported fixture
    hub = Hub(rig)
    rig.monkeypatch.setattr(estop, "SENTINEL", rig.tmp / "estop", raising=False)
    engaged = {"state": None}
    rig.monkeypatch.setattr(estop, "engage", lambda reason=None: engaged.update(state={"reason": reason}))
    rig.monkeypatch.setattr(estop, "disengage", lambda: engaged.update(state=None) is None)
    rig.monkeypatch.setattr(estop, "get_state", lambda: engaged["state"])
    hub.engaged = engaged
    yield hub
    hub.finish.set()
    await relay.cancel()
    await hub.client.aclose()
    held_input._unsaved.clear()
    held_input._stopped_at.clear()
    if hub.orch is not rig.orch:
        hub.orch.checkpoints.close()


@pytest.fixture
async def telegram(hub, rig):  # noqa: F811
    door = Telegram(rig)
    door.channel._lanes = ChatLanes(name="telegram")          # as while its poll loop runs
    yield door
    await door.close()


async def press_stop(telegram, *, user=42, chat=42):
    """``/stop`` as the poll loop hands it over: nothing waits for the chat's running turn."""
    telegram.received += 1
    await telegram.channel._handle_update({"message": {
        "message_id": 900 + telegram.received, "from": {"id": user},
        "chat": {"id": chat, "type": "private" if chat > 0 else "group"}, "text": "/stop"}})


def texts(shown):
    return [(item["number"], item["text"], item["state"]) for item in shown["items"]]


# ── the acceptance sentence ──────────────────────────────────────────────────


async def test_a_turn_stopped_while_disconnected_holds_later_input_and_each_message_is_sent_once(hub):
    await send_then_lose_the_page(hub, message=LONG, frames=1, session=SID, **OWNER)
    await asyncio.wait_for(hub.running.wait(), 4)
    # Written while the reply still ran: it waits behind that turn on the hub.
    behind = asyncio.create_task(hub.say("first follow-up", turn="2" * 32))
    await asyncio.sleep(0.05)
    assert await hub.stop(turn_id="a" * 32) == {"ok": True, "interrupted": 1, "held": True}
    first = await behind
    assert first["reply"].startswith("Held, not sent (#1).") and first["held"]["state"] == "held"
    # Written after Stop, from another window, over the stream door.
    answer = await hub.post("/chat/stream", {"message": "second follow-up", "session_id": SID}, "3" * 32)
    end = json.loads(answer.text.strip().split("\n\n")[-1].removeprefix("data: "))
    assert end["type"] == "end" and end["held"] == {
        "state": "held", "id": end["held"]["id"], "number": 2, "waiting": 2}
    assert len(hub.asked) == 1, "neither follow-up reached the model"

    hub.restart()
    shown = await hub.held()
    assert shown["paused"] is True
    assert texts(shown) == [(1, "first follow-up", "held"), (2, "second follow-up", "held")]

    # Two windows send the same one at the same time; the other keeps waiting.
    chosen = {"message": "second follow-up", "held_id": end["held"]["id"]}
    replies = await asyncio.gather(hub.say(**{"text": chosen["message"], "held_id": chosen["held_id"]}, turn="4" * 32),
                                   hub.say(**{"text": chosen["message"], "held_id": chosen["held_id"]}, turn="5" * 32))
    ran = [reply for reply in replies if "held" not in reply]
    told, = [reply for reply in replies if "held" in reply]
    assert len(ran) == 1 and ran[0]["reply"].endswith("answer")
    assert told["held"]["state"] == "already_sent" and "Nothing was sent again" in told["reply"]
    assert hub.asked == [LONG, "second follow-up"]
    assert await users(hub.orch, SID) == [LONG, "second follow-up"]
    shown = await hub.held()
    assert shown["paused"] is True and texts(shown) == [(1, "first follow-up", "held")]
    assert (await hub.say("a third"))["held"]["number"] == 3, "the chat stays paused while one waits"


async def test_stop_works_from_telegram_and_a_message_it_held_is_sent_once(hub, telegram):
    running = asyncio.create_task(telegram.say(LONG))
    await asyncio.wait_for(hub.running.wait(), 4)
    session, = hub.orch._channel_sessions.values()

    await press_stop(telegram)
    await asyncio.wait_for(running, 4)              # nothing let the model go: only the stop ended it
    said = "\n".join(words for _, words in telegram.shown.values())
    assert hub.engaged["state"] and "The reply being written in this chat was stopped" in said
    assert "Stopped. A step that was already running may still finish." in said

    disturbed = []
    hub.patch.setattr(code_interruptions, "interrupt", lambda session: disturbed.append(session))
    assert (await telegram.say("later")).startswith("Held, not sent (#1).")
    assert disturbed == [], "a message that waits stops no running step"
    assert (await telegram.say("and this")).startswith("Held, not sent (#2).")
    assert len(hub.asked) == 1
    listed = await telegram.say("/queue")
    assert "#1 later" in listed and "#2 and this" in listed and "paused" in listed
    # The owner's web window and the chat see one list.
    assert texts(await hub.held(session)) == [(1, "later", "held"), (2, "and this", "held")]

    assert (await telegram.say("/queue send 1")).endswith("answer")
    assert "already sent" in await telegram.say("/queue send 1")
    assert await users(hub.orch, session) == [LONG, "later"] and len(hub.asked) == 2
    assert texts(await hub.held(session)) == [(2, "and this", "held")]

    # /resume is explicit: new messages run, and what waits is still the owner's choice.
    lifted = await telegram.say("/resume")
    assert "New messages in this chat run again. 1 still waits unsent" in lifted and hub.engaged["state"] is None
    assert (await telegram.say("a new one")).endswith("answer")
    assert texts(await hub.held(session)) == [(2, "and this", "held")]


async def test_a_message_held_in_telegram_is_sent_from_the_web_after_a_restart_and_only_once(hub, telegram):
    running = asyncio.create_task(telegram.say(LONG))
    await asyncio.wait_for(hub.running.wait(), 4)
    await press_stop(telegram)
    await asyncio.wait_for(running, 4)
    await telegram.say("from the phone")
    session, = hub.orch._channel_sessions.values()
    hub.restart()
    assert (await hub.say("/queue send 1", session=session))["reply"].endswith("answer")
    assert await users(hub.orch, session) == [LONG, "from the phone"]
    assert "already sent" in (await hub.say("/queue send 1", session=session))["reply"]
    assert (await hub.held(session))["paused"] is False, "nothing waits any more, so the chat goes on"


async def test_a_message_written_just_before_stop_and_not_yet_running_is_held_too(hub, telegram):
    """Two quick messages: the stop overtakes the first one's way to its turn."""
    async def slow(*args, **kwargs):
        await gate.wait()
        return await original(*args, **kwargs)

    from agents.core.channels.session_lifecycle import lifecycle

    gate, service = asyncio.Event(), lifecycle(hub.orch)
    original = service.run
    service.run = slow
    first = asyncio.create_task(telegram.say("do the thing"))
    await asyncio.sleep(0.02)
    service.run = original
    await press_stop(telegram)
    await asyncio.sleep(0.05)
    gate.set()
    assert "Held, not sent (#1)." in await first
    assert hub.asked == []
    # What comes after a stop that ended nothing is not held: the chat keeps working.


async def test_in_a_group_the_owners_stop_pauses_the_owner_and_a_new_conversation_is_not_paused(hub, telegram):
    group = {"chat": -500, "kind": "group"}
    running = asyncio.create_task(telegram.say(LONG, **group))
    await asyncio.wait_for(hub.running.wait(), 4)
    await press_stop(telegram, user=7, chat=-500)
    await asyncio.sleep(0.05)
    assert hub.engaged["state"] is None and not running.done(), "a member cannot stop the owner's hub"
    await press_stop(telegram, chat=-500)
    await asyncio.wait_for(running, 4)
    assert (await telegram.say("a member asks", owner=False, **group)).endswith("answer")
    assert "Held, not sent (#1)." in await telegram.say("the owner writes", **group)
    await telegram.say("/new", **group)
    assert (await telegram.say("a fresh start", **group)).endswith("answer")
    assert "#1 the owner writes" in await telegram.say("/queue", **group), "nothing the owner wrote is lost"
    assert (await telegram.say("/queue send 1", **group)).endswith("answer")
    current, = hub.orch._channel_sessions.values()
    assert await users(hub.orch, current) == ["a fresh start", "the owner writes"]


async def test_a_chat_where_a_message_waits_is_not_reset_by_time(hub, telegram):
    clock, chosen = {"now": 1_800_000_000.0}, hub.orch.get_setting
    hub.orch._session_clock = lambda: clock["now"]
    hub.orch.get_setting = lambda key, default=None: (
        {"sessions.reset_mode": "idle", "sessions.idle_minutes": 10}.get(key) or chosen(key, default))
    running = asyncio.create_task(telegram.say(LONG))
    await asyncio.wait_for(hub.running.wait(), 4)
    await press_stop(telegram)
    await asyncio.wait_for(running, 4)
    await telegram.say("still to send")
    from agents.core.channels.session_lifecycle import lifecycle

    for _ in range(2):                                # the sweep, then the owner's next message
        clock["now"] += 3600
        assert (await lifecycle(hub.orch).expire())["rotated"] == 0
    assert (await telegram.say("/queue send 1")).endswith("answer")
    clock["now"] += 3600
    assert (await lifecycle(hub.orch).expire())["rotated"] == 1, "nothing waits any more"


# ── exactly once, in every failure ───────────────────────────────────────────


async def test_a_retry_after_a_lost_answer_gets_the_first_receipt(hub):
    await hub.paused()
    first = await hub.say("only one", turn="7" * 32)
    again = await hub.say("only one", turn="7" * 32)
    assert first["held"]["id"] == again["held"]["id"] and again["held"]["state"] == "already_held"
    assert texts(await hub.held()) == [(1, "only one", "held")]
    await hub.say("only one", held_id=first["held"]["id"])
    late = await hub.say("only one", turn="7" * 32)       # the first request once more, much later
    assert late["held"]["state"] == "already_sent" and len(hub.asked) == 2


async def test_a_sent_message_whose_reply_was_cut_off_reads_as_unconfirmed_and_is_not_sent_again(hub):
    await hub.paused()
    ident = (await hub.say(LONG))["held"]["id"]
    hub.running.clear()
    task = asyncio.create_task(hub.say(LONG, held_id=ident))
    await asyncio.wait_for(hub.running.wait(), 4)
    assert (await hub.held())["items"] == [], "it is being answered"
    task.cancel()                                          # the hub goes down in the middle
    await asyncio.gather(task, return_exceptions=True)
    hub.restart()
    assert texts(await hub.held()) == [(1, LONG, "unconfirmed")]
    asked = len(hub.asked)
    told = await hub.say(LONG, held_id=ident)
    assert told["held"]["state"] == "unconfirmed" and "may have had effects" in told["reply"]
    assert len(hub.asked) == asked
    dropped = (await hub.post(f"/chat/held/{ident}/drop", {"session_id": SID})).json()
    assert dropped["ok"] is True and dropped["items"] == []


@pytest.mark.parametrize("hold", [True, False])
@pytest.mark.parametrize("door", ["/chat", "/chat/stream"])
async def test_a_stop_before_the_sent_message_began_leaves_it_waiting_and_the_chat_paused(hub, door, hold):
    """The message is claimed, and the Stop comes before the model or the transcript got it. An
    older client's Stop asks for no pause: the one from before the message was sent stays."""
    await hub.paused()
    ident = (await hub.say("keep me"))["held"]["id"]
    claimed, original = asyncio.Event(), web._bind_status_scope

    async def slow(*args):
        claimed.set()
        await asyncio.Event().wait()

    hub.patch.setattr(web, "_bind_status_scope", slow)
    send = {"message": "keep me", "held_id": ident, "session_id": SID}
    task = asyncio.create_task(hub.post(door, send, "5" * 32))
    await asyncio.wait_for(claimed.wait(), 4)
    assert (await hub.stop(turn_id="5" * 32, hold=hold))["interrupted"] == 1
    assert "Interrupted" in (await task).text
    hub.patch.setattr(web, "_bind_status_scope", original)
    shown = await hub.held()
    assert shown["paused"] is True and texts(shown) == [(1, "keep me", "held")] and len(hub.asked) == 1
    assert (await hub.say("keep me", held_id=ident))["reply"].endswith("answer")
    assert (await hub.say("keep me", held_id=ident))["held"]["state"] == "already_sent"


async def test_what_the_person_saw_is_what_is_sent(hub):
    await hub.paused()
    receipt = (await hub.say("pay the small one", reasoning="low"))["held"]
    for body in ({"message": "pay the large one"}, {"message": "pay the small one", "agent": "athena"}):
        refused = await hub.post("/chat", {"session_id": SID, "held_id": receipt["id"], **body})
        assert refused.status_code == 409 and refused.json()["detail"] == "held_message_changed"
    added = await hub.post("/chat", {"session_id": SID, "held_id": receipt["id"], "message": "pay the small one",
                                     "attachments": [{"name": "a.txt", "text": "more"}]})
    assert added.status_code == 422
    assert texts(await hub.held()) == [(1, "pay the small one", "held")] and len(hub.asked) == 1


# ── whose it is, and what never waits ────────────────────────────────────────


async def test_another_sign_in_neither_sees_sends_nor_drops_it_and_is_not_paused(hub):
    from agents.core import turn_interrupts

    await hub.paused()
    ident = (await hub.say("the owner's"))["held"]["id"]
    hub.orch.get_setting = lambda key, default=None: (
        "shared" if key == "memory.guest_conversations" else default)      # one household conversation
    shown = await hub.held(who=GUEST)
    assert shown["paused"] is False and shown["items"] == []
    dropped = await hub.post(f"/chat/held/{ident}/drop", {"session_id": SID}, who=GUEST)
    assert dropped.status_code == 404
    for words in ("the owner's", "a guess"):       # the answer does not tell whether it exists
        sent = await hub.say(words, held_id=ident, who=GUEST)
        assert sent["held"]["state"] == "unknown" and len(hub.asked) == 1
    assert "owner" in (await hub.say("/queue send 1", who=GUEST))["reply"]
    assert (await hub.post("/chat/held/resume", {"session_id": SID}, who=GUEST)).json()["resumed"] is False
    assert (await hub.say("a guest's own", who=GUEST))["reply"].endswith("answer")
    assert texts(await hub.held()) == [(1, "the owner's", "held")] and (await hub.held())["paused"] is True
    assert turn_interrupts._live == {}


def image_question(**more):
    return {"session_id": SID, "prompt": "what is it", "agent": "jarvis", "expected_destination": "http://127.0.0.1",
            "expected_binding": "a" * 64, "review_token": "t" * 43, "images": [f"data:image/png;base64,{PIXEL}"], **more}


async def test_an_image_question_is_refused_to_the_one_who_paused_the_chat_and_to_nobody_else(hub):
    await hub.paused()
    ask = "/api/vlm/composer/chat-prepared"
    owner = await hub.post(ask, image_question())
    assert owner.status_code == 409 and "Resume the chat" in owner.json()["error"]
    guest = await hub.post(ask, image_question(), who=GUEST)      # as in a chat nobody paused: its review is judged
    assert (guest.status_code, guest.json()["reason"]) == (422, "vlm_selected_turn_required")


@pytest.mark.parametrize("path,more", [
    ("chat-prepared", {"selected_turn": True}), ("selected-chat", {})])
@pytest.mark.parametrize("kept", [False, True])
async def test_an_image_question_behind_the_stopped_reply_is_not_asked_after_it(hub, path, more, kept):
    task = await hub.begin()
    headers = {**OWNER, "X-Nerva-Turn-Id": "2" * 32, **({"X-Nerva-Reconnect": "c" * 64} if kept else {})}
    behind = asyncio.create_task(hub.post(f"/api/vlm/composer/{path}", image_question(**more), who=headers))
    await asyncio.sleep(0.1)
    assert not behind.done(), "it waits for the running reply"
    assert await hub.stop(turn_id="1" * 32) == {"ok": True, "interrupted": 1, "held": True}
    await task
    answer = await behind
    assert "Not sent: you stopped a reply in this chat" in answer.text, answer.text


async def test_taking_back_an_image_question_that_still_waits_pauses_nothing(hub):
    task = await hub.begin()
    headers = {**OWNER, "X-Nerva-Turn-Id": "2" * 32, "X-Nerva-Reconnect": "c" * 64}
    behind = asyncio.create_task(hub.post("/api/vlm/composer/selected-chat", image_question(), who=headers))
    await asyncio.sleep(0.1)
    assert await hub.stop(turn_id="2" * 32) == {"ok": True, "interrupted": 1, "held": False}
    assert "Interrupted" in (await behind).text
    hub.finish.set()
    assert (await task)["reply"].endswith("answer") and (await hub.held())["paused"] is False


async def test_commands_act_at_once_in_a_paused_chat_and_an_instruction_to_the_model_waits(hub):
    await hub.paused()
    for command in ("/status", "/help", "/title Trip", "/approvals", "/nosuchcommand"):
        assert "held" not in await hub.say(command), command
    assert (await hub.say("/plan the trip"))["held"]["state"] == "held"
    assert len(hub.asked) == 1
    kept = await hub.say("/queue hold and also this")
    assert kept["reply"].startswith("Held, not sent (#2)")
    assert "Dropped message #1" in (await hub.say("/queue drop 1"))["reply"]
    assert "was dropped" in (await hub.say("/queue drop 1"))["reply"]
    assert "No message #9" in (await hub.say("/queue send 9"))["reply"]
    assert (await hub.say("/queue resume"))["reply"].startswith("New messages in this chat run again. 1 still waits")
    assert (await hub.say("goes through"))["reply"].endswith("answer")


async def test_a_message_that_cannot_wait_is_refused_and_says_what_to_do(hub):
    await hub.paused()
    told = await hub.say("read this", attachments=[{"name": "a.txt", "text": "x"}])
    assert told["held"]["state"] == "refused" and "/queue resume" in told["reply"]
    for n in range(held_input.MAX_WAITING):
        assert (await hub.say(f"m{n}"))["held"]["state"] == "held"
    full = await hub.say("one more")
    assert full["held"]["state"] == "full" and "not kept" in full["reply"]
    assert len((await hub.held())["items"]) == held_input.MAX_WAITING and len(hub.asked) == 1
    # The way out it names works.
    await hub.say("/queue resume")
    assert (await hub.say("read this", attachments=[{"name": "a.txt", "text": "x"}]))["reply"].endswith("answer")


async def test_taking_back_a_message_that_still_waits_pauses_nothing(hub):
    task = await hub.begin()
    behind = asyncio.create_task(hub.say("never mind", turn="2" * 32))
    await asyncio.sleep(0.05)
    assert await hub.stop(turn_id="2" * 32) == {"ok": True, "interrupted": 1, "held": False}
    assert (await behind)["reply"].startswith("Interrupted")
    hub.finish.set()
    assert (await task)["reply"].endswith("answer")
    assert await hub.held() == {"paused": False, "items": [], "session_id": SID,
                                "session_instance": instance_of(hub, SID)}
    # A client that does not ask for the hold gets the stop alone, as before.
    hub.running.clear()
    hub.finish.clear()
    task = await hub.begin(turn="3" * 32)
    assert (await hub.post("/chat/interrupt", {"turn_id": "3" * 32})).json() == {
        "ok": True, "interrupted": 1, "held": False}
    await task
    assert (await hub.say("next"))["reply"].endswith("answer")


async def test_the_owner_can_turn_the_hold_off(hub):
    chosen = hub.orch.get_setting
    hub.orch.get_setting = lambda key, default=None: False if key == held_input.SETTING else chosen(key, default)
    task = await hub.begin()
    assert await hub.stop(turn_id="1" * 32) == {"ok": True, "interrupted": 1, "held": False}
    await task
    assert (await hub.say("next"))["reply"].endswith("answer")


# ── the conversation it belongs to ───────────────────────────────────────────


async def test_retry_goes_on_and_a_moved_conversation_takes_what_waits_along(hub):
    await hub.say("one")
    await hub.paused()
    hub.finish.set()
    moved = await hub.say("/retry")
    assert moved["reply"].endswith("answer") and moved["session_id"] != SID
    assert (await hub.say("next", session=moved["session_id"]))["reply"].endswith("answer"), "nothing waited"

    hub.running.clear()
    hub.finish.clear()
    task = asyncio.create_task(hub.say(LONG, session=moved["session_id"], turn="6" * 32))
    await asyncio.wait_for(hub.running.wait(), 4)
    await hub.stop(turn_id="6" * 32)
    await task
    await hub.say("waits", session=moved["session_id"])
    undone = await hub.say("/undo", session=moved["session_id"])
    shown = await hub.held(undone["session_id"])
    assert shown["paused"] is True and texts(shown) == [(1, "waits", "held")]
    assert (await hub.held(moved["session_id"]))["items"] == []
    copied = await hub.say("/branch", session=undone["session_id"])
    listed = (await hub.say("/queue", session=copied["session_id"]))["reply"]
    assert "Nothing waits in this chat." in listed and f"1 more in another conversation, {undone['session_id']}" in listed


@pytest.mark.parametrize("named", ["turn", "old session", "typed"])
async def test_stopping_a_retry_holds_what_is_written_in_the_conversation_it_moved_to(hub, named):
    await hub.paused()
    hub.running.clear()
    task = asyncio.create_task(hub.say("/retry", turn="2" * 32))
    await asyncio.wait_for(hub.running.wait(), 4)
    behind = asyncio.create_task(hub.say("behind it", turn="3" * 32))
    await asyncio.sleep(0.05)
    if named == "typed":
        assert "was stopped" in (await hub.say("/stop"))["reply"]
    else:
        body = {"turn_id": "2" * 32} if named == "turn" else {"session_id": SID}
        assert await hub.stop(**body) == {"ok": True, "interrupted": 1, "held": True}
    moved = (await task)["session_id"]
    assert moved != SID and (await behind)["held"]["state"] == "held"
    assert (await hub.say("after", session=moved))["held"]["state"] == "held"
    assert hub.asked == [LONG, LONG]


@pytest.mark.parametrize("how", ["forget", "delete", "replace"])
async def test_forgetting_a_conversation_forgets_what_waits_in_it(hub, how):
    await hub.paused()
    await hub.say("private words")
    db = hub.orch.checkpoints._conn
    if how == "forget":
        await hub.orch.memory.clear(SID)
    elif how == "delete":
        hub.orch.checkpoints.delete_session_rows(SID)
    else:
        with db:
            db.execute("UPDATE sessions SET instance_id=? WHERE id=?", ("e" * 32, SID))
    for table in ("held_inputs", "held_pauses"):
        assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0, table


async def test_a_credential_in_a_waiting_message_is_encrypted_on_disk_and_never_sent_or_kept_without_its_key(hub, telegram):
    secret = "Zq9Walker7" * 4
    words = f"deploy with sk-ant-{secret}"
    running = asyncio.create_task(telegram.say(LONG))
    await asyncio.wait_for(hub.running.wait(), 4)
    session, = hub.orch._channel_sessions.values()
    await press_stop(telegram)
    await asyncio.wait_for(running, 4)
    kept = await hub.say(words, session=session)
    hub.orch.checkpoints._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    assert [path.name for path in hub.tmp.rglob("*") if path.is_file() and secret.encode() in path.read_bytes()] == []
    assert texts(await hub.held(session)) == [(1, words, "held")], "its writer reads it as it was"
    listed = await telegram.say("/queue")
    assert "#1 deploy with" in listed and secret not in listed

    def gone(*_args, **_kwargs):
        raise OSError("no key")

    hub.patch.setattr(store_seal, "_own_mark", gone)
    refused = await hub.say(f"and sk-ant-{secret[::-1]}", session=session)
    assert refused["held"]["state"] == "refused" and "could not encrypt" in refused["reply"]
    hub.patch.setattr(store_seal, "_ciphers", {})
    (_, shown, _), = texts(await hub.held(session))
    told = await hub.say(shown, session=session, held_id=kept["held"]["id"])
    assert told["held"]["state"] == "refused" and "/queue drop 1" in told["reply"]
    assert hub.asked == [LONG] and texts(await hub.held(session)) == [(1, shown, "held")]
    assert "Dropped message #1" in (await hub.say("/queue drop 1", session=session))["reply"]


async def test_holding_a_message_on_purpose_needs_no_stop_and_the_same_request_keeps_it_once(hub):
    body = {"session_id": SID, "expected_session_instance": instance_of(hub, SID), "text": "for later",
            "agent": "jarvis", "request_id": "8" * 32}
    for _ in range(2):
        kept = (await hub.post("/chat/held", body)).json()
        assert kept["ok"] is True and texts(kept) == [(1, "for later", "held")] and kept["paused"] is False
    assert (await hub.say("now"))["reply"].endswith("answer"), "nothing was stopped, so nothing is paused"
    gone = await hub.post("/chat/held", {**body, "expected_session_instance": "f" * 32, "request_id": "9" * 32})
    assert gone.status_code == 409
    assert (await hub.post("/chat/held", {**body, "text": "/status", "request_id": "9" * 32})).status_code == 422


# ── the record, and where words may go ───────────────────────────────────────


async def test_stop_send_drop_and_resume_are_in_the_audit_chain_without_the_words(hub):
    from agents.core.action_origin import origin_for_channel

    await hub.paused()
    ident = (await hub.say("very private words"))["held"]["id"]
    await hub.say("and more private words")
    await hub.post(f"/chat/held/{ident}/drop", {"session_id": SID})
    await hub.say("/queue resume")
    await hub.say("/queue send 2")
    written = json.loads((hub.tmp / "intent.json").read_text(encoding="utf-8"))
    kept = [entry for entry in written if entry["action"].startswith("chat.")]
    assert [entry["action"] for entry in kept] == ["chat.stop", "chat.held.drop", "chat.resume", "chat.held.send"]
    assert {entry["metadata"]["origin"] for entry in kept} == {origin_for_channel("web")}
    assert {entry["metadata"]["session_id"] for entry in kept} == {SID}
    assert "private words" not in json.dumps(written)


async def test_a_message_for_a_strictly_local_agent_is_neither_shown_nor_sent_through_telegram(hub, telegram):
    await telegram.say("hello")
    session, = hub.orch._channel_sessions.values()
    await hub.post("/chat/held", {"session_id": session, "expected_session_instance": instance_of(hub, session),
                                  "text": "my blood results", "agent": "frigga", "request_id": "8" * 32})
    asked = len(hub.asked)
    listed = await telegram.say("/queue")
    assert "#1" in listed and "blood" not in listed and "frigga" in listed
    assert "It still waits there" in await telegram.say("/queue send 1")
    assert len(hub.asked) == asked and texts(await hub.held(session)) == [(1, "my blood results", "held")]


# ── the terminal ─────────────────────────────────────────────────────────────


class Wire:
    """The terminal's hub client, over this test's real app; ``down`` cuts the connection."""

    base_url = "http://localhost"

    def __init__(self, hub):
        self.hub, self.loop, self.down = hub, asyncio.get_running_loop(), False

    def _call(self, method, path, body=None, headers=None):
        if self.down:
            raise HubUnavailable(self.base_url, "connection refused")
        answer = asyncio.run_coroutine_threadsafe(self.hub.client.request(
            method, path, json=body, headers={**OWNER, **(headers or {})}), self.loop).result(10)
        if answer.status_code >= 400:
            raise HubError(answer.status_code, answer.text)
        return answer.json()

    def get(self, path):
        return self._call("GET", path)

    def post(self, path, body=None, *, timeout=None, headers=None):
        return self._call("POST", path, body, headers)


@pytest.fixture
async def terminal(hub, rig):  # noqa: F811
    wire, out, err = Wire(hub), io.StringIO(), io.StringIO()
    ctx = Context(environ={"XDG_CONFIG_HOME": str(rig.tmp / "config")}, out=out, err=err, inp=io.StringIO(),
                  client_factory=lambda env: wire)
    chat = Repl(ctx, reader=lambda prompt: "", session_id=SID)
    worker = threading.Thread(target=chat._work, daemon=True)
    worker.start()

    async def shows(words):
        for _ in range(400):
            if words in out.getvalue() + err.getvalue():
                return True
            await asyncio.sleep(0.02)
        raise AssertionError(f"{words!r} not in: {out.getvalue()}\n{err.getvalue()}")

    chat.shows, chat.wire = shows, wire
    yield chat
    chat.stopped = True
    await asyncio.to_thread(worker.join, 5)


async def test_ctrl_c_in_the_terminal_holds_what_is_typed_next_and_queue_send_sends_it_once(hub, terminal):
    terminal.submit(LONG)
    await asyncio.wait_for(hub.running.wait(), 5)
    terminal.submit("typed during")
    await asyncio.to_thread(terminal.on_ctrl_c, "")
    await terminal.shows("Held, not sent (#1).")
    assert hub.asked == [LONG] and texts(await hub.held()) == [(1, "typed during", "held")]
    await hub.say("from the web")
    await asyncio.to_thread(terminal.local, "/queue")
    await terminal.shows("#2 on the hub: from the web")
    terminal.local("/queue send 2")
    await terminal.shows("answer")
    assert hub.asked == [LONG, "from the web"]
    terminal.local("/queue drop #1")
    await terminal.shows("Dropped message #1")
    assert (await hub.held())["items"] == []


async def test_a_stop_pressed_while_the_hub_is_out_of_reach_is_delivered_when_it_answers(hub, terminal, monkeypatch):
    monkeypatch.setattr(repl_module, "STOP_RETRY_EVERY", 0.05)
    terminal.submit(LONG)
    await asyncio.wait_for(hub.running.wait(), 5)
    terminal.wire.down = True
    await asyncio.to_thread(terminal.on_ctrl_c, "")
    await terminal.shows("offers the Stop again until the hub answers")
    assert (await hub.held())["paused"] is False
    terminal.wire.down = False
    await terminal.shows("the turn was stopped there; new messages wait unsent on the hub")
    assert (await hub.held())["paused"] is True and hub.asked == [LONG]


async def test_a_one_line_chat_whose_message_was_held_does_not_end_as_done(hub, monkeypatch):
    await hub.paused()
    wire, out, err = Wire(hub), io.StringIO(), io.StringIO()
    ctx = Context(environ={}, out=out, err=err, inp=io.StringIO(), client_factory=lambda env: wire)
    code = await asyncio.to_thread(main, ["chat", "-z", "one line", "--session", SID], context=ctx)
    assert code != 0 and out.getvalue() == "" and "Held, not sent (#1)" in err.getvalue()


PIXEL = ("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")
