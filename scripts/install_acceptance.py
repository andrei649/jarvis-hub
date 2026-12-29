"""H623 — install Nerva for real, upgrade it, break it, repair it and remove it, more than once.

The unit tests of the installers use stand-ins. This program uses none: it runs the installers a
person runs (``install.sh``, ``INSTALL.bat``, ``install.ps1``), the update and repair commands the
doctor prints for that copy, word for word, and the uninstaller, in empty folders, with an empty
home folder and no pip cache. ``.github/workflows/h623-install-native.yml`` runs it on Linux, macOS
and Windows. On your own computer:

    python scripts/install_acceptance.py                 # two rounds, from the last release to this commit
    python scripts/install_acceptance.py --rounds 1 --only clean

It needs git with the history of this checkout, the network for pip, and about 1 GB on the disk. It
installs what is committed here. Nothing outside its own folder is written.

One round, each part in a folder of its own:

``clean``    the one-step installer brings this version from an (in this case local) repository; the
             doctor finds it healthy; it starts, takes a setting, stops; the doctor's update command
             brings the next version; then packages and the Python of its environment are taken away,
             and each time the doctor says so and its own command puts it right.
``upgrade``  the last release, installed and used the way that release said, moves to this version.
``archive``  this version from a release archive, moved to the next one with the doctor's steps; then
             its Python is taken away and the installer alone makes it whole.

After every start the owner's setting, note and ``.env`` have to be there, with nothing made up by an
installer beside them, and the uninstaller has to leave them. Exit 0 only when every step of every round passed.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import signal
import socket
import subprocess  # nosec B404 - runs the installers of this checkout; that is what it is for
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
WINDOWS = os.name == "nt"
PARTS = ("clean", "upgrade", "archive")
ADMIN = "acceptance-owner"
NOTE = "a note of the owner\n"
#: Never taken from the shell that runs this: a setting of the owner, or a pip that is not a new one's.
OWN_NAMES = ("JARVIS_", "NERVA_", "PIP_", "PYTHON", "VIRTUAL_ENV", "CONDA_", "UV_")
#: Except where the network of this computer needs it, and "this container is used like a computer".
PASSED_ON = ("PIP_CERT", "JARVIS_CONTAINER")
READY_S, STEP_S = 240, 1800


class StepFailed(RuntimeError):
    """A step did not do what it has to do."""


def _env(home: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(OWN_NAMES)}
    temporary = home.parent / "tmp"
    for folder in (home, temporary):
        folder.mkdir(parents=True, exist_ok=True)
    env.update({name: str(temporary) for name in ("TMPDIR", "TEMP", "TMP")})
    env.update(HOME=str(home), PIP_NO_CACHE_DIR="1", PIP_CONFIG_FILE=os.devnull, PYTHONUTF8="1", NERVA_NO_BROWSER="1",
               GIT_CONFIG_GLOBAL=str(home / ".gitconfig"))
    for name in PASSED_ON:
        if value := os.environ.get(name):
            env[name] = value
    if WINDOWS:
        for name, folder in (("USERPROFILE", home), ("APPDATA", home / "AppData/Roaming"), ("LOCALAPPDATA", home / "AppData/Local")):
            folder.mkdir(parents=True, exist_ok=True)
            env[name] = str(folder)
        # Git's own shell puts its tools first, and its tar opens no .zip: an owner's cmd finds the system's
        env["PATH"] = os.pathsep.join([str(Path(os.environ["SYSTEMROOT"]) / "System32"), env["PATH"]])
    return env


class Round:
    def __init__(self, work: Path, old: str, number: int, log):
        self.work, self.old, self.number, self.log = work, old, number, log
        self.env = _env(work / "home")
        self.origin = work / "jarvis-hub.git"          # its name is what INSTALL.bat calls the folder
        self.steps: list[dict] = []
        self.smoke_wrote_here = False                  # 1.0.0 left its smoke's conversation in the data folder

    # ── small things ──────────────────────────────────────────────────────────

    def run(self, argv: list[str] | str, cwd: Path, *, text: str | None = None, may_fail: bool = False) -> tuple[int, str]:
        feed = {"stdin": subprocess.DEVNULL} if text is None else {"input": text}
        try:
            done = subprocess.run(argv, cwd=cwd, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,  # nosec B603
                                  encoding="utf-8", errors="replace", timeout=STEP_S, check=False, **feed)
        except subprocess.TimeoutExpired as exc:
            raise StepFailed(f"{str(argv)[:200]} took longer than {STEP_S} s") from exc
        said = argv if isinstance(argv, str) else " ".join(argv)
        self.log(f"$ {said[:300]}   (in {cwd}, exit {done.returncode})\n{done.stdout}")
        if done.returncode and not may_fail:
            raise StepFailed(f"exit {done.returncode}: {said[:200]}\n{done.stdout[-3000:]}")
        return done.returncode, done.stdout

    def typed(self, line: str, cwd: Path) -> str:
        """A line as the doctor prints it, typed into this system's own shell."""
        return self.run(in_the_shell(line), cwd)[1]

    def git(self, *args: str, cwd: Path = REPO) -> str:
        return self.run(["git", *args], cwd)[1].strip()

    def step(self, name: str, what) -> object:
        began = time.monotonic()
        row = {"round": self.number, "step": name, "ok": False, "seconds": 0.0}
        self.steps.append(row)
        try:
            found = what()
            row["ok"] = True
            return found
        except Exception as exc:
            row["problem"] = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            row["seconds"] = round(time.monotonic() - began, 1)
            print(f"[{'ok  ' if row['ok'] else 'FAIL'}] round {self.number} · {name} ({row['seconds']} s)", flush=True)

    # ── the versions, published in a repository of this round ─────────────────

    def publish(self, commit: str) -> None:
        """What people who install or update now get: *commit* of this checkout, or the next version."""
        if not self.origin.exists():
            self.git("init", "-q", "--bare", "-b", "main", str(self.origin), cwd=self.work)
        self.git("push", "-q", "--force", str(self.origin), f"{commit}:refs/heads/main")

    def publish_next(self) -> str:
        """One commit after this version that only says it is newer: the version it names."""
        here = self.git("rev-parse", "HEAD")
        text = self.git("show", f"{here}:agents/__init__.py") + "\n"
        major, minor, patch = re.search(r'__version__ = "(\d+)\.(\d+)\.(\d+)', text).groups()
        version = f"{major}.{minor}.{int(patch) + 1}"
        text = re.sub(r'__version__ = "[^"]+"', f'__version__ = "{version}"', text)
        place = self.work / "next"
        self.git("clone", "-q", "--shared", "--no-checkout", str(self.origin), str(place), cwd=self.work)
        for name, value in (("user.name", "acceptance"), ("user.email", "acceptance@example.org"), ("core.autocrlf", "false")):
            self.git("config", name, value, cwd=place)
        self.git("read-tree", "HEAD", cwd=place)
        (place / "init.py").write_text(text, encoding="utf-8", newline="\n")
        blob = self.git("hash-object", "-w", "init.py", cwd=place)
        self.git("update-index", "--cacheinfo", f"100644,{blob},agents/__init__.py", cwd=place)
        self.git("commit", "-q", "-m", "The next version", cwd=place)
        self.git("push", "-q", "origin", "HEAD:main", cwd=place)
        shutil.rmtree(place, onerror=_writable)
        return version

    def archive(self, version: str, folder: Path, commit: str) -> Path:
        """The release archive of ``scripts/build_release.sh`` for *commit* of the round's repository."""
        folder.mkdir(parents=True, exist_ok=True)
        made = folder / f"jarvis-{version}.{'zip' if WINDOWS else 'tar.gz'}"
        self.git("archive", f"--prefix=jarvis-{version}/", f"--format={'zip' if WINDOWS else 'tar.gz'}", "-o", str(made),
                 commit, cwd=self.origin)
        return made

    # ── what an owner does ────────────────────────────────────────────────────

    def one_step_install(self, folder: Path, installer: str) -> Path:
        """The installer alone, in an empty folder: it fetches the program itself."""
        folder.mkdir(parents=True)
        self.env["NERVA_REPO_URL"] = self.origin.as_uri()
        if installer == "install.sh":
            self.env["NERVA_DIR"] = str(folder / "nerva")
            self.run(["bash", "-s", "--", "--no-start"], folder, text=(REPO / installer).read_text(encoding="utf-8"))
            return folder / "nerva"
        shutil.copy2(REPO / installer, folder / installer)
        if installer == "INSTALL.bat":
            self.run(["cmd", "/d", "/c", installer, "--no-start"], folder)
            return folder / "jarvis-hub"
        self.env["NERVA_DIR"] = str(folder / "nerva")
        # Windows PowerShell 5.1 is the one every Windows has, and the strictest reader of a script
        self.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", installer, "-NoStart"], folder)
        return folder / "nerva"

    def install_here(self, root: Path) -> None:
        if WINDOWS:
            self.run(["cmd", "/d", "/c", "INSTALL.bat", "--no-start"], root)
        else:
            self.run(["bash", "./install.sh", "--no-start"], root)

    def install_as_the_old_version_said(self, root: Path) -> None:
        """A release with ``scripts/bootstrap.py`` installs as today. The one before it ran pip on the loose
        list; its INSTALL.bat also installed Docker and pulled from GitHub, so on Windows its pip lines run."""
        if (root / "scripts" / "bootstrap.py").is_file():
            return self.install_here(root)
        if not WINDOWS:
            self.run(["bash", "./install.sh"], root)
            return None
        self.run([sys.executable, "-m", "venv", ".venv"], root)
        self.run([str(_venv_python(root)), "-m", "pip", "install", "--quiet", "-r", "requirements-beta.txt"], root)
        return None

    def doctor(self, root: Path) -> dict:
        """The check-up, run by a Python outside the install, as after a failure."""
        _code, said = self.run([sys.executable, "scripts/doctor.py", "--json"], root, may_fail=True)
        report = json.loads(said[said.index("{"):])
        return {**report, "by": {row["name"]: row for row in report["checks"]}}

    def healthy(self, root: Path, method: str) -> dict:
        report = self.doctor(root)
        bad = [f"{row['name']}: {row['reason']} ({row['detail']})" for row in report["checks"] if row["status"] == "fail"]
        if not report["ok"] or bad:
            raise StepFailed("the doctor finds: " + "; ".join(bad))
        found = report["by"]["install_method"]
        if found["reason"] != method:
            raise StepFailed(f"the doctor takes this {method} install for: {found['reason']} ({found['detail']})")
        if report["by"]["packages"]["status"] != "ok":
            raise StepFailed(f"packages: {report['by']['packages']}")
        return report

    def repaired(self, root: Path, row: str, method: str) -> None:
        """The doctor names the damage, and the command it gives for this install puts it right."""
        report = self.doctor(root)
        found = report["by"][row]
        if report["ok"] or found["status"] != "fail":
            raise StepFailed(f"the doctor does not see the damage: {found}")
        for line in found["data"]["fix"]:
            self.typed(line, self.work)
        self.healthy(root, method)

    def first_use(self, root: Path) -> None:
        """The owner's ``.env``, a setting and a note in the data folder of the default install."""
        self.port = _free_port()
        (root / ".env").write_text(f"JARVIS_ADMIN_TOKEN={ADMIN}\nJARVIS_PORT={self.port}\n", encoding="utf-8")
        with self.running(root):
            self.ask("PUT", {"values": {"log_backups": 7}})
        (root / "memory_logs" / "note.txt").write_text(NOTE, encoding="utf-8")

    def used_again(self, root: Path, version: str) -> None:
        text = (root / "agents" / "__init__.py").read_text(encoding="utf-8")
        if f'__version__ = "{version}"' not in text:
            raise StepFailed(f"this is not version {version}: {text[-200:]}")
        with self.running(root):
            rows = self.ask("GET")["system"]
            kept = next(row["value"] for row in rows if row["key"] == "log_backups")
            if kept != 7:
                raise StepFailed(f"the owner's setting is {kept!r}, not 7")
        self.data_is_there(root)

    def data_is_there(self, root: Path) -> None:
        if (root / "memory_logs" / "note.txt").read_text(encoding="utf-8") != NOTE or ADMIN not in (root / ".env").read_text(encoding="utf-8"):
            raise StepFailed("the owner's note or .env changed")
        if not self.smoke_wrote_here and (made_up := list((root / "memory_logs").glob("install_smoke*"))):
            raise StepFailed(f"the installer's smoke wrote into the owner's data: {made_up}")

    def ask(self, method: str, body: dict | None = None) -> dict:
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}/api/admin/settings/system", method=method,
                                         data=None if body is None else json.dumps(body).encode(),
                                         headers={"X-Admin-Token": ADMIN, "Content-Type": "application/json"})
        with _direct().open(request, timeout=30) as reply:
            return json.loads(reply.read())

    def running(self, root: Path) -> _Hub:
        return _Hub(self, root)

    def uninstall(self, root: Path) -> None:
        self.run(["cmd", "/d", "/c", "UNINSTALL.bat", "/CONFIRM"] if WINDOWS else ["bash", "./uninstall.sh", "--confirm"], root)
        if (root / ".venv").exists():
            raise StepFailed(".venv is still there after the uninstall")
        if left := list(root.glob(".venv.damaged-*")):           # the repairs before it kept them aside
            raise StepFailed(f"the uninstaller left {left}")
        self.data_is_there(root)

    # ── the parts of a round ──────────────────────────────────────────────────

    def clean(self) -> None:
        for installer in ("INSTALL.bat", "install.ps1") if WINDOWS else ("install.sh",):
            self.publish("HEAD")
            place = self.work / f"clean {installer}"            # a space in the path, as in many home folders
            root = self.step(f"{installer} in an empty folder", lambda p=place, i=installer: self.one_step_install(p, i))
            self.step("the doctor finds it healthy", lambda r=root: self.healthy(r, "git"))
            self.step("start it, change a setting, stop it", lambda r=root: self.first_use(r))
            version = self.publish_next()
            self.step("the doctor's update command", lambda r=root: [self.typed(line, self.work) for line in
                      self.healthy(r, "git")["by"]["install_method"]["data"]["install"]["update"]])
            self.step("the next version keeps the data", lambda r=root, v=version: self.used_again(r, v))
            self.step("healthy after the update", lambda r=root: self.healthy(r, "git"))
            _lose_a_package(root)
            self.step("a package is gone: the doctor's command", lambda r=root: self.repaired(r, "packages", "git"))
            _lose_the_python(root)
            self.step("its Python is gone: the doctor's command", lambda r=root: self.repaired(r, "venv", "git"))
            self.step("the repaired one keeps the data", lambda r=root, v=version: self.used_again(r, v))
            self.step("the uninstaller leaves the data", lambda r=root: self.uninstall(r))
            self.step("installed again over the data", lambda r=root: self.install_here(r))
            self.step("it is healthy and has the data", lambda r=root, v=version: (self.healthy(r, "git"), self.used_again(r, v)))
            shutil.rmtree(place, onerror=_writable)

    def upgrade(self) -> None:
        self.publish(self.old)
        self.smoke_wrote_here, root = True, self.work / "old one"
        self.git("clone", "-q", self.origin.as_uri(), str(root), cwd=self.work)
        self.step(f"{self.old}, installed as it said", lambda: self.install_as_the_old_version_said(root))
        self.step(f"use {self.old}", lambda: self.first_use(root))
        self.publish("HEAD")

        def move() -> None:
            own = root / "scripts" / "update_repair.py"
            if own.is_file():                                   # an updater of its own
                self.run([str(_venv_python(root)), str(own), "--update"], root)
            else:                                               # what docs/UPGRADE.md of that release said, then the installer
                self.git("pull", "-q", "--ff-only", cwd=root)
                self.install_here(root)

        self.step("move it to this version", move)
        self.step("healthy after the upgrade", lambda: self.healthy(root, "git"))
        self.step("this version keeps the data", lambda: self.used_again(root, _version(REPO)))
        shutil.rmtree(root, onerror=_writable)

    def unpacked(self) -> None:
        self.smoke_wrote_here = False
        self.publish("HEAD")
        downloads, version = self.work / "downloads", _version(REPO)
        place = self.work / "unpacked"
        place.mkdir()
        # With the computer's own tar, as an owner unpacks a download: it reads a zip too (Windows 10 on).
        self.run(["tar", "-xf", str(self.archive(version, downloads, "main"))], place)
        root = place / f"jarvis-{version}"
        self.step("install from a release archive", lambda: self.install_here(root))
        report = self.step("the doctor finds an archive install", lambda: self.healthy(root, "archive"))
        self.step("start it, change a setting, stop it", lambda: self.first_use(root))
        newer = self.publish_next()
        self.archive(newer, downloads, "main")
        steps = report["by"]["install_method"]["data"]["install"]["update"]
        if not steps[0].startswith("download "):
            raise StepFailed(f"the first step is not the download: {steps}")
        self.step("the doctor's update steps", lambda: [self.typed(line.replace("<version>", newer), downloads) for line in steps[1:]])
        self.step("healthy after the update", lambda: self.healthy(root, "archive"))
        self.step("the next version keeps the data", lambda: self.used_again(root, newer))
        _lose_the_python(root)
        self.step("its Python is gone: the installer again", lambda: self.install_here(root))
        self.step("healthy after the installer", lambda: (self.healthy(root, "archive"), self.data_is_there(root)))
        shutil.rmtree(place, onerror=_writable)


