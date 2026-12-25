"""H484 — a stricter approval mode is forced from above, at every check, as the store has it now.

One real hub (its own settings store, queue, worker, kernel and rooms). "Another process" is
a write that never touches this hub's objects; the first test makes it from a real second one.

* every decision re-reads the stored mode, the overrides and the floors: an edit from another
  process binds the next action, not the next coordinator tick;
* a managed policy (``autonomy.mode_floor``, or a pinned ``autonomy.mode``) and a room's policy
  (``autonomy.room_modes``) raise the mode for whoever they cover; nothing the owner, an agent
  override or another room says asks less;
* work a machine approved before the floor was raised goes back to the owner instead of running.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from agents.core import managed_scope, settings_db
from agents.core.autonomy import mode as mode_module
from agents.core.commands import Principal
from agents.core.kernel import Action, Verdict, authorize
from agents.core.routers import autonomy as autonomy_routes
from agents.core.routers import rooms as room_routes
from agents.core.routers._deps import admin_guard, user_guard

ROOT = Path(__file__).resolve().parents[1]
OWNER = Principal(channel="web", sender="owner", admin=True)


class _Audit:
    def __init__(self):
        self.events = []

    def log(self, event):
        self.events.append(event)

    def rows(self):
        return [event.content_preview for event in self.events]


@pytest.fixture(scope="module")
def hub(tmp_path_factory):
    """One booted orchestrator for the file; each test starts from an empty dial."""
    from agents.core.config import JarvisConfig
    from agents.core.orchestrator import Orchestrator
    from agents.core.rooms import RoomStore

    home = tmp_path_factory.mktemp("h484-floor")
    patch = pytest.MonkeyPatch()
    patch.setattr(settings_db, "DB_PATH", home / "settings.db")
    patch.setattr(settings_db, "_initialized", False)
    patch.setattr(settings_db, "_wal_set", False)
    patch.setenv("JARVIS_HOME", str(home))
    patch.setenv("JARVIS_TESTING", "1")
    orch = Orchestrator(JarvisConfig())
    orch.load_runtime_settings()
    orch.autonomy_queue.initialize()
    orch.rooms = RoomStore(home / "rooms.json")
    orch.home = home
    yield orch
    asyncio.run(orch.aclose())
    patch.undo()


@pytest.fixture
def ran(hub, monkeypatch):
    """The dial as shipped, the live policy in step with it, and what the worker executed."""
    settings_db.put_category("autonomy", {"mode": "auto", "agent_modes": {}, "mode_floor": "auto", "room_modes": {}})
    mode_module.sync_policy(hub)
    hub.autonomy_queue._conn.execute("DELETE FROM tasks")      # what an earlier test left approved
    hub.autonomy_queue._conn.commit()
    done = []

    async def executor(task):
        done.append(task.id)
        return {"ok": True}

    monkeypatch.setattr(hub.autonomy, "executor", executor)
    monkeypatch.setattr(hub, "audit", _Audit())
    return done


@pytest.fixture
def managed(tmp_path, monkeypatch):
    """Write the administrator's policy file while the hub runs."""
    folder = tmp_path / "managed"
    folder.mkdir()
    monkeypatch.setenv("NERVA_MANAGED_DIR", str(folder))
    monkeypatch.setattr(managed_scope, "_TRUST_ANY_OWNER_FOR_TESTS", True)
    managed_scope.reset_capture()
    managed_scope.invalidate()

    def pin(text):
        (folder / "config.yaml").write_text(text, encoding="utf-8", newline="")
        managed_scope.invalidate()

    pin("{}\n")
    yield pin
    managed_scope.reset_capture()
    managed_scope.invalidate()


def _propose(hub, agent="jarvis", kind="draft_note", tier=1, payload=None):
    """An action through the governed intake, which asks no more than the policy does."""
    return hub.autonomy.govern_enqueue(agent, kind, "a note", payload=payload or {}, risk_tier=tier,
                                       autonomy_level="act")


def _ask(hub, agent="jarvis"):
    """One reversible action: its status says whether it asked."""
    return hub.autonomy_queue.get(_propose(hub, agent)).status


def _kernel(hub, agent="jarvis"):
    return authorize(Action(kind="draft_note", agent=agent, title="a note", payload={}),
                     policy=hub.autonomy.policy).verdict


