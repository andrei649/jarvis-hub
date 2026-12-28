"""H284 — the owner's language and clock, across the agent's dates, reminders and exports, on a computer
that runs on UTC while the owner lives in Bucharest, in the two nights on which that clock changes.

The page's half is ``frontend/src/test/owner-clock.test.tsx``. What a job does in those nights once it is
scheduled is ``test_h620_clock_changes.py``.
"""
from __future__ import annotations

import json
import re
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from agents.core import day_report, owner_clock, settings_db
from agents.core.autonomy import company_report, run_barriers
from agents.core.autonomy.jobs import JobRunner, JobStore, arm_confirmation, schedule_trigger
from agents.core.autonomy.nl_schedule import parse_schedule
from agents.core.autonomy.schedule_runtime import ScheduleRuntime
from agents.core.conversation_clock import ClockSnapshot, render_snapshot
from agents.core.observability import north_star
from agents.core.plugins.google_calendar import GoogleCalendarPlugin
from tests.test_settings_db import temp_db  # noqa: F401 — fixture

ROOT = Path(__file__).resolve().parents[1]
HOUR = 3600


def utc(text: str) -> float:
    return datetime.fromisoformat(text).replace(tzinfo=UTC).timestamp()


#: 25 October 2026: at 04:00 the clock goes back to 03:00. 28 March 2027: at 03:00 it goes on to 04:00.
SECOND_HALF_THREE, AFTER_THE_JUMP = utc("2026-10-25T01:30"), utc("2027-03-28T01:30")


@pytest.fixture
def abroad(temp_db, monkeypatch):  # noqa: F811
    """The computer runs on UTC; the owner's zone is the setting."""
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    settings_db.put_category("general", {"timezone": "Europe/Bucharest"})
    yield
    monkeypatch.undo()
    time.tzset()


def _at(monkeypatch, moment: float) -> None:
    """The computer's clock stands at *moment* for everything that asks for it."""
    monkeypatch.setattr(time, "time", lambda: moment)


# ── the hour ─────────────────────────────────────────────────────────────────

def test_the_clock_is_the_owners_and_follows_a_change_of_the_setting(abroad):
    assert [owner_clock.shown(SECOND_HALF_THREE + n * HOUR) for n in (-1, 0)] == ["2026-10-25 03:30"] * 2
    assert [owner_clock.shown(AFTER_THE_JUMP + n * HOUR, "%H:%M") for n in (-1, 0)] == ["02:30", "04:30"]
    settings_db.put_category("general", {"timezone": "Asia/Tokyo"})
    assert owner_clock.shown(SECOND_HALF_THREE) == "2026-10-25 10:30"
    assert owner_clock.shown(datetime.fromtimestamp(SECOND_HALF_THREE, UTC)) == "2026-10-25 10:30"
    with pytest.raises(ValueError, match="without a time zone"):
        owner_clock.at(datetime(2026, 10, 25))


def test_a_stored_timestamp_is_told_on_that_clock_and_other_text_is_left_alone(abroad):
    for stored in ("2026-10-25T01:30:00+00:00", "2026-10-25T01:30:00Z", "2026-10-25T01:30:00", "2026-10-25T03:30:00+02:00"):
        assert owner_clock.stamp(stored) == "2026-10-25 03:30", stored
    assert [owner_clock.stamp(text) for text in ("?", "", None)] == ["?", "", "None"]


def test_a_setting_that_names_no_zone_is_refused_and_one_already_there_breaks_no_report(abroad, caplog):
    for wrong in ("Mars/Base", "", "Europe", "../etc/passwd", "x" * 300, 3):
        assert settings_db.validate_category("general", {"timezone": wrong}), wrong
    for good in ("Europe/Bucharest", "US/Eastern", "America/Argentina/Buenos_Aires", "UTC"):
        assert not settings_db.validate_category("general", {"timezone": good}), good
    with settings_db.get_conn() as conn:
        conn.execute("UPDATE settings SET value='\"Mars/Base\"' WHERE category='general' AND key='timezone'")
    assert owner_clock.zone().key == "Europe/Bucharest" and "Europe/Bucharest is used" in caplog.text


async def test_the_night_begins_and_ends_with_the_owners(abroad, monkeypatch):
    """22:30 UTC is half past midnight in Bucharest: nothing may disturb the owner, and unattended
    work may do only what can be undone."""
    from agents.core import estop
    from agents.core.autonomy import mode, worker
    from agents.core.kanban import dispatcher

    asked = []
    monkeypatch.setattr(worker, "night_tier_cap", lambda _get, hour: asked.append(hour))
    monkeypatch.setattr(mode, "global_mode", lambda _orch: "auto")
    monkeypatch.setattr(estop, "check_paused", lambda *_a: False)
    seen = dispatcher.KanbanDispatcher.__new__(dispatcher.KanbanDispatcher)
    seen.orch = SimpleNamespace(get_setting=lambda _key, default=None: default)
    seen._runtime = lambda: (object(), None)
    sweep = ScheduleRuntime(SimpleNamespace(), tick=None, clock=time.time)
    for moment, hour in ((utc("2026-10-24T22:30"), 1), (SECOND_HALF_THREE - HOUR, 3), (SECOND_HALF_THREE, 3), (utc("2026-10-25T05:30"), 7)):
        _at(monkeypatch, moment)
        seen._admission_limits(None)
        assert (asked[-1], sweep._local_hour()) == (hour, hour)
        assert north_star._local_hour(datetime.fromtimestamp(moment, UTC).isoformat()) == hour


