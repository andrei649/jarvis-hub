"""H458: one blueprint catalog behind the form, the chat line, the link, the terminal and
the docs, and suggestions the owner accepts once.

The routes are driven through the mounted app and the chat commands through the channel
handler. No hub is booted and nothing reaches a model.
"""

from __future__ import annotations

import io
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qsl
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from agents import web
from agents.cli.nerva import Context, HubError, main
from agents.core.autonomy import jobs_suggestions
from agents.core.autonomy.jobs import JobRunner, JobStore, blueprint_catalog, instantiate_blueprint
from scripts import gen_blueprint_docs
from tests.test_slash_commands import _bare_orchestrator

ADMIN = {"x-admin-token": "secret"}
CATALOG = {item["id"]: item for item in blueprint_catalog()}
#: What an owner types where the catalog has no default. Quotes, equals, ampersand, plus,
#: percent, backslash, braces, a dash a phone may have made and a line break must survive.
TYPED = 'a "b" c=d & e+f 100% \\n {x} —global\nsecond line'


class _Scheduler:
    running = True

    def __init__(self):
        self.jobs = {}

    def add_job(self, func, trigger, **kwargs):
        self.jobs[kwargs["id"]] = kwargs

    def remove_job(self, job_id):
        self.jobs.pop(job_id, None)

    def get_jobs(self):
        return [SimpleNamespace(id=job_id) for job_id in self.jobs]


class _Telegram:
    allowed_users = [42]

    async def send(self, text, chat_id=None, **kwargs):
        return True


def _runner(path, orch, zone="Europe/Bucharest"):
    scheduler = _Scheduler()
    runner = JobRunner(JobStore(path), orch=orch, scheduler=lambda: scheduler, quiet=lambda: False)
    runner._pinned_timezone = ZoneInfo(zone)
    runner.test_scheduler = scheduler
    return runner


@pytest.fixture
def hub(tmp_path, monkeypatch):
    monkeypatch.setattr(web, "ADMIN_TOKEN", "secret")
    orch, _seen = _bare_orchestrator()
    orch.channels = {"telegram": _Telegram()}
    orch.agents = {"jarvis": object(), "friday": object()}
    orch.get_setting = lambda key, default=None: orch._runtime_settings.get(key, default)
    orch.jobs = _runner(tmp_path / "jobs.db", orch)
    monkeypatch.setattr(web, "orch", orch)
    yield SimpleNamespace(client=TestClient(web.app), orch=orch, path=tmp_path / "jobs.db")
    orch.jobs.store.close()


async def _say(orch, text, sender="42"):
    return await orch.channel_handler(text, channel="telegram", chat_id=1, sender=sender)


def _shape(job):
    return job.name, job.schedule_text, job.cron, job.action, job.blueprint, job.options


def _suggested(hub):
    reply = hub.client.get("/api/jobs/suggestions", headers=ADMIN)
    assert reply.status_code == 200, reply.text
    return {row["key"]: row for row in reply.json()["suggestions"]}


def _decide(hub, key, decision, **extra):
    return hub.client.post(f"/api/jobs/suggestions/{key}", json={"decision": decision, **extra}, headers=ADMIN)


# ── one schema, every entry point ────────────────────────────────────────────


def _filled(entry):
    """The values of the entry's own link, with every blank filled in as an owner would."""
    path, _, fragment = entry["link"].partition("#")
    assert path == "/v2/jobs"
    pairs = parse_qsl(fragment, keep_blank_values=True, strict_parsing=True)
    values = dict(pairs)
    assert len(values) == len(pairs) and values.pop("blueprint") == entry["id"]
    return {key: value or TYPED for key, value in values.items()}


