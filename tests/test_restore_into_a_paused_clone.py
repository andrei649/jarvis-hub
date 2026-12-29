"""SW-05: ``nerva backup restore-clone ARCHIVE --profile NAME`` makes a copy to try schedules on.

One synthetic profile with work due, held and queued is archived once. The copy and, as the
control, a plain ``nerva profile import`` of the same archive then run as real hubs across the
same deadline: what the control runs and sends is what the copy must not."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from agents.core import backup
from agents.core.secrets import SecretStore
from scripts.start_profile import profile_environment
from tests.support.profile_cli import REPO, Install, fingerprint
from tests.test_h146_job_lifecycle import Hub

REASON = "copied for a trial"
CHAT = "8917001"
TOKEN = "1:fixture-of-the-original"
KEPT_KEY = "synthetic-model-key"
#: How long after the archive is made the one-time job is due.
DUE_IN = 8

_SEED = """
import asyncio, contextlib, json, os, sqlite3, sys
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from agents.core import settings_db
from agents.core.autonomy.jobs import JobRunner, JobStore
from agents.core.autonomy.queue import TaskQueue
from agents.core.autonomy.work_runs import WorkRunLedger
from agents.core.checkpoint import CheckpointManager
from agents.core.integration_keys import KEY_PREFIX
from agents.core.paths import data_root
from agents.core.secrets import SecretStore
from agents.core.security.secret_sources.registry import ExternalSecretSources
from agents.core.session_meta import default_store
from agents.core.workflows.pending_queue import WorkflowPendingQueue
CHAT, TOKEN, KEPT_KEY, DUE_IN = json.loads(sys.argv[1])
root = data_root()
(root / ".env").write_text(
    "# the original's own\\nTELEGRAM_BOT_TOKEN='" + TOKEN + "'\\n#TELEGRAM_BOT_TOKEN=" + TOKEN + "-old\\n"
    "export AUTONOMY_OWNER_CHAT_ID=" + CHAT + "\\nTELEGRAM_ALLOWED_USER_IDS=" + CHAT + "\\n"
    "SPARE_BOT=" + TOKEN + "\\nDEEPSEEK_API_KEY=" + KEPT_KEY + "\\n"
    "JARVIS_LOG_FILE=" + str(root / "logs" / "own.log") + "\\nJARVIS_BESIDE=" + str(root) + "-2/x\\n", encoding="utf-8")
settings_db.put_category("general", {"timezone": "UTC"})
settings_db.put_category("ambient", {"quiet_hours_start": 0, "quiet_hours_end": 0})
settings_db.put_category("autonomy", {"owner_chat_id": CHAT, "owner_user_ids": [int(CHAT)]})
settings_db.put_category("channels", {"directory": {"home": {"channel": "telegram", "chat_id": int(CHAT)}},
                                      "config": {"TELEGRAM_ALLOWED_USER_IDS": CHAT}})
settings_db.put_category("llm", {"tool_loop_max_iterations": 12, "kanban_dispatch": True,
                                 "project_dir": str(root / "workspace")})
settings_db.put_category("commands", {"quick_commands": {"bot": {"type": "exec", "command": "say " + TOKEN}}})
secrets = SecretStore(root / "security" / "secrets.enc")
secrets.set(KEY_PREFIX + "TELEGRAM_BOT_TOKEN", TOKEN)
secrets.set(KEY_PREFIX + "OPENROUTER_API_KEY", KEPT_KEY)
sources = ExternalSecretSources(secrets)
sources.configure("onepassword", {"enabled": True, "env": {
    "TELEGRAM_ALLOWED_USER_IDS": "op://vault/bot/ids", "XAI_API_KEY": "op://vault/xai/key"}})
(root / "sender_pairing.json").write_text(json.dumps({"approved": {"telegram:" + CHAT: {}}}), encoding="utf-8")
(root / "tokens").mkdir(exist_ok=True)
(root / "tokens" / "google_token.json").write_text("{}", encoding="utf-8")
(root / "update").mkdir()
(root / "update" / "current.json").write_text(json.dumps({"id": "u1", "kind": "note"}), encoding="utf-8")

class Quiet:
    token, api_base = TOKEN, "https://api.telegram.org/bot" + TOKEN
    async def send(self, text, **kwargs):
        raise AssertionError("held")
