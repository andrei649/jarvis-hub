"""Small faults that reviews met beside browser plans, desktop plans and the media director.

Each is driven where a person meets it: an approved plan through its card and the worker, a stored
password through the browser's own routes, and what plays on a device as a guest reads it.
"""

from __future__ import annotations

from contextvars import Context
from types import SimpleNamespace

import pytest

from agents.core import session_access
from agents.core.autonomy_coordinator import AutonomyCoordinator
from agents.core.kernel.binding import make_action_kernel
from agents.core.kernel.budget import LoopDetector
from agents.core.media_director import MediaSession
from tests.support.attached_browser import HOST, Controller, browser_hub
from tests.test_mediate_desktop_and_speak_cards import _approve, hub, screen  # noqa: F401 — fixtures
from tests.test_mediate_owner_approval_kinds import ADMIN, owner  # noqa: F401 — fixture
from tests.test_research_task_mediation import make_queue  # noqa: F401 — fixture
from tests.test_speak_tool import media_env  # noqa: F401 — fixture

CLICK = {"action": "click", "args": {"name": "Save"}}


# ── a long approved plan and the loop breaker ────────────────────────────────────────────


async def _desktop_plan(hub, steps):  # noqa: F811
    asked = hub.client.post("/api/desktop/run", headers=ADMIN, json={"steps": steps}).json()
    assert asked.get("reason") == "approval_required", asked
    _approve(hub, asked["task_id"])
    await hub.worker.tick(limit=5)
    return hub.queue.get(asked["task_id"]).result["result"]


@pytest.fixture
def breaker(hub):  # noqa: F811
    """The hub wired again as it boots, with the loop breaker its action kernel has there."""
    hub.orch.loop_detector = LoopDetector()
    hub.worker.executor = AutonomyCoordinator(hub.orch).build_executor().execute
    return hub.orch.loop_detector


async def test_an_approved_desktop_plan_of_a_hundred_steps_runs_whole_and_leaves_the_breaker_closed(hub, screen, breaker):  # noqa: F811
    answer = await _desktop_plan(hub, [CLICK] * 100)
    assert [row["status"] for row in answer["ran"]] == ["ran"] * 100 and answer["ok"] is True
    assert [name for name, _args in screen.calls].count("click") == 100
    assert breaker.tripped is False
    # The next plan is another request, and it is carried out too.
    assert (await _desktop_plan(hub, [CLICK]))["ok"] is True


async def test_a_breaker_that_opens_during_a_plan_still_stops_it(hub, screen, breaker):  # noqa: F811
    perform, clicks = screen.perform, []

    async def loops(action, args):
        clicks.append(action)
        if clicks.count("click") == 3:             # meanwhile something else in the hub runs away
            Context().run(lambda: [breaker.record("another.kind") for _ in range(breaker.max_repeats + 1)])
        return await perform(action, args)

    screen.perform = loops
    answer = await _desktop_plan(hub, [CLICK] * 5)
    assert [row["status"] for row in answer["ran"]] == ["ran"] * 3 + ["blocked", "not_run"]
    assert "loop circuit breaker" in answer["ran"][3]["reason"]


async def test_many_approved_desktop_plans_in_a_minute_are_still_counted(hub, screen, breaker):  # noqa: F811
    for _ in range(3):
        assert (await _desktop_plan(hub, [CLICK] * 2))["ok"] is True
    seen = [kind for (kind, _caller), _at in breaker._events]
    assert seen.count("desktop.step") == 3            # one for each plan, none for its second step


async def test_an_approved_browser_plan_of_twenty_steps_runs_whole_and_leaves_the_breaker_closed(tmp_path, monkeypatch):
    from tests.test_task_mediation_evidence import _signer

    async with browser_hub(tmp_path, monkeypatch, f"http://{HOST}:45678", serve=False) as rig, Controller(rig) as browser:
        rig.orch.loop_detector = LoopDetector()
        rig.worker.bind_mediation(make_action_kernel(rig.orch, loop_detector=rig.orch.loop_detector), _signer())
        steps = [{"action": "click", "selector": "#go"}] * 20
        asked = await rig.ask(steps, browser="work")
        assert asked["reason"] == "approval_required", asked
        result = await (await rig.accept(asked["task_id"]))
        assert result["ok"] is True, result
        assert browser.done == ["click"] * 20
        assert rig.orch.loop_detector.tripped is False


# ── what plays on a device, as a guest reads it ──────────────────────────────────────────

GUEST = {"X-User-Token": "usr-cards"}
PRIVATE, SHARED = "/films/the-surprise.mp4", "/music/kitchen.mp3"


def _plays(value, privacy, previous=None, device="kitchen"):
    return MediaSession(device_id=device, content={"type": "local", "value": value, "title": value}, mode="play",
                        privacy=privacy, started_at=1.0, previous=previous and {**previous.to_dict(), "previous": None})


@pytest.fixture
def house(media_env, monkeypatch):  # noqa: F811
    """The hub's pages behind their real sign-in, with an owner token and a guest's token."""
    from fastapi.testclient import TestClient

    from agents import web
    from agents.core.orchestrator import Orchestrator

    monkeypatch.setattr(web, "ADMIN_TOKEN", ADMIN["X-Admin-Token"])
    monkeypatch.setattr(web, "USER_TOKEN", GUEST["X-User-Token"])
    monkeypatch.setattr(web, "orch", Orchestrator.__new__(Orchestrator))       # who may read asks for no more of it
    monkeypatch.setattr(web.app, "dependency_overrides", {})
    return SimpleNamespace(client=TestClient(web.app), orch=web.orch, board=media_env.director.sessions)


def _board(house, headers):
    answer = house.client.get("/api/media/session", headers=headers)
    assert answer.status_code == 200, answer.text
    return answer.json()["sessions"][0], answer.text


@pytest.mark.parametrize("now, before", [("private", None), ("private", "household"), ("private", "private")])
def test_a_guest_is_not_shown_what_the_owner_marked_private(house, now, before):
    house.board.set(_plays(PRIVATE, now, before and _plays(PRIVATE, before)))
    row, text = _board(house, GUEST)
    assert "surprise" not in text
    assert (row["device_id"], row["state"], row["privacy"], row["content"]["value"]) == ("kitchen", "playing", "private", "")
    assert _board(house, ADMIN)[0] == house.board.list()[0]                # the owner reads all of it


def test_a_guest_reads_what_the_house_hears_without_the_private_content_it_cut_into(house):
    house.board.set(_plays(SHARED, "household", _plays(PRIVATE, "private")))
    row, text = _board(house, GUEST)
    assert row["content"]["value"] == SHARED and "surprise" not in text
    house.board.set(_plays(SHARED, "ambient", _plays(SHARED, "household")))
    assert _board(house, GUEST)[0] == house.board.list()[0]


def test_where_guests_share_the_owners_conversations_they_read_the_board_as_the_owner_does(house, monkeypatch):
    house.board.set(_plays(PRIVATE, "private"))
    monkeypatch.setattr(house.orch, "get_setting", lambda key, default=None: (
        session_access.SHARED if key == session_access.SETTING else default))
    assert _board(house, GUEST)[0]["content"]["value"] == PRIVATE
