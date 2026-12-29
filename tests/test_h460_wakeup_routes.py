"""H460 — a wakeup answers where it was set, in the conversation it was set in.

The channel turn, the conversation memory on disk, the checkpoint store, the channel manager
and the Telegram adapter are the real ones. Only the Bot API's HTTP answer and the model are fake.
"""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace

import httpx
import pytest

from agents.core import estop, session_background_store
from agents.core.channels.session_lifecycle import lifecycle
from agents.core.channels.telegram import TelegramChannel
from agents.core.checkpoint import CheckpointManager
from agents.core.commands import Principal
from agents.core.orchestrator import bind_turn_principal, current_principal, reset_turn_principal
from agents.core.session_loops import _loops, run_tick, scan
from agents.core.session_meta import SessionMetaStore
from agents.vendor.hermes_compat import goals as compat_goals
from agents.vendor.hermes_compat import loops_config
from tests.h062_fixture import OWNER_CHAT, hub, say

TOPIC = 7
WEB = Principal(channel="web", admin=True)


@pytest.fixture
def rig(tmp_path, monkeypatch):
    """``open_hub()``; calling it again is a restart on the same disk."""
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "0")
    opened, api = [], SimpleNamespace(calls=[], status=200)

    def answer(request):
        api.calls.append((request.url.path.rsplit("/", 1)[1], json.loads(request.content or b"{}")))
        return httpx.Response(api.status, json={"ok": api.status == 200, "result": {"message_id": len(api.calls)}})

    def open_hub():
        while opened:
            opened.pop().close()
        telegram = TelegramChannel("1:fixture")
        telegram.allowed_users = [42]
        telegram.client = httpx.AsyncClient(transport=httpx.MockTransport(answer))
        telegram._running = True
        orch, _, clock = hub(tmp_path, monkeypatch, telegram=telegram)
        cp = CheckpointManager(str(tmp_path / "chat.db"))
        cp.initialize()
        opened.append(cp)
        orch.checkpoints = cp
        orch.memory.set_checkpoint_manager(cp)
        orch.agents = {"jarvis": object()}
        orch.replies, orch.turns = [], []

        async def handle_input(text, channel="voice", agent_override=None, session_id=None):
            session = session_id or orch.session_id
            outcome = await orch._dispatch_command(text)
            if outcome is not None:                       # as _store_command_reply keeps it
                await orch.memory.add_turn(session, "user", text, channel=channel)
                await orch.memory.add_turn(session, "assistant", outcome.reply, agent_id="commands")
                return outcome.reply
            history = await orch.memory.get_context(session, last_n=20)
            orch.turns.append(SimpleNamespace(session=session, text=text, history=history,
                                              principal=current_principal()))
            await orch.memory.add_turn(session, "user", text, channel=channel)
            reply = orch.replies.pop(0) if orch.replies else "noted"
            if isinstance(reply, Exception):
                raise reply
            await orch.memory.add_turn(session, "assistant", reply, channel=channel)
            return reply

        async def handle_input_stream(text, channel="voice", on_token=None, **kwargs):
            return await handle_input(text, channel, **kwargs)

        orch.handle_input, orch.handle_input_stream = handle_input, handle_input_stream
        compat_goals.set_session_db(SessionMetaStore(tmp_path / "session_meta.json"))
        orch.api, orch.clock = api, clock
        return orch

    loops_config.set_loops_overrides({})
    estop.disengage()
    yield open_hub
    while opened:
        opened.pop().close()
    compat_goals.set_session_db(None)
    compat_goals.set_goal_probe(None)


def due(session):
    manager = _loops().LoopManager(session)
    manager.state.next_due_at = 0.0
    manager._save()


def loop_of():
    (session, state), = _loops().list_active_loops()
    return session, state


def sent(orch, method="sendMessage"):
    return [(body.get("chat_id"), body.get("message_thread_id"), body.get("text"))
            for name, body in orch.api.calls if name == method]


async def web_say(orch, session, text):
    """An owner turn in a saved desktop Chat, as ``/chat`` runs it."""
    from agents.core.orchestrator import _active_session

    if orch.checkpoints.session_row(session) is None:
        await orch.memory.new_session(session)
    token, selected = bind_turn_principal(WEB), _active_session.set(session)
    try:
        return await orch.handle_input(text, channel="web", session_id=session)
    finally:
        _active_session.reset(selected)
        reset_turn_principal(token)


@asynccontextmanager
async def another_turn(orch, key):
    """A turn of somebody else's, in its own task, that holds *key*."""
    held, release = asyncio.Event(), asyncio.Event()

    async def turn():
        async with orch.turn_lease(key):
            held.set()
            await release.wait()

    task = asyncio.create_task(turn())
    await held.wait()
    try:
        yield
    finally:
        release.set()
        await task


