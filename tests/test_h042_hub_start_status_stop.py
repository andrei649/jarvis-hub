"""H042: `nerva hub start | status | stop | restart` runs a hub in the background, says what it is
doing and ends it in order.

Every hub here is a real process of this checkout's ``serve.py``. One is the whole product; the
others run a one-line application in its place, because what they show is the launcher and the
command line, not the application.
"""
from __future__ import annotations

import io
import json
import os
import socket
import subprocess  # nosec B404 - this interpreter
import sys
import time
from contextlib import suppress
from pathlib import Path
from types import SimpleNamespace

import pytest

from agents.cli import hub_cmd, nerva
from agents.core import hub_process, install_identity
from agents.core import lifecycle_ledger as ledger

pytestmark = pytest.mark.timeout(240)

#: Runs before serve.py: the application is one function that knows /readyz, and does what HUB_APP says.
_STAND_IN = '''
import os, sys
from pathlib import Path
if "serve.py" in " ".join(sys.orig_argv):
    import asyncio, json, time, types
    how = os.environ.get("HUB_APP", "")
    async def app(scope, receive, send):
        if scope["type"] == "lifespan":
            while True:
                message = await receive()
                if message["type"] == "lifespan.startup" and "holds" in how:
                    while Path(os.environ["HUB_GATE"]).exists():
                        await asyncio.sleep(0.02)
                await send({"type": message["type"] + ".complete"})
                if message["type"] == "lifespan.shutdown":
                    print("stores closed", flush=True)
                    return
        if scope["path"] == "/hang":
            time.sleep(60)
        body = json.dumps({"ready": "loads" not in how, "reason": "agents-not-loaded"}).encode()
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": body})
    class Web:
        def find_spec(self, name, path=None, target=None):
            if name == "agents.web":
                import importlib.machinery
                return importlib.machinery.ModuleSpec(name, self)
        def create_module(self, spec): return None
        def exec_module(self, module): module.app = app
    sys.meta_path.insert(0, Web())
'''


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class Owner:
    """A person at a terminal of this computer, with a data folder of their own."""

    def __init__(self, folder: Path, monkeypatch) -> None:
        self.root, self.port = folder / "data", _free_port()
        for key in [key for key in os.environ if key.startswith(("NERVA_", "JARVIS_", "SYSTEMD_", "WATCHDOG_", "NOTIFY_"))]:
            monkeypatch.delenv(key)
        monkeypatch.setenv("JARVIS_HOME", str(self.root))
        monkeypatch.setenv("JARVIS_PORT", str(self.port))
        monkeypatch.setenv("JARVIS_TESTING", "1")
        monkeypatch.setenv("JARVIS_CONTAINER", "none")
        (folder / "shim").mkdir()
        (folder / "shim" / "sitecustomize.py").write_text(_STAND_IN, encoding="utf-8")
        monkeypatch.setenv("PYTHONPATH", str(folder / "shim"))
        self.monkeypatch = monkeypatch

    def types(self, *argv: str) -> tuple[int, str]:
        out = io.StringIO()
        err = io.StringIO() if "--json" in argv else out     # a program reads only what is printed
        code = nerva.main(list(argv), context=nerva.Context(environ=dict(os.environ), out=out, err=err))
        return code, out.getvalue()

    def asks(self, *argv: str, profile: str = "default") -> tuple[int, dict]:
        code, said = self.types("-p", profile, "hub", *argv, "--json")
        return code, json.loads(said)

    def log(self) -> str:
        return (self.root / "logs" / hub_cmd.LOG_NAME).read_text(encoding="utf-8", errors="replace")

    def until(self, wanted: str, seconds: float = 30) -> hub_process.Hub:
        end = time.monotonic() + seconds
        while (found := hub_process.look(self.root)).state != wanted:
            assert time.monotonic() < end, f"{found.state}, not {wanted}: {found.detail}"
            time.sleep(0.05)
        return found

    def leaves(self) -> None:
        for run in hub_process.runs(self.root):
            if ledger.is_running(run):
                with suppress(OSError):
                    os.kill(run["pid"], 9)


