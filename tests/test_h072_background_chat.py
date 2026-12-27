"""H072: start, inspect and cancel background work from chat, and receive its completion.

A real orchestrator with a fake local model and a fake Telegram transport: every command goes
in through ``channel_handler``, the way an admitted Telegram message does."""

import asyncio
import re
import sqlite3
import time
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from agents.core import safe_mode
from agents.core import session_background as bg
from agents.core import session_background_store as store
from agents.core.channels import delivery_ledger
from agents.core.checkpoint import CheckpointManager
from agents.core.commands import MESSAGE_ARRIVED, side_question_command_name
from agents.core.session_continuation import current_instance
from tests.golden_harness import make_golden_orchestrator

ANSWER = "Two decisions: keep the blue notebook, book the hall."


class Transport:
    def __init__(self):
        self._running, self.allowed_users, self.accept = True, [42], True
        self.sent = []

    async def send(self, text, **kwargs):
        self.sent.append((str(kwargs.get("chat_id")), str(text)))
        return self.accept


@pytest.fixture
async def chat(tmp_path, monkeypatch):
    orch, model = await make_golden_orchestrator(monkeypatch, tmp_path, reply=ANSWER)
    # The checkpoint module bound its default path at import, so it would be shared.
    orch.checkpoints.close()
    orch.checkpoints = CheckpointManager(str(tmp_path / "chats.db"))
    orch.checkpoints.initialize()
    orch.memory.set_checkpoint_manager(orch.checkpoints)
    adapter = Transport()
    orch.channels["telegram"] = adapter
    monkeypatch.setattr(orch, "_telegram_owner_settings",
                        lambda: {"autonomy.owner_chat_id": "42", "autonomy.owner_user_ids": [42]})
    setting = orch.get_setting
    monkeypatch.setattr(orch, "get_setting", lambda key, default=None:
                        "42" if key == "autonomy.owner_chat_id" else setting(key, default))
    orch.heartbeat_scheduler = SimpleNamespace(
        scheduler=SimpleNamespace(running=True, get_job=lambda job: None if job.startswith("job-") else True,
                                  add_job=lambda *args, **kwargs: None,
                                  get_jobs=lambda: [SimpleNamespace(id="jobs-manual-dispatch")]))
    # A person's follow-up normally has two seconds of priority over background work.
    orch._turn_finished_at = NoPause()
    yield Chat(orch, model, adapter)
    # A chat title is still being written from a worker thread; closing under it can crash.
    if titles := set(getattr(orch, "_title_tasks", None) or ()):
        await asyncio.wait(titles, timeout=1)
    orch.checkpoints.close()


class NoPause(dict):
    def get(self, key, default=None):
        return default


class Chat:
    def __init__(self, orch, model, adapter):
        self.orch, self.model, self.adapter = orch, model, adapter

    async def say(self, text, *, sender="42", chat_id="42", chat_type="private"):
        return await self.orch.channel_handler(text, channel="telegram", sender=sender, chat_id=chat_id,
                                               chat_type=chat_type)

    async def say_on_the_desktop(self, text, sid="session_desktop"):
        """The steps of the web door: its lease, then the turn."""
        from agents import web
        from agents.core.commands import Principal
        from agents.core.orchestrator import bind_turn_principal, reset_turn_principal

        if sid not in self.orch.memory.conversation.sessions:
            await self.orch.memory.new_session(sid)
        token = bind_turn_principal(Principal(channel="web", admin=True))
        beside = side_question_command_name(text) is not None
        try:
            async with web._turn_lease(self.orch, sid, side_question=beside):
                return await self.orch.handle_input(text, channel="web", session_id=sid)
        finally:
            reset_turn_principal(token)

    def tasks(self):
        return store.list_items(self.orch.checkpoints)["items"]

    @property
    def sid(self):
        return next(iter(self.orch._channel_sessions.values()))

    def task(self, sid=None):
        sid = sid or self.sid
        cp = self.orch.checkpoints
        return store.list_items(cp, sid, current_instance(cp, sid))["current"]["task"]

    def slow_model(self, about=""):
        """A model that answers when told to. ``entered`` is set when it is asked *about* that: the hub also asks it on
        its own, for the title of the first exchange say."""
        entered, release = asyncio.Event(), asyncio.Event()

        async def generate(*args, **kwargs):
            if about in repr((args, kwargs)):
                entered.set()
            await release.wait()
            return ANSWER

        self.model.generate = generate
        return entered, release


