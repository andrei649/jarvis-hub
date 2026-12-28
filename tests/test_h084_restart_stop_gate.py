"""H084: the owner's restart from the HUD is refused while a stop is engaged.

The chat ``/restart`` goes through its control gate: a signed approval card that the
autonomy worker runs. The worker holds the card under a kill-switch halt of every agent
or of the owner's actions, and the autonomy loop does not tick under the emergency stop.
The restart the owner asks for from the HUD (``POST /api/admin/ops/restart`` ->
``hub_update.restart``) has no card, so it reads the same stops itself. These tests pin
that it does: it refuses while the emergency stop (``/pause``) or such a halt is engaged,
when a stop cannot be read, and when a stop is engaged after the request was accepted. With
no stop engaged it restarts as before. The last tests run the chat ``/restart`` through its
own gate under a halt. The process stopper is a recording double; nothing is restarted.
"""

from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from agents.core import estop, hub_restart, hub_restart_apply, hub_update  # noqa: E402
from agents.core.security import capability  # noqa: E402
from agents.core.security.capability import KillSwitch  # noqa: E402
from tests.test_h084_restart_composed import request as _ask_in_chat  # noqa: E402
from tests.test_h084_restart_composed import rig  # noqa: E402, F401 - the composed restart rig

ADMIN = {"X-Admin-Token": "adm-h084-synthetic"}
RESTART = {"confirm": "restart"}
HUD_REASON = "owner restart from the HUD"


@pytest.fixture
def stops(tmp_path, monkeypatch):
    """A hub that can restart itself (a recording stopper), with an emergency stop and a
    kill switch of its own under ``tmp_path`` and a short answer-then-stop delay."""
    root = tmp_path / "install"
    root.mkdir()
    monkeypatch.setattr(estop, "install_root", lambda: root)
    monkeypatch.setattr(capability, "DEFAULT_KILL_PATH", tmp_path / "persisted_kill_switch.json")
    monkeypatch.setattr(hub_update, "RESTART_DELAY_S", 0.01)
    hub_update.reset_for_tests()
    hub_restart.reset()
    stopped: list[bool] = []
    hub_restart.install(lambda: stopped.append(True))
    yield SimpleNamespace(stopped=stopped, switch=KillSwitch(path=tmp_path / "kill_switch.json"),
                          persisted=tmp_path / "persisted_kill_switch.json")
    hub_restart.reset()
    hub_update.reset_for_tests()


def _finished(action_id: str) -> dict:
    """The restart action once its delayed step has run (never left running by a test)."""
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        record = hub_update.action(action_id)
        assert record is not None
        if record["status"] != "running":
            return record
        time.sleep(0.01)
    raise AssertionError("the restart action did not finish")


def _never_stopped(stops) -> None:
    """Well past the answer-then-stop delay: no stopper call, no restart on record."""
    time.sleep(0.2)
    assert stops.stopped == []
    assert hub_restart.requested() is None


#: each stop the engine reads, as (refusal reason, how it is engaged on the test's switch)
_STOPS = {
    "estop": ("estop_engaged", lambda switch: estop.engage("h084 drill")),
    "global_halt": ("kill_switch_engaged", lambda switch: switch.engage(reason="h084 drill")),
    "owner_halt": ("kill_switch_engaged", lambda switch: switch.engage(scope="owner", reason="h084 drill")),
}


def _lift(stops, stop: str) -> None:
    if stop == "estop":
        assert estop.disengage() is True
    else:
        assert stops.switch.disengage("owner" if stop == "owner_halt" else "global") is True


# ── the engine: hub_update.restart ───────────────────────────────────────────────

def test_no_stop_engaged_restarts_as_before(stops):
    assert hub_update.restart_halt(stops.switch) is None
    record, refused = hub_update.restart(kill_switch=stops.switch)
    assert refused is None and record["kind"] == "restart" and record["status"] == "running"
    done = _finished(record["id"])
    assert done["status"] == "ok" and done["result"] == {"requested": True}
    assert stops.stopped == [True] and hub_restart.requested() == HUD_REASON


