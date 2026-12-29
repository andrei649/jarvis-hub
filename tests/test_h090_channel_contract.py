"""H090 — one contract for every channel: the same typed answer to a send, and the same rule for
sending again, for the typing sign and for the order of a conversation's turns.

The channel manager, the gateway, the orchestrator's channel turn, the delivery ledger and the three
shipped adapters are the real ones; the platform's side of the wire is a stand-in.
"""
from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from agents.core.autonomy.action_approvals import ActionApprovalQueue
from agents.core.channels import base, delivery_ledger, outbound, outbound_safety
from agents.core.channels.base import ChannelAdapter
from agents.core.channels.catalog import SHIPPED
from agents.core.channels.delivery_ledger import ReliabilityStore
from agents.core.channels.descriptor import REPLY_KIND, SEND_KIND, ChannelDescriptor
from agents.core.channels.gateway import Gateway
from agents.core.channels.manager import CardAttempt, ChannelManager
from agents.core.channels.media_delivery import DeliverableFile
from agents.core.channels.pairing import SenderPairing
from agents.core.channels.send_result import KINDS, SendResult
from agents.core.channels.telegram import TelegramChannel
from agents.core.channels.voice import VoiceChannel
from agents.core.channels.web import WebChannel
from agents.core.native_human_wait import native_human_wait_window
from tests.reply_hub import OWNER, Hub, until

GROUP, STRANGER = -100500, 666


class Wire(httpx.AsyncBaseTransport):
    """Telegram's side: *answers* scripts the first replies to each method, then all is taken."""

    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self.answers: dict[str, list] = {}
        self.updates: list[dict] = []
        self.number = 100

    async def handle_async_request(self, request):
        method = request.url.path.rsplit("/", 1)[-1]
        result: object = True
        if method == "getMe":
            result = {"id": 4242, "is_bot": True, "username": "rig_bot"}
        elif method == "getUpdates":
            offset = int(request.url.params.get("offset") or 0)
            result = [u for u in self.updates if u["update_id"] >= offset]
            if not result:
                await asyncio.sleep(0.01)
        elif method != "setMyCommands":
            raw = await request.aread()
            body = json.loads(raw) if request.headers.get("content-type") == "application/json" else {}
            self.calls.append((method, body))
            scripted = self.answers.get(method)
            if scripted:
                answer = scripted.pop(0)
                if isinstance(answer, type):
                    raise answer("scripted", request=request)
                status, more = answer
                return httpx.Response(status, json={"ok": False, **more}, request=request)
            self.number += 1
            result = {"message_id": body.get("message_id") or self.number}
        return httpx.Response(200, json={"ok": True, "result": result}, request=request)

    def says(self, text, *, chat=OWNER, sender=OWNER):
        self.number += 1
        self.updates.append({"update_id": self.number, "message": {
            "message_id": self.number, "date": 4102444800, "text": text, "from": {"id": sender},
            "chat": {"id": chat, "type": "private" if chat > 0 else "supergroup"}}})

    def of(self, method) -> list[dict]:
        return [body for name, body in self.calls if name == method]

    def texts(self) -> list[str]:
        return [body["text"] for body in self.of("sendMessage")]


@pytest.fixture
def waits(monkeypatch):
    """The pauses before a resend, noted instead of slept."""
    noted: list[float] = []

    async def pause(seconds):
        noted.append(seconds)

    monkeypatch.setattr(base, "_resend_pause", pause)
    return noted


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    monkeypatch.setattr(outbound_safety, "_known_redactor", None)
    monkeypatch.setenv("JARVIS_INBOUND_BATCH_MS", "0")
    monkeypatch.setenv("JARVIS_CHANNEL_PAIRING", "1")
    before = delivery_ledger._STORE
    store = ReliabilityStore(tmp_path / "channel_reliability.db")
    delivery_ledger.set_store(store)
    yield store
    store.close()
    delivery_ledger.set_store(before)


def _telegram(wire) -> TelegramChannel:
    channel = TelegramChannel("fixture")
    channel.client = httpx.AsyncClient(transport=wire)
    return channel