async def stop(*tasks):
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


async def test_owner_telegram_dm_starts_a_task_and_gets_the_reply_in_the_same_chat(chat):
    reply = await chat.say("/bg List the decisions in this conversation")
    assert "queued" in reply and "sent to this chat" in reply
    assert chat.task()["status"] == "queued"
    chat.adapter.sent.clear()

    await bg.scan(chat.orch)

    assert len(chat.adapter.sent) == 1
    target, text = chat.adapter.sent[0]
    assert target == "42" and ANSWER in text and text.startswith("Background task finished")
    assert chat.task()["status"] == "done"
    history = await chat.orch.memory.get_history(chat.sid)
    assert history[-1]["role"] == "assistant" and history[-1]["content"] == ANSWER
    # Delivered in the chat, so the desktop shows nothing unread and nothing runs twice.
    assert chat.tasks() == []
    await bg.scan(chat.orch)
    assert len(chat.adapter.sent) == 1


async def test_status_and_cancel_answer_from_the_same_chat_while_the_task_runs(chat):
    await chat.say("/bg List the decisions")
    entered, release = chat.slow_model()
    runner = asyncio.create_task(bg.scan(chat.orch))
    try:
        await asyncio.wait_for(entered.wait(), 10)
        before = await chat.orch.memory.get_history(chat.sid)
        status = await asyncio.wait_for(chat.say("/bg status"), 5)
        assert "running" in status and "jarvis" in status
        cancelled = await asyncio.wait_for(chat.say("/bg Cancel"), 5)
        assert "cancelled" in cancelled
        await asyncio.wait_for(runner, 5)
        assert await chat.orch.memory.get_history(chat.sid) == before
        release.set()
        chat.adapter.sent.clear()
        await bg.scan(chat.orch)
        assert chat.adapter.sent == [] and chat.task()["status"] == "cancelled"
        assert "The last one is cancelled" in await chat.say("/bg cancel")
    finally:
        await stop(runner)


@pytest.mark.parametrize("surface", ["telegram", "web"])
async def test_a_cancel_also_drops_an_instruction_that_still_waits_for_the_reply(chat, surface):
    await chat.say("hello")
    say = chat.say if surface == "telegram" else chat.say_on_the_desktop
    entered, release = chat.slow_model("a long question")
    turn = asyncio.create_task(say("a long question"))
    waiting = None
    try:
        await asyncio.wait_for(entered.wait(), 10)
        waiting = asyncio.create_task(say("/bg Delete the old notes"))
        await asyncio.sleep(0.05)
        assert not waiting.done()
        reply = await asyncio.wait_for(say("/bg cancel"), 5)
        assert "still waiting for the current reply will not start" in reply
        release.set()
        await asyncio.wait_for(turn, 10)
        assert "not started" in await asyncio.wait_for(waiting, 10)
        assert chat.tasks() == []
        # Only what came before the cancel is dropped.
        assert "queued" in await say("/bg List the decisions")
    finally:
        release.set()
        await stop(*(task for task in (turn, waiting) if task))


async def test_a_cancel_from_another_process_stops_the_send(chat, monkeypatch):
    """The other process only writes the cancellation. The turn finishes before the next
    check sees it, and its answer still must not be sent."""
    monkeypatch.setattr(bg, "CANCEL_CHECK_SECONDS", 60)
    await chat.say("/bg List the decisions")
    entered, release = chat.slow_model()
    runner = asyncio.create_task(bg.scan(chat.orch))
    try:
        await asyncio.wait_for(entered.wait(), 10)
        cp = chat.orch.checkpoints
        store.cancel(cp, chat.sid, current_instance(cp, chat.sid), chat.task()["revision"])
        chat.adapter.sent.clear()
        release.set()
        await asyncio.wait_for(runner, 10)
        assert not any(ANSWER in text for _, text in chat.adapter.sent)
        assert chat.task()["status"] == "cancelled"
    finally:
        await stop(runner)


@pytest.mark.parametrize("who", [
    {"sender": "7", "chat_id": "7"},
    {"sender": "42", "chat_id": "-100", "chat_type": "group"},
])
async def test_a_guest_or_a_group_cannot_start_see_or_cancel_background_work(chat, who):
    await chat.say("/bg List the decisions")
    for text in ("/bg Steal the notes", "/bg status", "/bg cancel", "/agents", "/agents stop bg-1"):
        reply = await chat.say(text, **who)
        assert "bg-" not in reply and "queued" not in reply, (text, reply)
    assert [row["task"]["status"] for row in chat.tasks()] == ["queued"]


