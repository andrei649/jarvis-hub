"""What a heartbeat read reaches the owner: once, in the chat he named, never in the night or under the
emergency stop, and always on the page Heartbeats.

The shipped personas and skills, the real installer, loader, agent, scheduler, routes, settings and channel
manager. Google, the weather, the news and the Telegram transport are stand-ins.
"""
from __future__ import annotations

import asyncio
import shutil
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi import FastAPI

from agents.core import agent_overrides, estop, settings_db
from agents.core.agent import Agent
from agents.core.heartbeat import HeartbeatScheduler, HubScheduler
from agents.core.plugins import oauth
from agents.core.plugins.news import NewsPlugin
from agents.core.routers import heartbeat as heartbeat_routes
from agents.core.routers._deps import admin_guard
from agents.core.skills import loader as loader_mod
from agents.core.skills.approval import SkillApprovalStore
from agents.core.skills.importer import SkillImporter
from agents.core.skills.signing import source_snapshot
from tests.google_side import BOTH, connect_fake_google, event
from tests.h062_fixture import OWNER_CHAT
from tests.test_h115_proactive_delivery import on_record, rig  # noqa: F401

pytestmark = pytest.mark.asyncio
ROOT = Path(__file__).resolve().parent.parent
TITLE, SENDER, SUBJECT = "Dentist at the harbour", "someone@example.test", "The invoice of the roof"
TO_TELEGRAM = {"autonomy.heartbeat_channels": ["telegram"], "channels.directory": {}}
OWN_CHAT = {"chat_id": OWNER_CHAT}


@pytest.fixture(scope="module")
def personas(tmp_path_factory):
    """The shipped HEARTBEAT files, without an owner's overlay beside them."""
    folder = tmp_path_factory.mktemp("agents")
    for source in sorted((ROOT / "agents").glob("*/HEARTBEAT.md")):
        (folder / source.parent.name).mkdir()
        shutil.copy(source, folder / source.parent.name)
    return folder


@pytest.fixture(scope="module")
def skills(tmp_path_factory):
    """A copy of ``skills/``, and the calendar and mail skills installed and approved as from the page Skills."""
    target = tmp_path_factory.mktemp("installed") / "skills"
    shutil.copytree(ROOT / "skills", target, ignore=shutil.ignore_patterns("__pycache__"))
    for name in ("calendar", "email_triage"):
        source = ROOT / "optional-skills" / name
        assert asyncio.run(SkillImporter(str(target)).import_repo_optional(source, name, source_snapshot(source).fingerprint))
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(loader_mod, "SKILLS_DIR", target)
        patch.setattr(loader_mod, "_user_skills_dir", lambda: None)
        loader = loader_mod.SkillLoader(approval_store=SkillApprovalStore(target.parent / "approvals.json"))
        loader.kernel_gate = lambda payload: "grant"
        loader.discover()
        for name in ("calendar", "email_triage"):
            assert loader.approve_generated_skill(name, loader.pending_skill_fingerprint(name))
        yield loader


def module_of(skills, folder):
    return next(skill for skill in skills.skills.values() if skill.path.name == folder).module


@pytest.fixture
def desk(rig, skills, personas, tmp_path, monkeypatch):  # noqa: F811
    """``desk(settings, agent, quiet=…)`` → a hub on the shipped personas, with one agent that is due."""
    (tmp_path / "sign-ins").mkdir()
    google = connect_fake_google(monkeypatch, tmp_path / "sign-ins")
    monkeypatch.setattr(module_of(skills, "calendar"), "_plugin", None)
    monkeypatch.setattr(module_of(skills, "email_triage"), "_gmail", None)

    async def weather(_place):
        return "Home: +4°C, Fog"

    async def headlines(limit):
        return [{"title": "A headline"}]

    monkeypatch.setattr(module_of(skills, "brief"), "_weather", SimpleNamespace(get_weather=weather))
    monkeypatch.setattr(module_of(skills, "brief"), "_news", SimpleNamespace(get_headlines=headlines))
    monkeypatch.setattr(agent_overrides, "is_on", lambda *_a: True)
    google.events = [event(TITLE, datetime.now(ZoneInfo("Europe/Bucharest")))]
    google.mails = [{"id": "m1", "From": SENDER, "Subject": SUBJECT}]

    def start(settings, agent_id="jarvis", *, quiet=lambda: False, signed_in=True):
        if signed_in:
            oauth.save_token("google", google.mint(BOTH))
        orch, telegram, _jobs = rig(settings, quiet=quiet)
        agent = Agent(agent_id, {"name": agent_id.title(), "heartbeat": "1h"})
        orch.skills, orch.agents = skills, {agent_id: agent}
        orch.heartbeat_scheduler = HeartbeatScheduler(str(personas))
        orch.heartbeat_scheduler.load_all()
        monkeypatch.setattr(heartbeat_routes, "get_orch", lambda: orch)
        app = FastAPI()
        app.include_router(heartbeat_routes.router)
        app.dependency_overrides[admin_guard] = lambda: None        # the guard itself: tests/test_route_auth_matrix.py
        page = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://hub")

        async def last():
            return (await page.get("/heartbeat/last")).json()["rounds"].get(agent_id)

        return SimpleNamespace(orch=orch, telegram=telegram, page=page, google=google, last=last,
                               due=lambda: orch.heartbeat_scheduler._run_heartbeat(agent_id, orch))

    return start


