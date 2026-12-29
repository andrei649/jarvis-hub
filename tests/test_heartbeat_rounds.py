"""What an agent's heartbeat finds: its checks run the skills Nerva ships, what did not run says why, and the
answer reaches the owner on the page and, where the owner asked for it, in a chat.

The real skill loader over the shipped skills, the real agent, scheduler, routes, settings and channel
manager. Only the weather, the news and the Telegram transport are stand-ins.
"""
from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from agents.core import agent_overrides, settings_db
from agents.core.agent import Agent
from agents.core.heartbeat import HeartbeatScheduler
from agents.core.routers import heartbeat as heartbeat_routes
from agents.core.routers._deps import admin_guard
from agents.core.skills.approval import SkillApprovalStore
from agents.core.skills.loader import SkillLoader
from tests.test_h115_proactive_delivery import AT_HOME, IN_FAMILY, on_record, rig  # noqa: F401

pytestmark = pytest.mark.asyncio
ONLINE = {"autonomy.heartbeat_weather_news": True}


@pytest.fixture(scope="module")
def shipped(tmp_path_factory):
    loader = SkillLoader(approval_store=SkillApprovalStore(tmp_path_factory.mktemp("skills") / "approvals.json"))
    loader.kernel_gate = lambda payload: "grant"
    loader.discover()
    return loader


@pytest.fixture
def desk(rig, shipped, tmp_path, monkeypatch):  # noqa: F811
    """``desk(settings, agent, *checklist, **front)`` → a hub with that heartbeat, and what was asked outside."""
    asked = []

    async def weather(place):
        asked.append(("wttr.in", place))
        return "Home: +4°C, Fog"

    async def headlines(limit):
        asked.append(("news", limit))
        return [{"title": "A headline"}]

    module = next(skill for skill in shipped.skills.values() if skill.path.name == "brief").module
    monkeypatch.setattr(module, "_weather", SimpleNamespace(get_weather=weather))
    monkeypatch.setattr(module, "_news", SimpleNamespace(get_headlines=headlines))
    monkeypatch.setattr(agent_overrides, "is_on", lambda *_a: True)

    def start(settings, agent_id, *checklist, silent=False):
        orch, telegram, _jobs = rig(settings)
        agent = Agent(agent_id, {"name": agent_id.title(), "heartbeat": "1h"})
        orch.skills, orch.agents = shipped, {agent_id: agent}
        folder = tmp_path / "agents" / agent_id
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "HEARTBEAT.md").write_text(
            f"---\nagent: {agent_id}\ncadence: cron:0 7 * * *\nsilent_by_default: {str(silent).lower()}\nchecklist:\n"
            + "".join(f"  - {item}\n" for item in checklist) + "---\n", encoding="utf-8")
        orch.heartbeat_scheduler = HeartbeatScheduler(str(tmp_path / "agents"))
        orch.heartbeat_scheduler.load_all()
        monkeypatch.setattr(heartbeat_routes, "get_orch", lambda: orch)
        app = FastAPI()
        app.include_router(heartbeat_routes.router)
        app.dependency_overrides[admin_guard] = lambda: None
        page = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://hub")
        return SimpleNamespace(
            orch=orch, telegram=telegram, asked=asked, now=lambda: page.post(f"/heartbeat/{agent_id}/run"),
            due=lambda: orch.heartbeat_scheduler._run_heartbeat(agent_id, orch))

    return start


async def test_each_check_runs_the_skill_that_nerva_ships_for_it(desk):
    hub = desk(ONLINE, "jarvis", "Fetch weather for the home city", "Fetch top 5 news headlines", "Synthesize morning brief",
               "Perform system status check", "Run security scan")
    said = (await hub.now()).json()
    assert said["status"] == "executed" and "not found" not in said["result"] and "[SKIP]" not in said["result"]
    assert "Home: +4°C, Fog" in said["result"] and "A headline" in said["result"]
    assert "CPU" in said["result"] and "Security status" in said["result"], said["result"]
    assert hub.asked == [("wttr.in", ""), ("news", 5)], "three checks of one round, one look"
    assert said["result"].count("answered with an item above it") == 2


async def test_the_weather_and_the_news_are_asked_only_when_the_owner_allows_it(desk):
    hub = desk({}, "friday", "Fetch weather for the home city", "Fetch top 5 news headlines")
    said = (await hub.now()).json()["result"]
    assert hub.asked == [] and said.count("[SKIP]") == 2 and "autonomy.heartbeat_weather_news allows it" in said
    settings_db.put_category("autonomy", {"heartbeat_weather_news": True})       # the way out that is named
    hub.orch.load_runtime_settings()
    assert "Home: +4°C" in (await hub.now()).json()["result"]