@pytest.mark.parametrize("stop", sorted(_STOPS))
def test_an_engaged_stop_refuses_the_restart_and_lifting_it_allows_it_again(stops, stop):
    reason, engage = _STOPS[stop]
    engage(stops.switch)
    assert hub_update.restart_halt(stops.switch) == reason
    assert hub_update.restart(kill_switch=stops.switch) == (None, reason)
    # refused before anything was recorded: no action to poll, nothing left to fire
    assert hub_update._ACTIONS == {}
    _never_stopped(stops)
    _lift(stops, stop)
    record, refused = hub_update.restart(kill_switch=stops.switch)
    assert refused is None
    assert _finished(record["id"])["result"] == {"requested": True}
    assert stops.stopped == [True] and hub_restart.requested() == HUD_REASON


def test_a_halt_of_one_other_agent_does_not_hold_the_owners_restart(stops):
    stops.switch.engage(scope="steve", reason="one agent misbehaves")
    record, refused = hub_update.restart(kill_switch=stops.switch)
    assert refused is None
    assert _finished(record["id"])["status"] == "ok" and stops.stopped == [True]


def test_without_a_live_kill_switch_the_persisted_halt_still_holds_the_restart(stops):
    """A hub whose orchestrator holds no kill switch (mid-start, or the component did not
    load) reads the kill switch's own file, as the autonomy worker does."""
    KillSwitch(path=stops.persisted).engage(reason="engaged before this start")
    assert hub_update.restart() == (None, "kill_switch_engaged")
    _never_stopped(stops)
    assert KillSwitch(path=stops.persisted).disengage() is True
    record, refused = hub_update.restart()
    assert refused is None
    assert _finished(record["id"])["status"] == "ok" and stops.stopped == [True]


def test_without_a_live_kill_switch_the_emergency_stop_is_still_read(stops):
    estop.engage("h084 drill")
    assert hub_update.restart() == (None, "estop_engaged")
    _never_stopped(stops)


def _raises(*_args, **_kwargs):
    raise RuntimeError("the stop state cannot be read")


def test_an_emergency_stop_that_cannot_be_read_refuses_the_restart(stops, monkeypatch):
    monkeypatch.setattr(estop, "is_engaged", _raises)
    assert hub_update.restart(kill_switch=stops.switch) == (None, "estop_engaged")
    _never_stopped(stops)


@pytest.mark.parametrize("switch", [SimpleNamespace(is_halted=_raises), object(),
                                    SimpleNamespace(is_halted=lambda *_scope: None)],
                         ids=["raises", "not_a_switch", "no_answer"])
def test_a_kill_switch_that_cannot_be_read_refuses_the_restart(stops, switch):
    assert hub_update.restart(kill_switch=switch) == (None, "kill_switch_engaged")
    _never_stopped(stops)


def test_a_persisted_kill_switch_that_cannot_be_opened_refuses_the_restart(stops, monkeypatch):
    """The kill switch's class itself failing (an import or construction error) holds the
    restart too. A damaged or unreadable file on disk is the next test."""
    monkeypatch.setattr(capability, "KillSwitch", _raises)
    assert hub_update.restart() == (None, "kill_switch_engaged")
    _never_stopped(stops)


_HALTED = json.dumps({"global": {"scope": "global", "reason": "engaged before this start", "at": 1.0}})

#: the kill switch's own file, damaged or unreadable: what is left at its path
_DAMAGED = {
    "truncated_halt": lambda path: path.write_text(_HALTED[:-9], encoding="utf-8"),
    "not_an_object": lambda path: path.write_text('["global"]', encoding="utf-8"),
    "not_utf8": lambda path: path.write_bytes(b"\xff\xfe" + _HALTED.encode("utf-16-le")),
    "a_folder": lambda path: path.mkdir(),
}


