"""H089: the hub runs under a host's service manager, comes back from a crash, and what was
waiting to be delivered is delivered, once.

The service is installed with ``nerva service install --now`` and is this checkout's real
``serve.py``. ``tests/service_manager_rig.py`` says what stands in for what; the live half
runs systemd's own user manager wherever the machine lets one start.
"""
from __future__ import annotations

import contextlib
import http.client
import os
from types import SimpleNamespace

import pytest

from agents.core import channel_reply
from agents.core.autonomy import irreversible
from agents.core.autonomy.policy import AutonomyPolicy
from agents.core.autonomy.queue import MAX_ATTEMPTS, TaskQueue, TaskStatus
from agents.core.autonomy.worker import AutonomyWorker

pytestmark = pytest.mark.skipif(
    os.name != "posix",
    reason="windows-lane install-ownership: systemd and launchd per-user service units are POSIX only",
)


def _rig(tmp_path, monkeypatch, kind):
    from tests import service_manager_rig as rigs

    try:
        return rigs.Rig(tmp_path, {"systemd": rigs.LiveSystemd, "unit-rules": rigs.UnitRules}[kind], monkeypatch)
    except rigs.NoLiveSystemd as exc:
        pytest.skip(f"no private systemd user manager here: {exc}")


@pytest.mark.timeout(300)   # two real boots of the hub
@pytest.mark.parametrize("kind", ["unit-rules", "systemd"])
def test_an_approved_reply_survives_the_hub_dying_while_delivering_it(tmp_path, monkeypatch, kind):
    rig = _rig(tmp_path, monkeypatch, kind)
    try:
        code, said = rig.nerva_service("install", "--now")
        assert code == 0, said + rig.manager.journal()[-3000:]
        assert rig.manager.show()["ActiveState"] == "active" and rig.ready()   # up when "start" returns

        rig.telegram.owner_says("is the garden watered?")
        thread = rig.wait(lambda: rig.ask("/api/channels/inbox")["threads"], "the owner's message in the inbox")[0]
        queued = rig.ask(f"/api/channels/inbox/{thread['thread_id']}/reply", {"text": "Watered at seven."})
        # The process dies with this reply claimed and not yet handed to Telegram.
        first = int(rig.manager.show()["MainPID"])
        (tmp_path / "die-while-delivering").touch()
        with contextlib.suppress(OSError, http.client.HTTPException):   # approving runs it at once: the answer may die with the hub
            rig.ask(f"/autonomy/tasks/{queued['task_id']}/decision", {"action": "accept"})
        rig.wait(lambda: not (tmp_path / "die-while-delivering").exists(), "the crash")
        assert "Watered at seven." not in rig.telegram.sent
        rig.telegram.owner_says("and the roses, while you were away?")

        rig.wait(lambda: int(rig.manager.show()["MainPID"]) not in (0, first) and rig.ready(),
                 "the manager starting it again")
        assert rig.manager.show()["NRestarts"] == "1"
        rig.wait(lambda: "Watered at seven." in rig.telegram.sent, "the approved reply")
        rig.wait(lambda: any("while you were away" in message["text"] for message in
                             rig.ask(f"/api/channels/inbox/{thread['thread_id']}")["messages"]),
                 "the message that arrived while it was down")
        task = rig.wait(lambda: next((t for t in rig.ask("/autonomy/tasks?status=done")["tasks"]
                                      if t["id"] == queued["task_id"]), None), "the task done")
        assert task["result"]["status"] == "ok" and task["attempts"] == 2
        assert rig.telegram.sent.count("Watered at seven.") == 1
        code, said = rig.nerva_service("show")
        assert "still running" in said and "no reason left behind: killed from outside" in said

        code, said = rig.nerva_service("uninstall")
        assert code == 0 and rig.manager.show()["MainPID"] == "0", said
        assert "stopped by SIGTERM" in rig.nerva_service("show")[1]
    finally:
        rig.close()


