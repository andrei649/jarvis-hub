"""H174: the app shows exactly what an uninstall removes, and an accepted request removes exactly that.

Everything goes through the hub's own routes and a real approval queue. One test runs a real hub
from a copy of the checkout with a ``.venv`` of its own and lets it uninstall itself; the test of
"program and data" runs the real helper with the interpreter that ``.venv`` was made with.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import shutil
import site
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest

from agents.core import (
    backup,
    estop,
    hub_restart,
    hub_update,
    hub_update_apply,
    install_identity,
    paths,
    uninstall_app,
)
from agents.core.autonomy import approval_contract, irreversible, jobs_wake
from agents.core.autonomy.executor import TaskExecutor
from agents.core.autonomy.policy import AutonomyPolicy
from agents.core.autonomy.queue import TaskQueue
from agents.core.autonomy.worker import AutonomyWorker
from agents.core.ingestion import lifecycle
from tests.service_manager_rig import free_port, wait_for
from tests.support.host_read import bare_host, host_was_read_in_a_container  # noqa: F401 — autouse fixture

REPO = Path(__file__).resolve().parents[1]
URL = "/api/admin/ops/uninstall"
ADMIN = {"X-Admin-Token": "adm-h174-synthetic"}
BASE_PYTHON = getattr(sys, "_base_executable", None) or sys.executable
posix_only = pytest.mark.skipif(os.name != "posix", reason="windows-lane os-posix-api: the hub becomes the helper "
                                                           "in place (execve) on POSIX only")


#: The hub looks for accepted cards once a minute; in this copy it does so at once.
QUICK_TICK = """
import sys, threading, time
def quick():
    while True:
        time.sleep(0.02)
        found = sys.modules.get("agents.core.autonomy_coordinator")
        if hasattr(found, "AutonomyCoordinator"):
            found.autonomy_tick_seconds = lambda orch: 0.3
            return
if sys.orig_argv[-1:] == ["serve.py"]:
    threading.Thread(target=quick, daemon=True).start()
"""


def _files(folder: Path) -> dict[str, str]:
    """Every file, link and folder under *folder*, with what is in it."""
    found = {}
    for path in sorted(folder.rglob("*")):
        name = path.relative_to(folder).as_posix()
        found[name] = (f"-> {os.readlink(path)}" if path.is_symlink() else
                       "folder" if path.is_dir() else hashlib.sha256(path.read_bytes()).hexdigest())
    return found


def _venv(checkout: Path) -> None:
    """A ``.venv`` of the checkout's own, which finds the packages of the one the tests run in."""
    subprocess.run([BASE_PYTHON, "-m", "venv", "--without-pip", str(checkout / ".venv")], check=True)
    packages = next((checkout / ".venv").glob("lib/python*/site-packages"), checkout / ".venv" / "Lib" / "site-packages")
    (packages / "tests.pth").write_text("\n".join([*site.getsitepackages(), "import quick_tick"]), encoding="utf-8")
    (packages / "quick_tick.py").write_text(QUICK_TICK, encoding="utf-8")


def _desktop(home: Path, checkout: Path) -> list[Path]:
    """A desktop app built from source, with a launcher and a cache."""
    made = [checkout / "desktop" / "src-tauri" / "target", home / ".local" / "share" / "applications" / "jarvis-hub.desktop",
            home / ".cache" / "com.jarvis.hub"]
    (made[0] / "release").mkdir(parents=True)
    (made[0] / "release" / "jarvis-hub-desktop").write_bytes(b"program")
    made[1].parent.mkdir(parents=True)
    made[1].write_text("[Desktop Entry]\n", encoding="utf-8")
    made[2].mkdir(parents=True)
    (made[2] / "page").write_bytes(b"cached")
    return made


# ── the real thing ────────────────────────────────────────────────────────────

