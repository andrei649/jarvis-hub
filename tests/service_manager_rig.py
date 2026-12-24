"""A real hub under a service manager, for the H082 and H089 acceptance tests.

``nerva service install --now`` writes the unit and asks the manager to load it; the hub it
starts is this checkout's own ``serve.py``. Two managers take the same calls:

* :class:`UnitRules` runs everywhere POSIX: it reads the installed unit file and obeys the
  lines these tests are about (ExecStart, Environment, Type=notify, Restart=on-failure,
  RestartPreventExitStatus, RestartSec), as systemd.service(5) describes them;
* :class:`LiveSystemd` is systemd itself: a private user manager in a cgroup and a mount
  namespace of its own, so nothing of the machine's own services is seen or touched. It
  needs root, so CI's unprivileged run skips it: ``sudo python -m pytest`` on the file.

Only the edges are fake: Telegram is a loopback server, and a ``sitecustomize`` in the
hub's environment points the Bot API host at it, shortens the queue's tick and the pauses of
a crash cycle, and can make the hub die at a chosen moment.
"""
from __future__ import annotations

import io
import json
import os
import shlex
import shutil
import signal
import socket
import subprocess  # nosec B404 - fixed argv, this interpreter and systemd
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

from agents.cli import service_install as si

REPO = Path(__file__).resolve().parents[1]
SYSTEMD = "/usr/lib/systemd/systemd"
CLEAN_SIGNALS = {signal.SIGHUP, signal.SIGINT, signal.SIGTERM, signal.SIGPIPE} if os.name == "posix" else set()

SHIM = '''
import os, signal, sys, threading, time
from pathlib import Path
rig = Path(os.environ["RIG_DIR"])
if sys.argv[:1] != ["-c"]:
    with open(rig / "starts", "a") as log:
        log.write(f"{os.getpid()}\\n")

class _BrokenRelease:
    """An update gone wrong: the application does not import."""
    def find_spec(self, name, path=None, target=None):
        if name == "agents.web" and (rig / "broken-release").exists():
            raise RuntimeError("quotes a private value: hunter2")

sys.meta_path.insert(0, _BrokenRelease())
if sys.argv[:1] != ["-c"]:
    sys.path.insert(0, os.getcwd())   # the unit's WorkingDirectory: this checkout
    from agents.core import lifecycle_ledger
    lifecycle_ledger.CYCLE_WAITS_S = tuple(wait / 300 for wait in lifecycle_ledger.CYCLE_WAITS_S)
    del sys.path[0]

def _edges():
    import httpx
    real = httpx.AsyncHTTPTransport.handle_async_request   # below the client's own host guard
    async def handle(self, request):
        if request.url.host == "api.telegram.org":
            request.url = request.url.copy_with(scheme="http", host="127.0.0.1",
                                                port=int(os.environ["RIG_TELEGRAM_PORT"]))
        return await real(self, request)
    httpx.AsyncHTTPTransport.handle_async_request = handle
    done = set()
    while len(done) < 2:
        time.sleep(0.02)
        coordinator = sys.modules.get("agents.core.autonomy_coordinator") or sys.modules.get("core.autonomy_coordinator")
        if coordinator is not None and hasattr(coordinator, "AutonomyCoordinator") and "tick" not in done:
            coordinator.autonomy_tick_seconds = lambda orch: 0.3
            done.add("tick")
        ledger = sys.modules.get("agents.core.channels.delivery_ledger")
        if ledger is not None and hasattr(ledger, "set_store") and "die" not in done:
            attempting = ledger.Delivery.attempting_checked
            def die(self):
                try:
                    (rig / "die-while-delivering").unlink()
                except FileNotFoundError:
                    return attempting(self)
                os.kill(os.getpid(), signal.SIGKILL)
            ledger.Delivery.attempting_checked = die
            done.add("die")

if os.environ.get("RIG_TELEGRAM_PORT"):
    threading.Thread(target=_edges, daemon=True).start()
'''


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_for(ready, *, what: str, seconds: float = 90.0, log=lambda: ""):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        found = ready()
        if found:
            return found
        time.sleep(0.05)
    raise AssertionError(f"not within {seconds:g}s: {what}\n{log()[-3000:]}")


