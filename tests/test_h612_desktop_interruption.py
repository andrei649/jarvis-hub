"""H612: the owner takes the desktop in the middle of a plan, and it starts again only from a new one.

Through the hub's own routes, card, worker and kernel, with a drag that really goes on in a thread
while the takeover arrives. The desktop is a pretend one; on a real screen the same is tried by
``scripts/desktop_acceptance.py`` (``.github/workflows/desktop-native.yml`` runs it on Linux,
``h612-desktop-windows-native.yml`` on Windows).
"""
from __future__ import annotations

import asyncio
import importlib.util
import json
import threading
from pathlib import Path

import pytest

from agents.core import desktop_session
from agents.core.desktop_drivers import actions, pointer
from agents.core.routers import multimodal
from tests.test_h307_desktop_driver_actions import ADMIN, FRONT, NOTE, ask, carry_out, desk  # noqa: F401 — fixture
from tests.test_mediate_desktop_and_speak_cards import _approve, hub, screen  # noqa: F401 — fixtures
from tests.test_mediate_owner_approval_kinds import owner  # noqa: F401 — fixture
from tests.test_research_task_mediation import make_queue  # noqa: F401 — fixture
from tests.test_speak_tool import media_env  # noqa: F401 — fixture

IN = {"window": NOTE}
DRAG = ("drag", {"name": "Card", "to": "Tray", **IN, **FRONT})
TYPE = ("type", {"name": "Title", "text": "private words", **IN})
CLICK = ("click", {"name": "Save", **IN})


def rows(answer) -> list[tuple]:
    return [(row["action"], row["status"], row.get("reason")) for row in answer["ran"]]


@pytest.fixture
def session(desk):  # noqa: F811
    return desktop_session.desktop_session()


@pytest.fixture
def paused(desk):  # noqa: F811
    """A drag that waits at its fifth move until it is let on, as a slow program makes it wait."""
    reached, go_on, moves = threading.Event(), threading.Event(), []

    def moved(*at):
        moves.append(at)
        if len(moves) == 6:                        # one to the start, then five on the way
            reached.set()
            go_on.wait(10)

    desk.desk.after["move"] = moved
    yield reached, go_on
    go_on.set()


async def post(rig, path, headers=ADMIN) -> dict:
    return (await asyncio.to_thread(rig.client.post, path, headers=headers)).json()


async def test_taking_over_mid_plan_stops_the_rest_and_releases_the_mouse(desk, session, paused):  # noqa: F811
    reached, go_on = paused
    asked = ask(desk, ("focus", {"name": "Title", **IN, **FRONT}), DRAG, TYPE)
    _approve(desk, asked["task_id"])
    running = asyncio.ensure_future(desk.worker.tick(limit=5))
    assert await asyncio.to_thread(reached.wait, 10)

    now = desk.client.get("/api/desktop/session", headers=ADMIN).json()
    assert (now["state"], now["running"], now["step"], now["steps"], now["action"], now["window"]) == (
        "agent", True, 2, 3, "drag", NOTE)
    assert desk.desk.held == ["left"]
    taking = asyncio.ensure_future(post(desk, "/api/desktop/takeover"))
    while not session.human:
        await asyncio.sleep(0.01)
    go_on.set()
    taken = await taking
    await running

    assert (taken["ok"], taken["released"], taken["state"], taken["running"]) == (True, True, "human", False)
    answer = desk.queue.get(asked["task_id"]).result["result"]
    assert (answer["ok"], answer["reason"]) == (False, "human_control")
    assert rows(answer) == [("focus", "ran", None), ("drag", "failed", "interrupted"), ("type", "not_run", "human_control")]
    # The button was let go, once, and where it had been pressed: not over the tray, and not on the way.
    pressed, released = ([entry for entry in desk.desk.log if entry[0] == kind] for kind in ("press", "release"))
    assert len(pressed) == len(released) == 1 and pressed[0][3] == released[0][3]
    assert desk.desk.held == [] and "type" not in [entry[0] for entry in desk.desk.log]

    # Nothing starts while the owner has it: no card is raised, and not even a look is taken.
    cards, done, looks = len(desk.queue.list()), list(desk.desk.log), []
    desk.desk.window_elements = lambda *_: looks.append(1) or []
    for steps in ([CLICK], [("read", {"query": "Save", **IN})], [("list_windows", {})]):
        refused = ask(desk, *steps)
        assert (refused["ok"], refused["reason"]) == (False, "human_control") and "handed back" in refused["detail"]
    assert len(desk.queue.list()) == cards and desk.desk.log == done and looks == []

    # Handing back resumes nothing. The next plan is a new one, with its own card and its own look.
    del desk.desk.window_elements
    given = await post(desk, "/api/desktop/handback")
    assert given["state"] == "idle"
    await desk.worker.tick(limit=5)
    assert desk.desk.log == done
    order = []
    read, click = desk.desk.window_elements, desk.desk.click
    desk.desk.window_elements = lambda *a: order.append("look") or read(*a)
    desk.desk.click = lambda *a: order.append("click") or click(*a)
    assert (await carry_out(desk, CLICK))["ok"] is True
    assert order == ["look", "look", "click"]            # before the plan, and right before the step


