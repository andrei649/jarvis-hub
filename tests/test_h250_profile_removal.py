"""H250: create two profiles, switch explicitly, restart and delete one without exposing the other."""

from __future__ import annotations

import contextlib
import json
import os
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

import pytest

from agents.core import install_identity, local_profiles, paths, profile_lifecycle
from agents.core.local_profiles import ProfileError
from scripts.start_profile import profile_environment
from tests.support.profile_cli import (
    REPO,
    SAVED,
    canaries,
    fingerprint,
    hold_as_hub,
    install,  # noqa: F401 (a fixture)
    let_go,
    planted,  # noqa: F401 (a fixture)
)

pytestmark = pytest.mark.timeout(280)


def _selected(install, name=None):
    env = {"JARVIS_HOME": str(install.default)}
    return {**env, "JARVIS_PROFILE": name} if name else env


def _audit(install):
    with contextlib.closing(sqlite3.connect(install.default / "security" / "audit.db")) as conn:
        return conn.execute("SELECT action_taken, content_preview FROM security_events "
                            "WHERE action_taken LIKE 'profile_%'").fetchall()


def _link(link, target):
    try:
        if os.name == "nt":
            import _winapi

            _winapi.CreateJunction(str(target), str(link))
        else:
            link.symlink_to(target, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("directory links are unavailable")


def test_deleting_one_profile_leaves_the_other_exactly_as_it_was(install):
    for name in ("demo", "house"):
        install.ok("profile", "create", name)
        install.make(name)
    install.cli_ok("config", "set", "llm.tool_loop_max_iterations", "16")
    assert [install.steps(name) for name in ("demo", "house")] == ["12", "14"]   # an explicit switch each
    house, default = fingerprint(install.root("house")), fingerprint(install.default)

    done = install.cli("profile", "delete", "demo", "--confirm", "demo", "--json")
    assert done.returncode == 0, done.stderr
    report = json.loads(done.stdout)
    assert report["deleted"] is True and report["files"] >= 4
    for canary in canaries("house") + canaries("demo"):
        assert canary not in done.stdout + done.stderr

    assert not install.root("demo").exists()
    assert install.names() == ["default", "house"]
    # Nothing of the deleted profile is left on disk, whatever a file is called.
    left = b"".join(p.read_bytes() for p in install.tmp.rglob("*") if p.is_file())
    assert not [c for c in canaries("demo") if c.encode() in left]

    # The other profile and the default one: every byte, then the value as a new process reads it.
    assert fingerprint(install.root("house")) == house
    assert fingerprint(install.default, leave_out=("security/audit.db",)) == {
        name: value for name, value in default.items() if not name.startswith("security/audit.db")}
    assert install.steps("house") == "14" and install.saved("house") == SAVED["house"]

    # The deletion itself is on the surviving installation's audit log, without content.
    rows = _audit(install)
    assert [row[0] for row in rows] == ["profile_delete_started", "profile_deleted"]
    assert all("demo" in row[1] and "canary" not in row[1] for row in rows)


def test_a_deleted_profile_is_not_brought_back_by_selecting_it(install):
    install.make("demo")
    install.ok("profile", "delete", "demo", "--confirm", "demo")
    refused = install.cli("-p", "demo", "config", "set", "llm.tool_loop_max_iterations", "99")
    assert refused.returncode != 0
    assert "deleted" in refused.stderr and "Traceback" not in refused.stderr
    start = subprocess.run([sys.executable, str(REPO / "serve.py")], cwd=REPO, capture_output=True, text=True,
                           env=install.env(JARVIS_PROFILE="demo"), timeout=140)
    assert start.returncode == 78 and "deleted" in start.stderr and "Traceback" not in start.stderr
    assert not install.root("demo").exists()

    # The way out the refusal names works, also for a person whose environment selects the name.
    again = install.cli("profile", "create", "demo", JARVIS_PROFILE="demo")
    assert again.returncode == 2 and "without them" in again.stderr and "JARVIS_PROFILE" in again.stderr
    install.ok("profile", "create", "demo")   # asked for by name: a new, empty profile
    assert list(install.root("demo").iterdir()) == []
    assert install.steps("demo") != "12"


def test_delete_asks_for_the_name_and_a_wrong_answer_changes_nothing(install):
    install.make("demo")
    before = fingerprint(install.root("demo"))
    for args in ((), ("--confirm", "yes"), ("--confirm", "house")):
        refused = install.run("profile", "delete", "demo", *args)   # "demo" waits on a stdin that is no terminal
        assert refused.returncode == 2 and "--confirm demo" in refused.stderr
    plan = install.json("profile", "delete", "demo", "--dry-run")
    assert plan["deleted"] is False and plan["files"] >= len(before) and plan["in_use"] is None
    assert fingerprint(install.root("demo")) == before
    assert not (install.default / "security").exists()


def test_a_terminal_that_types_the_name_deletes_it(install):
    install.root("demo").mkdir(parents=True)
    for typed, code, there in (("house\n", 2, True), ("demo\n", 0, False)):
        done = install.run("profile", "delete", "demo", typed=typed)
        assert done.returncode == code and "Type demo" in done.stderr, done.stderr
        assert install.root("demo").exists() is there


@pytest.mark.parametrize("name", ["default", "../house", "a/b", "", "Demo", " demo"])
def test_default_and_unsafe_names_are_never_deleted(install, name):
    install.root("house").mkdir(parents=True)
    (install.root("house") / "kept").write_text("x", encoding="utf-8")
    refused = install.run("profile", "delete", name, "--confirm", name)
    assert refused.returncode == 2
    assert (install.root("house") / "kept").is_file()


def test_the_selected_profile_and_a_missing_one_are_refused(install):
    install.ok("profile", "create", "demo")
    selected = install.run("-p", "demo", "profile", "delete", "demo", "--confirm", "demo")
    ambient = install.run("profile", "delete", "demo", "--confirm", "demo", JARVIS_PROFILE="demo")
    assert selected.returncode == ambient.returncode == 2 and "selected" in selected.stderr
    assert install.root("demo").is_dir()
    missing = install.run("profile", "delete", "ghost", "--confirm", "ghost")
    assert missing.returncode == 2 and "no profile named ghost" in missing.stderr


def test_a_profile_in_use_is_refused_and_still_works(install):
    install.make("demo")
    hub = hold_as_hub(install, "demo")
    try:
        for pid in (f"pid {hub.pid}", "pid unknown"):       # the lock decides, whatever the file says
            assert _running(install)["demo"]
            assert pid in install.json("profile", "delete", "demo", "--dry-run")["in_use"]
            refused = install.run("profile", "delete", "demo", "--confirm", "demo")
            assert refused.returncode == 1 and pid in refused.stderr
            (install.root("demo") / "hub.lock").write_text("", encoding="ascii")
    finally:
        let_go(hub)
    assert install.saved("demo") == SAVED["demo"]


def _running(install):
    return {row["name"]: row["running"] for row in install.json("profile", "list")["profiles"]}


@contextlib.contextmanager
def _another_program(*words):
    process = subprocess.Popen([sys.executable, "-c", "input()", *words], stdin=subprocess.PIPE)
    try:
        yield process
    finally:
        process.communicate(b"\n", timeout=60)


def test_the_pid_a_stopped_hub_left_behind_does_not_keep_its_profile(install):
    """Every hub that ended leaves its pid in hub.lock. After a restart of the computer
    another program may have it."""
    install.make("demo")
    install.make("house")
    with _another_program() as other:
        for name in ("demo", "house"):
            (install.root(name) / "hub.lock").write_text(str(other.pid), encoding="ascii")
        assert _running(install) == {"default": False, "demo": False, "house": False}
        assert install.json("profile", "delete", "demo", "--dry-run")["in_use"] is None
        install.ok("profile", "delete", "demo", "--confirm", "demo")
        install.ok("profile", "rename", "house", "lab")
        assert other.poll() is None and install.names() == ["default", "lab"]


@pytest.mark.skipif(sys.platform != "linux", reason="a process that ended is read as such from /proc here")
def test_a_hub_that_ended_but_was_not_reaped_does_not_keep_its_profile(install):
    install.make("demo")
    ended = subprocess.Popen([sys.executable, "-c", ""])
    while " Z " not in open(f"/proc/{ended.pid}/stat", encoding="ascii").read():     # noqa: SIM115
        time.sleep(0.02)
    (install.root("demo") / "hub.lock").write_text(str(ended.pid), encoding="ascii")
    assert _running(install)["demo"] is False
    install.ok("profile", "delete", "demo", "--confirm", "demo")
    ended.wait(timeout=60)


def test_the_mark_of_a_headless_runtime_counts_until_its_pid_is_plainly_another_program(install):
    """The coordinator marks the root instead of taking the lock."""
    pytest.importorskip("psutil")
    install.make("demo")
    mark = install.root("demo") / "runtime.pid"
    before_it_started = time.time() - 3600
    for words, stale, running in ((("scripts/coordinator.py",), True, True), ((), False, True), ((), True, False)):
        with _another_program(*words) as other:
            mark.write_text(str(other.pid), encoding="ascii")
            if stale:
                os.utime(mark, (before_it_started, before_it_started))
            assert _running(install)["demo"] is running
            done = install.run("profile", "delete", "demo", "--confirm", "demo")
        if running:
            assert done.returncode == 1 and "runtime" in done.stderr and str(mark) in done.stderr
            assert install.saved("demo") == SAVED["demo"]
    assert done.returncode == 0 and not install.root("demo").exists()


@pytest.mark.skipif(not os.path.isdir("/proc/self/fd"), reason="open files of other processes are read from /proc")
def test_a_profile_another_command_has_open_is_refused(install):
    install.make("demo")
    with open(install.root("demo") / "settings.db", "rb"):
        refused = install.run("profile", "delete", "demo", "--confirm", "demo")
    assert refused.returncode == 1 and f"pid {os.getpid()}" in refused.stderr
    assert install.saved("demo") == SAVED["demo"]


def test_a_look_at_the_hub_lock_does_not_turn_away_a_hub_that_starts(tmp_path):
    (tmp_path / "hub.lock").write_text("", encoding="ascii")
    looking = open(tmp_path / "hub.lock", "rb")  # noqa: SIM115
    install_identity._file_lock(looking, blocking=False)
    threading.Timer(0.08, looking.close).start()
    install_identity.acquire_hub_lock(tmp_path)
    install_identity.release_hub_lock()
    assert install_identity.hub_lock_taken(tmp_path) is False


@pytest.mark.parametrize("first, told", [("rename", "renamed to 'lab'"), ("delete", "was deleted")])
def test_a_deletion_that_loses_to_another_command_does_not_claim_the_profile(install, monkeypatch, first, told):
    install.make("demo")
    environ, second, real_rename = _selected(install), {}, os.rename

    def delete_too():
        try:
            second["result"] = profile_lifecycle.delete(environ, "demo")
        except ProfileError as exc:
            second["refused"] = str(exc)

    loser = threading.Thread(target=delete_too)

    def meanwhile(source, target):
        if loser.ident is None:
            loser.start()
            time.sleep(0.3)                 # it is waiting by now, or it has already acted
        real_rename(source, target)

    with monkeypatch.context() as patch:
        patch.setattr(profile_lifecycle.os, "rename", meanwhile)
        if first == "rename":
            profile_lifecycle.rename(environ, "demo", "lab")
        else:
            profile_lifecycle.delete(environ, "demo")
        loser.join(timeout=60)
    assert "result" not in second and told in second["refused"]
    assert [row for row, _ in _audit(install)].count("profile_deleted") == (first == "delete")
    if first == "rename":
        assert install.saved("lab") == SAVED["demo"]


def test_a_command_that_cannot_wait_longer_says_so(install, monkeypatch):
    install.make("demo")
    monkeypatch.setattr(local_profiles, "_LOCK_WAIT", 0.0)
    with local_profiles.managing(install.profiles):
        for args in (("delete", "demo", "--confirm", "demo"), ("rename", "demo", "lab"), ("create", "lab"),
                     ("export", "demo", "--to", str(install.tmp)), ("describe", "demo", "note")):
            refused = install.run("profile", *args)
            assert refused.returncode != 0 and "still running" in refused.stderr, args
        (install.profiles / ".import.copy.abcdef").mkdir()          # an import that is still unpacking
        listed = install.json("profile", "list")
        assert [row["name"] for row in listed["profiles"]] == ["default", "demo"] and listed["unfinished"] == {}
    assert list(install.json("profile", "list")["unfinished"]) == ["copy"]
    assert install.saved("demo") == SAVED["demo"] and not list(install.tmp.glob("*.enc"))


def test_a_hub_that_starts_during_a_removal_is_refused(install, monkeypatch):
    """The hub resolved its root before the removal and takes the lock after it."""
    root = install.root("demo")
    root.mkdir(parents=True)
    real_rename = os.rename

    def start_a_hub_then_rename(source, target):
        with pytest.raises(install_identity.HubAlreadyRunning, match="did not finish"):
            install_identity.acquire_hub_lock(root)
        assert not install_identity.holds_hub_lock()
        real_rename(source, target)

    monkeypatch.setattr(profile_lifecycle.os, "rename", start_a_hub_then_rename)
    profile_lifecycle.delete(_selected(install), "demo")
    assert not root.exists()
    with pytest.raises(install_identity.HubAlreadyRunning, match="deleted"):
        install_identity.acquire_hub_lock(root)      # it would have made the directory again
    assert not root.exists()


def test_a_failed_move_leaves_the_profile_usable(install, monkeypatch):
    install.make("demo")
    before = fingerprint(install.root("demo"), leave_out=("hub.lock",))

    def refuse(*_):
        raise PermissionError("a handle is open")

    with monkeypatch.context() as patch:
        patch.setattr(profile_lifecycle.os, "rename", refuse)
        with pytest.raises(RuntimeError, match="nothing was deleted"):
            profile_lifecycle.delete(_selected(install), "demo")
    assert fingerprint(install.root("demo"), leave_out=("hub.lock",)) == before
    assert (install.root("demo") / "hub.lock").read_text(encoding="ascii") == ""    # no pid of a command stays
    assert install.saved("demo") == SAVED["demo"]


def test_an_interrupted_deletion_is_finished_by_the_same_command(install, monkeypatch):
    install.make("demo")

    def killed(_tree):
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(profile_lifecycle, "_remove_tree", killed)
        with pytest.raises(KeyboardInterrupt):
            profile_lifecycle.delete(_selected(install), "demo")
    listed = install.json("profile", "list")
    assert [row["name"] for row in listed["profiles"]] == ["default"]
    assert list(listed["unfinished"]) == ["demo"]
    refused = install.run("profile", "create", "demo")
    assert refused.returncode == 2 and "nerva profile delete demo" in refused.stderr

    install.ok("profile", "delete", "demo", "--confirm", "demo")
    assert install.json("profile", "list")["unfinished"] == {}
    assert not [p for p in install.profiles.iterdir() if p.is_dir()]


def test_links_inside_a_deleted_profile_are_removed_and_their_targets_kept(install):
    install.make("house")
    install.ok("profile", "create", "demo")
    outside = install.tmp / "outside"
    outside.mkdir()
    (outside / "kept.txt").write_text("kept", encoding="utf-8")
    _link(install.root("demo") / "to-outside", outside)
    _link(install.root("demo") / "to-house", install.root("house"))
    before = fingerprint(install.root("house"))
    install.ok("profile", "delete", "demo", "--confirm", "demo")
    assert (outside / "kept.txt").read_text(encoding="utf-8") == "kept"
    assert fingerprint(install.root("house")) == before


def test_a_linked_profile_or_profiles_directory_is_refused(install):
    install.make("house")
    before = fingerprint(install.root("house"))
    _link(install.root("alias"), install.root("house"))
    refused = install.run("profile", "delete", "alias", "--confirm", "alias")
    assert refused.returncode == 2 and "linked" in refused.stderr
    assert fingerprint(install.root("house")) == before


def test_read_only_files_and_folders_do_not_stop_a_deletion(install):
    folder = install.root("demo") / "deep" / "locked"
    folder.mkdir(parents=True)
    (folder / "a.txt").write_text("a", encoding="utf-8")
    (folder / "a.txt").chmod(0o400)
    folder.chmod(0o500)
    profile_lifecycle.delete(_selected(install), "demo")
    assert not install.root("demo").exists()
    assert not [p for p in install.profiles.iterdir() if p.is_dir()]


def test_the_pre_forget_copies_of_a_deleted_profile_go_with_it(install):
    install.make("demo")
    install.make("house")
    for name in ("demo", "house"):
        archives = install.profiles / f"{name}-forget-archives"
        archives.mkdir()
        (archives / "jarvis-backup-1.tar.gz.enc").write_bytes(name.encode())
    assert install.names() == ["default", "demo", "house"]      # an archive folder is not a profile
    assert install.json("profile", "delete", "demo", "--dry-run")["forget_archives"]
    install.ok("profile", "delete", "demo", "--confirm", "demo")
    assert not (install.profiles / "demo-forget-archives").exists()
    assert (install.profiles / "house-forget-archives" / "jarvis-backup-1.tar.gz.enc").read_bytes() == b"house"


def test_the_shared_emergency_stop_and_install_id_outlive_the_profile_that_held_them(install):
    install.ok("profile", "create", "demo")
    (install.root("demo") / "ESTOP").write_text('{"reason": "synthetic"}', encoding="utf-8")   # pre-H694 place
    (install.root("demo") / install_identity.ID_FILE).write_text("a" * 32 + "\n", encoding="ascii")
    install.ok("profile", "delete", "demo", "--confirm", "demo")
    assert (install.default / "ESTOP").is_file()
    assert (install.default / install_identity.ID_FILE).read_text(encoding="ascii").strip() == "a" * 32


@pytest.mark.parametrize("key_in_env_file", [False, True])
def test_a_command_without_the_audit_key_does_not_break_a_signed_audit_log(install, monkeypatch, key_in_env_file):
    from agents.core.security.audit import AuditLogger
    from agents.core.security.types import SecurityEvent, SecurityEventType

    path = install.default / "security" / "audit.db"

    def chain():
        with contextlib.closing(AuditLogger(str(path))) as log:
            return log.verify_chain()[0]

    install.make("demo")
    path.unlink(missing_ok=True)
    with monkeypatch.context() as hub:
        hub.setenv("JARVIS_AUDIT_KEY", "signing-key-of-the-owner")
        with contextlib.closing(AuditLogger(str(path))) as log:
            log.log(SecurityEvent(event_type=SecurityEventType.AUDIT_LOG, timestamp=1.0,
                                  content_preview="the hub", action_taken="started"))
    if key_in_env_file:
        (install.home / ".env").write_text("JARVIS_AUDIT_KEY=signing-key-of-the-owner\n", encoding="utf-8")
    done = install.cli("profile", "delete", "demo", "--confirm", "demo")
    if key_in_env_file:
        assert done.returncode == 0 and not install.root("demo").exists(), done.stderr
    else:
        assert done.returncode == 1 and "JARVIS_AUDIT_KEY" in done.stderr and "Traceback" not in done.stderr
        assert install.saved("demo") == SAVED["demo"], "nothing was removed"
    told = install.cli("config", "set", "llm.tool_loop_max_iterations", "7")
    assert told.returncode == 0 and ("not on the audit log" in told.stderr) is not key_in_env_file, told.stderr
    assert "Traceback" not in told.stderr
    monkeypatch.setenv("JARVIS_AUDIT_KEY", "signing-key-of-the-owner")
    assert chain() is True, "a plain row after a signed one reads as tampering"


def test_nothing_is_deleted_when_the_audit_log_cannot_be_written(install):
    install.make("demo")
    install.default.mkdir(exist_ok=True)
    (install.default / "security").write_text("not a folder", encoding="utf-8")
    refused = install.run("profile", "delete", "demo", "--confirm", "demo")
    assert refused.returncode == 1 and "audit log" in refused.stderr
    assert install.saved("demo") == SAVED["demo"]


def test_a_damaged_removal_record_still_refuses_the_name(tmp_path):
    env = {"JARVIS_HOME": str(tmp_path / "install"), "JARVIS_PROFILE": "demo"}
    marker = paths.retired_marker(paths.data_root(env))
    marker.parent.mkdir()
    marker.write_text("{", encoding="utf-8")
    with pytest.raises(RuntimeError, match="removed"):
        paths.data_root(env)
    assert paths.data_root({**env, "JARVIS_PROFILE": "house"}).name == "house"
    with pytest.raises(ProfileError):
        profile_lifecycle.delete({"JARVIS_HOME": env["JARVIS_HOME"]}, "ghost")


# ── two real hubs ────────────────────────────────────────────────────────────

def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class _Hub:
    """This checkout's serve.py on a named profile, started as `nerva profile start` starts it."""

    def __init__(self, install, name, monkeypatch):
        self.port = _free_port()
        with monkeypatch.context() as patch:
            for key, value in install.env().items():
                patch.setenv(key, value)
            env = profile_environment(install.root(name))
        env.update(JARVIS_PORT=str(self.port), JARVIS_TESTING="1", JARVIS_KEY_DIR=str(install.home / "keys"),
                   JARVIS_ADMIN_TOKEN="synthetic-admin")
        self.log = open(install.tmp / f"{name}-{self.port}.log", "w+", encoding="utf-8")  # noqa: SIM115
        self.process = subprocess.Popen([sys.executable, "-s", str(REPO / "serve.py")], cwd=REPO, env=env,
                                        stdout=self.log, stderr=subprocess.STDOUT)

    def get(self, path):
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}",
                                         headers={"X-Admin-Token": "synthetic-admin"})
        with urllib.request.urlopen(request, timeout=20) as reply:
            return reply.read().decode("utf-8")

    def wait(self):
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                break
            try:
                self.get("/healthz")
                return self
            except (urllib.error.URLError, OSError):
                time.sleep(0.2)
        self.log.seek(0)
        raise AssertionError("the hub did not start:\n" + self.log.read()[-3000:])

    def stop(self):
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=40)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=20)
        self.log.close()