@posix_only
def test_a_real_hub_shows_the_list_stops_on_the_accept_and_exactly_the_list_is_gone(tmp_path):
    checkout, home = tmp_path / "nerva", tmp_path / "home"
    checkout.mkdir()
    for name in ("agents", "optional-skills", "runtime", "scripts", "services", "skills"):
        if (REPO / name).is_dir():
            shutil.copytree(REPO / name, checkout / name, ignore=shutil.ignore_patterns("__pycache__"), symlinks=True)
    shutil.copy(REPO / "serve.py", checkout)
    (checkout / ".env").write_text("NERVA_TEST_NOTE=1\n", encoding="utf-8")
    _venv(checkout)
    desktop = _desktop(home, checkout)
    from agents.cli import service_install

    service = home / ".config" / "systemd" / "user" / "jarvis-hub.service"
    service.parent.mkdir(parents=True)
    service.write_text(f"# {service_install.marker_line(checkout)}\n[Service]\n", encoding="utf-8")
    started_by = service.parent / "default.target.wants" / service.name
    started_by.parent.mkdir()
    started_by.symlink_to(service)
    foreign = service.with_name("other.service")
    foreign.write_text("[Service]\n", encoding="utf-8")

    port, journal = free_port(), tmp_path / "journal"
    env = {"PATH": os.defpath, "HOME": str(home), "LANG": "C.UTF-8", "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1",
           "JARVIS_PORT": str(port), "JARVIS_TESTING": "1", "JARVIS_CONTAINER": "none", "TMPDIR": str(tmp_path)}

    def ask(path, body=None):
        request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers={"content-type": "application/json"},
                                         data=None if body is None else json.dumps(body).encode())
        with urllib.request.urlopen(request, timeout=20) as answer:  # nosec B310 - loopback
            return json.loads(answer.read())

    def ready():
        with contextlib.suppress(OSError, ValueError):
            return ask("/readyz")["ready"]

    def text():
        return journal.read_text(encoding="utf-8", errors="replace")

    with open(journal, "ab") as out:
        hub = subprocess.Popen([str(checkout / ".venv" / "bin" / "python"), "serve.py"], cwd=checkout, env=env,
                               stdout=out, stderr=out, stdin=subprocess.DEVNULL)
    try:
        wait_for(ready, what="the hub is ready", log=text)
        shown = ask(URL)["modes"]["software"]
        assert shown["root"] == str(checkout), "never the checkout the tests run in"
        assert shown["can_run"], shown["refused"]
        listed = {row["path"] for row in shown["removes"]}
        assert listed == {str(checkout / ".venv"), str(service), str(started_by), *map(str, desktop)}
        assert {str(checkout), str(checkout / ".env"), str(checkout / "memory_logs")} <= {row["path"] for row in shown["keeps"]}
        assert next(row for row in shown["removes"] if row["what"] == "program")["bytes"] > 0

        asked = ask(URL, {"mode": "software", "typed": "nerva", "list_id": shown["list_id"]})
        assert all(Path(path).exists() for path in listed) and hub.poll() is None    # asking removes nothing
        before = _files(tmp_path)
        with contextlib.suppress(OSError):                # the answer may go down with the hub
            ask(f"/autonomy/tasks/{asked['task_id']}/decision", {"action": "accept"})
        wait_for(lambda: hub.poll() is not None, what="Nerva stops and the helper ends", log=text)
        assert hub.returncode == 0, text()[-3000:]

        after = _files(tmp_path)
        gone = {name for name in before if name not in after and not name.startswith("nerva/memory_logs/")}
        assert not [path for path in listed if os.path.lexists(path)]
        assert [name for name in gone if not any((tmp_path / name).is_relative_to(path) for path in listed)] == []
        receipt = Path(asked["receipt"])
        told = receipt.read_text(encoding="utf-8")
        assert {line.split(": ", 1)[1] for line in told.splitlines() if line.startswith("  removed: ")} == listed
        # Nothing of the program, the settings or what belongs to somebody else changed.
        own = str(receipt.relative_to(tmp_path))
        changed = {name for name in after if after[name] != before.get(name)} - {own, "journal"}
        assert all(name.startswith("nerva/memory_logs/") for name in changed), changed      # the hub's own last writes
        assert "Application shutdown failed" not in text()
        assert "nerva/memory_logs/autonomy.db" in after and foreign.exists()
        with pytest.raises((urllib.error.URLError, OSError)):
            ask("/healthz")
    finally:
        if hub.poll() is None:
            hub.kill()
            hub.wait()


# ── the routes over a small install ───────────────────────────────────────────

