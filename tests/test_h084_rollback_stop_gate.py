"""H084: hub maintenance (update, rollback, restart, skill and MCP reload) is refused under a stop.

Two stops hold it: the emergency stop (``/pause``) and a kill-switch halt of every agent or of
the owner's actions. Real temporary git repositories, the real update pipeline, sentinel, kill
switch and routes; only the process stopper is a recording double. What is pinned here:

* the automatic rollback after a failed update moves nothing while a stop is engaged, says so,
  and rolls back once when the stop is lifted (in the running hub, at the boot guard, and in
  serve.py's own fallback);
* with no stop engaged, a release that cannot be imported is rolled back at once: reading the
  stops at that start needs nothing else of that release;
* an approved update or rollback card touches nothing when the worker hands it over under a stop,
  and a stop engaged halfway still holds the restart;
* a new update, rollback or restart request under a stop queues no card and names the stop;
* ``/reload_skills`` and ``/reload_mcp`` keep what is live and name the stop;
* the way out stays open: ``/pause off``, ``/update status`` and ``nerva update rollback
  --offline`` (a person at the machine) work under a stop.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from agents.core import backup, estop, hub_update, hub_update_apply
from agents.core.commands import Principal, build_default_registry
from agents.core.security import capability
from agents.core.security.capability import KillSwitch
from agents.core.update_progress import UpdateProgressUnavailable, read_progress_snapshot
from tests.test_h084_reload_mcp import FakeServer, _saved_fixture
from tests.test_h084_reload_skills import (
    _command,
    _hold_stage,
    _write_skill,
    cast,  # noqa: F401 - the skill registry rig
)
from tests.test_h084_restart_composed import request as _ask_in_chat
from tests.test_h084_restart_composed import rig  # noqa: F401 - the composed restart rig
from tests.test_h624_update_apply import (
    ADMIN,
    _accept,
    _head,
    _publish,
    upd,  # noqa: F401 - a git checkout that can be updated
)

REPO = Path(__file__).resolve().parents[1]
OWNER = Principal(channel="web", admin=True)
STORE = "agents/core/persistence/migrations.py"


@pytest.fixture(autouse=True)
def stops(tmp_path, monkeypatch):
    """The install's own emergency stop and kill switch, in the data root a hub of this
    install uses (the one ``upd`` creates)."""
    root = tmp_path / "data"
    monkeypatch.setenv("JARVIS_HOME", str(root))
    monkeypatch.setattr(capability, "DEFAULT_KILL_PATH", root / "kill_switch.json")   # read at import
    return SimpleNamespace(root=root, switch=KillSwitch(path=root / "kill_switch.json"))


#: each stop, as (the reason a refusal carries, how it is engaged, how it is lifted)
STOPS = {
    "estop": ("estop_engaged", lambda s: estop.engage("h084 drill"), lambda s: estop.disengage()),
    "global_halt": ("kill_switch_engaged", lambda s: s.switch.engage(reason="h084 drill"),
                    lambda s: s.switch.disengage()),
    "owner_halt": ("kill_switch_engaged", lambda s: s.switch.engage(scope="owner", reason="h084 drill"),
                   lambda s: s.switch.disengage("owner")),
}
every_stop = pytest.mark.parametrize("stop", sorted(STOPS))


def _request_update(u):
    return u.client.post("/api/admin/ops/update/apply", headers=ADMIN, json={})


def _updated(u, *, files=None):
    """A pinned update accepted and applied; the hub is at its restart. (before, target)"""
    before = _head(u)
    target = _publish(u, files=files)
    hub_update_apply._write_trust({"mode": "pinned", "commit": target}, "owner", 1)
    queued = _request_update(u)
    assert queued.status_code == 202, queued.text
    assert _accept(u, queued.json()["task_id"])["status"] == "ok"
    assert _head(u) == target and u.restarts == [True]
    return before, target


def _dead():
    return {"ready": False}


# ── the automatic rollback in the running hub ────────────────────────────────────

@every_stop
def test_a_failed_update_does_not_roll_back_while_a_stop_is_on_and_does_once_it_is_lifted(upd, stops, stop):
    reason, engage, lift = STOPS[stop]
    before, target = _updated(upd, files={STORE: "# v2\n"})
    engage(stops)
    seen = []

    def sleep(_seconds):
        seen.append(_head(upd))
        if len(seen) < 4:
            return
        # still held after several polls: the checkout, the data and the process are as they were
        assert seen == [target] * 4
        assert upd.restarts == [True] and backup.pending_restore() is None
        held = hub_update_apply.current()
        assert held["phase"] == "verifying" and held["rollback_held"] == reason
        assert sum("rollback held" in line for line in held["log"]) == 1      # said once, not per poll
        shown = upd.client.get("/api/admin/ops/update/receipts", headers=ADMIN).json()["in_progress"]
        assert shown["rollback_held"] == reason and "--offline" in shown["action_needed"]
        lift(stops)

    out = hub_update_apply.verify_after_restart(_dead, deadline=0, sleep=sleep)
    assert len(seen) == 4
    assert out["phase"] == "rolled_back_restarting" and "rollback_held" not in out
    assert _head(upd) == before and upd.restarts == [True, True]
    assert backup.pending_restore()["name"] == out["backup"]


def test_a_hub_that_becomes_ready_while_its_rollback_is_held_is_verified_and_kept(upd, stops):
    _before, target = _updated(upd)
    estop.engage("h084 drill")
    answers = iter([_dead(), _dead(), {"ready": True, "version": "1.1.0", "commit": target}])
    out = hub_update_apply.verify_after_restart(lambda: next(answers), deadline=0, sleep=lambda _s: None)
    assert out["result"] == "verified" and "rollback_held" not in out and "rollback_reason" not in out
    assert _head(upd) == target and upd.restarts == [True] and estop.is_engaged()


def test_a_stop_that_cannot_be_read_holds_the_rollback_and_is_logged_once(upd, stops, caplog):
    before, target = _updated(upd)
    stops.switch.path.write_text("{ not json", encoding="utf-8")
    seen = []

    def sleep(_seconds):
        seen.append((_head(upd), hub_update_apply.current()["rollback_held"]))
        if len(seen) == 5:                      # the way out the guide gives: engage, then lift
            stops.switch.engage(reason="rewrite the file")
            stops.switch.disengage()

    out = hub_update_apply.verify_after_restart(_dead, deadline=0, sleep=sleep)
    assert seen == [(target, "kill_switch_engaged")] * 5
    assert out["phase"] == "rolled_back_restarting" and _head(upd) == before
    # the held check polls every two seconds without a deadline: one traceback, not one per poll
    assert len([r for r in caplog.records if "unreadable" in r.getMessage()]) == 1
    # a stop that was read again and then fails again is a new fault, and is logged again
    stops.switch.path.write_text("{ not json", encoding="utf-8")
    assert hub_update.restart_halt() == "kill_switch_engaged"
    assert len([r for r in caplog.records if "unreadable" in r.getMessage()]) == 2


def test_a_halt_the_running_hub_could_not_save_holds_the_rollback_and_its_restart(upd, stops, monkeypatch):
    """``KillSwitch.engage`` halts in memory, then writes: with a full disk only the live
    switch knows, and the restart of a rollback would forget the halt."""
    from agents import web

    before, target = _updated(upd)
    monkeypatch.setattr(web, "orch", SimpleNamespace(kill_switch=stops.switch))

    def engage_on_a_full_disk():
        with monkeypatch.context() as m:
            m.setattr(stops.switch, "_save", _full_disk)
            with pytest.raises(OSError):
                stops.switch.engage(reason="h084 drill")

    def _full_disk():
        raise OSError("disk full")

    engage_on_a_full_disk()
    assert stops.switch.is_halted() and hub_update.restart_halt() is None   # the file says nothing
    seen = []

    def sleep(_seconds):
        seen.append((_head(upd), hub_update_apply.current()["rollback_held"]))
        stops.switch.disengage()

    real = hub_update_apply._return_to

    def moved_back(*args, **kwargs):
        done = real(*args, **kwargs)
        engage_on_a_full_disk()                 # and again while the checkout moves back
        return done

    monkeypatch.setattr(hub_update_apply, "_return_to", moved_back)
    out = hub_update_apply.verify_after_restart(_dead, deadline=0, sleep=sleep)
    assert seen == [(target, "kill_switch_engaged")]
    assert _head(upd) == before and upd.restarts == [True] and "restart Nerva" in out["action_needed"]


def test_a_stop_engaged_while_the_checkout_moves_back_still_holds_the_restart(upd, stops, monkeypatch):
    before, _target = _updated(upd)
    real = hub_update_apply._return_to

    def slow(*args, **kwargs):
        done = real(*args, **kwargs)
        estop.engage("pressed during the rollback")
        return done

    monkeypatch.setattr(hub_update_apply, "_return_to", slow)
    out = hub_update_apply.verify_after_restart(_dead, deadline=0, sleep=lambda _s: None)
    assert _head(upd) == before and upd.restarts == [True]
    assert "restart Nerva" in out["action_needed"] and any("estop_engaged" in line for line in out["log"])


def test_update_status_in_chat_names_the_held_rollback(upd, stops):
    _updated(upd)
    estop.engage("h084 drill")

    class _Stop(Exception):
        pass

    def sleep(_seconds):
        raise _Stop

    with pytest.raises(_Stop):
        hub_update_apply.verify_after_restart(_dead, deadline=0, sleep=sleep)
    assert read_progress_snapshot().current.held == "estop_engaged"
    queue = SimpleNamespace(list=lambda **_kw: [])
    orch = SimpleNamespace(autonomy=SimpleNamespace(queue=queue), autonomy_queue=queue)
    result = asyncio.run(build_default_registry().dispatch("/update status", orch=orch, principal=OWNER))
    assert "rollback held" in result.reply and "stop" in result.reply
    # a hold this hub did not write is not repeated to the owner
    path = hub_update_apply.state_dir() / "current.json"
    path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")),
                                "rollback_held": "call this number"}), encoding="utf-8")
    with pytest.raises(UpdateProgressUnavailable):
        read_progress_snapshot()


# ── code that never starts ───────────────────────────────────────────────────────

@every_stop
def test_the_boot_guard_holds_the_rollback_under_a_stop_and_the_next_start_rolls_back(upd, stops, stop):
    reason, engage, lift = STOPS[stop]
    before, target = _updated(upd)
    engage(stops)
    for _ in range(hub_update_apply.max_boots() + 2):
        assert hub_update_apply.boot_guard() is False
    held = hub_update_apply.current()
    assert _head(upd) == target and held["rollback_held"] == reason
    assert sum("rollback held" in line for line in held["log"]) == 1
    lift(stops)
    assert hub_update_apply.boot_guard() is True
    assert _head(upd) == before
    assert "rollback_held" not in hub_update_apply.current()


@every_stop
def test_serves_own_fallback_holds_the_rollback_under_a_stop(upd, stops, monkeypatch, capsys, stop):
    import serve

    reason, engage, lift = STOPS[stop]
    monkeypatch.setenv("JARVIS_UPDATE_MAX_BOOTS", "1")
    monkeypatch.setattr(serve, "__file__", str(upd.work / "serve.py"))
    before, target = _updated(upd)
    engage(stops)
    for _ in range(3):
        assert serve._update_guard_fallback(ImportError("broken")) is False
    assert _head(upd) == target
    held = hub_update_apply.current()
    assert held["phase"] == "restarting" and held["rollback_held"] == reason and held["boots"] == 3
    assert "held" in capsys.readouterr().err
    lift(stops)
    assert serve._update_guard_fallback(ImportError("broken")) is True
    assert _head(upd) == before and "rollback_held" not in hub_update_apply.current()


@pytest.mark.parametrize("damage", ["damaged_kill_switch", "profile_sentinel", "unreadable_root"])
def test_serves_own_fallback_reads_a_doubtful_stop_as_engaged(upd, stops, monkeypatch, damage):
    import serve
    from agents.core import paths

    monkeypatch.setenv("JARVIS_UPDATE_MAX_BOOTS", "1")
    monkeypatch.setattr(serve, "__file__", str(upd.work / "serve.py"))
    _before, target = _updated(upd)
    if damage == "damaged_kill_switch":
        (upd.data / "kill_switch.json").write_text('{"global": {', encoding="utf-8")
    elif damage == "profile_sentinel":
        legacy = stops.root.parent / f"{stops.root.name}-profiles" / "work"
        legacy.mkdir(parents=True)
        (legacy / "ESTOP").touch()
    else:
        def unreadable(environ=None):
            raise PermissionError("no access")
        monkeypatch.setattr(paths, "install_root", unreadable)
    for _ in range(3):
        assert serve._update_guard_fallback(ImportError("broken")) is False
    assert _head(upd) == target


#: Left out of the broken release, with every package under agents/core (security, llm, persistence,
#: autonomy, ...). Its boot guard has to do without all of them, as when an import of theirs fails.
NOT_IN_THE_RELEASE = {"app_state.py", "backup.py", "estop.py", "hub_restart.py"}


def _own_env(home, **extra):
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "SYSTEMROOT", "TEMP", "TMP", "TMPDIR")}
    return {**env, "HOME": str(home), "USERPROFILE": str(home), "PYTHONUTF8": "1",
            "PYTHONDONTWRITEBYTECODE": "1", "GIT_CONFIG_GLOBAL": os.devnull, **extra}


@pytest.fixture(scope="module", params=["guard_loads", "guard_broken"])
def two_releases(request, tmp_path_factory):
    """A checkout with two releases: one that starts, then one that cannot import the hub. With
    ``guard_broken`` its update guard does not load either: serve.py's own fallback is left."""
    home = tmp_path_factory.mktemp("releases")
    work = home / "work"
    (work / "agents" / "core").mkdir(parents=True)
    (work / "scripts").mkdir()

    def git(*args):
        ident = ("-c", "user.name=t", "-c", "user.email=t@localhost", "-c", "core.autocrlf=false")
        done = subprocess.run(["git", *ident, *args], cwd=work, env=_own_env(home), capture_output=True,
                              text=True, check=True)
        return done.stdout.strip()

    def commit():
        git("add", "-A")
        git("commit", "-q", "-m", "release")
        return git("rev-parse", "HEAD")

    git("init", "-q", "-b", "main")
    (work / "serve.py").write_text('print("the previous release starts")\n', encoding="utf-8")
    before = commit()
    for source in (REPO / "serve.py", REPO / "agents" / "__init__.py", REPO / "scripts" / "venv_ownership.py",
                   REPO / "scripts" / "update_repair.py",
                   *(m for m in (REPO / "agents" / "core").glob("*.py") if m.name not in NOT_IN_THE_RELEASE)):
        shutil.copyfile(source, work / source.relative_to(REPO))
    if request.param == "guard_broken":
        (work / "agents" / "core" / "hub_update.py").write_text("import not_installed_here\n", encoding="utf-8")
    return SimpleNamespace(git=git, work=work, before=before, target=commit())