@pytest.fixture
def owner(tmp_path, monkeypatch):
    one = Owner(tmp_path, monkeypatch)
    yield one
    one.leaves()


# ── the whole product, from start to stop ─────────────────────────────────────


def test_a_hub_is_started_checked_and_stopped_from_the_terminal_and_the_one_beside_it_goes_on(owner):
    """The hub of the profile `work` is the whole product; the default profile's stands beside it."""
    def work(*argv: str) -> tuple[int, dict | str]:
        code, said = owner.types("-p", "work", *argv)
        return code, json.loads(said) if "--json" in argv else said

    assert owner.asks("status")[0] == 3
    assert not owner.root.exists()                           # a look leaves nothing behind
    assert owner.types("profile", "create", "work")[0] == 0
    assert owner.asks("start")[0] == 0
    port = _free_port()
    code, found = work("hub", "start", "--port", str(port), "--json")
    root = Path(found["data_root"])
    try:
        assert (code, found["result"], found["hub"]["port"]) == (0, "ready", port), found
        assert root != owner.root and found["hub"]["pid"] != os.getpid() and install_identity.hub_lock_taken(root)
        assert work("status")[0] == 0                        # it is the hub every other command finds

        code, said = work("hub", "stop")
        assert code == 0 and "has stopped: stopped by `nerva`" in said
        assert not install_identity.hub_lock_taken(root)
        assert "Application shutdown complete" in (root / "logs" / hub_cmd.LOG_NAME).read_text(encoding="utf-8")
        code, now = work("hub", "status", "--json")
        assert (code, now["state"]) == (3, "not_running") and "stopped by `nerva`" in now["detail"]
        assert ledger.history(base=root / ledger.DIR_NAME)[0]["ended"]["kind"] == ledger.STOPPED
        assert owner.asks("status")[0] == 0                  # only the hub of that profile
        assert owner.asks("stop")[0] == 0
    finally:
        if ledger.is_running(ledger.history(base=root / ledger.DIR_NAME)[0]):
            os.kill(found["hub"]["pid"], 9)


# ── what a person is told ─────────────────────────────────────────────────────


def test_a_restart_keeps_the_port_and_a_request_to_stop_is_for_one_run_only(owner):
    port = _free_port()
    assert owner.asks("start", "--port", str(port))[0] == 0
    first = owner.until("ready")
    left_over = owner.root / ledger.DIR_NAME / f"{'b' * 32}.stop"
    ledger.ask_to_stop(left_over.parent, {"id": "b" * 32})
    code, again = owner.asks("start")
    assert (code, again["result"], again["hub"]["pid"]) == (0, "already_running", first.pid)

    code, found = owner.asks("restart")
    assert (code, found["result"], found["hub"]["port"]) == (0, "ready", port)
    assert found["hub"]["pid"] != first.pid and not left_over.exists()
    time.sleep(1.2)                                          # the request the first one followed is not for this one
    assert owner.asks("status")[0] == 0
    assert owner.asks("stop")[1]["result"] == "stopped"
    code, found = owner.asks("stop")
    assert (code, found["result"]) == (0, "not_running")     # nothing to stop is no failure
    assert owner.log().count("stores closed") == 2


def test_a_port_another_program_holds_has_a_name_and_nothing_is_stopped(owner):
    with socket.socket() as other:
        other.bind(("127.0.0.1", owner.port))
        other.listen()
        code, found = owner.asks("start")
        assert (code, found["result"], found["status"]) == (1, "port_in_use", 12)
        assert any("something is already listening" in line for line in found["output"])
        assert owner.asks("stop")[1]["result"] == "not_running"
        with socket.create_connection(("127.0.0.1", owner.port), timeout=5):
            pass                                             # the other program is still there


def test_a_profile_that_does_not_exist_is_not_made_by_a_start(owner):
    owner.monkeypatch.setattr(hub_cmd, "_spawn", lambda *_a: pytest.fail("a hub was started for it"))
    code, found = owner.asks("start", profile="wrok")
    assert (code, found["result"]) == (1, "no_such_profile") and "`nerva profile create wrok`" in found["reason"]
    assert not Path(found["data_root"]).exists()