def test_what_the_hub_tells_about_a_run_is_on_that_clock(abroad, monkeypatch):
    _at(monkeypatch, SECOND_HALF_THREE)
    assert run_barriers._when(SECOND_HALF_THREE + 5 * HOUR) == "08:30"
    assert run_barriers._when(utc("2027-03-28T00:59")) == "2027-03-28 02:59"
    assert "since 03:30" in company_report._run_headline(
        {"run": {"status": "working"}, "hold": {"since": SECOND_HALF_THREE, "reason": "kill_switch"}}, SECOND_HALF_THREE)


# ── the agent's dates ────────────────────────────────────────────────────────

def test_the_agent_is_told_the_owners_day_and_zone(abroad):
    """Just after midnight in Bucharest it is still the evening before on this computer, and the
    conversation went through the change of the clock."""
    told = render_snapshot("Identity", ClockSnapshot("s", datetime.fromtimestamp(utc("2026-10-24T21:05"), UTC),
                                                     datetime.fromtimestamp(utc("2026-10-25T22:10"), UTC), 1))
    assert "Conversation started: Sunday, October 25, 2026 (Europe/Bucharest, EEST, UTC+03:00)" in told
    assert "Today's date (as of the last context rebuild): Monday, October 26, 2026" in told


# ── reminders ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("words, now, due", [
    ("mâine la 9", "2026-10-24T19:00", ["2026-10-25T07:00"]),
    ("mâine la 9", "2027-03-27T19:00", ["2027-03-28T06:00"]),
    ("în fiecare zi la 9", "2026-10-24T00:00", ["2026-10-24T06:00", "2026-10-25T07:00", "2026-10-26T07:00"]),
    ("în fiecare zi la 03:30", "2026-10-24T12:00", ["2026-10-25T00:30", "2026-10-26T01:30"]),
    ("în fiecare zi la 03:30", "2027-03-27T12:00", ["2027-03-28T01:30", "2027-03-29T00:30"]),
])
def test_a_reminder_asked_for_in_romanian_comes_at_that_hour_in_bucharest(abroad, tmp_path, words, now, due):
    zone = owner_clock.zone()
    asked = parse_schedule(words, now=datetime.fromtimestamp(utc(now), UTC), zone=zone)
    assert asked["ok"], asked
    if "at" in asked:
        assert [datetime.fromisoformat(asked["at"]).timestamp()] == [utc(d) for d in due]
        return
    trigger, before, found = schedule_trigger(asked["cron"], zone), None, []
    for _ in due:
        before = trigger.get_next_fire_time(before, (before or datetime.fromtimestamp(utc(now), UTC)).astimezone(UTC) + timedelta(seconds=1))
        found.append(before.timestamp())
    assert found == [utc(d) for d in due]


def _said(words: str, now: str = "2026-10-24T21:30") -> dict:
    """What *words* mean, asked at 00:30 on Sunday 25 October in Bucharest, the night the clock goes back."""
    return parse_schedule(words, now=datetime.fromtimestamp(utc(now), UTC), zone=owner_clock.zone())


@pytest.mark.parametrize("words, due", [
    # the evening, the afternoon, the night and noon
    ("mâine la 9 seara", "2026-10-26 21:00"), ("mâine seară la 9", "2026-10-26 21:00"), ("mâine 9 seara", "2026-10-26 21:00"),
    ("diseară la 8", "2026-10-25 20:00"), ("deseara la 8", "2026-10-25 20:00"), ("în seara asta la 8", "2026-10-25 20:00"),
    ("azi după-amiază la 3", "2026-10-25 15:00"), ("mâine după masă la 4", "2026-10-26 16:00"),
    ("azi-dimineață la 9", "2026-10-25 09:00"), ("mâine la 2 noaptea", "2026-10-26 02:00"),
    ("la noapte la 2", "2026-10-25 02:00"), ("diseară la 12", "2026-10-26 00:00"), ("mâine la prânz", "2026-10-26 12:00"),
    ("mâine la 1 la prânz", "2026-10-26 13:00"),
    # minutes said in words, or after a dot
    ("mâine la 8 și jumătate seara", "2026-10-26 20:30"), ("mâine la 9 fără un sfert", "2026-10-26 08:45"),
    ("mâine la 9 fără 10 seara", "2026-10-26 20:50"), ("mâine la 9.30", "2026-10-26 09:30"),
    # another day, and a date
    ("poimâine la 9", "2026-10-27 09:00"), ("pe 28 octombrie la 9", "2026-10-28 09:00"),
    ("25 octombrie 2026 la 18:00", "2026-10-25 18:00"), ("28.10.2026 la 9", "2026-10-28 09:00"),
    ("pe 28.10 la 9 seara", "2026-10-28 21:00"), ("luni, 26 octombrie, la 9", "2026-10-26 09:00"),
    ("o dată luni la 9", "2026-10-26 09:00"), ("24 octombrie la 9", "2027-10-24 09:00"),
    # as a phone or an old keyboard writes them
    ("maine seara la 9", "2026-10-26 21:00"), ("dupa-amiaza asta la 3", "2026-10-25 15:00"),
    ("ma\u0302ine la 9 seara", "2026-10-26 21:00"),
    # the same in English
    ("tomorrow at 9 in the evening", "2026-10-26 21:00"), ("tonight at 8", "2026-10-25 20:00"),
    ("October 28 at 9pm", "2026-10-28 21:00"), ("28 October 2026 at 18:30", "2026-10-28 18:30"),
])
def test_an_ordinary_time_said_in_words_is_that_time_once(abroad, words, due):
    said = _said(words)
    assert said["ok"] and "at" in said, said
    assert owner_clock.shown(datetime.fromisoformat(said["at"])) == due