@pytest.fixture
def broken_release(two_releases, tmp_path, stops):
    """The hub updated to that release, after the last start its guard allows. ``start()`` runs the
    release's own ``serve.py`` in a new process, as the service manager does."""
    git, work, before, target = (two_releases.git, two_releases.work, two_releases.before, two_releases.target)
    git("reset", "-q", "--hard", target)
    receipt = stops.root / "update" / "current.json"
    receipt.parent.mkdir(parents=True)
    receipt.write_text(json.dumps({"id": "u1", "kind": "update", "phase": "restarting", "boots": 3,
                                   "from": before, "to": target}), encoding="utf-8")

    def start():
        done = subprocess.run([sys.executable, "serve.py"], cwd=work, capture_output=True, text=True,
                              env=_own_env(tmp_path, JARVIS_HOME=str(stops.root)), encoding="utf-8",
                              timeout=60, check=False)
        return SimpleNamespace(out=done.stdout, err=done.stderr, head=git("rev-parse", "HEAD"),
                               receipt=json.loads(receipt.read_text(encoding="utf-8")))

    return SimpleNamespace(start=start, before=before, target=target)


def _damage(stops):
    stops.switch.path.write_text('{"global": {', encoding="utf-8")


def _older_profile_stop(stops, on=True):
    sentinel = stops.root.parent / f"{stops.root.name}-profiles" / "work" / "ESTOP"
    sentinel.parent.mkdir(parents=True, exist_ok=True)
    sentinel.touch() if on else sentinel.unlink()