async def test_one_round_of_jarvis_sends_one_message_with_the_event_to_the_owner_and_logs_neither_title_nor_sender(desk, caplog):
    caplog.set_level("DEBUG")
    hub = desk({**TO_TELEGRAM, "autonomy.heartbeat_weather_news": True})
    assert await hub.due() is None
    [(text, where)] = hub.telegram.sent
    assert where == OWN_CHAT and TITLE in text and SUBJECT in text and "Home: +4°C, Fog" in text and "A headline" in text
    assert "not found" not in text and "not run" not in text and "necunoscută" not in text
    [row] = [row for row in on_record(hub.orch) if row["source"] == "heartbeat:jarvis"]
    assert row["delivered"] is True and TITLE not in str(row)
    assert not [private for private in (TITLE, SENDER, SUBJECT) if private in caplog.text]
    kept = await hub.last()
    assert (kept["status"], kept["delivery"], kept["problems"]) == ("executed", "sent", [])
    assert TITLE in kept["result"] and datetime.fromisoformat(kept["at"]).tzinfo is not None


async def test_an_agent_that_is_silent_by_default_sends_nothing_and_its_round_is_on_the_page(desk):
    hub = desk({**TO_TELEGRAM, "autonomy.heartbeat_weather_news": True}, "friday")
    assert hub.orch.heartbeat_scheduler._heartbeat_configs["friday"]["silent_by_default"] is True, "as shipped"
    assert await hub.due() is None and hub.telegram.sent == [] and on_record(hub.orch) == []
    kept = await hub.last()
    assert kept["delivery"] == "" and "A headline" in kept["result"]


async def test_a_round_in_quiet_hours_sends_nothing_and_says_so_on_the_page(desk):
    hub = desk(TO_TELEGRAM, quiet=lambda: True)
    assert await hub.due() is None and hub.telegram.sent == [] and on_record(hub.orch) == []
    kept = await hub.last()
    assert (kept["status"], kept["delivery"]) == ("executed", "quiet") and TITLE in kept["result"]


async def test_the_owners_own_quiet_hours_are_the_ones_that_count(desk, monkeypatch):
    hub = desk({**TO_TELEGRAM, "ambient.quiet_hours_start": 9, "ambient.quiet_hours_end": 12}, quiet=None)
    clock = {"hour": 9}                                             # UTC+2 in January: 11:00 for the owner
    monkeypatch.setattr(hub.orch.jobs, "_now", lambda: datetime(2026, 1, 20, clock["hour"], tzinfo=UTC).timestamp())
    await hub.due()
    assert hub.telegram.sent == []
    clock["hour"] = 10
    await hub.due()
    assert len(hub.telegram.sent) == 1


async def test_the_night_counts_also_in_a_hub_whose_jobs_could_not_be_opened(desk):
    hub = desk(TO_TELEGRAM)
    hub.orch.jobs = None                                            # the jobs' database could not be opened
    settings_db.put_category("ambient", {"quiet_hours_start": 0, "quiet_hours_end": 12})
    settings_db.put_category("general", {"timezone": "UTC" if datetime.now(UTC).hour < 12 else "Etc/GMT-12"})
    hub.orch.load_runtime_settings()
    await hub.due()
    assert hub.telegram.sent == [] and (await hub.last())["delivery"] == "quiet"


async def test_under_the_emergency_stop_no_check_runs_and_nothing_is_sent(desk):
    hub = desk(TO_TELEGRAM)
    estop.engage("test")
    assert await hub.due() == {"_scheduler_status": "skipped"}
    assert hub.telegram.sent == [] and hub.google.asked == []
    assert (await hub.last())["status"] == "skipped"


async def test_a_stop_that_is_pressed_during_the_round_holds_the_message_back(desk, monkeypatch):
    hub = desk(TO_TELEGRAM)
    run = hub.orch.run_heartbeat

    async def pressed_meanwhile(agent_id):
        said = await run(agent_id)
        estop.engage("test")
        return said

    monkeypatch.setattr(hub.orch, "run_heartbeat", pressed_meanwhile)
    await hub.due()
    assert hub.telegram.sent == []
    kept = await hub.last()
    assert kept["delivery"] == "stopped" and TITLE in kept["result"]


