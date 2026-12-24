"""Before task mediation is turned on, one check says whether it would work (DRA-59).

``nerva doctor`` answers it in its row ``task_mediation``: the mode, the Action Kernel, the
signing key, the head file, the waiting tasks that would be set aside, and the kinds of
request that would be refused. What the row says about a data folder is compared here with
what the hub's own queue does to that folder. A hub that starts in a mode that admits
nothing says so in its log.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from agents.cli import nerva
from agents.core.autonomy.mediation import DetachedHMACSigner
from agents.core.autonomy.mediation_head_store import (
    make_task_mediation_anchor,
    warn_if_starting_mode_refuses,
)
from agents.core.autonomy.queue import TaskQueue, TaskQueueError, TaskStatus
from agents.core.autonomy.worker import AutonomyWorker
from agents.core.kernel import Decision, Verdict
from agents.core.kernel import registry as kernel_registry
from agents.core.kernel.binding import MediationKernelBridge
from agents.core.security.anchor import IntentLog
from scripts import doctor
from tests.support.rehearsal_hub import rehearsal

ON = {"JARVIS_TASK_MEDIATION": "enforce", "JARVIS_ACTION_KERNEL": "1"}


class Install:
    """A data folder and a key folder, the queue a hub would open on them, and the doctor's row."""

    def __init__(self, tmp_path, monkeypatch):
        self.root, self.data, self.keys = tmp_path / "checkout", tmp_path / "data", tmp_path / "keys"
        for folder in (self.root, self.data, self.keys):
            folder.mkdir()
        self.env = {"JARVIS_HOME": str(self.data), "JARVIS_KEY_DIR": str(self.keys)}
        for name, value in self.env.items():
            monkeypatch.setenv(name, value)
        for name in ("JARVIS_AUDIT_KEY", "JARVIS_USER_HOME", "JARVIS_PROFILE", "JARVIS_MEMORY_DIR", *ON):
            monkeypatch.setenv(name, "")
            monkeypatch.delenv(name)
        self.head = self.data / "security" / "task_mediation_head.json"

    def queue(self, mode="off"):
        """The queue as ``Orchestrator`` builds it, with the key a hub here would use."""
        signer = DetachedHMACSigner(IntentLog(self.data / "security" / "intent_log.json").sign_detached)
        queue = TaskQueue(str(self.data / "autonomy.db"), mediation_mode=mode, mediation_signer=signer,
                          mediation_head_anchor=make_task_mediation_anchor(self.head), mediation_scope="*",
                          mediation_policy_revision="nerva.action.v1").initialize()
        queue.signer = signer
        return queue

    def signed_card(self, queue, monkeypatch, kind="files.delete", text="a"):
        monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
        ask = SimpleNamespace(decide=lambda _action: SimpleNamespace(outcome="ask", tier=3, reason="asks"))
        grant = MediationKernelBridge(lambda _action: Decision(Verdict.QUEUE, reason="asks", tier=3))
        worker = AutonomyWorker(queue, policy=ask, kernel=grant, mediation_signer=queue.signer)
        task_id = worker.govern_enqueue("jarvis", kind, "Delete", {"path": text}, 3)
        assert queue.get(task_id).status == "blocked"
        return task_id

    def row(self, **env):
        return doctor.check_task_mediation(self.root, {**self.env, **env})

    def files(self):
        return {path.relative_to(self.data.parent).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                for folder in (self.data, self.keys, self.root)
                for path in sorted(folder.rglob("*")) if path.is_file()}


@pytest.fixture
def install(tmp_path, monkeypatch):
    return Install(tmp_path, monkeypatch)


def _older_tasks(queue):
    """Tasks from before mediation, one in each state that is not finished, and a finished one."""
    ids = {}
    for state, kind in (("proposed", "note"), ("approved", "summarize"), ("running", "summarize"),
                        ("blocked", "email_send"), ("deferred", "files.rename"), ("rejected", "reminder")):
        ids[state] = queue.enqueue("jarvis", kind, f"Older {state}", {})
        steps = [state] if state != "running" else ["approved", "running"]
        for step in steps:
            if step != "proposed":
                queue.transition(ids[state], TaskStatus(step), decided_by="owner", decision="test")
    return ids