async def test_a_new_conversation_before_dispatch_runs_nothing_and_says_so(chat):
    await chat.say("/bg List the decisions")
    old = chat.sid
    await chat.say("/new")
    assert chat.sid != old
    chat.adapter.sent.clear()
    calls = len(chat.model.calls)
    await bg.scan(chat.orch)
    assert len(chat.model.calls) == calls
    assert chat.task(old)["status"] == "failed"
    assert len(chat.adapter.sent) == 1
    target, text = chat.adapter.sent[0]
    assert target == "42" and "did not finish" in text and "List the decisions" not in text
    await bg.scan(chat.orch)
    assert len(chat.adapter.sent) == 1


async def test_a_failed_local_turn_is_reported_once_in_the_chat(chat):
    await chat.say("/bg List the decisions")

    async def broken(*args, **kwargs):
        raise RuntimeError("synthetic private backend detail")

    chat.orch.handle_input = broken
    chat.adapter.sent.clear()
    await bg.scan(chat.orch)
    await bg.scan(chat.orch)
    assert len(chat.adapter.sent) == 1
    assert "did not finish" in chat.adapter.sent[0][1] and "private" not in chat.adapter.sent[0][1]
    assert chat.tasks()[0]["notice"]["kind"] == "review"


async def test_a_revoked_owner_receives_neither_the_answer_nor_the_notice(chat, monkeypatch):
    await chat.say("/bg List the decisions")
    monkeypatch.setattr(chat.orch, "_telegram_owner_settings",
                        lambda: {"autonomy.owner_chat_id": "42", "autonomy.owner_user_ids": [99]})
    chat.adapter.sent.clear()
    await bg.scan(chat.orch)
    assert chat.adapter.sent == [] and chat.task()["status"] == "failed"


async def test_an_unconfirmed_send_leaves_a_review_and_is_never_replayed(chat):
    await chat.say("/bg List the decisions")
    chat.adapter.sent.clear()
    chat.adapter.accept = False
    await bg.scan(chat.orch)
    calls = len(chat.model.calls)
    chat.adapter.accept = True
    await bg.scan(chat.orch)
    assert len(chat.model.calls) == calls
    assert sum(ANSWER in text for _, text in chat.adapter.sent) == 1
    assert chat.task()["status"] == "failed" and "not confirmed" in chat.task()["reason"]
    assert chat.tasks()[0]["notice"]["kind"] == "review"


async def test_an_unconfirmed_answer_does_not_wait_to_be_sent_again_after_a_restart(chat, tmp_path):
    """The task's review tells the owner; H081 keeps the text of a reply only where nobody is told."""
    before = delivery_ledger._STORE
    delivery_ledger.set_store(delivery_ledger.ReliabilityStore(tmp_path / "receipts.db"))
    try:
        await chat.say("/bg List the decisions")

        async def gateway_error(text, **_kwargs):
            delivery_ledger.note_send_failure(status=502)
            return False

        chat.adapter.send = gateway_error
        await bg.scan(chat.orch)
        receipts = delivery_ledger.store().receipt_snapshot()
        assert receipts["deliveries"][0]["state"] == "unknown" and receipts["resend"]["kept_count"] == 0
        assert "not confirmed" in chat.task()["reason"]
    finally:
        delivery_ledger._STORE.close()
        delivery_ledger.set_store(before)


async def test_queued_work_waits_for_telegram_after_a_restart(chat):
    await chat.say("/bg List the decisions")
    chat.adapter._running = False
    await bg.scan(chat.orch)
    assert chat.task()["status"] == "queued"
    chat.adapter._running = True
    chat.adapter.sent.clear()
    await bg.scan(chat.orch)
    assert chat.task()["status"] == "done" and len(chat.adapter.sent) == 1


