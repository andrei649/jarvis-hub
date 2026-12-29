"""H160: restarting or updating Nerva from the HUD is governed, and its log is live to the end.

Everything goes through the hub's own routes. The restart crosses the real Action Kernel
binding with a real approval policy, queue and worker; the log is read from the real
``/api/admin/ops/actions/stream``. The process stopper is a recording double, except in the
last test, which restarts a real ``serve.py`` and follows one action through both processes.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import signal
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest

from agents.core import estop, hub_restart, hub_restart_request, hub_update, hub_update_apply
from agents.core.autonomy import irreversible
from agents.core.autonomy.executor import TaskExecutor
from agents.core.autonomy.policy import AutonomyPolicy
from agents.core.autonomy.queue import TaskQueue
from agents.core.autonomy.worker import AutonomyWorker
from agents.core.kernel import Decision, Verdict, authorize, revalidate
from agents.core.kernel.binding import MediationKernelBridge
from agents.core.security.capability import KillSwitch
from tests.service_manager_rig import free_port, wait_for
from tests.test_task_mediation_evidence import NOW_MS, _head_anchor, _signer

REPO = Path(__file__).resolve().parents[1]
ADMIN = {"X-Admin-Token": "adm-h160-synthetic"}
STREAM = "/api/admin/ops/actions/stream"
RESTART = "/api/admin/ops/restart"
CONFIRM = {"confirm": "restart"}


class _Log:
    def __init__(self):
        self.rows = []

    def record(self, actor, action, why, metadata=None, **_kw):
        self.rows.append((action, why))

    def log(self, event):
        self.rows.append((event.action_taken, event.content_preview))


@pytest.fixture
def hub(tmp_path, monkeypatch):
    """The hub's routes over a real approval policy, queue and worker."""
    from fastapi.testclient import TestClient

    from agents import web
    from agents.core.routers import ops as ops_router

    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "0")
    root = tmp_path / "install"
    root.mkdir()
    monkeypatch.setattr(estop, "install_root", lambda: root)
    monkeypatch.setattr(hub_update, "RESTART_DELAY_S", 0.02)
    hub_update.reset_for_tests()
    hub_restart.reset()
    stopped: list[bool] = []
    hub_restart.install(lambda: stopped.append(True))
    monkeypatch.setattr(web, "ADMIN_TOKEN", ADMIN["X-Admin-Token"])
    monkeypatch.setattr(web, "USER_TOKEN", "usr-h160-synthetic")
    monkeypatch.setattr(web.app, "dependency_overrides", {})
    queue = TaskQueue(str(tmp_path / "queue.db")).initialize()
    switch = KillSwitch(path=tmp_path / "kill_switch.json")
    worker = AutonomyWorker(queue, policy=AutonomyPolicy(mode="auto"), kill_switch=switch)
    orch = SimpleNamespace(autonomy=worker, autonomy_queue=queue, kill_switch=switch, audit=_Log(),
                           intent_log=_Log())
    _wire(worker, orch)
    monkeypatch.setattr(ops_router, "get_orch", lambda: orch)
    yield SimpleNamespace(client=TestClient(web.app), app=web.app, orch=orch, worker=worker, queue=queue,
                          stopped=stopped, switch=switch, tmp=tmp_path)
    hub_restart.reset()
    hub_update.reset_for_tests()
    queue.close()


def _wire(worker, orch):
    executor = TaskExecutor(execution_guard=worker.execution_allowed)

    async def execute(task):
        return await irreversible.execute(task, orch=orch)

    for kind in irreversible.kinds():
        executor.register(kind, execute)
    worker.executor = executor.execute


def _until(check, what, seconds=10.0):
    return wait_for(check, what=what, seconds=seconds)


def _action(hub, action_id):
    return hub.client.get(f"/api/admin/ops/actions/{action_id}", headers=ADMIN).json()