class _Speech:
    """The voice pipeline: what it says and what goes wrong with it."""

    def __init__(self, *, clip="clip.wav", speak=None, play=None):
        self.tts, self.clip, self.fails_to_speak, self.fails_to_play = self, clip, speak, play
        self.played = []

    async def speak(self, text, lang="ro"):
        if self.fails_to_speak:
            raise self.fails_to_speak
        return self.clip

    async def announce(self, clip, _words=""):
        self.played.append(clip)
        if self.fails_to_play:
            raise self.fails_to_play


# ── one typed answer ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("answers, expected, posts, paused", [
    ([], ("sent", None), 1, []),
    # surely not arrived, and waiting helps: sent again
    ([(429, {"parameters": {"retry_after": 3}})], ("sent", None), 2, [3.0]),
    ([httpx.ConnectError], ("sent", None), 2, [0.5]),
    ([httpx.ConnectError] * 3, ("failed", "not_connected"), 3, [0.5, 1.5]),
    ([(429, {"parameters": {"retry_after": 3}})] * 2, ("failed", "rate_limited"), 2, [3.0]),
    # a wait that is too long, or that nobody named, is the caller's to know
    ([(429, {"parameters": {"retry_after": 40}})], ("failed", "rate_limited"), 1, []),
    ([(429, {})], ("failed", "rate_limited"), 1, []),
    # it may have arrived: never twice
    ([httpx.ReadTimeout], ("unknown", "unconfirmed"), 1, []),
    ([(502, {})], ("unknown", "unconfirmed"), 1, []),
    # a second try would only repeat it
    ([(403, {"description": "Forbidden: bot was blocked by the user"})], ("failed", "forbidden"), 1, []),
    ([(401, {"description": "Unauthorized"})], ("failed", "unauthorized"), 1, []),
    ([(400, {"description": "Bad Request: chat not found"})] * 2, ("failed", "not_found"), 2, []),
    ([(400, {"description": "Bad Request: message is too long"})] * 2, ("failed", "too_long"), 2, []),
    ([(400, {"description": "Bad Request: can't parse entities"})] * 2, ("failed", "bad_format"), 2, []),
])
async def test_a_telegram_send_ends_in_one_typed_result_and_goes_again_only_when_it_surely_did_not_arrive(
        ledger, waits, answers, expected, posts, paused):
    wire = Wire()
    wire.answers["sendMessage"] = list(answers)
    manager = ChannelManager()
    manager.register(_telegram(wire))

    result = await manager.send("telegram", "hello", chat_id=OWNER, voice=False)

    assert type(result) is SendResult and (result.status, result.kind) == expected
    assert bool(result) is (expected[0] == "sent")
    assert len(wire.texts()) == posts and waits == paused and result.resends == len(paused)
    assert result.message_ids == ((101,) if result else ())
    if expected[1] == "rate_limited" and answers[0][1]:
        assert result.retry_after == answers[0][1]["parameters"]["retry_after"]
    # One message, one receipt, however often it was tried.
    row, = ledger.recent(10)
    assert row["state"] == {"sent": "sent", "failed": "failed", "unknown": "unknown"}[expected[0]]
    assert row["attempt"] == 1


async def test_only_the_part_that_did_not_arrive_is_sent_again(ledger, waits):
    wire = Wire()
    manager = ChannelManager()
    manager.register(_telegram(wire))
    parts = ["one " * 1000, "two " * 1000]
    posted = []
    real = wire.handle_async_request

    async def second_is_refused_once(request):
        posted.append(json.loads(await request.aread())["text"][:3])
        if len(posted) == 2:
            raise httpx.ConnectError("scripted", request=request)
        return await real(request)

    wire.handle_async_request = second_is_refused_once
    result = await manager.send("telegram", "\n\n".join(parts), chat_id=OWNER, voice=False)
    assert result and posted == ["one", "two", "two"] and len(result.message_ids) == 2
    assert result.resends == 1