def notice(orch, session):
    return {item["session_id"]: item["notice"]
            for item in session_background_store.list_items(orch.checkpoints)["items"]}.get(session)


# ── Telegram: the same chat, the same topic, the same conversation ───────────


@pytest.mark.parametrize("topic", [None, TOPIC])
async def test_a_wakeup_answers_in_the_chat_and_topic_it_was_set_in_with_that_history(rig, topic):
    orch = rig()
    await say(orch, "the build is number 41", topic=topic)
    await say(orch, "somewhere else entirely", topic=9)
    assert "Loop set" in await say(orch, "/loop 1m check the build", topic=topic)
    session, _state = loop_of()
    orch.api.calls.clear()
    orch.replies = ["build 41 is green"]
    due(session)
    result = await run_tick(orch, session)
    assert result["ran"] and result["delivered"] is True
    # the owner's chat, the topic (or none), and nothing in any other place
    assert sent(orch) == [(str(OWNER_CHAT), topic, "build 41 is green")]
    turn = orch.turns[-1]
    assert turn.session == session and "number 41" in turn.history and "somewhere else" not in turn.history
    # the model picked for this topic applies to its wakeups too
    assert (turn.principal.chat, turn.principal.thread) == (str(OWNER_CHAT), topic and str(topic))
    # and the owner's next message there sees what the wakeup said
    await say(orch, "and the tests?", topic=topic)
    assert orch.turns[-1].session == session and "build 41 is green" in orch.turns[-1].history


async def test_a_wakeup_after_a_restart_still_has_the_conversation_and_does_not_shorten_it(rig):
    orch = rig()
    await say(orch, "the build is number 41", topic=TOPIC)
    await say(orch, "/loop 1m check the build", topic=TOPIC)
    session, _state = loop_of()
    await web_say(orch, "s_newer", "the hub opens the newest conversation at start, not this one")
    orch = rig()
    assert session not in orch.memory.conversation.sessions
    due(session)
    assert [row["ran"] for row in await scan(orch)] == [True]
    assert "number 41" in orch.turns[-1].history and loop_of()[0] == session
    await web_say(orch, "s_newer", "newer again")
    orch = rig()
    await say(orch, "what did I say first?", topic=TOPIC)
    assert orch.turns[-1].session == session and "number 41" in orch.turns[-1].history


@pytest.mark.parametrize("stop", ["emergency stop", "kill switch", "owner"])
async def test_a_pause_after_a_restart_is_added_to_the_conversation_and_never_replaces_it(rig, stop):
    from agents.core.session_continuation import prepare_session

    orch = rig()
    await say(orch, "the build is number 41", topic=TOPIC)
    await say(orch, "/loop 1m check the build", topic=TOPIC)
    session, _state = loop_of()
    await web_say(orch, "s_newer", "the hub opens the newest conversation at start, not this one")
    orch = rig()
    assert session not in orch.memory.conversation.sessions
    due(session)
    if stop == "emergency stop":
        estop.engage("test")
    elif stop == "kill switch":
        orch.kill_switch = SimpleNamespace(is_halted=lambda scope: True)
    else:
        orch._channel_principal = lambda *a: None
    try:
        assert (await run_tick(orch, session))["ran"] is False
    finally:
        estop.disengage()
    assert _loops().LoopManager(session).state.status == "paused"
    await web_say(orch, "s_newer", "newer again")
    orch = rig()
    await prepare_session(orch, session)
    history = await orch.memory.get_context(session)
    assert "number 41" in history and "Loop paused" in history


async def test_a_turn_running_in_the_topic_holds_the_wakeup_back_and_another_topic_does_not(rig):
    from agents.core.channels.session import SessionSource, build_session_key

    orch = rig()
    await say(orch, "/loop 1m check the build", topic=TOPIC)
    session, _state = loop_of()
    await say(orch, "/topic new Elsewhere", topic=TOPIC)          # the session is no longer the route's own key
    session, _state = loop_of()

    def route(topic):
        return build_session_key(SessionSource("telegram", "42", f"{OWNER_CHAT}:topic:{topic}"))

    assert session != route(TOPIC)
    due(session)
    async with another_turn(orch, route(TOPIC)):
        assert await run_tick(orch, session) == {"ran": False, "why": "busy"}
    async with another_turn(orch, route(9)):
        assert (await run_tick(orch, session))["ran"] is True


async def test_a_wakeup_keeps_its_own_topic_from_rolling_over_for_being_idle(rig):
    orch = rig()
    await say(orch, "/loop 1m check the build", topic=TOPIC)
    session, state = loop_of()
    from agents.core.session_loops import _route_base

    base = _route_base(state.route)
    before = lifecycle(orch).store.state(base).last_activity
    orch.clock["now"] += 600
    due(session)
    await run_tick(orch, session)
    after = lifecycle(orch).store.state(base).last_activity
    assert before is not None and (after - before).total_seconds() == 600