#: the stops as a start finds them on disk, the doubtful ones included
ON_DISK = {**STOPS,
           "damaged_file": ("kill_switch_engaged", _damage, lambda s: s.switch.path.unlink()),
           "profile_estop": ("estop_engaged", _older_profile_stop, lambda s: _older_profile_stop(s, on=False))}


@pytest.mark.parametrize("halted", [None, "another_agent"])
def test_a_release_that_cannot_be_imported_is_rolled_back_at_once_when_no_stop_is_engaged(
        broken_release, stops, halted):
    if halted:
        stops.switch.engage(scope="veronica", reason="not a stop of the owner's actions")
    started = broken_release.start()
    assert started.head == broken_release.before, started.err
    assert started.receipt["phase"] == "rolled_back_restarting" and "rollback_held" not in started.receipt
    assert "rolled back to the previous commit" in started.err and "held" not in started.err
    if os.name != "nt":                         # Windows runs the previous code at the next start
        assert "the previous release starts" in started.out


@pytest.mark.parametrize("stop", sorted(ON_DISK))
def test_a_release_that_cannot_be_imported_waits_for_the_stop_and_is_then_rolled_back(
        broken_release, stops, stop):
    reason, engage, lift = ON_DISK[stop]
    engage(stops)
    held = broken_release.start()
    assert held.head == broken_release.target
    assert held.receipt["phase"] == "restarting" and held.receipt["rollback_held"] == reason
    assert "held" in held.err and reason in held.err
    lift(stops)
    started = broken_release.start()
    assert started.head == broken_release.before, started.err
    assert started.receipt["phase"] == "rolled_back_restarting" and "rollback_held" not in started.receipt


