"""Drive `nerva profile` on a synthetic installation: as separate processes, or in this one."""

from __future__ import annotations

import contextlib
import functools
import hashlib
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest

from agents.cli import nerva

REPO = Path(__file__).resolve().parents[2]
_LEFT_OUT = ("JARVIS_PROFILE", "NERVA_PROFILE", "JARVIS_ENV", "JARVIS_BACKUP_KEY", "JARVIS_SECRET_KEY",
             "JARVIS_FORGET_ARCHIVE_DIR", "JARVIS_AUDIT_KEY", "NERVA_HUB_URL", "JARVIS_MEMORY_DIR")

_PLANT = """
import sys
from agents.cli import nerva
from agents.core.paths import data_root
from agents.core.secrets import SecretStore
name = sys.argv[1]
root = data_root()
assert nerva.main(["config", "set", "llm.tool_loop_max_iterations", sys.argv[2]]) == 0
SecretStore(root / "security" / "secrets.enc").set("SYNTHETIC", name + "-vault-canary")
(root / ".env").write_text("SYNTHETIC=" + name + "-env-canary\\n", encoding="utf-8")
(root / "sessions").mkdir()
(root / "sessions" / "same-title.json").write_text(name + "-chat-canary", encoding="utf-8")
"""


class Install:
    """One synthetic installation under *tmp_path*. ``cli`` is the command as a process of its
    own; ``run`` is the same entry point in this one, on the environment :func:`enter` set."""

    def __init__(self, tmp_path: Path, planted: Path | None = None) -> None:
        self.tmp = tmp_path
        self.planted = planted
        self.home = tmp_path / "home"
        self.default = tmp_path / "install"
        self.profiles = tmp_path / "install-profiles"
        self.home.mkdir(exist_ok=True)

    def own_env(self) -> dict[str, str]:
        return {"HOME": str(self.home), "USERPROFILE": str(self.home), "JARVIS_USER_HOME": str(self.home),
                "JARVIS_KEY_DIR": str(self.home / "keys"), "JARVIS_HOME": str(self.default),
                "JARVIS_TESTING": "1", "PYTHONUTF8": "1"}

    def env(self, **extra: str) -> dict[str, str]:
        return {**{key: value for key, value in os.environ.items() if key not in _LEFT_OUT},
                **self.own_env(), **extra}

    def enter(self, monkeypatch) -> Install:
        for key in _LEFT_OUT:
            monkeypatch.delenv(key, raising=False)
        for key, value in self.own_env().items():
            monkeypatch.setenv(key, value)
        return self

    def cli(self, *args: str, **extra: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-m", "agents.cli.nerva", *args], cwd=REPO,
                              env=self.env(**extra), text=True, encoding="utf-8", input="",
                              capture_output=True, timeout=140)

    def cli_ok(self, *args: str) -> str:
        return _ok(self.cli(*args), args)

    def run(self, *args: str, typed: str | None = None, **extra: str) -> subprocess.CompletedProcess:
        """`nerva *args*`; *typed* is what a person answers at a terminal (None: there is none)."""
        out, err = io.StringIO(), io.StringIO()
        ctx = nerva.Context(environ=self.env(**extra), out=out, err=err,
                            inp=io.StringIO("demo\n") if typed is None else _Terminal(typed))
        with (contextlib.redirect_stderr(err),         # argparse writes there
              mock.patch.object(nerva, "build_parser", _parser)):
            code = nerva.main(list(args), context=ctx)
        return subprocess.CompletedProcess(args, code, out.getvalue(), err.getvalue())

    def ok(self, *args: str, **extra: str) -> str:
        return _ok(self.run(*args, **extra), args)

    def json(self, *args: str, **extra: str):
        return json.loads(self.ok(*args, "--json", **extra))

    def root(self, name: str) -> Path:
        return self.profiles / name

    def make(self, name: str) -> None:
        """A profile with a setting, an encrypted key, a .env and a chat of its own, copied from
        the one :func:`plant` made through the product. An existing empty one is filled."""
        shutil.copytree(self.planted / name, self.root(name), dirs_exist_ok=True)
        self.root(name).chmod(0o700)

    def saved(self, name: str) -> tuple[int, str]:
        """The setting and the stored key as they are on disk in this profile."""
        from agents.core.secrets import SecretStore

        with contextlib.closing(sqlite3.connect(self.root(name) / "settings.db")) as conn:
            row = conn.execute("SELECT value FROM settings WHERE category='llm' "
                               "AND key='tool_loop_max_iterations'").fetchone()
        return json.loads(row[0]), SecretStore(self.root(name) / "security" / "secrets.enc").get("SYNTHETIC")

    def steps(self, name: str) -> str:
        """The setting as a new `nerva -p NAME` process reads it."""
        return self.cli_ok("-p", name, "config", "get", "llm.tool_loop_max_iterations").strip()

    def names(self) -> list[str]:
        return [row["name"] for row in self.json("profile", "list")["profiles"]]