async def test_a_profile_that_named_no_place_and_a_hub_without_an_owner_chat_stay_silent(desk):
    before = desk({"channels.directory": {}})
    assert await before.due() is None and before.telegram.sent == [] and (await before.last())["delivery"] == ""
    nobody = desk({**TO_TELEGRAM, "autonomy.owner_chat_id": ""})
    assert await nobody.due() == {"_scheduler_status": "failed"} and nobody.telegram.sent == []
    kept = await nobody.last()
    assert kept["delivery"] == "failed" and "autonomy.owner_chat_id" in kept["problems"][0]


async def test_a_service_that_was_not_asked_is_not_called_done_and_sends_no_message(desk):
    hub = desk(TO_TELEGRAM, signed_in=False)
    assert await hub.due() is None and hub.telegram.sent == []
    said = (await hub.last())["result"]
    assert "[OK]" not in said and "[SKIP] Fetch today calendar agenda: Google Calendar nu e conectat" in said
    assert "[SKIP] Perform email triage" in said


async def down(*_a, **_k):
    raise RuntimeError("no route")


def news_that_is_down():
    """The real plugin: it answers with a row that says why there is no headline."""
    plugin = NewsPlugin()
    plugin.client = SimpleNamespace(get=down)
    return plugin


async def test_a_weather_and_a_news_service_that_are_both_down_are_not_called_done_and_send_nothing(desk, skills, monkeypatch):
    hub = desk({**TO_TELEGRAM, "autonomy.heartbeat_weather_news": True}, signed_in=False)
    monkeypatch.setattr(module_of(skills, "brief"), "_weather", SimpleNamespace(get_weather=down))
    monkeypatch.setattr(module_of(skills, "brief"), "_news", news_that_is_down())
    await hub.due()
    said = (await hub.last())["result"]
    assert "[OK]" not in said and "News unavailable: no route" in said and hub.telegram.sent == []


@pytest.mark.parametrize("silent", ["weather", "news"])
async def test_the_check_of_the_one_service_that_is_down_is_not_done_and_the_other_is(desk, skills, monkeypatch, silent):
    hub = desk({**TO_TELEGRAM, "autonomy.heartbeat_weather_news": True})
    if silent == "weather":
        monkeypatch.setattr(module_of(skills, "brief"), "_weather", SimpleNamespace(get_weather=down))
    else:
        monkeypatch.setattr(module_of(skills, "brief"), "_news", news_that_is_down())
    await hub.due()
    said, [(text, _where)] = (await hub.last())["result"], hub.telegram.sent
    done = {"weather": "[SKIP] Fetch weather for the home city: Vreme: indisponibilă; [OK] Fetch top 5 news headlines: ",
            "news": "[SKIP] Fetch top 5 news headlines: Știri: indisponibile (News unavailable: no route)"}[silent]
    assert done in said and "[OK] Synthesize morning brief report: answered with an item above it" in said
    assert ("A headline" if silent == "weather" else "Home: +4°C, Fog") in text and text.count("Brief de dimineață") == 1


async def test_what_the_rounds_read_is_for_the_owner_only_and_not_in_the_open_status(desk):
    hub = desk(TO_TELEGRAM)
    assert (await hub.page.post("/heartbeat/jarvis/run")).json()["status"] == "executed"
    assert TITLE in (await hub.last())["result"], "one that is run by hand is the last round too"
    assert TITLE not in (await hub.page.get("/heartbeat/status")).text
    route = next(r for r in heartbeat_routes.router.routes if r.path == "/heartbeat/last")
    assert admin_guard in [d.dependency for d in route.dependencies]


async def test_the_page_is_told_when_each_heartbeat_runs_next_on_the_owners_clock_and_which_are_stopped(desk):
    hub = desk({"general.timezone": "America/New_York"})
    beats = hub.orch.heartbeat_scheduler
    beats.scheduler = HubScheduler(timezone="UTC")                  # a hub in a container
    beats.start(None)
    try:
        async def rows(of="heartbeats"):
            return {row["agent_id"]: row for row in (await hub.page.get("/heartbeat/status")).json()[of]}

        due = datetime.fromisoformat((await rows())["jarvis"]["next_run"])
        assert due.astimezone(ZoneInfo("America/New_York")).strftime("%H:%M") == "07:00"
        assert (await hub.page.post("/heartbeat/jarvis/stop")).status_code == 200
        assert "jarvis" not in await rows(), "the classic page and the phone count these as scheduled"
        stopped = (await rows("stopped"))["jarvis"]
        assert stopped == {"agent_id": "jarvis", "next_run": None, "trigger": "cron:0 7 * * *"}, "it can be started again"
        assert (await hub.page.post("/heartbeat/jarvis/start")).status_code == 200
        assert "jarvis" not in await rows("stopped")
        due = datetime.fromisoformat((await rows())["jarvis"]["next_run"])
        assert due.astimezone(ZoneInfo("America/New_York")).strftime("%H:%M") == "07:00"
    finally:
        beats.stop()