@pytest.mark.parametrize("damage", sorted(_DAMAGED))
def test_without_a_live_kill_switch_a_damaged_or_unreadable_file_refuses_the_restart(stops, damage):
    """The kill switch's own loader reads a file it cannot read or parse as no halt at all.
    The owner's restart reads the file itself: only a missing file is no halt."""
    _DAMAGED[damage](stops.persisted)
    assert KillSwitch(path=stops.persisted).is_halted() is False    # what the loader alone makes of it
    assert hub_update.restart_halt() == "kill_switch_engaged"
    assert hub_update.restart() == (None, "kill_switch_engaged")
    assert hub_update._ACTIONS == {}
    _never_stopped(stops)
    # the file gone (the owner removed it, or the hub writes a fresh one): no halt, and it restarts
    if damage == "a_folder":
        stops.persisted.rmdir()
    else:
        stops.persisted.unlink()
    assert hub_update.restart_halt() is None
    record, refused = hub_update.restart()
    assert refused is None
    assert _finished(record["id"])["status"] == "ok" and stops.stopped == [True]


def test_a_hub_that_cannot_restart_itself_still_answers_manual(stops):
    hub_restart.reset()
    estop.engage("h084 drill")
    assert hub_update.restart(kill_switch=stops.switch) == (None, "manual")


class _EngagedOnceAccepted:
    """A stop that reads released to the thread that asks for the restart and engaged to
    the delayed step that would stop the hub: the owner pressed it right after "restart"."""

    def __init__(self) -> None:
        self.asker = threading.current_thread()

    def __call__(self, *_scope) -> bool:
        return threading.current_thread() is not self.asker


@pytest.mark.parametrize("stop", ["estop_engaged", "kill_switch_engaged"])
def test_a_stop_engaged_after_the_request_was_accepted_still_holds(stops, monkeypatch, stop):
    late = _EngagedOnceAccepted()
    switch = stops.switch
    if stop == "estop_engaged":
        monkeypatch.setattr(estop, "is_engaged", late)
    else:
        switch = SimpleNamespace(is_halted=late)
    record, refused = hub_update.restart(kill_switch=switch)
    assert refused is None and record["status"] == "running"
    done = _finished(record["id"])
    assert done["status"] == "failed" and done["result"] == {"requested": False, "refused": stop}
    assert any(stop in line for line in done["lines"])
    assert stops.stopped == [] and hub_restart.requested() is None


# ── the owner's path through the hub's own routes ────────────────────────────────

class _Audit:
    def __init__(self) -> None:
        self.rows: list[tuple[str, str]] = []

    def log(self, event) -> None:
        self.rows.append((event.action_taken, event.content_preview))


@pytest.fixture
def hud(stops, monkeypatch):
    from fastapi.testclient import TestClient

    from agents import web

    monkeypatch.delenv("JARVIS_ACTION_KERNEL", raising=False)
    monkeypatch.setattr(web, "ADMIN_TOKEN", ADMIN["X-Admin-Token"])
    monkeypatch.setattr(web, "USER_TOKEN", "usr-h084-synthetic")
    monkeypatch.setattr(web.app, "dependency_overrides", {})
    orch = SimpleNamespace(audit=_Audit(), kill_switch=stops.switch)
    monkeypatch.setattr(web, "orch", orch)
    return SimpleNamespace(client=TestClient(web.app), orch=orch, stopped=stops.stopped, switch=stops.switch)


#: how the owner engages and lifts each stop over HTTP, the refusal, and a phrase it carries
_OWNER_STOPS = {
    "estop": (("/api/ops/estop/engage", {"reason": "h084 drill"}),
              ("/api/ops/estop/resume", None), "estop_engaged", "/resume"),
    "kill_switch": (("/api/security/kill-switch", {"engage": True, "scope": "global", "reason": "hud"}),
                    ("/api/security/kill-switch", {"engage": False, "scope": "global"}),
                    "kill_switch_engaged", "Trust › Emergency stop"),
}


