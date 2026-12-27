"""H013 — one update of an install at a time, and a receipt that proves which process serves it.

Real git checkouts and real processes: the hub that starts after an update, and another hub that
is updating the same checkout from a data folder of its own, each run in a Python of their own.
"""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from agents.cli.client import HubClient
from agents.cli.nerva import Context, main
from agents.core import hub_restart, hub_update_apply, install_identity
from tests.test_h624_update_apply import (  # noqa: F401 — the fixture and its helpers
    ADMIN,
    _accept,
    _head,
    _pin,
    _publish,
    _request_apply,
    _run,
    upd,
)

REPO = Path(__file__).resolve().parents[1]
#: Another process of Nerva on the test's checkout.
_OTHER = '''
import sys, time
from pathlib import Path
from agents.core import hub_update, hub_update_apply as u
hub_update.repo_root = lambda: Path(sys.argv[1])
hub_update._install_kind = lambda: "git"
'''
_NEXT_START = _OTHER + '''
import http.server, os, threading
class Ready(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(b'{"ready": true}')
    def log_message(self, *a): pass
server = http.server.HTTPServer(("127.0.0.1", 0), Ready)
threading.Thread(target=server.serve_forever, daemon=True).start()
os.environ["JARVIS_PORT"] = str(server.server_port)
import agents
agents.__version__ = sys.argv[2]
u.VERIFY_POLL_S = 0.05
u.on_boot()
while u.current() is not None:
    time.sleep(0.02)
'''
_STUCK_UPDATE = _OTHER + '''
def backup(log, label):
    print("backing up", flush=True)
    sys.stdin.read()
u._backup = backup
from agents.core import hub_restart
hub_restart.install(lambda: None)
u._write_trust({"mode": "pinned", "commit": sys.argv[2]}, "owner", None)
u._run_pipeline(u._plan_payload(u.plan()), "owner", 1, None)
'''


def _python(u, code, *args, home=None, **kw):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("NERVA_", "JARVIS_", "COV"))}
    env.update({"JARVIS_HOME": str(home or u.data), "PYTHONPATH": str(REPO), "PYTHONUTF8": "1", "HOME": str(u.home)})
    return subprocess.Popen([sys.executable, "-c", code, str(u.work), *args], cwd=REPO, env=env,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, **kw)


def _nerva(u, *argv):
    """`nerva …` as the owner types it, against the hub of the test."""
    def through(request, **_kw):
        answer = u.client.request(request.get_method(), request.full_url.split("8765", 1)[1],
                                  headers=ADMIN, content=request.data)
        return io.BytesIO(answer.content)

    out = io.StringIO()
    code = main(list(argv), context=Context(
        environ={"NERVA_HUB_URL": "http://127.0.0.1:8765", "JARVIS_ADMIN_TOKEN": "adm-h624"},
        client_factory=lambda env: HubClient.from_env(env, opener=through), out=out, err=out, inp=io.StringIO()))
    return code, out.getvalue()


def _applied(u, monkeypatch):
    """This process is the hub that updates itself: started, asked, accepted, at its restart."""
    monkeypatch.setitem(hub_update_apply._BOOT, "commit", None)
    monkeypatch.setitem(hub_update_apply._BOOT, "started_at", None)
    hub_update_apply.on_boot()
    target = _publish(u)
    _pin(target)
    assert _accept(u, _request_apply(u)["task_id"])["status"] == "ok"
    return target


def test_an_update_leaves_a_receipt_that_proves_a_new_process_serves_the_new_commit(upd, monkeypatch):  # noqa: F811
    before = _head(upd)
    target = _applied(upd, monkeypatch)
    waiting = json.loads(_nerva(upd, "update", "status", "--json")[1])["in_progress"]["restart_evidence"]
    assert waiting["by"] == "nerva" and waiting["before"]["commit"] == before and waiting["after"] is None
    assert "no new process has answered yet" in _nerva(upd, "update", "status")[1]

    child = _python(upd, _NEXT_START, "1.1.0")
    said = child.communicate(timeout=60)[0]
    assert child.returncode == 0, said

    row = json.loads(_nerva(upd, "update", "status", "--json")[1])["last_receipt"]
    assert row["result"] == "verified", row
    seen = row["restart_evidence"]
    assert seen["before"]["pid"] == os.getpid() and seen["after"]["pid"] == child.pid
    assert seen["new_process"] is True and seen["after"]["start"] != seen["before"]["start"]
    assert seen["after"]["commit"] == target
    assert seen["requested_at"] <= seen["after"]["started_at"] <= seen["ready_at"]
    text = _nerva(upd, "update", "status")[1]
    assert f"process {child.pid} (start {seen['after']['start']}) started" in text and ", ready 20" in text


