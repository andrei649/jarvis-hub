"""H624 — an update whose process dies in the middle is put right by the next start.

Real git checkouts. The hub "dies" by an exception nothing catches, raised where git or pip was at
work, with the files left as git leaves them when it is killed: some old, some new, some half
written, some gone, and its lock file still there. The next start is ``serve.py``'s own guard.
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from agents.core import hub_restart, hub_update, hub_update_apply
from scripts import update_repair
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

HASH = "--hash=sha256:" + "0" * 64
OLD = {"docs/kept.md": "kept\n", "agents/changed.py": "OLD = 1\n" * 40, "agents/half.py": "HALF = 'old'\n" * 40,
       "agents/gone.py": "GONE = 1\n", "agents/dropped.py": "DROPPED = 1\n",
       "requirements-beta.lock": f"base==1.0 {HASH}\n"}
NEW = {"agents/changed.py": "NEW = 2\n" * 40, "agents/half.py": "HALF = 'new'\n" * 40, "agents/gone.py": "GONE = 2\n",
       "agents/added/deep.py": "ADDED = 1\n" * 40, "agents/new_half.py": "MORE = 1\n" * 40,
       "requirements-beta.lock": f"base==2.0 {HASH}\nextra==1.0 {HASH}\n"}


class Killed(BaseException):
    """The process is gone: no handler, no ``except Exception``, no last word."""


@pytest.fixture
def checkout(upd, monkeypatch):  # noqa: F811
    """A checkout with an update to apply, an owner's edit, and an owner's file git does not track."""
    first = _publish(upd, version="1.0.1", files=OLD)
    _run(upd.work, "merge", "-q", "--ff-only", first, env=upd.env)
    (upd.upstream / "agents" / "dropped.py").unlink()
    target = _publish(upd, files=NEW)
    _pin(target)
    (upd.work / "README.md").write_text("one\nmy own line\n", encoding="utf-8")
    (upd.work / "notes.txt").write_text("my notes\n", encoding="utf-8")
    monkeypatch.setattr(hub_update_apply, "LOCK_WAIT_S", 0.05)
    installs: list[str] = []
    monkeypatch.setattr(hub_update_apply, "install_dependencies", lambda log: installs.append(
        (upd.work / "requirements-beta.lock").read_text(encoding="utf-8")) or True)
    monkeypatch.setattr(hub_update_apply, "reinstall_damaged", lambda log: True)
    monkeypatch.setattr(hub_update_apply, "uninstall_packages", lambda names, log: True)
    return SimpleNamespace(**vars(upd), before=first, target=target, installs=installs)


def _tracked(u) -> dict[str, str]:
    return {name: (u.work / name).read_text(encoding="utf-8")
            for name in _run(u.work, "ls-files", env=u.env).splitlines() if (u.work / name).exists()}


def _index_lock(u):
    return u.work / ".git" / "index.lock"


def _die_in(monkeypatch, point, u):
    real = hub_update_apply._git_noted

    def git(argv, env, timeout, record):
        what = "stash" if "stash" in argv and "push" in argv else "merge" if "merge" in argv else ""
        if what != point.split("-")[0]:
            return real(argv, env, timeout, record)
        hub_update_apply._note_helper(record, 2 ** 22 + 12345)      # the git that was killed with it
        if point == "merge-half":
            for name in ("agents/changed.py", "requirements-beta.lock"):
                (u.work / name).write_text(NEW[name], encoding="utf-8")
            (u.work / "agents/half.py").write_text(NEW["agents/half.py"][:100], encoding="utf-8")
            (u.work / "agents/added").mkdir()
            (u.work / "agents/added/deep.py").write_text(NEW["agents/added/deep.py"], encoding="utf-8")
            (u.work / "agents/new_half.py").write_text(NEW["agents/new_half.py"][:7], encoding="utf-8")
            for name in ("agents/gone.py", "agents/dropped.py"):
                (u.work / name).unlink()
            _index_lock(u).write_bytes(b"half an index")
            raise Killed
        if point == "stash-half":
            real(argv, env, timeout, record)                         # stored, and the files half reset
            (u.work / "README.md").write_text("one\nmy own line\n", encoding="utf-8")
            hub_update_apply._note_helper(record, 2 ** 22 + 12345)
            _index_lock(u).write_bytes(b"")
            raise Killed
        real(argv, env, timeout, record)
        raise Killed

    def dies(*_args, **_kw):
        raise Killed

    if point == "backup":
        monkeypatch.setattr(hub_update_apply, "_backup", dies)
    elif point == "install":
        monkeypatch.setattr(hub_update_apply, "install_dependencies", dies)
    else:
        monkeypatch.setattr(hub_update_apply, "_git_noted", git)


def _killed_update(u, monkeypatch, point):
    queued = _request_apply(u, dirty_policy="stash")
    with monkeypatch.context() as patched:
        _die_in(patched, point, u)
        with pytest.raises(Killed):
            _accept(u, queued["task_id"])


def _start(u, monkeypatch) -> bool:
    """A start of Nerva: serve.py's guard, a second image when it asks for one, then the hub.
    True when the guard started the previous code in its place."""
    import serve

    class Exec(BaseException):
        pass

    def execv(*_args):
        raise Exec

    monkeypatch.setattr(serve.os, "execv", execv)
    monkeypatch.setattr(serve, "_run_previous_code", execv)
    hub_update.reset_for_tests()
    again = False
    try:
        serve.update_boot_guard()
    except Exec:
        again = True
        assert serve.update_boot_guard() is False            # the image that follows goes on
    hub_restart.install(lambda: u.restarts.append(True))
    hub_update_apply._BOOT["commit"] = None
    hub_update_apply.on_boot()
    return again


@pytest.mark.parametrize("point, step, moved", [
    ("backup", "backing up", False),
    ("stash-half", "setting your changes aside", False),
    ("stash", "setting your changes aside", False),
    ("merge-half", "writing the new files", True),
    ("merge", "writing the new files", True),
    ("install", "installing packages", True),
])
def test_the_next_start_puts_an_update_that_was_cut_off_right(checkout, monkeypatch, point, step, moved):
    u = checkout
    files = _tracked(u)
    _killed_update(u, monkeypatch, point)
    assert hub_update_apply.current()["phase"] not in ("restarting", "verified")

    assert _start(u, monkeypatch) is moved

    assert _tracked(u) == files, hub_update_apply.receipts()[-1]
    assert _head(u) == u.before              # the version, and the owner's edit in it
    assert files["README.md"] == "one\nmy own line\n"
    assert (u.work / "notes.txt").read_text(encoding="utf-8") == "my notes\n"
    assert _run(u.work, "status", "--porcelain", env=u.env).splitlines() == ["M README.md", "?? notes.txt"] \
        or _run(u.work, "status", "--porcelain", env=u.env).split() == ["M", "README.md", "??", "notes.txt"]
    assert not _index_lock(u).exists() and not (u.work / "agents/added").exists()
    # the packages of the previous version are installed again only when the new ones may be there
    assert u.installs == ([OLD["requirements-beta.lock"]] if point == "install" else [])
    last = hub_update_apply.receipts()[-1]
    assert last["interrupted_at"] == step
    assert last["result"] == ("rolled_back" if moved else "failed"), last
    assert not last.get("action_needed") and last.get("data_restore_staged") is None
    assert hub_update_apply.current() is None
    shown = u.client.get("/api/admin/ops/update/receipts", headers=ADMIN).json()
    assert shown["receipts"][-1]["interrupted_at"] == step

    # and the same update goes through at the next try
    done = _accept(u, _request_apply(u, dirty_policy="stash")["task_id"])
    assert done["status"] == "ok", done
    assert _head(u) == u.target and u.installs[-1] == NEW["requirements-beta.lock"]
    assert "my own line" in _run(u.work, "show", f"{hub_update_apply.current()['stash']}:README.md", env=u.env)


def test_what_the_owner_wrote_after_the_cut_is_kept_and_named(checkout, monkeypatch):
    u = checkout
    _killed_update(u, monkeypatch, "merge-half")
    (u.work / "agents/half.py").write_text("mine = 1\n", encoding="utf-8")            # a file of both versions
    (u.work / "agents/added/deep.py").write_text("also_mine = 1\n", encoding="utf-8")   # and one only the new has
    assert _start(u, monkeypatch) is True
    assert _head(u) == u.before
    assert (u.work / "agents/half.py").read_text(encoding="utf-8") == "mine = 1\n"
    assert (u.work / "agents/added/deep.py").read_text(encoding="utf-8") == "also_mine = 1\n"
    assert (u.work / "agents/changed.py").read_text(encoding="utf-8") == OLD["agents/changed.py"]
    last = hub_update_apply.receipts()[-1]
    assert any("agents/half.py" in line and "changes of yours" in line for line in last["log"])
    # the edit from before the update is still in git, and the receipt says so instead of "rolled back"
    assert last["result"] == "rollback_incomplete" and last["stash"][:12] in last["action_needed"]


def test_a_checkout_the_owner_moved_since_is_left_alone(checkout, monkeypatch):
    u = checkout
    _killed_update(u, monkeypatch, "merge")
    _run(u.work, "switch", "-q", "-c", "mine", env=u.env)
    (u.work / "agents/changed.py").write_text("mine = 1\n", encoding="utf-8")
    assert _start(u, monkeypatch) is False
    assert _head(u) == u.target and _run(u.work, "branch", "--show-current", env=u.env) == "mine"
    assert (u.work / "agents/changed.py").read_text(encoding="utf-8") == "mine = 1\n"
    last = hub_update_apply.receipts()[-1]
    assert last["result"] == "failed" and "left as it is" in last["action_needed"]
    assert f"nerva-update-{last['id']}" in last["action_needed"]
    assert f"nerva-update-{last['id']}" in _run(u.work, "stash", "list", env=u.env)


def test_a_rollback_that_was_cut_off_goes_on_at_the_next_start(checkout, monkeypatch):
    u = checkout
    (u.work / "README.md").write_text("one\n", encoding="utf-8")
    assert _accept(u, _request_apply(u)["task_id"])["status"] == "ok"
    hub_update_apply.verify_after_restart(lambda: {"ready": True, "version": "1.1.0", "commit": u.target},
                                          deadline=1, sleep=lambda s: None)
    queued = u.client.post("/api/admin/ops/update/rollback", headers=ADMIN, json={"restore_data": False}).json()
    with monkeypatch.context() as patched:
        def dies(argv, env, timeout, record):
            (u.work / "agents/changed.py").write_text(OLD["agents/changed.py"][:50], encoding="utf-8")
            raise Killed

        patched.setattr(hub_update_apply, "_git_noted", dies)
        with pytest.raises(Killed):
            _accept(u, queued["task_id"])
    assert _head(u) == u.target
    assert _start(u, monkeypatch) is True
    assert _head(u) == u.before and _tracked(u) == {**OLD, "README.md": "one\n",
                                                    "agents/__init__.py": '__version__ = "1.0.1"\n'}
    assert u.installs[-1] == OLD["requirements-beta.lock"]
    assert hub_update_apply.receipts()[-1]["result"] == "rolled_back"


def test_recovery_that_is_cut_off_itself_goes_on_at_the_start_after(checkout, monkeypatch):
    u = checkout
    files = _tracked(u)
    _killed_update(u, monkeypatch, "install")
    with monkeypatch.context() as patched:
        def dies(log):
            raise Killed

        patched.setattr(hub_update_apply, "install_dependencies", dies)
        with pytest.raises(Killed):
            _start(u, patched)
    assert hub_update_apply.current()["phase"] == "rolling_back"
    assert _start(u, monkeypatch) is True
    assert _head(u) == u.before and _tracked(u) == files and u.installs == [OLD["requirements-beta.lock"]]
    last = hub_update_apply.receipts()[-1]
    assert last["result"] == "rolled_back" and last["interrupted_at"] == "installing packages"


def test_nothing_starts_beside_a_process_that_is_still_updating(checkout, monkeypatch):
    u = checkout
    _killed_update(u, monkeypatch, "merge-half")
    record = hub_update_apply.current()
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        record["runner"] = hub_update_apply._process(other.pid)
        hub_update_apply._save_current(record)
        with pytest.raises(SystemExit) as stopped:
            hub_update_apply.boot_guard()
        assert "is applying an update" in str(stopped.value)
        with pytest.raises(hub_update_apply.UpdateRefused, match="update_in_progress"):
            hub_update_apply.rollback_offline()
        assert _index_lock(u).exists()                               # nothing was touched
        # its git outlived it: that one is waited for, then ended, and only then the files move
        record.update(runner={"pid": 2 ** 22 + 1, "start": "1"}, helper=hub_update_apply._process(other.pid))
        hub_update_apply._save_current(record)
        monkeypatch.setattr(hub_update_apply, "HELPER_WAIT_S", 0.1)
        monkeypatch.setattr(hub_update_apply, "LOCK_WAIT_S", 5.0)
        os.utime(_index_lock(u), (time.time() - 6, time.time() - 6))
        reaper = __import__("threading").Thread(target=other.wait, daemon=True)
        reaper.start()
        assert _start(u, monkeypatch) is True
        assert other.poll() is not None and _head(u) == u.before
    finally:
        other.kill()
        other.wait()


def test_a_lock_of_another_git_is_never_removed(checkout, monkeypatch):
    u = checkout
    _killed_update(u, monkeypatch, "install")
    _index_lock(u).write_bytes(b"")
    assert _start(u, monkeypatch) is False
    assert _index_lock(u).exists() and _head(u) == u.target
    flight = u.client.get("/api/admin/ops/update/receipts", headers=ADMIN).json()["in_progress"]
    assert "index.lock" in flight["action_needed"] and "nerva update repair" in flight["action_needed"]
    _index_lock(u).unlink()
    assert _start(u, monkeypatch) is True
    assert _head(u) == u.before and hub_update_apply.receipts()[-1]["result"] == "rolled_back"


def test_an_engaged_stop_holds_the_recovery_until_it_is_lifted(checkout, monkeypatch):
    u = checkout
    _killed_update(u, monkeypatch, "install")
    (u.data / "ESTOP").write_text("{}", encoding="utf-8")
    assert _start(u, monkeypatch) is False
    assert _head(u) == u.target
    flight = u.client.get("/api/admin/ops/update/receipts", headers=ADMIN).json()["in_progress"]
    assert "emergency stop" in flight["action_needed"] and "installing packages" in flight["action_needed"]
    (u.data / "ESTOP").unlink()
    assert _start(u, monkeypatch) is True
    assert _head(u) == u.before


def test_an_update_that_lost_a_package_it_needs_is_not_started_again(checkout, monkeypatch):
    """The packages are named, and the version before comes back at the first start, not the fourth."""
    import serve

    u = checkout
    (u.work / "README.md").write_text("one\n", encoding="utf-8")
    assert _accept(u, _request_apply(u)["task_id"])["status"] == "ok"
    monkeypatch.setattr(serve, "missing", ["fastapi"])
    assert _start(u, monkeypatch) is True
    assert _head(u) == u.before
    last = hub_update_apply.receipts()[-1]
    assert last["result"] == "rolled_back" and "fastapi" in last["rollback_reason"]


def test_a_merge_that_fails_in_the_middle_leaves_no_half_version(checkout, monkeypatch):
    """The disk fills up while git writes: the hub is still there and puts the files back itself."""
    u = checkout
    files = _tracked(u)
    real = hub_update_apply._git_noted

    def full(argv, env, timeout, record):
        if "merge" not in argv:
            return real(argv, env, timeout, record)
        (u.work / "agents/changed.py").write_text(NEW["agents/changed.py"], encoding="utf-8")
        (u.work / "agents/new_half.py").write_text(NEW["agents/new_half.py"][:9], encoding="utf-8")
        return 128, "", "No space left on device"

    monkeypatch.setattr(hub_update_apply, "_git_noted", full)
    done = _accept(u, _request_apply(u, dirty_policy="stash")["task_id"])
    assert done["status"] == "failed" and done["reason"] == "fast_forward_failed"
    assert _head(u) == u.before and _tracked(u) == files and not (u.work / "agents/new_half.py").exists()
    assert hub_update_apply.current() is None


def test_after_an_update_the_owner_is_told_how_to_get_the_edits_back(checkout):
    u = checkout
    assert _accept(u, _request_apply(u, dirty_policy="stash")["task_id"])["status"] == "ok"
    stash = hub_update_apply.current()["stash"]
    done = hub_update_apply.verify_after_restart(
        lambda: {"ready": True, "version": "1.1.0", "commit": u.target}, deadline=1, sleep=lambda s: None)
    assert done["result"] == "verified" and f"git stash apply {stash[:12]}" in done["action_needed"]
    _run(u.work, "stash", "apply", stash, env=u.env)
    assert (u.work / "README.md").read_text(encoding="utf-8") == "one\nmy own line\n"


def _here(u, monkeypatch, *args) -> tuple[int, str]:
    """``nerva update …`` at the computer, with no hub running."""
    from io import StringIO

    from agents.cli import nerva
    from agents.core import hub_update_repair

    monkeypatch.setattr(hub_update_repair, "_pip_part", lambda: {"part": "pip", "ok": True, "problem": None,
                                                                 "fix": None, "detail": ""})
    monkeypatch.setattr(hub_update_repair, "_packages_part", lambda: {"part": "packages", "ok": True, "problem": None,
                                                                      "fix": None, "detail": ""})
    monkeypatch.setattr(hub_update_repair, "_put_packages_right", lambda say: True)
    out = StringIO()
    code = nerva.main(["update", *args], context=nerva.Context(out=out, err=out, environ=os.environ))
    return code, out.getvalue()


def test_a_new_version_that_does_not_start_is_taken_back_before_it_meets_the_data(checkout, monkeypatch):
    from agents.core import hub_update_repair

    u = checkout
    files = _tracked(u)
    monkeypatch.setattr(hub_update_repair, "smoke", lambda root: "ImportError: brand_new")
    code, said = _here(u, monkeypatch, "apply", "--offline", "--yes", "--stash")
    assert code == 1 and "the new version does not start: ImportError: brand_new" in said, said
    assert _head(u) == u.before and _tracked(u) == files and hub_update_apply.current() is None
    last = hub_update_apply.receipts()[-1]
    assert last["result"] == "rolled_back" and last["backup"] and not last.get("data_restore_staged")


def test_an_update_at_the_computer_takes_only_what_the_pinned_trust_allows(checkout, monkeypatch):
    from agents.core import hub_update_repair

    u = checkout
    monkeypatch.setattr(hub_update_repair, "smoke", lambda root: None)
    trust = hub_update_apply._trust_path()
    hub_update_apply._write_trust({"mode": "ssh", "keys": [{"fingerprint": "SHA256:" + "a" * 43, "principal": "owner",
                                                            "key": "ssh-ed25519 AAAA"}]}, "owner", None)
    code, said = _here(u, monkeypatch, "apply", "--offline", "--yes", "--stash")
    assert code == 1 and "untrusted_target" in said and _head(u) == u.before, said
    (u.data / "ESTOP").write_text("{}", encoding="utf-8")               # and a stop holds it here too
    trust.unlink()
    code, said = _here(u, monkeypatch, "apply", "--offline", "--yes", "--stash")
    assert code == 1 and "emergency stop" in said and _head(u) == u.before, said
    (u.data / "ESTOP").unlink()
    code, said = _here(u, monkeypatch, "apply", "--offline", "--yes", "--stash")
    assert code == 0 and "signature of this version is not checked" in said and _head(u) == u.target, said
    code, said = _here(u, monkeypatch, "apply", "--offline", "--yes")
    assert code == 1 and "start Nerva once" in said, said               # the last word is the next start's


def test_the_repair_command_refuses_while_a_hub_runs_and_goes_back_when_none_does(checkout, monkeypatch):
    u = checkout
    files = _tracked(u)
    _killed_update(u, monkeypatch, "merge-half")
    holds = ("import sys, time; sys.path.insert(0, sys.argv[1]); from agents.core import install_identity as i; "
             "i.acquire_hub_lock(); print('held', flush=True); time.sleep(60)")
    hub = subprocess.Popen([sys.executable, "-c", holds, str(Path(__file__).resolve().parents[1])], stdout=subprocess.PIPE, text=True)
    try:
        assert hub.stdout.readline().strip() == "held"
        code, said = _here(u, monkeypatch, "repair")
        assert code == 1 and "hub_running" in said and _index_lock(u).exists(), said
    finally:
        hub.kill()
        hub.communicate()
    code, said = _here(u, monkeypatch, "repair")
    assert code == 0 and "cut off while writing the new files: rolled back" in said, said
    assert _head(u) == u.before and _tracked(u) == files and hub_update_apply.current() is None


def test_a_file_written_with_windows_line_ends_counts_as_gits_own(upd):  # noqa: F811
    first = _publish(upd, files={"a.txt": "one\ntwo\nthree\n"})
    _run(upd.work, "merge", "-q", "--ff-only", first, env=upd.env)
    second = _publish(upd, files={"a.txt": "four\nfive\nsix\n", "b.txt": "seven\neight\n"})
    (upd.work / "a.txt").write_bytes(b"four\r\nfive\r")
    (upd.work / "b.txt").write_bytes(b"seven\r\neight\r\n")
    done = update_repair.put_back(upd.work, first, second)
    assert done["ok"] and done["restored"] == ["a.txt"] and done["removed"] == ["b.txt"] and not done["kept"]
    assert _run(upd.work, "status", "--porcelain", env=upd.env) == ""


def test_a_file_that_a_power_cut_filled_with_zeros_is_not_the_owners(upd):  # noqa: F811
    first = _head(upd)
    second = _publish(upd, files={"README.md": "two\n" * 40, "added.txt": "more\n" * 40})
    (upd.work / "README.md").write_bytes(b"two\ntwo\n" + b"\0" * 152)
    (upd.work / "added.txt").write_bytes(b"\0" * 200)
    _run(upd.work, "fetch", "-q", env=upd.env)
    done = update_repair.put_back(upd.work, first, second)
    assert done["ok"] and not done["kept"], done
    assert _run(upd.work, "status", "--porcelain", env=upd.env) == ""


def test_a_file_that_the_new_version_makes_a_folder_comes_back(upd):  # noqa: F811
    first = _publish(upd, files={"thing": "a file\n"})
    _run(upd.work, "merge", "-q", "--ff-only", first, env=upd.env)
    (upd.upstream / "thing").unlink()
    second = _publish(upd, files={"thing/part.py": "X = 1\n"})
    _run(upd.work, "merge", "-q", "--ff-only", second, env=upd.env)
    done = update_repair.put_back(upd.work, first, second)
    assert done["ok"] and done["restored"] == ["thing"] and done["removed"] == ["thing/part.py"], done
    assert _run(upd.work, "status", "--porcelain", env=upd.env) == ""


def test_a_folder_that_leads_out_of_the_checkout_is_not_followed(upd):  # noqa: F811
    first = _head(upd)
    second = _publish(upd, files={"extra/file.txt": "theirs\n"})
    outside = upd.tmp / "outside"
    outside.mkdir()
    (outside / "file.txt").write_text("theirs\n", encoding="utf-8")
    try:
        (upd.work / "extra").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("this account may not make links")
    done = update_repair.put_back(upd.work, first, second)
    assert done["ok"] and done["kept"] == ["extra/file.txt"] and (outside / "file.txt").exists()
