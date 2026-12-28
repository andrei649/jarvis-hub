"""H081: an approved inbox reply is one delivery, whatever the worker retries.

Nerva derives the reply's delivery key from the queue task that carries it and from the
approval it runs under (never from the payload, never from the text). The delivery ledger
therefore recognises the same reply when the task's handler runs again: after the handler
raised or the worker's own bookkeeping failed, in the same process or after a restart.

Each retry scenario runs a real queue, a real worker, the real broker, the real channel
manager and the real ledger; only the platform adapter is a stand-in. What one key covers
is read at the broker's transport seam.
"""

import sys
from pathlib import Path

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

import re
import sqlite3
from dataclasses import replace
from types import SimpleNamespace

import pytest

from agents.core.autonomy.policy import ACT, AutonomyPolicy
from agents.core.autonomy.queue import TaskQueue, TaskStatus
from agents.core.autonomy.worker import AutonomyWorker
from agents.core.channel_inbox import ChannelInboxStore
from agents.core.channel_reply import ChannelReplyBroker
from agents.core.channels import delivery_ledger
from agents.core.channels.manager import ChannelManager

THREAD = "telegram:owner"
REPLY = {"channel": "telegram", "text": "On my way.", "thread_id": THREAD,
         "message_id": "m-1", "reply": {"chat_id": 4242}}
WITHHELD = {"status": "failed", "reason": "send_failed", "channel": "telegram"}


class _Telegram:
    """Stands in for the platform: keeps what would have reached the chat."""

    def __init__(self):
        self.sent: list[tuple[str, dict]] = []
        self.outcome: object = True      # True delivered, False refused, "unconfirmed"

    async def send(self, response, **kwargs):
        self.sent.append((str(response), kwargs))
        if self.outcome == "unconfirmed":
            # A 2xx answer that proved nothing: the reply may or may not have arrived.
            delivery_ledger.note_unconfirmed_ack()
            return False
        return self.outcome


def _manager() -> tuple[ChannelManager, _Telegram]:
    manager, adapter = ChannelManager(), _Telegram()
    manager.channels["telegram"] = adapter
    return manager, adapter


class _Hub:
    """One hub process: its queue, inbox, reply broker and worker over the same files."""

    def __init__(self, root: Path, manager) -> None:
        self.queue = TaskQueue(str(root / "autonomy.db")).initialize()
        self.inbox = ChannelInboxStore(root / "channel_inbox.json")
        self.broker = ChannelReplyBroker(inbox=self.inbox, channel_manager=manager)
        self.worker = AutonomyWorker(self.queue, policy=AutonomyPolicy(),
                                     executor=self.broker.execute)

    def approve(self, payload: dict = REPLY) -> int:
        task_id = self.queue.enqueue("jarvis", "channel.reply", "Reply via telegram",
                                     risk_tier=1, autonomy_level=ACT, payload=dict(payload))
        self.queue.transition(task_id, TaskStatus.APPROVED)
        return task_id

    def close(self) -> None:
        self.queue.close()


@pytest.fixture
def hub(tmp_path):
    manager, adapter = _manager()
    rig = _Hub(tmp_path, manager)
    rig.adapter = adapter
    yield rig
    rig.close()


def _inbox_write_fails_once(inbox, monkeypatch) -> list:
    """The inbox file cannot be written once (a full disk), then it can."""
    real, failed = inbox._save, []

    def save():
        if not failed:
            failed.append(True)
            raise OSError("no space left on device")
        return real()

    monkeypatch.setattr(inbox, "_save", save)
    return failed


def _done_fails_once(queue, monkeypatch) -> list:
    """The worker cannot mark the task done once (a disk error), then it can."""
    real, raised = queue.transition, []

    def transition(task_id, new_status, **kwargs):
        if new_status == TaskStatus.DONE and not raised:
            raised.append(task_id)
            raise sqlite3.OperationalError("disk I/O error")
        return real(task_id, new_status, **kwargs)

    monkeypatch.setattr(queue, "transition", transition)
    return raised


def _shown(inbox) -> list[str]:
    """The replies the inbox thread shows as sent."""
    return [m["text"] for m in inbox.messages(THREAD) if m["direction"] == "out"]


def _receipts() -> list[tuple[str, str, bool]]:
    return sorted((row["state"], row["error"] or "", row["keyed"])
                  for row in delivery_ledger.store().recent())


# ── the stated check: a retried reply is not sent again ──────────────────────