@pytest.fixture
def app(tmp_path, monkeypatch):
    """The hub's routes, a real queue and worker, and a small install in a folder of its own."""
    from fastapi.testclient import TestClient

    from agents import web

    home, checkout, data = tmp_path / "home", tmp_path / "nerva", tmp_path / "store" / "my-data"
    for folder in (home, checkout / ".venv" / "bin", data):
        folder.mkdir(parents=True)
    (checkout / ".venv" / "bin" / "tool").write_bytes(b"12345")
    for name, value in {"HOME": home, "USERPROFILE": home, "JARVIS_HOME": data, "JARVIS_KEY_DIR": home / "keys",
                        "XDG_DATA_HOME": home / ".local" / "share", "XDG_CACHE_HOME": home / ".cache",
                        "XDG_CONFIG_HOME": home / ".config", "LOCALAPPDATA": home / "local", "APPDATA": home / "roaming",
                        "ProgramFiles": home / "programs"}.items():
        monkeypatch.setenv(name, str(value))
    bare_host(monkeypatch)
    for name in ("JARVIS_PROFILE", "JARVIS_FORGET_ARCHIVE_DIR", "JARVIS_FORGET_ARCHIVE_KEEP", "NERVA_DESKTOP_SHELL_PID",
                 "JARVIS_ACTION_KERNEL", "JARVIS_TASK_MEDIATION", "NERVA_SERVICE_WRAPPER"):
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    monkeypatch.setattr(paths, "app_root", lambda: checkout)
    monkeypatch.setattr(hub_update_apply, "lock_path", lambda: tmp_path / "checkout.lock")
    monkeypatch.setattr(uninstall_app, "STOP_DELAY_S", 0.0)
    monkeypatch.setattr(web, "ADMIN_TOKEN", ADMIN["X-Admin-Token"])
    monkeypatch.setattr(web, "USER_TOKEN", "usr-h174-synthetic")
    monkeypatch.setattr(web.app, "dependency_overrides", {})
    queue = TaskQueue(str(tmp_path / "queue.db")).initialize()
    executor = TaskExecutor()
    worker = AutonomyWorker(queue, policy=AutonomyPolicy(mode="ask"), executor=executor.execute)
    orch = SimpleNamespace(autonomy=worker, autonomy_queue=queue, audit=None, intent_log=None, kill_switch=None)

    async def execute(task):
        return await irreversible.execute(task, orch=orch)

    executor.register(uninstall_app.KIND, execute)
    monkeypatch.setattr(web, "orch", orch)
    hub_update.reset_for_tests()
    hub_restart.reset()
    stops = []
    hub_restart.install(lambda: stops.append(True))
    client = TestClient(web.app)
    client.headers.update(ADMIN)
    yield SimpleNamespace(client=client, home=home, checkout=checkout, data=data, queue=queue, worker=worker,
                          orch=orch, stops=stops, tmp=tmp_path, patch=monkeypatch)
    hub_restart.reset()
    hub_update.reset_for_tests()
    queue.close()


def _shown(app, mode="software") -> dict:
    return app.client.get(URL).json()["modes"][mode]


def _ask(app, wanted="software", **changes):
    shown = _shown(app, wanted)
    return app.client.post(URL, json={"mode": wanted, "typed": shown["phrase"], "list_id": shown["list_id"], **changes})


def _decide(app, task_id, decision="accept"):
    async def go():
        await app.worker.apply_decision(task_id, decision, decided_by="owner")
        await app.worker.tick(limit=5)

    asyncio.run(go())
    return app.queue.get(task_id)


def _last_act(app):
    """What serve.py runs once the server has drained."""
    wait_for(lambda: app.stops, what="the hub is asked to stop", seconds=5)
    return hub_restart.last_act()


def _as_process(app):
    """The helper as the hub starts it: the same interpreter and arguments, from the real code."""
    ran = []

    def become(python, argv, env):
        ran.append(subprocess.run([python, *argv[1:]], env=env, cwd=REPO, capture_output=True, text=True, check=False))
        raise OSError("this test goes on")

    app.patch.setattr(uninstall_app.os, "execve", become)
    app.patch.setattr(uninstall_app.os, "chdir", lambda _to: None)
    return ran


