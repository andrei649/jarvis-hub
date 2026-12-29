"""A ``docker`` program for tests without a daemon (POSIX): containers are folders and real processes.

It keeps what a container was started with, so a test reads the limits a real daemon would enforce, and runs
its commands for real with the bound folder as ``/workspace``. A container that lives on is the real program it
was started with, so it ends by itself, or by ``docker kill``, as one does.
"""
from __future__ import annotations

import contextlib
import json
import os
import signal
import sys
from pathlib import Path

PROGRAM = r'''#!{python} -I
import json, os, signal, subprocess, sys, time
from pathlib import Path
HOME = Path({home!r})
words = sys.argv[1:]
with (HOME / "calls.jsonl").open("a") as calls:
    calls.write(json.dumps(words) + "\n")

def options(words, takes):
    found, rest = {{}}, list(words)
    while rest and rest[0].startswith("-"):
        word = rest.pop(0)
        name, _, value = word.partition("=")
        if name in takes:
            found.setdefault(name, []).append(value or rest.pop(0))
        else:
            found[name] = [True]
    return found, rest

def held(name):
    try:
        return json.loads((HOME / (name + ".json")).read_text())
    except OSError:
        return None

def lives(box):
    try:
        return box is not None and Path(f"/proc/{{box['pid']}}/stat").read_text().rpartition(")")[2].split()[0] != "Z"
    except OSError:
        return False

def end(name):
    box = held(name)
    if box is None:
        return False
    found = lives(box)
    if found:
        os.killpg(box["pid"], signal.SIGKILL)
    for pid in (HOME / (name + ".pids")).read_text().split() if (HOME / (name + ".pids")).exists() else []:
        try:
            os.killpg(int(pid), signal.SIGKILL)
        except OSError:
            pass
    (HOME / (name + ".json")).unlink(missing_ok=True)
    return found

if words[:1] in (["version"], ["info"], ["--version"]):
    print("[]" if words[:1] == ["info"] else "fake 1")
elif words[:1] == ["run"]:
    found, rest = options(words[1:], {{"--name", "--network", "--memory", "--memory-swap", "--cpus", "--pids-limit", "--mount", "--label",
                                      "--user", "--cap-drop", "--security-opt", "--ulimit", "--tmpfs", "-e", "-w", "-v", "--volume", "--pull"}})
    image, command = rest[0], rest[1:]
    folder = next((part.partition("=")[2] for mount in found.get("--mount", []) if "target=/workspace" in mount or "dst=/workspace" in mount
                   for part in mount.split(",") if part.startswith(("source=", "src="))), str(HOME))
    env = {{"PATH": os.environ.get("PATH", ""), "HOME": folder, "IN_FAKE_CONTAINER": found["--name"][0]}}
    if "-d" in found:
        box = subprocess.Popen(command, cwd=folder, env=env, start_new_session=True,
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        (HOME / (found["--name"][0] + ".json")).write_text(json.dumps({{"pid": box.pid, "folder": folder, "words": words, "env": env}}))
        print(found["--name"][0])
    else:
        os.chdir(folder)
        os.execvpe(command[0], command, env)       # the client goes when it is killed, and the program with it
elif words[:1] == ["exec"]:
    found, rest = options(words[1:], {{"-e", "-w", "-u"}})
    box = held(rest[0])
    if not lives(box):
        sys.stderr.write("Error response from daemon: No such container: " + rest[0] + "\n")
        sys.exit(1)
    inside = subprocess.Popen(rest[1:], cwd=box["folder"], env=box["env"], start_new_session=True, stdin=subprocess.DEVNULL)
    with (HOME / (rest[0] + ".pids")).open("a") as pids:
        pids.write(f"{{inside.pid}}\n")
    code = inside.wait()
    sys.exit(137 if code < 0 else code)
elif words[:1] == ["inspect"]:
    box = held(words[-1])
    if not lives(box):
        sys.stderr.write("Error: No such object: " + words[-1] + "\n")
        sys.exit(1)
    print("true false")
elif words[:1] == ["kill"] or words[:2] == ["rm", "-f"]:
    sys.exit(0 if end(words[-1]) else 1)
elif words[:1] == ["ps"]:
    pass
else:
    sys.exit(f"fake docker does not know {{words}}")
'''


class FakeDocker:
    def __init__(self, folder: Path) -> None:
        self.home, self.bin = folder / "docker-state", folder / "bin"
        self.home.mkdir(parents=True)
        self.bin.mkdir()
        program = self.bin / "docker"
        program.write_text(PROGRAM.format(python=sys.executable, home=str(self.home)), encoding="utf-8")
        program.chmod(0o755)

    @property
    def path(self) -> str:
        return f"{self.bin}{os.pathsep}{os.environ.get('PATH', '')}"

    def calls(self, verb: str) -> list[list[str]]:
        file = self.home / "calls.jsonl"
        lines = file.read_text(encoding="utf-8").splitlines() if file.exists() else []
        return [words for words in map(json.loads, lines) if words[:1] == [verb]]

    def containers(self) -> list[str]:
        """The names of those that are there."""
        return sorted(path.stem for path in self.home.glob("*.json"))

    def kill(self, name: str) -> None:
        """What the daemon does to a container that is killed from outside."""
        box = json.loads((self.home / f"{name}.json").read_text(encoding="utf-8"))
        os.killpg(box["pid"], signal.SIGKILL)

    def kill_commands(self, name: str) -> None:
        """The commands in a container go with it."""
        for pid in (self.home / f"{name}.pids").read_text(encoding="utf-8").split():
            with contextlib.suppress(OSError):
                os.killpg(int(pid), signal.SIGKILL)

    def end_all(self) -> None:
        for path in self.home.glob("*.json"):
            with contextlib.suppress(OSError):
                self.kill(path.stem)
            path.unlink(missing_ok=True)


def words_after(words: list[str], option: str) -> list[str]:
    """Each value that *option* has in a command line."""
    return [words[at + 1] for at, word in enumerate(words[:-1]) if word == option]
