"""H455 — where a scheduled result lands is decided when the job runs, and written down.

``origin`` is the Telegram chat (and topic) the owner scheduled the job from, with the home
channel behind it; ``all`` is every channel that can receive at that moment. Each receipt
keeps what was asked for, why the place was chosen and which place it was.
"""

from __future__ import annotations

import json
import re
import sqlite3

import httpx
import pytest

from agents.core import settings_db
from agents.core.autonomy.jobs import JobRunner, JobStore
from agents.core.channels.delivery_ledger import note_send_failure
from tests.h062_fixture import OWNER_CHAT, OWNER_USER, Telegram, hub, say

GROUP = -1009876
HOME = {"home": {"channel": "telegram", "chat_id": -555, "thread_id": 3}}
TOPIC = {"chat_id": OWNER_CHAT, "message_thread_id": 12}


class Other:
    """A channel beside Telegram: it addresses itself."""

    def __init__(self, ready=True):
        self.ready, self.sent, self.ok = ready, [], True

    def delivery_state(self):
        return self.ready, None if self.ready else "The channel stopped."

    async def send(self, text, **_kwargs):
        self.sent.append(text)
        if not self.ok:
            note_send_failure(status=429)
        return self.ok


@pytest.fixture
def rig(tmp_path, monkeypatch):
    """``start(settings, quiet=)`` → the hub, its Telegram and its jobs; again is a restart."""
    stores = []

    def start(settings=None, *, quiet=lambda: False, telegram=None):
        orch, adapter, _clock = hub(tmp_path, monkeypatch, settings, telegram=telegram)
        store = JobStore(tmp_path / "jobs.db")
        stores.append(store)
        orch.jobs = JobRunner(store, orch=orch, scheduler=lambda: None, quiet=quiet)
        return orch, adapter, orch.jobs

    yield start
    for store in stores:
        store.close()


def directory(orch, entries):
    orch._runtime_settings["channels.directory"] = entries


def owners(*ids):
    """Who the owner is on Telegram, changed in Settings."""
    settings_db.put_category("autonomy", {"owner_user_ids": list(ids)})


def armed(jobs):
    [job] = jobs.store.list()
    return job


def remind(jobs, targets, **more):
    return jobs.create(name="water", schedule_text="0 9 * * *", action={"type": "remind", "message": "water"},
                       options={"deliver": targets}, **more)


