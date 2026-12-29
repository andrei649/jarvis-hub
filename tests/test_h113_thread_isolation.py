"""H113 — one conversation per thread, for every adapter that says it has threads.

The path is the one a hub runs: the Bot API on loopback, the Telegram adapter's poll loop, the real
gateway, orchestrator and conversation memory on disk; only the model is a stand-in, and it keeps what
it was asked. A number on a message is a topic only when Telegram says so (``is_topic_message``): it
also numbers the replies of an ordinary group, and those stay in the group's one conversation.
"""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from agents.core.channel_inbox import ChannelInboxStore
from agents.core.channels import delivery_ledger
from agents.core.channels.catalog import SHIPPED
from agents.core.channels.delivery_ledger import ReliabilityStore
from agents.core.channels.ephemeral import EphemeralReply
from agents.core.channels.gateway import Gateway
from agents.core.channels.group_policy import GroupPolicy
from agents.core.channels.pairing import SenderPairing
from agents.core.channels.telegram import TelegramChannel, topic_id
from agents.core.channels.voice import VoiceChannel
from agents.core.channels.web import WebChannel
from tests.golden_harness import make_golden_orchestrator
from tests.reply_hub import OWNER, TOKEN, BotApi, _Loopback, until

FORUM, PLAIN = -100300, -100400


@pytest.fixture
def api():
    server = BotApi()
    yield server
    server.close()