class _Hub:
    """The hub as its start script runs it, from ready to stopped."""

    def __init__(self, owner: Round, root: Path):
        self.owner, self.root = owner, root

    def __enter__(self) -> None:
        argv = [str(_venv_python(self.root)), "serve.py"] if WINDOWS else ["bash", "./start.sh"]
        self.out = tempfile.TemporaryFile()
        env = {**self.owner.env, "JARVIS_PORT": str(self.owner.port)}      # 1.0.0 reads its port before the .env
        self.process = subprocess.Popen(argv, cwd=self.root, env=env, stdin=subprocess.DEVNULL,  # nosec B603
                                        stdout=self.out, stderr=subprocess.STDOUT)
        until = time.monotonic() + READY_S
        while time.monotonic() < until and self.process.poll() is None:
            try:
                with _direct().open(f"http://127.0.0.1:{self.owner.port}/readyz", timeout=5) as reply:
                    if reply.status == 200:
                        return
            except (urllib.error.URLError, OSError):
                time.sleep(0.5)
        self.__exit__()
        raise StepFailed(f"Nerva was not ready within {READY_S} s:\n{self.said[-3000:]}")

    def __exit__(self, *_exc) -> None:
        if self.process.poll() is None:
            if WINDOWS:
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(self.process.pid)], capture_output=True, check=False)  # nosec B603 B607
            else:
                self.process.send_signal(signal.SIGTERM)
        try:
            self.process.wait(60)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait(30)
        self.out.seek(0)
        self.said = self.out.read().decode("utf-8", "replace")
        self.out.close()
        self.owner.log(f"$ the hub in {self.root}\n{self.said}")


