"""H115 — what Nerva sends on its own goes to the home channel, to the chat that asked or to a
named chat, and each send says which work it came from.

The jobs, their receipts, the channel turn, the conversations on disk and the settings are the
real ones. Only the Telegram transport, the model and the brief's words are fake.
"""

from __future__ import annotations

import asyncio
import json
import time

import pytest

from agents.core import estop, session_background_store, settings_db
from agents.core.autonomy.jobs import JobRunner, JobStore
from agents.core.channels.delivery_ledger import note_send_failure
from agents.core.checkpoint import CheckpointManager
from agents.core.commands import Principal
from agents.core.orchestrator import _active_session, bind_turn_principal, reset_turn_principal
from tests.h062_fixture import OWNER_CHAT, hub, say, settled

FAMILY, HOME = -1009876, -555
NAMES = {"home": {"channel": "telegram", "chat_id": HOME, "thread_id": 3},
         "family": {"channel": "telegram", "chat_id": FAMILY, "thread_id": 7}}
AT_HOME = {"chat_id": HOME, "message_thread_id": 3}
IN_FAMILY = {"chat_id": FAMILY, "message_thread_id": 7}
IN_TOPIC = {"chat_id": OWNER_CHAT, "message_thread_id": 12}
DESK = "s_desk"
NO_TELEGRAM = {"autonomy.owner_chat_id": ""}


@pytest.fixture
def rig(tmp_path, monkeypatch):
    """``start(settings)`` → the hub, its Telegram and its jobs; again is a restart on the same disk."""
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "home"))
    opened = []

    def start(settings=None, *, quiet=lambda: False):
        while opened:
            opened.pop().close()
        orch, telegram, _clock = hub(tmp_path, monkeypatch, {"channels.directory": NAMES, **(settings or {})})
        saved = CheckpointManager(str(tmp_path / "chat.db"))
        saved.initialize()
        orch.checkpoints = saved
        orch.memory.set_checkpoint_manager(saved)
        store = JobStore(tmp_path / "jobs.db")
        opened.extend((saved, store))
        orch.jobs = JobRunner(store, orch=orch, scheduler=lambda: None, quiet=quiet)
        return orch, telegram, orch.jobs

    estop.disengage()
    yield start
    estop.disengage()
    while opened:
        opened.pop().close()


async def at_the_desk(orch, text, *, session=DESK, admin=True):
    """A turn of a saved conversation of the app, as ``/chat`` runs it."""
    if orch.checkpoints.session_row(session) is None:
        await orch.memory.new_session(session)
    speaker, selected = bind_turn_principal(Principal(channel="web", admin=admin)), _active_session.set(session)
    try:
        outcome = await orch._dispatch_command(text)
        reply = "noted" if outcome is None else outcome.reply
        await orch.memory.add_turn(session, "user", text, channel="web")
        await orch.memory.add_turn(session, "assistant", reply, channel="web")
        return reply
    finally:
        _active_session.reset(selected)
        reset_turn_principal(speaker)


async def said_in(orch, session=DESK):
    return await orch.memory.get_context(session, last_n=50)


def armed(jobs):
    [job] = jobs.store.list()
    return job


def deliver_to(jobs, *targets):
    return jobs.edit(armed(jobs).id, options={"deliver": list(targets)})


def receipts(jobs):
    return [jobs.text_delivery.public(row) for row in reversed(jobs.store.deliveries.list())]


def on_record(orch):
    """The ``channel.send`` rows of the audit log."""
    return [fields for event, fields in orch.action_audit.events if event == "channel.send"]


def unread(orch, session=DESK):
    return {row["session_id"]: row["notice"] for row in session_background_store.list_items(orch.checkpoints)["items"]
            }.get(session)


async def deleted(orch, tmp_path, session=DESK):
    """The conversation is deleted as ``DELETE /sessions/{id}`` deletes it."""
    from agents.core.session_archive import delete_session

    await delete_session(session, checkpoints=orch.checkpoints, memory=orch.memory, backup_root=tmp_path / "backups",
                         archive_root=tmp_path / "archive")


# ── one job, three places, and what each send came from ──────────────────────