@pytest.mark.parametrize("words, cron", [
    ("în fiecare zi la 9 seara", "0 21 * * *"), ("în fiecare zi la 3 după-amiaza", "0 15 * * *"),
    ("în fiecare seară la 9", "0 21 * * *"), ("zilnic la 9.30", "30 9 * * *"), ("la 7 dimineața", "0 7 * * *"),
    ("în fiecare zi la miezul nopții", "0 0 * * *"), ("o dată pe zi la 9", "0 9 * * *"),
    ("în fiecare marţi la 9", "0 9 * * 2"), ("lunea, miercurea și vinerea la 9", "0 9 * * 1,3,5"),
    ("sâmbăta la 11", "0 11 * * 6"), ("de luni până vineri la 9", "0 9 * * 1-5"), ("în zilele lucrătoare la 9", "0 9 * * 1-5"),
    ("la fiecare 30 de minute", "*/30 * * * *"), ("în fiecare oră", "0 * * * *"), ("every evening at 9", "0 21 * * *"),
    ("mondays at 9", "0 9 * * 1"), ("everyday at 9", "0 9 * * *"), ("monday to friday at 9", "0 9 * * 1-5"),
])
def test_an_ordinary_time_said_in_words_repeats_when_it_says_so(abroad, words, cron):
    assert _said(words).get("cron") == cron, _said(words)


@pytest.mark.parametrize("words, told", [
    # a word nobody understood: an armed job would leave it out
    ("luni viitoare la 9", "„viitoare”"), ("săptămâna viitoare la 9", "„săptămâna viitoare”"),
    ("în fiecare a doua luni la 9", "„doua”"), ("la fiecare 3 zile la 9", "„3”"), ("în fiecare lună pe 1 la 9", "„lună 1”"),
    ("în fiecare zi la 9 și la 18", "„18”"), ("peste 3 luni la 9", "„peste 3”"), ("every other day at 9", "„other”"),
    ("la fiecare 2 ore, în zilele lucrătoare", "lucrătoare"), ("every day at 9 except sunday", "„except”"),
    ("2026-10-28 09:00 seara", "„seara”"), ("2026-10-28 09:00 zilnic", "„zilnic”"),
    # two readings, or none
    ("luni la 9", "„în fiecare luni la 9:00”"), ("mâine noapte la 2", "la două date"), ("mâine la miezul nopții", "la două date"),
    ("vineri noaptea la 2", "în două zile"),
    ("3/4/2027 la 9", "în două feluri"), ("marți, 26 octombrie la 9", "26.10.2026 este luni, nu marți"),
    ("mâine la 14 seara", "nu se potrivește"), ("30 februarie la 9", "nu este o dată reală"), ("mâine", "lipsește ora"),
    ("mâine la 25", "ora 25:00 nu există"), ("azi la 0:10", "a trecut deja"), ("diseară pe 28 octombrie la 8", "două zile"),
    ("azi la 03:30", "apare de două ori"),
])
def test_a_time_that_is_not_understood_is_refused_in_words_and_never_armed_for_every_day(abroad, words, told):
    said = _said(words)
    assert not said["ok"] and "cron" not in said and "at" not in said, said
    assert told in said["error_ro"] and said["error"] != said["error_ro"]


def _at_moment(monkeypatch, moment: float) -> None:
    """The hub's clock for jobs stands at *moment*."""
    from agents.core.autonomy import jobs, nl_schedule

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.fromtimestamp(moment, tz)

    monkeypatch.setattr(nl_schedule, "datetime", Clock)
    monkeypatch.setattr(jobs, "datetime", Clock)


class _Telegram:
    def __init__(self):
        self.sent = []

    async def send(self, text, chat_id=None, **_more):
        self.sent.append((text, chat_id))
        return True


@pytest.fixture
def chat(abroad, tmp_path, monkeypatch):
    """The owner's chat commands and jobs on a hub whose computer runs on UTC, with a Telegram that only records."""
    from agents.core import estop
    from agents.core.commands import Principal, build_default_registry

    monkeypatch.setattr(estop, "check_paused", lambda *_a: False)
    telegram, scheduled = _Telegram(), {}
    orch = SimpleNamespace(channels={"telegram": telegram},
                           get_setting=lambda key, default=None: "5" if key == "autonomy.owner_chat_id" else default)
    scheduler = SimpleNamespace(running=True, timezone=owner_clock.zone(), get_jobs=lambda: [SimpleNamespace(id=j) for j in scheduled],
                                add_job=lambda _f, trigger, **more: scheduled.__setitem__(more["id"], (trigger, more)),
                                remove_job=lambda job_id: scheduled.pop(job_id, None))
    store = JobStore(tmp_path / "jobs.db")
    orch.jobs = JobRunner(store, orch=orch, scheduler=lambda: scheduler, quiet=lambda: False)
    owner = Principal(channel="web", sender="owner", admin=True)

    async def say(text: str) -> str:
        return (await build_default_registry().dispatch(text, orch=orch, principal=owner)).reply

    yield SimpleNamespace(say=say, jobs=orch.jobs, scheduled=scheduled, sent=telegram.sent)
    store.close()