def in_the_shell(line: str) -> list[str] | str:
    """*line* for this system's own shell. cmd gets it as one text, because it reads quotes its own way."""
    return f'cmd /d /s /c "{line}"' if WINDOWS else ["bash", "-c", line]


def _direct() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))      # this computer, never a proxy


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _venv_python(root: Path) -> Path:
    return root / ".venv" / ("Scripts/python.exe" if WINDOWS else "bin/python")


def _version(root: Path) -> str:
    return re.search(r'__version__ = "([^"]+)"', (root / "agents" / "__init__.py").read_text(encoding="utf-8"))[1]


def _lose_a_package(root: Path) -> None:
    site = root / ".venv" / "Lib/site-packages" if WINDOWS else next((root / ".venv/lib").glob("python*/site-packages"))
    shutil.rmtree(site / "fastapi", onerror=_writable)


def _lose_the_python(root: Path) -> None:
    """What an upgrade of the system's Python does to an environment made with the one before it."""
    if WINDOWS:                                  # python.exe is a launcher there, and this file says what it launches
        config = root / ".venv" / "pyvenv.cfg"
        text = config.read_text(encoding="utf-8")
        config.write_text(re.sub(r"(?m)^(home|executable|base-executable) = .*$", r"\1 = C:\\nowhere\\python.exe", text), encoding="utf-8")
        return
    python = _venv_python(root)
    python.unlink()
    python.symlink_to("/nowhere/python3.12")