async def test_a_turn_lost_in_a_crash_is_reported_once_and_never_replayed(chat):
    await chat.say("/bg List the decisions")
    cp, sid = chat.orch.checkpoints, chat.sid
    instance = current_instance(cp, sid)
    store.claim(cp, sid, instance, chat.task()["revision"])     # this process then dies
    chat.adapter.sent.clear()
    await bg.scan(chat.orch)
    assert chat.task()["status"] == "running" and chat.adapter.sent == []   # it may still be alive

    with cp._lock, cp._conn as db:
        db.execute("UPDATE session_history_instances SET background_task="
                   "json_set(background_task,'$.seen_at',?) WHERE session_id=?",
                   (time.time() - bg.LOST_SECONDS - 1, sid))
    chat.adapter._running = False                                # Telegram is not up yet
    calls = len(chat.model.calls)
    await bg.scan(chat.orch)
    assert chat.task()["status"] == "interrupted"
    chat.adapter._running = True
    await bg.scan(chat.orch)
    await bg.scan(chat.orch)
    assert len(chat.model.calls) == calls and len(chat.adapter.sent) == 1
    assert "did not finish" in chat.adapter.sent[0][1]


async def test_a_live_long_turn_is_never_taken_for_a_lost_one(chat, monkeypatch):
    monkeypatch.setattr(bg, "CANCEL_CHECK_SECONDS", 0.02)
    monkeypatch.setattr(bg, "BEAT_SECONDS", 0.0)
    monkeypatch.setattr(bg, "LOST_SECONDS", 0.5)
    await chat.say("/bg List the decisions")
    entered, release = chat.slow_model()
    runner = asyncio.create_task(bg.scan(chat.orch))
    try:
        await asyncio.wait_for(entered.wait(), 10)
        await asyncio.sleep(0.7)
        # Another hub on the same database does not hold this turn in memory.
        other = SimpleNamespace(checkpoints=chat.orch.checkpoints)
        await bg.scan(other)
        assert chat.task()["status"] == "running"
        release.set()
        await asyncio.wait_for(runner, 10)
        assert chat.task()["status"] == "done"
    finally:
        await stop(runner)


@pytest.mark.parametrize("broken", ["beat", "is_running"])
async def test_a_busy_database_does_not_cancel_a_healthy_turn(chat, monkeypatch, broken):
    monkeypatch.setattr(bg, "CANCEL_CHECK_SECONDS", 0.02)
    monkeypatch.setattr(bg, "BEAT_SECONDS", 0.0)
    await chat.say("/bg List the decisions")
    entered, release = chat.slow_model()
    real, failed = getattr(store, broken), []

    def locked(*args):
        if release.is_set():
            return real(*args)
        failed.append(1)
        raise sqlite3.OperationalError("database is locked")

    runner = asyncio.create_task(bg.scan(chat.orch))
    try:
        await asyncio.wait_for(entered.wait(), 10)
        monkeypatch.setattr(store, broken, locked)
        chat.adapter.sent.clear()
        while len(failed) < 3 and not runner.done():
            await asyncio.sleep(0.01)
        release.set()
        await asyncio.wait_for(runner, 10)
        assert chat.task()["status"] == "done"
        assert len(chat.adapter.sent) == 1 and ANSWER in chat.adapter.sent[0][1]
    finally:
        await stop(runner)


@pytest.mark.parametrize("held", [2, 99], ids=["for a moment", "past every retry"])
async def test_a_task_that_finished_is_never_reported_as_lost_when_its_end_could_not_be_stored(chat, monkeypatch, held):
    monkeypatch.setattr(bg, "FINISH_RETRY_SECONDS", (0.0, 0.0, 0.0))
    await chat.say("/bg List the decisions")
    chat.adapter.sent.clear()
    real, failed = store.finish, []

    def locked(*args):
        if len(failed) < held:
            failed.append(1)
            raise sqlite3.OperationalError("database is locked")
        return real(*args)

    monkeypatch.setattr(store, "finish", locked)
    await bg.scan(chat.orch)
    assert len(chat.adapter.sent) == 1 and ANSWER in chat.adapter.sent[0][1]
    if held == 99:
        assert chat.task()["status"] == "running"          # nobody could write it down yet
        monkeypatch.setattr(store, "finish", real)
        cp, sid = chat.orch.checkpoints, chat.sid
        with cp._lock, cp._conn as db:
            db.execute("UPDATE session_history_instances SET background_task="
                       "json_set(background_task,'$.seen_at',?) WHERE session_id=?",
                       (time.time() - bg.LOST_SECONDS - 1, sid))
        await bg.scan(chat.orch)
    assert chat.task()["status"] == "done"
    await bg.scan(chat.orch)
    assert len(chat.adapter.sent) == 1                      # the reply, and no word of a stopped hub


