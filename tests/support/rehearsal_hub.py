"""A real hub for a rehearsal: started, stopped, killed and started again on a throwaway profile.

SW-01 to SW-06 need the hub a person runs, not an app inside the test. Nothing of the product is
replaced: ``scripts/start_profile.py`` starts ``serve.py`` in a clone of this checkout, on a named
profile and a home folder of its own. Around it:

* the clone (``git clone --shared``) can get commits without touching this checkout. It starts
  with the files as they are here now, so a change that is not committed yet is rehearsed too;
* the model is ``tests/support/fake_openai_server.py`` on loopback, named in the profile's ``.env``;
* the interpreter is a virtual environment that sees this one's packages and starts with an audit
  hook. ``serve.py``, and the Python programs it starts with that interpreter, write each
  connection, datagram and name lookup that would leave the machine to one file, and are refused
  it. Not seen: a program that is not Python (git, a browser), a library with sockets of its own,
  Python started with ``-S``, and on Windows an asyncio connection to an address given in numbers
  (it does not go through ``socket``).

::

    with rehearsal(tmp_path) as hub:
        hub.start()
        hub.json("GET", "/api/status/runtime")
        hub.stop()                  # or hub.kill(), as a crash
        assert hub.outgoing() == []

``hub.beside("other")`` is a second profile of the same installation, with a hub of its own.
"""

from __future__ import annotations

import copy
import http.client
import json
import os
import secrets
import shutil
import signal
import site
import socket
import subprocess  # nosec B404 - fixed argv: git and this interpreter
import sys
import time
import venv
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any

from agents.core import local_profiles
from agents.core.install_identity import HUB_LOCK_FILE
from agents.core.local_profiles import SYSTEM_ENV
from tests.support.fake_openai_server import FakeOpenAIServer

REPO = Path(__file__).resolve().parents[2]
START_SECONDS = 90.0
STOP_SECONDS = 40.0

