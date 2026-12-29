"""Tests for the calendar skill's availability command (H2.2).

Offline, no network: a fake GoogleCalendarPlugin is injected into the skill's
module-level `_plugin` slot. The fake's `list_events` returns the real plugin
wire shape (`ts` + `duration_min`), so these tests exercise the genuine
`google_calendar_provider` wrapper end to end through the skill.

Covers:
  * "am I free at <time>" with a clashing event   → busy
  * "am I free at <time>" with a free time         → free
  * no calendar token                              → graceful "connect" message
  * free-slots listing (no concrete time)          → lists remaining slots
  * the basic time-expression parser
"""

import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

import importlib.util

# Load the skill module directly (skills/ is not a package on sys.path).
_spec = importlib.util.spec_from_file_location(
    "calendar_skill_main", repo_root / "optional-skills" / "calendar" / "main.py"
)
cal = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cal)

TZ = "Europe/Bucharest"
ZONE = ZoneInfo(TZ)


class FakePlugin:
    """Stand-in for GoogleCalendarPlugin in the wire shape the provider expects."""

    def __init__(self, events, access_token="fake-token"):
        self.access_token = access_token
        self._events = events
        self.calls = []

    async def list_events(self, max_results=10, days_ahead=1, include_today=True):
        self.calls.append((max_results, days_ahead))
        return list(self._events)


def _wire_event(start: datetime, duration_min: int) -> dict:
    """One event in the plugin's flattened wire shape (ts + duration_min)."""
    return {
        "ts": start.isoformat(),
        "title": "Busy",
        "duration_min": duration_min,
        "state": "upcoming",
    }


def _inject(events, token="fake-token"):
    cal._plugin = FakePlugin(events, access_token=token)


def _restore():
    cal._plugin = None


@pytest.fixture(autouse=True)
def _clean_plugin():
    _restore()
    yield
    _restore()


# --------------------------------------------------------------------------- #
# parse_when — the basic time-expression parser
# --------------------------------------------------------------------------- #


def test_parse_when_tomorrow_3pm():
    now = datetime(2026, 6, 20, 9, 0, tzinfo=ZONE)
    got = cal.parse_when("am I free tomorrow at 3pm?", now=now, tz=ZONE)
    assert got == datetime(2026, 6, 21, 15, 0, tzinfo=ZONE)


def test_parse_when_romanian_maine_la_15():
    now = datetime(2026, 6, 20, 9, 0, tzinfo=ZONE)
    got = cal.parse_when("sunt liber maine la 15?", now=now, tz=ZONE)
    assert got == datetime(2026, 6, 21, 15, 0, tzinfo=ZONE)


def test_parse_when_today_default_when_no_day_word():
    now = datetime(2026, 6, 20, 9, 0, tzinfo=ZONE)
    got = cal.parse_when("la 18:30", now=now, tz=ZONE)
    assert got == datetime(2026, 6, 20, 18, 30, tzinfo=ZONE)


def test_parse_when_no_hour_returns_none():
    now = datetime(2026, 6, 20, 9, 0, tzinfo=ZONE)
    assert cal.parse_when("cand sunt liber maine?", now=now, tz=ZONE) is None
    assert cal.parse_when("", now=now, tz=ZONE) is None


def test_parse_day_offset():
    assert cal.parse_day_offset("cand sunt liber maine?") == 1
    assert cal.parse_day_offset("free slots today") == 0
    assert cal.parse_day_offset("") == 0


# --------------------------------------------------------------------------- #
# free command — am I free at <time>
# --------------------------------------------------------------------------- #


def _tomorrow_at(hour: int, minute: int = 0) -> datetime:
    """A datetime on the skill's real 'tomorrow' (now+1d), so these tests stay
    deterministic regardless of the wall-clock date they run on."""
    day = (datetime.now(ZONE) + timedelta(days=1)).date()
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=ZONE)


def _tomorrow_stamp(hour: int, minute: int = 0) -> str:
    return _tomorrow_at(hour, minute).strftime("%d %b %H:%M")


async def test_am_i_free_with_clashing_event_is_busy():
    # An event 14:30–15:30 clashes with a "3pm" (15:00) query.
    clash = _tomorrow_at(14, 30)
    _inject([_wire_event(clash, 60)])
    out = await cal.free("am I free tomorrow at 3pm?")
    assert "Nu" in out  # busy
    assert _tomorrow_stamp(15, 0) in out


async def test_am_i_free_with_free_time_is_free():
    # Event 10:00–11:00; a 15:00 query is well clear of it.
    other = _tomorrow_at(10, 0)
    _inject([_wire_event(other, 60)])
    out = await cal.free("am I free tomorrow at 3pm?")
    assert "Da" in out  # free
    assert _tomorrow_stamp(15, 0) in out


async def test_am_i_free_empty_calendar_is_free():
    _inject([])
    out = await cal.free("free tomorrow at 3pm?")
    assert out.startswith("Da")