# ── approved cards, and new requests ─────────────────────────────────────────────

@every_stop
def test_an_approved_update_handed_over_under_a_stop_changes_nothing(upd, stops, stop):
    reason, engage, _lift = STOPS[stop]
    before = _head(upd)
    target = _publish(upd)
    hub_update_apply._write_trust({"mode": "pinned", "commit": target}, "owner", 1)
    queued = _request_update(upd)
    upd.orch.kill_switch = stops.switch
    engage(stops)
    done = _accept(upd, queued.json()["task_id"])
    assert done["status"] == "refused" and done["reason"] == reason
    assert _head(upd) == before and upd.restarts == [] and hub_update_apply.current() is None
    assert hub_update_apply.receipts()[-1]["backup"] is None


def test_a_stop_engaged_while_the_update_takes_its_backup_applies_nothing(upd, stops, monkeypatch):
    before = _head(upd)
    target = _publish(upd)
    hub_update_apply._write_trust({"mode": "pinned", "commit": target}, "owner", 1)
    queued = _request_update(upd)
    real = hub_update_apply._backup

    def slow(*args, **kwargs):
        made = real(*args, **kwargs)
        estop.engage("pressed during the backup")
        return made

    monkeypatch.setattr(hub_update_apply, "_backup", slow)
    done = _accept(upd, queued.json()["task_id"])
    assert done["reason"] == "estop_engaged" and _head(upd) == before and upd.restarts == []


