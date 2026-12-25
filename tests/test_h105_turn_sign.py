"""H105: a person sees that a turn began, that it still works, and how it ended.

On Telegram the message itself carries the sign (a reaction), beside the typing sign and the
"Still working" line (tests/test_h090_channel_contract.py, tests/test_h068_turn_progress.py). In front
of the hub's microphone the listening state says it. The adapter, the gateway, the turn and the ledger
are the hub's; Telegram's side of the wire keeps every request in order.
"""
from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
import time
from datetime import UTC
from types import SimpleNamespace

import httpx
import pytest

from agents.core import settings_db, turn_outcome
from agents.core.channels import (
    base,
    catalog,
    delivery_ledger,
    outbound_safety,
    redelivery,
    telegram,
    turn_progress,
    turn_sign,
)
from agents.core.channels.delivery_ledger import ReliabilityStore
from agents.core.channels.inbound_policy import InboundPolicy
from agents.core.channels.voice import VoiceChannel
from agents.core.voice import listening
from agents.core.voice.pipeline import VoicePipeline
from tests.reply_hub import OWNER, until
from tests.test_h068_turn_progress import GROUP, GUEST, Rig

STRANGER = 99
SEEN, DONE, WAITS, NOT_DONE = "👀", "👍", "🙏", "👎"
#: The part of Telegram's own list (Bot API, ReactionTypeEmoji) that the signs are taken from.
ALLOWED = {"👍", "👎", "👀", "🙏", "👌", "🤔"}
_numbers = itertools.count(100)


class Chat(Rig):
    """The hub's Telegram path; a message arrives as Telegram's update does."""

    async def arrives(self, answer=None, *, chat=OWNER, sender=None, text="the question", message_id=None):
        if answer is not None:
            self.answer = answer
        message_id = message_id or next(_numbers)
        await self.telegram._handle_update({"update_id": next(_numbers), "message": {
            "message_id": message_id, "date": int(time.time()), "text": text,
            "from": {"id": sender or OWNER},
            "chat": {"id": chat, "type": "private" if chat > 0 else "supergroup"}}})
        return message_id

    def signs(self, message_id=None):
        """The reactions set on a message (or on any), in order; "" is one taken off."""
        return ["".join(r["emoji"] for r in body["reaction"]) for method, body in self.wire.calls
                if method == "setMessageReaction" and message_id in (None, body["message_id"])]

    def order(self):
        return [method for method, _body in self.wire.calls]


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    monkeypatch.setenv("JARVIS_INBOUND_BATCH_MS", "0")
    monkeypatch.setattr(outbound_safety, "_known_redactor", None)
    monkeypatch.setattr(base, "TYPING_AFTER_S", 0.02)
    monkeypatch.setattr(base, "TYPING_EVERY_S", 0.02)
    monkeypatch.setattr(telegram, "STREAM_EDIT_INTERVAL", 0.0)
    before = delivery_ledger._STORE
    delivery_ledger.set_store(ReliabilityStore(tmp_path / "ledger.db"))
    yield tmp_path
    delivery_ledger._STORE.close()
    delivery_ledger.set_store(before)


@pytest.fixture
def chat(ledger, monkeypatch):
    return Chat(ledger, monkeypatch)


@pytest.fixture
def reactions():
    before = settings_db.get_value("channels", "turn_reactions", "private")
    yield lambda where: settings_db.put_category("channels", {"turn_reactions": where})
    settings_db.put_category("channels", {"turn_reactions": before})


async def slowly(chat):
    """The turn runs until its message carries the first sign."""
    count = chat.signs().count(SEEN)
    await until(lambda: chat.signs().count(SEEN) > count)


# ── start, progress, end ─────────────────────────────────────────────────────


async def test_a_slow_message_shows_that_it_was_taken_up_then_progress_then_that_it_was_answered(chat):
    async def answer(on_token):
        await until(lambda: chat.order().count("sendChatAction") >= 3)
        await on_token("It is ")
        return "It is Tuesday."

    message = await chat.arrives(answer)
    assert chat.signs(message) == chat.signs() == [SEEN, DONE]
    order = chat.order()
    assert order.index("setMessageReaction") < order.index("sendMessage") < order.index("editMessageText")
    assert order[-1] == "setMessageReaction"                          # the end is said after the answer is there
    sent = chat.wire.calls[-1][1]
    assert sent == {"chat_id": OWNER, "message_id": message, "reaction": [{"type": "emoji", "emoji": DONE}]}
    await asyncio.sleep(0.06)
    assert chat.order() == order                                      # and nothing goes on after it
    row, = delivery_ledger.store().recent(10)
    assert row["state"] == "sent"                                     # a sign has no receipt
    assert set(telegram.TURN_SIGNS.values()) <= ALLOWED
    assert catalog.SHIPPED["telegram"].supports_reactions