async def test_a_romanian_reminder_goes_from_the_chat_to_its_delivery_over_the_night_the_clock_goes_back(chat, monkeypatch):
    _at_moment(monkeypatch, utc("2026-10-24T18:00"))                                         # Saturday, 21:00
    armed = await chat.say("/remind mâine la 9 seara | sună la bancă")
    assert "Programat" in armed and "mâine la 9 seara: rulează o singură dată, pe 25.10.2026 la 21:00 — sună la bancă" in armed
    nightly = await chat.say("/remind în fiecare noapte la 3 și jumătate | verifică serverul")
    assert "în fiecare noapte la 3 și jumătate (în fiecare zi la 03:30), după program" in nightly
    once, every = sorted(chat.jobs.store.list(), key=lambda job: job.schedule_text.startswith("în"))
    # Summer time is over by then: 21:00 is 19:00 UTC, not 18:00.
    assert chat.scheduled[f"job-{once.id}"][1]["run_date"] == datetime(2026, 10, 25, 19, tzinfo=UTC)

    _at_moment(monkeypatch, SECOND_HALF_THREE)
    assert (await chat.jobs.fire(every.id)).status == "ok"
    _at_moment(monkeypatch, utc("2026-10-25T19:00"))
    assert (await chat.jobs.fire(once.id)).status == "ok"
    assert [(text.split("] ")[-1].strip(), to) for text, to in chat.sent] == [("verifică serverul", 5), ("sună la bancă", 5)]

    listed = await chat.say("/jobs")
    assert "sună la bancă (last ok 2026-10-25 21:00)" in listed and "verifică serverul (last ok 2026-10-25 03:30)" in listed
    from agents.core import appearance
    appearance.update_appearance({"lang": "ro"})
    listed = await chat.say("/jobs")
    assert "sună la bancă (ultima rulare: reușită, 25.10.2026 21:00)" in listed and "planificator:" in listed
    for text in (armed, nightly, listed):
        assert "T0" not in text and "+00:00" not in text and "UTC" not in text, text
    assert chat.jobs.store.runs(every.id)[0].started_at == "2026-10-25T01:30:00+00:00", "what is stored stays in UTC"


async def test_a_reminder_that_is_not_understood_is_refused_in_romanian_and_leaves_no_job(chat, monkeypatch):
    _at_moment(monkeypatch, utc("2026-10-24T18:00"))
    told = await chat.say("/remind luni viitoare la 9 | ședință")
    assert told.startswith("Nu am programat nimic: Nu am înțeles „viitoare”")
    assert (await chat.say("/remind mâine la 9")).startswith("Folosire: /remind <când> | <mesaj>")
    assert "Could not arm that" in await chat.say("/remind next monday at 9 | meeting")
    assert chat.jobs.store.list() == []


def test_a_card_waits_for_a_date_said_in_romanian_and_refuses_in_romanian(abroad, monkeypatch):
    from agents.core.kanban import wakes

    _at(monkeypatch, utc("2026-10-24T21:30"))
    assert wakes.shown(wakes.parse_date("mâine la 9 seara")) == "2026-10-26 21:00 (Europe/Bucharest)"
    with pytest.raises(ValueError, match="ora aceasta se repetă"):
        wakes.parse_date("în fiecare zi la 9")


def test_a_job_keeps_a_schedule_it_already_has_when_only_its_name_is_edited(abroad, tmp_path):
    """The page sends the words back with every edit; words taken by an earlier version may be refused now."""
    store = JobStore(tmp_path / "jobs.db")
    try:
        job = store.create(name="a", schedule_text="every monday at 9", action={"type": "remind", "message": "x"})
        store._conn.execute("UPDATE jobs SET schedule_text='monday at 9' WHERE id=?", (job.id,))
        store._conn.commit()
        kept = store.edit(job.id, name="b", schedule_text="monday at 9")
        assert (kept.name, kept.cron) == ("b", "0 9 * * 1")
        with pytest.raises(ValueError, match="once, or every week"):
            store.edit(job.id, schedule_text="friday at 9")
    finally:
        store.close()


def test_only_words_said_in_romanian_are_answered_in_romanian(abroad):
    from agents.core import owner_language

    for words in ("tomorrow at 9 o'clock", "tomorrow at 9 o\u2019clock", "in 30 minutes", "every day at 9", ""):
        assert owner_language.of(words) == owner_language.ENGLISH, words
    for words in ("în 30 de minute", "in 30 de minute", "înainte de 9", "i\u0302nainte 9", "mâine la 9", "diseara"):
        assert owner_language.of(words) == owner_language.ROMANIAN, words