# ── what each interrupted reply becomes ──────────────────────────────────────────

HOUR = 3600.0


class _World:
    """The hub's own queue, worker, reply broker, channel manager, delivery ledger and inbox
    over one data root; only the platform adapter is a stand-in. The hub dies by an exception
    no handler catches, and the clock moves by aging what is on disk."""

    def __init__(self, root, monkeypatch) -> None:
        from agents.core.channel_inbox import ChannelInboxStore
        from agents.core.channels import delivery_ledger
        from agents.core.channels.manager import ChannelManager

        self.root, self.patch, self.deliveries = root, monkeypatch, delivery_ledger
        self.sent, self.outcome = [], True
        self.queue = TaskQueue(str(root / "queue.db")).initialize()
        self.inbox = ChannelInboxStore(root / "inbox.json")
        delivery_ledger.set_store(delivery_ledger.ReliabilityStore(root / "deliveries.db"))
        manager = ChannelManager()
        manager.channels["telegram"] = self
        self.worker = AutonomyWorker(self.queue, policy=AutonomyPolicy(), executor=channel_reply.ChannelReplyBroker(
            inbox=self.inbox, channel_manager=manager).execute)

    async def send(self, response, **_kwargs):
        self.sent.append(str(response))
        if self.outcome == "unconfirmed":
            self.deliveries.note_unconfirmed_ack()
            return False
        return self.outcome

    def approve(self, decided_by="admin") -> int:
        task_id = self.queue.enqueue("veronica", "channel.reply", "Reply", payload={
            "channel": "telegram", "text": "On my way.", "thread_id": "telegram:77", "message_id": "m",
            "reply": {"chat_id": 77}})
        self.queue.transition(task_id, TaskStatus.APPROVED, decided_by=decided_by, decision="accept")
        return task_id

    async def dies_delivering(self, at: str) -> int:
        """*at*: as it is claimed, before the send, after it but before the thread shows it, or
        while the task is marked done after the platform's answer (sent, unknown, refused)."""
        task_id = self.approve()

        def died(*_args, **_kwargs):
            raise KeyboardInterrupt("the process is gone")

        with self.patch.context() as patch:
            if at == "claimed":
                patch.setattr(self.deliveries.ReliabilityStore, "open_delivery", died)
            elif at == "before":
                patch.setattr(self.deliveries.Delivery, "attempting_checked", died)
            elif at == "unshown":
                patch.setattr(self.inbox, "record_outbound", died)
            else:
                self.outcome = {"sent": True, "unknown": "unconfirmed", "refused": False}[at]
                real = self.queue.transition
                patch.setattr(self.queue, "transition", lambda task, status, **more: (
                    died() if status == TaskStatus.DONE else real(task, status, **more)))
            with pytest.raises(KeyboardInterrupt):
                await self.worker.tick()
        assert self.queue.get(task_id).status == "running"
        self.outcome = True
        return task_id

    def is_down_for(self, seconds: float) -> None:
        """Every time on disk moves back; what starts now is another process."""
        from datetime import UTC, datetime, timedelta

        for (task_id, updated) in self.queue._conn.execute("SELECT id, updated_at FROM tasks").fetchall():
            older = datetime.fromisoformat(updated) - timedelta(seconds=seconds)
            self.queue._conn.execute("UPDATE tasks SET updated_at=? WHERE id=?",
                                     (older.isoformat(timespec="microseconds"), task_id))
        self.queue._conn.commit()
        store = self.deliveries.store()
        with store._conn:
            store._conn.execute("UPDATE deliveries SET created=created-?, updated=updated-?", (seconds, seconds))
        self.patch.setattr(self.deliveries, "_BOOT", "the next hub")
        self.patch.setattr(channel_reply, "_LOADED_AT", datetime.now(UTC))

    async def hub_starts(self) -> None:
        from agents.core.hub_restart_apply import after_boot

        self.deliveries.store().recover(alive=lambda _pid: False)
        await after_boot(SimpleNamespace(autonomy=self.worker, autonomy_queue=self.queue, channel_inbox=self.inbox))
        await self.worker.tick()
        await self.worker.tick()

    def shown(self) -> list[str]:
        return [m["text"] for m in self.inbox.messages("telegram:77") if m["direction"] == "out"]