async def test_a_message_answered_at_once_carries_no_sign(chat, monkeypatch):
    monkeypatch.setattr(base, "TYPING_AFTER_S", 5.0)

    async def answer(_on_token):
        turn_outcome.record_turn_completion("answered")
        return "Yes."

    await chat.arrives(answer)
    assert chat.order() == ["sendMessage"]


def _settled(kind, *, queued=False):
    async def answer(_on_token):
        if queued:
            turn_outcome.record_tool_queued()
        turn_outcome.record_turn_completion(kind)
        return "Here is what happened."
    return answer


async def _breaks(_on_token):
    raise RuntimeError("synthetic")


async def _chooses_silence(_on_token):
    return outbound_safety.SILENCE_TOKEN


async def _writes_nothing(_on_token):
    return ""


@pytest.mark.parametrize("answer, sign", [
    (_settled("refused"), NOT_DONE), (_settled("failed"), NOT_DONE), (_settled("timeout"), NOT_DONE),
    (_settled("unavailable"), NOT_DONE), (_settled("partial"), NOT_DONE),
    (_settled("pending_approval"), WAITS), (_settled("answered", queued=True), WAITS),
    (_breaks, NOT_DONE), (_writes_nothing, NOT_DONE), (_chooses_silence, DONE),
], ids=["refused", "failed", "timeout", "unavailable", "partial", "pending", "queued", "raised", "empty", "silent"])
@pytest.mark.parametrize("person", [OWNER, GUEST])
async def test_any_other_end_is_shown_also_when_it_came_at_once(chat, monkeypatch, answer, sign, person):
    monkeypatch.setattr(base, "TYPING_AFTER_S", 5.0)
    message = await chat.arrives(answer, chat=person, sender=person)
    assert chat.signs(message) == [sign]


async def test_a_command_shows_whether_it_was_run(chat, monkeypatch):
    monkeypatch.setattr(base, "TYPING_AFTER_S", 5.0)

    async def as_the_hub_does(text, channel="telegram", **_kwargs):
        prepared = await chat.orch._dispatch_command(text)
        turn_sign.command_ended(prepared.status)
        return prepared.reply

    chat.orch.handle_input_stream = as_the_hub_does
    assert chat.signs(await chat.arrives(text="/verbose tools")) == []
    assert chat.signs(await chat.arrives(text="/verbose tools", chat=GUEST, sender=GUEST)) == [NOT_DONE]


async def test_a_message_over_the_rate_limit_is_marked_although_no_words_come(chat, monkeypatch):
    monkeypatch.setattr(chat.hub.gateway, "_check_rate_limit", lambda _channel: False)
    message = await chat.arrives(_settled("answered"))
    assert chat.signs(message) == [NOT_DONE] and "sendMessage" not in chat.order()


@pytest.mark.parametrize("trouble, last", [(403, NOT_DONE), (httpx.ReadTimeout, ""), (httpx.ConnectError, "")])
async def test_an_answer_that_did_not_get_through_is_not_called_done(chat, monkeypatch, trouble, last):
    """Refused: it is not there. Not confirmed, or sent again later: nothing is claimed."""
    monkeypatch.setattr(base, "RESEND_AFTER_S", (0.0, 0.0))

    async def answer(_on_token):
        await slowly(chat)
        chat.wire.answers["sendMessage"] = [trouble] * 3
        return "It is Tuesday."

    assert chat.signs(await chat.arrives(answer)) == [SEEN, last]


@pytest.mark.parametrize("text", ["/restart", "the asked answer", "/a command of a question"])
async def test_a_reply_sent_beside_the_model_that_does_not_arrive_is_not_called_done(chat, monkeypatch, text):
    """/restart, an answer to a waiting question and that question's own commands reply by themselves."""
    async def command(_source, said, _options):
        return "Skipped." if said.startswith("/a ") else None

    waiting = SimpleNamespace(bind=lambda *_: contextlib.nullcontext(), command=command,
                              intercept=lambda _source, said: "Noted." if said == "the asked answer" else None)
    monkeypatch.setattr(chat.orch, "_pending_input_service", lambda: waiting)
    chat.wire.answers["sendMessage"] = [403] * 3
    assert chat.signs(await chat.arrives(text=text)) == [NOT_DONE]
    assert chat.order().count("sendMessage") == 1


async def test_a_turn_that_is_cut_off_takes_its_sign_back(chat):
    async def endless(_on_token):
        await asyncio.Event().wait()

    task = asyncio.create_task(chat.arrives(endless))
    await until(chat.signs)
    task.cancel()
    await asyncio.wait({task})
    assert chat.signs() == [SEEN, ""]


# ── for whom, and on which message ───────────────────────────────────────────


@pytest.mark.parametrize("where, private, group", [("private", [SEEN, DONE], []), ("off", [], []),
                                                   ("everywhere", [SEEN, DONE], [SEEN, DONE]), ("?", [], [])])