def test_what_a_named_profile_is_told_to_type_is_about_that_profile(owner):
    """Typed as it is printed, `nerva hub stop` would end the hub of the default profile."""
    assert owner.types("profile", "create", "work")[0] == 0
    hub = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])  # nosec B603
    try:
        same = {"pid": hub.pid, "proc_start": ledger._process_start(hub.pid), "served_at": None}
        owner.root = Path(owner.asks("status", profile="work")[1]["data_root"])
        _record(owner, **same)
        assert "`nerva -p work hub stop`" in owner.types("-p", "work", "status")[1]
        _record(owner, **same, manager="systemd")
        for argv, told in (("status",), "status"), (("stop", "--force"), "stop"), (("restart",), "restart"):
            assert f"`nerva -p work service {told}`" in owner.types("-p", "work", "hub", *argv)[1]
        assert hub.poll() is None
    finally:
        hub.kill()
        hub.wait(10)


def test_an_open_address_without_a_token_is_refused_as_ever(owner):
    owner.monkeypatch.setenv("JARVIS_HOST", "0.0.0.0")
    code, found = owner.asks("start")
    assert (code, found["result"], found["status"]) == (1, "configuration_refused", 78)
    with pytest.raises(SystemExit):
        nerva.build_parser().parse_args(["hub", "start", "--host", "0.0.0.0"])


def test_a_hub_that_starts_or_loads_is_told_from_none_and_a_stop_waits_for_it(owner, tmp_path):
    gate = tmp_path / "gate"
    gate.touch()
    owner.monkeypatch.setenv("HUB_APP", "holds loads")
    owner.monkeypatch.setenv("HUB_GATE", str(gate))
    code, found = owner.asks("start", "--timeout", "2")
    assert (code, found["result"]) == (1, "starting")
    code, found = owner.asks("status")
    assert (code, found["state"]) == (1, "starting") and "started" in found["detail"]
    gate.unlink()
    owner.until("not_ready")
    code, found = owner.asks("status")
    assert (code, found["detail"]) == (1, "agents-not-loaded")
    assert owner.asks("stop")[1]["result"] == "stopped"

    owner.monkeypatch.setattr(hub_cmd, "UNHEARD_SECONDS", 0.2)
    gate.touch()
    assert owner.asks("start", "--timeout", "2")[1]["result"] == "starting"
    said = owner.types("status")[1]                          # nothing answers there, and that is not all it says
    assert "no hub answered" in said and "hub:         starting (pid" in said.replace(f" at http://127.0.0.1:{owner.port}", "")
    code, found = owner.asks("stop", "--timeout", "1")       # the application is in the middle of its start
    assert (code, found["result"]) == (1, "still_running") and "--force" in found["reason"]
    gate.unlink()
    told = "stopped by `nerva`" if os.name == "nt" else "stopped by SIGTERM"
    assert owner.until("not_running").detail.endswith(told)  # it was told, and ends as soon as it can


def test_a_hub_that_hangs_is_named_and_only_force_ends_it(owner):
    owner.monkeypatch.setattr(hub_process, "ASK_SECONDS", 0.5)
    owner.monkeypatch.setattr(hub_cmd, "UNHEARD_SECONDS", 0.5)
    assert owner.asks("start")[0] == 0
    with socket.create_connection(("127.0.0.1", owner.port), timeout=5) as line:
        line.sendall(b"GET /hang HTTP/1.1\r\nHost: x\r\n\r\n")
        code, said = 0, ""
        for _ in range(40):
            code, said = owner.types("hub", "status")
            if code:
                break
            time.sleep(0.1)
        assert code == 1 and "running, but it does not answer" in said
        code, found = owner.asks("stop", "--timeout", "2")
        assert (code, found["result"]) == (1, "still_running") and "--force" in found["reason"]
        code, found = owner.asks("stop", "--timeout", "1", "--force")
        # the reason tells which of the two refusals it was (not certain of the pid, or still there)
        assert (code, found["result"]) == (0, "killed"), (found, owner.asks("status")[1])
    said = owner.asks("status")[1]["detail"]
    assert "killed" in said and "no reason left behind" not in said


