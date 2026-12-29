"""H043 and H044 on a real desktop: the packaged app that is installed on this computer, and a screen
that the system really shows.

It starts programs, looks at the screen and, on macOS, writes the permission database, so it runs
only on a throw-away machine: ``.github/workflows/desktop-native.yml``.
"""
from __future__ import annotations

import contextlib
import json
import os
import plistlib
import shlex
import signal
import subprocess
import sys
import time
from pathlib import Path

import psutil
import pytest

from agents.cli import desktop_launch
from agents.core import desktop_setup

pytestmark = pytest.mark.skipif(
    os.environ.get("NERVA_DESKTOP_NATIVE") != "1",
    reason="starts the installed app and looks at the screen of a throw-away machine (.github/workflows/desktop-native.yml)")

ROOT = Path(__file__).resolve().parents[1]
PYTHON = ROOT / (".venv/Scripts/python.exe" if os.name == "nt" else ".venv/bin/python")

WINDOW = """
import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk
window, box = Gtk.Window(title="Letters"), Gtk.Box()
window.add(box)
for name in ("Save", "Discard"):
    box.add(Gtk.Button(label=name))
window.show_all()
Gtk.main()
"""


def nerva(*argv, env=None) -> tuple[int, dict]:
    done = subprocess.run([str(PYTHON), str(ROOT / "scripts/nerva.py"), "desktop", *argv, "--json"], cwd=ROOT, timeout=300,
                          env={**os.environ, **(env or {})}, capture_output=True, text=True, encoding="utf-8", check=False)
    print(done.stdout, done.stderr)
    return done.returncode, json.loads(done.stdout)


def test_the_installed_package_comes_up_with_its_own_hub_and_opens_only_once():
    folders = desktop_launch.app_folders(os.environ, platform=sys.platform, home=Path.home())
    code, first = nerva()
    try:
        assert code == 0 and first["result"] == "ready" and first["hub_started_by"] == "app"
        assert "target" not in Path(first["app"]).parts, "this must be the installed copy, not the build"
        code, second = nerva()
        assert code == 0 and second["result"] == "already_open"
        assert psutil.pid_exists(first["pid"])  # the first copy is the one that stays
    finally:
        record = (folders.data / "hub-ownership.txt").read_text(encoding="utf-8")
        hub = next(int(line[4:]) for line in record.splitlines() if line.startswith("pid="))
        for pid in (first.get("pid"), hub):
            with contextlib.suppress(OSError, TypeError):
                os.kill(pid, signal.SIGTERM)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the X11 desktop")
def test_a_real_x11_window_is_read_and_pictured_and_an_empty_screen_is_not_a_yes():
    code, before = nerva("verify", "--here")
    assert code == 1 and before["effective"] is False
    window = subprocess.Popen([str(PYTHON), "-c", WINDOW])
    try:
        deadline = time.monotonic() + 30
        while True:
            code, after = nerva("verify", "--here")
            if code == 0 or time.monotonic() > deadline:
                break
        assert code == 0 and after["effective"] is True, after
        assert "Discard" not in json.dumps(after)
    finally:
        window.kill()
        window.wait()


@pytest.mark.skipif(os.name != "nt", reason="the Windows desktop")
def test_a_real_windows_window_is_read_and_pictured_once_the_switches_are_on():
    code, off = nerva("verify", "--here", env={"NERVA_DESKTOP_HOST": "0"})
    assert code == 1 and {one["reason"] for one in off["checks"]} == {"desktop_host_disabled"}
    window = subprocess.Popen(["notepad.exe"])
    try:
        time.sleep(5)
        code, on = nerva("verify", "--here", env={"NERVA_DESKTOP_HOST": "1", "NERVA_DESKTOP_ISOLATED": "1"})
        assert code == 0 and on["effective"] is True, on
    finally:
        window.kill()


@pytest.mark.skipif(sys.platform != "darwin", reason="the permissions of macOS")
def test_a_mac_goes_from_refused_to_effective_and_back_with_the_owners_switches(tmp_path):
    from tests import test_h690_macos_tcc_native as tcc

    program = tcc.install(tmp_path, Path(os.environ["NERVA_TCC_OLD_PYTHON"]).resolve())
    subprocess.run([str(program), "-m", "ensurepip"], check=True, timeout=300)
    for name in desktop_setup.PLATFORM_DEPS["macos"]:
        for line in desktop_setup.INSTALL[("macos", name)]:
            subprocess.run([str(program), *shlex.split(line)[1:]], check=True, timeout=600)
    subprocess.run([str(program), "-m", "pip", "install", "pillow"], check=True, timeout=600)
    subprocess.run(["open", "-a", "TextEdit", str(ROOT / "README.md")], check=True, timeout=60)
    time.sleep(5)

    def verify() -> dict:
        """As launchd starts the hub: the program answers for itself, not for a terminal."""
        label = f"ai.nerva.h044.{time.monotonic_ns()}"
        out, job, domain = tmp_path / f"{label}.json", tmp_path / f"{label}.plist", f"gui/{os.getuid()}"
        job.write_bytes(plistlib.dumps({
            "Label": label, "RunAtLoad": True, "WorkingDirectory": str(ROOT), "StandardOutPath": str(out),
            "StandardErrorPath": f"{out}.err",
            "ProgramArguments": [str(program), "-m", "agents.cli.nerva", "desktop", "verify", "--here", "--json"]}))
        subprocess.run(["launchctl", "bootstrap", domain, str(job)], check=True, timeout=60)
        try:
            for _ in range(600):
                with contextlib.suppress(OSError, ValueError):
                    answer = json.loads(out.read_text(encoding="utf-8"))
                    print(answer)
                    return answer
                time.sleep(0.1)
            raise AssertionError(Path(f"{out}.err").read_text(encoding="utf-8"))
        finally:
            subprocess.run(["launchctl", "bootout", f"{domain}/{label}"], check=False, timeout=60)

    assert verify()["effective"] is False
    tcc.give(program)
    given = verify()
    assert given["effective"] is True, given
    tcc.withdraw(program)
    assert verify()["effective"] is False