async def test_a_message_whose_second_part_is_refused_is_partial(ledger, waits):
    wire = Wire()
    manager = ChannelManager()
    manager.register(_telegram(wire))
    real, seen = wire.handle_async_request, []

    async def second_is_forbidden(request):
        seen.append(request)
        if len(seen) == 2:
            return httpx.Response(403, json={"ok": False}, request=request)
        return await real(request)

    wire.handle_async_request = second_is_forbidden
    result = await manager.send("telegram", "one " * 1000 + "\n\n" + "two " * 1000, chat_id=OWNER, voice=False)
    assert (result.status, result.kind, len(result.message_ids)) == ("partial", "forbidden", 1)
    assert not result and len(seen) == 2


async def test_the_browser_and_the_speaker_answer_with_the_same_type(ledger, waits):
    manager = ChannelManager()
    web, voice = WebChannel(), VoiceChannel()
    manager.register(web)
    manager.register(voice)

    nobody = await manager.send("web", "hi")
    window = web.connect()
    gone = await manager.send("web", "hi", client_id="closed")
    seen = await manager.send("web", "hi", client_id=window)
    assert [(r.status, r.kind) for r in (nobody, gone, seen)] == [
        ("failed", "not_found"), ("failed", "not_found"), ("sent", None)]
    assert web.clients[window].queue.qsize() == 1

    answers = []
    for pipeline in (None, _Speech(), _Speech(clip=None), _Speech(speak=RuntimeError("no engine")),
                     _Speech(play=RuntimeError("no speaker"))):
        voice.pipeline = pipeline
        answers.append(await manager.send("voice", "hi"))
    assert all(type(a) is SendResult for a in answers)
    assert [(a.status, a.kind) for a in answers] == [
        ("failed", "refused"), ("sent", None), ("failed", "unknown"), ("failed", "unknown"),
        ("unknown", "unconfirmed")]          # it may have been heard, so it is not said again
    assert voice.pipeline.played == ["clip.wav"] and waits == []


async def test_what_nerva_itself_holds_back_is_typed_too(ledger, waits):
    wire = Wire()
    manager = ChannelManager()
    manager.register(_telegram(wire))
    to_owner = {"chat_id": OWNER, "voice": False}

    first = await manager.send("telegram", "hello", delivery_key="one", **to_owner)
    again = await manager.send("telegram", "hello", delivery_key="one", **to_owner)
    assert first.status == again.status == "sent" and again.reason == "duplicate" and len(wire.texts()) == 1

    refused = {
        "no_channel": await manager.send("slack", "hello"),
        "bad_delivery_key": await manager.send("telegram", "hello", delivery_key="", **to_owner),
        "contract": await manager.send("telegram", "hello", **to_owner, **{"bad key": 1}),
        "not_sent": await manager.send("telegram", "hello"),
    }
    assert {name: (r.status, r.kind, r.reason) for name, r in refused.items()} == {
        name: ("failed", "refused", name) for name in refused}
    silent = await manager.send("telegram", "[SILENT]", **to_owner)
    assert silent and silent.reason == "silence"

    wire.answers["sendMessage"] = [(403, {"description": "Forbidden"})]
    assert (await manager.send("telegram", "hello", **to_owner)).kind == "forbidden"
    gone = await manager.send("telegram", "hello", **to_owner)          # now known to be gone: not tried
    assert (gone.kind, gone.reason) == ("not_found", "dead_target")
    assert len(wire.texts()) == 2