def receipts(orch, monkeypatch, **query):
    """What GET /api/jobs/deliveries answers, oldest first."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    import agents.web as web
    from agents.core.routers import jobs as routes
    from agents.core.routers._deps import admin_guard

    monkeypatch.setattr(web, "orch", orch)
    app = FastAPI()
    app.include_router(routes.router)
    app.dependency_overrides[admin_guard] = lambda: None
    reply = TestClient(app).get("/api/jobs/deliveries", params={"open_only": False, **query})
    assert reply.status_code == 200, reply.text
    return list(reversed(reply.json()["deliveries"]))


# ── the chat that asked ──────────────────────────────────────────────────────

async def test_a_reminder_armed_from_telegram_lands_in_that_topic_and_records_why(rig, monkeypatch):
    orch, telegram, jobs = rig({"channels.directory": HOME})
    reply = await say(orch, "/remind every day at 9 | stand-up", topic=12)
    assert "Armed" in reply and "the chat that asked" in reply
    telegram.sent.clear()
    run = await jobs.fire(armed(jobs).id)
    assert run.status == "ok" and telegram.sent == [("stand-up", TOPIC)]
    [row] = receipts(orch, monkeypatch)
    assert (row["requested"], row["resolved_from"], row["status"]) == ("origin", "origin", "sent")
    assert row["route"] == "Telegram, the chat that asked, topic 12"
    assert row["route"] in run.summary
    # Neither the receipt nor the job shows whose chat it is.
    shown = json.dumps([row, armed(jobs).as_dict()])
    # As a number of its own: a time or an id may hold the same three figures.
    assert not re.search(rf"(?<![\w.:-]){OWNER_CHAT}(?![\w.:-])", shown) and f'"{OWNER_USER}"' not in shown


@pytest.mark.parametrize("line", ['/blueprint reminder time=09:00 message="drink water"', None])
async def test_a_ready_made_job_keeps_its_usual_destination_and_the_chat_it_came_from(rig, line):
    """The form in the app makes the same job, so the usual channel stays; ``origin`` can be chosen after."""
    orch, telegram, jobs = rig({"channels.directory": HOME})
    key = jobs.suggestions()[0]["key"]
    reply = await say(orch, line or f"/suggestions accept {key}", topic=12)
    assert line is None or "home channel, topic 3" in reply
    assert armed(jobs).options == {}
    jobs.edit(armed(jobs).id, action={"type": "remind", "message": "drink water"}, options={"deliver": ["origin"]})
    telegram.sent.clear()
    await jobs.fire(armed(jobs).id)
    assert telegram.sent == [("drink water", TOPIC)]


async def test_an_origin_that_is_no_longer_the_owners_falls_back_to_the_home_channel(rig, monkeypatch):
    orch, telegram, jobs = rig({"channels.directory": HOME})
    await say(orch, "/remind every day at 9 | stand-up", topic=12)
    telegram.sent.clear()
    owners(77)
    run = await jobs.fire(armed(jobs).id)
    assert run.status == "ok" and telegram.sent == [("stand-up", {"chat_id": -555, "message_thread_id": 3})]
    [row] = receipts(orch, monkeypatch)
    assert (row["requested"], row["resolved_from"]) == ("origin", "origin_fallback_home")
    assert "home channel, topic 3" in row["route"] and "no longer confirmed as yours" in row["route"]
    assert row["route"] in run.summary


async def test_a_group_gets_the_result_only_while_it_is_one_of_the_owners_named_channels(rig, monkeypatch):
    """Everyone in a group reads what arrives there: the owner declares it, a command does not."""
    orch, telegram, jobs = rig()
    reply = await say(orch, "/remind every day at 9 | stand-up", chat=GROUP, topic=7, chat_type="supergroup")
    assert "owner chat" in reply and "/channels name" in reply
    telegram.sent.clear()
    job = armed(jobs)
    await jobs.fire(job.id)
    directory(orch, {"dev": {"channel": "telegram", "chat_id": GROUP}})
    await jobs.fire(job.id)
    assert [where for _text, where in telegram.sent] == [
        {"chat_id": OWNER_CHAT}, {"chat_id": GROUP, "message_thread_id": 7}]
    assert [row["resolved_from"] for row in receipts(orch, monkeypatch)] == ["origin_fallback_home", "origin"]


async def test_a_job_made_outside_telegram_has_no_origin_and_says_the_home_channel_was_used(rig, monkeypatch):
    orch, telegram, jobs = rig()
    remind(jobs, ["origin"])
    await jobs.fire(armed(jobs).id)
    assert telegram.sent == [("water", {"chat_id": OWNER_CHAT})]
    [row] = receipts(orch, monkeypatch)
    assert row["resolved_from"] == "origin_fallback_home" and "not created from a Telegram chat" in row["route"]


async def test_a_guest_cannot_arm_a_job_and_a_request_body_cannot_name_an_origin(rig):
    from pydantic import ValidationError

    from agents.core.routers.jobs import JobCreateBody

    orch, _telegram, jobs = rig()
    await say(orch, "/remind every day at 9 | hello", sender=666, chat=666)
    assert jobs.store.list() == []
    with pytest.raises(ValidationError):
        JobCreateBody(name="x", schedule_text="0 9 * * *", action={}, origin={"chat": "1"})
    with pytest.raises(ValueError, match="unsupported job options"):
        jobs.create(name="x", schedule_text="0 9 * * *", action={"type": "remind", "message": "m"},
                    options={"origin": {"chat": "1"}})


async def test_the_origin_survives_a_restart_and_an_edit(rig):
    orch, _telegram, jobs = rig()
    await say(orch, "/remind every day at 9 | stand-up", topic=12)
    orch, telegram, jobs = rig()
    jobs.edit(armed(jobs).id, name="renamed")
    await jobs.fire(armed(jobs).id)
    assert telegram.sent == [("stand-up", TOPIC)]


@pytest.mark.parametrize("description", ["Bad Request: message thread not found", "Bad Request: TOPIC_CLOSED",
                                         "Bad Request: chat not found"])
async def test_a_topic_telegram_no_longer_has_sends_the_result_home_once(rig, monkeypatch, description):
    """The place is judged by Telegram's own refusal: nothing arrived, so the home gets it."""
    from agents.core.channels.telegram import TelegramChannel

    posts = []

    def answer(request):
        body = json.loads(request.content)
        posts.append(body)
        if body["chat_id"] == OWNER_CHAT:
            return httpx.Response(400, json={"ok": False, "description": description})
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 5}})

    real = TelegramChannel("1:fixture")
    await real.client.aclose()
    real.client = httpx.AsyncClient(transport=httpx.MockTransport(answer))
    orch, _telegram, jobs = rig({"channels.directory": HOME})
    await say(orch, "/remind every day at 9 | stand-up", topic=12)
    orch.channels["telegram"] = real
    run = await jobs.fire(armed(jobs).id)
    assert run.status == "ok", run.error
    assert posts[-1]["chat_id"] == -555 and sum(post["chat_id"] == -555 for post in posts) == 1
    [row] = receipts(orch, monkeypatch)
    assert (row["status"], row["resolved_from"], row["attempts"]) == ("sent", "origin_fallback_home", 2)
    assert "Telegram refused the chat that asked" in row["route"]
    await real.client.aclose()