async def test_a_task_started_on_the_desktop_never_sends_to_telegram(chat):
    await chat.say("hello")
    cp, sid = chat.orch.checkpoints, chat.sid
    await bg.change(chat.orch, sid, current_instance(cp, sid), action="start", revision=None,
                    prompt="List the decisions")
    chat.adapter.sent.clear()
    await bg.scan(chat.orch)
    assert chat.adapter.sent == [] and chat.task()["status"] == "done"
    assert chat.tasks()[0]["notice"]["kind"] == "reply"


async def test_safe_mode_leaves_the_task_and_its_notices_waiting(chat, monkeypatch):
    await chat.say("/bg List the decisions")
    chat.adapter.sent.clear()
    monkeypatch.setattr(safe_mode, "enabled", lambda: True)
    await bg.scan(chat.orch)
    assert chat.adapter.sent == [] and chat.task()["status"] == "queued"


# ── /agents: everything that runs, in one list ────────────────────────────────


def delegate(queue, spawn, *, session="", route=None, background=True, status=None, finished=None, created=None):
    queue.delegation_start({"delegation_id": f"d-{spawn}", "spawn_id": spawn, "boot_id": "boot",
                            "agent": "ultron", "goal": "Synthetic private goal",
                            "background": background, "origin": {**route, "session": session} if route else None,
                            "created_at": created or time.time()})
    if status:
        queue.delegation_finish(f"d-{spawn}", status, {"output": "Synthetic private output"},
                                finished_at=finished or time.time(),
                                delivered_to=None if background else "inline")


async def test_agents_lists_every_source_with_ages_and_hides_the_instructions(chat):
    orch = chat.orch
    assert "Nothing is running" in await chat.say("/agents")
    await chat.say("/bg Synthetic private instruction")
    delegate(orch.autonomy_queue, "sub-one", created=time.time() - 125)
    delegate(orch.autonomy_queue, "sub-done", status="done")
    job = orch.jobs.store.create(name="Morning check", schedule_text="0 8 * * *",
                                 action={"type": "remind", "message": "Synthetic private reminder"})
    orch.jobs.request_run(job.id)
    entered, release = chat.slow_model()
    runner = asyncio.create_task(bg.scan(orch))
    try:
        await asyncio.wait_for(entered.wait(), 10)
        listing = await asyncio.wait_for(chat.say("/agents"), 5)
    finally:
        release.set()
        await stop(runner)
    assert "bg-" in listing and "running" in listing
    assert "sub-one" in listing and "2m" in listing and "ultron" in listing
    assert "Morning check" in listing
    assert "private" not in listing and "sub-done" not in listing
    assert chat.sid not in listing


async def test_agents_lists_a_job_the_scheduler_started_once_with_its_approved_work(chat, tmp_path):
    """A schedule slot calls ``fire`` and leaves no request row; a manual run leaves one."""
    from agents.core.autonomy.work_runs import WorkRunLedger

    orch = chat.orch
    runner, entered, release = orch.jobs, asyncio.Event(), asyncio.Event()

    async def execute(*args, **kwargs):
        entered.set()
        await release.wait()
        return "done", None

    runner._execute = execute

    def job(name):
        return runner.store.create(name=name, schedule_text="0 8 * * *",
                                   action={"type": "remind", "message": "Synthetic private reminder"})

    slot, script = job("Morning check"), job("Weekly script")
    runner.store.script_attempts.reserve(script, datetime.now(UTC).isoformat())
    task = orch.autonomy_queue.enqueue("friday", "toolrpc.terminal_run", "Synthetic private title",
                                       autonomy_level="act")
    orch.autonomy_queue.transition(task, "approved")
    orch.autonomy_queue.transition(task, "running")
    orch.work_runs = WorkRunLedger(tmp_path / "runs.db")
    goal = orch.work_runs.open_run(SimpleNamespace(goal_id="g-1", title="Synthetic private goal",
                                                   approved_by="task:1:owner"))
    firing = asyncio.create_task(runner.fire(slot.id))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        listing = await chat.say("/agents")
        rows = [line for line in listing.splitlines() if "Morning check" in line]
        assert len(rows) == 1
        assert re.fullmatch(rf"- job running: Morning check \({slot.id}\), \d+s", rows[0])
        assert "job waiting: Weekly script" in listing
        assert f"task #{task} running (toolrpc.terminal_run, friday)" in listing
        assert f"goal run {goal.id}" in listing
        assert "private" not in listing
        # The owner asks for the same job meanwhile: that request waits, and has its own row.
        runner.request_run(slot.id)
        assert (await chat.say("/agents")).count("Morning check") == 2
    finally:
        release.set()
        await asyncio.wait_for(firing, 5)
        orch.work_runs.close()
    listing = await chat.say("/agents")
    assert "job running" not in listing and "job queued: Morning check" in listing
    await runner.drain_manual()
    assert "Morning check" not in await chat.say("/agents")