store = JobStore()
runner = JobRunner(store, orch=SimpleNamespace(channels={"telegram": Quiet()}), scheduler=lambda: None,
                   quiet=lambda: True)
remind = lambda text: {"type": "remind", "message": text}
os.environ["AUTONOMY_OWNER_CHAT_ID"] = CHAT           # what a held message is bound to
missed = datetime.now(UTC) - timedelta(minutes=10)
daily = store.create(name="Missed", schedule_text=f"{missed.minute} {missed.hour} * * *", action=remind("MISSED"))
held = store.create(name="Held", schedule_text="0 0 1 1 *", action=remind("HELD"))
asyncio.run(runner.fire(held.id))
assert [row["status"] for row in store.deliveries.list()] == ["held"], store.deliveries.list()
store.pause(held.id, "holiday"); store.resume(held.id)
paused = store.create(name="Paused", schedule_text="0 1 1 1 *", action=remind("PAUSED"))
store.pause(paused.id, "holiday")
due = datetime.now(UTC) + timedelta(seconds=DUE_IN)
once = store.create(name="Once", schedule_text=due.isoformat(timespec="seconds"), action=remind("ONCE"))
store._conn.execute("UPDATE jobs SET created_at=?, updated_at=? WHERE id=?",
                    (*[(missed - timedelta(hours=1)).isoformat()] * 2, daily.id))
store._conn.commit()
asked = store.create(name="Asked", schedule_text="0 2 1 1 *", action=remind("ASKED"))
store.dispatch.enqueue(asked.id)
store.close()

queue = TaskQueue(str(root / "autonomy.db")); queue.initialize()
for title in ("approved work", "waiting work"):
    task = queue.enqueue("pepper", "note", title)
queue._conn.execute("UPDATE tasks SET status='approved' WHERE title='approved work'")
queue._conn.commit()
queue.close()
default_store().set_meta("loop:s1", json.dumps({"prompt": "again", "status": "active", "interval_seconds": 60,
                                                "next_due_at": 1.0}))
WorkflowPendingQueue().enqueue("weekly", "x", now=1.0)
cp = CheckpointManager(); cp.initialize()
cp._conn.execute("INSERT INTO sessions (id, agent_id, started_at) VALUES ('s1','jarvis','2026-01-01')")
instance = cp._conn.execute("SELECT instance_id FROM sessions WHERE id='s1'").fetchone()[0]
cp._conn.execute("INSERT INTO session_heartbeats VALUES ('s1',?,?)", (instance, json.dumps(
    {"status": "active", "next_at": 1.0, "revision": "r", "runs": 0, "limit": 5, "interval_seconds": 60, "since": 1.0,
     "prompt": "p", "agent": "jarvis", "channel": "web", "route": {"channel": "web", "chat": "", "sender": "",
                                                                   "scope": "dm"}})))
cp._conn.execute("UPDATE session_history_instances SET background_task=? WHERE session_id='s1'", (json.dumps(
    {"id": "b", "revision": "r", "instance": instance, "status": "queued", "prompt": "p", "agent": "jarvis",
     "updated_at": 1.0, "reason": ""}),))
cp._conn.commit(); cp._conn.close()
(root / "hooks").mkdir(exist_ok=True)
(root / "hooks" / "hooks.json").write_text(json.dumps({"format": 1, "hooks": [
    {"id": "hk-0123456789", "event": "message.received", "status": "active", "argv": ["/bin/true"],
     "identities": [{}], "guard": False, "timeout_s": 5, "matcher": None}]}), encoding="utf-8")
from agents.core.workspace import db as workspace, mailer
with contextlib.closing(workspace.connect()) as conn:
    conn.execute("INSERT INTO org (id, name, settings_json, created_at) VALUES (1, 'Acme', ?, 1)", (json.dumps(
        {"smtp": {"host": "mail.example", "from_address": "a@mail.example"}, "kept": 1}),))
    conn.execute("INSERT INTO departments (slug, name, created_at) VALUES ('ops', 'Ops', 1)")
    conn.execute("INSERT INTO reports (department_id, name, instructions, schedule_kind, next_run_at, created_at, "
                 "updated_at) VALUES (1, 'Weekly', 'x', 'weekly', 1, 1, 1)")
    conn.commit()