# --------------------------------------------------------------------------- #
# free command — no token → graceful
# --------------------------------------------------------------------------- #


async def test_no_token_is_graceful():
    _inject([], token="")
    out = await cal.free("am I free tomorrow at 3pm?")
    assert "conectat" in out  # "Google Calendar nu e conectat — ..."
    assert "error" not in out.lower()


# --------------------------------------------------------------------------- #
# free command — free-slots listing (no concrete time)
# --------------------------------------------------------------------------- #


async def test_free_slots_listing_tomorrow():
    # Tomorrow: one event 10:00–12:00 inside 9–18 working hours.
    busy = _tomorrow_at(10, 0)
    _inject([_wire_event(busy, 120)])
    out = await cal.free("cand sunt liber maine?")
    assert out.startswith("Sloturi libere")
    # 9:00–10:00 free before the event; 12:00 onward free after it.
    assert "09:00" in out
    # The 10:00–12:00 block is busy, so no 10:30 slot should appear.
    assert "10:30" not in out


async def test_free_slots_listing_handles_full_day():
    # A wall-to-wall all-day style block leaves no slots tomorrow.
    busy = _tomorrow_at(9, 0)
    _inject([_wire_event(busy, 9 * 60)])  # 09:00–18:00
    out = await cal.free("free slots tomorrow")
    assert "Nu mai ai sloturi libere" in out


# --------------------------------------------------------------------------- #
# handle() dispatch
# --------------------------------------------------------------------------- #


async def test_handle_dispatches_free():
    _inject([])
    out = await cal.handle("free", "tomorrow at 3pm")
    assert out.startswith("Da")


def test_free_is_registered_command():
    assert "free" in cal.get_commands()


# --------------------------------------------------------------------------- #
# after signing in from the HUD — the real plugin, with only Google a fake
# --------------------------------------------------------------------------- #


@pytest.fixture
def google(monkeypatch, tmp_path):
    from agents.core.plugins import oauth
    from tests.google_side import connect_fake_google

    side = connect_fake_google(monkeypatch, tmp_path / "sign-ins")
    (tmp_path / "sign-ins").mkdir()
    side.sign_in = lambda scope: oauth.save_token("google", side.mint(scope))
    return side


async def test_today_free_and_add_event_ask_google_with_the_stored_sign_in(google):
    from tests.google_side import BOTH

    assert "nu e conectat" in await cal.today() and google.asked == []
    google.sign_in(BOTH)
    assert await cal.today() == "Nimic în agenda de azi."
    assert (await cal.free("tomorrow at 3pm")).startswith("Da")
    assert "Eveniment creat" in await cal.add_event("Dentist|2026-06-01T10:00:00|2026-06-01T11:00:00")
    assert [method for host, method, _path, _ in google.asked] == ["GET", "GET", "POST"]
    assert google.used() == ["at-1"] * 3 and google.made[0]["summary"] == "Dentist"


@pytest.fixture
def morning(monkeypatch):
    """07:00 on a day in winter, at the owner's place, for the skill."""
    now = datetime(2026, 1, 20, 7, 0, tzinfo=ZONE)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    monkeypatch.setattr(cal, "datetime", Clock)
    return now


async def test_today_prints_when_each_event_starts_and_leaves_tomorrow_out(google, morning):
    from tests.google_side import BOTH, event

    google.sign_in(BOTH)
    at = lambda day, hour: datetime(2026, 1, day, hour, 30, tzinfo=ZONE)  # noqa: E731
    google.events = [
        event("Conference", at(19, 9), 3 * 24 * 60), event("Birthday", at(20, 0), all_day=True),
        event("nerva check", at(20, 10)),
        event("Call from New York", at(20, 17).astimezone(ZoneInfo("America/New_York"))),
        event("Tomorrow's standup", at(21, 6)), event("Tomorrow, all day", at(21, 0), all_day=True)]
    assert await cal.today() == ("Agenda de azi (4):\n- din 19.01 09:30 Conference\n- toată ziua Birthday\n"
                                 "- 10:30 nerva check\n- 17:30 Call from New York")
    google.events = google.events[-2:]
    assert await cal.today() == "Nimic în agenda de azi."


async def test_a_long_day_says_how_many_events_are_not_listed(google, morning):
    from tests.google_side import BOTH, event

    google.sign_in(BOTH)
    google.events = [event(f"n{i}", morning + timedelta(minutes=10 * i)) for i in range(14)]
    said = await cal.today()
    assert said.startswith("Agenda de azi (14):") and said.endswith("- … și încă 4") and "n9" in said and "n10" not in said