@posix_only
def test_program_and_data_erases_what_the_page_listed_keeps_the_rest_and_makes_a_safety_copy_first(app):
    sessions = backup.pre_forget_dir(app.data) / "sessions"
    from agents.core.session_archive import BACKUP_SUFFIX

    (app.data / "security").mkdir()
    with contextlib.closing(sqlite3.connect(app.data / "security" / "audit.db")) as audit, audit:
        audit.execute("CREATE TABLE kept (row TEXT)")
    for name, content in {"notes.json": '{"a": 1}', "conversation.jsonl": '{"q": 1}\n', "uploads/photo.png": "png",
                          "embedding_cache/x": "x", "security/intent.jsonl": "audit",
                          "canvas.json": '{"b": 2}',
                          "backups/old.tar.gz": "copy"}.items():
        (app.data / name).parent.mkdir(exist_ok=True)
        (app.data / name).write_text(content, encoding="utf-8")
    sessions.mkdir(parents=True)
    (sessions / f"s{BACKUP_SUFFIX}").write_text("deleted chat", encoding="utf-8")
    older = sessions.parent / "jarvis-backup-20250101-000000-pre-forget.tar.gz.enc"
    older.write_bytes(b"the copy an earlier forget made")
    (app.checkout / ".env").write_text("KEY=1\n", encoding="utf-8")
    shown = _shown(app, "software_and_data")
    assert shown["can_run"] and shown["phrase"] == "my-data"
    erased = {row["name"] for row in shown["data"]["erased"]}
    kept = {row["name"] for row in shown["data"]["kept"]}
    assert {"notes.json", "conversation.jsonl", "uploads", "embedding_cache", "backups"} <= erased
    assert "security" in kept and shown["data"]["chat_copies"] == 1 and shown["data"]["old_copies"] == 1
    assert {str(app.data / name) for name in kept} | {str(app.checkout / ".env"), str(backup.pre_forget_dir(app.data))} \
        <= {row["path"] for row in shown["keeps"]}

    asked = _ask(app, "software_and_data").json()
    on_the_card = next(line for line in app.queue.get(asked["task_id"]).payload["removes"] if line.startswith(str(app.data)))
    assert "copies of deleted chats: 1" in on_the_card and "older safety copies: 1" in on_the_card
    before = _files(app.data)
    done = _decide(app, asked["task_id"])
    assert done.status == "done", done.result
    ran = _as_process(app)
    _last_act(app)()
    assert ran[0].returncode == 0, ran[0].stdout + ran[0].stderr
    after = _files(app.data)
    assert after["security/intent.jsonl"] == before["security/intent.jsonl"]
    with contextlib.closing(sqlite3.connect(app.data / "security" / "audit.db")) as audit:
        assert audit.execute("SELECT count(*) FROM kept").fetchone() == (0,)
    for name in before:
        if name.split("/")[0] in erased and name.split("/")[0] not in kept and before[name] != "folder":
            assert after.get(name) != before[name], name
    assert not list(sessions.glob(f"*{BACKUP_SUFFIX}")) and not older.exists() and not (app.checkout / ".venv").exists()
    told = Path(asked["receipt"]).read_text(encoding="utf-8")
    archive = next(line for line in told.splitlines() if "safety copy: " in line).split("safety copy: ")[1]
    assert Path(archive).is_file() and backup.verify_backup(archive)["ok"]
    assert f"erased: {app.data}" in told and "NOT ERASED" not in told


@posix_only
def test_with_no_safety_copy_to_be_kept_the_page_the_card_and_the_receipt_promise_none(app):
    (app.data / "notes.json").write_text('{"a": 1}', encoding="utf-8")
    promised = _shown(app, "software_and_data")
    assert promised["data"]["copy_stays"] is True
    app.patch.setenv("JARVIS_FORGET_ARCHIVE_KEEP", "0")
    shown = _shown(app, "software_and_data")
    assert shown["data"]["copy_stays"] is False and shown["can_run"]
    assert "safety_copy" not in {row["what"] for row in shown["keeps"]}
    assert shown["list_id"] != promised["list_id"], "a card that promised a copy is not carried out without one"
    asked = _ask(app, "software_and_data").json()
    card = app.queue.get(asked["task_id"]).payload
    on_the_card = json.dumps([card["removes"], card["keeps"], card["preview"]])
    assert "no safety copy is left" in on_the_card and "encrypted safety copy" not in on_the_card
    _decide(app, asked["task_id"])
    ran = _as_process(app)
    _last_act(app)()
    assert ran[0].returncode == 0, ran[0].stdout + ran[0].stderr
    told = Path(asked["receipt"]).read_text(encoding="utf-8")
    assert "safety copy: none is left" in told and not list(backup.pre_forget_dir(app.data).glob("*.enc"))