async def test_one_job_reaches_home_the_chat_that_asked_and_a_named_chat_and_each_send_names_its_run(rig):
    orch, telegram, jobs = rig()
    await say(orch, "/remind every day at 9 | stand-up", topic=12)
    job = deliver_to(jobs, "telegram", "origin", "#family")
    telegram.sent.clear()
    run = await jobs.fire(job.id)
    assert run.status == "ok", run.error
    assert telegram.sent == [("stand-up", AT_HOME), ("stand-up", IN_TOPIC), ("stand-up", IN_FAMILY)]
    rows = receipts(jobs)
    assert [(row["job_id"], row["run_id"], row["requested"], row["status"]) for row in rows] == [
        (job.id, run.id, "telegram", "sent"), (job.id, run.id, "origin", "sent"), (job.id, run.id, "#family", "sent")]
    assert [{key: row[key] for key in ("job_id", "job", "run_id", "delivery_id", "requested", "resolved_from",
                                       "route", "channel", "delivered", "state", "source")} for row in on_record(orch)] == [
        {"job_id": job.id, "job": "stand-up", "run_id": run.id, "delivery_id": row["id"], "requested": row["requested"],
         "resolved_from": row["resolved_from"], "route": row["route"], "channel": "telegram", "delivered": True,
         "state": "sent", "source": f"job:{job.id}"} for row in rows]
    # The log names the place in words: no chat's number and none of the message.
    text = json.dumps(on_record(orch))
    assert not any(str(number) in text for number in (OWNER_CHAT, FAMILY, HOME))


async def test_a_send_that_failed_or_was_not_confirmed_is_on_record_as_that_and_so_is_its_retry(rig):
    orch, telegram, jobs = rig()
    await say(orch, "/remind every day at 9 | stand-up")
    job = deliver_to(jobs, "telegram", "#family")
    answers = {HOME: 429, FAMILY: 502}

    async def refuse(text, **where):
        note_send_failure(status=answers[where["chat_id"]])
        return False

    working, telegram.send = telegram.send, refuse
    await jobs.fire(job.id)
    assert [(row["requested"], row["delivered"], row["state"]) for row in on_record(orch)] == [
        ("telegram", False, "unsent"), ("#family", False, "unknown")]
    telegram.send = working
    waiting = receipts(jobs)[0]
    await jobs.text_delivery.review(waiting["id"], waiting["revision"], "retry")
    last = on_record(orch)[-1]
    assert (last["delivery_id"], last["requested"], last["state"]) == (waiting["id"], "telegram", "sent")


async def test_a_send_that_the_log_did_not_take_says_so_in_the_run(rig):
    orch, _telegram, jobs = rig()
    await say(orch, "/remind every day at 9 | stand-up")
    orch.action_audit.log = lambda _event, _fields=None: None
    run = await jobs.fire(armed(jobs).id)
    assert run.status == "ok" and "not in the audit log" in run.summary


async def test_a_name_that_moved_or_went_away_sends_nothing_elsewhere(rig):
    night = [True]
    orch, telegram, jobs = rig(quiet=lambda: night[0])
    await say(orch, "/remind every day at 9 | stand-up")
    job = deliver_to(jobs, "#family")
    telegram.sent.clear()
    await jobs.fire(job.id)
    orch._runtime_settings["channels.directory"] = {**NAMES, "family": {"channel": "telegram", "chat_id": -777}}
    night[0] = False
    assert await jobs.flush_held() == 0 and telegram.sent == []
    orch._runtime_settings["channels.directory"] = {"home": NAMES["home"]}
    run = await jobs.fire(job.id)
    assert telegram.sent == [] and run.status != "ok" and "#family" in (run.error or run.summary)


# ── the line that says which job sent it ─────────────────────────────────────

async def test_a_message_can_name_the_job_and_run_that_sent_it_and_does_not_as_shipped(rig):
    orch, telegram, jobs = rig()
    await say(orch, "/remind every day at 9 | stand-up")
    job = jobs.edit(armed(jobs).id, name="Team [x](http://example.com) *daily*")
    telegram.sent.clear()
    await jobs.fire(job.id)
    assert telegram.sent[-1][0] == "stand-up"
    orch._runtime_settings["jobs.name_in_messages"] = True
    run = await jobs.fire(job.id)
    # Nothing in the name can hide an address behind other words or change how the line looks.
    assert telegram.sent[-1][0] == f"stand-up\n\nScheduled: Team x http://example.com daily, run {run.id}"


# ── a chat in Nerva that asked ───────────────────────────────────────────────