async def test_a_reply_a_file_a_card_and_a_scheduled_message_answer_with_the_same_type(ledger, waits):
    wire = Wire()
    channel = _telegram(wire)
    manager = ChannelManager()
    manager.register(channel)
    channel.is_owner_chat = lambda chat: chat == OWNER
    item = DeliverableFile("notes.pdf", b"%PDF-1.4\n", "application/pdf", "0" * 64)
    short_wait = [(429, {"parameters": {"retry_after": 2}})]

    wire.answers = {"sendMessage": list(short_wait)}
    replied = await manager.send_channel_reply("telegram", "approved", chat_id=OWNER, voice=False)
    wire.answers = {"sendDocument": list(short_wait)}
    filed = await manager.send_channel_file("telegram", item, chat_id=OWNER)
    wire.answers = {"sendMessage": [httpx.ConnectError]}
    carded = await channel.send_card(OWNER, {"text": "A decision waits"})
    assert waits == [2.0, 2.0, 0.5]
    # A scheduled job keeps its own delivery state and decides about another try itself.
    wire.answers = {"sendMessage": [httpx.ConnectError] * 2}
    with pytest.raises(httpx.ConnectError):
        await channel.send_scheduled_text("report", chat_id=OWNER)
    wire.answers = {"sendMessage": list(short_wait)}
    scheduled = await channel.send_scheduled_text("report", chat_id=OWNER)
    assert waits == [2.0, 2.0, 0.5]

    answers = (replied, filed, carded, scheduled)
    assert all(type(a) is SendResult for a in answers)
    assert [(a.status, a.kind, a.resends) for a in answers] == [
        ("sent", None, 1), ("sent", None, 1), ("sent", None, 1), ("failed", "rate_limited", 0)]


async def test_a_prompt_with_buttons_keeps_its_message_id_and_says_how_it_ended_in_the_same_type(ledger, waits):
    wire = Wire()
    channel = _telegram(wire)
    channel._running = True
    manager = ChannelManager()
    manager.register(channel)
    taken, lost = CardAttempt(), CardAttempt()
    assert await manager.send_pending_card("telegram", "Which?", {}, attempt=taken, chat_id=OWNER) == 101
    wire.answers["sendMessage"] = [(403, {"description": "Forbidden"})]
    assert await manager.send_pending_card("telegram", "Which?", {}, attempt=lost, chat_id=OWNER) is None
    assert taken.result == SendResult("sent", message_ids=(101,))
    assert (lost.result.status, lost.result.kind) == ("failed", "forbidden") and lost.disposition == "failed"


async def test_a_reply_written_in_place_ends_in_the_same_type_and_its_last_edit_follows_the_rule(ledger, waits):
    wire = Wire()
    channel = _telegram(wire)
    draft = channel.begin_stream(chat_id=OWNER)
    await draft.push("The answer ")
    wire.answers["editMessageText"] = [(429, {"parameters": {"retry_after": 2}})]
    result = await draft.finish("The answer is 4.")
    assert type(result) is SendResult and result and result.message_ids == (101,)
    assert waits == [2.0] and len(wire.texts()) == 1               # edited again, not sent beside it
    assert (await draft.finish("twice")).kind == "refused"

    uncertain = channel.begin_stream(chat_id=OWNER)
    await uncertain.push("The answer ")
    wire.answers["editMessageText"] = [httpx.ReadTimeout]
    lost = await uncertain.finish("The answer is 5.")
    assert (lost.status, lost.kind) == ("unknown", "unconfirmed") and len(wire.texts()) == 2


class _Door(ChannelAdapter):
    """A new channel that supplies nothing but its transport."""

    descriptor = ChannelDescriptor(send_kinds=(SEND_KIND,), supports_typing=True)

    def __init__(self, *does, name="web", handler=None):
        super().__init__(name, handler)
        self.does, self.sent, self.shown = list(does), [], []

    async def start(self):
        self._running = True

    async def stop(self):
        await self.close_lanes()

    async def send(self, message, **kwargs):
        self.sent.append(message)
        now = self.does.pop(0)
        if isinstance(now, Exception):
            raise now
        return now

    def session_key(self, options):
        return options["who"]

    def typing_target(self, options):
        return options["who"]

    async def _show_typing(self, target):
        self.shown.append(target)
        raise RuntimeError("the platform takes no sign")


REQUEST = httpx.Request("POST", "http://platform.invalid")