mailer.set_password("synthetic-mail-key")
WorkRunLedger().close()
with contextlib.closing(sqlite3.connect(root / "work_runs.db")) as conn:
    conn.execute("INSERT INTO runs (id, goal_id, title, status, approved_by, budget, started_at, updated_at, "
                 "deadline_at, fingerprint) VALUES ('r1','g1','Run','working','owner','{}',1,1,9e9,'f')")
    conn.commit()
from agents.core.kanban import notifier
from agents.core.kanban.context import KanbanContext, kanban_scope
from agents.core.kanban.upstream import kanban_db as kb
with kanban_scope(KanbanContext(root / "kanban", "owner", can_mutate=True)):
    kb.create_board("work")
    for board in ("default", "work"):
        with kb.connect_closing(board=board) as conn:
            kb.add_notify_sub(conn, task_id=kb.create_task(conn, title="Card", assignee="jarvis"), platform="telegram", chat_id="home")
            notifier._initialize(conn)
            with kb.write_txn(conn):
                conn.execute("INSERT INTO nerva_board_updates (task_id, chat, state, event_id, at) "
                             "SELECT task_id, chat_id, 'waiting', 1, 1 FROM kanban_notify_subs")
souls = root / "souls" / "stark"
souls.mkdir(parents=True)
(souls / "HEARTBEAT.local.md").write_text("---\\nagent: stark\\ncadence: interval:3600\\n---\\nMine\\n", encoding="utf-8")
"""


class Started(Hub):
    """A real hub on a named profile, with only what ``nerva profile start`` gives it."""

    def __init__(self, install: Install, name: str):
        self.root = install.root(name)
        with pytest.MonkeyPatch.context() as patch:
            install.enter(patch)
            env = profile_environment(self.root)
        env.update(JARVIS_TESTING="1", JARVIS_ADMIN_TOKEN="fixture-admin", JARVIS_KEY_DIR=str(install.home / "keys"))
        self.log = install.tmp / f"{name}.log"
        with self.log.open("ab") as log:
            self.proc = subprocess.Popen([sys.executable, "-m", "tests.h146_profile_hub", "200"], cwd=REPO, env=env,
                                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log, text=True,
                                         encoding="utf-8")
        self.watchdog = threading.Timer(240, self.proc.kill)
        self.watchdog.start()


@pytest.fixture(scope="module")
def made(tmp_path_factory):
    """The original, its archive, the copy, and what the command said about it."""
    install = Install(tmp_path_factory.mktemp("clone"))
    with pytest.MonkeyPatch.context() as patch:
        install.enter(patch)
        install.default.mkdir()
        install.ok("profile", "create", "work")
        seed = json.dumps([CHAT, TOKEN, KEPT_KEY, DUE_IN])
        done = subprocess.run([sys.executable, "-c", _SEED, seed], cwd=REPO, text=True, capture_output=True,
                              env=install.env(JARVIS_PROFILE="work"), timeout=140)
        assert done.returncode == 0, done.stderr[-3000:]
        archive = install.json("backup", "create", JARVIS_PROFILE="work")["archive"]
        install.archive, install.before = Path(archive).name, fingerprint(install.root("work"))
        install.said = install.ok("backup", "restore-clone", install.archive, "--profile", "trial",
                                  JARVIS_PROFILE="work")
        yield install


def _rows(root: Path, database: str, query: str) -> list:
    with contextlib.closing(sqlite3.connect(root / database)) as conn:
        return conn.execute(query).fetchall()


@pytest.mark.timeout(280)
def test_the_clone_runs_and_sends_nothing_across_a_deadline_the_plain_copy_does(made):
    made.ok("profile", "import", str(made.root("work") / "backups" / made.archive), "control")
    made.ok("backup", "restore-clone", made.archive, "--profile", "started", JARVIS_PROFILE="work")
    env = made.root("control") / ".env"            # a plain copy would write the original's own log
    env.write_text(env.read_text(encoding="utf-8").replace("JARVIS_LOG_FILE=", "#"), encoding="utf-8")
    copy, control = Started(made, "started"), Started(made, "control")
    try:
        copy.ready()
        control.ready()
        control.tell(held=True)
        limit = time.monotonic() + 60
        while not {"MISSED", "ONCE", "HELD", "ASKED"} <= {text.strip() for text in control.tell()["telegram"]}:
            assert time.monotonic() < limit, (control.tell(), control.log.read_text(encoding="utf-8")[-3000:])
            time.sleep(0.2)

        copy.tell(periodic=True)
        copy.tell(held=True)
        shown = copy.call("GET", "/api/jobs")["jobs"]
        assert {job["name"] for job in shown} == {"Missed", "Held", "Paused", "Once", "Asked"}
        assert {job["paused_reason"] for job in shown} == {REASON}
        assert not any(job["runnable"] for job in shown)
        doctor = copy.call("GET", "/api/jobs/doctor")
        assert doctor["scheduler"]["registered"] == []
        assert copy.tell() == {"telegram": [], "web": []}
        assert copy.call("GET", "/heartbeat/status")["heartbeats"] == []

        # The one job the owner resumes can be tried, and what was held is not sent with it.
        held = next(job for job in shown if job["name"] == "Held")
        assert copy.call("POST", f"/api/jobs/{held['id']}/resume", {})["job"]["runnable"]
        copy.tell(held=True)
        assert copy.tell()["telegram"] == []
    finally:
        for hub in (copy, control):
            hub.end(crash=True)
    runs = "SELECT count(*) FROM job_runs"
    assert _rows(copy.root, "autonomy/jobs.db", runs) == _rows(made.root("work"), "autonomy/jobs.db", runs)
    assert not (copy.root / "ESTOP").exists()
    assert fingerprint(made.root("work")) == made.before


def test_the_command_says_what_it_paused_and_what_it_left_out(made):
    said = made.said
    assert f'paused, with the reason "{REASON}"' in said and "left out" in said
    for name in ("Missed", "Held", "Once", "Asked"):
        assert f"job {name}" in said
    ids = dict(_rows(made.root("trial"), "autonomy/jobs.db", "SELECT name, id FROM jobs"))
    assert f"job Paused ({ids['Paused']}): it was paused already (holiday)" in said
    for item in ("TELEGRAM_BOT_TOKEN in .env", "AUTONOMY_OWNER_CHAT_ID in .env", "autonomy.owner_chat_id",
                 "channels.directory", "stored key TELEGRAM_BOT_TOKEN", "sender_pairing.json", "tokens",
                 "2 board cards' updates to the owner's chat", "1 held or unfinished delivery", "2 open tasks", "SPARE_BOT in .env"):
        assert item in said, said
    assert CHAT not in said and "fixture-of" not in said          # names, never values
    assert "nerva profile start trial --port PORT" in said
    assert "default profile" not in said                  # this one keeps its .env in its own folder


def test_no_channel_key_or_owner_chat_is_in_the_clone_and_the_rest_is(made):
    root = made.root("trial")
    env = (root / ".env").read_text(encoding="utf-8")
    assert "TELEGRAM" not in env and "fixture-of" not in env and CHAT not in env
    assert f"DEEPSEEK_API_KEY={KEPT_KEY}" in env and "# the original's own" in env
    store = SecretStore(root / "security" / "secrets.enc")
    assert store.get("integration.key.TELEGRAM_BOT_TOKEN") is None
    assert store.get("integration.key.OPENROUTER_API_KEY") == KEPT_KEY
    assert list(json.loads(store.get("h034.config.onepassword"))["env"]) == ["XAI_API_KEY"]
    settings = dict(_rows(root, "settings.db", "SELECT category||'.'||key, value FROM settings"))
    assert not [name for name, value in settings.items() if CHAT in value]
    assert settings["llm.tool_loop_max_iterations"] == "12" and settings["llm.kanban_dispatch"] == "false"
    assert f"JARVIS_LOG_FILE={root / 'logs' / 'own.log'}" in env and f"JARVIS_BESIDE={made.root('work')}-2/x" in env
    assert json.loads(settings["llm.project_dir"]) == str(root / "workspace")
    assert "commands.quick_commands" not in settings
    assert not (root / "tokens").exists() and not (root / "update").exists()
    assert CHAT.encode() not in b"".join(p.read_bytes() for p in root.rglob("*") if p.is_file())


def test_nothing_queued_in_the_original_is_open_in_the_clone(made):
    root = made.root("trial")
    for board in ("kanban/kanban.db", "kanban/kanban/boards/work/kanban.db"):
        assert not _rows(root, board, "SELECT task_id FROM kanban_notify_subs UNION SELECT task_id FROM nerva_board_updates")
    assert _rows(root, "autonomy/jobs.db", "SELECT count(*) FROM job_held") == [(0,)]
    assert _rows(root, "autonomy/jobs.db", "SELECT status, reason FROM job_requests") == [("cancelled", REASON)]
    assert _rows(root, "autonomy.db", "SELECT DISTINCT status, decision FROM tasks") == [("rejected", REASON)]
    assert _rows(root, "work_runs.db", "SELECT status, stop_reason FROM runs") == [("stopped", REASON)]
    assert _rows(root, "business/workspace.db", "SELECT active, next_run_at FROM reports") == [(0, None)]
    assert _rows(root, "business/workspace.db", "SELECT settings_json FROM org") == [('{"kept": 1}',)]
    assert SecretStore(root / "business" / "secrets.enc").names() == []
    beat, = _rows(root, "checkpoints/checkpoints.db", "SELECT state FROM session_heartbeats")
    assert json.loads(beat[0])["status"] == "paused" and json.loads(beat[0])["reason"] == REASON
    task, = _rows(root, "checkpoints/checkpoints.db", "SELECT background_task FROM session_history_instances "
                                                      "WHERE background_task IS NOT NULL")
    assert json.loads(task[0])["status"] == "cancelled"
    loop = json.loads(json.loads((root / "sessions" / "session_meta.json").read_text("utf-8"))["loop:s1"])
    assert (loop["status"], loop["paused_reason"]) == ("paused", REASON)
    hooks = json.loads((root / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]
    assert [hook["status"] for hook in hooks] == ["disabled"]
    assert (made.root("work") / "workflows" / "pending.json").is_file()
    assert not (root / "workflows" / "pending.json").exists() and "workflows/pending.json" in made.said
    assert "Mine" in (root / "souls" / "stark" / "HEARTBEAT.before-trial.md").read_text(encoding="utf-8")


def test_a_name_in_use_is_refused_before_anything_is_unpacked(made):
    made.ok("profile", "create", "taken")
    before = sorted(path.name for path in made.profiles.iterdir())
    refused = made.run("backup", "restore-clone", made.archive, "--profile", "taken", JARVIS_PROFILE="work")
    assert refused.returncode == 2 and "already exists" in refused.stderr
    assert list(made.root("taken").iterdir()) == []
    itself = made.run("backup", "restore-clone", made.archive, "--profile", "work", JARVIS_PROFILE="work")
    assert itself.returncode == 2 and fingerprint(made.root("work")) == made.before
    for name in ("default", "../x"):
        assert made.run("backup", "restore-clone", made.archive, "--profile", name).returncode == 2
    assert sorted(path.name for path in made.profiles.iterdir()) == before


def test_an_archive_that_cannot_become_a_profile_leaves_nothing_behind(made, monkeypatch):
    missing = made.run("backup", "restore-clone", "no-such.tar.gz.enc", "--profile", "second", JARVIS_PROFILE="work")
    assert missing.returncode == 2 and "no such" in missing.stderr
    quick = made.json("backup", "create", "--quick", JARVIS_PROFILE="work")["archive"]
    refused = made.run("backup", "restore-clone", quick, "--profile", "second", JARVIS_PROFILE="work")
    assert refused.returncode == 1 and "quick backup" in refused.stderr

    from agents.core import paused_clone

    def broken(*_args):
        raise sqlite3.DatabaseError("malformed")

    monkeypatch.setattr(paused_clone, "_jobs", broken)
    stopped = made.run("backup", "restore-clone", made.archive, "--profile", "second", JARVIS_PROFILE="work")
    assert stopped.returncode == 1 and "malformed" in stopped.stderr
    assert not [path for path in made.profiles.iterdir() if "second" in path.name]
    Path(quick).unlink()


def test_a_plain_backup_of_this_profile_can_be_cloned_and_one_from_elsewhere_cannot(made, tmp_path):
    plain = Path(made.json("backup", "create", "--plain", JARVIS_PROFILE="work")["archive"])
    try:
        elsewhere = tmp_path / plain.name
        elsewhere.write_bytes(plain.read_bytes())
        refused = made.run("backup", "restore-clone", str(elsewhere), "--profile", "third", JARVIS_PROFILE="work")
        assert refused.returncode == 2 and "encrypted" in refused.stderr
        shown = made.json("backup", "restore-clone", plain.name, "--profile", "third", JARVIS_PROFILE="work")
        assert shown["name"] == "third" and len(shown["paused"]) >= 5 and shown["left_out"]
        assert {row[0] for row in _rows(made.root("third"), "autonomy/jobs.db",
                                        "SELECT paused_reason FROM jobs")} == {REASON}
    finally:
        plain.unlink()


def test_an_archive_whose_stored_keys_cannot_be_opened_gives_up_the_named_ones_all_the_same(tmp_path):
    from agents.core import paused_clone

    store = SecretStore(tmp_path / "security" / "secrets.enc")
    store.set("integration.key.TELEGRAM_BOT_TOKEN", "x")
    store.set("h034.config.vault", json.dumps({"env": {"TELEGRAM_BOT_TOKEN": "a/b#c"}}))
    store.set("integration.key.XAI_API_KEY", "y")
    (tmp_path / "security" / "secrets.enc.key").write_bytes(backup._raw_key_cipher("other")._key_b64)
    report = paused_clone.Report()
    paused_clone._stored_keys(tmp_path, report, paused_clone._Values())
    assert SecretStore(tmp_path / "security" / "secrets.enc").names() == ["integration.key.XAI_API_KEY"]
    assert any("TELEGRAM_BOT_TOKEN" in line for line in report.left_out)


def test_the_stored_keys_are_read_with_the_key_the_profile_keeps_in_its_own_env(tmp_path, monkeypatch):
    from agents.core import paused_clone

    monkeypatch.setenv("JARVIS_SECRET_KEY", "the key of the profile that runs the command")
    (tmp_path / ".env").write_text("JARVIS_SECRET_KEY=its-own\n", encoding="utf-8")
    path = tmp_path / "security" / "secrets.enc"
    names = {"TELEGRAM_BOT_TOKEN": "op://v/b/t", "XAI_API_KEY": "op://v/x/k"}
    SecretStore(path, key="its-own").update({
        "h034.config.onepassword": json.dumps({"enabled": True, "env": names}),
        "h034.config.bitwarden": json.dumps({"enabled": True, "hub_keys": True, "project_id": "p"}),
        "copied": "https://api.telegram.org/bot1%3Afixture-of-the-original/x"}, ())
    report, values = paused_clone.Report(), paused_clone._Values()
    values.add(TOKEN)
    with paused_clone._own_keys(tmp_path):
        paused_clone._stored_keys(tmp_path, report, values)
    store = SecretStore(path, key="its-own")
    assert json.loads(store.get("h034.config.onepassword"))["env"] == {"XAI_API_KEY": "op://v/x/k"}
    assert "hub_keys" not in json.loads(store.get("h034.config.bitwarden"))
    assert "copied" not in store.names() and "stored key copied" in report.left_out
    assert os.environ["JARVIS_SECRET_KEY"] == "the key of the profile that runs the command"


def test_the_default_profile_is_cloned_without_a_change_to_it(made, monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "2:only-in-the-shared-env")     # as the command loads that file
    before = {path.name for path in made.default.iterdir()}
    try:
        shutil.copytree(made.root("work"), made.default, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns("backups", ".env"))
        with contextlib.closing(sqlite3.connect(made.default / "settings.db")) as conn:
            conn.execute("UPDATE settings SET value=? WHERE key='quick_commands'", ('{"b": "2:only-in-the-shared-env"}',))
            conn.commit()
        archive = made.json("backup", "create")["archive"]
        original = fingerprint(made.default)
        said = made.ok("backup", "restore-clone", archive, "--profile", "first")
        # Its hub reads the .env beside the checkout or in the data home, neither of them in this folder.
        assert "the .env of the default profile is not in the copy" in said
        assert str(made.root("first") / ".env") in said and "JARVIS_SECRET_KEY" in said
        assert "commands.quick_commands (it repeats" in said and "only-in-the-shared" not in said
        assert fingerprint(made.default) == original
        assert {row[0] for row in _rows(made.root("first"), "autonomy/jobs.db",
                                        "SELECT paused_reason FROM jobs")} == {REASON}
        assert _rows(made.root("first"), "security/audit.db", "SELECT action_taken FROM security_events "
                     "WHERE action_taken LIKE 'profile%'")[-1] == ("profile_cloned",)
    finally:
        for path in made.default.iterdir():
            if path.name not in before:
                shutil.rmtree(path) if path.is_dir() else path.unlink()