async def test_a_reminder_set_in_the_app_without_telegram_comes_back_to_that_conversation(rig):
    orch, telegram, _jobs = rig({**NO_TELEGRAM, "channels.directory": {}})
    reply = await at_the_desk(orch, "/remind every day at 9 | stand-up")
    assert "Results go to the chat that asked, in Nerva" in reply
    assert {row["id"]: row["ready"] for row in _jobs.doctor()["delivery_routes"]} == {"origin": True, "all": False}
    await at_the_desk(orch, "another subject", session="s_newer")
    orch, telegram, jobs = rig({**NO_TELEGRAM, "channels.directory": {}})      # opens only the newest conversation
    assert DESK not in orch.memory.conversation.sessions
    run = await jobs.fire(armed(jobs).id)
    assert run.status == "ok", run.error
    history = await said_in(orch)
    assert history.rstrip().endswith("[assistant]: stand-up") and "/remind every day" in history
    assert "stand-up" not in await said_in(orch, "s_newer") and telegram.sent == []
    assert unread(orch)["kind"] == "reply"
    [row] = receipts(jobs)
    assert (row["requested"], row["resolved_from"], row["status"], row["route"]) == (
        "origin", "origin", "sent", "the chat that asked, in Nerva")
    assert [(entry["channel"], entry["state"]) for entry in on_record(orch)] == [("web", "sent")]
    assert DESK not in json.dumps([row, on_record(orch), armed(jobs).as_dict()])


async def test_with_telegram_a_reminder_set_in_the_app_still_goes_there_and_can_be_sent_back_to_the_chat(rig):
    orch, telegram, jobs = rig()
    reply = await at_the_desk(orch, "/remind every day at 9 | stand-up")
    assert "Results go to Telegram, home channel, topic 3." in reply and armed(jobs).options == {}
    await jobs.fire(armed(jobs).id)
    assert telegram.sent == [("stand-up", AT_HOME)] and not (await said_in(orch)).rstrip().endswith("stand-up")
    deliver_to(jobs, "origin", "telegram")
    telegram.sent.clear()
    await jobs.fire(armed(jobs).id)
    assert telegram.sent == [("stand-up", AT_HOME)] and (await said_in(orch)).rstrip().endswith("[assistant]: stand-up")
    assert [row["route"] for row in receipts(jobs)[-2:]] == ["Telegram, home channel, topic 3", "the chat that asked, in Nerva"]


@pytest.mark.parametrize("gone", ["deleted", "archived"])
async def test_a_conversation_that_is_gone_sends_the_result_home_once_and_says_why(rig, gone, tmp_path):
    orch, telegram, jobs = rig()
    await at_the_desk(orch, "/remind every day at 9 | stand-up")
    deliver_to(jobs, "origin")
    if gone == "deleted":
        await deleted(orch, tmp_path)
    else:
        assert orch.checkpoints.set_archived(DESK, True)
    run = await jobs.fire(armed(jobs).id)
    assert run.status == "ok" and telegram.sent == [("stand-up", AT_HOME)]
    [row] = receipts(jobs)
    assert row["resolved_from"] == "origin_fallback_home" and f"was {gone}" in row["route"]
    if gone == "deleted":
        assert orch.checkpoints.session_row(DESK) is None


async def test_a_message_held_overnight_goes_home_when_its_conversation_is_gone_by_the_morning(rig, tmp_path):
    night = [True]
    orch, telegram, jobs = rig(quiet=lambda: night[0])
    await at_the_desk(orch, "/remind every day at 9 | stand-up")
    deliver_to(jobs, "origin")
    await jobs.fire(armed(jobs).id)
    assert receipts(jobs)[0]["status"] == "held"
    await deleted(orch, tmp_path)
    night[0] = False
    assert await jobs.flush_held() == 1 and telegram.sent == [("stand-up", AT_HOME)]
    [row] = receipts(jobs)
    assert (row["resolved_from"], row["status"]) == ("origin_fallback_home", "sent") and "was deleted" in row["route"]