@posix_only
def test_data_that_cannot_be_copied_first_stops_the_uninstall_with_everything_in_place(app):
    (app.data / "notes.json").write_text('{"a": 1}', encoding="utf-8")
    asked = _ask(app, "software_and_data").json()
    _decide(app, asked["task_id"])
    backup.pre_forget_dir(app.data).write_text("a file where the folder of the copy should be", encoding="utf-8")
    ran = _as_process(app)
    _last_act(app)()
    assert ran[0].returncode == 1
    assert (app.data / "notes.json").read_text(encoding="utf-8") == '{"a": 1}' and (app.checkout / ".venv").is_dir()
    told = Path(asked["receipt"]).read_text(encoding="utf-8")
    assert "nothing was removed: your data was not erased (purge aborted: " in told


def test_old_imports_that_no_erase_touches_are_on_the_list_of_what_stays(app):
    app.patch.setattr(lifecycle, "app_root", lambda: app.checkout)
    imports = app.checkout / "data"
    (imports / "whatsapp").mkdir(parents=True)
    assert str(imports) not in {row["path"] for row in _shown(app, "software_and_data")["keeps"]}
    (imports / "whatsapp" / "chat.txt").write_text("hello", encoding="utf-8")
    row = next(row for row in _shown(app, "software_and_data")["keeps"] if row["path"] == str(imports))
    assert row["what"] == "your_data" and "delete them yourself" in row["hint"]


@pytest.mark.parametrize("end, says", [("missing", "nothing was removed: your data was not erased (could not start "),
                                       ("killed", "a safety copy, when it was finished, is in the folder named above")])
def test_a_data_step_that_never_ran_or_was_killed_is_not_reported_as_a_copy_that_was_made(app, monkeypatch, end, says):
    asked = _ask(app, "software_and_data").json()
    _decide(app, asked["task_id"])
    if end == "killed":
        monkeypatch.setattr(subprocess, "run", lambda argv, **_kw: subprocess.CompletedProcess(argv, -9, "", ""))
    receipt = Path(asked["receipt"])
    argv = uninstall_app.helper_argv(uninstall_app.plan("software_and_data"), receipt, sys.executable)
    argv[argv.index("--hub-python") + 1] = str(app.tmp / "no-python-here")
    assert uninstall_app.main(argv[argv.index("--mode"):]) == 1
    told = receipt.read_text(encoding="utf-8")
    assert says in told and "was made before that" not in told and (app.checkout / ".venv").is_dir()


# ── asking ────────────────────────────────────────────────────────────────────