# ── one check, before the switch ────────────────────────────────────────────────────────

def _nerva_doctor(monkeypatch, env, *words):
    out, err = io.StringIO(), io.StringIO()
    context = nerva.Context(out=out, err=err, environ=env)
    lines = []
    monkeypatch.setattr(doctor, "check_ai_graph", lambda _root: doctor.Check("ai_graph", "skip", "slow here"))
    monkeypatch.setattr("builtins.print", lambda *a, **_k: lines.append(" ".join(map(str, a))))
    nerva.main(["doctor", *words], context=context)
    return "\n".join(lines)


def test_nerva_doctor_names_the_kernel_switch_that_enforce_needs(install, monkeypatch):
    env = {**install.env, "NERVA_HUB_URL": "http://127.0.0.1:9",
           "JARVIS_TASK_MEDIATION": "enforce", "JARVIS_ACTION_KERNEL": "0"}
    lines = _nerva_doctor(monkeypatch, env).splitlines()
    at = next(i for i, line in enumerate(lines) if "] task_mediation" in line)
    assert lines[at].startswith("[warn] task_mediation") and "not_ready:kernel_off" in lines[at]
    assert "docs/TROUBLESHOOTING.md#" in lines[at + 1]
    assert "every new task that needs a signed record is refused" in lines[at + 2]
    assert "set JARVIS_ACTION_KERNEL=1" in lines[at + 2]


@pytest.mark.parametrize("env, status, reason, steps", [
    ({}, "ok", "off:enforce_not_ready:kernel_off", 1),
    ({"JARVIS_ACTION_KERNEL": "1"}, "ok", "off:enforce_would_work", 0),
    (ON, "ok", "enforce_ready", 0),
    ({"JARVIS_TASK_MEDIATION": "hold"}, "warn", "not_ready:kernel_off", 1),
    ({**ON, "JARVIS_TASK_MEDIATION": " Hold "}, "ok", "hold_ready", 0),
    ({**ON, "JARVIS_ACTION_KERNEL": "maybe"}, "warn", "not_ready:kernel_off", 1),
    ({"JARVIS_TASK_MEDIATION": "enfroce"}, "fail", "mode_unreadable", 0),
])
def test_the_row_says_where_the_switch_stands_and_writes_nothing(install, env, status, reason, steps):
    before = install.files()
    row = install.row(**env)
    assert (row.status, row.reason) == (status, reason)
    assert len(row.data.get("steps", [])) == steps
    if status != "fail":
        assert "signing key not made yet" in row.detail and "head file not made yet" in row.detail
    assert install.files() == before and not list(install.data.iterdir())


@pytest.mark.parametrize("place", ["checkout", "data home", "profile"])
def test_the_switches_are_read_from_the_files_the_hub_reads(install, place):
    text = "NERVA_TASK_MEDIATION=enforce\nNERVA_ACTION_KERNEL=0\n"
    env = {}
    if place == "checkout":
        (install.root / ".env").write_text(text, encoding="utf-8")
    elif place == "data home":
        (install.root / ".env").write_text(f"JARVIS_USER_HOME={install.keys.as_posix()}\n", encoding="utf-8")
        (install.keys / ".env").write_text(text, encoding="utf-8")
    else:
        env = {"JARVIS_PROFILE": "work"}
        folder = doctor.resolve_data_root(install.root, {**install.env, **env})
        folder.mkdir(parents=True)
        (folder / ".env").write_text(text, encoding="utf-8")
    assert install.row(**env).reason == "not_ready:kernel_off"
    assert install.row(**env, JARVIS_ACTION_KERNEL="1").reason == "enforce_ready"