# ── whom it never touches ─────────────────────────────────────────────────────


def _record(owner: Owner, **changes) -> dict:
    folder = owner.root / ledger.DIR_NAME
    folder.mkdir(parents=True, exist_ok=True)
    row = {"id": "a" * 32, "pid": os.getpid(), "boot_id": ledger._boot_id(), "proc_start": ledger._process_start(os.getpid()),
           "started_at": time.time() - 60, "served_at": time.time() - 50, "ready": True, "manager": "", "held_s": 0,
           "oom_kills": None, "stopping": None, "ended": None, "address": {"host": "127.0.0.1", "port": owner.port}, **changes}
    (folder / f"{row['id']}.json").write_text(json.dumps(row), encoding="utf-8")
    return row


def test_another_program_with_the_pid_of_a_dead_hub_is_no_hub_and_gets_no_signal(owner):
    bystander = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])  # nosec B603
    try:
        row = _record(owner, pid=bystander.pid, proc_start="1")
        assert owner.asks("status")[0] == 3
        code, found = owner.asks("stop", "--force", "--timeout", "1")
        assert (code, found["result"]) == (0, "not_running")
        # And when nothing tells whether it is the hub, it is asked, never signalled.
        for kill in (False, True):
            assert hub_process.signal_run(hub_process.Hub("ready", run={**row, "proc_start": ""}), kill=kill) is False
        assert bystander.poll() is None
    finally:
        bystander.kill()
        bystander.wait(10)


@pytest.mark.parametrize("manager,argv,said", [
    ("container", ("stop",), "docker compose stop"),
    ("systemd", ("stop", "--force"), "nerva service stop"),
    ("launchd", ("restart",), "nerva service restart"),
])
def test_a_hub_a_manager_starts_again_is_left_to_that_manager(owner, manager, argv, said):
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])  # nosec B603
    try:
        _record(owner, pid=child.pid, proc_start=ledger._process_start(child.pid), manager=manager, served_at=None)
        code, found = owner.asks(*argv)
        assert (code, found["result"]) == (1, "managed") and said in found["reason"]
        assert child.poll() is None and not list((owner.root / ledger.DIR_NAME).glob("*.stop"))
    finally:
        child.kill()
        child.wait(10)


def test_a_hub_that_was_started_again_meanwhile_is_not_reported_as_stopped(owner):
    """It restarted itself, or its manager started it, between the request and the next look."""
    hub = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])  # nosec B603
    same = {"pid": hub.pid, "proc_start": ledger._process_start(hub.pid), "served_at": None}
    asked = hub_process.ask_to_stop

    def ask(where, found):
        asked(where, found)
        _record(owner, **same, ended={"kind": "stopped", "detail": "stopped by `nerva`"})
        _record(owner, **{**same, "id": "c" * 32, "started_at": time.time()})

    try:
        _record(owner, **same)
        owner.monkeypatch.setattr(hub_process, "ask_to_stop", ask)
        code, found = owner.asks("stop", "--timeout", "2")
        assert (code, found["result"]) == (1, "started_again") and hub_process.look(owner.root).running
    finally:
        hub.kill()
        hub.wait(10)


@pytest.mark.parametrize("status, dead", [("zombie", True), ("running", False)])
def test_an_ended_process_nobody_has_read_yet_does_not_run_on_a_computer_without_proc(monkeypatch, status, dead):
    """macOS keeps a killed child until its parent reads how it ended; it must not count as a hub that still runs."""
    psutil = pytest.importorskip("psutil")
    monkeypatch.setattr(ledger.sys, "platform", "darwin")
    monkeypatch.setattr(psutil, "Process", lambda _pid: SimpleNamespace(status=lambda: status))
    assert ledger._zombie(4242) is dead