def test_a_restart_that_keeps_the_process_number_is_still_told_apart(upd, monkeypatch):  # noqa: F811
    """On POSIX the hub execs itself: same pid. The rollback's receipt names both starts too."""
    _applied(upd, monkeypatch)
    hub_update_apply.verify_after_restart(lambda: {"ready": True, "version": "1.1.0", "commit": _head(upd)})
    queued = upd.client.post("/api/admin/ops/update/rollback", headers=ADMIN, json={}).json()
    assert _accept(upd, queued["task_id"])["status"] == "ok"
    assert hub_update_apply.current()["restart"] == "requested"
    monkeypatch.setitem(hub_update_apply._BOOT, "id", "nextimage000")
    assert hub_update_apply.on_boot()["result"] == "rolled_back"
    seen = upd.client.get("/api/admin/ops/update", headers=ADMIN).json()["last_receipt"]["restart_evidence"]
    assert seen["before"]["pid"] == seen["after"]["pid"] == os.getpid()
    assert seen["new_process"] is True and seen["after"]["start"] == "nextimage000"


def test_a_checkout_another_process_is_updating_is_left_to_it_by_every_way_in(upd, monkeypatch, tmp_path):  # noqa: F811
    import serve

    first = _publish(upd, version="1.0.5")
    _pin(first)
    earlier = _request_apply(upd)
    other_home = tmp_path / "other"
    other = _python(upd, _STUCK_UPDATE, first, home=other_home)
    try:
        assert other.stdout.readline().strip() == "backing up", other.communicate(timeout=20)
        before = _head(upd)
        who = f"process {other.pid} is updating this install since"

        check = upd.client.get("/api/admin/ops/update", headers=ADMIN).json()
        assert check["lock"]["held"] and check["lock"]["pid"] == other.pid and check["can_apply"] is False
        assert any(who in why for why in check["apply_refused"])
        assert "update_in_progress" in hub_update_apply.plan()["refused"]
        code, said = _nerva(upd, "update", "status")
        assert code == 0 and f"lock: {who}" in said
        asked = upd.client.post("/api/admin/ops/update/apply", headers=ADMIN, json={})
        assert asked.status_code == 409 and who in asked.json()["detail"]
        done = _accept(upd, earlier["task_id"])                 # a card accepted meanwhile
        assert (done["status"], done["reason"]) == ("refused", "update_in_progress")
        assert who in hub_update_apply.receipts()[-1]["detail"]
        assert who in _nerva(upd, "update", "status")[1]        # the reason is where the owner looks
        with pytest.raises(SystemExit) as no_start:             # and no hub loads half of the new files
            serve.update_boot_guard()
        assert who in str(no_start.value)
        hub_restart.reset()
        for argv in (("repair",), ("apply", "--offline", "--yes")):
            code, said = _nerva(upd, "update", *argv)
            assert code == 1 and "update_in_progress" in said and who in said, said
        assert _head(upd) == before and hub_update_apply.current() is None
    finally:
        other.kill()
        other.communicate()

    # The system frees the lock with the process. What the update left is on record at its own hub,
    # and this one does not work on top of it.
    assert hub_update_apply.lock_status()["held"] is False
    assert serve.update_boot_guard() is False
    hub_restart.install(lambda: upd.restarts.append(True))
    left = f"the Nerva on {other_home} has not ended"
    record = other_home / "update" / "current.json"
    asked = upd.client.post("/api/admin/ops/update/apply", headers=ADMIN, json={})
    assert asked.status_code == 409 and left in asked.json()["detail"]
    record.rename(tmp_path / "aside")                           # as when that hub has ended it
    queued = _request_apply(upd)
    (tmp_path / "aside").rename(record)
    done = _accept(upd, queued["task_id"])
    assert done["reason"] == "update_in_progress" and left in hub_update_apply.receipts()[-1]["detail"]
    asked = upd.client.post("/api/admin/ops/update/apply", headers=ADMIN, json={})
    assert left in asked.json()["detail"]                       # a refusal does not make it forget
    assert _head(upd) == before
    record.unlink()
    assert _accept(upd, _request_apply(upd)["task_id"])["status"] == "ok"
    assert _head(upd) == first and hub_update_apply.lock_status()["held"] is False


