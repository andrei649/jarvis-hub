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
from agents.core.autonomy.jobs import JobRunner, JobStore, schedule_trigger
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


def test_a_time_limit_is_told_on_that_clock(abroad):
    """The approval page, its card in the chat, a goal's card and a job that runs once: none says UTC."""
    from agents.core.autonomy import approval_contract, goal_intake, inbox, jobs

    limit = datetime.fromtimestamp(SECOND_HALF_THREE, UTC).isoformat()
    waiting = {"state": "pending", "expires_at": limit}
    assert approval_contract.expiry_text(waiting, now=SECOND_HALF_THREE - 2 * HOUR).startswith("Expires 2026-10-25 03:30 (2 h")
    assert approval_contract.expiry_text(waiting, now=SECOND_HALF_THREE + 1) == (
        "Expired 2026-10-25 03:30 without an answer: it did not run.")
    card = inbox.build_decision_card({"id": 7, "title": "t", "payload": {}, "approval_deadline_at": limit})
    assert "_Expiră:_ 25.10.2026 03:30. Fără răspuns, nu rulează." in card["text"]
    draft = goal_intake.draft_from_text("Write the report\nscope: fs.rename", now=AFTER_THE_JUMP - goal_intake.DEFAULT_DEADLINE_SECONDS)
    assert "deadline 2027-03-28 04:30" in "\n".join(goal_intake.card_lines(draft))
    once = SimpleNamespace(cron=f"{jobs.ONE_SHOT_PREFIX}2026-10-25T07:00:00+00:00", schedule_text="mâine la 9")
    assert jobs.arm_confirmation(once, None) == "mâine la 9: runs once at 2026-10-25 09:00"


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
                           autonomy_level="ask", origin="generated", attempts=1, result={}, decided_by="owner", decision="approve",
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
}
#: Hours, days and local text, and an hour told in UTC; a stamp such as 20261025T013000 only names a file.
ASKS = re.compile(r"date\.today\(\)|datetime\.now\(\)(?!\.strftime\(\"%Y%m%d)|datetime\.today\(\)|time\.localtime\(|\.astimezone\(\)"
                  r"|(?<!date)time\.strftime\([\"'](?!s?-?%Y%m%d)[^,)]*\)|date\.fromtimestamp\(|datetime\.fromtimestamp\([^,()]*\)"
                  r"|%H:%M\}? UTC")


def test_no_other_part_of_the_hub_asks_the_computer_what_day_or_hour_it_is():
    found = {}
    for path in sorted((ROOT / "agents" / "core").rglob("*.py")):
        name = path.relative_to(ROOT).as_posix()
        if name.startswith(("agents/core/kanban/upstream/", "agents/core/kanban/cli_upstream/", "agents/core/workspace/")):
            continue                        # adopted code, wrapped by the hub's own; companies with a clock of their own
        lines = [n for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
                 if ASKS.search(line) and not line.lstrip().startswith(("#", '"', "`"))]
        if lines:
            found[name] = lines
    assert {name: lines for name, lines in found.items() if name not in ITS_OWN} == {}
    assert set(ITS_OWN) <= set(found), "a reason for a line that is gone"