async def test_a_pause_and_the_last_run_are_said_in_the_topic_too(rig):
    orch = rig()
    await say(orch, "/loop 1m check --times 1", topic=TOPIC)
    session, _state = loop_of()
    orch.api.calls.clear()
    due(session)
    await run_tick(orch, session)
    assert [place[:2] for place in sent(orch)] == [(str(OWNER_CHAT), TOPIC)] * 2
    assert "Loop finished" in sent(orch)[1][2]
    await say(orch, "/loop 1m check again", topic=TOPIC)
    session, _state = loop_of()
    due(session)
    orch.api.calls.clear()
    estop.engage("test")
    try:
        assert (await run_tick(orch, session))["why"] == "estop"
    finally:
        estop.disengage()
    (chat, topic, text), = sent(orch)
    assert (chat, topic) == (str(OWNER_CHAT), TOPIC) and "Loop paused" in text


async def test_a_loop_saved_before_topics_were_kept_still_answers_in_its_chat(rig):
    orch = rig()
    await say(orch, "/loop 1m check the build")
    session, state = loop_of()
    assert state.route == {"channel": "telegram", "chat": str(OWNER_CHAT), "sender": "42", "scope": "dm"}
    due(session)
    assert (await run_tick(orch, session))["delivered"] is True


@pytest.mark.parametrize("topic", ["7x", "-7", "0", "", None, ["7"], True])
async def test_a_damaged_topic_is_never_answered_in_the_general_chat(rig, topic):
    orch = rig()
    await say(orch, "/loop 1m check the build", topic=TOPIC)
    session, _state = loop_of()
    manager = _loops().LoopManager(session)
    manager.state.route = {**manager.state.route, "topic": topic}
    manager._save()
    orch.api.calls.clear()
    due(session)
    result = await run_tick(orch, session)
    assert result["ran"] is False and result["why"] == "owner"
    assert sent(orch) == [] and _loops().LoopManager(session).state.status == "paused"


async def test_a_loop_in_a_group_topic_is_refused_with_a_way_out_and_says_nothing_later(rig):
    orch = rig()
    reply = await say(orch, "/loop 1m check", chat=-1001, topic=TOPIC, chat_type="supergroup")
    assert "never in a group" in reply and _loops().list_active_loops() == []


# ── the owner learns of an answer nobody could see ───────────────────────────


async def test_an_answer_telegram_did_not_take_waits_in_the_app_for_review(rig):
    orch = rig()
    await say(orch, "/loop 1m check the build", topic=TOPIC)
    session, _state = loop_of()
    orch.api.status = 403
    due(session)
    orch.replies = ["build 41 is green"]
    result = await run_tick(orch, session)
    assert result["ran"] and result["delivered"] is False
    assert notice(orch, session)["kind"] == "review"
    assert "build 41 is green" in await orch.memory.get_context(session)


async def test_a_loop_whose_owner_is_no_longer_confirmed_is_reported_in_the_app_only(rig):
    from agents.core import settings_db

    orch = rig()
    await say(orch, "/loop 1m check the build", topic=TOPIC)
    session, _state = loop_of()
    orch.channels["telegram"].allowed_users = [99]
    settings_db.put_category("autonomy", {"owner_user_ids": [99], "owner_chat_id": "99"})
    orch.load_runtime_settings()
    orch.api.calls.clear()
    due(session)
    assert (await run_tick(orch, session))["why"] == "owner"
    assert orch.api.calls == [] and notice(orch, session)["kind"] == "review"


# ── desktop Chat and the CLI: the conversation keeps it, every window is told ─


async def test_a_wakeup_in_a_desktop_chat_is_saved_there_and_every_window_gets_a_notice(rig):
    orch = rig()
    await web_say(orch, "s_desk", "the build is number 41")
    assert "Loop set" in await web_say(orch, "s_desk", "/loop 1m check the build")
    assert notice(orch, "s_desk") is None
    await web_say(orch, "s_newer", "something newer")
    orch = rig()                                    # the hub restarted meanwhile
    orch.replies = ["build 41 is green"]
    due("s_desk")
    result = await run_tick(orch, "s_desk")
    assert result["ran"] and "number 41" in orch.turns[-1].history
    assert notice(orch, "s_desk")["kind"] == "reply" and notice(orch, "s_desk")["count"] == 1
    assert orch.api.calls == []
    history = await orch.memory.get_context("s_desk")
    assert "number 41" in history and "build 41 is green" in history
    # a pause needs the owner, a wakeup that chose to say nothing does not
    orch.replies = ["[SILENT]"]
    due("s_desk")
    await run_tick(orch, "s_desk")
    assert notice(orch, "s_desk")["count"] == 1
    due("s_desk")
    estop.engage("test")
    try:
        await run_tick(orch, "s_desk")
    finally:
        estop.disengage()
    assert notice(orch, "s_desk") == {**notice(orch, "s_desk"), "kind": "review", "count": 2}