async def test_an_idle_hub_names_what_it_looked_at(chat):
    listing = await chat.say("/agents")
    assert listing.startswith("Nothing is running")
    for kind in ("background task", "chat turn", "sub-agent", "job", "approved task", "goal", "code session"):
        assert kind in listing


async def test_a_job_named_after_its_own_text_is_listed_by_id(chat):
    assert "Armed" in await chat.say("/remind in 30m | Synthetic private: call the oncologist about results")
    create = chat.orch.jobs.store.create
    create(name="synthetic  PRIVATE summary\u2026", schedule_text="0 8 * * *",
           action={"type": "ask", "agent": "jarvis", "prompt": "Synthetic private summary of the week"})
    create(name="Reminder: Synthetic private call", schedule_text="0 8 * * *",
           action={"type": "remind", "message": "synthetic private call"})
    create(name="Synthetic private note", schedule_text="0 9 * * *",
           action={"type": "task", "kind": "note", "title": "Synthetic private note"})
    jobs = chat.orch.jobs.store.list()
    assert len(jobs) == 4
    for job in jobs:
        chat.orch.jobs.request_run(job.id)
    listing = await chat.say("/agents")
    assert "private" not in listing.lower()
    assert all(f"job queued: {job.id} ({job.action['type']})" in listing for job in jobs)


async def test_agents_stops_one_task_from_another_conversation(chat):
    await chat.say("/bg List the decisions")
    old = chat.sid
    row = next(line for line in (await chat.say("/agents")).splitlines() if "bg-" in line)
    key = next(word for word in row.replace(":", " ").split() if word.startswith("bg-"))
    await chat.say("/new")
    assert "No background work" in await chat.say("/agents stop bg-nothing")
    assert chat.task(old)["status"] == "queued"
    assert "cancelled" in await chat.say(f"/agents stop {key}")
    assert chat.task(old)["status"] == "cancelled"


async def test_agents_stops_a_running_sub_agent(chat):
    stopped = []
    chat.orch.subagents = SimpleNamespace(
        stop=lambda key, reason: stopped.append((key, reason)) or {"ok": key == "sub-one", "reason": "unknown_spawn"})
    assert "stopping" in (await chat.say("/agents stop sub-one")).lower()
    assert "No background work" in await chat.say("/agents stop sub-two")
    assert [key for key, _ in stopped] == ["sub-one", "sub-two"]


async def test_agents_says_when_a_source_cannot_be_read(chat, monkeypatch):
    def broken(**kwargs):
        raise sqlite3.OperationalError("synthetic private path")

    monkeypatch.setattr(chat.orch.autonomy_queue, "delegation_list", broken)
    listing = await chat.say("/agents")
    assert "Nothing is running" not in listing
    assert "could not be read" in listing and "private" not in listing


# ── finished sub-agents: one notice, in the conversation that started them ─────


TELEGRAM = {"channel": "telegram", "chat": "42", "sender": "42", "scope": "dm"}
WEB = {"channel": "web", "chat": "", "sender": "", "scope": "dm"}


@pytest.mark.parametrize("who, told", [
    ({}, 1), ({"sender": "7", "chat_id": "7"}, 0), ({"chat_id": "-100", "chat_type": "group"}, 0),
])
async def test_a_background_sub_agent_is_announced_only_to_the_owners_own_chat(chat, who, told):
    from agents.core.subagents import SubAgentManager

    queue = chat.orch.autonomy_queue
    release = asyncio.Event()

    async def runner(task, session, agent, *args, **kwargs):
        await release.wait()
        return {"output": "done"}

    manager = SubAgentManager(runner=runner, store=queue)
    seen = {}

    async def turn(text, channel="voice", **kwargs):
        seen.update(await manager.spawn_background("Look at the notes", agent="jarvis"))
        return "started"

    chat.orch.handle_input = turn
    chat.orch.handle_input_stream = turn
    await chat.say("please delegate that", **who)
    assert seen["status"] == "running"
    release.set()
    await asyncio.gather(*list(manager._background))
    chat.adapter.sent.clear()
    await bg.scan(chat.orch)
    assert [target for target, text in chat.adapter.sent if "1 sub-agent has ended" in text] == ["42"] * told
    assert len(chat.adapter.sent) == told
    # The route is bookkeeping: no listing shows it.
    assert "origin_json" not in queue.delegation_list()[0]
    assert all("origin" not in row for row in manager.list())