async def test_a_plan_approved_before_the_takeover_does_nothing_when_its_turn_comes(desk, session):  # noqa: F811
    asked = ask(desk, CLICK, TYPE)
    await post(desk, "/api/desktop/takeover")
    _approve(desk, asked["task_id"])
    await desk.worker.tick(limit=5)
    answer = desk.queue.get(asked["task_id"]).result["result"]
    assert answer["reason"] == "human_control" and desk.desk.log == []
    assert rows(answer) == [("click", "not_run", "human_control"), ("type", "not_run", "human_control")]


async def test_a_takeover_outlives_a_restart_and_saying_it_twice_changes_nothing(desk, session, monkeypatch):  # noqa: F811
    first = await post(desk, "/api/desktop/takeover")
    again = await post(desk, "/api/desktop/takeover")
    assert first["since"] == again["since"]
    kept = desk.tmp / "taken.json"
    monkeypatch.setattr(desktop_session, "_session", desktop_session.DesktopSession(kept))      # a new hub
    assert ask(desk, CLICK)["reason"] == "human_control"
    assert desk.client.get("/api/desktop/session", headers=ADMIN).json()["since"] == first["since"]
    kept.write_text("not what was written", encoding="utf-8")                          # a damaged file is no permission
    monkeypatch.setattr(desktop_session, "_session", desktop_session.DesktopSession(kept))
    assert ask(desk, CLICK)["reason"] == "human_control"
    await post(desk, "/api/desktop/handback")
    await post(desk, "/api/desktop/handback")
    assert not kept.exists() and ask(desk, CLICK)["reason"] == "approval_required"


async def test_a_desktop_handed_back_at_once_still_ends_the_plan_that_was_stopped(desk, session, paused):  # noqa: F811
    reached, go_on = paused
    asked = ask(desk, DRAG, TYPE)
    _approve(desk, asked["task_id"])
    running = asyncio.ensure_future(desk.worker.tick(limit=5))
    assert await asyncio.to_thread(reached.wait, 10)
    session.take_over()
    session.hand_back()
    go_on.set()
    await running
    answer = desk.queue.get(asked["task_id"]).result["result"]
    assert rows(answer) == [("drag", "failed", "interrupted"), ("type", "not_run", "human_control")]
    assert session.snapshot()["state"] == "idle"


async def test_a_takeover_between_two_steps_or_during_the_look_stops_there(desk, session):  # noqa: F811
    desk.desk.after["click"] = lambda *_: session.take_over()
    answer = await carry_out(desk, CLICK, TYPE)
    assert rows(answer) == [("click", "ran", None), ("type", "not_run", "human_control")]
    assert answer["reason"] == "human_control" and [entry[0] for entry in desk.desk.log] == ["click"]
    session.hand_back()
    desk.desk.log.clear()
    asked = ask(desk, CLICK, TYPE)
    read = desk.desk.window_elements
    desk.desk.window_elements = lambda *a: session.take_over() and None or read(*a)
    _approve(desk, asked["task_id"])
    await desk.worker.tick(limit=5)
    answer = desk.queue.get(asked["task_id"]).result["result"]
    assert {row[1:] for row in rows(answer)} == {("not_run", "human_control")} and desk.desk.log == []


async def test_a_failed_focus_leaves_what_was_to_be_typed_untried(desk, session):  # noqa: F811
    def lost(*_):
        raise RuntimeError("private window title")

    desk.desk.after["focus"] = lost
    answer = await carry_out(desk, ("focus", {"name": "Title", **IN, **FRONT}), ("key", {"chord": "enter", **IN, **FRONT}), TYPE)
    assert rows(answer) == [("focus", "failed", "desktop_host_failed"), ("key", "not_run", "earlier_step_did_not_succeed"),
                            ("type", "not_run", "earlier_step_did_not_succeed")]
    assert "private window title" not in str(answer)
    # The desktop is free again after a failure.
    desk.desk.after.clear()
    assert session.snapshot()["running"] is False and (await carry_out(desk, CLICK))["ok"] is True


@pytest.mark.parametrize("breaks", ["press", "move"])
async def test_a_drag_that_breaks_half_way_lets_go_of_the_button(desk, session, breaks):  # noqa: F811
    seen = []

    def broken(*what):
        seen.append(what)
        if breaks == "press" or len(seen) == 8:
            raise OSError("the desktop is locked")

    desk.desk.after[breaks] = broken
    answer = await carry_out(desk, DRAG, TYPE)
    assert rows(answer)[0][:2] == ("drag", "failed") and rows(answer)[1][1] == "not_run"
    released = [entry for entry in desk.desk.log if entry[0] == "release"]
    assert desk.desk.held == [] and len(released) == 1 and released[0][3] == desk.desk.windows_open[0]["controls"][3]["place"]


