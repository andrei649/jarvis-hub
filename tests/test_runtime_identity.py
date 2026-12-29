"""SW-01. Compare boot and disk without disclosing profile paths or guessing a build."""

import io
import os
import subprocess
import sys
from types import SimpleNamespace

import psutil
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from agents.cli.nerva import Context, main
from agents.core import lifecycle_ledger, service_status, support_bundle
from agents.core.checkpoint import CheckpointManager
from agents.core.routers import sessions, status


def test_runtime_guard_and_changed_checkout(tmp_path, monkeypatch):
    root = tmp_path / "private-home"
    git = root / ".git"
    git.mkdir(parents=True)
    head = git / "HEAD"
    head.write_text("a" * 40, encoding="ascii")
    hud = root / "agents/web/v2"
    (hud / "assets").mkdir(parents=True)
    (hud / "assets/index-Z_1.js").touch()
    (hud / "index.html").write_text(
        '<script type="module" crossorigin src="./assets/index-Z_1.js"></script>', encoding="utf-8"
    )
    monkeypatch.setattr(status, "_ROOT", root)
    monkeypatch.setattr(status, "_STARTUP_REVISION", support_bundle.checkout_revision(root))
    app = FastAPI()
    app.state.runtime_profile = ("studio", "named")
    app.include_router(status.router)

    def deny():
        raise HTTPException(401)

    app.dependency_overrides[status.user_guard] = deny
    with TestClient(app) as client:
        assert client.get("/api/status/runtime").status_code == 401
        app.dependency_overrides[status.user_guard] = lambda: None
        assert client.get("/api/status/runtime").json()["checkout_revision"] == "a" * 12
        head.write_text("b" * 40, encoding="ascii")
        monkeypatch.setattr(status, "_LAUNCHED_BY", "terminal")
        monkeypatch.setattr(service_status, "cached_probe", lambda: {"manager": "none", "state": "unsupported"})
        response = client.get("/api/status/runtime")
        assert "no-store" in response.headers["cache-control"]
        assert response.json() == {
            "port": 80, "pid": os.getpid(), "started_by": "terminal", "service_manager": None,
            "startup_revision": "a" * 12,
            "checkout_revision": "b" * 12,
            "hud_entry": "index-Z_1.js",
            "profile": "studio",
            "scope": "named",
        }
        (hud / "assets/index-Z_1.js").unlink()
        assert client.get("/api/status/runtime").json()["hud_entry"] is None


def test_unknown_build_is_neither_a_match_nor_arbitrary_text(tmp_path):
    assert support_bundle.checkout_revision(tmp_path) is None
    git = tmp_path / ".git"
    git.mkdir()
    head = git / "HEAD"
    for bad in ("private value", "ref: ../private", "a" * 12, "0" * 40 + "secret"):
        head.write_text(bad, encoding="utf-8")
        assert support_bundle.checkout_revision(tmp_path) is None
    head.write_text("ref: refs/heads/main", encoding="ascii")
    (git / "packed-refs").write_text("f" * 40 + " refs/heads/main\n", encoding="ascii")
    assert support_bundle.checkout_revision(tmp_path) == "f" * 12
    (tmp_path / "index.html").write_text(
        '<script type="module" src="https://example.invalid/assets/index-abc.js"></script>',
        encoding="utf-8",
    )
    assert status._hud_entry(tmp_path) is None


def test_linked_checkout_reports_its_own_revision(tmp_path):
    common = tmp_path / "repo/.git"
    private = common / "worktrees/linked"
    private.mkdir(parents=True)
    (common / "HEAD").write_text("a" * 40, encoding="ascii")
    (private / "commondir").write_text("../..", encoding="ascii")
    (private / "HEAD").write_text("ref: refs/heads/topic", encoding="ascii")
    (common / "refs/heads").mkdir(parents=True)
    (common / "refs/heads/topic").write_text("b" * 40, encoding="ascii")
    (tmp_path / ".git").write_text("gitdir: repo/.git/worktrees/linked", encoding="ascii")
    assert support_bundle.checkout_revision(tmp_path) == "b" * 12
    assert support_bundle.checkout_revision(common.parent) == "a" * 12


@pytest.mark.parametrize(("env", "expected"), [
    ({}, ("default", "default")),
    ({"JARVIS_HOME": "private"}, ("default", "custom")),
    ({"JARVIS_MEMORY_DIR": "private"}, ("default", "custom")),
    ({"JARVIS_USER_HOME": "private"}, ("default", "custom")),
    ({"JARVIS_PROFILE": "studio", "JARVIS_HOME": "private"}, ("studio", "named")),
    ({"JARVIS_PROFILE": "../invalid"}, (None, None)),
])
def test_profile_scope_never_exposes_root(env, expected):
    assert status.profile_scope(env) == expected


class _Stream:
    def __init__(self, tty):
        self.tty = tty

    def isatty(self):
        if self.tty is None:
            raise ValueError("I/O operation on closed file")
        return self.tty


SHELL = "NERVA_DESKTOP_SHELL_PID"