@every_stop
def test_an_approved_rollback_handed_over_under_a_stop_changes_nothing(upd, stops, stop):
    reason, engage, lift = STOPS[stop]
    before, target = _updated(upd)
    hub_update_apply.verify_after_restart(lambda: {"ready": True, "version": "1.1.0", "commit": target},
                                          deadline=1, sleep=lambda _s: None)

    def ask():
        return upd.client.post("/api/admin/ops/update/rollback", headers=ADMIN, json={"restore_data": True})

    first = ask()
    assert first.status_code == 202
    upd.orch.kill_switch = stops.switch
    engage(stops)
    done = _accept(upd, first.json()["task_id"])
    assert done["status"] == "refused" and done["reason"] == reason
    assert _head(upd) == target and upd.restarts == [True]
    assert backup.pending_restore() is None and hub_update_apply.current() is None
    # a new request under the stop queues nothing either, and says which stop and what to do
    cards = len(upd.orch.autonomy.tasks)
    again = ask()
    assert again.status_code == 409 and again.json()["error"] == reason
    assert "--offline" in again.json()["detail"] and len(upd.orch.autonomy.tasks) == cards
    lift(stops)
    done = _accept(upd, ask().json()["task_id"])
    assert done["status"] == "ok" and done["restart"] == "requested"
    assert _head(upd) == before and upd.restarts == [True, True]