async def test_a_retry_after_the_inbox_write_failed_does_not_send_the_reply_again(
        hub, monkeypatch):
    failed = _inbox_write_fails_once(hub.inbox, monkeypatch)
    task_id = hub.approve()

    await hub.worker.tick()     # delivered, then the inbox file could not be written
    assert failed and len(hub.adapter.sent) == 1
    assert hub.queue.get(task_id).status == TaskStatus.APPROVED.value   # waits for a retry

    await hub.worker.tick()     # the handler runs again for the same task
    task = hub.queue.get(task_id)
    assert task.status == TaskStatus.DONE.value and task.attempts == 2
    assert task.result == {"status": "ok", "channel": "telegram", "thread_id": THREAD}
    assert hub.adapter.sent == [("On my way.", {"chat_id": 4242})]
    assert _receipts() == [("sent", "", True), ("skipped", "duplicate", True)]
    # The thread shows the reply once, and it is on disk now.
    assert _shown(hub.inbox) == ["On my way."]
    assert _shown(ChannelInboxStore(hub.inbox.path)) == ["On my way."]


async def test_a_retry_after_the_task_could_not_be_marked_done_sends_and_shows_it_once(
        hub, monkeypatch):
    raised = _done_fails_once(hub.queue, monkeypatch)
    task_id = hub.approve()

    await hub.worker.tick()
    await hub.worker.tick()

    task = hub.queue.get(task_id)
    assert raised == [task_id]
    assert task.status == TaskStatus.DONE.value and task.attempts == 2
    assert task.result["status"] == "ok"
    assert hub.adapter.sent == [("On my way.", {"chat_id": 4242})]
    assert _receipts() == [("sent", "", True), ("skipped", "duplicate", True)]
    assert _shown(hub.inbox) == ["On my way."]
    assert _shown(ChannelInboxStore(hub.inbox.path)) == ["On my way."]


async def test_a_retry_after_a_restart_does_not_send_the_reply_again(tmp_path, monkeypatch):
    manager, adapter = _manager()
    before = _Hub(tmp_path, manager)
    _inbox_write_fails_once(before.inbox, monkeypatch)
    task_id = before.approve()
    await before.worker.tick()
    assert len(adapter.sent) == 1
    assert before.queue.get(task_id).status == TaskStatus.APPROVED.value
    before.close()

    # The hub restarts: another boot of the ledger, and a new queue, inbox, broker,
    # manager and adapter over the same files.
    first_boot = delivery_ledger.store()
    monkeypatch.setattr(delivery_ledger, "_BOOT", "after-restart")
    reopened = delivery_ledger.ReliabilityStore(first_boot.path)
    delivery_ledger.set_store(reopened)
    try:
        assert reopened.recover(alive=lambda _pid: False) == {"failed": 0, "unknown": 0}
        manager, restarted_adapter = _manager()
        after = _Hub(tmp_path, manager)
        try:
            assert _shown(after.inbox) == []    # the first record never reached the disk
            await after.worker.tick()
            task = after.queue.get(task_id)
            assert task.status == TaskStatus.DONE.value and task.attempts == 2
            assert task.result["status"] == "ok"
            assert restarted_adapter.sent == []
            assert _shown(after.inbox) == ["On my way."]
        finally:
            after.close()
        assert _receipts() == [("sent", "", True), ("skipped", "duplicate", True)]
    finally:
        delivery_ledger.set_store(first_boot)
        reopened.close()


async def test_a_reply_that_may_have_arrived_is_not_sent_again_by_a_retry(hub, monkeypatch):
    hub.adapter.outcome = "unconfirmed"
    _done_fails_once(hub.queue, monkeypatch)
    task_id = hub.approve()

    await hub.worker.tick()     # the platform's answer proved nothing
    hub.adapter.outcome = True
    await hub.worker.tick()     # the retry must not guess

    task = hub.queue.get(task_id)
    assert task.status == TaskStatus.DONE.value and task.result == WITHHELD
    assert len(hub.adapter.sent) == 1
    assert _receipts() == [("skipped", "duplicate", True), ("unknown", "missing_ack", True)]
    assert _shown(hub.inbox) == []


async def test_a_reply_that_definitely_failed_is_sent_by_the_retry(hub, monkeypatch):
    """The key suppresses duplicates, not delivery: a send that provably did not leave
    is tried again by the same task."""
    hub.adapter.outcome = False
    _done_fails_once(hub.queue, monkeypatch)
    task_id = hub.approve()

    await hub.worker.tick()
    hub.adapter.outcome = True
    await hub.worker.tick()

    task = hub.queue.get(task_id)
    assert task.status == TaskStatus.DONE.value and task.result["status"] == "ok"
    assert len(hub.adapter.sent) == 2
    assert _receipts() == [("failed", "not_sent", True), ("sent", "", True)]
    assert _shown(hub.inbox) == ["On my way."]