@pytest.mark.asyncio
@pytest.mark.parametrize("blueprint", sorted(CATALOG))
async def test_every_entry_point_renders_and_accepts_the_same_schema(hub, blueprint):
    entry = next(row for row in hub.client.get("/api/jobs/blueprints", headers=ADMIN).json()["blueprints"]
                 if row["id"] == blueprint)
    params = _filled(entry)
    keys = {field["key"] for field in entry["fields"]}
    assert set(params) <= keys and keys - set(params) <= {"schedule_text"}

    # the form and the link
    posted = hub.client.post("/api/jobs", json={"blueprint": blueprint, "params": params}, headers=ADMIN)
    assert posted.status_code == 201, posted.text
    # the chat line, sent by the owner's Telegram account; a blank is filled in between its quotes
    escaped = TYPED.replace("\\", "\\\\").replace('"', '\\"')
    line = entry["slash"].replace('=""', f'="{escaped}"')
    assert line.startswith(f"/blueprint {blueprint} ")
    reply = await _say(hub.orch, line)
    assert reply.startswith("Scheduled "), reply
    # the terminal
    code, out = _terminal(hub, "create", "--blueprint", blueprint,
                          *[arg for key, value in params.items() for arg in ("--param", f"{key}={value}")])
    assert code == 0, out

    jobs = hub.orch.jobs.store.list()
    assert len(jobs) == 3
    assert _shape(jobs[0]) == _shape(jobs[1]) == _shape(jobs[2])
    if TYPED in params.values():
        assert TYPED in "".join(str(value) for value in jobs[0].action.values())
    # untouched, the pre-filled values are the defaults the one-line catalog promises
    if not any(value == TYPED for value in params.values()):
        name, schedule, action = instantiate_blueprint(blueprint)
        assert (jobs[0].name, jobs[0].schedule_text, jobs[0].action) == (name, schedule, action)
        assert schedule == entry["schedule_text"]


def _terminal(hub, *argv):
    out = io.StringIO()
    code = main(["jobs", *argv],
                context=Context(environ={}, out=out, err=out, client_factory=lambda env: _Rest(hub.client)))
    return code, out.getvalue()


class _Rest:
    """The CLI's client, answered by the mounted app instead of a socket."""

    base_url = "http://127.0.0.1:8080"

    def __init__(self, client):
        self.client = client

    def request(self, method, path, body=None):
        reply = self.client.request(method, path, json=body, headers=ADMIN)
        if reply.status_code >= 400:
            raise HubError(reply.status_code, str(reply.json()))
        return reply.json()

    def get(self, path):
        return self.request("GET", path)

    def post(self, path, body=None):
        return self.request("POST", path, body or {})


def test_the_catalog_uses_every_typed_slot_and_offers_time_and_days_wherever_a_clock_time_is_the_default():
    kinds = {field["type"] for item in CATALOG.values() for field in item["fields"]}
    assert kinds == {"text", "number", "time", "weekdays", "enum"}
    without = {item["id"] for item in CATALOG.values() if "time" not in item["params"]}
    assert without == {"inbox_watch", "subscription_review"}   # every two hours, and monthly
    for item in CATALOG.values():
        assert item["params"] == [field["key"] for field in item["fields"]]
        assert "blueprint" not in item["params"]               # the link's own key
        assert ("time" in item["params"]) == ("days" in item["params"])


@pytest.mark.parametrize("params,schedule", [
    ({}, "every friday at 17:00"),
    ({"time": "9:05"}, "every friday at 9:05"),
    ({"days": "Sun, wednesday mon"}, "every monday, wednesday, sunday at 17:00"),
    ({"days": ["mon", "tue", "wed", "thu", "fri"], "time": "07:00"}, "every weekday at 7:00"),
    ({"days": "daily"}, "every day at 17:00"),
    ({"days": "weekends"}, "every saturday, sunday at 17:00"),
    ({"schedule_text": "every 2 hours"}, "every 2 hours"),
])
def test_time_and_days_make_the_schedule(hub, params, schedule):
    reply = hub.client.post("/api/jobs", json={"blueprint": "weekly_review", "params": params}, headers=ADMIN)
    assert reply.status_code == 201, reply.text
    assert reply.json()["job"]["schedule_text"] == schedule