async def test_the_setting_says_where_messages_are_marked(chat, reactions, where, private, group):
    reactions(where)

    async def answer(_on_token):
        typing = chat.order().count("sendChatAction")
        await until(lambda: chat.order().count("sendChatAction") > typing + 1)
        return "Yes."

    chat.telegram._bot_id, chat.telegram._bot_username = 1, "rig_bot"
    assert chat.signs(await chat.arrives(answer)) == private
    message = await chat.arrives(answer, chat=GROUP, text="@rig_bot what day is it?")
    assert "sendMessage" in chat.order() and chat.signs(message) == group


async def test_a_setting_that_cannot_be_read_costs_the_sign_and_not_the_answer(chat, monkeypatch):
    def broken(*_args):
        raise OSError("synthetic")

    with monkeypatch.context() as patch:
        patch.setattr(telegram, "get_value", broken)
        await chat.arrives(_settled("refused"))
    assert chat.order() == ["sendMessage"]


async def test_nobody_nerva_does_not_answer_gets_a_sign(chat, reactions):
    reactions("everywhere")
    held = await chat.arrives(_breaks, chat=STRANGER, sender=STRANGER)
    unaddressed = await chat.arrives(_breaks, chat=GROUP, text="between others")
    assert chat.signs(held) == chat.signs(unaddressed) == []


@pytest.mark.parametrize("closes, signs", [("before", []), ("meanwhile", [SEEN, ""])])
async def test_a_message_outside_the_owners_hours_is_never_marked_as_answered(chat, closes, signs):
    """H111: the person is told the hours. The rule may be saved while the message is being looked at."""
    opens = (time.gmtime().tm_hour + 6) % 24
    closed = {"telegram": {"hours": [f"daily {opens:02}:00-{(opens + 1) % 24:02}:00"]}}
    table = dict(closed) if closes == "before" else {}
    policy = InboundPolicy(rules=lambda: table, zone=lambda: UTC)
    chat.telegram.inbound = chat.hub.gateway.inbound = policy

    async def looks_for_a_question(_text, **_about):
        await asyncio.sleep(0.06)                                     # longer than the first sign waits
        table.update(closed)
        return False

    chat.hub.gateway.pending_handler = looks_for_a_question
    message = await chat.arrives(_breaks, chat=GUEST, sender=GUEST)
    assert "This message was not passed on" in chat.wire.of("sendMessage")[-1][1]
    assert chat.signs(message) == chat.signs() == signs


async def test_a_burst_that_is_one_turn_is_marked_on_its_last_message_and_nowhere_in_the_send(
        ledger, monkeypatch):
    monkeypatch.setenv("JARVIS_INBOUND_BATCH_MS", "30")
    monkeypatch.setenv("JARVIS_INBOUND_BATCH_MAX_MS", "1000")
    chat = Chat(ledger, monkeypatch)
    first = await chat.arrives(_settled("refused"), text="look at this")
    last = await chat.arrives(text="what is it?")
    await chat.telegram._flush_all_turns()
    assert (chat.signs(first), chat.signs(last)) == ([], [NOT_DONE])
    assert not any("_message_id" in body for _method, body in chat.wire.calls)


async def test_two_messages_answered_side_by_side_keep_their_own_signs(chat):
    go_on = asyncio.Event()

    async def answer(_on_token):
        await go_on.wait()
        turn_outcome.record_turn_completion("answered")
        return "Yes."

    slow = asyncio.create_task(chat.arrives(answer, message_id=1))
    await until(lambda: chat.signs(1))
    chat.answer = _breaks
    await chat.arrives(chat=GUEST, sender=GUEST, message_id=2)
    go_on.set()
    await slow
    assert (chat.signs(1), chat.signs(2)) == ([SEEN, DONE], [NOT_DONE])


# ── Telegram does not take it ────────────────────────────────────────────────


@pytest.mark.parametrize("trouble", [400, 403, 500, httpx.ReadTimeout, httpx.ConnectError])
async def test_a_reaction_telegram_does_not_take_changes_nothing_in_the_turn(chat, monkeypatch, trouble):
    monkeypatch.setattr(turn_progress, "REMOVE_AGAIN_S", (0.01, 0.01))
    chat.wire.answers["setMessageReaction"] = [trouble] * 2

    async def answer(_on_token):
        await slowly(chat)
        return "It is Tuesday."

    await chat.arrives(answer)
    assert [body["text"] for method, body in chat.wire.calls if method == "sendMessage"] == ["It is Tuesday."]
    again = [] if trouble in (400, 403) else [DONE]                   # a refusal stands; the rest is tried again
    await until(lambda: chat.signs() == [SEEN, DONE, *again])