#: Runs before the first line of every program of the rehearsal's interpreter.
_WATCH = '''
import _socket, ipaddress, json, os, signal, sys

LOG = {log!r}
LOOKUPS = {{"socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyaddr", "socket.getnameinfo"}}
SENDS = {{"socket.connect", "socket.sendto", "socket.sendmsg"}}


def here(host):
    if host is None or host.lower() in ("", "localhost"):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    address = getattr(address, "ipv4_mapped", None) or address
    return address.is_loopback or address.is_unspecified


def number(host):
    try:
        return bool(ipaddress.ip_address(host))
    except ValueError:
        return False


def write(**row):
    log = os.open(LOG, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.write(log, (json.dumps({{**row, "pid": os.getpid()}}, default=str) + "\\n").encode())
    finally:
        os.close(log)


def watch(event, args):
    if event in SENDS:
        if args[0].family not in (_socket.AF_INET, _socket.AF_INET6) or not isinstance(args[1], tuple):
            return
        host, port = args[1][:2]
    elif event == "socket.getnameinfo":   # it does not say whether a name or only the number was wanted
        host, port = args[0][:2]
    elif event in LOOKUPS:
        host, port = args[0], args[1] if event == "socket.getaddrinfo" else None
    else:
        return
    host = bytes(host).decode("ascii", "replace") if isinstance(host, (bytes, bytearray)) else host
    if here(host) or (event == "socket.getaddrinfo" and number(host)):   # a number is not looked up
        return
    write(event=event, host=host, port=port)
    if event in LOOKUPS:
        raise _socket.gaierror(_socket.EAI_NONAME, "the rehearsal answers no name lookup")
    raise ConnectionRefusedError("the rehearsal refuses connections that leave this machine")


sys.addaudithook(watch)
write(event="watched", program=[os.path.basename(word) for word in sys.orig_argv])
if os.name == "nt":   # Ctrl+Break, which can be sent to one hub, ends it as Ctrl+C in its console does
    signal.signal(signal.SIGBREAK, signal.default_int_handler)
'''


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class RehearsalHub:
    """One installation (clone, home, profile). Its hub may be started any number of times."""

    def __init__(self, folder: Path, *, profile: str, model_url: str, seconds: float) -> None:
        self._end = time.monotonic() + seconds
        self.folder = folder.resolve()
        self.checkout = self.folder / "checkout"
        self.profile = profile
        self.port = 0
        self.log = self.folder / "hub.log"
        self._seen = self.folder / "seen.jsonl"
        self._token = secrets.token_urlsafe(16)
        self._process: subprocess.Popen | None = None
        self._home = self.folder / "home"
        self._home.mkdir(parents=True)
        self._clone()
        self.python = self._interpreter()
        self._model_url = model_url
        self.data = self._make_profile()
        #: Every profile of this installation that this rehearsal made, this one first.
        self.profiles = [self]

    # ── the installation ──
    def _make_profile(self) -> Path:
        made = local_profiles.create({"JARVIS_HOME": str(self.folder / "data")}, self.profile)
        data = Path(made["data_root"])
        (data / ".env").write_text(
            f"JARVIS_ADMIN_TOKEN={self._token}\n"
            f"JARVIS_LM_STUDIO_URL={self._model_url}\nJARVIS_OLLAMA_URL={self._model_url}\n", encoding="utf-8")
        return data

    def beside(self, profile: str) -> RehearsalHub:
        """Another profile of this installation, not started yet: data, port, log and hub of its own."""
        other = copy.copy(self)
        other.profile, other.port, other._process = profile, 0, None
        other.log = self.folder / f"hub-{profile}.log"
        other.data = other._make_profile()
        self.profiles.append(other)
        return other

    def _environment(self) -> dict[str, str]:
        """This machine's own variables with another home folder, and the profile selected. None of
        the test process's settings or keys."""
        home = str(self._home)
        return {**{key: value for key, value in os.environ.items() if key.upper() in SYSTEM_ENV},
                "HOME": home, "USERPROFILE": home, "APPDATA": home, "LOCALAPPDATA": home, "PYTHONUTF8": "1",
                "JARVIS_HOME": str(self.folder / "data"), "JARVIS_PROFILE": self.profile}

    def _left(self, most: float) -> float:
        """Every wait ends before the test's own limit does: that one ends the test process at
        once, and the hub would stay."""
        return max(1.0, min(most, self._end - time.monotonic()))

    def git(self, *args: str, cwd: Path | None = None) -> str:
        # The owner's own git settings (signing, hooks, another owner's folder) stay out.
        config = self.folder / "gitconfig"
        config.write_text("[user]\n name = rehearsal\n email = rehearsal@example.invalid\n"
                          "[safe]\n directory = *\n[core]\n autocrlf = false\n", encoding="utf-8")
        env = {**self._environment(), "GIT_CONFIG_GLOBAL": str(config), "GIT_CONFIG_NOSYSTEM": "1",
               "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0"}
        done = subprocess.run(["git", *args], cwd=cwd or self.checkout, env=env, capture_output=True,  # nosec B603 B607
                              text=True, encoding="utf-8", errors="replace", timeout=self._left(120), check=False)
        assert done.returncode == 0, f"git {args[0]}: {done.stderr}"
        return done.stdout.strip()

    def _clone(self) -> None:
        self.git("clone", "-q", "--shared", str(REPO), str(self.checkout), cwd=self.folder)
        changed = self.git("diff", "--name-only", "--no-renames", "-z", "HEAD", cwd=REPO)
        new = self.git("ls-files", "-z", "--others", "--exclude-standard", "--", "agents", "scripts", "skills", cwd=REPO)
        names = [name for name in f"{changed}\0{new}".split("\0") if name]
        for name in names:
            source, target = REPO / name, self.checkout / name
            if source.is_file():
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(source, target)
            else:
                target.unlink(missing_ok=True)
        if names:
            self.git("add", "-A")
            self.commit("what is not committed yet")

    def commit(self, message: str) -> str:
        """A commit in the clone, also when nothing changed: the first 12 digits of its number."""
        self.git("commit", "-q", "--no-verify", "--allow-empty", "-m", message)
        return self.git("rev-parse", "HEAD")[:12]

    def _interpreter(self) -> Path:
        place = self.folder / "python"
        venv.EnvBuilder(symlinks=os.name != "nt", with_pip=False).create(place)
        python = place / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        packages = place / "Lib/site-packages" if os.name == "nt" else next(place.glob("lib/python3*/site-packages"))
        (packages / "rehearsal_watch.py").write_text(_WATCH.format(log=str(self._seen)), encoding="utf-8")
        (packages / "rehearsal.pth").write_text("import rehearsal_watch\n" + "".join(
            f"import site; site.addsitedir({folder!r})\n" for folder in site.getsitepackages()), encoding="utf-8")
        return python

    def outgoing(self) -> list[dict]:
        """What left, or tried to leave, this machine: event, host, port and process of each."""
        return [row for row in self._rows() if row["event"] != "watched"]

    def _rows(self) -> list[dict]:
        if not self._seen.exists():
            return []
        return [json.loads(line) for line in self._seen.read_text(encoding="utf-8").splitlines()]

    def run(self, *args: str, seconds: float = START_SECONDS) -> subprocess.CompletedProcess:
        """A Python program in the clone with the rehearsal's profile selected, until it ends."""
        return subprocess.run([str(self.python), *args], cwd=self.checkout, env=self._environment(),  # nosec B603
                              capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=self._left(seconds), check=False)

    # ── the hub ──
    def _command(self, port: int) -> list[str]:
        return [str(self.checkout / "scripts" / "start_profile.py"), str(self.data), "--port", str(port)]

    @property
    def running(self) -> bool:
        return self._process is not None and self._process.poll() is None

    def start(self, *, port: int = 0) -> None:
        """Start the hub, on a free port or on *port*, and wait until it says that it is ready."""
        assert self._process is None, "this hub already runs"
        self.port = port or free_port()
        apart: dict[str, Any] = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt"
                                 else {"start_new_session": True})
        with self.log.open("ab") as log:
            self._process = subprocess.Popen([str(self.python), *self._command(self.port)],  # nosec B603
                                             cwd=self.folder, env=self._environment(), stdin=subprocess.DEVNULL,
                                             stdout=log, stderr=subprocess.STDOUT, **apart)
        seconds = self._left(START_SECONDS)
        deadline = time.monotonic() + seconds
        while not self._ready():
            ended = self._process.poll()
            assert ended is None, f"the hub ended with {ended} while it was starting\n{self.last_lines()}"
            assert time.monotonic() < deadline, f"not ready within {seconds:.0f} s\n{self.last_lines()}"
            time.sleep(0.1)
        serving = int((self.data / HUB_LOCK_FILE).read_text(encoding="ascii"))
        assert any(row["pid"] == serving and "serve.py" in row.get("program", ()) for row in self._rows()), (
            "the hub runs without the audit hook: what it sends out would not be seen")

    def start_beside(self) -> subprocess.CompletedProcess:
        """A second hub on the same data, on a port of its own, that has to end by itself."""
        return self.run(*self._command(free_port()))

    def _ready(self) -> bool:
        try:
            return self.request("GET", "/readyz")[0] == 200
        except (OSError, http.client.HTTPException):
            return False

    def request(self, method: str, path: str, body: Any = None, *, seconds: float = 30.0) -> tuple[int, bytes]:
        """One request to the hub, as its owner."""
        headers = {"Content-Type": "application/json", "X-Admin-Token": self._token}
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=seconds)
        try:
            connection.request(method, path, None if body is None else json.dumps(body), headers)
            answer = connection.getresponse()
            return answer.status, answer.read()
        finally:
            connection.close()

    def json(self, method: str, path: str, body: Any = None) -> Any:
        status, answer = self.request(method, path, body)
        assert status == 200, (method, path, status, answer[:2000], self.last_lines())
        return json.loads(answer)

    def stop(self) -> int:
        """Ask the hub to stop, as a service manager does, and return its exit status. (On POSIX the
        server ends itself with the same signal once it has shut down: ``-SIGTERM``.)"""
        assert self._process is not None and self._process.poll() is None, f"no hub runs\n{self.last_lines()}"
        self._process.send_signal(signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGTERM)
        try:
            return self._process.wait(self._left(STOP_SECONDS))
        except subprocess.TimeoutExpired:
            raise AssertionError(f"the hub did not stop in time\n{self.last_lines()}") from None
        finally:
            self.kill()

    def kill(self) -> None:
        """End the hub at once, with what it started: nothing of it gets to finish."""
        process, self._process = self._process, None
        if process is None:
            return
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True, check=False)  # nosec B603 B607
        else:
            with suppress(ProcessLookupError, PermissionError):   # nothing of it is left
                os.killpg(process.pid, signal.SIGKILL)
        process.wait(30)

    def last_lines(self, count: int = 40) -> str:
        return "\n".join(self.log.read_text(encoding="utf-8", errors="replace").splitlines()[-count:])


@contextmanager
def rehearsal(folder: Path, *, profile: str = "studio", model: FakeOpenAIServer | None = None,
              seconds: float = 200.0) -> Iterator[RehearsalHub]:
    """An installation under *folder*, not started yet, that is ended and taken away afterwards.
    *model* is a fake model server the caller runs; without it the rehearsal runs its own. All of it
    has *seconds*: stay under the test's own limit, so that a slow hub fails the test and is ended."""
    if model is None:
        with FakeOpenAIServer() as own, rehearsal(folder, profile=profile, model=own, seconds=seconds) as hub:
            yield hub
        return
    hub = RehearsalHub(folder / "rehearsal", profile=profile, model_url=model.url, seconds=seconds)
    try:
        yield hub
    finally:
        for started in hub.profiles:
            started.kill()
        shutil.rmtree(hub.checkout, ignore_errors=True)   # pytest keeps the folders of three runs