async def test_a_home_that_gets_the_result_anyway_does_not_get_it_twice(rig, monkeypatch):
    orch, telegram, jobs = rig({"channels.directory": HOME})
    await say(orch, "/remind every day at 9 | stand-up", topic=12)
    jobs.edit(armed(jobs).id, options={"deliver": ["origin", "telegram"]})
    arrived = []

    async def gone(text, **kwargs):
        if kwargs["chat_id"] == OWNER_CHAT:
            note_send_failure(status=403)
            return False
        arrived.append(text)
        return True

    monkeypatch.setattr(telegram, "send", gone)
    run = await jobs.fire(armed(jobs).id)
    assert arrived == ["stand-up"] and "telegram refused the message" in run.summary
    assert [(row["resolved_from"], row["status"]) for row in receipts(orch, monkeypatch)] == [
        ("origin", "unsent"), ("explicit", "sent")]


async def test_an_unconfirmed_send_to_the_origin_is_never_repeated_at_home(rig, monkeypatch):
    orch, telegram, jobs = rig({"channels.directory": HOME})
    await say(orch, "/remind every day at 9 | stand-up", topic=12)
    telegram.sent.clear()

    async def lost(text, **kwargs):
        telegram.sent.append((text, kwargs))
        note_send_failure(status=502)
        return False

    telegram.send = lost
    await jobs.fire(armed(jobs).id)
    assert telegram.sent == [("stand-up", TOPIC)]
    [row] = receipts(orch, monkeypatch)
    assert (row["status"], row["resolved_from"]) == ("unknown", "origin")


# ── every connected channel ──────────────────────────────────────────────────

async def test_all_reaches_a_channel_connected_after_the_job_was_made(rig, monkeypatch):
    orch, telegram, jobs = rig()
    remind(jobs, ["all"])
    orch.channels["web"], orch.channels["voice"] = Other(), Other(ready=False)
    run = await jobs.fire(armed(jobs).id)
    assert run.status == "ok" and orch.channels["web"].sent == ["water"] and len(telegram.sent) == 1
    assert orch.channels["voice"].sent == [] and "not ready: voice" in run.summary
    rows = receipts(orch, monkeypatch)
    assert {(r["target"], r["requested"], r["resolved_from"], r["route"]) for r in rows} == {
        ("telegram", "all", "all", "Telegram, owner chat"), ("web", "all", "all", "Web")}


