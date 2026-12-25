"""Safe Comms channel inbox transport v0.

The product loop is intentionally narrow: supported inbound messages become
bounded inbox threads, a reply draft enters the existing approval funnel, and an
approved task sends through the live channel manager.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from agents.core.autonomy.policy import AutonomyPolicy
from agents.core.autonomy.queue import TaskQueue, TaskStatus
from agents.core.autonomy.worker import AutonomyWorker
from agents.core.channel_inbox import ChannelInboxStore
from agents.core.channel_reply import ChannelReplyBroker
from agents.core.channels.base import ChannelAdapter
from agents.core.channels.catalog import SHIPPED
from agents.core.channels.gateway import Gateway
from agents.core.channels.manager import ChannelManager
from agents.core.kernel import Decision, Verdict


def test_inbox_store_persists_bounded_threads(tmp_path):
    path = tmp_path / "channel_inbox.json"
    store = ChannelInboxStore(path, max_messages=2)

    first = store.record_inbound(
        "telegram",
        "first",
        sender="42",
        metadata={"chat_id": 99, "ignored": object()},
        now=10.0,
    )
    store.record_inbound("telegram", "second", sender="42", metadata={"chat_id": 99}, now=11.0)
    newest = store.record_inbound(
        "web",
        "third",
        sender="client-a",
        metadata={"client_id": "client-a"},
        now=12.0,
    )

    reloaded = ChannelInboxStore(path, max_messages=2)
    assert reloaded.get_message(first["id"]) is None
    assert reloaded.get_message(newest["id"])["text"] == "third"
    threads = reloaded.threads()
    assert [t["channel"] for t in threads] == ["web", "telegram"]
    assert threads[0]["count"] == 1
    assert threads[1]["reply"]["chat_id"] == 99


@pytest.mark.asyncio
async def test_gateway_records_supported_inbound_after_pairing_allows(tmp_path):
    store = ChannelInboxStore(tmp_path / "inbox.json")
    seen = []

    async def handler(text, **kwargs):
        seen.append((text, kwargs))
        return "ok"

    gateway = Gateway(handler=handler, inbox_store=store)
    reply = await gateway.route("hello", channel="telegram", sender="42", chat_id=99)

    assert reply == "ok"
    assert seen[0][1]["origin"] == "inbound"
    threads = store.threads()
    assert len(threads) == 1
    assert threads[0]["channel"] == "telegram"
    assert threads[0]["reply"] == {"chat_id": 99}


@pytest.mark.asyncio
async def test_gateway_does_not_store_held_pairing_messages(tmp_path):
    store = ChannelInboxStore(tmp_path / "inbox.json")

    class Pairing:
        def gate_inbound(self, channel, sender, code=None):
            return {"allowed": False, "message": "pair first"}

    async def handler(text, **kwargs):  # pragma: no cover - should not be reached
        raise AssertionError("held senders must not reach the handler")

    gateway = Gateway(handler=handler, pairing=Pairing(), inbox_store=store)
    reply = await gateway.route("secret", channel="telegram", sender="42", chat_id=99)

    assert reply == "pair first"
    assert store.threads() == []


def test_channel_reply_request_reaches_decision_inbox(tmp_path, monkeypatch):
    queue = TaskQueue(db_path=str(tmp_path / "autonomy.db")).initialize()
    worker = AutonomyWorker(queue, policy=AutonomyPolicy(), executor=None)
    inbox = ChannelInboxStore(tmp_path / "inbox.json")
    inbound = inbox.record_inbound("telegram", "ping", sender="42", metadata={"chat_id": 99})

    broker = ChannelReplyBroker(inbox=inbox, enqueue=worker.govern_enqueue)
    result = broker.request(inbound["thread_id"], "pong", agent="veronica", source="test")

    assert result["ok"] is True
    assert result["queued"] is True
    task = queue.get(result["task_id"])
    assert task.status == TaskStatus.BLOCKED.value
    assert task.kind == "channel.reply"
    assert task.payload["reply"] == {"chat_id": 99}
    assert any(t.id == task.id for t in queue.pending_decisions())

    # The same action boundary governs every reply: a kernel DENY blocks before an
    # executor or a transport can be reached.
    monkeypatch.setattr("agents.core.kernel.kernel_enabled", lambda: True)
    denied = ChannelReplyBroker(
        inbox=inbox,
        kernel=lambda action: Decision(Verdict.DENY, reason="policy_denied"),
    ).request(inbound["thread_id"], "do not send")
    assert denied["ok"] is False
    assert denied["reason"] == "policy_denied"


@pytest.mark.asyncio
async def test_approved_channel_reply_sends_and_records_outbound(tmp_path):
    inbox = ChannelInboxStore(tmp_path / "inbox.json")
    inbound = inbox.record_inbound("telegram", "ping", sender="42", metadata={"chat_id": 99})

    class FakeTelegram(ChannelAdapter):
        descriptor = SHIPPED["telegram"]

        def __init__(self, name="telegram"):
            super().__init__(name)
            self.sent = []

        async def start(self):
            self._running = True

        async def stop(self):
            self._running = False

        async def send(self, message, **kwargs):
            self.sent.append((message, kwargs))
            return True

    manager = ChannelManager()
    fake = FakeTelegram()
    manager.register(fake)
    broker = ChannelReplyBroker(inbox=inbox, channel_manager=manager)
    task = SimpleNamespace(payload={
        "thread_id": inbound["thread_id"],
        "message_id": inbound["id"],
        "channel": "telegram",
        "text": "pong",
        "reply": {"chat_id": 99},
    })

    out = await broker.execute(task)

    assert out["status"] == "ok"
    assert fake.sent == [("pong", {"chat_id": 99})]
    messages = inbox.messages(inbound["thread_id"])
    assert [m["direction"] for m in messages] == ["in", "out"]
    assert messages[-1]["reply_to"] == inbound["id"]

    # A removed platform fails closed at every seam, even with an adapter registered
    # under its name: the inbox does not store it, the generic send and the governed
    # reply transport refuse it, and an approved task written for it is blocked.
    removed = FakeTelegram("email")
    manager.register(removed)
    assert inbox.record_inbound("email", "hello", sender="ana@example.com",
                                metadata={"to": "ana@example.com"}) is None
    assert bool(await manager.send("email", "must not send", to="ana@example.com")) is False
    assert bool(await manager.send_channel_reply("email", "must not send", to="ana@example.com")) is False
    for channel, reply in (("email", {"to": "ana@example.com"}), ("slack", {"slack_channel": "C1"}),
                           ("discord", {"channel_id": "123"}), ("sms", {"sms_to": "+15551234567"}),
                           ("ntfy", {"ntfy_topic": "home", "ntfy_context": "a" * 64})):
        stale = SimpleNamespace(payload={"thread_id": f"{channel}:abc", "message_id": "m1",
                                         "channel": channel, "text": "x", "reply": reply})
        assert await broker.execute(stale) == {
            "status": "blocked", "reason": "unsupported_channel", "channel": channel}
    prompt = SimpleNamespace(payload={**task.payload, "native_prompt": {"sender": "42", "expires_at": None}})
    assert (await broker.execute(prompt))["reason"] == "invalid_native_prompt"
    assert removed.sent == [] and len(fake.sent) == 1


@pytest.mark.parametrize("channel,reply", [
    ("telegram", {"chat_id": 99}),
    ("web", {"client_id": "c1"}),
])
def test_channel_inbox_api_lists_threads_messages_and_status(monkeypatch, tmp_path, channel, reply):
    from agents import web

    inbox = ChannelInboxStore(tmp_path / "inbox.json")
    inbound = inbox.record_inbound(channel, "ping", sender="42", metadata=reply)
    monkeypatch.setattr(web, "orch", SimpleNamespace(channel_inbox=inbox))
    client = TestClient(web.app)

    status = client.get("/api/channels/inbox/status")
    threads = client.get("/api/channels/inbox")
    messages = client.get(f"/api/channels/inbox/{inbound['thread_id']}")

    assert status.status_code == 200
    assert status.json()["stats"]["threads"] == 1
    assert threads.status_code == 200
    assert threads.json()["threads"][0]["thread_id"] == inbound["thread_id"]
    assert threads.json()["threads"][0]["reply"] == reply
    assert messages.status_code == 200
    assert messages.json()["messages"][0]["text"] == "ping"


@pytest.mark.asyncio
async def test_the_whole_of_the_longest_telegram_message_is_read_back(monkeypatch, tmp_path):
    from agents import web

    async def handler(text, **kwargs):
        return "ok"

    inbox = ChannelInboxStore(tmp_path / "inbox.json")
    longest = ("Start. " + "x" * 4096)[:4090] + " LAST."      # Telegram's limit is 4096
    batched = longest * 2                                      # quick pieces arrive as one turn
    gateway = Gateway(handler=handler, inbox_store=inbox)
    await gateway.route(longest, channel="telegram", sender="42", chat_id=99)
    await gateway.route(batched, channel="telegram", sender="42", chat_id=99)
    await gateway.route("y" * 20_000, channel="telegram", sender="42", chat_id=99)

    # What the page reads after a restart is what arrived, and a cut says it is one.
    monkeypatch.setattr(web, "orch", SimpleNamespace(
        channel_inbox=ChannelInboxStore(tmp_path / "inbox.json")))
    client = TestClient(web.app)
    thread_id = client.get("/api/channels/inbox").json()["threads"][0]["thread_id"]
    whole, burst, cut = client.get(f"/api/channels/inbox/{thread_id}?limit=200").json()["messages"]

    assert len(longest) == 4096
    assert (whole["text"], whole["truncated"]) == (longest, False)
    assert (burst["text"], burst["truncated"]) == (batched, False)
    assert len(cut["text"]) == 16_000 and cut["truncated"] is True


def test_a_message_stored_before_cuts_were_marked_says_it_may_be_cut(tmp_path):
    path = tmp_path / "inbox.json"
    old = {"thread_id": "telegram:a", "channel": "telegram", "direction": "in", "ts": 1.0}
    path.write_text(json.dumps({"messages": [
        {**old, "id": "1", "text": "z" * 4_000}, {**old, "id": "2", "text": "short"},
    ]}), encoding="utf-8")

    cut, short = ChannelInboxStore(path).messages("telegram:a")

    assert cut["truncated"] is True
    assert short["truncated"] is False


@pytest.mark.parametrize("channel,reply", [
    ("telegram", {"chat_id": 99}),
    ("web", {"client_id": "c1"}),
])
def test_channel_inbox_reply_api_enqueues_governed_reply(monkeypatch, tmp_path, channel, reply):
    from agents import web

    queue = TaskQueue(db_path=str(tmp_path / "autonomy.db")).initialize()
    worker = AutonomyWorker(queue, policy=AutonomyPolicy(), executor=None)
    inbox = ChannelInboxStore(tmp_path / "inbox.json")
    inbound = inbox.record_inbound(channel, "ping", sender="42", metadata=reply)
    broker = ChannelReplyBroker(inbox=inbox, enqueue=worker.govern_enqueue)
    monkeypatch.setattr(web, "orch", SimpleNamespace(channel_inbox=inbox, channel_replies=broker))
    client = TestClient(web.app)

    response = client.post(
        f"/api/channels/inbox/{inbound['thread_id']}/reply",
        json={"text": "pong", "agent": "veronica", "source": "test"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True and body["queued"] is True
    task = queue.get(body["task_id"])
    assert task.status == TaskStatus.BLOCKED.value
    assert task.payload["text"] == "pong"


def test_channel_inbox_reply_api_fallback_uses_governed_enqueue(monkeypatch, tmp_path):
    from agents import web

    inbox = ChannelInboxStore(tmp_path / "inbox.json")
    inbound = inbox.record_inbound("telegram", "ping", sender="42", metadata={"chat_id": 99})
    calls = []

    def govern_enqueue(agent, kind, title, **kwargs):
        calls.append((agent, kind, title, kwargs))
        return 123

    monkeypatch.setattr(web, "orch", SimpleNamespace(
        channel_inbox=inbox,
        autonomy_worker=SimpleNamespace(govern_enqueue=govern_enqueue),
    ))
    client = TestClient(web.app)

    response = client.post(
        f"/api/channels/inbox/{inbound['thread_id']}/reply",
        json={"text": "pong", "agent": "veronica", "source": "test"},
    )

    assert response.status_code == 200
    assert response.json()["task_id"] == 123
    assert calls
    assert calls[0][1] == "channel.reply"
    assert calls[0][3]["autonomy_level"] == "ask"