def test_two_running_hubs_restart_and_one_is_deleted_while_the_other_serves(install, monkeypatch):
    install.make("demo")
    install.make("house")
    hubs = []

    def start(name):
        hubs.append(_Hub(install, name, monkeypatch))
        return hubs[-1]

    try:
        demo, house = start("demo"), start("house")
        demo.wait()
        house.wait()
        assert _running(install) == {"default": False, "demo": True, "house": True}
        refused = install.run("profile", "delete", "demo", "--confirm", "demo")
        assert refused.returncode == 1 and "in use" in refused.stderr
        assert demo.get("/healthz")                                # the refusal did not disturb it
        demo.stop()
        assert (install.root("demo") / "hub.lock").read_text(encoding="ascii") == str(demo.process.pid)
        assert _running(install)["demo"] is False
        assert install.saved("demo") == SAVED["demo"]
        install.ok("profile", "delete", "demo", "--confirm", "demo")

        settings = house.get("/api/admin/settings")                # still serving, only its own state
        assert "tool_loop_max_iterations" in settings
        assert not [c for c in canaries("demo") if c in settings]
        assert install.names() == ["default", "house"]
        # A profile a hub is using can be copied, and the archive is whole.
        archive = install.json("profile", "export", "house", "--to", str(install.tmp))["archive"]
        install.ok("profile", "import", archive, "copy")
        assert install.saved("copy") == SAVED["house"]
        gone = install.cli("profile", "start", "demo", "--port", str(_free_port()))
        assert gone.returncode == 1 and "deleted" in gone.stderr

        house.stop()                                               # restart: same state, new port
        settings = json.loads(start("house").wait().get("/api/admin/settings"))
        assert '"tool_loop_max_iterations"' in json.dumps(settings) and install.saved("house") == SAVED["house"]
    finally:
        for hub in hubs:
            hub.stop()