def test_a_value_only_the_running_hub_has_is_pointed_out(install):
    seen = doctor.Check("config_sources", "ok", "", data={"sources": [
        {"key": "JARVIS_TASK_MEDIATION", "layer": "process", "shadowed": []},
        {"key": "JARVIS_ACTION_KERNEL", "layer": "repo_env", "shadowed": []},
        {"key": "JARVIS_HOME", "layer": "process", "shadowed": []}]})
    row = doctor.check_task_mediation(install.root, install.env, config=seen)
    assert "the running hub gets JARVIS_TASK_MEDIATION from its own environment" in row.detail


# ── the rows it names are the rows the queue sets aside ─────────────────────────────────

def test_the_older_tasks_it_counts_are_the_ones_the_queue_quarantines(install, monkeypatch):
    with closing(install.queue()) as queue:
        older = _older_tasks(queue)
    with closing(sqlite3.connect(install.data / "autonomy.db")) as conn:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    before = install.files()
    for env in ({"JARVIS_ACTION_KERNEL": "1"}, ON, {**ON, "JARVIS_TASK_MEDIATION": "hold"}):
        row = install.row(**env)
        assert row.data["problems"] == ["older_tasks", "older_cards"]
        assert "3 older tasks and 2 waiting cards would be refused" in row.detail
        assert "2 summarize, 1 note" in row.data["steps"][0]
        assert "1 email_send, 1 files.rename" in row.data["steps"][1]
    assert install.files() == before, "the check left something behind"

    with closing(install.queue("enforce")) as queue:
        states = {state: queue.get(task_id).status for state, task_id in older.items()}
        assert states == {"proposed": "quarantined", "approved": "quarantined", "running": "quarantined",
                          "blocked": "blocked", "deferred": "deferred", "rejected": "rejected"}
        for state in ("blocked", "deferred"):
            queue.transition(older[state], TaskStatus.APPROVED, decided_by="owner", decision="accept")
            assert queue.claim_mediated(older[state], execution_id="run") is None
            assert queue.get(older[state]).status == "quarantined"
        # The signed card of a hub that already enforces is not one of them; a day later it is.
        install.signed_card(queue, monkeypatch)
        waiting_for_an_answer = install.row(**ON)          # while the hub has the database open
        assert (waiting_for_an_answer.status, waiting_for_an_answer.reason) == ("ok", "enforce_ready")
    tomorrow = datetime.now(UTC) + timedelta(days=1, minutes=1)
    monkeypatch.setattr("agents.core.autonomy.queue.time.time", tomorrow.timestamp)
    late = install.row(**ON)
    assert late.data["problems"] == ["older_cards"] and "1 files.delete" in late.data["steps"][0]


def test_a_database_from_before_mediation_existed_is_judged_too(install):
    with closing(install.queue()) as queue:
        queue.enqueue("jarvis", "summarize", "Old", {})
    with closing(sqlite3.connect(install.data / "autonomy.db")) as conn:
        conn.execute("DROP INDEX idx_tasks_mediation_enqueue")
        for column in ("enqueue_id", "enqueue_revision", "scope", "policy_revision", "receipt", "task_sha256",
                       "execution_id"):
            conn.execute(f"ALTER TABLE tasks DROP COLUMN mediation_{column}")
        conn.execute("DROP TABLE task_mediation_events")
        conn.execute("DROP TABLE task_mediation_state")
        conn.commit()
    before = install.files()
    assert install.row(**ON).data["problems"] == ["older_tasks"]
    assert install.files() == before


@pytest.mark.parametrize("damage", ["not a database", "copied without its -shm", "too large"])
def test_a_database_it_cannot_judge_is_never_called_ready(install, monkeypatch, damage):
    path = install.data / "autonomy.db"
    with closing(install.queue()) as queue:
        queue.enqueue("jarvis", "summarize", "Old", {})
    if damage == "not a database":
        path.write_bytes(b"not a database, whatever its name says" * 200)
    elif damage == "copied without its -shm":
        (install.data / "autonomy.db-wal").write_bytes(b"\0" * 64)
    else:
        monkeypatch.setattr("agents.core.autonomy.mediation_preflight.MAX_QUEUE_BYTES", 10)
    before = install.files()
    row = install.row(**ON)
    assert (row.status, row.data["problems"]) == ("warn", ["queue_not_checked"])
    assert "older tasks not judged" in row.detail
    assert install.files() == before