@pytest.fixture
def world(tmp_path, monkeypatch):
    from agents.core.channels import delivery_ledger

    before = delivery_ledger._STORE
    made = _World(tmp_path, monkeypatch)
    yield made
    made.queue.close()
    delivery_ledger.store().close()
    delivery_ledger.set_store(before)


@pytest.mark.parametrize("at,down", [
    ("sent", 1 * HOUR), ("sent", 25 * HOUR), ("unshown", 25 * HOUR), ("sent", 8 * 24 * HOUR)])
async def test_a_reply_that_went_out_is_never_sent_again_however_long_the_hub_was_down(world, at, down):
    task_id = await world.dies_delivering(at)
    world.is_down_for(down)
    if down > 7 * 24 * HOUR:   # by then the receipt itself is pruned, by the next hub's first send
        world.deliveries.store().open_delivery("telegram", "1", "another message").finished(True)
    await world.hub_starts()
    assert world.sent == ["On my way."]
    task = world.queue.get(task_id)
    if down <= 7 * 24 * HOUR:
        assert task.status == "done" and task.result["status"] == "ok" and world.shown() == ["On my way."]
    else:
        assert task.status == "failed" and task.result["delivery"] == "no_receipt"


async def test_a_delivered_reply_the_dead_hub_had_not_shown_joins_its_chats_conversation_once(
        world, tmp_path, monkeypatch):
    """H062: the task is settled without running again, so the next hub adds the copy itself."""
    from agents.core.hub_restart_apply import after_boot
    from tests.h062_fixture import hub, say, settled

    await world.dies_delivering("unshown")
    world.is_down_for(25 * HOUR)
    orch, _telegram, _clock = hub(tmp_path, monkeypatch)
    orch.autonomy, orch.autonomy_queue, orch.channel_inbox = world.worker, world.queue, world.inbox
    for _ in range(2):
        await after_boot(orch)
        await settled(orch)
    await say(orch, "great", chat=77, sender=9)
    assert world.sent == ["On my way."] and world.shown() == ["On my way."]
    assert orch.seen[-1]["history"].count("On my way.") == 1


@pytest.mark.parametrize("down", [1 * HOUR, 25 * HOUR])
async def test_a_reply_that_may_have_arrived_is_failed_and_says_so(world, down):
    task_id = await world.dies_delivering("unknown")
    world.is_down_for(down)
    await world.hub_starts()
    task = world.queue.get(task_id)
    assert world.sent == ["On my way."] and world.shown() == []
    assert task.status == "failed" and task.result["delivery"] == "unknown"


@pytest.mark.parametrize("at", ["claimed", "before", "refused"])
@pytest.mark.parametrize("down", [0.0, 1.1 * HOUR, 25 * HOUR])
async def test_a_reply_that_provably_did_not_leave_is_delivered_once_however_late(world, at, down):
    task_id = await world.dies_delivering(at)
    already = len(world.sent)   # a refused try did reach the adapter
    world.is_down_for(down)
    await world.hub_starts()
    assert len(world.sent) == already + 1 and world.shown() == ["On my way."]
    assert world.queue.get(task_id).status == "done"


async def test_a_receipt_pushed_out_by_newer_ones_is_not_taken_for_a_reply_that_never_left(world, monkeypatch):
    task_id = await world.dies_delivering("sent")
    world.is_down_for(25 * HOUR)
    monkeypatch.setattr(world.deliveries, "MAX_ROWS", 3)
    for _ in range(4):
        world.deliveries.store().open_delivery("telegram", "1", "another message").finished(True)
    await world.hub_starts()
    assert world.sent == ["On my way."]
    assert world.queue.get(task_id).result["delivery"] == "no_receipt"