@pytest.mark.parametrize("stop", sorted(_OWNER_STOPS))
def test_the_hud_restart_is_refused_under_a_stop_and_works_once_the_owner_lifts_it(hud, stop):
    (engage_path, engage_body), (lift_path, lift_body), reason, how = _OWNER_STOPS[stop]
    assert hud.client.post(engage_path, headers=ADMIN, json=engage_body).status_code == 200
    refused = hud.client.post("/api/admin/ops/restart", headers=ADMIN, json=RESTART)
    assert refused.status_code == 409, refused.text
    body = refused.json()
    assert body["error"] == reason and body["restart"] == "self"
    # the answer the panel prints: which stop holds the restart, and both ways forward
    assert how in body["detail"] and "the way it was started" in body["detail"]
    _never_stopped(hud)
    assert ("ops_restart_refused", f"hub restart refused: {reason}") in hud.orch.audit.rows
    assert not any(action == "ops_restart" for action, _preview in hud.orch.audit.rows)
    # refusing the restart released nothing
    assert estop.is_engaged() is (stop == "estop")
    assert hud.switch.is_halted() is (stop == "kill_switch")

    lifted = hud.client.post(lift_path, headers=ADMIN, **({} if lift_body is None else {"json": lift_body}))
    assert lifted.status_code == 200, lifted.text
    accepted = hud.client.post("/api/admin/ops/restart", headers=ADMIN, json=RESTART)
    assert accepted.status_code == 202 and accepted.json()["restart"] == "requested"
    assert _finished(accepted.json()["id"])["result"] == {"requested": True}
    assert hud.stopped == [True] and hub_restart.requested() == HUD_REASON
    assert ("ops_restart", "hub restart requested from the HUD") in hud.orch.audit.rows


def test_the_hud_restart_under_a_stop_still_needs_the_owner_and_the_confirm_word(hud):
    estop.engage("h084 drill")
    assert hud.client.post("/api/admin/ops/restart", json=RESTART).status_code in (401, 403)
    wrong = hud.client.post("/api/admin/ops/restart", headers=ADMIN, json={"confirm": "yes"})
    assert wrong.status_code == 400
    _never_stopped(hud)
    # neither caller reached the stop: nothing says a restart was asked for or refused
    assert not any(action.startswith("ops_restart") for action, _preview in hud.orch.audit.rows)


# ── the chat /restart: its approval card under the same halts ────────────────────
# The signed queue, the worker and the kernel are real (the rig of the composed restart
# tests); only the process stopper is replaced, and the kill switch is a real one.

@pytest.mark.parametrize("scope", ["global", "owner"])
async def test_an_approved_chat_restart_waits_under_a_halt_and_runs_once_it_is_lifted(rig, tmp_path, scope):
    switch = rig.worker._kill_switch = KillSwitch(path=tmp_path / "kill_switch.json")
    task_id = await _ask_in_chat(rig)
    await rig.worker.apply_decision(task_id, "accept", decided_by="owner")
    switch.engage(scope=scope, reason="h084 drill")
    held = await rig.worker.tick()
    assert held["ran"] == 0 and held.get("done", 0) == 0
    assert rig.effects == [] and rig.queue.get(task_id).status == "approved"
    assert switch.disengage(scope) is True
    done = await rig.worker.tick()
    assert done["done"] == 1 and rig.effects == ["committed and released", "stop"]


async def test_a_halt_engaged_while_the_chat_restart_commits_holds_it_and_it_is_not_replayed(rig, tmp_path):
    switch = rig.worker._kill_switch = KillSwitch(path=tmp_path / "kill_switch.json")
    task_id = await _ask_in_chat(rig)
    await rig.worker.apply_decision(task_id, "accept", decided_by="owner")
    answers = []

    async def halted_then_completed(task_id, digest):
        assert rig.queue.get(task_id).status == "done"
        rig.effects.append("committed and released")
        switch.engage(reason="pressed while the restart was committing")
        answers.append(await hub_restart_apply.after_completion(rig.orch, task_id, digest))
        return answers[-1]

    rig.worker._restart_completed = halted_then_completed
    await rig.worker.tick()
    assert answers == [{"status": "refused"}] and rig.effects == ["committed and released"]
    assert rig.runtime.snapshot()["accepting"]
    # the refused restart is spent: lifting the halt does not restart the hub later
    assert switch.disengage() is True
    await rig.worker.tick()
    assert len(answers) == 1 and rig.effects == ["committed and released"]