@pytest.mark.parametrize("blueprint,params,why", [
    ("weekly_review", {"time": "5pm"}, "24-hour"),
    ("weekly_review", {"time": "24:00"}, "24-hour"),
    ("weekly_review", {"time": ""}, "24-hour"),
    ("weekly_review", {"time": 9}, "24-hour"),
    ("weekly_review", {"time": "٠٩:٠٠"}, "24-hour"),
    ("weekly_review", {"days": ""}, "at least one day"),
    ("weekly_review", {"days": []}, "at least one day"),
    ("weekly_review", {"days": "fri,someday"}, "someday"),
    ("weekly_review", {"days": [5]}, "days"),
    ("weekly_review", {"days": {"fri": True}}, "days"),
    ("weekly_review", {"time": "09:00", "schedule_text": "every 2 hours"}, "not both"),
    ("learning_review", {"subject": "Go", "level": "wizard"}, "beginner, intermediate or advanced"),
    ("learning_review", {"subject": "Go", "level": ["beginner"]}, "beginner, intermediate or advanced"),
    ("inbox_watch", {"time": "09:00"}, "not time"),
    ("price_watch", {"product": "desk", "threshold": "nan"}, "number"),
    ("price_watch", {"product": "desk", "threshold": True}, "number"),
    ("reminder", {"message": "x" * 501}, "500"),
])
@pytest.mark.asyncio
async def test_a_bad_value_is_refused_with_the_same_reason_in_every_entry_point(hub, blueprint, params, why):
    refused = hub.client.post("/api/jobs", json={"blueprint": blueprint, "params": params}, headers=ADMIN)
    assert refused.status_code == 422 and why in refused.json()["error"], refused.text
    if all(isinstance(value, str) for value in params.values()):
        line = " ".join(f'{key}="{value}"' for key, value in params.items())
        assert refused.json()["error"] in await _say(hub.orch, f"/blueprint {blueprint} {line}")
    assert hub.orch.jobs.store.list() == []


def _line(blueprint, params):
    quoted = {key: value.replace("\\", "\\\\").replace('"', '\\"') for key, value in params.items()}
    return " ".join([f"/blueprint {blueprint}", *(f'{key}="{value}"' for key, value in quoted.items())])


@pytest.mark.asyncio
@pytest.mark.parametrize("blueprint", sorted(gen_blueprint_docs.WRITTEN))
async def test_what_the_form_shows_for_a_written_value_is_the_job_every_entry_point_makes(hub, blueprint):
    """The form's half is frontend/src/panels/job-blueprints.test.tsx: for these same rows it shows
    and sends ``values``, or refuses the link with ``error``."""
    store = hub.orch.jobs.store
    for row in [row for row in gen_blueprint_docs.written_values() if row["blueprint"] == blueprint]:
        params = row["params"]
        posted = hub.client.post("/api/jobs", json={"blueprint": blueprint, "params": params}, headers=ADMIN)
        said = await _say(hub.orch, _line(blueprint, params))
        if "error" in row:
            assert (posted.status_code, posted.json()["error"]) == (422, row["error"]), params
            assert said.startswith(f"Nothing was scheduled: {row['error']}."), said
            assert store.list() == [], params
            continue
        shown = hub.client.post("/api/jobs", json={"blueprint": blueprint, "params": row["values"]}, headers=ADMIN)
        assert (posted.status_code, shown.status_code) == (201, 201), params
        written, chat, form = store.list()
        assert _shape(written) == _shape(chat) == _shape(form), params
        for job in (written, chat, form):
            store.delete(job.id)


@pytest.mark.asyncio
@pytest.mark.parametrize("blueprint,given,blank", [
    ("reminder", {}, "message"), ("habit_reminder", {}, "habit"), ("weekly_review", {}, "focus"),
    ("ask_agent", {"prompt": "hi"}, "agent"), ("weekly_review", {}, "schedule_text"),
    ("weekly_review", {}, "time"), ("weekly_review", {}, "days"), ("learning_review", {"subject": "Go"}, "level"),
    ("price_watch", {"product": "desk"}, "threshold"),
])
async def test_a_value_left_blank_is_refused_by_name_and_never_becomes_the_default(hub, blueprint, given, blank):
    for value in ("", "  "):
        params = {**given, blank: value}
        refused = hub.client.post("/api/jobs", json={"blueprint": blueprint, "params": params}, headers=ADMIN)
        assert refused.status_code == 422 and blank in refused.json()["error"], refused.text
        assert refused.json()["error"] in await _say(hub.orch, _line(blueprint, params))
        code, out = _terminal(hub, "create", "--blueprint", blueprint,
                              *[arg for key, text in params.items() for arg in ("--param", f"{key}={text}")])
        assert code != 0 and refused.json()["error"] in out
    assert hub.orch.jobs.store.list() == []