async def _follow(app, until, *, during=None, headers=ADMIN, seconds=10.0):
    """Read the live log as the page does until ``until(frames)``: (frames, whether the hub
    ended it). ``during(frames)`` runs after each frame."""
    frames, ended = [], asyncio.Event()
    enough = asyncio.Event()

    async def receive():
        await enough.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        if message["type"] == "http.response.start":
            assert message["status"] == 200, message
        for line in message.get("body", b"").decode().splitlines():
            if line.startswith("data: "):
                frames.append(json.loads(line[6:]))
                if during is not None:
                    during(frames)
                if until(frames):
                    enough.set()

    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET", "path": STREAM,
             "raw_path": STREAM.encode(), "query_string": b"", "scheme": "http", "root_path": "",
             "client": ("127.0.0.1", 1), "server": ("127.0.0.1", 8080),
             "headers": [(b"host", b"127.0.0.1:8080"),
                         *((k.lower().encode(), v.encode()) for k, v in headers.items())]}

    async def run():
        await app(scope, receive, send)
        ended.set()

    task = asyncio.create_task(run())
    done, _ = await asyncio.wait({task, asyncio.create_task(enough.wait())}, timeout=seconds,
                                 return_when=asyncio.FIRST_COMPLETED)
    assert done, frames
    by_hub = ended.is_set() and not enough.is_set()
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    return frames, by_hub


def _lines(frames):
    """The log a page that only appends what it is sent ends up with."""
    shown, have = [], None
    for frame in frames:
        if frame["action"] is None:
            continue
        if have is None or frame["action"]["id"] != have[0] or frame["from"] != have[1]:
            shown = []
        shown += frame["lines"]
        have = (frame["action"]["id"], frame["from"] + len(frame["lines"]))
    return shown


# ── the action is governed ────────────────────────────────────────────────────

@pytest.mark.parametrize("kernel_switch", ["0", "1"])
def test_a_confirmed_restart_crosses_the_action_kernel_as_host_control(hub, monkeypatch, kernel_switch):
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", kernel_switch)
    accepted = hub.client.post(RESTART, headers=ADMIN, json=CONFIRM)
    assert accepted.status_code == 202 and accepted.json()["restart"] == "requested"
    _until(lambda: hub.stopped, "the hub was asked to stop")
    decided = [row for row in hub.orch.intent_log.rows if row[0] == "authorize:host.control"]
    assert len(decided) == 1 and decided[0][1].startswith("grant:")
    assert any("control gate" in line for line in _action(hub, accepted.json()["id"])["lines"])


def test_a_denied_restart_stops_nothing_and_says_why(hub, monkeypatch):
    kernel = lambda action: Decision(Verdict.DENY, reason="drill: not now")  # noqa: E731
    monkeypatch.setattr("agents.core.kernel.binding.make_action_kernel", lambda _orch: kernel)
    refused = hub.client.post(RESTART, headers=ADMIN, json=CONFIRM)
    assert refused.status_code == 403 and refused.json()["error"] == "kernel_denied"
    assert "drill: not now" in refused.json()["detail"] and "the way it was started" in refused.json()["detail"]
    assert ("ops_restart_refused", "hub restart refused: kernel_denied") in hub.orch.audit.rows
    time.sleep(0.1)
    assert hub.stopped == [] and hub_update._ACTIONS == {}


@pytest.mark.parametrize("broken", ["raises", "no_policy"])
def test_a_gate_that_cannot_answer_refuses_the_restart(hub, monkeypatch, broken):
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    if broken == "raises":
        monkeypatch.setattr(hub.worker.policy, "decide", lambda *_a, **_k: 1 / 0)
    else:
        hub.orch.autonomy = None
    refused = hub.client.post(RESTART, headers=ADMIN, json=CONFIRM)
    assert refused.status_code == 503 and refused.json()["error"] == "kernel_unavailable"
    time.sleep(0.1)
    assert hub.stopped == []