@pytest.fixture
def data(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_INBOUND_BATCH_MS", "0")
    monkeypatch.setenv("JARVIS_CHANNEL_PAIRING", "1")
    before = delivery_ledger._STORE
    delivery_ledger.set_store(ReliabilityStore(tmp_path / "channel_reliability.db"))
    yield tmp_path
    delivery_ledger._STORE.close()
    delivery_ledger.set_store(before)


class Hub:
    """The hub over one data folder, wired as ``agents/web.py`` wires it."""

    def __init__(self, orch, model, folder, port):
        self.orch, self.model = orch, model
        # The conversations of a chat are kept apart unless the owner chose one for all of them.
        assert orch.get_setting("memory.cross_channel_sessions", False) is False
        pairing = SenderPairing(folder / "pairing.json")
        pairing.approve("telegram", str(OWNER))
        self.telegram = TelegramChannel(token=TOKEN, pairing=pairing, group_policy=GroupPolicy(require_mention=False))
        self.telegram.client = httpx.AsyncClient(transport=_Loopback(port), timeout=5)
        self.gateway = Gateway(handler=orch.channel_handler, pairing=pairing,
                               inbox_store=ChannelInboxStore(folder / "inbox.json"))
        self.gateway.set_rate_limit(1000)
        self.telegram.handler = self.gateway.route
        orch.channel_manager.register(self.telegram)

    async def __aenter__(self):
        await self.orch.channel_manager.start_all()
        return self

    async def __aexit__(self, *_exc):
        await self.orch.channel_manager.stop_all()

    async def turn(self, api, text, chat, **message):
        """Say *text* and wait for the answer: (what the model was sent, what Telegram was sent)."""
        asked, sent = len(self.model.calls), len(api.sent)
        api.says(text, chat=chat, sender=OWNER, **message)
        await until(lambda: len(api.sent) > sent, 30)
        await until(lambda: api.updates == [] and not self.telegram._voice_turns)
        calls = self.model.calls[asked:]
        assert any(text in call["prompt"] for call in calls), calls
        return "\n".join(f"{call['system']}\n{call['prompt']}" for call in calls), api.sent[-1]


async def hub_over(folder, monkeypatch, port) -> Hub:
    orch, model = await make_golden_orchestrator(monkeypatch, folder, reply="noted")
    return Hub(orch, model, folder, port)


def in_topic(number: int) -> dict:
    return {"message_thread_id": number, "is_topic_message": True}


@pytest.mark.timeout(120)
async def test_two_forum_topics_are_two_conversations_from_telegram_to_the_model_and_after_a_restart(
        data, api, monkeypatch):
    async with await hub_over(data, monkeypatch, api.port) as hub:
        await hub.turn(api, "the boat is called Marlin", FORUM, **in_topic(10))
        _seen, sent = await hub.turn(api, "the horse is called Juniper", FORUM, **in_topic(20))
        assert sent["chat_id"] == FORUM and sent["message_thread_id"] == 20

        seen, sent = await hub.turn(api, "what is its name?", FORUM, **in_topic(10))
        assert "Marlin" in seen and "Juniper" not in seen
        assert sent["message_thread_id"] == 10
        seen, _sent = await hub.turn(api, "and its name?", FORUM, **in_topic(20))
        assert "Juniper" in seen and "Marlin" not in seen
        # The room outside its topics is a third conversation, and its answers name no topic.
        seen, sent = await hub.turn(api, "good morning all", FORUM)
        assert "Juniper" not in seen and "Marlin" not in seen and "message_thread_id" not in sent
        first = set(hub.orch._channel_sessions.values())
        assert len(first) == 3
    async with await hub_over(data, monkeypatch, api.port) as hub:
        seen, sent = await hub.turn(api, "is it fast?", FORUM, **in_topic(10))
        assert "Marlin" in seen and "Juniper" not in seen and sent["message_thread_id"] == 10
        assert set(hub.orch._channel_sessions.values()) < first


@pytest.mark.timeout(120)
async def test_a_reply_in_a_group_without_topics_stays_in_the_groups_conversation(data, api, monkeypatch):
    """Telegram numbers the replies of a plain supergroup too. Taken for a topic, each chain of
    replies was a new conversation, and its answer was refused: there is no such topic."""
    async with await hub_over(data, monkeypatch, api.port) as hub:
        await hub.turn(api, "the boat is called Marlin", PLAIN)
        seen, sent = await hub.turn(api, "what is its name?", PLAIN, message_thread_id=812,
                                    reply_to_message={"message_id": 812, "from": {"id": 4242}})
        assert "Marlin" in seen
        assert "message_thread_id" not in sent
        assert len(set(hub.orch._channel_sessions.values())) == 1


@pytest.mark.parametrize("message, topic", [
    ({"message_thread_id": 7, "is_topic_message": True}, 7),
    ({"message_thread_id": 7}, None), ({"message_thread_id": 7, "is_topic_message": False}, None),
    ({"message_thread_id": 7, "is_topic_message": "yes"}, None), ({"is_topic_message": True}, None),
    ({"message_thread_id": "7", "is_topic_message": True}, None),
    ({"message_thread_id": True, "is_topic_message": True}, None),
    ({"message_thread_id": -7, "is_topic_message": True}, None), (None, None),
])
def test_only_what_telegram_calls_a_topic_is_one(message, topic):
    assert topic_id(message) == topic


@pytest.mark.parametrize("words", ["the answer", EphemeralReply("the answer", ttl_seconds=60)])
async def test_a_topic_that_is_gone_is_asked_once_and_the_answer_does_not_land_in_the_room(words):
    posts = []

    def answer(request):
        posts.append(json.loads(request.content))
        return httpx.Response(400, json={"ok": False, "description": "Bad Request: message thread not found"})

    channel = TelegramChannel(token=TOKEN)
    await channel.client.aclose()
    channel.client = httpx.AsyncClient(transport=httpx.MockTransport(answer))
    try:
        sent = await channel.send(words, chat_id=FORUM, message_thread_id=10)
    finally:
        await channel.client.aclose()
    assert not sent and sent.kind == "not_found"
    assert [post.get("message_thread_id") for post in posts] == [10]


# ── every adapter, by what it claims ─────────────────────────────────────────

#: How each shipped channel's messages of two conversations differ, and the conversations they make.
#: A channel that is not here fails the test below: it must say how its threads are kept apart.
CONVERSATIONS = {
    "telegram": (lambda n: {"chat_id": FORUM, "chat_type": "supergroup", "sender": str(OWNER),
                            "message_thread_id": n}, 2),
    # No threads: a thread number on a message makes no conversation of its own.
    "web": (lambda n: {"client_id": "window-1", "message_thread_id": n}, 1),
    "voice": (lambda n: {"message_thread_id": n}, 1),
}


@pytest.mark.parametrize("name", sorted(SHIPPED))
async def test_every_adapter_keeps_threads_apart_exactly_when_it_says_it_has_them(name, data, monkeypatch):
    from tests.test_telegram_streaming import _orchestrator

    build = {"telegram": lambda: TelegramChannel(token=TOKEN), "web": WebChannel, "voice": VoiceChannel}
    place, conversations = CONVERSATIONS[name]
    assert (conversations == 2) is SHIPPED[name].supports_threads
    adapter = build[name]()
    orch, _captured = _orchestrator(adapter, streaming=False)
    orch._runtime_settings["memory.cross_channel_sessions"] = False
    adapter.handler = Gateway(handler=orch.channel_handler).route
    lanes = [asyncio.create_task(adapter.receive(f"hello {n}", **place(n))) for n in (10, 20, 10)]
    await asyncio.gather(*lanes)
    await adapter.close_lanes()
    used = set(orch._channel_sessions.values()) or {orch.session_id}
    assert len(used) == conversations, orch._channel_sessions