# ── fail closed ──────────────────────────────────────────────────────────────


class _BrokenLedger:
    def open_delivery(self, *_args, **_kwargs):
        raise OSError("ledger write unavailable")


@pytest.mark.parametrize("ledger", [None, _BrokenLedger()], ids=["missing", "unwritable"])
async def test_a_reply_is_withheld_when_its_delivery_cannot_be_recorded(
        hub, monkeypatch, ledger):
    monkeypatch.setattr(delivery_ledger, "store", lambda: ledger)
    task_id = hub.approve()

    await hub.worker.tick()

    task = hub.queue.get(task_id)
    assert task.status == TaskStatus.DONE.value and task.result == WITHHELD
    assert hub.adapter.sent == []
    assert _shown(hub.inbox) == []


async def test_a_payload_cannot_name_its_own_delivery_key(hub):
    """A key the payload chose could mark this reply, or a later delivery that uses the
    same key, as already sent."""
    payload = {**REPLY, "reply": {"chat_id": 4242, "delivery_key": "restart.notice:1:5:4242"}}
    refused = {"status": "blocked", "reason": "invalid_reply_target", "channel": "telegram"}
    task_id = hub.approve(payload)

    await hub.worker.tick()

    assert hub.queue.get(task_id).result == refused
    # A task object that is not a queue row is refused the same way.
    assert await hub.broker.execute(SimpleNamespace(payload=payload)) == refused
    assert hub.adapter.sent == []
    assert delivery_ledger.store().recent() == []
    assert _shown(hub.inbox) == []


# ── what one key covers ──────────────────────────────────────────────────────


class _Transport:
    """Stands in for the channel manager: keeps the exact call the broker makes."""

    def __init__(self):
        self.calls: list[tuple[str, str, dict]] = []

    async def send_channel_reply(self, channel, text, **kwargs):
        self.calls.append((channel, str(text), dict(kwargs)))
        return True


async def _key_of(broker, transport, task) -> str | None:
    assert (await broker.execute(task))["status"] == "ok"
    channel, text, kwargs = transport.calls[-1]
    assert (channel, text) == ("telegram", task.payload["text"])
    assert {name: value for name, value in kwargs.items() if name != "delivery_key"} == {
        "chat_id": task.payload["reply"]["chat_id"]}
    return kwargs.get("delivery_key")


async def test_the_key_is_the_tasks_own_and_survives_a_restart(tmp_path):
    transport = _Transport()
    broker = ChannelReplyBroker(inbox=ChannelInboxStore(tmp_path / "inbox.json"),
                                channel_manager=transport)
    queue = TaskQueue(str(tmp_path / "autonomy.db")).initialize()
    first_id = queue.enqueue("jarvis", "channel.reply", "one", risk_tier=1,
                             autonomy_level=ACT, payload=dict(REPLY))
    second_id = queue.enqueue("jarvis", "channel.reply", "two", risk_tier=1,
                              autonomy_level=ACT, payload=dict(REPLY))
    key = await _key_of(broker, transport, queue.get(first_id))
    other = await _key_of(broker, transport, queue.get(second_id))
    queue.close()

    queue = TaskQueue(str(tmp_path / "autonomy.db")).initialize()      # the hub restarted
    try:
        task = queue.get(first_id)
        assert await _key_of(broker, transport, task) == key
        assert await _key_of(broker, transport, replace(task, attempts=3)) == key
    finally:
        queue.close()

    assert key is not None and delivery_ledger.valid_delivery_key(key)
    assert re.fullmatch(rf"channel\.reply:{first_id}:[0-9a-f]{{32}}", key)
    # Nothing of the payload is in the key the ledger stores: not the text, not the chat.
    elsewhere = replace(task, payload={**REPLY, "text": "Something else entirely.",
                                       "reply": {"chat_id": 77}})
    assert await _key_of(broker, transport, elsewhere) == key
    # Another task with the same reply is another delivery; so is a task with the same
    # number in a queue file that was replaced (another creation time).
    assert other != key and delivery_ledger.valid_delivery_key(other)
    assert await _key_of(broker, transport, replace(
        task, created_at="2001-01-01T00:00:00.000000+00:00")) != key