async def test_all_leaves_out_a_browser_channel_with_no_window_open(rig):
    from agents.core.channels.web import WebChannel

    orch, telegram, jobs = rig()
    browser = orch.channels["web"] = WebChannel()
    job = remind(jobs, ["all"])
    first = await jobs.fire(job.id)
    window = browser.connect()
    second = await jobs.fire(job.id)
    assert (first.status, second.status, len(telegram.sent)) == ("ok", "ok", 2)
    assert "not ready: web" in first.summary and browser.clients[window].queue.qsize() == 1


async def test_one_failure_under_all_leaves_one_receipt_to_retry(rig, monkeypatch):
    orch, telegram, jobs = rig()
    web = orch.channels["web"] = Other()
    web.ok = False
    remind(jobs, ["all"])
    await jobs.fire(armed(jobs).id)
    rows = {row["target"]: row for row in receipts(orch, monkeypatch)}
    assert (rows["telegram"]["status"], rows["web"]["status"]) == ("sent", "unsent")
    assert rows["web"]["can_retry"] and not rows["telegram"]["can_retry"]
    web.ok = True
    await jobs.text_delivery.review(rows["web"]["id"], rows["web"]["revision"], "retry")
    assert web.sent == ["water", "water"] and len(telegram.sent) == 1


async def test_all_with_nothing_connected_blocks_the_run_and_names_telegram(rig, monkeypatch):
    orch, _telegram, jobs = rig()
    orch.channels.pop("telegram")
    run = await jobs.fire(remind(jobs, ["all"]).id)
    assert run.status != "ok" and "'telegram' is not connected" in run.summary
    assert receipts(orch, monkeypatch) == []


def test_a_strictly_local_agents_answer_is_not_broadcast(rig):
    _orch, _telegram, jobs = rig()
    ask = {"type": "ask", "prompt": "p", "agent": "howard"}
    with pytest.raises(ValueError, match="strictly local"):
        jobs.store.create(name="x", schedule_text="0 9 * * *", action=ask, options={"deliver": ["all"]})
    job = jobs.store.create(name="x", schedule_text="0 9 * * *", action=ask, options={"deliver": ["telegram"]})
    with pytest.raises(ValueError, match="strictly local"):
        jobs.store.edit(job.id, options={"deliver": ["telegram", "all"]})


# ── one place, one message; the recorded route holds ─────────────────────────

async def test_two_choices_that_mean_the_same_chat_send_one_message(rig, monkeypatch):
    orch, telegram, jobs = rig()
    remind(jobs, ["origin", "telegram", "all"])
    await jobs.fire(armed(jobs).id)
    assert len(telegram.sent) == 1
    [row] = receipts(orch, monkeypatch)
    assert row["requested"] == "origin, telegram, all" and row["resolved_from"] == "origin_fallback_home"


async def test_the_topic_that_asked_and_the_home_channel_are_two_places(rig, monkeypatch):
    orch, telegram, jobs = rig()
    await say(orch, "/remind every day at 9 | stand-up", topic=12)
    jobs.edit(armed(jobs).id, options={"deliver": ["origin", "telegram"]})
    telegram.sent.clear()
    await jobs.fire(armed(jobs).id)
    assert [where for _text, where in telegram.sent] == [TOPIC, {"chat_id": OWNER_CHAT}]
    assert [row["resolved_from"] for row in receipts(orch, monkeypatch)] == ["origin", "explicit"]


