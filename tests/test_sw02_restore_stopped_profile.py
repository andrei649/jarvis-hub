"""SW-02: `nerva -p NAME backup restore` works while that profile's hub is stopped, and only then."""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import threading
from contextlib import closing
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from agents.core import backup as bk
from agents.core import install_identity, profile_endpoint
from tests.profile_bundle_helpers import cli, here

CONFIRM = ("--confirm", "RESTORE")


def _write(root: Path, word: str) -> None:
    (root / "souls").mkdir(parents=True, exist_ok=True)
    (root / "souls" / "note.md").write_text(word, encoding="utf-8")
    with closing(sqlite3.connect(root / "settings.db")) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS t (v TEXT)")
        db.execute("DELETE FROM t")
        db.execute("INSERT INTO t VALUES (?)", (word,))


def _read(root: Path) -> tuple[str, str]:
    with closing(sqlite3.connect(root / "settings.db")) as db:
        [(value,)] = db.execute("SELECT v FROM t").fetchall()
    return (root / "souls" / "note.md").read_text(encoding="utf-8"), value


def _tree(root: Path) -> dict[str, bytes | None]:
    return {p.relative_to(root).as_posix(): p.read_bytes() if p.is_file() else None for p in root.rglob("*")}


@pytest.fixture
def box(tmp_path, monkeypatch):
    """An installation with the profiles trial and house, and a backup of each one's first state."""
    before = dict(os.environ)
    roots = {"default": tmp_path / "install", "trial": tmp_path / "install-profiles" / "trial",
             "house": tmp_path / "install-profiles" / "house"}

    def nerva(*args: str, **env: str):
        return here(monkeypatch, tmp_path, *args, **env)

    made = SimpleNamespace(tmp=tmp_path, nerva=nerva, roots=roots, trial=roots["trial"], archives={})
    for name, root in roots.items():
        _write(root, f"{name} first")
        result = nerva("-p", name, "backup", "create", "--json")
        assert result.returncode == 0, result.stderr
        made.archives[name] = Path(json.loads(result.stdout)["archive"]).name
        _write(root, f"{name} later")
    made.archive = made.archives["trial"]
    yield made
    os.environ.clear()
    os.environ.update(before)


def _untouched(box, result, *said: str) -> None:
    """The command refused, said why, and neither restored nor left anything to be restored later."""
    assert result.returncode == 1, result.stdout + result.stderr
    assert result.stdout == ""
    for words in said:
        assert words in result.stderr
    assert _read(box.trial) == ("trial later", "trial later")
    assert bk.pending_restore(box.trial) is None and bk.last_restore(box.trial) is None


@pytest.fixture
def hub(box):
    """What a running hub of the trial profile shows this computer: its lock, record and port."""
    asked = []

    class Answers(BaseHTTPRequestHandler):
        def _say(self, value, run):
            body = json.dumps(value).encode()
            self.send_response(200)
            self.send_header(profile_endpoint.HEADER, run)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if state.foreign:
                self.send_error(404)
            else:
                self._say({}, state.profile_run or "another")

        def do_POST(self):
            asked.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            self._say({"pending": 7, "restart": "self"}, state.profile_run)

        def log_message(self, *args):
            pass

    state = SimpleNamespace(profile_run=None, foreign=False)
    server = HTTPServer(("127.0.0.1", 0), Answers)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    env = {"JARVIS_HOME": str(box.roots["default"]), "JARVIS_PROFILE": "trial"}
    yield SimpleNamespace(
        asked=asked, state=state, port=server.server_port, record=box.trial / profile_endpoint.FILE,
        lock=lambda: install_identity.exclusive_root(box.trial),
        publish=lambda: profile_endpoint.publish(state, env, server.server_port))
    server.shutdown()
    server.server_close()
    thread.join()


# ── the profile's hub is stopped ─────────────────────────────────────────────────────

def test_a_restore_of_one_stopped_profile_brings_back_its_data_and_changes_no_other_profile(box):
    others = {name: _tree(box.roots[name]) for name in ("default", "house")}
    result = cli(box.tmp, "-p", "trial", "backup", "restore", box.archive, *CONFIRM)      # as a real process
    assert result.returncode == 0, result.stderr
    assert f"restored {box.archive} in place" in result.stdout
    assert "applies to profile: trial" in result.stderr
    assert _read(box.trial) == ("trial first", "trial first")
    assert {name: _tree(box.roots[name]) for name in others} == others

    # The way back it names is a restore of the same kind.
    rollback = bk.last_restore(box.trial)["rollback"]
    result = box.nerva("-p", "trial", "backup", "restore", rollback, *CONFIRM)
    assert result.returncode == 0, result.stderr
    assert _read(box.trial) == ("trial later", "trial later")
    assert {name: _tree(box.roots[name]) for name in others} == others


@pytest.mark.parametrize("selection", ["JARVIS_PROFILE", "NERVA_PROFILE"])
def test_the_profile_can_be_selected_by_the_environment_too(box, selection):
    others = {name: _tree(box.roots[name]) for name in ("default", "house")}
    result = box.nerva("backup", "restore", box.archive, *CONFIRM, **{selection: "trial"})
    assert result.returncode == 0, result.stderr
    assert _read(box.trial) == ("trial first", "trial first")
    assert {name: _tree(box.roots[name]) for name in others} == others


def test_a_hub_that_ran_and_stopped_does_not_stand_in_the_way(box, hub):
    with hub.lock(), hub.publish():
        pass
    # The number a stopped hub leaves in its lock file may belong to any other program by now.
    (box.trial / install_identity.HUB_LOCK_FILE).write_text(str(os.getppid()), encoding="ascii")
    result = box.nerva("-p", "trial", "backup", "restore", box.archive, *CONFIRM)
    assert result.returncode == 0 and "restored" in result.stdout, result.stderr
    assert _read(box.trial) == ("trial first", "trial first") and hub.asked == []