@pytest.mark.parametrize("does, expected, tries", [
    ([True], ("sent", None), 1),
    ([False], ("failed", "unknown"), 1),
    ([None], ("failed", "unknown"), 1),
    ([SendResult.failed("not_connected"), SendResult.sent()], ("sent", None), 2),
    ([SendResult.failed("rate_limited", retry_after=4), True], ("sent", None), 2),
    ([SendResult.failed("too_long")], ("failed", "too_long"), 1),
    ([SendResult.unconfirmed()], ("unknown", "unconfirmed"), 1),
    ([httpx.ConnectTimeout("down", request=REQUEST), True], ("sent", None), 2),
    ([httpx.ReadTimeout("slow", request=REQUEST)], ("unknown", "unconfirmed"), 1),
    ([RuntimeError("private words")], ("unknown", "unknown"), 1),
])
async def test_an_adapter_that_brings_only_a_transport_gets_the_answer_and_the_resend_rule(
        ledger, waits, does, expected, tries):
    door = _Door(*does)
    manager = ChannelManager()
    manager.register(door)
    result = await manager.send("web", "hello")
    assert type(result) is SendResult and (result.status, result.kind) == expected
    assert len(door.sent) == tries
    assert "private" not in repr(result)
    # Called directly, as a job does, it answers the same way.
    assert type(await _Door(True).send("hello")) is SendResult


def test_a_result_outside_the_vocabulary_cannot_be_made():
    with pytest.raises(ValueError):
        SendResult("failed", "whatever")
    with pytest.raises(ValueError):
        SendResult("failed")
    with pytest.raises(ValueError):
        SendResult("sent", "forbidden")
    with pytest.raises(ValueError):
        SendResult("maybe", "unknown")
    assert len(set(KINDS)) == len(KINDS)


async def test_resending_stops_when_the_line_is_dead_for_long(ledger, monkeypatch):
    clock = SimpleNamespace(now=0.0)
    monkeypatch.setattr(base.time, "monotonic", lambda: clock.now)
    slept = []

    async def pause(seconds):
        slept.append(seconds)

    monkeypatch.setattr(base, "_resend_pause", pause)

    class Slow(_Door):
        async def send(self, message, **kwargs):
            self.sent.append(message)
            clock.now += 15                     # one connect timeout
            return SendResult.failed("not_connected")

    door = Slow()
    manager = ChannelManager()
    manager.register(door)
    assert (await manager.send("web", "hello")).kind == "not_connected"
    assert len(door.sent) == 1 and slept == []


# ── the contract is required ─────────────────────────────────────────────────


def _adapter(**body):
    async def idle(self):
        return None

    return type("Undeclared", (ChannelAdapter,), {"start": idle, "stop": idle, **body})("web")


async def _send(self, message, **kwargs):
    return True


@pytest.mark.parametrize("body, why", [
    ({"send": _send}, "names no send kind"),
    ({"send": lambda self, message, **kwargs: True,
      "descriptor": ChannelDescriptor(send_kinds=(SEND_KIND,))}, "coroutine function"),
    ({"send": _send, "descriptor": {"send_kinds": (SEND_KIND,)}}, "ChannelDescriptor"),
])
def test_an_adapter_that_does_not_keep_the_contract_cannot_be_registered(body, why):
    manager = ChannelManager()
    with pytest.raises(TypeError, match=why):
        manager.register(_adapter(**body))
    assert manager.channels == {}


def test_something_that_is_no_channel_adapter_cannot_be_registered_as_one():
    manager = ChannelManager()
    with pytest.raises(TypeError, match="ChannelAdapter"):
        manager.register(SimpleNamespace(channel_id="web", send=_send, descriptor=SHIPPED["web"]))
    assert manager.channels == {}


def test_a_channel_cannot_declare_a_kind_that_nothing_governs():
    with pytest.raises(ValueError):
        ChannelDescriptor(send_kinds=("channel.anything",))
    with pytest.raises(ValueError):
        ChannelDescriptor(send_kinds="channel.send")


async def test_a_declared_kind_opens_no_channel_that_nerva_does_not_ship(ledger):
    door = _Door(True, True, name="email")
    manager = ChannelManager()
    manager.register(door)
    assert (await manager.send("email", "hello")).reason == "contract"
    assert (await manager.send_channel_reply("email", "hello")).reason == "contract"
    assert door.sent == []
    assert {name: d.send_kinds for name, d in SHIPPED.items()} == {
        "telegram": (SEND_KIND, REPLY_KIND), "web": (SEND_KIND, REPLY_KIND), "voice": (SEND_KIND,)}
    for kind in (TelegramChannel, WebChannel, VoiceChannel):
        assert kind.descriptor in SHIPPED.values()