def _writable(function, path, _exc) -> None:
    """Windows deletes no read-only file, and git's own files are read-only."""
    os.chmod(path, 0o700)
    function(path)


def last_release() -> str:
    """The newest release tag this checkout grew out of."""
    said = subprocess.run(["git", "tag", "--list", "v*", "--merged", "HEAD", "--sort=-v:refname"], cwd=REPO,  # nosec B603 B607
                          capture_output=True, text=True, check=True).stdout.split()
    released = [tag for tag in said if re.fullmatch(r"v\d+\.\d+\.\d+", tag) and tag != f"v{_version(REPO)}"] or said
    if not released:
        raise SystemExit("this checkout has no release tag to upgrade from: fetch the tags, or name one with --from")
    return released[0]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Install, upgrade, repair and remove Nerva for real, in folders of its own.")
    parser.add_argument("--rounds", type=int, default=2, help="how many times, each from nothing (default 2)")
    parser.add_argument("--from", dest="old", help="the version to upgrade from (default: the last release tag)")
    parser.add_argument("--only", choices=PARTS, action="append", help="only this part of a round (repeatable)")
    parser.add_argument("--report", type=Path, help="write the steps as JSON here, with the full output beside it (.log)")
    args = parser.parse_args(argv)
    parts = args.only or list(PARTS)
    old = args.old or (last_release() if "upgrade" in parts else "")
    steps, output = [], []
    problem = None
    for number in range(1, args.rounds + 1):
        with tempfile.TemporaryDirectory(prefix="nerva-acceptance-", ignore_cleanup_errors=True) as folder:
            this = Round(Path(folder).resolve(), old, number, output.append)
            try:
                for part in parts:
                    {"clean": this.clean, "upgrade": this.upgrade, "archive": this.unpacked}[part]()
            except Exception as exc:  # noqa: BLE001 — every failure ends the run and is what it reports
                problem = f"{type(exc).__name__}: {exc}"
            steps += this.steps
        if problem:
            break
    print(f"{sum(row['ok'] for row in steps)} of {len(steps)} steps passed" + (f"\n{problem}" if problem else ""), flush=True)
    if args.report:
        args.report.write_text(json.dumps({"ok": problem is None, "platform": sys.platform, "from": old, "rounds": args.rounds,
                                           "steps": steps}, indent=2), encoding="utf-8")
        args.report.with_suffix(".log").write_text("\n".join(output), encoding="utf-8")
    return 1 if problem or not steps else 0


if __name__ == "__main__":
    raise SystemExit(main())