async def test_a_retry_goes_to_the_recorded_route_or_nowhere(rig, monkeypatch):
    orch, telegram, jobs = rig({"channels.directory": HOME})
    await say(orch, "/remind every day at 9 | stand-up", topic=12)

    async def busy(_text, **_kwargs):
        note_send_failure(status=429)
        return False

    monkeypatch.setattr(telegram, "send", busy)
    await jobs.fire(armed(jobs).id)
    [row] = receipts(orch, monkeypatch)
    assert (row["status"], row["resolved_from"], row["can_retry"]) == ("unsent", "origin", True)
    owners(77)     # the chat is no longer the owner's
    [row] = receipts(orch, monkeypatch)
    assert row["can_retry"] is False
    with pytest.raises(ValueError, match="changed"):
        await jobs.text_delivery.review(row["id"], row["revision"], "retry")


async def test_a_message_held_through_quiet_hours_keeps_the_route_it_was_given(rig, monkeypatch):
    night = {"on": True}
    orch, telegram, jobs = rig({"channels.directory": HOME, "autonomy.owner_user_ids": [77]},
                               quiet=lambda: night["on"])
    remind(jobs, ["origin"], origin={"channel": "telegram", "chat": str(OWNER_CHAT), "sender": str(OWNER_USER),
                                     "scope": "dm", "thread": "12"})
    await jobs.fire(armed(jobs).id)
    [held] = receipts(orch, monkeypatch)
    assert (held["status"], held["resolved_from"]) == ("held", "origin_fallback_home") and telegram.sent == []
    owners(OWNER_USER)    # the origin is back before the night ends
    night["on"] = False
    assert await jobs.flush_held() == 1
    assert telegram.sent == [("water", {"chat_id": -555, "message_thread_id": 3})]
    [sent] = receipts(orch, monkeypatch)
    assert (sent["status"], sent["route"]) == ("sent", held["route"])


async def test_a_held_message_whose_topic_is_gone_by_morning_goes_home_once_and_says_so(rig, monkeypatch):
    night = {"on": True}
    orch, telegram, jobs = rig({"channels.directory": HOME}, quiet=lambda: night["on"])
    await say(orch, "/remind every day at 9 | stand-up", topic=12)
    await jobs.fire(armed(jobs).id)
    arrived = []

    async def gone(text, **kwargs):
        if kwargs["chat_id"] == OWNER_CHAT:
            note_send_failure(status=400, description="Bad Request: message thread not found")
            return False
        arrived.append((text, kwargs))
        return True

    monkeypatch.setattr(telegram, "send", gone)
    night["on"] = False
    assert await jobs.flush_held() == 1
    assert arrived == [("stand-up", {"chat_id": -555, "message_thread_id": 3})]
    [row] = receipts(orch, monkeypatch)
    assert (row["status"], row["resolved_from"]) == ("sent", "origin_fallback_home")


async def test_a_refused_origin_with_no_usable_home_fails_in_words_for_the_owner(rig, monkeypatch):
    orch, telegram, jobs = rig()
    await say(orch, "/remind every day at 9 | stand-up", topic=12)
    directory(orch, {"home": {"channel": "telegram", "chat_id": 0}})

    async def gone(_text, **_kwargs):
        note_send_failure(status=403)
        return False

    monkeypatch.setattr(telegram, "send", gone)
    run = await jobs.fire(armed(jobs).id)
    assert run.status == "failed" and "telegram refused the message" in run.error
    assert "_OriginGone" not in run.error + run.summary
    [row] = receipts(orch, monkeypatch)
    assert (row["status"], row["resolved_from"], row["can_retry"]) == ("unsent", "origin", True)


async def test_default_and_named_destinations_record_their_route_too(rig, monkeypatch):
    orch, _telegram, jobs = rig({"channels.directory": {"dev": {"channel": "telegram", "chat_id": GROUP,
                                                                "thread_id": 7}}})
    plain = jobs.create(name="a", schedule_text="0 9 * * *", action={"type": "remind", "message": "a"})
    named = remind(jobs, ["#dev"])
    await jobs.fire(plain.id)
    directory(orch, {**HOME, "dev": {"channel": "telegram", "chat_id": GROUP, "thread_id": 7}})
    await jobs.fire(plain.id)
    await jobs.fire(named.id)
    assert [(r["requested"], r["resolved_from"], r["route"]) for r in receipts(orch, monkeypatch)] == [
        ("telegram", "default", "Telegram, owner chat"), ("telegram", "default", "Telegram, home channel, topic 3"),
        ("#dev", "explicit", "Telegram, #dev, topic 7")]