# ── what the owner is told ───────────────────────────────────────────────────


@pytest.mark.parametrize("answer, reason", [
    ((429, {"parameters": {"retry_after": 40}}), "telegram refused the message: it asked to wait 40 seconds"),
    ((403, {}), "telegram refused the message: it does not let Nerva write to this chat"),
    (httpx.ReadTimeout, "telegram did not confirm the message: it may have arrived"),
])
async def test_a_send_that_failed_says_why(ledger, waits, answer, reason):
    wire = Wire()
    wire.answers["sendMessage"] = [answer]
    manager = ChannelManager()
    manager.register(_telegram(wire))
    orch = SimpleNamespace(channels=manager.channels, channel_manager=manager,
                           get_setting=lambda key, default=None: str(OWNER) if key == "autonomy.owner_chat_id"
                           else default)
    done = await outbound.send_to_target(orch, "telegram", "hello", mirror=False)
    receipt = done.pop("receipt")                # H018: beside the sentence, for a script
    assert done == {"ok": False, "reason": reason}
    assert receipt["state"] == ("unknown" if "may have arrived" in reason else "failed") and receipt["message_ids"] == []


# ── the typing sign and the order of turns ───────────────────────────────────


def _hub(tmp_path, wire, **options) -> Hub:
    hub = Hub(tmp_path, 1, **options)
    hub.telegram.client = httpx.AsyncClient(transport=wire)
    return hub


@pytest.fixture
def quick_sign(monkeypatch):
    monkeypatch.setattr(base, "TYPING_AFTER_S", 0.03)
    monkeypatch.setattr(base, "TYPING_EVERY_S", 0.03)


async def test_a_slow_telegram_turn_shows_that_it_is_working_until_its_answer_is_out(ledger, tmp_path, quick_sign):
    wire, answer = Wire(), asyncio.Event()
    hub = _hub(tmp_path, wire)
    whole = hub.orch.handle_input

    async def slow(text, *_args, **_kwargs):
        await answer.wait()
        return await whole(text)

    hub.orch.handle_input = slow
    async with hub:
        wire.says("think about it")
        await until(lambda: len(wire.of("sendChatAction")) >= 3)
        assert wire.of("sendChatAction")[0] == {"chat_id": OWNER, "action": "typing"}
        answer.set()
        await until(wire.texts)
        await until(lambda: hub.telegram.lane_usage()["running"] == 0)
        shown = len(wire.of("sendChatAction"))
        await asyncio.sleep(0.12)
        assert len(wire.of("sendChatAction")) == shown
        assert not [task for task in asyncio.all_tasks() if task.get_name() == "telegram-typing"]


async def test_the_sign_is_not_shown_to_someone_nerva_does_not_answer_or_for_a_quick_answer(
        ledger, tmp_path, quick_sign, monkeypatch):
    wire = Wire()
    hub = _hub(tmp_path, wire)
    entered, go_on = [], asyncio.Event()

    async def held(text, channel="telegram", **kwargs):
        entered.append(kwargs["sender"])
        await go_on.wait()

    hub.telegram.handler = held
    async with hub:
        wire.says("who are you?", chat=STRANGER, sender=STRANGER)
        await until(lambda: entered)
        await asyncio.sleep(0.12)
        assert wire.of("sendChatAction") == []
        observing = asyncio.create_task(hub.telegram.receive(
            "between others", chat_id=OWNER, sender=str(OWNER), observe_only=True))
        await asyncio.sleep(0.12)
        assert wire.of("sendChatAction") == []
        go_on.set()
        await observing
    monkeypatch.setattr(base, "TYPING_AFTER_S", 5.0)
    quick = Wire()
    quick.number = 5000                                                # after what the bot has read
    hub = _hub(tmp_path, quick)
    async with hub:
        quick.says("quick")
        await until(quick.texts)
    assert quick.of("sendChatAction") == []