@pytest.mark.parametrize("agent_id", ["frigga", "ultron", "howard"])
async def test_an_agent_of_this_computer_asks_no_weather_service_and_sends_nothing(desk, agent_id):
    hub = desk({**ONLINE, "autonomy.heartbeat_channels": ["telegram"]}, agent_id,
               "Synthesize morning brief", "Fetch weather", "Run security scan")
    said = (await hub.now()).json()["result"]
    assert hub.asked == [] and said.count("works only on this computer") == 2 and "Security status" in said
    assert await hub.due() is None and hub.telegram.sent == []


async def test_a_check_nerva_does_not_have_is_not_called_done(desk):
    hub = desk({**ONLINE, "autonomy.heartbeat_channels": ["telegram"]}, "athena", "Scan regional MarTech leadership roles",
               "Score morning readiness for the daily brief", "Check vector store and database health", "Read the newsletter")
    said = (await hub.now()).json()["result"]
    assert "[OK]" not in said and said.count("[SKIP]") == 4 and "executed" not in said
    assert await hub.due() is None and hub.telegram.sent == [] and hub.asked == [], "nothing was found, so nothing is sent"


async def test_what_a_round_found_goes_to_the_places_the_owner_names_and_to_none_as_shipped(desk):
    checks = ("Fetch weather for the home city", "Check quarterly objective drift")
    hub = desk(ONLINE, "jarvis", *checks)
    assert await hub.due() is None and hub.telegram.sent == []
    settings_db.put_category("autonomy", {"heartbeat_channels": ["telegram", "#family"]})
    hub.orch.load_runtime_settings()
    assert await hub.due() is None
    assert [where for _text, where in hub.telegram.sent] == [AT_HOME, IN_FAMILY]
    text = hub.telegram.sent[0][0]
    assert text.startswith("Jarvis:") and "Home: +4°C, Fog" in text and "objective drift" not in text and "[OK]" not in text
    assert [(row["source"], row["delivered"]) for row in on_record(hub.orch)][-2:] == [("heartbeat:jarvis", True)] * 2
    hub.telegram.sent.clear()
    assert (await hub.now()).json()["result"] and hub.telegram.sent == [], "one that is run by hand answers on the page"


async def test_a_silent_heartbeat_sends_nothing_and_a_place_that_refuses_is_a_failed_run(desk):
    places = {**ONLINE, "autonomy.heartbeat_channels": ["#gone"]}
    quiet = desk(places, "friday", "Fetch weather", silent=True)
    assert await quiet.due() is None and quiet.telegram.sent == [] and quiet.asked
    loud = desk(places, "jarvis", "Fetch weather")
    assert await loud.due() == {"_scheduler_status": "failed"} and loud.telegram.sent == []


async def test_what_the_checks_read_is_not_in_the_log(desk, caplog):
    caplog.set_level("DEBUG")
    hub = desk(ONLINE, "jarvis", "Fetch weather", "Perform system status check")
    assert "CPU" in (await hub.now()).json()["result"]
    assert "+4°C" not in caplog.text and "CPU" not in "\n".join(
        record.getMessage() for record in caplog.records if "heartbeat" in record.getMessage().lower())


async def test_a_round_that_is_stopped_or_breaks_says_so_on_the_page(desk, monkeypatch):
    from agents.core import estop

    hub = desk({}, "jarvis", "Run security scan")
    monkeypatch.setattr(estop, "check_paused", lambda *_a: True)
    assert (await hub.now()).json() == {"agent_id": "jarvis", "status": "skipped", "result": ""}
    monkeypatch.setattr(estop, "check_paused", lambda *_a: False)

    async def breaks(_agent_id):
        raise RuntimeError("no")

    monkeypatch.setattr(hub.orch, "run_heartbeat", breaks)
    assert (await hub.now()).json()["status"] == "failed"


@pytest.mark.parametrize("value", [["#a b"], ["telegram", "telegram"], "telegram", ["pager"]])
async def test_a_place_that_cannot_exist_is_refused_by_its_own_name(value):
    [problem] = settings_db.validate_category("autonomy", {"heartbeat_channels": value})
    assert "heartbeat_channels" in problem