def test_a_rollback_that_already_moved_the_checkout_finishes_but_does_not_restart_under_a_stop(
        upd, stops, monkeypatch):
    """Stopping between the checkout and its packages would leave old code on new packages, so
    the stops are read before the first change and before the restart, not between."""
    lock = hub_update_apply.DEPENDENCY_LOCK
    installs = []
    monkeypatch.setattr(hub_update_apply, "install_dependencies", lambda log: installs.append(_head(upd)) or True)
    monkeypatch.setattr(hub_update_apply, "uninstall_packages", lambda names, log: True)
    before, target = _updated(upd, files={lock: "pkg==2.0 --hash=sha256:" + "0" * 64 + "\n", STORE: "# v2\n"})
    hub_update_apply.verify_after_restart(lambda: {"ready": True, "version": "1.1.0", "commit": target},
                                          deadline=1, sleep=lambda _s: None)
    card = upd.client.post("/api/admin/ops/update/rollback", headers=ADMIN, json={"restore_data": True})
    assert card.status_code == 202, card.text
    real = hub_update_apply._git

    def git(*args, **kwargs):
        done = real(*args, **kwargs)
        if args[:2] == ("reset", "--keep"):
            estop.engage("pressed right after the checkout moved")
        return done

    monkeypatch.setattr(hub_update_apply, "_git", git)
    done = _accept(upd, card.json()["task_id"])
    assert done["status"] == "ok" and done["restart"] == "manual"
    assert _head(upd) == before and installs == [target, before]
    assert backup.pending_restore() is not None and upd.restarts == [True]


def test_a_rollback_card_accepted_while_an_update_is_held_leaves_the_update_in_flight(upd, stops):
    before, target = _updated(upd)
    estop.engage("h084 drill")
    for _ in range(hub_update_apply.max_boots() + 1):
        assert hub_update_apply.boot_guard() is False
    held = hub_update_apply.current()
    payload = {"operation": hub_update_apply.ROLLBACK_KIND, "receipt": "older", "from": target, "to": before,
               "backup": None, "restore_data": False, "dependencies_changed": False}
    hub_update_apply._remember_card(hub_update_apply.ROLLBACK_KIND, 77, payload)
    upd.orch.autonomy.tasks[77] = SimpleNamespace(id=77, kind=hub_update_apply.ROLLBACK_KIND, title="older card",
                                                  payload=payload, risk_tier=3, autonomy_level="ask",
                                                  decided_by="", decision="")
    done = _accept(upd, 77)
    assert done["status"] == "refused" and done["reason"] == "update_in_progress"
    assert hub_update_apply.current() == held and _head(upd) == target


@every_stop
async def test_update_asked_in_chat_under_a_stop_queues_no_card(upd, stops, stop):
    reason, engage, lift = STOPS[stop]
    target = _publish(upd)
    hub_update_apply._write_trust({"mode": "pinned", "commit": target}, "owner", 1)
    upd.orch.autonomy.queue = SimpleNamespace(pending_decisions=lambda **_kw: [])
    engage(stops)
    refused = await build_default_registry().dispatch("/update", orch=upd.orch, principal=OWNER)
    named = "emergency stop" if reason == "estop_engaged" else "kill switch"
    assert "refused" in refused.reply and named in refused.reply
    assert upd.orch.autonomy.tasks == {}
    lift(stops)
    queued = await build_default_registry().dispatch("/update", orch=upd.orch, principal=OWNER)
    assert "card #1 queued" in queued.reply