_build_parser = nerva.build_parser


@functools.lru_cache(maxsize=1)
def _parser():
    """The command's own parser. It keeps nothing between commands, and building it is most
    of what a small command costs."""
    return _build_parser()


class _Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


def _ok(done: subprocess.CompletedProcess, args: tuple) -> str:
    assert done.returncode == 0, (args, done.stdout, done.stderr)
    return done.stdout


#: What :func:`plant` leaves in a profile: its setting and its stored key.
SAVED = {"demo": (12, "demo-vault-canary"), "house": (14, "house-vault-canary")}


def plant(folder: Path) -> Path:
    """Profiles demo and house, each filled by the CLI and the key store in a process that
    selected it. Every test works on copies of them."""
    install = Install(folder)
    for name, (steps, _key) in SAVED.items():
        install.root(name).mkdir(parents=True)
        done = subprocess.run([sys.executable, "-c", _PLANT, name, str(steps)], cwd=REPO, text=True,
                              env=install.env(JARVIS_PROFILE=name), capture_output=True, timeout=140)
        assert done.returncode == 0, done.stderr
    return install.profiles


@pytest.fixture(scope="module")
def planted(tmp_path_factory) -> Path:
    """Made once in a run, for both modules that use it."""
    folder = tmp_path_factory.getbasetemp() / "planted-profiles"
    if not (folder / "done").exists():
        folder.mkdir()
        plant(folder)
        (folder / "done").touch()
    return Install(folder).profiles


@pytest.fixture
def install(tmp_path, monkeypatch, planted) -> Install:
    return Install(tmp_path, planted).enter(monkeypatch)


def canaries(name: str) -> list[str]:
    return [f"{name}-{kind}-canary" for kind in ("vault", "env", "chat")]


def fingerprint(root: Path, *, leave_out: tuple[str, ...] = ()) -> dict[str, str]:
    """Every file under *root* and the hash of what it holds (links by their target). SQLite's
    own -wal/-shm files come and go with a reader and are data only while they hold rows."""
    found = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if rel.startswith(leave_out):
            continue
        if path.is_symlink():
            found[rel] = "link:" + os.readlink(path)
        elif path.name.endswith("-shm") or (path.name.endswith("-wal") and not path.stat().st_size):
            continue
        elif path.is_file():
            found[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
    return found


#: A process that holds a profile the way a hub does (kernel lock on hub.lock).
_HOLD = """
import sys
from agents.core import install_identity
install_identity.acquire_hub_lock()
print("HELD", flush=True)
sys.stdin.read()
"""


def hold_as_hub(install: Install, name: str) -> subprocess.Popen:
    holder = subprocess.Popen([sys.executable, "-c", _HOLD], cwd=REPO, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, text=True, env=install.env(JARVIS_PROFILE=name))
    assert holder.stdout.readline().strip() == "HELD"
    return holder


def let_go(holder: subprocess.Popen) -> None:
    holder.stdin.close()
    holder.wait(timeout=60)
    holder.stdout.close()