async def test_a_retry_goes_home_when_the_conversation_was_archived_after_the_first_try(rig):
    orch, telegram, jobs = rig()
    await at_the_desk(orch, "/remind every day at 9 | stand-up")
    deliver_to(jobs, "origin")
    orch._turn_lease_max_wait = 0.05
    firing = asyncio.create_task(jobs.fire(armed(jobs).id))      # outside the turn that is speaking
    async with orch.turn_lease(DESK):
        await firing
    assert orch.checkpoints.set_archived(DESK, True)
    [row] = receipts(jobs)
    assert row["status"] == "unsent" and row["can_retry"] is True
    done = await jobs.text_delivery.review(row["id"], row["revision"], "retry")
    assert done["status"] == "sent" and "was archived" in done["route"] and telegram.sent == [("stand-up", AT_HOME)]


async def test_a_conversation_deleted_while_the_message_waited_for_it_sends_it_home(rig, tmp_path):
    orch, telegram, jobs = rig()
    await at_the_desk(orch, "/remind every day at 9 | stand-up")
    deliver_to(jobs, "origin")
    held, release = asyncio.Event(), asyncio.Event()

    async def turn():
        async with orch.turn_lease(DESK):
            held.set()
            await release.wait()
            await deleted(orch, tmp_path)

    speaking = asyncio.create_task(turn())
    await held.wait()
    firing = asyncio.create_task(jobs.fire(armed(jobs).id))
    while not receipts(jobs) or receipts(jobs)[0]["attempts"] == 0:
        await asyncio.sleep(0.01)
    release.set()
    await speaking
    assert (await firing).status == "ok" and telegram.sent == [("stand-up", AT_HOME)]
    [row] = receipts(jobs)
    assert (row["resolved_from"], row["status"], row["attempts"]) == ("origin_fallback_home", "sent", 2)


async def test_a_message_waits_for_the_turn_that_is_running_and_is_not_lost_when_that_never_ends(rig):
    orch, _telegram, jobs = rig()
    await at_the_desk(orch, "/remind every day at 9 | stand-up")
    deliver_to(jobs, "origin")
    release, held = asyncio.Event(), asyncio.Event()

    async def turn():
        async with orch.turn_lease(DESK):
            held.set()
            await release.wait()
            await orch.memory.add_turn(DESK, "assistant", "the long answer", channel="web")

    speaking = asyncio.create_task(turn())
    await held.wait()
    orch._turn_lease_max_wait = 0.05
    run = await jobs.fire(armed(jobs).id)
    assert run.status != "ok" and "still answering" in (run.error or run.summary)
    [row] = receipts(jobs)
    assert row["status"] == "unsent" and row["can_retry"] is True
    orch._turn_lease_max_wait = 5
    retry = asyncio.create_task(jobs.text_delivery.review(row["id"], row["revision"], "retry"))
    await asyncio.sleep(0.05)
    release.set()
    await speaking
    assert (await retry)["status"] == "sent"
    history = await said_in(orch)
    assert history.index("the long answer") < history.rindex("stand-up")


async def test_a_job_that_was_removed_or_stopped_while_it_waited_says_nothing_in_the_chat(rig):
    orch, telegram, jobs = rig()
    await at_the_desk(orch, "/remind every day at 9 | stand-up")
    deliver_to(jobs, "origin")
    release, held = asyncio.Event(), asyncio.Event()

    async def turn():
        async with orch.turn_lease(DESK):
            held.set()
            await release.wait()

    speaking = asyncio.create_task(turn())
    await held.wait()
    firing = asyncio.create_task(jobs.fire(armed(jobs).id))
    while not receipts(jobs) or receipts(jobs)[0]["attempts"] == 0:
        await asyncio.sleep(0.01)
    estop.engage("test")
    release.set()
    await speaking
    await firing
    assert telegram.sent == [] and not (await said_in(orch)).rstrip().endswith("[assistant]: stand-up")
    assert receipts(jobs)[0]["status"] == "unsent"