@pytest.mark.parametrize(("env", "streams", "expected"), [
    ({SHELL: "77"}, (_Stream(False),), "desktop"),
    ({SHELL: "77"}, (_Stream(True),), "desktop"),
    ({SHELL: "78"}, (_Stream(True),), "terminal"),            # inherited by a program some hub started
    ({SHELL: "78"}, (_Stream(False),), "unknown"),
    ({SHELL: "77; evil"}, (None, _Stream(None)), "unknown"),  # not a pid; no and closed streams
    ({SHELL: "9" * 5000}, (_Stream(False),), "unknown"),
    ({}, (None, _Stream(None), _Stream(True)), "terminal"),
    ({}, (), "unknown"),
])
def test_only_the_desktop_app_that_is_the_parent_owns_the_hub(monkeypatch, env, streams, expected):
    monkeypatch.setattr(lifecycle_ledger, "manager", lambda env: "")
    assert service_status.launched_by(env, starters=lambda: (77,), streams=streams) == expected


def test_a_child_of_the_named_app_reports_it_from_a_real_process():
    """The mark the desktop app sets, on a real child of this process and on its grandchild."""
    code = "from agents.core import service_status as s; print(s.launched_by(streams=()), flush=True)"
    nested = f"import subprocess, sys; {code}; subprocess.run([sys.executable, '-c', {code!r}], check=True)"
    done = subprocess.run([sys.executable, "-c", nested], cwd=status._ROOT, capture_output=True, text=True, timeout=60,
                          env={**os.environ, SHELL: str(os.getpid())}, check=True)
    assert done.stdout.split() == ["desktop", "unknown"], done.stderr


def test_on_windows_the_process_before_the_parent_counts_only_behind_a_venv_launcher(monkeypatch):
    """Without a venv there is no launcher in between: that process started some other hub, not this program."""
    parent = os.getppid()
    monkeypatch.setattr(sys, "prefix", sys.base_prefix)
    assert service_status._starter_pids("win32") == (parent,)
    monkeypatch.setattr(sys, "prefix", os.path.join(sys.base_prefix, "a-venv"))
    assert service_status._starter_pids("win32") == (parent, psutil.Process(parent).ppid())


@pytest.mark.parametrize(("launched", "block", "expected"), [
    ("unknown", {"manager": "systemd", "state": "managed"}, ("service", "systemd")),
    ("terminal", {"manager": "nssm", "state": "managed"}, ("service", "nssm")),
    ("unknown", {"manager": "task-scheduler", "state": "managed"}, ("service", "task-scheduler")),
    ("terminal", {"manager": "systemd", "state": "unconfirmed"}, ("terminal", None)),
    ("desktop", {"manager": "launchd", "state": "managed"}, ("desktop", None)),
    ("container", {"manager": "none", "state": "unsupported"}, ("container", None)),
])
def test_only_a_confirmed_service_manager_is_the_owner(launched, block, expected):
    assert service_status.started_by(launched, block) == expected


def test_the_desktop_app_marks_the_hub_it_starts_with_its_own_pid():
    hub_rs = (status._ROOT / "desktop/src-tauri/src/hub.rs").read_text(encoding="utf-8")
    assert f'.env("{SHELL}", std::process::id().to_string())' in hub_rs


def test_each_live_session_in_both_lists_names_the_process_that_holds_it(tmp_path, monkeypatch):
    checkpoints = CheckpointManager(str(tmp_path / "checkpoints.db"))
    checkpoints.initialize()
    for sid in ("talking", "opened", "resting"):
        checkpoints.create_session_record(sid)
    orch = SimpleNamespace(
        checkpoints=checkpoints, session_id="opened", live_session_ids=lambda: {"opened"},
        turn_holders=lambda: [{"surface": "telegram", "session_id": "talking", "started_at": 1.0, "age_s": 2}])
    monkeypatch.setattr(sessions, "get_orch", lambda: orch)
    app = FastAPI()
    app.include_router(sessions.router)
    app.dependency_overrides[sessions.user_guard] = app.dependency_overrides[sessions.admin_guard] = lambda: None
    held = {"talking": {"pid": os.getpid(), "answering": True, "surface": "telegram"},
            "opened": {"pid": os.getpid(), "answering": False, "surface": None}, "resting": None}
    try:
        with TestClient(app) as client:
            for path in ("/sessions", "/sessions/page"):
                rows = client.get(path).json()["sessions"]
                assert {row["id"]: row["holder"] for row in rows} == held, path
            orch.live_session_ids = orch.turn_holders = lambda: 1 / 0     # nothing can be told: no holder is claimed
            assert {row["holder"] for row in client.get("/sessions").json()["sessions"]} == {None}
        out = io.StringIO()
        ctx = Context(environ={}, out=out, err=out, inp=io.StringIO(""), client_factory=lambda env: SimpleNamespace(
            get=lambda path: {"sessions": [{"id": sid, "holder": holder} for sid, holder in held.items()]}))
        assert main(["sessions"], context=ctx) == 0
        assert out.getvalue().splitlines() == [
            f"talking  (answering in hub process {os.getpid()})", f"opened  (open in hub process {os.getpid()})", "resting"]
    finally:
        checkpoints.close()