@every_stop
async def test_restart_asked_in_chat_under_a_stop_queues_no_card(rig, stops, stop):
    reason, engage, lift = STOPS[stop]
    rig.orch.kill_switch = stops.switch
    engage(stops)
    with pytest.raises(AssertionError, match=reason):
        await _ask_in_chat(rig)
    assert rig.queue.pending_decisions(kind="hub.restart") == []
    lift(stops)
    assert await _ask_in_chat(rig) > 0


@pytest.mark.parametrize("when", ["before_arming", "while_draining"])
async def test_an_approved_chat_restart_does_not_stop_the_hub_under_the_emergency_stop(rig, stops, monkeypatch, when):
    task_id = await _ask_in_chat(rig)
    await rig.worker.apply_decision(task_id, "accept", decided_by="owner")
    if when == "before_arming":
        estop.engage("h084 drill")
    else:
        real = rig.runtime.wait_idle

        async def drained(*args, **kwargs):
            done = await real(*args, **kwargs)
            estop.engage("pressed while the hub drained")
            return done

        monkeypatch.setattr(rig.runtime, "wait_idle", drained)
    await rig.worker.tick()
    assert "stop" not in rig.effects and rig.runtime.snapshot()["accepting"]


def test_every_refusal_of_a_stopped_request_has_words_in_chat():
    from agents.core import restart_command, update_commands

    for reason in ("estop_engaged", "kill_switch_engaged"):
        assert "refused" in restart_command._REFUSALS[reason] and "refused" in update_commands._REFUSALS[reason]