@pytest.mark.parametrize("command", ["today", "free"])
async def test_a_403_from_google_is_not_an_empty_day(google, command):
    import httpx

    from tests.google_side import BOTH, MAIL

    google.sign_in(BOTH)
    google.answer = httpx.Response(403, json={"error": {"code": 403, "errors": [{"reason": "forbidden"}]}})
    said = await getattr(cal, command)()
    assert "Google Calendar nu permite" in said and "Nimic" not in said and "liber" not in said
    # Nor is a sign-in whose calendar box was left unticked, or one that has ended since.
    google.answer = None
    google.sign_in(MAIL)
    assert "nu are permisiunea" in await getattr(cal, command)()
    from agents.core.plugins import oauth

    google.sign_in(BOTH)
    assert "Google" not in await getattr(cal, command)()
    oauth.forget_token("google")
    assert "nu e conectat" in await getattr(cal, command)()


# --------------------------------------------------------------------------- #
# the heartbeat, through the skills as the hub installs and loads them
# --------------------------------------------------------------------------- #


@pytest.fixture
async def installed(monkeypatch, tmp_path, google):
    """The optional skills in the owner's folder, installed and approved as from the HUD."""
    from types import SimpleNamespace

    from agents.core.skills import loader as loader_mod
    from agents.core.skills.approval import SkillApprovalStore
    from agents.core.skills.importer import SkillImporter
    from agents.core.skills.signing import source_snapshot

    target, names = tmp_path / "skills", ("calendar", "email_triage", "health")
    for name in names:
        source = repo_root / "optional-skills" / name
        assert await SkillImporter(str(target)).import_repo_optional(source, name, source_snapshot(source).fingerprint)
    monkeypatch.setattr(loader_mod, "SKILLS_DIR", target)
    monkeypatch.setattr(loader_mod, "_user_skills_dir", lambda: None)
    loader = loader_mod.SkillLoader(approval_store=SkillApprovalStore(tmp_path / "approvals.json"))
    loader.kernel_gate = lambda payload: "grant"
    loader.discover()
    for name in names:
        assert loader.approve_generated_skill(name, loader.pending_skill_fingerprint(name))
    return SimpleNamespace(skills=loader)


def _agent(agent_id, *checklist):
    from agents.core.agent import Agent

    agent = Agent(agent_id, {"name": agent_id, "heartbeat": "1h"})
    agent._heartbeat_config = {"checklist": list(checklist)}
    return agent


async def test_the_heartbeat_reads_the_calendar_and_the_inbox_and_keeps_them_out_of_the_log(installed, google, caplog):
    from tests.google_side import BOTH, event

    google.sign_in(BOTH)
    google.events = [event("nerva check", datetime.now(ZONE))]
    google.mails = [{"id": "m1", "From": "someone@example.test", "Subject": "the subject line"}]
    caplog.set_level("DEBUG")
    said = await _agent("jarvis", "Fetch today calendar agenda", "Perform email triage").run_heartbeat(installed)
    assert "Agenda de azi (1)" in said and "nerva check" in said and "the subject line" in said
    assert "necunoscută" not in said and "not found" not in said and "[FAIL]" not in said
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert "[OK] Fetch today calendar agenda" in logged
    assert "nerva check" not in logged and "the subject line" not in logged and "someone@example.test" not in logged


async def test_the_scheduler_does_not_log_what_the_heartbeat_read(tmp_path, caplog):
    from types import SimpleNamespace

    from agents.core.heartbeat import HeartbeatScheduler

    async def run(_agent_id):
        return "Jarvis heartbeat: [OK] Fetch today calendar agenda: - 10:30 a private title"

    caplog.set_level("DEBUG")
    await HeartbeatScheduler(str(tmp_path))._run_heartbeat("jarvis", SimpleNamespace(run_heartbeat=run))
    assert "private title" not in caplog.text and "jarvis" in caplog.text


async def test_the_health_check_of_a_heartbeat_runs_its_summary(installed, monkeypatch):
    from types import SimpleNamespace

    async def get_summary(days):
        return {"steps": 4200}

    module = installed.skills.skills["Health"].module
    monkeypatch.setattr(module, "_plugin", SimpleNamespace(get_summary=get_summary, answered=True))
    assert "steps: 4200" in await _agent("jarvis", "Check health metrics").run_heartbeat(installed)
    # The health of a database or a business (steve's and athena's shipped lists) is not the owner's.
    said = await _agent("steve", "Check vector store and database health",
                        "Check consultancy pipeline health and recent inbound trends").run_heartbeat(installed)
    assert "steps" not in said and said.count("not run") == 2


@pytest.mark.parametrize("agent_id", ["frigga", "ultron", "howard"])
async def test_an_agent_that_stays_on_this_computer_asks_google_nothing(installed, google, agent_id):
    from tests.google_side import BOTH

    google.sign_in(BOTH)
    said = await _agent(agent_id, "Check unsynced family calendar items for today", "Check inbox").run_heartbeat(installed)
    assert google.asked == [] and said.count("works only on this computer") == 2