async def test_finished_sub_agents_are_told_once_in_one_message_in_their_chat(chat):
    await chat.say("hello")
    queue = chat.orch.autonomy_queue
    now = time.time()
    delegate(queue, "sub-a", session=chat.sid, route=TELEGRAM, status="done", finished=now - 5)
    delegate(queue, "sub-b", session=chat.sid, route=TELEGRAM, status="failed", finished=now - 4)
    delegate(queue, "sub-c", session=chat.sid, route=TELEGRAM)
    delegate(queue, "sub-inline", session=chat.sid, route=TELEGRAM, background=False, status="done")
    chat.adapter.sent.clear()
    await bg.scan(chat.orch)
    assert chat.adapter.sent == []                 # a sibling still runs: wait for it
    queue.delegation_finish("d-sub-c", "done", {"output": "Synthetic private output"})
    await bg.scan(chat.orch)
    await bg.scan(chat.orch)
    assert len(chat.adapter.sent) == 1
    target, text = chat.adapter.sent[0]
    assert target == "42" and text.startswith("3 sub-agents have ended.")
    assert text.count(" finished: ") == 2 and text.count(" did not finish (failed") == 1
    assert text.count("> Synthetic private output") == 2 and "sub-inline" not in text
    assert (await chat.orch.memory.get_history(chat.sid))[-1]["content"] == text
    # H401: the message gives the results, so nobody receives them a second time.
    assert queue.delegation_claim("test") == []


async def test_the_notice_counts_only_what_nobody_collected_meanwhile(chat, monkeypatch):
    await chat.say("hello")
    queue = chat.orch.autonomy_queue
    for name, status in (("a", "failed"), ("b", "failed"), ("c", "done")):
        delegate(queue, f"sub-{name}", session=chat.sid, route=TELEGRAM, status=status)
    lease = queue.delegation_lease

    def collected_first(ids, token):
        queue._conn.execute("UPDATE subagent_delegations SET delivered_at=1 WHERE status='failed'")
        queue._conn.commit()
        return lease(ids, token)

    monkeypatch.setattr(queue, "delegation_lease", collected_first)
    chat.adapter.sent.clear()
    await bg.scan(chat.orch)
    assert [text.split(".")[0] for _, text in chat.adapter.sent] == ["1 sub-agent has ended"]


async def test_a_slow_sibling_does_not_hold_the_notice_forever(chat):
    await chat.say("hello")
    queue = chat.orch.autonomy_queue
    delegate(queue, "sub-a", session=chat.sid, route=TELEGRAM, status="done",
             finished=time.time() - bg.GATHER_SECONDS - 1)
    delegate(queue, "sub-b", session=chat.sid, route=TELEGRAM)
    chat.adapter.sent.clear()
    await bg.scan(chat.orch)
    assert len(chat.adapter.sent) == 1


async def test_a_collected_result_or_an_unknown_origin_makes_no_notice(chat):
    await chat.say("hello")
    queue = chat.orch.autonomy_queue
    delegate(queue, "sub-a", session=chat.sid, route=TELEGRAM, status="done")
    queue.delegation_claim("model:jarvis")
    delegate(queue, "sub-b", session=chat.sid, route=None, status="done")
    chat.adapter.sent.clear()
    await bg.scan(chat.orch)
    assert chat.adapter.sent == []


async def test_a_desktop_conversation_gets_its_sub_agent_notice_in_background_work(chat):
    await chat.say("hello")
    orch = chat.orch
    sid = "session_desktop"
    await orch.memory.new_session(sid)
    await orch.memory.add_turn(sid, "user", "hello", channel="web")
    delegate(orch.autonomy_queue, "sub-a", session=sid, route=WEB, status="done")
    chat.adapter.sent.clear()
    await bg.scan(orch)
    await bg.scan(orch)
    assert chat.adapter.sent == []
    row = next(item for item in chat.tasks() if item["session_id"] == sid)
    assert row["notice"]["count"] == 1 and row["notice"]["kind"] == "reply"
    assert "sub-a finished: " in (await orch.memory.get_history(sid))[-1]["content"]