@pytest.mark.parametrize("down", [25 * HOUR, 8 * 24 * HOUR])
async def test_a_sent_reply_that_was_waiting_for_its_bookkeeping_is_not_sent_again_either(world, monkeypatch, down):
    """The task went back to approved after the send; then the hub was down for a day, or for
    longer than its receipt is kept."""
    real, broke = world.queue.transition, []

    def once(task, status, **more):
        if status == TaskStatus.DONE and not broke:
            broke.append(task)
            raise OSError("disk full")
        return real(task, status, **more)

    monkeypatch.setattr(world.queue, "transition", once)
    task_id = world.approve()
    await world.worker.tick()
    assert broke and world.queue.get(task_id).status == "approved"
    never_started = world.approve()
    world.is_down_for(down)
    if down > 7 * 24 * HOUR:
        world.deliveries.store().open_delivery("telegram", "1", "another message").finished(True)
    await world.hub_starts()
    assert world.sent == ["On my way."] * 2   # the first once, and the one that had not started
    assert world.queue.get(never_started).status == "done"
    task = world.queue.get(task_id)
    if down <= 7 * 24 * HOUR:
        assert task.status == "done"
    else:
        assert task.status == "failed" and task.result["delivery"] == "no_receipt"


async def test_an_earlier_send_whose_receipt_is_gone_is_not_hidden_by_a_later_try(world):
    """Sent; a week with the queue halted; claimed once more just as the hub dies."""
    task_id = await world.dies_delivering("sent")
    world.is_down_for(8 * 24 * HOUR)
    world.queue._conn.execute("UPDATE tasks SET created_at=updated_at")
    world.queue._conn.commit()
    world.deliveries.store().open_delivery("telegram", "1", "another message").finished(True)
    world.queue.increment_attempts(task_id)   # the second try stamps the row anew
    world.is_down_for(60)
    await world.hub_starts()
    assert world.sent == ["On my way."] and world.queue.get(task_id).result["delivery"] == "no_receipt"


async def test_the_coordinator_leaves_an_interrupted_reply_for_the_hub_to_judge(world):
    """It runs the reaper on the shared queue: after an hour it failed the reply unsent."""
    task_id = await world.dies_delivering("before")
    other = world.queue.enqueue("ultron", "terminal.exec", "Run", payload={})
    world.queue.transition(other, TaskStatus.APPROVED)
    world.queue.transition(other, TaskStatus.RUNNING)
    world.is_down_for(1.1 * HOUR)
    with channel_reply.replies_left_to_the_hub():
        assert (await world.worker.tick())["reaped"] == 1     # the other kind, as before
    assert world.queue.get(task_id).status == "running" and world.queue.get(other).status == "failed"
    await world.worker.tick()                                 # nor the hub's own first tick
    assert world.queue.get(task_id).status == "running"
    await world.hub_starts()
    assert world.sent == ["On my way."] and world.queue.get(task_id).status == "done"


async def test_a_reply_stuck_in_the_running_hub_is_still_reaped(world):
    import time

    task_id = await world.dies_delivering("before")           # claimed after this process began
    world.worker._clock = lambda: time.time() + 2 * HOUR
    assert (await world.worker.tick())["reaped"] == 1
    assert world.queue.get(task_id).result["error"] == "stuck_running_ttl"


def _running(queue, **changes):
    task_id = queue.enqueue("veronica", "channel.reply", "Reply", payload={"text": "x"})
    queue.transition(task_id, TaskStatus.APPROVED, decided_by=changes.get("decided_by", "admin"), decision="accept")
    queue.transition(task_id, TaskStatus.RUNNING)
    for _ in range(changes.get("attempts", 1)):
        queue.increment_attempts(task_id)
    return task_id


@pytest.fixture
def queue(world):
    return world.queue