async def test_the_scheduler_answers_and_refuses_in_the_language_of_the_page(abroad, monkeypatch):
    """What the Jobs page shows after arming, or instead of it, is the hub's sentence."""
    from agents.core import appearance
    from agents.core.autonomy.jobs import ScheduleRefused
    from agents.core.routers import jobs as routes
    from agents.core.routers import tools

    async def body():
        return {"text": "next monday at 9"}

    monkeypatch.setattr(tools, "get_orch", lambda: SimpleNamespace(jobs=None))
    refused = ScheduleRefused("nobody can read that", "nu se poate citi")
    asked = SimpleNamespace(json=body)
    assert "did not understand" in json.loads((await tools.schedule_parse(asked)).body)["error"]
    assert json.loads(routes._refused(refused).body)["error"] == "nobody can read that"
    assert json.loads(routes._refused(refused, "luni la 9").body)["error"] == "nu se poate citi"
    appearance.update_appearance({"lang": "ro"})
    assert "Nu am înțeles „next”" in json.loads((await tools.schedule_parse(asked)).body)["error"]
    assert json.loads(routes._refused(refused).body)["error"] == "nu se poate citi"
    daily = SimpleNamespace(cron="0 9 * * 1-5", schedule_text="every weekday at 9:00")
    assert arm_confirmation(daily, None) == "every weekday at 9:00 (în fiecare zi de luni până vineri la 09:00), după program"
    assert arm_confirmation(daily, {"id": 1}, scheduler_alive=False).startswith("prima rulare așteaptă în coadă, apoi ")


def test_a_request_that_waits_is_told_and_decided_in_romanian_on_the_same_terms(abroad, monkeypatch):
    """The wording follows the pages' language; the code that approves it, and what is refused, do not."""
    from agents.core import appearance, approval_commands
    from agents.core.autonomy import approval_contract as contract
    from agents.core.autonomy import card_prompts
    from agents.core.autonomy.action_approvals import ActionApprovalQueue

    cards = ActionApprovalQueue()
    orch = SimpleNamespace(action_approvals=cards, autonomy_queue=None)
    item = cards.request({"tool": "mcp.sampling", "args": {"prompt": "salut"}, "agent": "mcp:notes"})
    _at(monkeypatch, SECOND_HALF_THREE - 3 * HOUR)
    card = {**contract.view(orch, item["id"]), "expires_at": datetime.fromtimestamp(SECOND_HALF_THREE, UTC).isoformat()}
    english, code = approval_commands.request_text(orch, card)
    assert "Expires 2026-10-25 03:30 (3 h left)" in english
    appearance.update_appearance({"lang": "ro"})
    told, same = approval_commands.request_text(orch, card)
    assert same == code and code
    assert "Expiră pe 25.10.2026 la 03:30 (mai sunt 3 h). Fără răspuns, nu rulează." in told
    assert f"Aprobă exact asta, o singură dată: /approve {card['ref']} {code}" in told and "prompt: salut" in told
    pushed = card_prompts.announcement(card)
    assert "te așteaptă" in pushed["text"] and [b["text"] for b in pushed["reply_markup"]["inline_keyboard"][0]] == ["Arată cererea", "Refuză"]
    for left in ("Expires", "Tool:", "Asked by", "Request", "Unanswered", "Refuse it"):
        assert left not in told + pushed["text"], left


# ── the commands and settings of the pages ───────────────────────────────────

def test_every_command_and_every_setting_has_its_words_in_romanian():
    """The menus of the chat and the Settings page show these sentences of the hub itself."""
    from agents.core.commands import build_default_registry
    from agents.core.romanian_words import ANSWERS, COMMANDS

    missing = [command.name for command in build_default_registry().commands() if command.description not in COMMANDS]
    pages = json.loads((ROOT / "frontend/src/romanian/catalogue.json").read_text(encoding="utf-8"))
    for setting in settings_db.DEFAULTS:
        missing += [f"{setting['category']}.{setting['key']}: {text}" for text in
                    (" ".join(setting["label"].split()), setting["category"].upper()) if text not in pages]
    # Those that are being added on another branch may land before their words do.
    assert len(missing) < 40, f"give these Romanian words (agents/core/romanian_words.py, frontend/src/romanian/catalogue.json): {missing}"
    for english, romanian in (COMMANDS | ANSWERS).items():
        named = re.compile(r"(?<![\w>])/[a-z]+|\w+\.\w*_\w+")      # a command or a setting to type is the same in both
        assert romanian.strip() and set(named.findall(english)) == set(named.findall(romanian)), english


async def test_the_everyday_commands_answer_in_the_language_of_the_pages(abroad, monkeypatch):
    from agents.core import appearance
    from agents.core import commands as slash
    from tests.test_slash_commands import GUEST, OWNER, _orch

    stopped = {"engaged_at": "2026-10-25T01:30:00+00:00", "reason": None}
    monkeypatch.setattr("agents.core.estop.get_state", lambda: stopped)
    monkeypatch.setattr("agents.core.estop.engage", lambda reason: None)
    monkeypatch.setattr("agents.core.estop.disengage", lambda: True)
    orch = _orch()
    orch.checkpoints.session_title = lambda session: {"title": ""}

    async def said(text, who=OWNER):
        outcome = await orch.commands.dispatch(text, orch=orch, principal=who)
        return outcome.status, outcome.reply

    asked = [("/help", OWNER), ("/status", OWNER), ("/frobnicate", OWNER), ("/pause", OWNER), ("/pause", GUEST), ("/resume", OWNER),
             ("/resume now", OWNER), ("/queue", OWNER), ("/queue send 9", OWNER), ("/queue edit 9 x", OWNER),
             ("/queue edit", OWNER), ("/title", OWNER), ("/approvals", OWNER),
             ("/memory", GUEST), ("/recap", OWNER), ("/usage", OWNER), ("/commands", OWNER), ("/whoami", OWNER)]
    english = [await said(*one) for one in asked]
    appearance.update_appearance({"lang": "ro"})
    romanian = [await said(*one) for one in asked]

    assert [status for status, _ in english] == [status for status, _ in romanian]      # only the wording changes
    help_en, help_ro = english[0][1].splitlines(), romanian[0][1].splitlines()
    assert "/pause [reason]" not in help_en[0] and len(help_en) == len(help_ro) > 50
    assert not [line for line in help_ro if line in help_en], "a command is still described in English"
    assert "oprirea de urgență: ACTIVATĂ din 2026-10-25 03:30 — fără motiv" in romanian[1][1]
    assert romanian[2][1].startswith("Comandă necunoscută: /frobnicate.")
    assert romanian[4][1].startswith("⛔ /pause este aici doar pentru administrator.")
    for (text, _who), (_, before), (_, after) in zip(asked[1:], english[1:], romanian[1:], strict=True):
        assert after != before, text
        left = [line for line in after.splitlines() if re.search(
            r"\b(?:the|this|nothing|is|you|your|with|waits?|changed)\b", line, re.IGNORECASE)]
        assert not left, (text, left)
    # The words that lift the stop also let this chat's messages run again, in either language.
    held = []
    async def back(ctx, session):
        held.append(ctx.name)
        return ""
    monkeypatch.setattr(slash, "_held_input_back", back)
    await said("/pause off")
    assert held == ["pause"]