async def test_two_conversations_are_each_told_the_count_of_their_own_sub_agents(chat):
    """page-completion-backlog-delivery: whose notice it is, and how many it names."""
    await chat.say("hello")
    orch, desktop = chat.orch, "session_desktop"
    await orch.memory.new_session(desktop)
    await orch.memory.add_turn(desktop, "user", "hello", channel="web")
    for n in range(5):
        session, route = (chat.sid, TELEGRAM) if n < 3 else (desktop, WEB)
        delegate(orch.autonomy_queue, f"sub-{n}", session=session, route=route, status="done")
    chat.adapter.sent.clear()
    await bg.scan(orch)
    await bg.scan(orch)
    assert [target for target, _ in chat.adapter.sent] == ["42"]
    for session, names in ((chat.sid, {"sub-0", "sub-1", "sub-2"}), (desktop, {"sub-3", "sub-4"})):
        (told,) = [turn["content"] for turn in await orch.memory.get_history(session) if "sub-agent" in turn["content"]]
        assert told.startswith(f"{len(names)} sub-agents have ended.")
        assert set(re.findall(r"^(sub-\d) finished: ", told, re.MULTILINE)) == names


# ── the front doors: a control answers beside the turn it asks about ──────────


@pytest.mark.parametrize("text, beside", [
    ("/bg", True), ("/bg status", True), ("/BG Cancel", True), ("/bg@nerva_bot stop", True),
    ("/agents", True), ("/agents stop bg-1", True),
    ("/bg cancel the old reservation and list what is left", False), ("/bg List the decisions", False),
    ("please /bg status", False),
])
def test_only_a_look_or_a_stop_goes_beside_the_running_turn(text, beside):
    assert (side_question_command_name(text) is not None) is beside


async def test_an_instruction_that_begins_with_cancel_is_started_not_cancelled(chat):
    assert "queued" in await chat.say("/bg cancel the old reservation and list what is left")
    assert chat.task()["status"] == "queued"


async def test_telegram_answers_a_control_while_the_chat_and_a_side_question_are_busy():
    from tests.test_btw_channel_adapters import _message, _telegram, _wait_for

    channel, _gateway, _orch = _telegram()
    blocked, ran, arrived = asyncio.Event(), [], {}

    async def run_turn(chat_id, uid, turn, **kwargs):
        ran.append(turn)
        arrived[turn] = MESSAGE_ARRIVED.get()
        if turn.startswith("/btw"):
            await blocked.wait()

    channel._run_turn = run_turn
    channel._lanes.submit(42, lambda: blocked.wait())
    try:
        await _message(channel, "/btw what did I ask first?")
        await _message(channel, "/bg List the decisions")
        await _message(channel, "/bg cancel")
        await _message(channel, "/bg Book the hall")
        await _message(channel, "/agents")
        await _wait_for(lambda: "/agents" in ran and "/bg cancel" in ran)
        assert "/bg List the decisions" not in ran and not blocked.is_set()
    finally:
        blocked.set()
        await channel._lanes.settle()
        await channel.client.aclose()
    assert ran[-2:] == ["/bg List the decisions", "/bg Book the hall"]
    # Each carries when it arrived, so the cancel drops the first and not the second.
    assert arrived["/bg List the decisions"] < arrived["/bg cancel"] < arrived["/bg Book the hall"]


def test_desktop_chat_answers_a_control_without_the_lease_an_interrupt_or_a_turn(monkeypatch):
    from starlette.testclient import TestClient

    from agents import web
    from agents.core import code_interruptions

    with TestClient(web.app) as client:
        flags, written, interrupts = [], [], []
        lease = web._turn_lease

        def spy(orchestrator, session_id=None, *, side_question=False):
            flags.append(side_question)
            return lease(orchestrator, session_id, side_question=side_question)

        async def add_turn(*args, **kwargs):
            written.append(args)

        monkeypatch.setattr(web, "_turn_lease", spy)
        monkeypatch.setattr(web.orch.memory, "add_turn", add_turn)
        monkeypatch.setattr(code_interruptions, "interrupt", lambda sid: interrupts.append(sid) or False)
        for text in ("/agents", "/bg status"):
            assert client.post("/chat", json={"message": text}).status_code == 200
        stream = client.post("/chat/stream", json={"message": "/agents"})
        assert stream.status_code == 200 and '"type": "end"' in stream.text
        assert flags == [True, True, True] and written == [] and interrupts == []
