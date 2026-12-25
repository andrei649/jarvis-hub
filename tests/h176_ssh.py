"""A real OpenSSH server on loopback for ``test_h176_*``, run as the current user.

Nothing outside this machine is contacted. It listens on 127.0.0.1 only, accepts one key made for
the test, and its files live in the test's own folder.
"""
from __future__ import annotations

import contextlib
import getpass
import os
import shutil
import signal
import socket
import subprocess
import time
from pathlib import Path


def server_program() -> str | None:
    return shutil.which("sshd", path=os.pathsep.join(
        [os.environ.get("PATH", ""), "/usr/sbin", "/usr/local/sbin", "/opt/homebrew/sbin"]))


def missing() -> str:
    """Why a real SSH server cannot run here; empty when it can."""
    if os.name == "nt":
        return "the loopback sshd of these tests is POSIX only"
    wanted = {"sshd": server_program(), "ssh": shutil.which("ssh"), "ssh-keygen": shutil.which("ssh-keygen")}
    gone = [name for name, path in wanted.items() if not path]
    return f"needs OpenSSH: {', '.join(gone)} is not installed" if gone else ""


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _signal(pid: int, number: int) -> None:
    with contextlib.suppress(ProcessLookupError):     # it ended between the listing and now
        os.kill(pid, number)


def end_programs_of(folder: Path) -> None:
    """End what was started from *folder*: a hub started over SSH outlives the session on purpose."""
    said = subprocess.run(["ps", "-A", "-ww", "-o", "pid=,args="], capture_output=True, text=True).stdout
    for line in said.splitlines():
        pid, _, args = line.strip().partition(" ")
        if f"{folder}/.venv/bin/python" in args and int(pid) != os.getpid():
            _signal(int(pid), signal.SIGKILL)


def make_key(path: Path) -> str:
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "synthetic", "-f", str(path)], check=True)
    return path.with_name(path.name + ".pub").read_text(encoding="ascii").strip()


class Sshd:
    """One server; ``stop`` also ends the sessions it holds, like a machine that goes away."""

    def __init__(self, folder: Path, **options: str) -> None:
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.folder, self.user, self.proc = folder, getpass.getuser(), None
        self.key = folder / "owner"
        (folder / "authorized").write_text(make_key(self.key) + "\n", encoding="ascii")
        self.host_key = make_key(folder / "host")
        self.port = free_port()
        self.options = {
            "Port": str(self.port), "ListenAddress": "127.0.0.1", "HostKey": str(folder / "host"),
            "AuthorizedKeysFile": str(folder / "authorized"), "PidFile": "none", "UsePAM": "no",
            "PasswordAuthentication": "no", "KbdInteractiveAuthentication": "no",
            "StrictModes": "no", "PermitRootLogin": "yes", "LogLevel": "VERBOSE", **options}

    def start(self) -> Sshd:
        config = self.folder / "config"
        config.write_text("".join(f"{k} {v}\n" for k, v in self.options.items()), encoding="utf-8")
        with (self.folder / "log").open("ab") as log:
            self.proc = subprocess.Popen(   # its own group, so its sessions can be ended with it
                [server_program(), "-D", "-e", "-f", str(config)], stdin=subprocess.DEVNULL,
                stdout=log, stderr=log, start_new_session=True)
        until = time.monotonic() + 10
        while time.monotonic() < until:
            with socket.socket() as probe:
                if probe.connect_ex(("127.0.0.1", self.port)) == 0:
                    return self
            assert self.proc.poll() is None, self.log()
            time.sleep(0.02)
        raise AssertionError("sshd did not listen: " + self.log())

    def log(self) -> str:
        return (self.folder / "log").read_text(encoding="utf-8", errors="replace")

    def drop_sessions(self) -> None:
        """End every open connection but keep listening."""
        for pid in self._sessions():
            _signal(pid, signal.SIGTERM)

    def _sessions(self) -> list[int]:
        said = subprocess.run(["ps", "-A", "-o", "pid=,ppid="], capture_output=True, text=True).stdout
        parent = {int(a): int(b) for a, b in (line.split() for line in said.splitlines())}
        return [pid for pid, up in parent.items() if up == self.proc.pid]

    def freeze(self, on: bool = True) -> None:
        """The machine stops answering without closing anything, as after sleep."""
        for pid in [*self._sessions(), *self._grandchildren()]:
            _signal(pid, signal.SIGSTOP if on else signal.SIGCONT)

    def _grandchildren(self) -> list[int]:
        said = subprocess.run(["ps", "-A", "-o", "pid=,ppid="], capture_output=True, text=True).stdout
        sessions = set(self._sessions())
        return [int(a) for a, b in (line.split() for line in said.splitlines()) if int(b) in sessions]

    def gateway(self, hub_port: int, **more) -> dict:
        """The SSH part of a gateway that leads to *hub_port* behind this server."""
        return {"host": "127.0.0.1", "port": self.port, "user": self.user, "hub_port": hub_port,
                "identity_file": str(self.key), "host_key": self.host_key, **more}

    def stop(self) -> None:
        if self.proc is None or self.proc.poll() is not None:
            return
        self.freeze(on=False)
        self.drop_sessions()
        self.proc.terminate()
        self.proc.wait(10)