def _client(hub, monkeypatch):
    app = FastAPI()
    for module in (autonomy_routes, room_routes):
        monkeypatch.setattr(module, "get_orch", lambda: hub)
        app.include_router(module.router)
    monkeypatch.setattr("agents.core.routers._component.get_orch", lambda: hub)
    app.dependency_overrides[admin_guard] = lambda: None
    app.dependency_overrides[user_guard] = lambda: None
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


# ── every check reads the store as it is now ─────────────────────────────────


def test_an_edit_made_by_another_process_binds_the_very_next_check(hub, ran):
    assert _ask(hub) == "approved" and _kernel(hub) is Verdict.GRANT

    def other_process(values):
        code = ("import sys, json, pathlib\n"
                "from agents.core import settings_db\n"
                "settings_db.DB_PATH = pathlib.Path(sys.argv[1])\n"
                "settings_db.put_category('autonomy', json.loads(sys.argv[2]))\n")
        import json

        subprocess.run([sys.executable, "-c", code, str(settings_db.DB_PATH), json.dumps(values)],
                       cwd=ROOT, check=True, timeout=60, env={**os.environ, "PYTHONPATH": str(ROOT)})

    other_process({"mode": "ask"})
    # No tick, no sync, no reload: the next decision asks, at the intake and at the kernel.
    assert _ask(hub) == "blocked" and _kernel(hub) is Verdict.QUEUE
    assert mode_module.global_mode(hub) == "ask"

    # And a loosening is followed the same way: the store is the truth in both directions.
    settings_db.put_category("autonomy", {"mode": "auto"})
    assert _ask(hub) == "approved" and _kernel(hub) is Verdict.GRANT
    settings_db.put_category("autonomy", {"agent_modes": {"friday": "off"}})
    assert _ask(hub, "friday") == "blocked" and _ask(hub) == "approved"


async def test_a_store_that_cannot_be_read_asks_and_recovers_by_itself(hub, ran, monkeypatch):
    from agents.core.settings_db import SettingsUnreadable

    def broken(*_args, **_kwargs):
        raise SettingsUnreadable("disk fault")

    approved = _propose(hub)
    with monkeypatch.context() as patch:
        patch.setattr(settings_db, "read_settings", broken)
        assert _ask(hub) == "blocked" and _kernel(hub) is Verdict.QUEUE
        await hub.autonomy.tick()
        assert ran == []                       # nor does it run what was approved before the fault
    assert _ask(hub) == "approved"
    await hub.autonomy.tick()
    assert approved in ran


# ── the managed floor ────────────────────────────────────────────────────────


async def test_a_managed_floor_forces_a_stricter_mode_on_every_agent_and_only_that(hub, ran, managed, monkeypatch):
    settings_db.put_category("autonomy", {"agent_modes": {"friday": "auto"}})
    assert _ask(hub, "friday") == "approved"
    managed("autonomy:\n  mode_floor: ask\n")
    assert _ask(hub) == "blocked" and _ask(hub, "friday") == "blocked"
    assert _kernel(hub, "friday") is Verdict.QUEUE

    async with _client(hub, monkeypatch) as http:
        refused = await http.post("/autonomy/mode", json={"mode": "auto"})
        assert refused.status_code == 409 and refused.json()["mode"] == "ask"
        assert "config.yaml" in refused.json()["detail"] and "ask" in refused.json()["detail"]
        loose = await http.post("/autonomy/policy", json={"agent": "friday", "mode": "auto"})
        assert loose.status_code == 409
        # What the owner sees is what applies, with the rule that forces it.
        shown = (await http.get("/autonomy/policy")).json()
        assert shown["global"] == "ask" and shown["agents"]["friday"] == "ask" and shown["looser"] == {}
        assert shown["floor"] == {"mode": "ask", "source": "managed"}
        # A floor never stops the owner from asking for more.
        assert (await http.post("/autonomy/mode", json={"mode": "off"})).status_code == 200
    assert mode_module.global_mode(hub) == "off"
    settings_db.put_category("autonomy", {"mode": "auto"})
    managed("{}\n")
    assert _ask(hub, "friday") == "approved"