async def test_a_plan_that_is_cancelled_lets_go_before_the_next_one_begins(desk, session, paused):  # noqa: F811
    reached, go_on = paused

    async def yes(*_):
        return True

    from agents.core.kernel import Decision, Verdict

    def grant(_action, capability=None):
        return Decision(Verdict.GRANT, reason="allowed", tier=1)

    running = asyncio.ensure_future(multimodal.execute_desktop_steps(
        None, [{"action": DRAG[0], "args": DRAG[1]}], approver=yes, authorizer=grant))
    assert await asyncio.to_thread(reached.wait, 10)
    running.cancel()
    await asyncio.sleep(0.05)
    assert desk.desk.held == ["left"] and session.snapshot()["running"] is True
    asyncio.get_running_loop().call_later(0.1, go_on.set)
    with pytest.raises(asyncio.CancelledError):
        await running
    assert desk.desk.held == [] and session.snapshot()["running"] is False


async def test_a_program_that_does_not_answer_ends_the_plan_and_keeps_the_desktop_until_it_does(
        desk, session, monkeypatch):  # noqa: F811
    monkeypatch.setattr(actions, "STEP_SECONDS", 0.2)
    monkeypatch.setattr(desktop_session, "WAITS_FOR", 0.1)
    answers = threading.Event()
    desk.desk.after["click"] = lambda *_: answers.wait(10)
    answer = await carry_out(desk, CLICK, TYPE)
    assert rows(answer) == [("click", "failed", "no_answer_in_time"), ("type", "not_run", "earlier_step_did_not_succeed")]
    assert "not known" in answer["ran"][0]["detail"]
    busy = await carry_out(desk, TYPE)
    assert (busy["reason"], rows(busy)) == ("desktop_busy", [("type", "not_run", "desktop_busy")])
    answers.set()
    while session.snapshot()["running"]:
        await asyncio.sleep(0.01)
    desk.desk.after.clear()
    assert (await carry_out(desk, TYPE))["ok"] is True


async def test_two_plans_never_work_at_the_same_time(desk, session, paused):  # noqa: F811
    reached, go_on = paused
    asked = ask(desk, DRAG)
    _approve(desk, asked["task_id"])
    running = asyncio.ensure_future(desk.worker.tick(limit=5))
    assert await asyncio.to_thread(reached.wait, 10)
    reads = []
    desk.desk.windows = lambda: reads.append(list(desk.desk.held)) or []
    second = asyncio.ensure_future(asyncio.to_thread(ask, desk, ("list_windows", {})))
    await asyncio.sleep(0.2)
    assert reads == [] and not second.done()
    go_on.set()
    await running
    assert (await second)["ok"] is True and reads == [[]]


def test_who_has_the_desktop_is_the_owners_to_see_and_to_change(desk, session):  # noqa: F811
    guest = {"X-User-Token": "usr-cards"}
    for method, path in (("GET", "session"), ("POST", "takeover"), ("POST", "handback")):
        assert desk.client.request(method, f"/api/desktop/{path}", headers=guest).status_code in (401, 403)
    assert session.human is False
    assert session.snapshot() == {"state": "idle", "since": None, "running": False, "step": 0, "steps": 0,
                                  "action": "", "window": ""}


async def test_the_state_of_a_running_plan_holds_no_typed_text(desk, session):  # noqa: F811
    seen = []
    desk.desk.after["type"] = lambda *_: seen.append(session.snapshot())
    await carry_out(desk, TYPE)
    assert seen[0]["action"] == "type" and "private words" not in json.dumps(seen)


def test_a_finished_drag_is_let_go_only_at_its_end():
    did = []

    class Mouse:
        def move(self, x, y): did.append((x, y))
        def press(self, *_): did.append("down")
        def release(self, *_): did.append("up")

    work = pointer.PointerWork(Mouse(), sleep=lambda _s: None)
    work.drag((0, 0), (240, 48))
    work.release()                                       # nothing is held any more
    assert did[:2] == [(0, 0), "down"] and did[-2:] == [(240, 48), "up"]
    assert did.count("up") == 1 and len(did) == pointer.DRAG_MOVES + 3


# ── the trial on a real screen ───────────────────────────────────────────────

@pytest.fixture(scope="module")
def trial():
    path = Path(__file__).resolve().parents[1] / "scripts" / "desktop_acceptance.py"
    spec = importlib.util.spec_from_file_location("desktop_acceptance_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_trial_moves_nothing_without_the_grant(trial, monkeypatch, capsys):
    monkeypatch.setattr(trial, "TestWindow", lambda *_: pytest.fail("a window was opened"))
    assert trial.main([]) == 2 and "--grant" in capsys.readouterr().out


async def test_the_trial_plans_nothing_outside_its_own_windows(trial, tmp_path, monkeypatch):
    class Window:
        def __init__(self, title, _folder): self.title = title

    monkeypatch.setattr(trial, "TestWindow", Window)
    monkeypatch.setattr(multimodal, "execute_desktop_steps", lambda *_a, **_k: pytest.fail("a step was carried out"))
    made = trial.Trial(tmp_path)
    for args in ({"name": "Save"}, {"name": "Save", "window": "Mail"}):
        with pytest.raises(ValueError, match="no window of this trial"):
            await made.plan(("click", args))