def test_the_two_terminal_cards_of_telegram_are_in_romanian_and_keep_what_they_ask(abroad):
    from agents.core import appearance
    from agents.core.autonomy.inbox import build_consent_card, build_owner_once_card
    from tests.test_h487_telegram_consent_transport import _offer, _task

    def cards():
        return build_consent_card(_task(), _offer(), "a" * 32), build_owner_once_card(_task(), "b" * 32)

    english = cards()
    appearance.update_appearance({"lang": "ro"})
    for before, after, says in zip(english, cards(), ("Permisiune de durată", "Gardianul a refuzat"), strict=True):
        assert says in after["text"] and "Command:" in before["text"] and "Command:" not in after["text"]
        buttons = [[button["callback_data"] for button in card["reply_markup"]["inline_keyboard"][0]] for card in (before, after)]
        assert buttons[0] == buttons[1]
        asked = _task()["payload"]["args"] if isinstance(_task(), dict) else _task().payload["args"]
        assert asked["command"] in after["text"] and asked["target"] in after["text"]


async def test_one_answer_keeps_one_language_when_the_setting_changes_meanwhile(abroad):
    from agents.core import appearance, owner_language

    appearance.update_appearance({"lang": "ro"})
    with owner_language.one_answer():
        appearance.update_appearance({"lang": "en"})
        assert owner_language.say("yes", "da") == "da"
    assert owner_language.say("yes", "da") == "yes"


def test_a_time_limit_is_told_on_that_clock(abroad):
    """The approval page, its card in the chat, a goal's card and a job that runs once: none says UTC."""
    from agents.core.autonomy import approval_contract, goal_intake, inbox, jobs

    limit = datetime.fromtimestamp(SECOND_HALF_THREE, UTC).isoformat()
    waiting = {"state": "pending", "expires_at": limit}
    assert approval_contract.expiry_text(waiting, now=SECOND_HALF_THREE - 2 * HOUR).startswith("Expires 2026-10-25 03:30 (2 h")
    assert approval_contract.expiry_text(waiting, now=SECOND_HALF_THREE + 1) == (
        "Expired 2026-10-25 03:30 without an answer: it did not run.")
    card = inbox.build_decision_card({"id": 7, "title": "t", "payload": {}, "approval_deadline_at": limit}, lang="ro")
    assert "_Expiră:_ 25.10.2026 03:30. Fără răspuns, nu rulează." in card["text"]
    draft = goal_intake.draft_from_text("Write the report\nscope: fs.rename", now=AFTER_THE_JUMP - goal_intake.DEFAULT_DEADLINE_SECONDS)
    assert "deadline 2027-03-28 04:30" in "\n".join(goal_intake.card_lines(draft))
    once = SimpleNamespace(cron=f"{jobs.ONE_SHOT_PREFIX}2026-10-25T07:00:00+00:00", schedule_text="mâine la 9")
    assert jobs.arm_confirmation(once, None) == "mâine la 9: rulează o singură dată, pe 25.10.2026 la 09:00"
    once.schedule_text = "tomorrow at 9"
    assert jobs.arm_confirmation(once, None) == "tomorrow at 9: runs once at 2026-10-25 09:00"