def test_a_pinned_mode_is_not_loosened_by_the_owners_override(hub, ran, managed):
    settings_db.put_category("autonomy", {"agent_modes": {"friday": "auto", "veronica": "auto"}})
    managed("autonomy:\n  mode: ask\n  agent_modes:\n    veronica: auto\n")
    assert _ask(hub, "friday") == "blocked"
    # An exception the administrator wrote himself stands.
    assert _ask(hub, "veronica") == "approved"


def test_a_policy_file_that_cannot_be_used_asks_instead_of_lifting_the_floor(hub, ran, managed):
    managed("autonomy:\n  mode_floor: ask\n")
    assert _ask(hub) == "blocked"
    for broken in ("autonomy: [\n", "autonomy:\n  mode_floor: never\n"):
        managed(broken)
        assert _ask(hub) == "blocked", broken


# ── the room floor ───────────────────────────────────────────────────────────


async def test_a_rooms_policy_forces_the_mode_for_what_is_asked_in_that_room_only(hub, ran, monkeypatch):
    strict = hub.rooms.create("guests")["id"]
    other = hub.rooms.create("office")["id"]
    settings_db.put_category("autonomy", {"agent_modes": {"jarvis": "auto"}})
    made = {}

    async def handle_input(prompt, channel=None, agent_override=None):
        # The turn hands the action on, as a tool call or a background task of it does.
        made[prompt] = (await asyncio.to_thread(_ask, hub), _kernel(hub))
        return "done"

    monkeypatch.setattr(hub, "handle_input", handle_input)
    async with _client(hub, monkeypatch) as http:
        saved = await http.post(f"/api/rooms/{strict}/approval-mode", json={"mode": "ask"})
        assert saved.status_code == 200 and saved.json()["mode"] == "ask"
        assert (await http.get(f"/api/rooms/{strict}")).json()["approval_mode"] == "ask"
        rooms = {row["id"]: row["approval_mode"] for row in (await http.get("/api/rooms")).json()["rooms"]}
        assert rooms[strict] == "ask" and rooms[other] == "auto"
        for room in (strict, other):
            assert (await http.post(f"/api/rooms/{room}/message", json={"message": f"in {room}"})).status_code == 200
        assert made == {f"in {strict}": ("blocked", Verdict.QUEUE), f"in {other}": ("approved", Verdict.GRANT)}
        assert _ask(hub) == "approved"                     # outside any room nothing changed
        assert any("room_modes" in row and "ask" in row for row in hub.audit.rows())

        # The card says the room is why it waits.
        waiting = (await http.get("/autonomy/approvals")).json()["pending"]
        card = next(row for row in waiting if row["id"] == max(r["id"] for r in waiting))
        assert card["approval_mode"]["effective"] == "ask" and card["approval_mode"]["source"] == "room"
        assert card["asked_under"]["source"] == "room" and card["asked_under"]["by_mode"] is True

        # A word that is no position, and a room this hub does not have, change nothing.
        assert (await http.post(f"/api/rooms/{strict}/approval-mode", json={"mode": "never"})).status_code == 422
        assert (await http.post("/api/rooms/nowhere/approval-mode", json={"mode": "off"})).status_code == 404
        assert (await http.post(f"/api/rooms/{strict}/approval-mode", json={"mode": "auto"})).status_code == 200
        assert settings_db.get_value("autonomy", "room_modes", None) == {}


def test_a_remote_members_work_is_held_by_its_rooms_policy(hub, ran):
    member = "roommember:studio:ana@feed"
    assert _ask(hub, member) == "approved"
    settings_db.put_category("autonomy", {"room_modes": {"studio": "off"}})
    assert _ask(hub, member) == "blocked" and _ask(hub, "roommember:attic:ana@feed") == "approved"


def test_room_policies_that_are_not_a_map_hold_every_room(hub, ran):
    conn = settings_db.get_conn()
    conn.execute("UPDATE settings SET value='\"ask\"' WHERE category='autonomy' AND key='room_modes'")
    conn.commit()
    conn.close()
    with mode_module.room_scope("anywhere"):
        assert _ask(hub) == "blocked"
    assert _ask(hub) == "approved"
    assert settings_db.validate_category("autonomy", {"room_modes": {"a": "never"}})
    assert settings_db.validate_category("autonomy", {"room_modes": "ask"})


# ── between the approval and the run ─────────────────────────────────────────