# ── the key and the head file ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("change, problem, says", [
    (None, None, "head file readable"),
    ("head is not JSON", "head_unreadable", "head file unreadable"),
    ("head is another list", "head_unreadable", "head file unreadable"),
    ("head is gone", "record_broken", "head file not made yet"),
    ("head is an older one", "record_broken", "head file readable"),
    ("key is gone", "record_broken", "signing key not made yet"),
    ("key is another one", "record_broken", "signing key in JARVIS_AUDIT_KEY"),
    ("key is empty", "signing_key_empty", "signing key empty"),
    ("key is not text", "signing_key_unreadable", "signing key unreadable"),
])
def test_a_signed_record_is_ready_only_with_its_own_key_and_head(install, monkeypatch, change, problem, says):
    env, key = dict(ON), install.keys / "intent_log.key"
    with closing(install.queue("enforce")) as queue:
        older = install.head.read_bytes()
        install.signed_card(queue, monkeypatch)
    if change == "head is not JSON":
        install.head.write_text("{", encoding="utf-8")
    elif change == "head is another list":
        install.head.write_text("[]", encoding="utf-8")
    elif change == "head is gone":
        install.head.unlink()
    elif change == "head is an older one":
        install.head.write_bytes(older)
    elif change == "key is gone":
        key.unlink()
    elif change == "key is another one":
        env["JARVIS_AUDIT_KEY"] = "another"
    elif change == "key is empty":
        key.write_text("\n", encoding="utf-8")
    elif change == "key is not text":
        key.write_bytes(b"\xff\xfe\xff")
    before = install.files()
    row = install.row(**env)
    assert install.files() == before
    assert says in row.detail
    assert ("older tasks not judged" in row.detail) == bool(problem), "a count is not given for what was not judged"
    assert (row.status, row.data["problems"][:1]) == (("warn", [problem]) if problem else ("ok", []))
    if key.exists() and key.read_bytes()[:1] not in (b"\n", b"\xff"):
        assert key.read_text(encoding="utf-8") not in json.dumps([row.detail, row.data]), "the key is not shown"

    if problem and problem.startswith(("head", "record")):    # the queue agrees: nothing is admitted
        monkeypatch.setenv("JARVIS_AUDIT_KEY", env.get("JARVIS_AUDIT_KEY", ""))
        with closing(install.queue("enforce")) as queue:
            assert queue.verified_mediation_stats()["valid"] is False


@pytest.mark.parametrize("obstacle", ["a folder in its place", "a file in place of its folder", "a read-only lock"])
def test_a_head_file_the_hub_could_not_replace_is_not_called_ready(install, monkeypatch, obstacle):
    if obstacle == "a folder in its place":
        install.head.mkdir(parents=True)
    elif obstacle == "a file in place of its folder":
        install.head.parent.write_text("", encoding="utf-8")
    else:                                   # as another account that ran the hub once leaves it
        with closing(install.queue("enforce")) as queue:
            install.signed_card(queue, monkeypatch)
        install.head.with_name(install.head.name + ".lock").chmod(0o444)
    row = install.row(**ON)
    assert row.status == "warn" and row.data["problems"][-1] == "head_no_access"
    assert f"read and write access to {install.head.parent}" in row.data["steps"][-1]
    with closing(install.queue("enforce")) as queue, pytest.raises(TaskQueueError):
        install.signed_card(queue, monkeypatch)          # the queue agrees


# ── the kinds of request that would be refused ──────────────────────────────────────────