@pytest.mark.asyncio
async def test_an_agent_this_hub_does_not_have_is_refused_by_every_entry_point_and_the_reason_lists_the_ones_it_has(hub):
    why = "scheduled agent 'nobody' is unavailable; this hub has friday, jarvis"
    params = {"prompt": "hi", "agent": "nobody"}
    custom = {"name": "Custom", "schedule_text": "every day at 8:00"}
    for body in ({"blueprint": "ask_agent", "params": params},
                 {**custom, "action": {"type": "ask", "prompt": "hi", "agent": "nobody"}}):
        refused = hub.client.post("/api/jobs", json=body, headers=ADMIN)
        assert (refused.status_code, refused.json()["error"]) == (422, why), refused.text
    assert (await _say(hub.orch, _line("ask_agent", params))).startswith(f"Nothing was scheduled: {why}.")
    code, out = _terminal(hub, "create", "--blueprint", "ask_agent", "--param", "prompt=hi", "--param", "agent=nobody")
    assert code != 0 and why in out
    assert hub.orch.jobs.store.list() == [] and hub.orch.jobs.test_scheduler.jobs == {}
    # the default agent of a ready-made automation can be missing too
    del hub.orch.agents["friday"]
    assert "'friday' is unavailable" in await _say(hub.orch, '/blueprint inbox_watch schedule_text="every 2 hours"')
    assert hub.orch.jobs.store.list() == []


def test_an_edit_cannot_hand_a_job_to_an_agent_the_hub_does_not_have(hub):
    body = {"blueprint": "ask_agent", "params": {"prompt": "hi", "agent": "friday"}}
    job = hub.client.post("/api/jobs", json=body, headers=ADMIN).json()["job"]

    def edit(**changes):
        return hub.client.patch(f"/api/jobs/{job['id']}", json=changes, headers=ADMIN)

    refused = edit(action={**job["action"], "agent": "nobody"})
    assert refused.status_code == 422 and "'nobody' is unavailable" in refused.json()["error"], refused.text
    assert hub.orch.jobs.store.get(job["id"]).action == job["action"]
    # a job whose agent has gone can still be renamed, reworded and given to another agent
    del hub.orch.agents["friday"]
    assert edit(name="Mine", action={**job["action"], "prompt": "hello"}).status_code == 200
    assert edit(action={**job["action"], "agent": "jarvis"}).status_code == 200


def test_a_separate_schedule_never_silently_overrides_the_forms_own(hub):
    for params in ({"time": "06:00"}, {"schedule_text": "every day at 6:00"}):
        body = {"blueprint": "morning_brief", "params": params, "schedule_text": "every day at 9:00"}
        refused = hub.client.post("/api/jobs", json=body, headers=ADMIN)
        assert refused.status_code == 422 and "schedule_text" in refused.json()["error"], refused.text
    blank = hub.client.post("/api/jobs", json={"blueprint": "morning_brief", "schedule_text": ""}, headers=ADMIN)
    assert blank.status_code == 422 and "schedule_text" in blank.json()["error"]
    assert hub.orch.jobs.store.list() == []


@pytest.mark.parametrize("argv,why", [
    (["--param", "time=06:00", "--param", "time=09:00"], "time is given twice"),
    (["--param", "schedule_text=every day at 6:00", "--when", "every day at 9:00"], "schedule_text"),
    (["--param", "time=06:00", "--when", "every day at 9:00"], "not both"),
    (["--when", ""], "schedule_text"),
])
def test_the_terminal_never_drops_a_part_of_the_schedule_it_was_given(hub, argv, why):
    code, out = _terminal(hub, "create", "--blueprint", "morning_brief", *argv)
    assert code != 0 and why in out, out
    assert hub.orch.jobs.store.list() == []


# ── the chat command ─────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_blueprint_name_alone_shows_the_line_to_send_and_schedules_nothing(hub):
    listing = await _say(hub.orch, "/blueprint")
    assert all(blueprint in listing for blueprint in CATALOG)
    for spelled in ("habit_reminder", "Habit-Reminder"):
        shown = await _say(hub.orch, f"/blueprint {spelled}")
        assert CATALOG["habit_reminder"]["slash"] in shown and CATALOG["habit_reminder"]["link"] in shown
    assert "beginner, intermediate or advanced" in await _say(hub.orch, "/blueprint learning_review")
    assert hub.orch.jobs.store.list() == []
    assert "Unknown blueprint" in await _say(hub.orch, "/blueprint nope time=09:00")


@pytest.mark.asyncio
async def test_the_prefilled_line_reads_the_same_after_telegram_renders_it(hub):
    import html
    import re

    from agents.core.channels.telegram import to_telegram_html

    shown = await _say(hub.orch, "/blueprint habit_reminder")
    rendered = html.unescape(re.sub(r"<[^>]+>", "", to_telegram_html(shown)))
    assert CATALOG["habit_reminder"]["slash"] in rendered.splitlines()