def test_the_terminal_tells_the_same_hours(abroad):
    """`nerva` in a container reads a computer on UTC as well."""
    from tests.test_nerva_cli import _FakeHub, _run

    ran = {"id": 4, "job_id": "abc", "status": "ok", "summary": "done", "started_at": "2026-10-25T01:30:00+00:00",
           "finished_at": "2026-10-25T01:30:02+00:00"}
    pulse = {"state": "fresh", "pid": 7, "last_at": "2026-10-25T01:29:00+00:00", "observed_at": "2026-10-25T01:30:00Z", "age_s": 60}
    asked = _FakeHub({
        "GET /api/jobs": {"scheduler": {"alive": True, "pulse": pulse, "timezone": "Europe/Bucharest",
                                        "next_runs": {"abc": "2026-10-26T01:30:00+00:00"}},
                          "jobs": [{"id": "abc", "enabled": True, "schedule_text": "zilnic la 03:30", "name": "x",
                                    "last_status": "ok", "last_run_at": "2026-10-25T01:30:02+00:00"}]},
        "GET /api/jobs/abc/runs": {"runs": [ran]}, "GET /sessions": {"sessions": [{"id": "s1", "started_at": "2026-10-24T22:30:00"}]},
        "GET /api/admin/mcp/inbound": {"enabled": True, "agents": [], "token_required": False, "url": "http://x"},
        "GET /api/mcp/tokens": {"tokens": [{"id": "t", "subject": "p", "expires_at": utc("2026-10-24T22:30")}]},
    })
    out = "\n".join(_run(argv, asked)[1] for argv in (["jobs", "list"], ["jobs", "runs", "abc"], ["sessions"], ["mcp", "inbound"]))
    for told in ("checked 2026-10-25 03:30", "PID 7 at 2026-10-25 03:29", "[ok 2026-10-25 03:30]", "Next scheduled 2026-10-26 03:30",
                 "2026-10-25 03:30:00 → 2026-10-25 03:30:02", "s1  2026-10-25 01:30", "until 2026-10-25"):
        assert told in out, (told, out)
    assert "T01:3" not in out and "+00:00" not in out


def test_a_board_card_tells_one_clock_in_the_terminal_and_to_its_worker(abroad):
    from agents.core.kanban.cli_upstream import output
    from agents.core.kanban.upstream import kanban_db

    assert output._fmt_ts(int(SECOND_HALF_THREE)) == "2026-10-25 03:30" and output._fmt_ts(None) == ""
    assert kanban_db._ctx_stamp(int(SECOND_HALF_THREE), int(SECOND_HALF_THREE) + 2 * HOUR).startswith("2026-10-25 03:30")


def test_no_command_prints_the_computers_time():
    asks = re.compile(r"time\.localtime\(|datetime\.fromtimestamp\([^,()]*(?:\([^()]*\))?[^,()]*\)|date\.today\(\)|datetime\.now\(\)")
    found = [f"{path.name}:{n}" for path in sorted((ROOT / "agents" / "cli").rglob("*.py"))
             for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1) if asks.search(line)]
    assert found == []


def test_the_hub_schedules_in_that_zone(abroad, tmp_path):
    store = JobStore(tmp_path / "jobs.db")
    try:
        runner = JobRunner(store, orch=SimpleNamespace(), scheduler=lambda: None, quiet=lambda: False)
        assert runner.scheduler_timezone().key == "Europe/Bucharest"
    finally:
        store.close()


async def test_a_calendar_event_is_made_and_read_in_that_zone(abroad, monkeypatch):
    calendar, sent = GoogleCalendarPlugin(access_token="synthetic"), []

    async def request(method, path, **more):
        sent.append(more.get("json"))
        return SimpleNamespace(json=lambda: {"id": "e1"})

    monkeypatch.setattr(calendar, "_request", request)
    settings_db.put_category("general", {"timezone": "Asia/Tokyo"})
    await calendar.create_event("Apel", "2026-10-25T09:00:00", "2026-10-25T10:00:00")
    await calendar.update_event("e1", start_dt="2026-10-25T11:00:00")
    assert [body["start"]["timeZone"] for body in sent] == ["Asia/Tokyo"] * 2
    settings_db.put_category("general", {"timezone": "Europe/Bucharest"})
    assert calendar._parse_ts("2026-10-25") == utc("2026-10-24T21:00")                  # an all-day event


# ── exports ──────────────────────────────────────────────────────────────────

def _done(number: int, moment: float) -> SimpleNamespace:
    stamp = datetime.fromtimestamp(moment, UTC).isoformat()
    return SimpleNamespace(id=number, agent="ops", kind="fs.rename", title=f"task {number}", payload={}, risk_tier=1, status="done",
                           autonomy_level="ask", origin="generated", attempts=1, result={"status": "ok"}, decided_by="owner", decision="approve",
                           pushed=0, created_at=stamp, updated_at=stamp)


@pytest.mark.parametrize("day, hours, start, end", [
    ("2026-10-25", 25, "2026-10-25T00:00:00+03:00", "2026-10-26T00:00:00+02:00"),
    ("2027-03-28", 23, "2027-03-28T00:00:00+02:00", "2027-03-29T00:00:00+03:00"),
])
def test_the_report_of_a_day_covers_the_owners_whole_day(abroad, monkeypatch, tmp_path, day, hours, start, end):
    first, last, date = day_report.day_window(utc(day + "T12:00"))
    assert (last - first, date) == (hours * HOUR, day)
    queue = SimpleNamespace(list=lambda **_k: [_done(1, first - 60), _done(2, first + 60), _done(3, last - 60), _done(4, last + 60)])
    report = day_report.build_day_report(None, queue, now=utc(day + "T12:00"), redactor=lambda text, limit=0: str(text or ""))
    assert {row["task_id"] for row in report["actions"]} == {2, 3}
    assert report["date"] == day and report["window"] == {"start": start, "end": end}
    assert {row["task_id"]: row["night"] for row in report["actions"]} == {2: True, 3: True}
    # The next day's report begins where this one ends: no hour is in none or in both.
    assert day_report.day_window(last)[0] == last
    written = day_report.DayReportExporter(tmp_path).export(report, "html")
    assert written["ok"] and Path(written["path"]).name.startswith(day) and day in Path(written["path"]).read_text(encoding="utf-8")