def test_only_the_owner_sees_the_list_or_asks_and_a_page_elsewhere_cannot(app):
    body = {"mode": "software", "typed": "nerva", "list_id": _shown(app)["list_id"]}
    for headers in ({"X-Admin-Token": ""}, {"X-Admin-Token": "", "Authorization": "Bearer usr-h174-synthetic"}):
        assert app.client.get(URL, headers=headers).status_code in (401, 403)
        assert app.client.post(URL, json=body, headers=headers).status_code in (401, 403)
    assert app.client.post(URL, json=body, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert app.queue.list() == []


@pytest.mark.parametrize("change, status, error", [
    ({"typed": "Nerva"}, 400, "confirm_required"), ({"typed": "my-data"}, 400, "confirm_required"),
    ({"list_id": "0" * 16}, 409, "changed"), ({"mode": "everything"}, 422, None), ({"typed": ""}, 422, None),
    ({"force": True}, 422, None),
])
def test_a_wrong_name_or_another_list_queues_nothing(app, change, status, error):
    answer = _ask(app, **change)
    assert answer.status_code == status and answer.json().get("error") == error
    assert app.queue.list() == [] and (app.checkout / ".venv").is_dir()


def test_two_clicks_are_one_card_and_the_card_shows_every_path_in_full_in_a_chat_too(app):
    _desktop(app.home, app.checkout)
    first, second = _ask(app).json(), _ask(app).json()
    assert first == second and first["status"] == "pending_approval"
    card = approval_contract.view(app.orch, str(first["task_id"]))
    # The folders of a person's computer: a test's own have random names, which read as keys.
    card["args"] = json.loads(json.dumps(card["args"]).replace(str(app.tmp), "/home/ana"))
    lines, partial = approval_contract.scope_lines(card)
    assert partial is None, (partial, lines)
    for row in _shown(app)["removes"]:
        assert any(row["path"].replace(str(app.tmp), "/home/ana") in line for line in lines), row
    assert card["tier"] == 3 and not card["reversible"]


def test_a_declined_card_or_a_list_that_changed_since_removes_nothing(app):
    declined = _ask(app).json()["task_id"]
    _decide(app, declined, "reject")
    asked = _ask(app).json()["task_id"]
    _desktop(app.home, app.checkout)              # more to remove than the card says
    refused = _decide(app, asked)
    assert refused.result["reason"] == "changed"
    assert (app.checkout / ".venv").is_dir() and app.stops == [] and hub_restart.last_act() is None
    assert not list(app.data.parent.glob("nerva-uninstall-*"))


@pytest.mark.parametrize("why, code, mode", [
    ("container", "container", "desktop_app"), ("frozen", "packaged", "software"), ("raw", "manual", "software"),
    ("shell", "desktop_app_open", "software"), ("python", "no_system_python", "software"),
    ("update", "update_in_progress", "software"), ("restore", "restore_pending", "software"),
    ("profile", "other_profile_runs", "software"), ("inside", "data_holds_program", "software_and_data"),
    ("nothing", "nothing_installed", "software"), ("timer", "starts_for_jobs", "software"),
    ("profile's timer", "starts_for_jobs", "software_and_data"), ("copy", "copy_goes_too", "software_and_data"), ("stop", "estop_engaged", "software"),
    ("profile's lock", "lock_not_writable", "software"),
])
def test_where_an_uninstall_cannot_work_it_is_refused_with_the_reason(app, why, code, mode):
    held = None
    if why == "container":
        app.patch.setattr(hub_update, "_install_kind", lambda: "container")
    elif why == "frozen":
        app.patch.setattr(paths, "is_frozen", lambda: True)
    elif why == "raw":
        hub_restart.reset()
    elif why == "shell":
        app.patch.setenv("NERVA_DESKTOP_SHELL_PID", str(os.getpid()))
    elif why == "python":
        app.patch.setattr(uninstall_app.sys, "_base_executable", str(app.checkout / ".venv" / "bin" / "tool"), raising=False)
        app.patch.setattr(uninstall_app.sys, "prefix", str(app.checkout / ".venv"))
    elif why == "update":
        hub_update_apply._save_current({"id": "r1", "kind": "update"})
    elif why == "restore":
        app.patch.setattr(backup, "boot_restore_due", lambda *_a: True)
    elif why == "profile":
        other = paths.profiles_root(app.data) / "work"
        other.mkdir(parents=True)
        held = install_identity._open_hub_lock(other / install_identity.HUB_LOCK_FILE)
        install_identity._file_lock(held, blocking=False)
    elif why == "inside":
        app.patch.setenv("JARVIS_HOME", str(app.tmp))
    elif why.endswith("timer"):                   # as the hub leaves it with jobs.wake = computer
        home = app.data if why == "timer" else paths.profiles_root(app.data) / "work"
        (home / "jobs").mkdir(parents=True)
        jobs_wake.record_path(home).write_text('{"trigger": "computer"}', encoding="utf-8")
    elif why == "profile's lock":                 # as `sudo nerva -p work` leaves it
        lock = paths.profiles_root(app.data) / "work" / install_identity.HUB_LOCK_FILE
        lock.parent.mkdir(parents=True)
        lock.touch()
        app.patch.setattr(uninstall_app.os, "access", lambda path, how, _may=os.access: Path(path) != lock and _may(path, how))
    elif why == "copy":
        app.patch.setenv("JARVIS_FORGET_ARCHIVE_DIR", str(app.data / "archives"))
    elif why == "nothing":
        shutil.rmtree(app.checkout / ".venv")
    try:
        shown = _shown(app, mode)
        if why == "stop":                         # no reason of the install: the request asks the stops
            app.patch.setattr(estop, "is_engaged", lambda *_a: True)
        else:
            assert not shown["can_run"] and code in [row["code"] for row in shown["refused"]]
            assert all(row["detail"] for row in shown["refused"])
        answer = app.client.post(URL, json={"mode": mode, "typed": shown["phrase"], "list_id": shown["list_id"]})
        assert answer.status_code == 409 and answer.json()["error"] == code and answer.json()["detail"]
        assert app.queue.list() == []
    finally:
        if held is not None:
            install_identity._file_unlock(held)
            held.close()


@pytest.mark.parametrize("whose", ["", "work"])
def test_a_windows_task_that_starts_nerva_is_removed_first_and_a_service_is_named_as_staying(app, whose):
    from agents.cli import service_install, service_task

    (paths.profiles_root(app.data) / "work").mkdir(parents=True)
    task = service_install.names_for(whose).task
    app.patch.setattr(uninstall_app, "_windows", lambda: True)
    app.patch.setattr(service_task, "schtasks_path", lambda: "schtasks.exe")
    app.patch.setattr(service_install, "windows_names", lambda: ["JarvisHub"])
    made = {task: service_task.mark(app.checkout)}
    app.patch.setattr(service_install, "_run", lambda argv: (
        (0, made[argv[3]]) if argv[:3] == ["schtasks.exe", "/Query", "/TN"] and argv[3] in made else (1, "")))
    shown = _shown(app)
    assert [row["code"] for row in shown["refused"]] == ["starts_as_task"]
    assert service_install.typed(whose, "service uninstall") in shown["refused"][0]["detail"]
    made[task] = service_task.mark(app.tmp / "another checkout")
    shown = _shown(app)
    assert shown["can_run"], shown["refused"]
    service = next(row for row in shown["keeps"] if row["what"] == "other_service")
    assert service["path"] == "JarvisHub" and "-Uninstall" in service["hint"]


# ── after the accept ──────────────────────────────────────────────────────────

def test_the_desktop_app_alone_goes_at_once_and_nerva_goes_on(app):
    made = _desktop(app.home, app.checkout)
    shown = _shown(app, "desktop_app")
    listed = {row["path"] for row in shown["removes"]}
    if os.name == "posix":
        assert listed == set(map(str, made))
    asked = _ask(app, "desktop_app").json()
    done = _decide(app, asked["task_id"])
    assert done.status == "done", done.result
    assert not [path for path in listed if os.path.lexists(path)]
    assert (app.checkout / ".venv").is_dir() and app.stops == []
    assert "removed: " in Path(asked["receipt"]).read_text(encoding="utf-8")


def test_a_stop_engaged_after_the_accept_still_holds_the_uninstall(app):
    asked = _ask(app).json()
    halts = iter([None, "estop_engaged"])
    app.patch.setattr(hub_update, "restart_halt", lambda *_a: next(halts))
    _decide(app, asked["task_id"])
    receipt = Path(asked["receipt"])
    wait_for(lambda: "nothing was removed" in receipt.read_text(encoding="utf-8"), what="the receipt says it", seconds=5)
    assert app.stops == [] and hub_restart.last_act() is None and (app.checkout / ".venv").is_dir()
    assert hub_update.snapshot()["status"] == "failed"


def _helper(app, asked, *more):
    p = uninstall_app.plan("software")
    argv = uninstall_app.helper_argv(p, Path(asked["receipt"]), sys.executable)
    return uninstall_app.main([*argv[argv.index("--mode"):], *more])


def test_a_data_folder_written_as_a_relative_path_is_not_taken_for_another_profile(app, monkeypatch):
    monkeypatch.chdir(app.data.parent)
    monkeypatch.setenv("JARVIS_HOME", "../store/my-data")
    held = install_identity._claim(app.data)      # the hub that answers
    try:
        shown = _shown(app)
        assert shown["can_run"], shown["refused"]
        assert "profile_data" not in {row["what"] for row in shown["keeps"]}
        asked = _ask(app).json()
        _decide(app, asked["task_id"])
    finally:
        install_identity._unclaim(held)
    assert _helper(app, asked) == 0 and not (app.checkout / ".venv").exists()


def test_the_folder_of_the_copies_a_forget_keeps_is_no_profile(app):
    """It has a profile's name in front and lies beside the profiles."""
    from agents.core.local_profiles import FORGET_ARCHIVES

    homes = paths.profiles_root(app.data)
    mine, others = homes / f"work{FORGET_ARCHIVES}", homes / f"play{FORGET_ARCHIVES}"
    for folder in (homes / "work", homes / "play", mine, others):
        folder.mkdir(parents=True)
    app.patch.setenv("JARVIS_PROFILE", "work")
    stays = [(row["what"], row["path"]) for row in _shown(app, "software_and_data")["keeps"]]
    assert [what for what, path in stays if path == str(mine)] == ["safety_copy"], "named once, as what it is"
    assert ("profile_data", str(others)) in stays and ("profile_data", str(homes / "play")) in stays
    asked = _ask(app).json()
    _decide(app, asked["task_id"])
    assert _helper(app, asked) == 0 and not (app.checkout / ".venv").exists()
    assert (homes / "play" / install_identity.HUB_LOCK_FILE).exists(), "a profile is kept from starting"
    assert not list(mine.iterdir()) and not list(others.iterdir())


def test_an_environment_that_a_repair_kept_aside_is_on_the_list_and_goes_with_the_program(app):
    """H623 — it is as big as a whole install, and an uninstall left it there without a word."""
    aside = app.checkout / ".venv.damaged-20260101-101010"
    aside.mkdir()
    (aside / "big").write_bytes(b"1234567")
    rows = {row["path"]: row for row in _shown(app)["removes"]}
    assert (rows[str(aside)]["what"], rows[str(aside)]["bytes"]) == ("program", 7)
    assert str(aside) in {row["path"] for row in _shown(app, "desktop_app")["keeps"]}
    asked = _ask(app).json()
    _decide(app, asked["task_id"])
    assert _helper(app, asked) == 0 and not aside.exists() and not (app.checkout / ".venv").exists()
    assert f"removed: {aside}" in Path(asked["receipt"]).read_text(encoding="utf-8")


def test_the_helper_removes_nothing_but_the_approved_list_and_names_what_is_left(app, monkeypatch):
    asked = _ask(app).json()
    _decide(app, asked["task_id"])
    receipt = Path(asked["receipt"])
    p = uninstall_app.plan("software")
    argv = uninstall_app.helper_argv(p, receipt, sys.executable)
    late = _desktop(app.home, app.checkout)       # put there while the hub was stopping
    assert uninstall_app.main(argv[argv.index("--mode"):]) == 1
    assert (app.checkout / ".venv").is_dir() and all(path.exists() for path in late)
    assert "not what was approved" in receipt.read_text(encoding="utf-8")

    monkeypatch.setattr(uninstall_app, "FILE_WAIT_S", 0)
    keep = shutil.rmtree
    monkeypatch.setattr(uninstall_app.uninstall.shutil, "rmtree",
                        lambda path, *a, **k: None if Path(path).name == ".venv" else keep(path, *a, **k))
    assert _helper(app, asked) == 0
    told = receipt.read_text(encoding="utf-8")
    assert f"STILL THERE, whole or in part: {app.checkout / '.venv'}" in told and f"removed: {late[0]}" in told


@pytest.mark.parametrize("whose", ["this data folder", "another profile"])
def test_a_hub_started_again_before_the_helper_began_keeps_everything(app, whose):
    work = paths.profiles_root(app.data) / "work"
    work.mkdir(parents=True)
    asked = _ask(app).json()
    _decide(app, asked["task_id"])
    mine = app.data if whose == "this data folder" else work
    held = install_identity._claim(mine)
    try:
        assert _helper(app, asked) == 1
    finally:
        install_identity._unclaim(held)
    assert (app.checkout / ".venv").is_dir() and "nothing was removed: " in Path(asked["receipt"]).read_text(encoding="utf-8")

    def while_it_removes(*_a, **_k):
        assert install_identity.hub_lock_taken(mine), "a hub that starts now is refused"
        return []

    app.patch.setattr(uninstall_app, "_remove", while_it_removes)
    assert _helper(app, asked) == 0 and not install_identity.hub_lock_taken(mine)


def test_on_windows_a_helper_beside_the_hub_waits_until_the_hub_is_gone(app, monkeypatch):
    asked = _ask(app).json()
    _decide(app, asked["task_id"])
    started = []
    monkeypatch.setattr(uninstall_app, "_windows", lambda: True)
    monkeypatch.setattr(subprocess, "Popen", lambda argv, **kw: started.append((argv, kw)))
    assert _last_act(app)() == 0
    argv, options = started[0]
    assert argv[0] == uninstall_app.base_python(app.checkout) and argv[-2:] == ["--wait-pid", str(os.getpid())]
    assert options["creationflags"] and not Path(argv[0]).is_relative_to(app.checkout)

    monkeypatch.setattr(uninstall_app, "HUB_WAIT_S", 0.3)
    assert _helper(app, asked, "--wait-pid", str(os.getpid())) == 1      # it is still there
    assert (app.checkout / ".venv").is_dir() and "did not end" in Path(asked["receipt"]).read_text(encoding="utf-8")
    monkeypatch.setattr(uninstall_app, "HUB_WAIT_S", 20)
    alive = iter([True, True, False])
    monkeypatch.setattr(install_identity, "_pid_alive", lambda _pid: next(alive))
    began = time.monotonic()
    assert _helper(app, asked, "--wait-pid", "4242") == 0
    assert time.monotonic() - began >= 0.3 and not (app.checkout / ".venv").exists()