@pytest.mark.asyncio
async def test_a_guest_neither_reads_nor_schedules_from_chat(hub):
    for text in ("/blueprint habit_reminder time=09:00", "/suggestions", "/suggestions accept morning_brief"):
        assert "owner command" in await _say(hub.orch, text, sender="7")
    assert hub.orch.jobs.store.list() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("args,why", [
    ("message=drink more water", 'message="'),
    ('message="never closed', "closing quote"),
    ("message=a message=b", "twice"),
    ('message="a"b', "after the closing quote"),
    ("just some words", "key=value"),
    ('message="' + "x" * 2100 + '"', "longer than 2000"),
])
async def test_a_line_that_cannot_be_read_whole_is_refused_and_names_the_fix(hub, args, why):
    reply = await _say(hub.orch, f"/blueprint reminder {args}")
    assert why in reply, reply
    assert hub.orch.jobs.store.list() == []


@pytest.mark.asyncio
async def test_curly_quotes_from_a_phone_and_the_nerva_prefix_keep_the_exact_words(hub):
    await _say(hub.orch, "/blueprint reminder message=“walk —now” time=8:30")
    await _say(hub.orch, '/nerva blueprint reminder message="walk —now" time=8:30')
    jobs = hub.orch.jobs.store.list()
    assert [job.action["message"] for job in jobs] == ["walk —now"] * 2
    assert {job.cron for job in jobs} == {"30 8 * * *"}


# ── suggestions: accepted once, dismissed for good ───────────────────────────


def test_four_starters_wait_and_reading_them_schedules_nothing(hub):
    rows = _suggested(hub)
    assert set(rows) == {"morning_brief", "inbox_watch", "weekly_review", "habit_reminder"}
    for row in rows.values():
        entry = CATALOG[row["blueprint"]]
        assert row["schedule_text"] == entry["schedule_text"] and row["timezone"] == "Europe/Bucharest"
        assert row["action"] == instantiate_blueprint(row["blueprint"], row["params"])[2]
        assert row["slash"] == entry["slash"] and row["link"] == entry["link"]
        assert [target["id"] for target in row["delivery"]] == ["telegram"]
    before = hub.path.with_name("jobs.db-wal").stat().st_size
    assert _suggested(hub) == rows                       # and a second look writes nothing
    assert hub.path.with_name("jobs.db-wal").stat().st_size == before
    assert hub.orch.jobs.store.list() == [] and hub.orch.jobs.test_scheduler.jobs == {}


def test_suggestions_are_owner_only(hub):
    assert hub.client.get("/api/jobs/suggestions").status_code == 401
    assert hub.client.post("/api/jobs/suggestions/morning_brief",
                           json={"decision": "accept", "revision": "x"}).status_code == 401


def test_two_windows_accepting_one_suggestion_schedule_one_job(hub):
    rows = _suggested(hub)
    revision = rows["inbox_watch"]["revision"]
    first = _decide(hub, "inbox_watch", "accept", revision=revision)
    again = _decide(hub, "inbox_watch", "accept", revision=revision)
    assert first.status_code == 201 and again.status_code == 200
    job = first.json()["job"]
    assert again.json()["job"]["id"] == job["id"] and again.json()["replayed"] is True
    assert (job["schedule_text"], job["action"]) == (rows["inbox_watch"]["schedule_text"], rows["inbox_watch"]["action"])
    assert first.json()["first_run"] is None              # nothing runs because of the tap itself
    assert len(hub.orch.jobs.store.list()) == 1
    assert set(hub.orch.jobs.test_scheduler.jobs) == {f"job-{job['id']}"}
    assert "inbox_watch" not in _suggested(hub)


def test_four_stores_accepting_at_once_schedule_one_job(hub):
    others = [_runner(hub.path, hub.orch) for _ in range(4)]
    key, barrier = "morning_brief", threading.Barrier(4)
    revision = _suggested(hub)[key]["revision"]

    def accept(runner):
        barrier.wait()
        return runner.accept_suggestion(key, revision)

    try:
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(accept, others))
    finally:
        for other in others:
            other.store.close()
    assert len({job.id for job, _replayed, _text in results}) == 1
    assert [replayed for _job, replayed, _text in results].count(False) == 1
    assert len(hub.orch.jobs.store.list()) == 1