def test_an_approved_restore_is_staged_but_does_not_restart_the_hub_under_a_stop(upd, stops):
    path = Path(backup.create_backup()["archive"])
    stat = path.stat()
    task = SimpleNamespace(id=9, kind="backup.restore", decided_by="owner", decision="accept",
                           payload={"name": path.name, "bytes": stat.st_size, "mtime": stat.st_mtime,
                                    "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
    estop.engage("h084 drill")
    done = asyncio.run(backup.apply_approved(task, upd.orch))
    assert done["status"] == "ok" and done["restart"] == "manual" and "restart the hub" in done["action_needed"]
    assert upd.restarts == [] and backup.pending_restore()["name"] == path.name


# ── /reload_skills ───────────────────────────────────────────────────────────────

@every_stop
async def test_reload_skills_is_refused_under_a_stop_and_works_once_it_is_lifted(cast, stops, stop):
    reason, engage, lift = STOPS[stop]
    cast.orch.kill_switch = stops.switch
    registry = cast.live.skills
    _write_skill(cast.root, "beta", "Beta")
    engage(stops)
    held = await _command(cast, "/reload_skills")
    assert _names_the_stop(held.reply, reason) and "nothing changed" in held.reply
    assert cast.live.skills is registry and cast.live.get_skill("Beta") is None
    lift(stops)
    assert "Beta" in (await _command(cast, "/reload-skills")).reply
    assert cast.live.get_skill("Beta") is not None


async def test_a_stop_engaged_during_the_skill_scan_keeps_the_live_registry(cast, stops, monkeypatch):
    entered, release = _hold_stage(monkeypatch)
    registry = cast.live.skills
    _write_skill(cast.root, "beta", "Beta")
    running = asyncio.create_task(_command(cast, "/reload_skills"))
    assert await asyncio.to_thread(entered.wait, 4)
    estop.engage("pressed during the scan")
    release.set()
    assert "nothing changed" in (await running).reply
    assert cast.live.skills is registry


def _saved_mcp(cast, stops, monkeypatch, *servers):
    from agents.core.mcp.client import MCPManager

    cast.orch.mcp, cast.orch.kill_switch = MCPManager(), stops.switch
    for server in servers:
        cast.orch.mcp.register(server)
    _saved_fixture(cast.orch.mcp, monkeypatch)


def _names_the_stop(reply, reason):
    """Which stop it is, and how to lift it."""
    words = (("emergency stop is engaged", "/resume") if reason == "estop_engaged"
             else ("kill switch stop is engaged", "Trust, Emergency stop"))
    return all(w in reply for w in words)


@every_stop
async def test_reload_mcp_under_a_stop_names_it_and_answers_once_it_is_lifted(cast, stops, monkeypatch, stop):
    reason, engage, lift = STOPS[stop]
    _saved_mcp(cast, stops, monkeypatch)
    engage(stops)
    held = (await _command(cast, "/reload-mcp")).reply
    assert _names_the_stop(held, reason) and "nothing changed" in held
    lift(stops)
    preview = (await _command(cast, "/reload-mcp")).reply
    confirm = re.search(r"/reload_mcp confirm \S+", preview).group(0)
    # a stop engaged between the preview and its confirmation is named too
    engage(stops)
    held = (await _command(cast, confirm)).reply
    assert _names_the_stop(held, reason) and "nothing changed" in held
    assert "cleared" in (await _command(cast, "/reload_mcp cancel")).reply     # still usable


@pytest.mark.parametrize("read", [1, 2, 3, 5], ids=["preview", "confirm", "apply", "second_server"])
async def test_a_stop_engaged_while_reload_mcp_reads_the_saved_servers_is_named(cast, stops, monkeypatch, read):
    from agents.core import mcp_reload_confirmation as confirmation

    _saved_mcp(cast, stops, monkeypatch, FakeServer("one"), FakeServer("two"))
    real, reads = confirmation._read_saved_config, []

    def slow(manager):
        reads.append(1)
        if len(reads) == read:
            estop.engage("pressed during the read")
        return real(manager)

    monkeypatch.setattr(confirmation, "_read_saved_config", slow)
    reply = (await _command(cast, "/reload-mcp")).reply
    if read > 1:
        reply = (await _command(cast, re.search(r"/reload_mcp confirm \S+", reply).group(0))).reply
    assert len(reads) == read and _names_the_stop(reply, "estop_engaged")
    # once the servers are being changed the answer never says that nothing changed
    assert ("nothing changed" in reply) == (read < 3)


async def test_reload_mcp_names_a_halt_of_mcp_alone(cast, stops, monkeypatch):
    _saved_mcp(cast, stops, monkeypatch)
    cast.orch.mcp.host.kill_switch = lambda: stops.switch
    stops.switch.engage(scope="mcp", reason="h084 drill")
    assert _names_the_stop((await _command(cast, "/reload-mcp")).reply, "kill_switch_engaged")


# ── the way out stays open under a stop ──────────────────────────────────────────

async def test_the_owner_can_lift_the_stop_from_chat_and_read_the_update_status_under_it(upd, stops):
    registry = build_default_registry()
    queue = SimpleNamespace(list=lambda **_kw: [])
    orch = SimpleNamespace(autonomy=SimpleNamespace(queue=queue), autonomy_queue=queue)
    await registry.dispatch("/pause update went wrong", orch=orch, principal=OWNER)
    assert hub_update.restart_halt() == "estop_engaged"
    status = await registry.dispatch("/update status", orch=orch, principal=OWNER)
    assert "No update activity" in status.reply
    assert "lifted" in (await registry.dispatch("/pause off", orch=orch, principal=OWNER)).reply
    assert hub_update.restart_halt() is None


def test_a_person_at_the_machine_can_roll_back_offline_under_a_stop(upd, stops, monkeypatch, capsys):
    from agents.cli import nerva
    from agents.core import install_identity

    monkeypatch.setattr(install_identity, "hub_lock_held_elsewhere", lambda root=None: False)
    before, _target = _updated(upd)
    estop.engage("h084 drill")
    for _ in range(hub_update_apply.max_boots() + 1):
        assert hub_update_apply.boot_guard() is False
    assert hub_update_apply.current()["rollback_held"] == "estop_engaged"
    assert nerva.main(["update", "rollback", "--offline", "--yes"]) == 0
    assert "moved back" in capsys.readouterr().out
    assert _head(upd) == before and upd.restarts == [True]      # moved back, never restarted by itself
    assert "rollback_held" not in hub_update_apply.current()
    assert estop.is_engaged()                                   # and the stop is still on