@pytest.mark.parametrize("mode", ["ask", "off"])
def test_where_the_owner_is_asked_first_the_restart_is_a_card_and_runs_once_when_accepted(hub, mode):
    hub.worker.policy.mode = mode
    asked = hub.client.post(RESTART, headers=ADMIN, json=CONFIRM)
    assert asked.status_code == 202 and asked.json()["status"] == "pending_approval"
    card = hub.queue.get(asked.json()["task_id"])
    assert card.kind == "host.control" and card.status == "blocked" and card.risk_tier == 3
    assert "restart" in json.dumps(card.payload["preview"]).lower()
    again = hub.client.post(RESTART, headers=ADMIN, json=CONFIRM)
    assert again.json()["task_id"] == card.id                     # a second click is the same card

    async def run():
        await hub.worker.tick()
        assert hub.stopped == []                                   # nothing before the accept
        await hub.worker.apply_decision(card.id, "accept", decided_by="owner")
        await hub.worker.tick()

    asyncio.run(run())
    done = hub.queue.get(card.id)
    assert done.status == "done", done.result
    _until(lambda: hub.stopped, "the hub was asked to stop")
    assert "the owner accepted the approval card" in " ".join(_action(hub, done.result["action_id"])["lines"])
    # the same accepted card, run again after a crash, restarts nothing
    hub_update.reset_for_tests()
    assert asyncio.run(irreversible.execute(done, orch=hub.orch))["reason"] == "not_requested"
    assert hub.stopped == [True]


def test_a_rejected_an_edited_and_a_denied_card_restart_nothing(hub, monkeypatch):
    hub.worker.policy.mode = "ask"

    async def decide(decision, **more):
        card = hub.client.post(RESTART, headers=ADMIN, json=CONFIRM).json()["task_id"]
        await hub.worker.apply_decision(card, decision, decided_by="owner", **more)
        await hub.worker.tick()
        return hub.queue.get(card)

    assert asyncio.run(decide("reject")).status == "rejected"
    card = hub.queue.get(hub.client.post(RESTART, headers=ADMIN, json=CONFIRM).json()["task_id"])
    edited = SimpleNamespace(id=card.id, kind=card.kind, payload={**card.payload, "target": "another"},
                             decided_by="owner", decision="accept")
    assert asyncio.run(irreversible.execute(edited, orch=hub.orch))["reason"] == "payload_changed"
    kernel = lambda action: Decision(Verdict.DENY, reason="drill")  # noqa: E731
    monkeypatch.setattr("agents.core.kernel.binding.make_action_kernel", lambda _orch: kernel)
    accepted = SimpleNamespace(id=card.id, kind=card.kind, payload=dict(card.payload), decided_by="owner",
                               decision="accept")
    assert asyncio.run(irreversible.execute(accepted, orch=hub.orch))["reason"] == "kernel_denied"
    time.sleep(0.1)
    assert hub.stopped == []