@pytest.mark.parametrize("first", ["accept", "dismiss"])
def test_a_decision_made_elsewhere_between_the_check_and_the_save_is_the_one_that_counts(hub, monkeypatch, first):
    key, other = "morning_brief", _runner(hub.path, hub.orch)
    revision = _suggested(hub)[key]["revision"]
    arm = hub.orch.jobs.arm

    def arm_after_the_other_window(**kwargs):
        if first == "accept":
            assert other.accept_suggestion(key, revision)[1] is False
        else:
            other.store.suggestions.dismiss(key)
        return arm(**kwargs)

    monkeypatch.setattr(hub.orch.jobs, "arm", arm_after_the_other_window)
    try:
        late = _decide(hub, key, "accept", revision=revision)
    finally:
        other.store.close()
    jobs = hub.orch.jobs.store.list()
    if first == "accept":
        assert late.status_code == 200 and late.json()["replayed"] is True
        assert [job.id for job in jobs] == [late.json()["job"]["id"]]
    else:
        assert late.status_code == 409 and "dismissed" in late.json()["detail"] and jobs == []


@pytest.mark.asyncio
async def test_a_listed_suggestion_keeps_the_owners_message_apart_from_where_it_goes(hub):
    lines = (await _say(hub.orch, "/suggestions")).splitlines()
    assert "Sends you this message: Take a short walk" in lines
    assert "Prepares the morning brief" in lines
    assert lines.count("Result: Telegram") == 4
    hub.orch.channels["telegram"].delivery_state = lambda: (False, "Polling stopped.")
    assert "Result: Telegram (not ready: Polling stopped.)" in (await _say(hub.orch, "/suggestions")).splitlines()


@pytest.mark.asyncio
async def test_a_tap_in_the_app_and_an_answer_in_telegram_share_the_decision(hub):
    listed = await _say(hub.orch, "/suggestions")
    assert "/suggestions accept morning_brief" in listed and "Compare with your notes" in listed
    accepted = await _say(hub.orch, "/suggestions accept morning_brief")
    job, = hub.orch.jobs.store.list()
    assert job.id in accepted and "every day at 7:00" in accepted
    assert "Already scheduled" in await _say(hub.orch, "/suggestions accept morning-brief")
    replay = _decide(hub, "morning_brief", "accept", revision="whatever was on screen")
    assert replay.status_code == 200 and replay.json()["job"]["id"] == job.id
    late = _decide(hub, "morning_brief", "dismiss")
    assert late.status_code == 409 and job.id in late.json()["detail"]
    assert hub.orch.jobs.store.list() == [job]


def test_a_dismissed_suggestion_stays_dismissed_after_a_restart(hub):
    revision = _suggested(hub)["weekly_review"]["revision"]
    assert _decide(hub, "weekly_review", "dismiss").json() == {"ok": True, "dismissed": True}
    assert _decide(hub, "weekly_review", "dismiss").status_code == 200
    hub.orch.jobs.store.close()
    hub.orch.jobs = _runner(hub.path, hub.orch)
    assert "weekly_review" not in _suggested(hub)
    late = _decide(hub, "weekly_review", "accept", revision=revision)
    assert late.status_code == 409 and "/blueprint weekly_review" in late.json()["detail"]
    assert hub.orch.jobs.store.list() == []


def test_deleting_the_accepted_job_brings_back_neither_the_job_nor_the_suggestion(hub):
    revision = _suggested(hub)["habit_reminder"]["revision"]
    job = _decide(hub, "habit_reminder", "accept", revision=revision).json()["job"]
    assert hub.client.delete(f"/api/jobs/{job['id']}", headers=ADMIN).status_code == 200
    assert "habit_reminder" not in _suggested(hub)
    late = _decide(hub, "habit_reminder", "accept", revision=revision)
    assert late.status_code == 409 and "deleted" in late.json()["detail"]
    assert hub.orch.jobs.store.list() == []