async def test_receipts_from_before_the_upgrade_stay_usable_and_say_the_route_is_unknown(rig, monkeypatch, tmp_path):
    orch, telegram, jobs = rig()

    async def busy(_text, **_kwargs):
        note_send_failure(status=429)
        return False

    kept, telegram.send = telegram.send, busy
    remind(jobs, ["telegram"])
    await jobs.fire(armed(jobs).id)
    jobs.store.close()
    with sqlite3.connect(tmp_path / "jobs.db") as old:       # the tables an earlier version wrote
        for column in ("requested", "resolved_from", "route"):
            old.execute(f"ALTER TABLE job_deliveries DROP COLUMN {column}")
        old.execute("ALTER TABLE jobs DROP COLUMN origin")
    old.close()
    telegram.send = kept
    orch, telegram, jobs = rig()
    [row] = receipts(orch, monkeypatch)
    assert (row["requested"], row["resolved_from"], row["route"]) == (None, "unknown", None)
    assert row["can_retry"] is True
    assert (await jobs.text_delivery.review(row["id"], row["revision"], "retry"))["status"] == "sent"


async def test_a_scripts_output_takes_the_same_routes(rig, monkeypatch):
    """Script output reaches ``batch`` with the options saved when the run was reserved."""
    orch, telegram, jobs = rig()
    await say(orch, "/remind every day at 9 | stand-up", topic=12)
    job = armed(jobs)
    run = jobs.store.record_run(job.id, started_at="2026-10-05T07:00:00+00:00",
                                finished_at="2026-10-05T07:00:00+00:00", status="ok", summary="x")
    telegram.sent.clear()
    await jobs.text_delivery.batch(job, run.id, "script output", ["origin"], script=True)
    assert telegram.sent == [("script output", TOPIC)]
    assert receipts(orch, monkeypatch)[0]["resolved_from"] == "origin"


# ── choosing it ──────────────────────────────────────────────────────────────

def test_the_doctor_offers_the_two_choices_and_cli_names_the_route(rig):
    import io

    from agents.cli.nerva import Context, main

    orch, telegram, jobs = rig()
    routes = {row["id"]: row for row in jobs.doctor()["delivery_routes"]}
    assert set(routes) == {"origin", "all"} and all(row["ready"] for row in routes.values())
    orch.channels.pop("telegram")
    assert not any(row["ready"] for row in jobs.doctor()["delivery_routes"])

    class Hub:
        def get(self, path):
            if path == "/api/jobs/doctor":
                return jobs.doctor()
            return {"deliveries": [{"id": 4, "job_id": "j", "run_id": 2, "target": "origin", "status": "sent",
                                    "requested": "origin", "resolved_from": "origin", "attempts": 1, "revision": "r",
                                    "route": "Telegram, the chat that asked, topic 12"}]}

        def post(self, _path, body=None):
            self.body = body
            return {"job": {"id": "j", "name": "n"}, "confirmation": "ok"}

    client, out, err = Hub(), io.StringIO(), io.StringIO()
    context = Context(environ={}, out=out, err=err, client_factory=lambda _env: client)
    orch.channels["telegram"] = telegram
    assert main(["jobs", "create", "--blueprint", "reminder", "--param", "message=x", "--deliver", "origin,all"],
                context=context) == 0
    assert client.body["options"]["deliver"] == ["origin", "all"] and err.getvalue() == ""
    assert main(["jobs", "deliveries", "list"], context=context) == 0
    assert "topic 12" in out.getvalue()