def test_with_the_signed_queue_enforced_the_accepted_card_restarts_too(hub, tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    path, signer = tmp_path / "signed.db", _signer()
    queue = TaskQueue(str(path), mediation_mode="enforce", mediation_signer=signer,
                      mediation_head_anchor=_head_anchor(path), mediation_scope="global",
                      mediation_policy_revision="h160", mediation_clock_ms=lambda: NOW_MS).initialize()
    policy = AutonomyPolicy(mode="ask")

    def kernel(action, **_kw):
        return authorize(action, policy=policy)

    kernel.revalidate = lambda action, capability=None, **kw: revalidate(action, policy=policy, **kw)
    worker = AutonomyWorker(queue, policy=policy, kernel=MediationKernelBridge(kernel), kill_switch=hub.switch,
                            mediation_signer=signer, mediation_clock_ms=lambda: NOW_MS)
    hub.orch.autonomy, hub.orch.autonomy_queue = worker, queue
    _wire(worker, hub.orch)
    try:
        asked = hub.client.post(RESTART, headers=ADMIN, json=CONFIRM)
        assert asked.json()["status"] == "pending_approval", asked.text

        async def run():
            await worker.apply_decision(asked.json()["task_id"], "accept", decided_by="owner")
            await worker.tick()

        asyncio.run(run())
        assert queue.get(asked.json()["task_id"]).status == "done"
        _until(lambda: hub.stopped, "the hub was asked to stop")
    finally:
        queue.close()


def test_an_approval_mode_changed_after_the_answer_left_still_holds_the_restart(hub, monkeypatch):
    monkeypatch.setattr(hub_update, "RESTART_DELAY_S", 0.2)
    accepted = hub.client.post(RESTART, headers=ADMIN, json=CONFIRM)
    hub.worker.policy.mode = "off"
    held = _until(lambda: (a := _action(hub, accepted.json()["id"]))["status"] == "failed" and a, "it was held")
    assert held["lines"][-1] == "not restarted: approval_required" and hub.stopped == []
    assert not hub_update._carried_file().exists()


def test_a_hub_that_cannot_stop_itself_after_all_says_so(hub, monkeypatch):
    monkeypatch.setattr(hub_restart, "request", lambda _reason: False)
    accepted = hub.client.post(RESTART, headers=ADMIN, json=CONFIRM)
    ended = _until(lambda: (a := _action(hub, accepted.json()["id"]))["status"] == "failed" and a, "it ended")
    assert ended["lines"][-1] == "not restarted: this hub cannot restart itself"
    assert not hub_update._carried_file().exists()


# ── the log is live, and goes on until the action is over ─────────────────────

def test_the_live_log_is_the_owners_only(hub):
    for headers in ({}, {"X-User-Token": "usr-h160-synthetic"}):
        assert hub.client.get(STREAM, headers=headers).status_code in (401, 403)


def test_an_install_step_is_shown_while_it_runs_not_after_it(hub, monkeypatch):
    """The page sees the installer's first line while the installer still waits; the receipt
    keeps only the end of what it printed."""
    go = hub.tmp / "go"
    script = ("import pathlib, sys, time\nprint('Collecting pkg')\n"
              f"while not pathlib.Path({str(go)!r}).exists(): time.sleep(0.02)\n"
              "[print('wheel', n) for n in range(250)]\nprint('installed', file=sys.stderr)")
    monkeypatch.setattr(hub_update_apply, "_pip_environment_ready", lambda log: True)
    monkeypatch.setattr(hub_update_apply, "_pip_argv", lambda lock: [sys.executable, "-c", script])
    record, receipt = hub_update._new_action("update"), {"log": []}
    log = hub_update_apply._Logger(record, receipt)

    def install():
        log("target trusted")
        ok = hub_update_apply.install_dependencies(log)
        hub_update._finish(record, "ok" if ok else "failed")

    waited = []

    def during(frames):
        if "Collecting pkg" in _lines(frames) and not go.exists():
            assert frames[-1]["action"]["status"] == "running"
            waited.append(True)
            go.write_text("", encoding="utf-8")

    async def run():
        worker = threading.Thread(target=install)
        worker.start()
        try:
            return await _follow(hub.app, lambda f: f[-1]["action"] and f[-1]["action"]["status"] != "running",
                                 during=during, seconds=30)
        finally:
            go.write_text("", encoding="utf-8")
            await asyncio.to_thread(worker.join)

    frames, _ = asyncio.run(run())
    assert waited and frames[-1]["action"]["status"] == "ok" and _lines(frames)[-1] == "installed"
    # a full log keeps how it ended, and says how much it dropped
    kept = hub_update.view(record["id"])
    assert len(kept["lines"]) == hub_update.MAX_LOG_LINES and kept["dropped"] == 254 - hub_update.MAX_LOG_LINES
    assert receipt["log"][0] == "target trusted" and receipt["log"][-1] == "installed"
    assert len(receipt["log"]) == 22


def _new_process():
    """The hub that starts next: nothing in memory, the same data folder."""
    hub_update.reset_for_tests()
    hub_restart.reset()


def test_the_restart_log_goes_on_in_the_hub_that_starts_next_until_it_is_ready(hub, monkeypatch):
    async def before():
        accepted = {}

        def ask():
            accepted.update(hub.client.post(RESTART, headers=ADMIN, json=CONFIRM).json())

        asking = asyncio.create_task(asyncio.to_thread(ask))
        frames, by_hub = await _follow(hub.app, lambda _f: False)
        await asking
        return accepted["id"], frames, by_hub

    action_id, frames, by_hub = asyncio.run(before())
    assert by_hub                                   # the stream lets go; it never holds the stop
    last = frames[-1]["action"]
    # asked to stop is not done: a page that comes back too early is not told "ok"
    assert last["id"] == action_id and last["status"] == "running" and last["phase"] in (None, "restarting")
    assert _action(hub, action_id)["status"] == "running" and _action(hub, action_id)["phase"] == "restarting"
    first = _action(hub, action_id)["lines"]

    _new_process()
    answers = iter([False, False, True])
    monkeypatch.setattr(hub_update_apply, "http_probe", lambda: {"ready": next(answers, True)})
    hub_update_apply.on_boot()
    frames, _ = asyncio.run(_follow(hub.app, lambda f: f[-1]["action"]["status"] != "running"))
    assert frames[0]["action"]["id"] == action_id and frames[-1]["action"]["status"] == "ok"
    log = _lines(frames)
    assert log[:len(first)] == first
    assert log[len(first)].startswith("Nerva started again 0 s later: version ") and log[-1] == "ready: Nerva is back"
    # one restart, one report: the next start has nothing left to take up
    _new_process()
    assert hub_update.resume_after_restart() is None and hub_update.snapshot() is None


def test_a_start_that_never_gets_ready_or_came_too_late_ends_as_failed(hub):
    def carried(stopped_at):
        record = hub_update._new_action("restart")
        hub_update._log(record, "stopping")
        hub_update.carry_over(record)
        row = json.loads(hub_update._carried_file().read_text(encoding="utf-8"))
        hub_update._carried_file().write_text(json.dumps({**row, "stopped_at": stopped_at}), encoding="utf-8")
        _new_process()

    carried(time.time())
    hub_update.resume_after_restart(lambda: {"ready": False}, wait=0, background=False)
    shown = hub_update.snapshot()
    assert shown["status"] == "failed" and "did not report ready" in shown["lines"][-1]
    carried(time.time() - 3 * 3600)
    hub_update.resume_after_restart(lambda: {"ready": True}, background=False)
    shown = hub_update.snapshot()
    assert shown["status"] == "failed" and "started again 3 h later" in shown["lines"][1]
    assert "did not come back by itself" in shown["lines"][-1]


@pytest.mark.parametrize("damage", [b"", b"\xff\xfe", b"[]", b'{"id": "../../etc", "kind": "restart", "lines": [],'
                                    b' "started_at": 1, "stopped_at": 1}',
                                    b'{"id": "0123456789abcdef", "kind": "restart", "lines": [],'
                                    b' "started_at": 1, "stopped_at": -Infinity}'])
def test_a_damaged_record_of_the_last_restart_never_holds_the_start(hub, damage):
    path = hub_update._carried_file()
    path.parent.mkdir(parents=True)
    path.write_bytes(damage)
    hub_update_apply.on_boot()
    assert hub_update.snapshot() is None and not path.exists()


def test_a_restart_log_that_cannot_be_taken_up_never_costs_an_update_its_check(hub, monkeypatch):
    checked = threading.Event()
    monkeypatch.setattr(hub_update, "resume_after_restart", lambda: 1 / 0)
    monkeypatch.setattr(hub_update_apply, "current", lambda: {"id": "r1", "kind": "update", "phase": "restarting"})
    monkeypatch.setattr(hub_update_apply, "verify_after_restart", checked.set)
    hub_update_apply.on_boot()
    assert checked.wait(5)


def test_a_rollback_whose_restart_a_stop_holds_is_not_shown_as_still_running(hub):
    """Else the panel would wait for it for good, with the restart it needs switched off."""
    receipt = {"id": "r1", "kind": "update", "action_id": "0123456789abcdef"}
    hub_update.adopt(receipt["action_id"], "update", lines=["rolling back"])
    assert hub_update.snapshot()["reporting"] is True
    done = hub_update_apply._finish_moved_back(receipt, hub_update_apply._logger_for(receipt), "self",
                                               lambda: "estop_engaged")
    assert done["restart"] == "manual" and hub.stopped == []
    shown = _action(hub, receipt["action_id"])
    assert (shown["status"], shown["phase"]) == ("failed", "restart_needed")
    assert shown["lines"][-2:] == ["not restarted: estop_engaged", "restart Nerva to run the previous commit"]


def test_taking_up_the_last_restart_holds_no_new_one(hub):
    hub_update.carry_over(hub_update._new_action("restart"))
    _new_process()
    hub_restart.install(lambda: hub.stopped.append(True))
    never = threading.Event()
    hub_update.resume_after_restart(lambda: {"ready": never.is_set()}, sleep=lambda _s: never.wait(0.01))
    assert hub_update.snapshot()["status"] == "running"
    assert hub.client.post(RESTART, headers=ADMIN, json=CONFIRM).status_code == 202
    never.set()
    _until(lambda: hub.stopped, "the second restart went on")


# ── an update, from the accepted card to the verdict of the hub it restarted into ─

from tests.test_h624_update_apply import _accept, _head, _pin, _publish, _request_apply, upd  # noqa: E402, F401


@pytest.mark.parametrize("healthy", [True, False])
def test_an_update_is_one_live_log_from_the_accepted_card_to_its_verdict(upd, monkeypatch, healthy):  # noqa: F811
    from agents import web

    monkeypatch.setattr(web, "ADMIN_TOKEN", ADMIN["X-Admin-Token"])
    before, target = _head(upd), _publish(upd)
    _pin(target)
    upd.client.headers.update(ADMIN)
    task_id = upd.client.post("/api/admin/ops/update/apply", json={}).json()["task_id"]
    follow = lambda until: _follow(web.app, until, seconds=60)  # noqa: E731

    async def accepted():
        applying = asyncio.create_task(asyncio.to_thread(_accept, upd, task_id))
        frames, by_hub = await follow(lambda _f: False)
        assert (await applying)["status"] == "ok"
        return frames, by_hub

    frames, by_hub = asyncio.run(accepted())
    action_id = frames[-1]["action"]["id"]
    assert by_hub and frames[-1]["action"]["kind"] == "update"
    assert {"backed_up", "restarting"} & {f["action"]["phase"] for f in frames if f["action"]}
    assert any(line.startswith("backing up the data") for line in _lines(frames))
    # the update is not over because the old hub did its part
    assert upd.client.get(f"/api/admin/ops/actions/{action_id}").json()["status"] == "running"

    def boot(ready):
        hub_update.reset_for_tests()
        hub_restart.reset()
        hub_restart.install(lambda: upd.restarts.append(True))
        hub_update_apply._BOOT["commit"] = None
        monkeypatch.setattr(hub_update_apply, "http_probe", lambda: {
            "ready": ready, "version": "1.1.0" if _head(upd) == target else "1.0.0", "commit": _head(upd)})
        monkeypatch.setattr(hub_update_apply, "verify_seconds", lambda: 0)
        hub_update_apply.on_boot()

    boot(healthy)
    ended = lambda f: f[-1]["action"]["status"] != "running"  # noqa: E731
    frames, by_hub = asyncio.run(follow(ended))
    assert frames[0]["action"]["id"] == action_id
    if not healthy:
        assert by_hub and frames[-1]["action"]["status"] == "running" and _head(upd) == before
        assert any("post-restart check failed" in line for line in _lines(frames))
        boot(True)                                             # the previous code starts
        frames, _ = asyncio.run(follow(ended))
        assert frames[-1]["action"]["id"] == action_id
    end = frames[-1]["action"]
    assert end["status"] == ("ok" if healthy else "failed")
    assert _lines(frames)[-1] == ("update verified" if healthy else "update rolled back")
    assert any(line.startswith("checkout fast-forwarded") for line in _lines(frames))


@pytest.mark.parametrize("phase", ["backed_up", "fast_forwarded", "dependencies_installed", "rolling_back"])
def test_an_update_cut_off_in_the_middle_is_not_shown_as_still_running(hub, monkeypatch, phase):
    """The hub died while it worked: nothing goes on with it, so the log says where it stopped."""
    hub_update_apply._save_current({"id": "r1", "kind": "update", "phase": phase, "log": ["target trusted"],
                                    "action_id": "0123456789abcdef", "from": "a" * 40, "to": "b" * 40})
    hub_update_apply.on_boot()
    shown = _action(hub, "0123456789abcdef")
    assert shown["status"] == "failed" and shown["lines"][0] == "target trusted"
    assert f"cut off at: {phase.replace('_', ' ')}" in shown["lines"][-1]
    assert hub_update_apply.current()["phase"] == phase        # the receipt is left as it was


def test_an_update_that_does_not_go_through_says_why_in_its_log(upd, monkeypatch):  # noqa: F811
    """The page under a failed action reads: the last lines say why."""
    from agents import web

    monkeypatch.setattr(web, "ADMIN_TOKEN", ADMIN["X-Admin-Token"])
    upd.client.headers.update(ADMIN)
    _pin(_publish(upd))

    def last_line():
        task_id = upd.client.post("/api/admin/ops/update/apply", json={}).json()["task_id"]
        with monkeypatch.context() as broken:
            broken.setattr(*fault)
            _accept(upd, task_id)
        shown = hub_update.snapshot()
        assert shown["status"] == "failed", shown
        return shown["lines"][-1]

    fault = (hub_update_apply, "_dirty", lambda: None)
    assert last_line() == "update refused: git status failed"
    assert hub_update_apply.receipts(1)[0]["log"][-1] == "update refused: git status failed"
    fault = (hub_update, "restart_halt", lambda *_a: "estop_engaged")
    assert "the emergency stop is engaged" in last_line()
    fault = (hub_update_apply, "verify_target", lambda *_a: 1 / 0)      # no receipt closes this one
    assert last_line() == "update stopped by an error (ZeroDivisionError); the server log has the details"


# ── the real thing ────────────────────────────────────────────────────────────

@pytest.mark.skipif(os.name != "posix", reason="serve.py re-executes itself in place on POSIX only")
def test_a_real_hub_restarts_from_the_route_and_one_log_covers_both_processes(tmp_path):
    port = free_port()
    env = {"PATH": os.environ.get("PATH", os.defpath), "HOME": str(tmp_path), "LANG": "C.UTF-8", "PYTHONUTF8": "1",
           "JARVIS_HOME": str(tmp_path / "data"), "JARVIS_PORT": str(port), "JARVIS_TESTING": "1",
           "JARVIS_SHUTDOWN_TIMEOUT": "30", "TMPDIR": str(tmp_path)}
    journal = tmp_path / "journal"

    def ask(path, body=None):
        request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers={"content-type": "application/json"},
                                         data=None if body is None else json.dumps(body).encode())
        return urllib.request.urlopen(request, timeout=20)  # nosec B310 - loopback

    def ready():
        with contextlib.suppress(OSError, ValueError):
            return json.loads(ask("/readyz").read())["ready"]

    def text():
        return journal.read_text(encoding="utf-8", errors="replace")

    def frames(reply):
        with contextlib.suppress(OSError):
            for line in reply:
                if line.startswith(b"data: "):
                    yield json.loads(line[6:])

    with open(journal, "ab") as out:
        hub = subprocess.Popen([sys.executable, str(REPO / "serve.py")], cwd=REPO, env=env, stdout=out, stderr=out,
                               stdin=subprocess.DEVNULL)
    try:
        wait_for(ready, what="the hub is ready", log=text)
        first = ask(STREAM)
        next(frames(first))                                  # connected, nothing under way
        action_id = json.loads(ask(RESTART, CONFIRM).read())["id"]
        seen = list(frames(first))                           # to the end: the old process let go
        assert seen[-1]["action"]["id"] == action_id and seen[-1]["action"]["status"] == "running"
        rest = []

        def ended():                                         # as the page: connect again until it is over
            rest.clear()
            with contextlib.suppress(OSError):               # the old process may still answer once
                for frame in frames(ask(STREAM)):
                    rest.append(frame)
                    if frame["action"] and frame["action"]["status"] != "running":
                        return True

        wait_for(ended, what="the restart is over", log=text)
        assert rest[0]["action"]["id"] == action_id and rest[-1]["action"]["status"] == "ok"
        log = _lines(rest)
        assert log[0].startswith("restart requested") and any("control gate" in line for line in log)
        assert any("started again" in line for line in log) and log[-1] == "ready: Nerva is back"
        # a page that still follows the log never holds an ordinary stop
        following = ask(STREAM)
        next(frames(following))
        hub.send_signal(signal.SIGTERM)
        hub.wait(25)                                         # it may wait 30 s for open requests
        following.close()
    finally:
        if hub.poll() is None:
            hub.kill()
            hub.wait()