@pytest.mark.parametrize("asked_in", ["the chat", "the hub"])
async def test_the_sign_rests_exactly_as_long_as_the_turn_waits_for_the_person(ledger, tmp_path, quick_sign, asked_in):
    """A question put in the chat, and a request that only waits in the hub's approvals."""
    wire, answered, finish = Wire(), asyncio.Event(), asyncio.Event()
    hub, requests, waiting = _hub(tmp_path, wire), ActionApprovalQueue(), []

    async def asks(text, channel="telegram", **kwargs):
        if text != "work":
            waiting.append(text)
            return
        if asked_in == "the chat":
            assert await hub.manager.send_pending_card(
                "telegram", "Which one?", {"inline_keyboard": []}, chat_id=OWNER)
            with native_human_wait_window(deadline=time.monotonic() + 30, current=lambda: True):
                waiting.append(text)
                await answered.wait()
        else:
            waiting.append(requests.request({"tool": "browser.click", "args": {}, "agent": "jarvis",
                                             "summary": "click", "risk_tier": 2})["id"])
            await requests.await_decision(waiting[0], timeout=30)
        await finish.wait()

    def shown() -> int:
        return len(wire.of("sendChatAction"))

    hub.telegram.handler = asks
    async with hub:
        wire.says("work")
        await until(lambda: waiting)
        await asyncio.sleep(0.05)                                      # one may have been on its way
        resting = shown()
        wire.says("/btw is it late?")                                  # another word, not the answer
        await until(lambda: len(waiting) == 2)
        await asyncio.sleep(0.12)
        assert shown() == resting
        # Answered, wherever that was: the turn works on, and says so without a word in the chat.
        answered.set()
        if asked_in == "the hub":
            requests.decide(waiting[0], True, by="owner")
        await until(lambda: shown() >= resting + 2)
        finish.set()


async def test_a_card_that_asks_the_owner_goes_again_only_when_it_surely_did_not_arrive(ledger, waits, tmp_path):
    wire = Wire()
    hub = _hub(tmp_path, wire)
    async with hub:
        wire.answers["sendMessage"] = [httpx.ConnectError]
        assert await hub.telegram.send_consent_card(OWNER, {"text": "May I?"}) == 101
        assert waits == [0.5] and wire.texts() == ["May I?"] * 2
        wire.answers["sendMessage"] = [httpx.ReadTimeout]
        assert await hub.telegram.send_owner_once_card(OWNER, {"text": "Just once?"}) is None
        assert waits == [0.5] and wire.texts().count("Just once?") == 1


async def test_the_turns_of_one_conversation_keep_their_order_on_every_channel(ledger, tmp_path):
    running, most, order = {}, {}, []

    async def handler(text, channel="?", **kwargs):
        who = (channel, kwargs.get("chat_id") or kwargs.get("client_id"))
        running[who] = running.get(who, 0) + 1
        most[who] = max(most.get(who, 0), running[who])
        most["all"] = max(most.get("all", 0), sum(running.values()))
        await asyncio.sleep(0.03)
        running[who] -= 1
        order.append((channel, text))
        return f"answer to {text}"

    web, voice = WebChannel(handler), VoiceChannel(handler)
    wire = Wire()
    hub = _hub(tmp_path, wire)
    hub.telegram.handler = handler
    async with hub:
        for text in ("a", "b", "c"):
            wire.says(text)
        answers = await asyncio.gather(
            *(web.receive(text, client_id="one") for text in ("a", "b", "c")),
            web.receive("d", client_id="two"),
            *(voice.handle_transcription(text) for text in ("a", "b", "c")))
        await until(lambda: len(order) == 10)
    assert answers == [f"answer to {text}" for text in "abcdabc"]
    assert [most[who] for who in (("telegram", OWNER), ("web", "one"), ("voice", None))] == [1, 1, 1]
    assert most["all"] > 1                                             # conversations go side by side
    for channel in ("telegram", "voice"):
        assert [text for name, text in order if name == channel] == ["a", "b", "c"]
    assert [text for name, text in order if name == "web" and text != "d"] == ["a", "b", "c"]


