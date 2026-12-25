"""GAP-0 — the activation clock starts at installation, in the installer and hub people run.

The installer half drives ``bootstrap.bootstrap`` with its network steps faked and the clock
step real: ``scripts/start_activation_clock.py`` in its own process, as the installer starts
it. The hub half enters the app's real lifespan and accepts through the real routes.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from agents.core import first_action
from scripts import bootstrap
from tests.test_h485_owner_once_queue import queue  # noqa: F401

REPO = Path(__file__).resolve().parent.parent
CLOCK = "activation.json"
HOUR = 3600.0


def _refused(url, timeout=None):
    raise urllib.error.URLError(ConnectionRefusedError(111, "refused"))


class Installer:
    """The one-step installer against a throwaway checkout; only its clock step is real."""

    def __init__(self, root: Path):
        self.root = root
        self.smoke_ok = True
        self.order: list[str] = []
        (root / "scripts").mkdir(parents=True)
        (root / "requirements-beta.lock").write_text("fastapi==1\n", encoding="utf-8")
        for name in ("install_smoke.py", "start_activation_clock.py"):
            (root / "scripts" / name).write_text("# the checkout's own copy\n", encoding="utf-8")

    def _run(self, argv, **kwargs):
        if argv[1:3] == ["-m", "venv"]:
            python = bootstrap.venv_python(self.root)
            python.parent.mkdir(parents=True, exist_ok=True)
            python.write_text("#!/bin/sh\n", encoding="utf-8")
        elif argv[1].endswith("start_activation_clock.py"):
            self.order.append("clock")
            assert argv[0] == str(bootstrap.venv_python(self.root))
            kwargs["cwd"] = str(REPO)
            return subprocess.run([sys.executable, str(REPO / "scripts" / "start_activation_clock.py"),
                                   *argv[2:]], **kwargs)
        elif argv[1].endswith("install_smoke.py"):
            self.order.append("smoke")
            return SimpleNamespace(returncode=0 if self.smoke_ok else 1,
                                   stdout=json.dumps({"ok": self.smoke_ok}), stderr="readyz 503")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    def install(self) -> dict:
        return bootstrap.bootstrap(self.root, run=self._run, opener=_refused, version_info=(3, 12))


@pytest.fixture
def installer(tmp_path, monkeypatch):
    for name in ("JARVIS_MEMORY_DIR", "JARVIS_USER_HOME", "JARVIS_PROFILE"):
        monkeypatch.setenv(name, "")
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "data"))
    return Installer(tmp_path / "checkout")


def _clock(data: Path) -> dict:
    return json.loads((data / CLOCK).read_text(encoding="utf-8"))


def _step(report: dict) -> dict:
    return next(row for row in report["steps"] if row["step"] == "clock")


def test_a_finished_installation_leaves_a_real_clock_that_a_second_run_never_resets(installer, tmp_path):
    before = time.time()
    report = installer.install()
    assert report["ok"] is True
    assert _step(report) == {"step": "clock", "ok": True, "reason": "started"}
    clock = _clock(tmp_path / "data")
    assert before <= clock["installed_at"] <= time.time()
    assert clock["inferred_at_boot"] is False and clock["activated"] is None

    # The update people do is the same installer again, over the same data folder.
    again = installer.install()
    assert _step(again) == {"step": "clock", "ok": True, "reason": "kept"}
    assert _clock(tmp_path / "data") == clock


def test_an_installation_whose_check_fails_has_already_started_waiting(installer, tmp_path):
    installer.smoke_ok = False
    assert installer.install()["ok"] is False
    assert installer.order == ["clock", "smoke"]
    started = _clock(tmp_path / "data")
    installer.smoke_ok = True
    assert installer.install()["ok"] is True
    assert _clock(tmp_path / "data") == started, "the days spent on a failing check count"


def test_updating_an_older_install_that_has_no_clock_does_not_pass_for_a_new_installation(installer, tmp_path):
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "settings.db").write_bytes(b"")     # a hub has already lived here
    assert _step(installer.install())["reason"] == "started_late"
    assert _clock(tmp_path / "data")["inferred_at_boot"] is True


def test_the_clock_is_put_in_the_owners_data_home_when_the_hub_will_use_one(installer, tmp_path, monkeypatch):
    home = tmp_path / "owner-home"
    monkeypatch.setenv("JARVIS_HOME", "")
    monkeypatch.setenv("JARVIS_USER_HOME", str(home))
    installer.install()
    assert _clock(home / "memory")["inferred_at_boot"] is False
    assert not (tmp_path / "data").exists()


def test_a_clock_that_cannot_be_started_is_named_and_does_not_fail_the_installation(installer, tmp_path):
    (tmp_path / "data").write_text("a file where the folder should be", encoding="utf-8")
    report = installer.install()
    assert report["ok"] is True
    assert _step(report)["reason"].startswith("not_started:")


def test_a_configuration_the_hub_refuses_is_named_by_the_clock_step(installer, tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_PROFILE", "Not A Name")
    report = installer.install()
    assert "not a profile name" in _step(report)["reason"] or "RuntimeError" in _step(report)["reason"]
    assert not (tmp_path / "data").exists(), "no clock in a folder the hub will not use"


@pytest.fixture(scope="module")
def life(tmp_path_factory):
    """One data folder and two starts of the real hub on it, with what each one answered."""
    from agents import web
    from agents.core.routers._deps import admin_guard

    data = tmp_path_factory.mktemp("hub") / "data"
    saw = SimpleNamespace(data=data)
    env = dict(os.environ)
    patch = pytest.MonkeyPatch()
    patch.setenv("JARVIS_HOME", str(data))
    from agents.core import install_identity

    install_identity.forget_cache()
    patch.setitem(web.app.dependency_overrides, admin_guard, lambda: None)

    def activation(client) -> dict:
        return client.get("/api/metrics/north-star").json()["activation"]

    try:
        saw.before = time.time()
        with TestClient(web.app) as client:
            saw.first_start = _clock(data)
            # Two hours pass: the clock the start wrote is moved, nothing else is faked.
            saw.moved = saw.first_start | {"installed_at": saw.first_start["installed_at"] - 2 * HOUR}
            (data / CLOCK).write_text(json.dumps(saw.moved), encoding="utf-8")
            saw.waiting = activation(client)
            queue = web.orch.autonomy_queue
            task = queue.enqueue(agent="jarvis", kind="writeback", title="made-up task", payload={})
            queue.transition(task, "blocked", decided_by="policy", decision="needs-approval")
            said = client.post(f"/autonomy/tasks/{task}/decision", json={"action": "accept"})
            assert said.status_code == 200, said.text
            saw.accepted = activation(client)
            saw.after_accept = _clock(data)
        with TestClient(web.app) as client:
            saw.second_start = _clock(data)
            saw.after_restart = activation(client)
        yield saw
    finally:
        patch.undo()
        install_identity.forget_cache()
        for name in set(os.environ) - set(env):
            del os.environ[name]
        os.environ.update(env)


def test_a_hub_started_without_a_clock_makes_one_and_marks_it_inferred(life):
    assert life.first_start["inferred_at_boot"] is True
    assert life.before <= life.first_start["installed_at"] <= life.before + 120
    assert life.first_start["activated"] is None


def test_an_install_without_an_accepted_action_says_how_long_it_has_waited(life):
    assert life.waiting["activated"] is False and life.waiting["seconds"] is None
    assert life.waiting["waiting_seconds"] == pytest.approx(2 * HOUR, abs=120)


def test_an_acceptance_two_hours_later_reports_7200_seconds(life):
    assert life.accepted["activated"] is True
    assert life.accepted["seconds"] == pytest.approx(7200, abs=120)
    assert life.accepted["band"] == "under_a_day"


def test_a_restart_keeps_the_clock_and_the_first_acceptance(life):
    assert life.second_start == life.after_accept
    assert life.second_start["installed_at"] == life.moved["installed_at"]
    assert life.after_restart["seconds"] == life.accepted["seconds"]


def test_a_start_that_cannot_write_the_clock_still_starts(monkeypatch, caplog):
    import asyncio

    from agents import web

    def full(*_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr(first_action, "infer_install_at_boot", full)
    asyncio.run(web._start_activation_clock())
    assert "activation clock" in caplog.text


# ── every way a person accepts, and no way a machine does ───────────────────

@pytest.fixture
def clock_file(tmp_path, monkeypatch):
    monkeypatch.setattr(first_action, "store_path", lambda path=None: tmp_path / CLOCK)
    first_action.mark_installed(now=time.time() - 60)
    return tmp_path / CLOCK


@pytest.mark.parametrize(("decided_by", "decision", "counts"), [
    ("admin", "consent-session", True), ("telegram", "consent-always", True), ("owner_once", "owner-once", True),
    ("admin", "consent-deny", False), ("owner_once", "owner-deny", False),
    ("consent", "auto-consent-always", False), ("session_grant", "session-grant", False),
    ("command_rule", "command-rule", False), ("smart_approval", "smart-approve", False)])
def test_only_a_persons_own_yes_stops_the_clock(clock_file, decided_by, decision, counts):
    task = SimpleNamespace(id=1, kind="writeback", decided_by=decided_by, decision=decision)
    assert (first_action.record_first_action(task) is not None) is counts


async def test_a_yes_that_also_allows_the_next_ones_stops_the_clock(clock_file):
    from agents.core.autonomy.consent_types import ConsentDecisionResult
    from agents.core.autonomy.queue import TaskQueue
    from agents.core.autonomy.worker import AutonomyWorker

    tasks = TaskQueue(":memory:").initialize()
    try:
        ident = tasks.enqueue(agent="jarvis", kind="writeback", title="made-up task", payload={})
        task = tasks.get(ident)
        task.decided_by, task.decision = "admin", "consent-session"
        tasks.decide_reusable_consent = lambda *a, **k: ConsentDecisionResult((task,), ())
        await AutonomyWorker(tasks).apply_consent_decision(
            ident, "r", choice="session", actor=SimpleNamespace(decided_by="admin"))
    finally:
        tasks.close()
    assert _clock(clock_file.parent)["activated"]["seconds"] == pytest.approx(60, abs=30)


@pytest.mark.parametrize("readable", [True, False])
async def test_an_allow_once_on_telegram_stops_the_clock_and_never_depends_on_it(
        clock_file, queue, monkeypatch, readable):  # noqa: F811
    import asyncio

    from tests.test_h485_owner_once_prompts import _callback, _runtime

    async with _runtime(queue) as (prompts, _channel, task_id, digest, sent, cards, _acks, _auth):
        waiting = asyncio.create_task(prompts.request(task_id, digest, check=lambda: True))
        await asyncio.wait_for(sent.wait(), 1)
        nonce = _callback(cards)["data"].split(":")[1]
        with monkeypatch.context() as patch:
            confirm = prompts._wake_confirmed

            async def then_the_store_fails(*args):
                woken = await confirm(*args)
                if not readable:
                    patch.setattr(queue, "get", lambda *_a: (_ for _ in ()).throw(OSError("disk")))
                return woken

            patch.setattr(prompts, "_wake_confirmed", then_the_store_fails)
            assert await prompts.callback(nonce, "once", chat_id=99, user_id=99, message_id=17) == "accepted"
        assert queue.get(task_id).status == "approved"
        prompts.release_claim(await asyncio.wait_for(waiting, 1))
    activated = _clock(clock_file.parent)["activated"]
    assert (activated["task_id"] == task_id) if readable else activated is None


def test_a_yes_to_a_tool_call_card_stops_the_clock_and_a_no_does_not(clock_file, tmp_path):
    from agents.core.autonomy.action_approvals import ActionApprovalQueue

    cards = ActionApprovalQueue(path=str(tmp_path / "cards.json"))
    refused = cards.request({"tool": "terminal_run", "args": {"command": "ls"}})
    cards.decide(refused["id"], False)
    assert _clock(clock_file.parent)["activated"] is None
    allowed = cards.request({"tool": "terminal_run", "args": {"command": "pwd"}})
    cards.decide(allowed["id"], True)
    assert _clock(clock_file.parent)["activated"]["task_kind"] == "tool:terminal_run"


def test_two_acceptances_at_once_leave_one_first(clock_file):
    from concurrent.futures import ThreadPoolExecutor

    def accept(number):
        return first_action.record_first_action(
            SimpleNamespace(id=number, kind="writeback", decided_by="owner", decision="accept"))

    with ThreadPoolExecutor(8) as pool:
        won = [record for record in pool.map(accept, range(16)) if record is not None]
    assert len(won) == 1
    assert _clock(clock_file.parent)["activated"]["task_id"] == won[0]["activated"]["task_id"]