async def test_a_brief_and_a_local_agents_answer_do_not_enter_a_chat_in_nerva(rig):
    orch, telegram, jobs = rig()
    await at_the_desk(orch, "/remind every day at 9 | stand-up")
    asked = armed(jobs)
    before = await said_in(orch)
    brief = jobs.create(name="brief", schedule_text="0 9 * * *", options={"deliver": ["origin"]},
                        action={"type": "brief", "kind": "evening"}, origin=asked.origin)
    [route] = jobs.text_delivery.routes(brief)[0]
    assert route.resolved_from == "origin_fallback_home" and "from outside" in route.label
    private = jobs.create(name="health", schedule_text="0 9 * * *", options={"deliver": ["origin"]},
                          action={"type": "ask", "prompt": "how did I sleep", "agent": "frigga"}, origin=asked.origin)
    run_id = jobs.store.record_run(private.id, started_at="2026-10-05T07:00:00+00:00", status="ok", summary="x",
                                   finished_at="2026-10-05T07:00:00+00:00").id
    # Its words are not sent to Telegram instead: the owner chose this computer.
    with pytest.raises(Exception, match="stays on this computer"):
        await jobs.text_delivery.batch(private, run_id, "four hours", ["origin"])
    assert telegram.sent == [] and await said_in(orch) == before
    assert any(row["job_id"] == private.id and row["code"] == "delivery_unavailable" and "stays on this computer" in
               row["reason"] for row in jobs.doctor()["problems"])


async def test_an_agents_answer_marks_the_conversation_as_one_that_read_outside_text(rig, monkeypatch):
    """What a model wrote on a schedule may rest on a page it read; the owner's own reminder does not."""
    from agents.core.orchestrator import Orchestrator

    orch, _telegram, jobs = rig()
    marked = []

    async def note(_self, session, reason=None):
        marked.append(session)

    orch.memory_proposals = object()
    monkeypatch.setattr(Orchestrator, "_note_turn_taint", note)
    await at_the_desk(orch, "/remind every day at 9 | stand-up")
    deliver_to(jobs, "origin")
    orch.memory.conversation.write_guard = lambda *args, **more: Orchestrator._history_write_guard(orch, *args, **more)
    await jobs.fire(armed(jobs).id)
    assert "[assistant]: stand-up" in await said_in(orch) and marked == []
    ask = jobs.create(name="news", schedule_text="0 9 * * *", options={"deliver": ["origin"]},
                      action={"type": "ask", "prompt": "news", "agent": "jarvis"}, origin=armed(jobs).origin)
    run_id = jobs.store.record_run(ask.id, started_at="2026-10-05T07:00:00+00:00", status="ok", summary="x",
                                   finished_at="2026-10-05T07:00:00+00:00").id
    await jobs.text_delivery.batch(ask, run_id, "the news of today", ["origin"])
    assert "the news of today" in await said_in(orch)
    assert marked == [DESK]


def test_a_guest_and_an_unsaved_conversation_are_no_place_to_answer(rig):
    from agents.core.autonomy.jobs_routes import origin_of

    orch, _telegram, _jobs = rig()
    selected = _active_session.set("s_unsaved")
    try:
        assert origin_of(Principal(channel="web", admin=False), orch) is None
        assert origin_of(Principal(channel="web", admin=True), orch) is None
        assert origin_of(Principal(channel="webhook", admin=True), orch) is None
    finally:
        _active_session.reset(selected)


# ── the brief and the evening retro ──────────────────────────────────────────

async def digest(orch, monkeypatch, text="Three things got done."):
    from agents.core import scheduler_service

    orch.autonomy_queue = object()
    monkeypatch.setattr(scheduler_service, "build_evening_retro", lambda _queue: text)
    outcome = await scheduler_service.SchedulerService(orch).run_daily_digest("evening")
    await settled(orch)
    return outcome


async def test_the_brief_goes_home_as_shipped_and_to_named_chats_when_the_owner_says_so(rig, monkeypatch):
    orch, telegram, _jobs = rig()
    assert await digest(orch, monkeypatch) is None
    assert telegram.sent == [("Three things got done.", AT_HOME)]
    settings_db.put_category("autonomy", {"brief_channels": ["telegram", "#family"]})
    orch.load_runtime_settings()
    telegram.sent.clear()
    assert await digest(orch, monkeypatch) is None
    assert [where for _text, where in telegram.sent] == [AT_HOME, IN_FAMILY]
    assert [(row["source"], row["requested"], row["delivered"]) for row in on_record(orch)] == [
        ("brief:evening", "telegram", True), ("brief:evening", "telegram", True), ("brief:evening", "#family", True)]


async def test_two_names_of_one_chat_get_one_brief_and_an_empty_list_sends_none(rig, monkeypatch):
    orch, telegram, _jobs = rig({"autonomy.brief_channels": ["#home", "telegram", "#family"]})
    assert await digest(orch, monkeypatch) is None
    assert [where for _text, where in telegram.sent] == [AT_HOME, IN_FAMILY]
    orch._runtime_settings["autonomy.brief_channels"] = []
    telegram.sent.clear()
    assert await digest(orch, monkeypatch) == {"_scheduler_status": "skipped"} and telegram.sent == []


