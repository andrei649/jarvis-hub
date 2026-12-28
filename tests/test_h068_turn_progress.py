"""H068: a reply is written in place under one contract and one receipt, a long turn says that it
still works, and an approved reply goes through the same draft.

Telegram's side of the wire is a stand-in that keeps every request in order; the adapter, the
gateway, the turn, the channel manager, the delivery ledger and the approval queue are the hub's.
"""
from __future__ import annotations

import asyncio
import contextvars
import json
import threading
import time

import httpx
import pytest

from agents.core.channels import (
    delivery_ledger,
    outbound_safety,
    redelivery,
    reply_stream,
    telegram,
    turn_progress,
)
from agents.core.channels import manager as manager_module
from agents.core.channels.base import ChannelAdapter
from agents.core.channels.catalog import SHIPPED
from agents.core.channels.delivery_ledger import ReliabilityStore
from agents.core.channels.descriptor import SEND_KIND
from agents.core.commands import Principal, build_default_registry
from agents.core.native_human_wait import waiting_for_person
from agents.core.observability.tool_events import TOOL_EVENTS
from tests import telegram_hub
from tests.reply_hub import OWNER, Hub, until

GROUP, GUEST = -1005, 8
WORDS = ("sendMessage", "editMessageText", "deleteMessage")