def test_a_blueprint_the_owner_already_scheduled_is_not_suggested(hub):
    # before the first look at the suggestions, and after it
    assert hub.client.post("/api/jobs", json={"blueprint": "weekly_review"}, headers=ADMIN).status_code == 201
    revision = _suggested(hub)["morning_brief"]["revision"]
    own = hub.client.post("/api/jobs", json={"blueprint": "morning_brief", "params": {"time": "06:30"}},
                          headers=ADMIN).json()["job"]
    assert set(_suggested(hub)) == {"inbox_watch", "habit_reminder"}
    # a window that still shows the suggestion gets the owner's own job, not a second brief
    replay = _decide(hub, "morning_brief", "accept", revision=revision)
    assert replay.status_code == 200 and replay.json()["job"]["id"] == own["id"]
    assert len(hub.orch.jobs.store.list()) == 2


def test_only_the_suggestion_that_was_on_screen_can_be_accepted(hub):
    shown = _suggested(hub)["morning_brief"]
    assert _decide(hub, "morning_brief", "accept").status_code == 422
    hub.orch.jobs._pinned_timezone = ZoneInfo("America/New_York")      # 7:00 is now another hour
    stale = _decide(hub, "morning_brief", "accept", revision=shown["revision"])
    assert stale.status_code == 409 and "changed" in stale.json()["detail"]
    assert hub.orch.jobs.store.list() == [] and "morning_brief" in _suggested(hub)
    assert _decide(hub, "nope", "accept", revision="x").status_code == 404
    assert _decide(hub, "nope", "dismiss").status_code == 404


def test_a_suggestion_that_cannot_be_scheduled_stays_pending(hub):
    del hub.orch.agents["friday"]
    refused = _decide(hub, "inbox_watch", "accept", revision=_suggested(hub)["inbox_watch"]["revision"])
    assert refused.status_code == 422 and "friday" in refused.json()["error"]
    assert "inbox_watch" in _suggested(hub) and hub.orch.jobs.store.list() == []


def test_a_crash_after_the_job_was_saved_is_repaired_by_the_next_tap(hub, monkeypatch):
    revision = _suggested(hub)["morning_brief"]["revision"]
    register = hub.orch.jobs.register
    monkeypatch.setattr(hub.orch.jobs, "register", lambda job: (_ for _ in ()).throw(RuntimeError("stopped here")))
    with pytest.raises(RuntimeError):
        hub.orch.jobs.accept_suggestion("morning_brief", revision)
    monkeypatch.setattr(hub.orch.jobs, "register", register)
    job, = hub.orch.jobs.store.list()
    assert hub.orch.jobs.test_scheduler.jobs == {}
    assert _decide(hub, "morning_brief", "accept", revision=revision).json()["job"]["id"] == job.id
    assert set(hub.orch.jobs.test_scheduler.jobs) == {f"job-{job.id}"}


def test_at_most_five_wait_and_the_next_one_comes_after_a_decision(hub, monkeypatch):
    assert jobs_suggestions.MAX_PENDING == 5
    monkeypatch.setattr(jobs_suggestions, "STARTERS", tuple(
        jobs_suggestions.Starter(f"habit_{n}", "habit_reminder", {"habit": f"habit {n}"}) for n in range(7)))
    assert list(_suggested(hub)) == [f"habit_{n}" for n in range(5)]
    _decide(hub, "habit_1", "dismiss")
    assert list(_suggested(hub)) == ["habit_0", "habit_2", "habit_3", "habit_4", "habit_5"]


def test_the_terminal_lists_accepts_and_dismisses_the_same_suggestions(hub):
    def run(*argv):
        return _terminal(hub, "suggestions", *argv)

    code, out = run()
    assert code == 0 and "morning_brief" in out and "every 2 hours" in out and "Compare with your notes" in out
    code, out = run("accept", "morning_brief")
    job, = hub.orch.jobs.store.list()
    assert code == 0 and job.id in out
    assert run("dismiss", "weekly_review")[0] == 0
    assert set(_suggested(hub)) == {"inbox_watch", "habit_reminder"}
    code, out = run("accept", "weekly_review")
    assert code != 0 and "weekly_review" in out
    assert run("accept")[0] != 0


# ── the documentation entry ──────────────────────────────────────────────────


def test_the_documented_catalog_and_the_form_fixture_are_the_live_catalog():
    docs = gen_blueprint_docs
    assert docs.stale() == [], "run: python scripts/gen_blueprint_docs.py"
    page = (Path(docs.REPO) / docs.PAGE).read_text(encoding="utf-8")
    for item in CATALOG.values():
        assert item["slash"] in page and item["link"] in page and item["title"] in page