async def test_a_brief_that_one_place_refuses_reaches_the_others_and_is_reported(rig, monkeypatch):
    orch, telegram, _jobs = rig({"autonomy.brief_channels": ["#gone", "#family"]})
    assert await digest(orch, monkeypatch) == {"_scheduler_status": "failed"}
    assert [where for _text, where in telegram.sent] == [IN_FAMILY]
    refused, sent = on_record(orch)
    assert (refused["requested"], refused["delivered"]) == ("#gone", False) and "#family" in refused["reason"]
    assert (sent["requested"], sent["delivered"]) == ("#family", True)


async def test_a_brief_that_the_send_rate_held_back_is_on_record(rig, monkeypatch):
    from agents.core.channels import send_rate_limit

    orch, telegram, _jobs = rig()
    monkeypatch.setattr(send_rate_limit, "allow_send", lambda _channel: False)
    assert await digest(orch, monkeypatch) == {"_scheduler_status": "failed"} and telegram.sent == []
    [row] = on_record(orch)
    assert (row["source"], row["delivered"]) == ("brief:evening", False) and "send rate" in row["reason"]


async def test_a_long_brief_is_sent_whole(rig, monkeypatch):
    orch, telegram, _jobs = rig()
    long = "\n".join(f"  - task {number}: " + "word " * 40 for number in range(40))
    assert await digest(orch, monkeypatch, long) is None
    assert telegram.sent[0][0].strip() == long.strip() and len(long) > 4_000


@pytest.mark.parametrize("value", [["not a name"], ["#a b"], "telegram", ["telegram"] * 2, [f"#n{i}" for i in range(9)],
                                   ["origin"], ["all"]])
def test_a_place_that_cannot_be_one_is_refused_when_it_is_saved(value):
    [problem] = settings_db.validate_category("autonomy", {"brief_channels": value})
    assert "brief_channels" in problem


# ── the running hub ──────────────────────────────────────────────────────────

def test_a_reminder_typed_in_a_new_chat_of_the_running_hub_comes_back_to_it(tmp_path, monkeypatch):
    """The first message of a conversation, through ``POST /chat``, as the app sends it."""
    from fastapi.testclient import TestClient

    import agents.web as web
    from agents.core import checkpoint

    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    monkeypatch.setattr(checkpoint, "CHECKPOINT_DIR", tmp_path / "checkpoints")
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("JARVIS_KEY_DIR", str(tmp_path / "keys"))
    monkeypatch.setenv("AUTONOMY_OWNER_CHAT_ID", "")
    monkeypatch.setattr(web, "ADMIN_TOKEN", "owner-token")
    with TestClient(web.app, headers={"X-Admin-Token": "owner-token"}) as client:
        web.orch.jobs._quiet = lambda: False       # the clock of the test's machine must not hold it
        reply = client.post("/chat", json={"message": "/remind every day at 9 | water the plants"})
        assert reply.status_code == 200, reply.text
        assert "Results go to the chat that asked, in Nerva" in reply.text
        [job] = [row for row in client.get("/api/jobs").json()["jobs"] if row["name"] == "water the plants"]
        assert client.post(f"/api/jobs/{job['id']}/run").status_code < 300
        until = time.monotonic() + 30
        while time.monotonic() < until:
            rows = client.get("/api/jobs/deliveries", params={"open_only": False}).json()["deliveries"]
            if rows and rows[0]["status"] == "sent":
                break
            time.sleep(0.05)
        assert [(row["job_id"], row["resolved_from"], row["status"]) for row in rows] == [(job["id"], "origin", "sent")]
        # The signed audit log of the hub itself has the send, with the job and the run it came from.
        # The hub may have sent an alert of its own meanwhile, about a full disk for example.
        [entry] = [row for row in web.orch.intent_log.list(limit=200)
                   if row["action"] == "channel.send" and row["cause"] == f"job:{job['id']}"]
        assert (entry["metadata"]["run_id"], entry["metadata"]["state"]) == (rows[0]["run_id"], "sent")
        view = client.get(f"/sessions/{web.orch.session_id}/view").json()
        assert "water the plants" in json.dumps(view) and view["turns"][-1]["content"] == "water the plants", view