def test_no_hub_can_start_on_the_data_while_an_offline_rollback_moves_the_files(upd, monkeypatch):  # noqa: F811
    before = _head(upd)
    _applied(upd, monkeypatch)
    hub_restart.reset()
    moving = []
    real = hub_update_apply._return_to

    def watched(*args, **kw):
        moving.append((install_identity.hub_lock_taken(upd.data), hub_update_apply.lock_status()["held"]))
        return real(*args, **kw)

    monkeypatch.setattr(hub_update_apply, "_return_to", watched)
    had = install_identity.holds_hub_lock()
    code, said = _nerva(upd, "update", "rollback", "--offline", "--yes")
    assert code == 0, said
    assert moving == [(True, True)] and _head(upd) == before
    assert install_identity.holds_hub_lock() is had and hub_update_apply.lock_status()["held"] is False
    seen = hub_update_apply.current()["restart_evidence"]
    assert seen["by"] == "owner" and seen["after"] is None      # nothing claims a restart that was not asked


def test_the_automatic_rollback_waits_for_another_process_and_then_goes_through(upd, monkeypatch):  # noqa: F811
    before = _head(upd)
    target = _applied(upd, monkeypatch)
    handle = install_identity._open_hub_lock(hub_update_apply.lock_path())     # another process, as the system sees it
    install_identity._file_lock(handle, blocking=False)
    seen = []

    def sleep(_seconds):
        seen.append(_head(upd))
        if len(seen) == 2:
            install_identity._file_unlock(handle)
            handle.close()

    out = hub_update_apply.verify_after_restart(lambda: {"ready": False}, deadline=0, sleep=sleep)
    assert seen == [target, target]
    assert out["phase"] == "rolled_back_restarting" and _head(upd) == before
    assert sum("automatic rollback waits" in line for line in out["log"]) == 1


def test_a_lock_that_cannot_be_taken_refuses_the_update_by_name(upd, monkeypatch):  # noqa: F811
    _pin(_publish(upd))
    queued = _request_apply(upd)
    monkeypatch.setattr(hub_update_apply, "lock_path", lambda: upd.work / "README.md" / "x.lock")
    before = _head(upd)
    done = _accept(upd, queued["task_id"])
    assert (done["status"], done["reason"]) == ("refused", "update_lock_unavailable")
    assert _head(upd) == before and time.time() - hub_update_apply.receipts()[-1]["ended_at"] < 60


def test_the_way_out_of_an_update_another_nerva_left_is_one_that_works(upd, monkeypatch, tmp_path):  # noqa: F811
    """A repair ends an update that was cut off. One that only waits for its start needs that start."""
    other = tmp_path / "other"
    record = other / "update" / "current.json"
    record.parent.mkdir(parents=True)
    hub_update_apply.lock_path().write_text(json.dumps(
        {"pid": 1, "kind": "update", "receipt": "abc", "since": 1.0, "home": str(other)}), encoding="utf-8")
    said = {}
    for phase in ("restarting", "fast_forwarded"):
        record.write_text(json.dumps({"id": "abc", "kind": "update", "phase": phase}), encoding="utf-8")
        said[phase] = hub_update_apply.lock_status()["left"]
        assert "has not ended: start that Nerva" in said[phase]
    assert "repair" not in said["restarting"] and "`nerva update repair` for it" in said["fast_forwarded"]


def test_an_update_begun_by_a_release_without_this_record_is_not_said_to_be_left_to_the_owner(upd, monkeypatch):  # noqa: F811
    _applied(upd, monkeypatch)
    receipt = hub_update_apply.current()
    receipt.pop("restart_evidence")
    hub_update_apply._save_current(receipt)
    monkeypatch.setattr(hub_update_apply, "verify_after_restart", lambda: None)
    hub_update_apply.on_boot()
    said = _nerva(upd, "update", "status")[1]
    assert "left to you" not in said
    assert f"restart: who asked for it is not on record; process {os.getpid()} (start " in said


def test_a_repository_sync_does_not_pull_into_an_update(upd, monkeypatch):  # noqa: F811
    from agents.core.plugins import oracle_bridge

    pulls = []
    monkeypatch.setattr(oracle_bridge.child_network, "run", lambda *a, **_kw: pulls.append(a) or subprocess.CompletedProcess(a, 0, "", ""))
    bridge = object.__new__(oracle_bridge.OracleBridgePlugin)
    handle = install_identity._open_hub_lock(hub_update_apply.lock_path())     # another process, as the system sees it
    install_identity._file_lock(handle, blocking=False)
    try:
        done, why = bridge._git_pull()
        assert done is False and "updating this install" in why and pulls == []
    finally:
        install_identity._file_unlock(handle)
        handle.close()
    assert bridge._git_pull() == (True, "") and len(pulls) == 1