async def test_a_new_channel_has_the_sign_and_the_order_without_code_of_its_own(quick_sign):
    door = _Door(handler=None)
    seen = []

    async def handler(text, channel="?", **kwargs):
        seen.append(text)
        await asyncio.sleep(0.1)
        if text == "broken":
            raise LookupError("in the turn")
        seen.append(f"end {text}")
        return text

    door.handler = handler
    first, broken, last = await asyncio.gather(
        door.receive("first", who=1), door.receive("broken", who=1), door.receive("last", who=1),
        return_exceptions=True)
    assert first == "first" and type(broken) is LookupError and last == "last"
    assert seen == ["first", "end first", "broken", "last", "end last"]
    assert len(door.shown) >= 3 and set(door.shown) == {1}             # and its failure changed nothing


async def test_a_stop_is_answered_beside_the_turn_it_stops_and_a_new_message_may_stop_running_code(quick_sign):
    release, seen, probed = asyncio.Event(), [], []

    async def handler(text, channel="?", **kwargs):
        seen.append(text)
        if text == "work":
            await release.wait()
        return text

    voice = VoiceChannel(handler)
    voice.pre_turn_interrupt = lambda **what: probed.append((what["channel"], what["sender"], what["text"]))
    working = asyncio.create_task(voice.handle_transcription("work"))
    await until(lambda: seen == ["work"])
    assert await asyncio.wait_for(voice.handle_transcription("/stop"), 2) == "/stop"
    waiting = asyncio.create_task(voice.handle_transcription("and then this"))
    await until(lambda: len(probed) == 2)
    await asyncio.sleep(0.02)
    assert seen == ["work", "/stop"] and probed[1] == ("voice", None, "and then this")
    release.set()
    assert await asyncio.gather(working, waiting) == ["work", "and then this"]


async def test_the_hub_tells_running_code_of_a_message_from_the_browser_or_the_microphone_before_it_waits(tmp_path):
    """The gateway's own probe: these two name no sender, so no pairing store decides them."""
    told = []
    gateway = Gateway(handler=lambda *a, **k: None, pairing=SenderPairing(tmp_path / "pairing.json"),
                      interrupt_handler=lambda **what: told.append(what) or True)
    release, answered = asyncio.Event(), []

    async def handler(text, channel="?", **kwargs):
        await release.wait()
        answered.append(text)

    web, voice = WebChannel(handler), VoiceChannel(handler)
    web.pre_turn_interrupt = voice.pre_turn_interrupt = gateway.pre_lane_interrupt
    turns = [asyncio.create_task(turn) for turn in (
        web.receive("one", client_id="w1"), web.receive("two", client_id="w1"), web.receive("/btw and?", client_id="w1"),
        voice.handle_transcription("three"))]
    await until(lambda: len(told) == 3)
    assert answered == []
    assert told == [
        {"channel": "web", "sender": None, "client_id": "w1", "text": "one"},
        {"channel": "web", "sender": None, "client_id": "w1", "text": "two"},
        {"channel": "voice", "sender": None, "client_id": None, "text": "three"}]
    # A name that is not one of them, or a message that does name a sender, is still nobody known.
    assert gateway.pre_lane_interrupt(channel="web", sender="stranger", text="x") is False
    assert gateway.pre_lane_interrupt(channel="email", sender=None, text="x") is False
    release.set()
    await asyncio.gather(*turns)


async def test_a_turn_still_running_when_the_channel_stops_is_not_waited_for_forever(monkeypatch):
    monkeypatch.setattr(base, "LANE_DRAIN_BUDGET", 0.05)

    async def never(text, channel="?", **kwargs):
        await asyncio.Event().wait()

    web = WebChannel(never)
    turn = asyncio.create_task(web.receive("hello", client_id="one"))
    await until(lambda: web.lane_usage() and web.lane_usage()["running"] == 1)
    await asyncio.wait_for(web.stop(), 2)
    assert await asyncio.wait_for(turn, 2) is None and web.lane_usage() is None