def test_the_restore_still_needs_the_typed_word_and_an_archive_of_that_profile(box):
    result = box.nerva("-p", "trial", "backup", "restore", box.archive)
    assert result.returncode == 2 and "--confirm RESTORE" in result.stderr
    assert _read(box.trial) == ("trial later", "trial later")
    result = box.nerva("-p", "trial", "backup", "restore", "jarvis-backup-none.tar.gz.enc", *CONFIRM)
    _untouched(box, result, "no such backup")
    result = box.nerva("-p", "trial", "backup", "restore", box.archives["house"], *CONFIRM)
    _untouched(box, result, "no such backup")
    missing = box.nerva("-p", "nobody", "backup", "restore", box.archive, *CONFIRM)
    assert missing.returncode == 1 and "no such backup" in missing.stderr
    assert not (box.trial.parent / "nobody").exists()


def test_a_hub_cannot_start_on_the_profile_while_it_is_being_restored(box, monkeypatch):
    seen, restore = [], bk.restore_backup

    def during(*args, **kwargs):
        seen.append(install_identity.hub_lock_taken(box.trial))
        return restore(*args, **kwargs)

    monkeypatch.setattr(bk, "restore_backup", during)
    result = box.nerva("-p", "trial", "backup", "restore", box.archive, *CONFIRM)
    assert result.returncode == 0 and seen == [True], result.stderr
    assert not install_identity.hub_lock_taken(box.trial)


# ── the profile is in use, or it cannot be told ──────────────────────────────────────

def test_a_running_hub_of_the_profile_is_asked_for_an_approval(box, hub):
    with hub.lock(), hub.publish():
        result = box.nerva("-p", "trial", "backup", "restore", box.archive, *CONFIRM)
    assert result.returncode == 0 and "approval #7" in result.stdout, result.stderr
    assert hub.asked == [("/api/admin/backup/restore", {"name": box.archive})]
    assert _read(box.trial) == ("trial later", "trial later")


@pytest.mark.parametrize("record", ["missing", "nobody answers", "another hub answers"])
def test_a_profile_whose_lock_is_held_is_never_restored_in_place(box, hub, record):
    if record != "missing":
        port = hub.port if record == "another hub answers" else 1
        hub.record.write_text(json.dumps({"port": port, "run": "a" * 32}), encoding="utf-8")
    with hub.lock():
        for confirm in (CONFIRM, ()):
            result = box.nerva("-p", "trial", "backup", "restore", box.archive, *confirm)
            _untouched(box, result, "trial", "in use", "Stop")
    assert hub.asked == []


def test_a_profile_that_is_taken_after_the_first_look_is_not_restored(box, hub, monkeypatch):
    monkeypatch.setattr(install_identity, "hub_lock_taken", lambda root: False)
    with hub.lock():
        _untouched(box, box.nerva("-p", "trial", "backup", "restore", box.archive, *CONFIRM), "in use")


@pytest.mark.parametrize("record", ["nobody answers", "another hub answers", "another program answers", "damaged", "link"])
def test_a_stale_address_record_refuses_until_it_is_removed_as_the_message_says(box, hub, record):
    if record == "link":
        try:
            hub.record.symlink_to(box.tmp / "gone.json")
        except OSError:
            pytest.skip("this account cannot make symbolic links")
    else:
        hub.state.foreign = record == "another program answers"
        port = hub.port if record.startswith("another") else 1
        hub.record.write_text("{" if record == "damaged" else json.dumps({"port": port, "run": "a" * 32}),
                              encoding="utf-8")
    result = box.nerva("-p", "trial", "backup", "restore", box.archive, *CONFIRM)
    _untouched(box, result, str(hub.record), "delete that file")
    assert hub.asked == []
    hub.record.unlink()
    result = box.nerva("-p", "trial", "backup", "restore", box.archive, *CONFIRM)
    assert result.returncode == 0 and _read(box.trial) == ("trial first", "trial first"), result.stderr


def test_a_record_copied_with_a_live_profile_does_not_reach_the_original_or_restore_the_copy(box, hub):
    copy = box.trial.parent / "copy"
    with hub.lock(), hub.publish():
        shutil.copytree(box.trial, copy, ignore=shutil.ignore_patterns("hub.lock"))
        result = box.nerva("-p", "copy", "backup", "restore", box.archive, *CONFIRM)
    assert result.returncode == 1 and str(copy / profile_endpoint.FILE) in result.stderr
    assert hub.asked == [] and _read(copy) == ("trial later", "trial later")


@pytest.mark.parametrize("env, said", [
    ({"NERVA_HUB_URL": "https://hub.example"}, "loopback hub"),
    ({"NERVA_PROFILE": "house"}, "Conflicting"),
])
def test_a_remote_address_or_two_selected_profiles_restore_nothing_here(box, env, said):
    result = box.nerva("-p", "trial", "backup", "restore", box.archive, *CONFIRM, **env)
    _untouched(box, result, said)


def test_the_default_profile_named_by_hand_is_not_restored_beside_another_profiles_hub(box, hub):
    with hub.lock(), hub.publish():
        result = box.nerva("-p", "default", "backup", "restore", box.archives["default"], *CONFIRM,
                           NERVA_HUB_URL=f"http://127.0.0.1:{hub.port}")
    assert result.returncode == 1 and "does not match the selected profile" in result.stderr
    assert hub.asked == [] and _read(box.roots["default"]) == ("default later", "default later")


def test_a_stopped_profile_is_still_refused_where_only_its_hub_can_answer(box):
    result = box.nerva("-p", "trial", "status")
    assert result.returncode == 1 and "Start the selected profile" in result.stderr