class Wire(httpx.AsyncBaseTransport):
    """What the bot asked of Telegram, in order. ``answers[method]`` scripts what comes next: a
    status, an exception, or an event to wait for before the ordinary answer."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.answers: dict[str, list] = {}
        #: The texts in the order Telegram took them.
        self.landed: list[str] = []

    async def handle_async_request(self, request):
        method = request.url.path.rsplit("/", 1)[-1]
        body = json.loads(request.content or b"{}")
        self.calls.append((method, body))
        number = body.get("message_id") or 100 + len(self.calls)
        scripted = self.answers.get(method)
        answer = scripted.pop(0) if scripted else None
        if isinstance(answer, asyncio.Event):
            await asyncio.wait_for(answer.wait(), 2)
        elif isinstance(answer, int):
            return httpx.Response(answer, json={"ok": False, "description": "no"}, request=request)
        elif answer is not None:
            raise answer("synthetic", request=request)
        self.landed.append(str(body.get("text")))
        return httpx.Response(200, json={"ok": True, "result": {"message_id": number}}, request=request)

    def of(self, *methods):
        return [(method, body.get("text")) for method, body in self.calls if method in (methods or WORDS)]


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Rig:
    def __init__(self, root, monkeypatch, *, streaming=True) -> None:
        self.wire, self.clock, self.answer = Wire(), Clock(), None
        self.hub = Hub(root, 0, streaming=streaming, allowed=(OWNER, GUEST))
        self.telegram, self.orch, self.manager = self.hub.telegram, self.hub.orch, self.hub.manager
        self.telegram.client = httpx.AsyncClient(transport=self.wire)
        self.orch.commands = build_default_registry()
        self.orch._telegram_owner_settings = lambda: {
            "autonomy.owner_chat_id": str(OWNER), "autonomy.owner_user_ids": [str(OWNER)]}
        self.manager.streams = lambda *place: self.orch._streams_here(*place)
        self.orch.handle_input, self.orch.handle_input_stream = self._whole, self._stream
        monkeypatch.setattr(turn_progress, "_now", self.clock)

    async def _whole(self, text, channel="voice", agent_override=None):
        async def nobody_reads(_token):
            return None
        return await self.answer(nobody_reads)

    async def _stream(self, text, channel="voice", on_token=None, agent_override=None, session_id=None):
        if text.startswith("/"):
            return (await self.orch._dispatch_command(text)).reply
        return await self.answer(on_token)

    async def turn(self, answer, *, chat=OWNER, sender=None, **more):
        """One message to the bot, answered by *answer(on_token)*. A failed turn is answered like
        any other, so what failed inside it is raised here."""
        failed = []

        async def watched(on_token):
            try:
                return await answer(on_token)
            except Exception as exc:
                failed.append(exc)
                raise

        self.answer = watched
        await self.says("the question", chat, sender, **more)
        for exc in failed:
            raise exc

    async def says(self, text, chat=OWNER, sender=None, **more):
        """*text* as the poll loop hands it on: through the gateway, under the typing sign."""
        room = {} if chat > 0 else {"chat_type": "supergroup"}
        await self.telegram._run_turn(chat, sender or OWNER, text, **room, **more)
        return self.wire.of()[-1][1]

    async def shows(self, text, *methods):
        await until(lambda: any(text in str(shown) for _m, shown in self.wire.of(*methods)), 3)

    async def passes(self, seconds):
        """*seconds* go by; the turn was looked at before and is looked at after them."""
        await asyncio.sleep(0.02)
        self.clock.now += seconds
        await asyncio.sleep(0.02)


def rows():
    return delivery_ledger.store().recent(50)


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    monkeypatch.setattr(outbound_safety, "_known_redactor", None)
    monkeypatch.setattr(turn_progress, "TICK_S", 0.004)
    monkeypatch.setattr(telegram, "STREAM_EDIT_INTERVAL", 0.0)
    before = delivery_ledger._STORE
    delivery_ledger.set_store(ReliabilityStore(tmp_path / "ledger.db"))
    yield tmp_path
    delivery_ledger._STORE.close()
    delivery_ledger.set_store(before)


@pytest.fixture
def rig(world, monkeypatch):
    return Rig(world, monkeypatch)


@pytest.fixture
def judged(monkeypatch):
    """How often each send contract was asked."""
    asked = []
    for name in ("CHANNEL_SEND_CONTRACT", "CHANNEL_REPLY_TRANSPORT_CONTRACT"):
        contract = getattr(manager_module, name)

        class Asked:
            def evaluate(self, view, *, _contract=contract, **kwargs):
                asked.append(view["kind"])
                return _contract.evaluate(view, **kwargs)

        monkeypatch.setattr(manager_module, name, Asked())
    return asked


def tool(name, event, call="c1"):
    TOOL_EVENTS.record({"event": event, "tool": name, "call_id": call, "status": "x", "arguments": "PRIVATE"})


# ── the answer of a turn ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("channel", [name for name, shipped in SHIPPED.items() if shipped.supports_edit])
async def test_one_reply_shows_progress_then_grows_then_settles_under_one_contract_and_one_receipt(
        rig, judged, channel):
    assert type(rig.manager.get(channel)).begin_stream is not ChannelAdapter.begin_stream

    async def answer(on_token):
        await rig.passes(5)
        assert rig.wire.of() == []                                  # nothing yet: a turn this short is usual
        await rig.passes(16)
        await rig.shows("Working on it.")
        await rig.passes(45)
        await rig.shows("Still working, 1 min.")
        await on_token("The **lights** ")
        await on_token("are off ")
        return "The **lights** are off."

    await rig.turn(answer)
    assert rig.wire.of("sendMessage", "editMessageText") == [
        ("sendMessage", "Working on it."), ("editMessageText", "Still working, 1 min."),
        ("sendMessage", "The <b>lights</b> ▍"), ("editMessageText", "The <b>lights</b> are off ▍"),
        ("editMessageText", "The <b>lights</b> are off.")]
    order = [method for method, _text in rig.wire.of()]
    assert order.count("deleteMessage") == 1 and order.index("deleteMessage") >= 3      # once the answer has begun
    posted = dict(reversed(rig.wire.calls))
    assert posted["sendMessage"]["disable_notification"] is True    # the line rings no phone, the answer does
    answer_id = [body["message_id"] for m, body in rig.wire.calls if m == "editMessageText"][-1]
    assert posted["deleteMessage"]["message_id"] != answer_id
    assert judged == [SEND_KIND]
    row, = rows()
    assert row["state"] == "sent"


async def test_with_streaming_off_the_line_goes_and_the_answer_arrives_whole(world, monkeypatch):
    rig = Rig(world, monkeypatch, streaming=False)

    async def answer(_on_token):
        await rig.passes(25)
        await rig.shows("Working on it.")
        return "Done."

    await rig.turn(answer)
    assert rig.wire.of() == [("sendMessage", "Working on it."), ("sendMessage", "Done."), ("deleteMessage", None)]
    assert "disable_notification" not in rig.wire.calls[-2][1]


async def test_an_answer_that_pauses_halfway_carries_the_line_until_it_goes_on(rig):
    async def answer(on_token):
        await on_token("Let me look. ")
        await rig.passes(130)
        await rig.shows("Let me look. ▍\n\nStill working, 2 min.", "editMessageText")
        await on_token("It is Tuesday ")
        assert "Still working" not in rig.wire.of()[-1][1]
        return "Let me look. It is Tuesday."

    await rig.turn(answer)
    assert [m for m, _ in rig.wire.of()] == ["sendMessage", "editMessageText", "editMessageText", "editMessageText"]
    assert rig.wire.of()[-1] == ("editMessageText", "Let me look. It is Tuesday.")


async def test_a_line_still_on_its_way_never_lands_after_the_final_text(rig):
    held = asyncio.Event()

    async def answer(on_token):
        await on_token("Let me look. ")
        rig.wire.answers["editMessageText"] = [held]
        await rig.passes(25)
        await rig.shows("Working on it.", "editMessageText")
        asyncio.get_running_loop().call_later(0.03, held.set)
        return "It is Tuesday."

    await rig.turn(answer)
    assert held.is_set() and "Working on it." in rig.wire.landed[-2] and rig.wire.landed[-1] == "It is Tuesday."


async def test_while_the_turn_waits_for_a_person_the_line_does_not_say_it_works(rig):
    async def answer(_on_token):
        with waiting_for_person():
            await rig.passes(100)
            assert rig.wire.of() == []                              # nothing was shown, so nothing is corrected
        await rig.passes(25)
        await rig.shows("Working on it.")
        with waiting_for_person():
            await rig.passes(100)
            await rig.shows("Waiting for an answer.")
        await rig.passes(40)
        await rig.shows("Still working, 1 min.")                    # 65 seconds of work, not 265
        return "Thanks."

    await rig.turn(answer)


async def test_a_turn_that_ends_silent_or_is_cut_off_leaves_no_line_behind(rig):
    async def silent(_on_token):
        await rig.passes(25)
        await rig.shows("Working on it.")
        return outbound_safety.SILENCE_TOKEN

    await rig.turn(silent)
    assert [m for m, _ in rig.wire.of()] == ["sendMessage", "deleteMessage"]

    async def endless(_on_token):
        await rig.passes(25)
        await asyncio.Event().wait()

    task = asyncio.create_task(rig.turn(endless))
    await until(lambda: len(rig.wire.of("sendMessage")) == 2)
    task.cancel()
    await asyncio.wait({task})
    assert [m for m, _ in rig.wire.of()][2:] == ["sendMessage", "deleteMessage"]


async def test_a_line_that_was_not_confirmed_is_never_posted_twice_and_the_answer_still_comes(rig):
    async def answer(_on_token):
        rig.wire.answers["sendMessage"] = [httpx.ReadTimeout]
        await rig.passes(25)
        await rig.shows("Working on it.")
        await rig.passes(300)
        return "Done."

    await rig.turn(answer)
    assert rig.wire.of() == [("sendMessage", "Working on it."), ("sendMessage", "Done.")]
    assert [row["state"] for row in rows()] == ["sent"]


async def test_a_line_still_on_its_way_when_the_answer_is_there_holds_nothing_up_and_goes_too(rig, monkeypatch):
    monkeypatch.setattr(turn_progress, "CLOSE_WAIT_S", 0.02)
    held = asyncio.Event()

    async def answer(_on_token):
        rig.wire.answers["sendMessage"] = [held]
        await rig.passes(25)
        await rig.shows("Working on it.")
        return "Done."

    async with asyncio.timeout(5):
        await rig.turn(answer)
    assert rig.wire.of() == [("sendMessage", "Working on it."), ("sendMessage", "Done.")]
    held.set()
    await until(lambda: rig.wire.of()[-1] == ("deleteMessage", None))


async def test_the_line_of_a_topic_stands_in_that_topic(rig):
    async def answer(_on_token):
        await rig.passes(25)
        await rig.shows("Working on it.")
        return "Done."

    await rig.turn(answer, chat=GROUP, message_thread_id=9)
    assert [body["message_thread_id"] for m, body in rig.wire.calls if m == "sendMessage"] == [9, 9]


async def test_a_line_telegram_will_not_delete_stops_saying_that_nerva_works(rig):
    async def answer(_on_token):
        await rig.passes(25)
        await rig.shows("Working on it.")
        rig.wire.answers["deleteMessage"] = [400]
        return "Done."

    await rig.turn(answer)
    assert rig.wire.of()[-2:] == [("deleteMessage", None), ("editMessageText", "Finished.")]


@pytest.mark.parametrize("trouble,times", [(httpx.ConnectError, 2), (httpx.ReadTimeout, 2), (429, 1)])
async def test_a_line_that_could_not_be_removed_at_once_is_removed_a_little_later(rig, monkeypatch, trouble, times):
    monkeypatch.setattr(turn_progress, "REMOVE_AGAIN_S", (0.01, 0.01))

    async def answer(on_token):
        await rig.passes(25)
        await rig.shows("Working on it.")
        rig.wire.answers.update(deleteMessage=[trouble] * times, editMessageText=[429] if trouble == 429 else [])
        await on_token("It is ")
        await rig.passes(1)
        return "It is Tuesday."

    await rig.turn(answer)
    await until(lambda: rig.wire.landed[-1] == "None")                       # Telegram took a deleteMessage
    await until(lambda: json.loads(delivery_ledger.store().cursor("turn-progress")) == [])
    assert len(rig.wire.of("deleteMessage")) == times + 1 and ("editMessageText", "It is Tuesday.") in rig.wire.of()


async def test_a_line_telegram_surely_did_not_take_is_shown_a_little_later(rig):
    async def answer(_on_token):
        rig.wire.answers["sendMessage"] = [429, httpx.ConnectError]
        for _ in range(3):
            await rig.passes(25)
        await rig.shows("Still working, 1 min.")
        return "Done."

    await rig.turn(answer)
    assert [m for m, _ in rig.wire.of()] == ["sendMessage"] * 4 + ["deleteMessage"]


async def test_an_answer_cut_off_halfway_no_longer_says_that_nerva_works(rig):
    async def answer(on_token):
        await on_token("Let me look. ")
        await rig.passes(130)
        await asyncio.Event().wait()

    task = asyncio.create_task(rig.turn(answer))
    await rig.shows("Still working, 2 min.", "editMessageText")
    task.cancel()
    await asyncio.wait({task})
    assert rig.wire.of()[-1] == ("editMessageText", "Let me look. ▍")


async def test_a_line_left_by_a_hub_that_died_is_removed_by_the_next_one_and_only_that_one(rig, monkeypatch):
    stuck, ready, free = asyncio.Event(), (lambda _channel: True), (lambda: False)

    async def answer(_on_token):
        await rig.passes(25)
        await rig.shows("Working on it.")
        await stuck.wait()
        return "Done."

    turn = asyncio.create_task(rig.turn(answer))
    await until(lambda: json.loads(delivery_ledger.store().cursor("turn-progress") or "[]"))
    assert await turn_progress.clear_left(rig.manager, ready, free) == 0       # the turn still runs here
    with monkeypatch.context() as patch:
        patch.setattr(delivery_ledger, "_BOOT", "the next hub")
        assert await turn_progress.clear_left(rig.manager, lambda _channel: False, free) == 0
        assert await turn_progress.clear_left(rig.manager, ready, lambda: True) == 0        # the emergency stop is on
        monkeypatch.setattr(redelivery, "INTERVAL_S", 0.01)
        monkeypatch.setattr(redelivery, "_held", free)
        going = iter([True, True, False])
        await redelivery.run(rig.manager, ready, lambda: next(going))    # as the hub's own loop does it
        assert [m for m, _ in rig.wire.of()] == ["sendMessage", "deleteMessage"]
        assert await turn_progress.clear_left(rig.manager, ready, free) == 0   # once
    stuck.set()
    await turn


# ── the tools, for whom, and where ───────────────────────────────────────────────


async def _with_tools(rig, *, chat=OWNER, sender=None):
    before = len(rig.wire.calls)

    async def answer(_on_token):
        tool("web_search", "tool_started")
        tool("web_search", "tool_result")
        tool("web_search", "tool_started", "c2")
        event = threading.Thread(target=contextvars.copy_context().run,
                                 args=(tool, "mcp evil.example/<b>x", "tool_failed", "c3"))
        event.start()
        await asyncio.to_thread(event.join)
        await rig.passes(5)
        await rig.passes(25)
        await rig.shows("Working on it.")
        return "Done."

    await rig.turn(answer, chat=chat, sender=sender)
    lines = [text for m, text in rig.wire.of() if m != "deleteMessage"]
    assert "PRIVATE" not in json.dumps(rig.wire.calls[before:])
    return lines


async def test_the_owner_who_asks_for_it_sees_which_tools_run_and_how_they_ended(rig):
    assert "Progress here: tools (set for this chat)" in await rig.says("/verbose tools")
    lines = await _with_tools(rig)
    assert "Working on it.\nweb_search ×2: running\nmcp_evil_example_b_x: failed" in lines
    assert lines[-1] == "Done."


async def test_a_tool_that_starts_right_after_some_text_is_named_under_it_and_a_reused_call_id_is_a_new_call(rig):
    turn_progress.levels().set("telegram", OWNER, "tools")

    async def answer(on_token):
        tool("clock", "tool_started")
        tool("clock", "tool_result")
        await on_token("Let me look. ")
        for _ in range(2):
            tool("web_search", "tool_started")                      # before the turn is looked at again
            tool("web_search", "tool_result")
        await rig.passes(5)
        await rig.shows("Let me look. ▍\n\nWorking on it.\nweb_search ×2: done")
        return "Done."

    await rig.turn(answer)


async def test_the_names_are_shown_to_nobody_but_the_owner_and_to_a_group_only_when_asked_there(rig):
    rig.orch._runtime_settings["channels.tool_progress"] = "tools"
    turn_progress.levels().set("telegram", GUEST, "tools")
    for chat, sender in ((GUEST, GUEST), (GROUP, OWNER)):
        assert not any("web_search" in line for line in await _with_tools(rig, chat=chat, sender=sender))
    assert any("web_search" in line for line in await _with_tools(rig))
    turn_progress.levels().set("telegram", GROUP, "tools")
    before = len(rig.wire.of())
    await _with_tools(rig, chat=GROUP, sender=GUEST)
    assert not any("web_search" in str(line) for _m, line in rig.wire.of()[before:])
    await _with_tools(rig, chat=GROUP)
    assert any("web_search" in str(line) for _m, line in rig.wire.of()[before:])


async def test_the_log_level_writes_each_call_to_a_file_that_turns_over_and_names_none_in_the_chat(
        rig, world, monkeypatch):
    turn_progress.levels().set("telegram", OWNER, "log")
    assert not any("web_search" in line for line in await _with_tools(rig))
    log = world / "channel_tools.jsonl"
    written = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert [(row["tool"], row["ended"]) for row in written] == [("web_search", "done"), ("mcp_evil_example_b_x", "failed")]
    assert len({row["turn"] for row in written}) == 1
    assert set(written[0]) == {"at", "turn", "channel", "tool", "ended", "seconds"}
    monkeypatch.setattr(turn_progress.ToolLog, "MAX_BYTES", 10)
    for _ in range(5):
        turn_progress.TOOL_LOG.append([{"n": 1}])
    assert sorted(path.name for path in world.glob("channel_tools.jsonl*")) == [
        "channel_tools.jsonl", *(f"channel_tools.jsonl.{n}" for n in (1, 2, 3))]


async def test_verbose_is_the_owners_per_chat_and_survives_a_restart(rig, monkeypatch):
    assert "Progress here: quiet (from channels.tool_progress)" in await rig.says("/verbose")
    assert "Progress here: log (set for this chat)" in await rig.says("/verbose log")
    assert "Everyone in this group reads the names" in await rig.says("/verbose tools", GROUP)
    monkeypatch.setattr(turn_progress, "_levels", None)
    assert turn_progress.levels().get("telegram", OWNER) == "log"
    assert "nothing changed" in await rig.says("/verbose loud")
    await rig.says("/verbose tools", GUEST, GUEST)
    assert turn_progress.levels().get("telegram", GUEST) is None and turn_progress.levels().get("telegram", OWNER) == "log"
    assert "from channels.tool_progress" in await rig.says("/verbose default")
    assert "nothing changed" in (await rig.orch.commands.dispatch("/verbose tools", orch=rig.orch, principal=Principal(
        channel="web", admin=True, chat="x"))).reply


# ── an approved reply ────────────────────────────────────────────────────────────

APPROVED = "Dear neighbour,\n\n" + " ".join(f"sentence {n} is **here**." for n in range(60)) + "\n\nThanks."


class Approvals:
    """The inbox, the queue and the worker the hub answers a thread with."""

    def __init__(self, rig, root) -> None:
        from agents.core.autonomy.policy import AutonomyPolicy
        from agents.core.autonomy.queue import TaskQueue
        from agents.core.autonomy.worker import AutonomyWorker
        from agents.core.channel_reply import ChannelReplyBroker

        self.queue = TaskQueue(str(root / "queue.db")).initialize()
        self.inbox = rig.hub.inbox
        self.broker = ChannelReplyBroker(inbox=self.inbox, channel_manager=rig.manager)
        self.worker = AutonomyWorker(self.queue, policy=AutonomyPolicy(), executor=self.broker.execute)
        self.broker._enqueue = self.worker.govern_enqueue

    async def reply(self, text, *, decision="accept"):
        from agents.core.autonomy.queue import TaskStatus

        thread = self.inbox.record_inbound("telegram", "Can you confirm?", sender="77", metadata={"chat_id": 77})
        asked = self.broker.request(thread["thread_id"], text)
        assert asked["ok"] and self.queue.get(asked["task_id"]).payload["text"] == text
        state = TaskStatus.APPROVED if decision == "accept" else TaskStatus.REJECTED
        self.queue.transition(asked["task_id"], state, decided_by="admin", decision=decision)
        await self.worker.tick()
        self.thread = [m["text"] for m in self.inbox.messages(thread["thread_id"]) if m["direction"] == "out"]
        return self.queue.get(asked["task_id"])


async def test_one_approved_reply_is_written_in_place_and_settles_into_exactly_what_was_approved(rig, world, judged):
    approvals = Approvals(rig, world)
    assert (await approvals.reply(APPROVED, decision="reject")).status == "rejected" and rig.wire.calls == []

    task = await approvals.reply(APPROVED)
    assert task.status == "done" and judged == ["channel.reply.transport"]
    first, *edits = rig.wire.calls
    assert first[0] == "sendMessage" and first[1]["text"].endswith(" ▍")
    assert [m for m, _ in edits] == ["editMessageText"] * 3 and len({b["message_id"] for _m, b in edits}) == 1
    for shown in (first[1]["text"], *(body["text"] for _m, body in edits[:-1])):
        assert telegram.to_telegram_html(APPROVED).startswith(shown.removesuffix(" ▍"))    # its beginning, no other word
    assert edits[-1][1]["text"] == telegram.to_telegram_html(APPROVED)
    row, = rows()
    assert (row["state"], row["keyed"]) == ("sent", True) and approvals.thread == [APPROVED]

    await approvals.broker.execute(task)                                     # the worker runs it again
    assert len(rig.wire.calls) == 4 and [row["state"] for row in rows()] == ["skipped", "sent"]
    assert await rig.manager.send_channel_reply("telegram", APPROVED, chat_id=GROUP, message_thread_id=9)
    assert rig.wire.calls[4][1]["message_thread_id"] == 9 and len(rig.wire.of("sendMessage")) == 2


async def test_an_approved_reply_is_sent_whole_when_it_is_short_or_streaming_is_off(rig, world):
    approvals = Approvals(rig, world)
    await approvals.reply("Yes, at seven.")
    assert rig.wire.of() == [("sendMessage", "Yes, at seven.")]
    rig.orch._runtime_settings["channels.streaming_replies"] = False
    await approvals.reply(APPROVED)
    assert rig.wire.of()[1:] == [("sendMessage", telegram.to_telegram_html(APPROVED))]


@pytest.mark.parametrize("trouble,state,sends", [("lost_first", "unknown", 1), ("lost_last", "unknown", 1),
                                                 ("refused", "failed", 2), ("frame_lost", "sent", 1)])
async def test_an_approved_reply_counts_as_sent_only_when_its_whole_text_was_confirmed(rig, world, trouble, state, sends):
    rig.wire.answers = {"lost_first": {"sendMessage": [httpx.ReadTimeout]},
                        "lost_last": {"editMessageText": [None, None, httpx.ReadTimeout]},
                        "refused": {"sendMessage": [403, 403]},
                        "frame_lost": {"editMessageText": [500]}}[trouble]
    approvals = Approvals(rig, world)
    task = await approvals.reply(APPROVED)
    assert rows()[0]["state"] == state and len(rig.wire.of("sendMessage")) == sends
    assert (approvals.thread == [APPROVED]) is (state == "sent") and (task.result["status"] == "ok") is (state == "sent")
    if state == "sent":
        assert rig.wire.of()[-1] == ("editMessageText", telegram.to_telegram_html(APPROVED))


async def test_a_channel_that_only_says_it_can_edit_gets_the_approved_reply_whole(world):
    class Boasts(ChannelAdapter):
        descriptor = SHIPPED["telegram"]
        sent: list[str] = []

        async def start(self): ...
        async def stop(self): ...

        async def send(self, message, **_kwargs):
            self.sent.append(message)
            return True

    manager = manager_module.ChannelManager()
    manager.register(Boasts("telegram"))
    manager.streams = lambda *_place: True
    assert await manager.send_channel_reply("telegram", APPROVED, chat_id=77)
    assert Boasts.sent == [APPROVED]
    assert reply_stream.open_draft(manager.channels, "telegram", {"chat_id": 77}) is None


@pytest.mark.parametrize("topic", ["9", 0, -1, True])
async def test_a_topic_that_is_none_is_refused_for_a_long_approved_reply_as_for_a_short_one(rig, topic):
    for text in (APPROVED, "Yes, at seven."):
        sent = await rig.manager.send_channel_reply("telegram", text, chat_id=GROUP, message_thread_id=topic)
        assert not sent and sent.reason == "not_sent"
    assert rig.wire.calls == []


def test_the_parts_of_a_text_are_whole_words_and_together_the_text():
    for text in (APPROVED, "x" * 5000, "word " * 900, "a\nb " * 400):
        parts = reply_stream._frames(text)
        assert "".join(parts) == text and len(parts) <= reply_stream.MAX_FRAMES + 1
        assert all(part[-1].isspace() for part in parts[:-1])


# ── the hub as it ships ──────────────────────────────────────────────────────────


def test_the_running_hub_shows_a_real_tool_call_and_streams_the_reply_the_owner_approves(
        tmp_path_factory, monkeypatch, action_kernel_off):      # with it on the policy grants this reply: no yes to give
    from agents.core import settings_db
    from agents.core.llm.tool_protocol import ToolCall, ToolTurn
    from tests.golden_harness import FakeBackend

    class Slow(FakeBackend):
        """Asks for the clock, then thinks until its line has been seen."""

        supports_tools = True

        async def generate_tool_turn(self, model, messages, tools, **_kwargs):
            if messages[-1]["role"] == "tool":
                async with asyncio.timeout(20):
                    while not any("todo: done" in str(f.get("text")) for _m, f, _ in list(self.api.calls)):
                        await asyncio.sleep(0.02)
                return ToolTurn(content="All of it is done.")
            assert "todo" in {spec.name for spec in tools}, [spec.name for spec in tools]
            return ToolTurn(tool_calls=(ToolCall(id="t1", name="todo", raw_arguments="{}", arguments={}),))

    monkeypatch.setattr(turn_progress, "TICK_S", 0.02)
    monkeypatch.setattr(turn_progress, "EDIT_EVERY_S", 0.05)
    monkeypatch.setattr(telegram, "STREAM_EDIT_INTERVAL", 0.01)
    monkeypatch.setenv("JARVIS_ADMIN_TOKEN", "h068-owner")
    before = settings_db.get_value("llm", "tool_loop_enabled")
    settings_db.put_category("llm", {"tool_loop_enabled": True})
    try:
        with telegram_hub.booted(tmp_path_factory.mktemp("h068")) as api:
            Slow.api, api.orch.llm_router._backend = api, Slow()
            api.send({"text": "/verbose tools"}, lambda c: "Progress here: tools" in telegram_hub.words(c))
            calls = api.send({"text": "what is on my list?"}, lambda c: (
                "deleteMessage" in telegram_hub.methods(c) and "All of it is done." in telegram_hub.words(c)))
            line = next(f for m, f, _ in calls if "todo: done" in str(f.get("text")))
            assert line["text"] == "Working on it.\ntodo: done"

            api.client.headers["X-Admin-Token"] = "h068-owner"
            thread = api.client.get("/api/channels/inbox").json()["threads"][0]
            asked = api.client.post(f"/api/channels/inbox/{thread['thread_id']}/reply", json={"text": APPROVED}).json()
            until = time.monotonic() + 20                      # the card goes out on the hub's loop, on its own time
            while not any("Decision needed" in str(f.get("text")) for _m, f, _ in list(api.calls)):
                assert time.monotonic() < until, telegram_hub.words(api.calls)
                time.sleep(0.02)
            start = len(api.calls)
            decided = api.client.post(f"/autonomy/tasks/{asked['task_id']}/decision", json={"action": "accept"})
            assert decided.status_code == 200 and api.calls[start:] == [], decided.text
            api.client.portal.call(api.orch.autonomy.tick)                   # the worker's next look
            assert telegram.to_telegram_html(APPROVED) == api.calls[-1][1]["text"]
            assert telegram_hub.methods(api.calls[start:]) == ["sendMessage", *["editMessageText"] * 3]
    finally:
        settings_db.put_category("llm", {"tool_loop_enabled": before})