def _later(monkeypatch):
    """This process began after the rows were claimed."""
    from datetime import UTC, datetime, timedelta

    monkeypatch.setattr(channel_reply, "_LOADED_AT", datetime.now(UTC) + timedelta(seconds=1))


def test_a_reply_out_of_attempts_is_failed_with_its_reason_not_tried_for_ever(queue, monkeypatch):
    spent, fresh = _running(queue, attempts=MAX_ATTEMPTS), _running(queue)
    _later(monkeypatch)
    assert channel_reply.recover_interrupted(queue) == {"requeued": 1, "failed": 1, "delivered": 0}
    assert queue.get(fresh).status == "approved" and queue.get(fresh).decided_by == "admin"
    assert queue.get(spent).status == "failed"
    assert queue.get(spent).result["error"] == "interrupted_by_hub_exit"


@pytest.mark.parametrize("column,value", [
    ("decided_by", "consent"), ("decided_by", "owner_once"), ("mediation_execution_id", "one-execution")])
def test_a_reply_approved_for_one_execution_only_is_not_run_a_second_time(queue, monkeypatch, column, value):
    """The private claims those approvals need are not remade here: the row says what they left."""
    task_id = _running(queue)
    queue._conn.execute(f"UPDATE tasks SET {column}=? WHERE id=?", (value, task_id))   # nosec B608
    queue._conn.commit()
    _later(monkeypatch)
    assert channel_reply.recover_interrupted(queue) == {"requeued": 0, "failed": 1, "delivered": 0}
    task = queue.get(task_id)
    assert task.status == "failed" and task.result["single_use"] is True and task.result["delivery"] == "not_sent"


def test_nothing_is_settled_while_mediated_work_is_on_hold(queue, monkeypatch):
    task_id = _running(queue)
    _later(monkeypatch)
    monkeypatch.setattr(queue, "mediation_mode", "hold")
    assert not any(channel_reply.recover_interrupted(queue).values()) and queue.get(task_id).status == "running"


def test_a_reply_this_hub_is_delivering_now_is_left_alone(queue):
    task_id = _running(queue)
    assert not any(channel_reply.recover_interrupted(queue).values())
    assert queue.get(task_id).status == "running"


def test_other_kinds_left_running_are_not_run_again(queue, monkeypatch):
    task_id = queue.enqueue("ultron", "terminal.exec", "Run", payload={})
    queue.transition(task_id, TaskStatus.APPROVED)
    queue.transition(task_id, TaskStatus.RUNNING)
    _later(monkeypatch)
    channel_reply.recover_interrupted(queue)
    assert queue.get(task_id).status == "running"


async def test_the_headless_coordinator_leaves_an_approved_reply_for_the_hub(queue, monkeypatch, tmp_path):
    """It shares the queue and has no channel: while the hub was down it ran the approved
    reply to nobody and marked it done."""
    import asyncio

    from agents.core import backup
    from scripts import coordinator

    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    ran, held = [], []

    async def execute(task):
        ran.append(task.id)
        return {"status": "failed"}

    worker = AutonomyWorker(queue, SimpleNamespace(mode="assist"), executor=execute)
    task_id = queue.enqueue("veronica", "channel.reply", "Reply", payload={"text": "x"})
    queue.transition(task_id, TaskStatus.APPROVED, decided_by="admin", decision="accept")
    stop = asyncio.Event()

    async def start_channels():
        await worker._run_runnable(queue.runnable())
        held.append(irreversible.held_here(queue.get(task_id)))
        stop.set()

    async def nothing():
        return None

    async def build():
        return SimpleNamespace(_runtime_settings={}, start_channels=start_channels,
                               stop_channels=nothing, aclose=nothing)

    monkeypatch.setattr(coordinator, "_build_orchestrator", build)
    await coordinator._run_marked(stop, backup, 0.05)
    assert ran == [] and queue.get(task_id).status == "approved"
    assert held == ["hub_delivers_replies"] and channel_reply.held_here() is None