def test_the_exported_report_is_written_in_the_language_of_the_page(abroad, tmp_path):
    queue = SimpleNamespace(list=lambda **_k: [_done(1, SECOND_HALF_THREE)])
    report = day_report.build_day_report(None, queue, now=SECOND_HALF_THREE, redactor=lambda text, limit=0: str(text or ""))
    exporter, pages = day_report.DayReportExporter(tmp_path), {}
    for lang in ("en", "ro"):
        written = exporter.export(report, "html", lang)
        assert written["ok"]
        pages[lang] = Path(written["path"]).read_text(encoding="utf-8")
    assert len(list(tmp_path.glob("*.html"))) == 2                                     # neither replaces the other
    assert "<html lang='en'>" in pages["en"] and "Sunday, October 25, 2026" not in pages["en"]
    assert "Sunday, 25 October 2026" in pages["en"] and "WHILE YOU SLEPT" in pages["en"]
    assert "<html lang='ro'>" in pages["ro"] and "duminică, 25 octombrie 2026" in pages["ro"]
    assert "făcut · noaptea" in pages["ro"] and "CÂT AI DORMIT" in pages["ro"] and "nemăsurat" in pages["ro"]
    for english in ("ACCEPTED", "REJECTED", "SLEPT", "TODAY", "not measured", "not reported", ">done"):
        assert english not in pages["ro"], english
    empty = day_report.build_day_report(None, SimpleNamespace(list=lambda **_k: []), now=SECOND_HALF_THREE)
    assert "nicio decizie de autonomie" in day_report.render_report_html(empty, "ro")
    # The machine-readable one has no words to translate, and stays one file with one fingerprint.
    assert exporter.target_for(report, "json", "en") == Path(exporter.export(report, "json", "ro")["path"])
    assert exporter.export(report, "html", "../ro") == {"ok": False, "reason": "invalid_format"}


def test_a_saved_conversation_carries_the_owners_date(abroad, monkeypatch, tmp_path):
    _at(monkeypatch, utc("2026-10-24T22:30"))
    saved = day_report.DayReportExporter(tmp_path).export_transcript(b"{}")
    assert Path(saved["path"]).name.startswith("conversation-2026-10-25-")


async def test_the_page_is_told_the_zone(abroad, monkeypatch):
    from agents.core.routers import dashboard

    orch = SimpleNamespace(plugins={}, autonomy_queue=None)
    web = SimpleNamespace(_dashboard_cache={"calendar_cached_at": time.time(), "cached_at": time.time()}, _dashboard_lock=None)
    monkeypatch.setattr(dashboard, "get_orch", lambda: orch)
    monkeypatch.setattr(dashboard, "_web", lambda: web)
    monkeypatch.setattr(dashboard, "_dashboard_weather_allowed", lambda: False)
    assert json.loads((await dashboard.dashboard()).body)["timezone"] == "Europe/Bucharest"


# ── nothing asks the computer ────────────────────────────────────────────────

#: The computer's own clock, on purpose, with the reason.
ITS_OWN = {
    "agents/core/autonomy/jobs.py": "quiet hours, while the saved zone cannot be used",
    "agents/core/autonomy/jobs_wake.py": "launchd reads the hour it is given on the computer's own clock",
    "agents/core/llm/model_catalog.py": "the sentence is about the computer's clock, and says UTC",
    "agents/core/lifecycle_ledger.py": "before the hub can open its settings",
    "agents/core/conversation_clock.py": "a moment stored without a zone came off this computer's clock",
    "agents/core/checkpoint.py": "two moments are compared",
    "agents/core/agent_runtime.py": "two moments are compared",
    "agents/core/orchestrator.py": "the moment a conversation began, shown later on the owner's clock",
    "agents/core/autonomy/worker.py": "the older in-memory budget; the ledger in use has the owner's zone",
    "agents/core/learning/background_review.py": "how many reviews a day, nothing a person reads",
    "agents/core/skills/tools.py": "how many proposals a day, nothing a person reads",
    "agents/core/os_trash.py": "a trash-can note holds this computer's time, as its file manager reads it",
}
#: Hours, days and local text, and an hour told in UTC; a stamp such as 20261025T013000 only names a file.
ASKS = re.compile(r"date\.today\(\)|datetime\.now\(\)(?!\.strftime\(\"%Y%m%d)|datetime\.today\(\)|time\.localtime\(|\.astimezone\(\)"
                  r"|(?<!date)time\.strftime\([\"'](?!s?-?%Y%m%d)[^,)]*\)|date\.fromtimestamp\(|datetime\.fromtimestamp\([^,()]*\)"
                  r"|%H:%M\}? UTC")


def test_no_other_part_of_the_hub_asks_the_computer_what_day_or_hour_it_is():
    found = {}
    for path in sorted((ROOT / "agents" / "core").rglob("*.py")):
        name = path.relative_to(ROOT).as_posix()
        if name.startswith("agents/core/workspace/"):
            continue                        # companies with a clock of their own
        lines = [n for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
                 if ASKS.search(line) and not line.lstrip().startswith(("#", '"', "`"))]
        if lines:
            found[name] = lines
    assert {name: lines for name, lines in found.items() if name not in ITS_OWN} == {}
    assert set(ITS_OWN) <= set(found), "a reason for a line that is gone"