@pytest.mark.parametrize("raise_floor", ["managed", "room"])
async def test_what_a_machine_approved_before_the_floor_rose_returns_to_the_owner(hub, ran, managed, raise_floor):
    with mode_module.room_scope("den"):
        machine = _propose(hub)
        read = _propose(hub, kind="read_note", tier=0)
    person = _propose(hub, kind="pay_invoice", tier=3, payload={"amount": 900})
    await hub.autonomy.apply_decision(person, "accept", decided_by="owner")
    if raise_floor == "managed":
        managed("autonomy:\n  mode_floor: ask\n")
    else:
        settings_db.put_category("autonomy", {"room_modes": {"den": "ask"}})
    await hub.autonomy.tick()
    status = {task: hub.autonomy_queue.get(task).status for task in (machine, read, person)}
    assert status == {machine: "blocked", read: "done", person: "done"}
    assert machine not in ran
    # The owner's yes is what runs it, once, with the floor still up.
    await hub.autonomy.apply_decision(machine, "accept", decided_by="owner")
    await hub.autonomy.tick()
    await hub.autonomy.tick()
    assert ran.count(machine) == 1


async def test_the_floor_of_the_room_still_holds_while_the_approved_work_runs(hub, ran, monkeypatch):
    """What the task asks for while it runs is asked under its room's policy too."""
    settings_db.put_category("autonomy", {"room_modes": {"den": "ask"}})
    inner = []

    async def executor(task):
        inner.append(_ask(hub))
        return {"ok": True}

    monkeypatch.setattr(hub.autonomy, "executor", executor)
    with mode_module.room_scope("den"):
        task = _propose(hub)
    await hub.autonomy.apply_decision(task, "accept", decided_by="owner")
    await hub.autonomy.tick(task_id=task)
    assert inner == ["blocked"] and hub.autonomy_queue.get(task).status == "done"
    assert mode_module.current_room() is None


async def test_a_room_page_carries_its_policy_to_the_standby_and_never_loosens_it(hub, ran, monkeypatch):
    room = hub.rooms.create("mirrored")["id"]
    async with _client(hub, monkeypatch) as http:
        await http.post(f"/api/rooms/{room}/approval-mode", json={"mode": "ask"})
        page = (await http.get(f"/api/rooms/{room}/log-page")).json()
        assert page["room_meta"]["approval_mode"] == "ask"
        settings_db.put_category("autonomy", {"room_modes": {}})
        page["room_id"] = "standby"
        page["entries"] = []
        assert (await http.post("/api/rooms/standby/replicate", json={"page": page})).status_code == 200
        assert (await http.get("/api/rooms/standby")).json()["approval_mode"] == "ask"
        page["room_meta"]["approval_mode"] = "auto"
        await http.post("/api/rooms/standby/replicate", json={"page": page})
        assert (await http.get("/api/rooms/standby")).json()["approval_mode"] == "ask"


def test_a_board_stops_taking_approved_work_as_soon_as_the_mode_in_force_is_off(hub, ran, monkeypatch):
    from agents.core.kanban.dispatcher import KanbanDispatcher

    board = KanbanDispatcher(hub)
    monkeypatch.setattr(board, "_runtime", lambda: (hub.autonomy, hub.autonomy_queue))
    assert board._admission_limits(None)[0] > 0
    for stored in ({"mode": "off"}, {"mode": "auto", "mode_floor": "off"}):      # written by another process
        settings_db.put_category("autonomy", stored)
        assert board._admission_limits(None)[0] == 0, stored


def test_the_chat_command_says_which_rule_holds_the_mode(hub, ran, managed):
    managed("autonomy:\n  mode_floor: ask\n")

    def say(text):
        return asyncio.run(hub.commands.dispatch(text, orch=hub, principal=OWNER)).reply

    assert "ask" in say("/approvals") and "config.yaml" in say("/approvals")
    refused = say("/approvals auto")
    assert "remains ask" in refused and "config.yaml" in refused
    settings_db.put_category("autonomy", {"room_modes": {"den": "off"}})
    assert "den: off" in say("/approvals")


def test_explain_reads_the_floor(hub, ran, managed):
    from agents.cli.nerva import explain_action

    assert explain_action("draft_note")["autonomy_mode"] == "auto"
    managed("autonomy:\n  mode_floor: ask\n")
    out = explain_action("draft_note")
    assert out["autonomy_mode"] == "ask" and out["approval_required"] is True