class FakeTelegram:
    """The Bot API's queue: an update is offered until the hub's offset passes it."""

    def __init__(self) -> None:
        self.updates: list[dict] = []
        self.sent: list[str] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def _answer(self):
                length = int(self.headers.get("content-length") or 0)
                raw = self.rfile.read(length)
                path, _, query = self.path.partition("?")
                method, result = path.rsplit("/", 1)[-1], True
                if method == "getMe":
                    result = {"id": 4242, "is_bot": True, "first_name": "Hub", "username": "rig_bot"}
                elif method == "getUpdates":
                    offset = next((int(p[7:]) for p in query.split("&") if p.startswith("offset=")), 0)
                    outer.updates = [u for u in outer.updates if u["update_id"] >= offset]
                    result = list(outer.updates)
                    if not result:
                        time.sleep(0.1)
                elif method == "sendMessage":
                    outer.sent.append(str(json.loads(raw).get("text")))
                    result = {"message_id": len(outer.sent), "date": int(time.time()),
                              "chat": {"id": 77, "type": "private"}}
                body = json.dumps({"ok": True, "result": result}).encode()
                self.send_response(200)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_GET = do_POST = _answer

            def log_message(self, *_args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def owner_says(self, text: str) -> None:
        number = 1000 + len(self.sent) + len(text)
        self.updates.append({"update_id": number, "message": {
            "message_id": number, "date": int(time.time()), "text": text,
            "chat": {"id": 77, "type": "private"},
            "from": {"id": 77, "is_bot": False, "first_name": "Owner"}}})

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class UnitRules:
    """The installed unit's own lines, obeyed the way systemd.service(5) states them."""

    name = "unit-rules"

    def __init__(self, env: dict, scratch: Path) -> None:
        self.env, self.scratch = env, scratch
        self.restarts, self.main_pid, self.state, self.status = 0, 0, "inactive", 0
        self._wanted, self._thread = False, None

    def _unit(self) -> dict[str, list[str]]:
        found: dict[str, list[str]] = {}
        path = Path(self.env["HOME"]) / ".config/systemd/user" / si.UNIT_NAME
        for line in path.read_text(encoding="utf-8").splitlines():
            key, eq, value = line.partition("=")
            if eq and not line.startswith("#"):
                found.setdefault(key, []).append(value.replace("%%", "%"))
        return found

    def _supervise(self, unit: dict[str, list[str]], up: threading.Event) -> None:
        kept = {int(code) for code in unit["RestartPreventExitStatus"][0].split()}
        assert unit["Type"] == ["notify"] and unit["Restart"] == ["on-failure"]
        env = dict(self.env)
        for assignment in unit.get("Environment", []):
            env.update([shlex.split(assignment)[0].split("=", 1)])
        while self._wanted:
            address = str(self.scratch / "notify")
            Path(address).unlink(missing_ok=True)
            with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as notify, \
                    open(self.scratch / "journal", "ab") as journal:
                notify.bind(address)
                notify.settimeout(0.05)
                self.state = "activating"
                child = subprocess.Popen(  # nosec B603 - the installed unit's own command line
                    [word.replace("$$", "$") for word in shlex.split(unit["ExecStart"][0])],
                    env={**env, "NOTIFY_SOCKET": address}, cwd=unit["WorkingDirectory"][0],
                    stdout=journal, stderr=journal, stdin=subprocess.DEVNULL)
                self.main_pid = child.pid
                while child.poll() is None:
                    try:
                        if b"READY=1" in notify.recv(4096):
                            self.state = "active"
                            up.set()
                    except TimeoutError:
                        pass
            code = child.returncode
            self.main_pid, self.status = 0, code
            clean = code == 0 or (code < 0 and -code in CLEAN_SIGNALS)
            if clean or code in kept or not self._wanted:
                self.state = "inactive" if clean else "failed"
                break
            self.state = "activating"
            time.sleep(min(0.2, float(unit["RestartSec"][0])))
            self.restarts += 1
        up.set()

    def run(self, argv: list[str]) -> tuple[int, str]:
        verb = argv[2]
        if verb in ("enable", "start"):
            up = threading.Event()
            self._wanted = True
            self._thread = threading.Thread(target=self._supervise, args=(self._unit(), up), daemon=True)
            self._thread.start()
            up.wait(120)
            return (0 if self.state == "active" else 1), self.state
        if verb in ("disable", "stop"):
            self._wanted = False
            if self.main_pid:
                os.kill(self.main_pid, signal.SIGTERM)
            if self._thread is not None:
                self._thread.join(60)
        return 0, ""

    def show(self) -> dict[str, str]:
        return {"ActiveState": self.state, "MainPID": str(self.main_pid),
                "NRestarts": str(self.restarts), "ExecMainStatus": str(self.status)}

    def journal(self) -> str:
        path = self.scratch / "journal"
        return path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""

    def close(self) -> None:
        self.run(["systemctl", "--user", "stop"])


class NoLiveSystemd(Exception):
    """No private systemd user manager can be started on this machine."""


# A manager takes over the cgroup it starts in, so it gets one of its own: made here, the
# root of a new cgroup namespace, and mounted over the machine's tree. Nothing starts
# unless this shell is the only process it can then see.
_OWN_CGROUP = r'''
set -e
top=/sys/fs/cgroup; name=nerva-rig-$$
[ -e $top/cgroup.controllers ] && trees=$top || trees=$(for d in $top/*/; do [ -L "${d%/}" ] || echo "${d%/}"; done)
for tree in $trees; do
  mkdir $tree/$name
  for knob in cpuset.cpus cpuset.mems; do   # version 1 starts a cpuset empty
    [ ! -e $tree/$name/$knob ] || cat $tree/$knob > $tree/$name/$knob
  done
  echo $$ > $tree/$name/cgroup.procs
done
exec unshare --cgroup --mount --propagation private env "TREES=$trees" "OWN=$name" bash -c "$1" rig "$2"
'''
_IN_NAMESPACE = r'''
set -e
for tree in $TREES; do mount --bind $tree/$OWN $tree; done
for tree in $TREES; do
  for pid in $(cat $tree/cgroup.procs); do
    case $pid in $$|0) ;; *) [ ! -e /proc/$pid ] || [ "$(ps -o ppid= -p $pid | tr -d ' ')" = $$ ] || exit 9 ;; esac
  done
done
! grep -qv ':/$' /proc/self/cgroup
mount -t tmpfs tmpfs /run
mkdir -p /run/systemd/system /run/user/0; chmod 700 /run/user/0
{systemd} --user --log-target=console </dev/null >"$1/manager.log" 2>&1 &
echo $!
while read -r line; do
  set +e; out=$(eval "$line" 2>&1); code=$?
  printf '%s\0%s\0' "$code" "$out"
done
systemctl --user exit >/dev/null 2>&1
wait
'''


class LiveSystemd:
    name = "systemd"

    def __init__(self, env: dict, scratch: Path) -> None:
        if not (os.path.exists(SYSTEMD) and shutil.which("unshare") and shutil.which("systemctl")):
            raise NoLiveSystemd("systemd or unshare is not installed")
        if os.geteuid() != 0:
            raise NoLiveSystemd("only root can give it a cgroup of its own")
        self.scratch = scratch
        # There is no journal in here: the hub's output goes to a file. Nothing else is added.
        dropin = Path(env["HOME"]) / ".config/systemd/user" / f"{si.UNIT_NAME}.d"
        dropin.mkdir(parents=True)
        (dropin / "log.conf").write_text(
            f"[Service]\nStandardOutput=append:{scratch}/journal\nStandardError=append:{scratch}/journal\n")
        # A user manager hands its own environment on to its services, as a login's does.
        with open(scratch / "namespace.log", "wb") as log:
            self.shell = subprocess.Popen(  # nosec B603 B607 - fixed argv
                ["bash", "-c", _OWN_CGROUP, "rig", _IN_NAMESPACE.replace("{systemd}", SYSTEMD), str(scratch)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log,
                env={**env, "XDG_RUNTIME_DIR": "/run/user/0"})
        if not self.shell.stdout.readline().strip():
            self.shell.wait(10)
            self._remove_cgroup()
            raise NoLiveSystemd("no isolated cgroup: " + (scratch / "namespace.log").read_text()[-300:])
        deadline = time.monotonic() + 15
        while self.run(["systemctl", "--user", "is-system-running"])[1] not in ("running", "degraded"):
            if time.monotonic() > deadline:
                log = (scratch / "manager.log").read_text(errors="replace")[-300:]
                self.close()
                raise NoLiveSystemd(f"the user manager did not start: {log}")
            time.sleep(0.1)

    def _until_nul(self) -> str:
        data = b""
        while (byte := self.shell.stdout.read(1)) != b"\0":
            if not byte:
                raise AssertionError("the namespace shell is gone")
            data += byte
        return data.decode("utf-8", "replace")

    def run(self, argv: list[str]) -> tuple[int, str]:
        self.shell.stdin.write((shlex.join(argv) + "\n").encode())
        self.shell.stdin.flush()
        code = int(self._until_nul())
        return code, self._until_nul().strip()

    def show(self) -> dict[str, str]:
        _, out = self.run(["systemctl", "--user", "show", si.UNIT_NAME, "-p",
                           "ActiveState,MainPID,NRestarts,ExecMainStatus,Result"])
        return dict(line.split("=", 1) for line in out.splitlines() if "=" in line)

    def journal(self) -> str:
        path = self.scratch / "journal"
        return path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""

    def close(self) -> None:
        try:
            self.run(["systemctl", "--user", "stop", si.UNIT_NAME])
            self.shell.stdin.close()
            self.shell.wait(30)
        except (OSError, AssertionError, subprocess.TimeoutExpired):
            self.shell.kill()
            self.shell.wait(10)
        self._remove_cgroup()

    def _remove_cgroup(self) -> None:
        """Only the directories this rig made, once the last of its processes has left them."""
        deadline = time.monotonic() + 10
        top = Path("/sys/fs/cgroup")
        own = [d / f"nerva-rig-{self.shell.pid}" for d in (top, *top.iterdir())]
        for tree in filter(Path.is_dir, own):
            for folder in sorted((p for p in (tree, *tree.rglob("*")) if p.is_dir()), reverse=True):
                while True:
                    try:
                        folder.rmdir()
                        break
                    except OSError:
                        if time.monotonic() > deadline:
                            raise
                        time.sleep(0.05)


class Rig:
    """The installed service, its manager and its Telegram."""

    def __init__(self, scratch: Path, manager_type, monkeypatch) -> None:
        self.dir, self.root = scratch, scratch / "data"
        for name in ("home", "shim"):
            (scratch / name).mkdir()
        (scratch / "shim" / "sitecustomize.py").write_text(SHIM, encoding="utf-8")
        self.telegram, self.port = FakeTelegram(), free_port()
        self.env = {
            "PATH": os.environ.get("PATH", os.defpath), "HOME": str(scratch / "home"), "LANG": "C.UTF-8",
            "TMPDIR": str(scratch), "PYTHONPATH": str(scratch / "shim"), "PYTHONUTF8": "1",
            "PYTHONPYCACHEPREFIX": os.environ.get("PYTHONPYCACHEPREFIX", str(scratch / "pyc")),
            "JARVIS_HOME": str(self.root), "JARVIS_PORT": str(self.port), "JARVIS_TESTING": "1",
            "JARVIS_SHUTDOWN_TIMEOUT": "2", "TELEGRAM_BOT_TOKEN": "4242:rig",
            "TELEGRAM_ALLOWED_USER_IDS": "77", "RIG_DIR": str(scratch),
            "RIG_TELEGRAM_PORT": str(self.telegram.port),
        }
        monkeypatch.setenv("HOME", self.env["HOME"])
        monkeypatch.setenv("JARVIS_HOME", str(self.root))
        monkeypatch.setattr("agents.core.service_status.systemctl_path", lambda **_: "/usr/bin/systemctl")
        try:
            self.manager = manager_type(self.env, scratch)
        except NoLiveSystemd:
            self.telegram.close()
            raise

    def nerva_service(self, *argv: str) -> tuple[int, str]:
        """``nerva service …`` as the owner types it, its manager commands run by the rig's."""
        from agents.cli.nerva import build_parser

        out = io.StringIO()
        ctx = SimpleNamespace(environ=self.env, out=out, err=out, say=lambda text="": out.write(text + "\n"))
        ns = build_parser().parse_args(["service", *argv])
        return si.run(ns, ctx, platform="linux", root=REPO, runner=self.manager.run), out.getvalue()

    def starts(self) -> int:
        path = self.dir / "starts"
        return len(path.read_text().split()) if path.exists() else 0

    def ask(self, path: str, body: dict | None = None):
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}", headers={"content-type": "application/json"},
            data=None if body is None else json.dumps(body).encode())
        try:
            with urllib.request.urlopen(request, timeout=20) as reply:  # nosec B310 - loopback
                return json.loads(reply.read())
        except urllib.error.HTTPError as exc:
            raise AssertionError(f"{path}: {exc.code} {exc.read()[:400]!r}") from None

    def ready(self) -> bool:
        try:
            return bool(self.ask("/readyz").get("ready"))
        except (OSError, AssertionError, ValueError):
            return False

    def wait(self, ready, what: str, seconds: float = 90.0):
        return wait_for(ready, what=what, seconds=seconds, log=self.manager.journal)

    def close(self) -> None:
        self.manager.close()
        self.telegram.close()