async def test_after_a_flood_answer_no_sign_goes_out_until_the_wait_is_over(chat, monkeypatch):
    monkeypatch.setattr(turn_progress, "REMOVE_AGAIN_S", (0.05, 0.3))
    monkeypatch.setattr(telegram, "SIGNS_REST_S", 0.2)
    chat.wire.answers["sendChatAction"] = [429]

    async def answer(_on_token):
        await until(lambda: "sendChatAction" in chat.order())
        await asyncio.sleep(0.1)                                      # five more signs were due
        return "It is Tuesday."

    await chat.arrives(answer)
    assert chat.order().count("sendChatAction") == 1 and "sendMessage" in chat.order()
    await until(lambda: chat.signs()[-1:] == [DONE])                  # said when the chat takes signs again


async def test_a_slow_reaction_neither_holds_the_next_message_nor_lands_after_the_last_one(chat, monkeypatch):
    monkeypatch.setattr(turn_sign, "CLOSE_WAIT_S", 0.02)
    held = asyncio.Event()
    chat.wire.answers["setMessageReaction"] = [held]

    async def answer(_on_token):
        await slowly(chat)
        return "It is Tuesday."

    async with asyncio.timeout(1):
        message = await chat.arrives(answer)
        await chat.arrives(_settled("refused"))
    assert chat.signs(message) == [SEEN]
    held.set()
    await until(lambda: chat.signs(message) == [SEEN, DONE])


async def test_a_sign_left_by_a_hub_that_died_is_taken_back_by_the_next_one_once(chat, monkeypatch):
    stuck = asyncio.Event()

    async def answer(_on_token):
        await stuck.wait()
        return "Yes."

    turn = asyncio.create_task(chat.arrives(answer))
    await until(chat.signs)
    with monkeypatch.context() as patch:
        patch.setattr(redelivery, "INTERVAL_S", 0.01)
        patch.setattr(redelivery, "_held", lambda: False)
        going = iter([True, True, False])
        await redelivery.run(chat.manager, lambda _channel: True, lambda: next(going))
        assert chat.signs() == [SEEN]                                 # the turn still runs here
        patch.setattr(delivery_ledger, "_BOOT", "the next hub")
        for _ in range(2):
            going = iter([True, True, False])
            await redelivery.run(chat.manager, lambda _channel: True, lambda going=going: next(going))
        assert chat.signs() == [SEEN, ""]
    stuck.set()
    await turn
    assert json.loads(delivery_ledger.store().cursor("turn-signs")) == []


# ── the hub's microphone ─────────────────────────────────────────────────────


async def test_the_microphone_channel_shows_thinking_for_the_whole_of_a_long_turn_then_speaking_then_ready(
        monkeypatch, tmp_path):
    clock = [0.0]
    monkeypatch.setattr(listening, "STATE", state := listening.ListeningState(clock=lambda: clock[0]))
    monkeypatch.setattr(listening, "REFRESH_SECONDS", 0.01)
    shown, during = [], []
    state.subscribe(lambda snap: shown.append(snap["state"]))

    async def answers(text, channel="voice", **_kwargs):
        for _ in range(4):                                            # four minutes
            clock[0] += 60
            await asyncio.sleep(0.03)
            during.append(state.snapshot()["state"])
        return f"answer to {text}"

    async def ready(value):
        return value

    channel = VoiceChannel(handler=answers)
    pipeline = VoicePipeline.__new__(VoicePipeline)
    pipeline.on_transcription = channel.handle_transcription
    pipeline.detector = type("Detector", (), {"running": True})()
    pipeline.stt = type("Stt", (), {"transcribe_async": staticmethod(lambda _path: ready("what day is it"))})()
    pipeline.tts = type("Tts", (), {"speak": staticmethod(lambda _text: ready("clip"))})()
    pipeline._record_audio = lambda: ready(str(tmp_path / "input_1.wav"))
    pipeline._play_audio = lambda _path: ready(None)
    await pipeline._capture_and_process("nerva")
    assert during == ["thinking"] * 4
    assert shown == ["listening", "thinking", "speaking", "armed"]
    await asyncio.sleep(0.03)
    assert state.snapshot()["state"] == "armed"


@pytest.mark.parametrize("said, mic_open", [("off", False), ("armed", True), ("listening", True)])
async def test_a_long_turn_does_not_talk_over_what_the_microphone_says_meanwhile(monkeypatch, said, mic_open):
    """It was let go, armed again or hears the next words while the answer is still thought about."""
    monkeypatch.setattr(listening, "STATE", state := listening.ListeningState())
    monkeypatch.setattr(listening, "REFRESH_SECONDS", 0.005)
    async with listening.holding(listening.HUB, "thinking"):
        listening.set_state(listening.HUB, said)
        await asyncio.sleep(0.04)
        assert (state.snapshot()["state"], state.snapshot()["mic_open"]) == (said, mic_open)