async def test_two_tasks_with_the_same_reply_are_both_sent(hub):
    first, second = hub.approve(), hub.approve()

    await hub.worker.tick()

    assert [hub.queue.get(task_id).result["status"] for task_id in (first, second)] == [
        "ok", "ok"]
    assert len(hub.adapter.sent) == 2
    assert _receipts() == [("sent", "", True), ("sent", "", True)]
    assert _shown(hub.inbox) == ["On my way.", "On my way."]


async def test_a_reply_the_owner_edits_and_approves_again_is_sent_not_swallowed(
        hub, monkeypatch):
    """One key covers one approved version of a reply. A reply that went back to the
    owner after a try, was edited and approved again is a new delivery: the edited text
    must reach the chat, never be reported sent as a duplicate of the older text."""
    _done_fails_once(hub.queue, monkeypatch)
    task_id = hub.approve()
    await hub.worker.tick()     # delivered; the task waits for its retry
    hub.queue.transition(task_id, TaskStatus.BLOCKED, decided_by="policy",
                         decision="needs-approval", expected_status=TaskStatus.APPROVED)
    hub.queue.update_payload_policy(
        task_id, {**REPLY, "text": "Running late."}, risk_tier=1, autonomy_level=ACT,
        decided_by="owner", human_reason=None, approve=True)

    await hub.worker.tick()

    task = hub.queue.get(task_id)
    assert task.status == TaskStatus.DONE.value and task.result["status"] == "ok"
    assert [text for text, _kwargs in hub.adapter.sent] == ["On my way.", "Running late."]
    assert _shown(hub.inbox) == ["On my way.", "Running late."]


async def test_the_same_owner_editing_a_returned_reply_twice_sends_both_versions(
        hub, monkeypatch):
    """The owner's decision record is part of the key. One owner who edits and approves a
    reply that came back to the inbox, twice, approves it the same way both times
    (``decided_by`` owner, ``decision`` edit): only the decision record tells the two
    versions apart, and each must reach the chat, never be taken for the other."""

    def returned_and_edited(text):
        hub.queue.transition(task_id, TaskStatus.BLOCKED, decided_by="policy",
                             decision="needs-approval", expected_status=TaskStatus.APPROVED)
        return hub.queue.update_payload_policy(
            task_id, {**REPLY, "text": text}, risk_tier=1, autonomy_level=ACT,
            decided_by="owner", human_reason=None, approve=True)

    _done_fails_once(hub.queue, monkeypatch)
    task_id = hub.approve()
    await hub.worker.tick()     # delivered; the task waits for its retry
    first = returned_and_edited("Running late.")
    _done_fails_once(hub.queue, monkeypatch)
    await hub.worker.tick()     # the first edit is delivered; the task waits again
    second = returned_and_edited("Here in five.")
    await hub.worker.tick()

    assert (first.decided_by, first.decision) == (second.decided_by, second.decision) == (
        "owner", "edit")
    assert first.human_decision["id"] != second.human_decision["id"]
    task = hub.queue.get(task_id)
    assert task.status == TaskStatus.DONE.value and task.result["status"] == "ok"
    assert [text for text, _kwargs in hub.adapter.sent] == [
        "On my way.", "Running late.", "Here in five."]
    assert _receipts() == [("sent", "", True)] * 3
    assert _shown(hub.inbox) == ["On my way.", "Running late.", "Here in five."]


QUEUED_AT = {"created_at": "2026-12-19T08:00:00.000000+00:00"}


@pytest.mark.parametrize("identity", [
    QUEUED_AT, {"id": None, **QUEUED_AT}, {"id": 0, **QUEUED_AT}, {"id": -3, **QUEUED_AT},
    {"id": True, **QUEUED_AT}, {"id": "7", **QUEUED_AT},
    {"id": 7}, {"id": 7, "created_at": None}, {"id": 7, "created_at": ""},
], ids=["no-id", "none", "zero", "negative", "bool", "text",
        "no-creation-time", "creation-time-none", "creation-time-empty"])
async def test_a_task_object_that_is_not_a_queue_row_keeps_the_unkeyed_send(
        tmp_path, identity):
    transport = _Transport()
    inbox = ChannelInboxStore(tmp_path / "inbox.json")
    broker = ChannelReplyBroker(inbox=inbox, channel_manager=transport)

    out = await broker.execute(SimpleNamespace(payload=dict(REPLY), **identity))

    assert out["status"] == "ok"
    assert transport.calls == [("telegram", "On my way.", {"chat_id": 4242})]
    assert _shown(inbox) == ["On my way."]