def _job(install, name, kind, enabled=1):
    folder = install.data / "autonomy"
    folder.mkdir(exist_ok=True)
    with closing(sqlite3.connect(folder / "jobs.db")) as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, name TEXT, action TEXT, enabled INTEGER)")
        conn.execute("INSERT INTO jobs VALUES (?, ?, ?, ?)",
                     (name, name, json.dumps({"type": "task", "kind": kind, "title": "x"}), enabled))
        conn.commit()


def test_a_producer_the_hub_cannot_sign_is_named_with_who_asks(install, monkeypatch):
    _job(install, "Friday\x1b[2J", "tidy.photos")
    _job(install, "Paused", "paused.kind", enabled=0)
    _job(install, "Known", "summarize")
    with closing(install.queue()) as queue:
        for kind in ("made.by_hand", "long.ago", "toolrpc.weather_now"):
            queue.transition(queue.enqueue("jarvis", kind, "Older", {}), TaskStatus.REJECTED,
                             decided_by="owner", decision="test")
        queue._conn.execute("UPDATE tasks SET created_at='2020-01-01T00:00:00+00:00' WHERE kind='long.ago'")
        queue._conn.commit()
    monkeypatch.delitem(kernel_registry.ACTION_REGISTRY, "monitor.alert")
    row = install.row(**ON)
    assert (row.status, row.data["problems"]) == ("warn", ["refused_kinds"])
    assert "request kinds that cannot be signed: 3" in row.detail
    (step,) = row.data["steps"]
    assert "monitor.alert (the hub itself)" in step
    assert "tidy.photos (the scheduled job 'Friday [2J')" in step
    assert "made.by_hand (a task of the last 30 days)" in step
    assert "long.ago" not in step and "paused.kind" not in step
    # A tool of a connected server is signed while the server is connected; only the hub knows that.
    assert "admitted only while their server is connected: weather_now" in row.detail


# ── the hub's own start ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("mode, kernel, says", [
    ("enforce", "0", "JARVIS_TASK_MEDIATION=enforce, but the Action Kernel is off"),
    ("hold", "0", "JARVIS_TASK_MEDIATION=hold, so the hub refuses every new task"),
    ("enforce", "1", ""), ("hold", "1", ""), ("off", "0", ""),
])
def test_only_a_mode_that_refuses_without_the_kernel_is_warned_about(monkeypatch, caplog, mode, kernel, says):
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", kernel)
    with caplog.at_level(logging.WARNING):
        warn_if_starting_mode_refuses(mode)
    assert [bool(says) and says in record.getMessage() and "JARVIS_ACTION_KERNEL=1" in record.getMessage()
            for record in caplog.records] == ([True] if says else [])


def test_a_hub_started_in_enforce_without_the_kernel_warns_and_does_what_the_doctor_said(tmp_path):
    """The real ``serve.py`` and the doctor's row on one profile, whose own ``.env`` has the switches."""
    with rehearsal(tmp_path) as hub:
        with (hub.data / ".env").open("a", encoding="utf-8") as env:
            env.write("JARVIS_TASK_MEDIATION=enforce\nJARVIS_ACTION_KERNEL=0\n")
        with closing(TaskQueue(str(hub.data / "autonomy.db")).initialize()) as queue:
            older = [queue.enqueue("jarvis", "summarize", "Older", {}) for _ in range(2)]

        row = doctor.check_task_mediation(hub.checkout, hub._environment())
        assert row.reason == "not_ready:kernel_off,older_tasks" and "2 summarize" in row.data["steps"][1]

        hub.start()
        body = {"agent": "jarvis", "kind": "summarize", "title": "New", "payload": {}}
        status, _answer = hub.request("POST", "/autonomy/tasks", body)
        assert status >= 400
        tasks = {task["id"]: task["status"] for task in hub.json("GET", "/autonomy/tasks")["tasks"]}
        assert tasks == dict.fromkeys(older, "quarantined")
        hub.stop()
        warned = [line for line in hub.log.read_text(encoding="utf-8").splitlines()
                  if "but the Action Kernel is off" in line]
        assert len(warned) == 1 and "WARNING" in warned[0] and "Set JARVIS_ACTION_KERNEL=1" in warned[0]
