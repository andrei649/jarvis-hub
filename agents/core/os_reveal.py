"""os_reveal.py — show one file in the file manager of the computer the hub runs on (H184).

"Show in folder" of the Files page. It opens the folder with the file selected and never opens the
file itself. The program is one of the system's own, started without a shell and with the one path
the file browser checked; it gets the variables a desktop program needs and none of the hub's keys.
A hub without a desktop says so (:class:`NoDesktop`)."""
from __future__ import annotations

import os
import shutil
import subprocess  # nosec B404 - the system's own file manager, no shell
import sys
import threading
from pathlib import Path

from agents.core.env_config import env_str

#: What a desktop program may know of the hub's environment.
DESKTOP_ENV = (
    "PATH", "HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "TMPDIR", "DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY",
    "DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR", "XDG_SESSION_TYPE", "XDG_CURRENT_DESKTOP", "XDG_DATA_DIRS",
    "XDG_DATA_HOME", "XDG_CONFIG_DIRS", "XDG_CONFIG_HOME", "KDE_FULL_SESSION", "KDE_SESSION_VERSION",
    "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "PUBLIC", "TEMP", "TMP")
#: How long a failure may take to show; a file manager that runs longer than this has started.
SOON_S = 3.0


class NoDesktop(Exception):
    """Nothing can be shown here; the text says why."""


def desktop_env() -> dict[str, str]:
    return {name: value for name in DESKTOP_ENV if (value := env_str(name))}


def missing() -> str | None:
    """Why this hub cannot open a file manager, or None."""
    if os.name == "nt":
        import ctypes

        session = ctypes.c_uint32()
        ctypes.windll.kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(session))
        return "Nerva runs as a service there, without a desktop" if session.value == 0 else None
    if sys.platform == "darwin":
        return None if os.path.exists("/usr/bin/open") else "this Mac has no Finder to ask"
    if not (env_str("DISPLAY") or env_str("WAYLAND_DISPLAY")):
        return "Nerva runs without a desktop there"
    if not (shutil.which("gdbus") or shutil.which("xdg-open")):
        return "neither gdbus nor xdg-open is installed there"
    return None


def commands(path: Path) -> list[list[str] | str]:
    """The ways to show *path*, best first. On Windows one command line: Explorer wants the quotes
    around the path alone, and no Windows name can hold a quote."""
    if os.name == "nt":
        root = env_str("SYSTEMROOT") or r"C:\Windows"
        return [f'"{root}\\explorer.exe" /select,"{path}"']
    if sys.platform == "darwin":
        return [["/usr/bin/open", "-R", str(path)]]
    ways: list[list[str] | str] = []
    if program := shutil.which("gdbus"):
        ways.append([program, "call", "--session", "--timeout", "3", "--dest", "org.freedesktop.FileManager1",
                     "--object-path", "/org/freedesktop/FileManager1", "--method",
                     "org.freedesktop.FileManager1.ShowItems", f"['{path.as_uri()}']", ""])
    if program := shutil.which("xdg-open"):
        ways.append([program, str(path.parent)])        # the folder, never the file: that would open it
    return ways


def _started(command: list[str] | str) -> bool:
    try:
        running = subprocess.Popen(command, env=desktop_env(), stdin=subprocess.DEVNULL,  # nosec B603
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True,
                                   cwd=None if os.name == "nt" else "/", start_new_session=os.name != "nt")
    except OSError:
        return False
    try:
        code = running.wait(timeout=SOON_S)
    except subprocess.TimeoutExpired:
        threading.Thread(target=running.wait, name="file-manager", daemon=True).start()
        return True
    return code == 0 or os.name == "nt"        # Explorer answers 1 when it has done it


def reveal(path: Path) -> None:
    """Open the file manager with *path* selected, or raise :class:`NoDesktop`."""
    why = missing()
    if why:
        raise NoDesktop(why)
    if not any(_started(command) for command in commands(path)):
        raise NoDesktop("the file manager of that computer did not start")


__all__ = ["DESKTOP_ENV", "NoDesktop", "commands", "desktop_env", "missing", "reveal"]