async def test_a_wakeup_that_failed_in_a_desktop_chat_asks_for_review(rig):
    orch = rig()
    await web_say(orch, "s_desk", "/loop 1m check the build")
    orch.replies = [RuntimeError("the model went away")]
    due("s_desk")
    assert (await run_tick(orch, "s_desk"))["why"] == "turn_failed"
    assert notice(orch, "s_desk")["kind"] == "review"


async def test_a_loop_of_a_deleted_conversation_pauses_instead_of_starting_an_empty_one(rig):
    orch = rig()
    await web_say(orch, "s_desk", "/loop 1m check the build")
    await web_say(orch, "s_newer", "something newer")
    orch = rig()
    orch.checkpoints.delete_session_rows("s_desk")
    due("s_desk")
    assert (await run_tick(orch, "s_desk"))["why"] == "conversation"
    assert orch.turns == [] and _loops().LoopManager("s_desk").state.status == "paused"
    assert "s_desk" not in orch.memory.conversation.sessions        # nor is it made again by the note


# ── the neighbours that use the same route ───────────────────────────────────


async def test_a_recurring_instruction_can_be_set_and_answered_in_a_topic(rig, monkeypatch):
    from agents.core import session_heartbeat as hb
    from agents.core.turn_notices import record_saved_reply

    orch = rig()
    orch.heartbeat_scheduler = SimpleNamespace(scheduler=SimpleNamespace(running=True, get_job=lambda key: True))
    when = {"now": orch.clock["now"]}
    monkeypatch.setattr(hb, "now", lambda: when["now"])
    await say(orch, "the build is number 41", topic=TOPIC)
    session = orch.turns[-1].session
    reply = await say(orch, "/hb every 1m check the build --times 1", topic=TOPIC)
    assert "Heartbeat active" in reply, reply
    inner = orch.handle_input

    async def handle_input(text, **kwargs):
        answer = await inner(text, **kwargs)
        record_saved_reply(session, answer)
        return answer

    orch.handle_input = handle_input
    orch.replies = ["build 41 is green"]
    orch._turn_finished_at = {}
    orch.api.calls.clear()
    when["now"] = orch.clock["now"] = orch.clock["now"] + 61
    await hb.scan(orch)
    assert sent(orch) == [(str(OWNER_CHAT), TOPIC, "build 41 is green")]
    assert "number 41" in orch.turns[-1].history


async def test_background_tasks_that_stopped_are_reported_in_the_topic_each_was_started_from(rig):
    from agents.core import session_background as bg

    orch = rig()
    for topic in (TOPIC, 9):
        await say(orch, "hello", topic=topic)
        session = orch.turns[-1].session
        instance = bg.current_instance(orch.checkpoints, session)
        route = {"channel": "telegram", "chat": str(OWNER_CHAT), "sender": "42", "scope": "dm", "topic": str(topic)}
        task = session_background_store.start(orch.checkpoints, session, instance, None, "x", "jarvis", route)["task"]
        session_background_store.finish(orch.checkpoints, session, instance, task["revision"], "failed", "It stopped.")
    orch.api.calls.clear()
    await bg._tell_ended(orch)
    assert sorted(place[1] for place in sent(orch)) == [TOPIC, 9]


async def test_a_saved_conversation_is_attached_in_the_topic_that_asked_after_the_approval(rig):
    from agents.core.session_save import _attach, _card

    orch = rig()
    files = []

    async def _post(url, **body):
        files.append((url.rsplit("/", 1)[1], body["data"]))
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})

    orch.channels["telegram"]._post = _post
    owner = Principal(channel="telegram", sender="42", admin=True, chat=str(OWNER_CHAT), thread=str(TOPIC))
    done = {"path": "/tmp/conversation.json", "sha256": "0" * 64}
    assert await _attach(orch, owner, b"{}", done) is True
    assert files == [("sendDocument", {"chat_id": str(OWNER_CHAT), "message_thread_id": str(TOPIC)})]
    route = {"channel": "telegram", "chat": str(OWNER_CHAT), "sender": "42", "scope": "dm"}
    card = {"session_id": "s", "path": "/p"}
    assert _card({**card, "route": route})["attached_to"] == f"telegram chat {OWNER_CHAT}"
    assert _card({**card, "route": {**route, "topic": "7"}})["attached_to"] == f"telegram chat {OWNER_CHAT}, topic 7"
