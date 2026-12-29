"""H217: which program the first word of a command means on Windows and under WSL, and when it is refused.

Linux and macOS start a program by its name and there is nothing to add. Windows and its Linux (WSL) differ in ways
that made a command fail without a reason, or run something else than its words say. :func:`ready` settles them
before a program starts; ``security/child_network.py`` calls it for every program that it starts.

On Windows:

* ``npm`` and its like are ``npm.cmd``, a script that the system does not find by its short name. It is found here
  as a terminal finds it. The words after a ``.cmd`` or ``.bat`` go through ``cmd.exe``, which reads ``& | < > ^ % ! "``
  as its own signs: such a word is refused, because another command could stand in it.
* ``bash`` in ``System32`` starts WSL, or a message that no Linux is installed. ``bash`` and ``sh`` mean Git's here.
* ``dir``, ``copy`` and their like are words of ``cmd.exe`` and no programs.
* A program installed after Nerva started is on the PATH that Windows keeps for the user, not on Nerva's own.

Under WSL a name can lead to the program of Windows (``/mnt/c/…/npm``). That one works on the files of Windows and
is not a process of this Linux, so no limit or end that Nerva sets reaches it. A plain name takes the Linux program,
or is refused when there is none. A command that names a file or ends in ``.exe`` says itself what it means and runs,
except where the program must be held to a list of hosts.

:func:`hide_child_windows` keeps a hub without a window from opening one for each program it starts.
"""
from __future__ import annotations

import functools
import os
import shutil
import subprocess  # nosec B404 - only the flags and the class are used, nothing is started here
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from agents.core import wsl_paths

WINDOWS_PROGRAM = "windows_program_under_wsl"
NOT_HELD = "windows_program_not_held"
NO_BASH = "bash_not_installed"
SHELL_WORD = "word_of_cmd_exe"
UNSAFE_WORD = "unsafe_word_for_batch_file"
REASONS = (WINDOWS_PROGRAM, NOT_HELD, NO_BASH, SHELL_WORD, UNSAFE_WORD)

_SCRIPTS = (".cmd", ".bat")
_ENDINGS = ".COM;.EXE;.BAT;.CMD"
#: What ``cmd.exe`` reads as its own in the words after a script, inside quotes too for some of them.
_CMD_SIGNS = frozenset('&|<>^%!"\r\n')
_CMD_WORDS = frozenset({
    "assoc", "call", "cd", "chdir", "cls", "copy", "date", "del", "dir", "echo", "endlocal", "erase", "exit", "for",
    "ftype", "goto", "if", "md", "mkdir", "mklink", "move", "path", "pause", "popd", "prompt", "pushd", "rd", "rem",
    "ren", "rename", "rmdir", "set", "setlocal", "shift", "start", "time", "title", "type", "ver", "verify", "vol",
})


class ProgramRefused(FileNotFoundError):
    """No program of this computer may be started for this command. ``detail`` says why and what helps.

    A ``FileNotFoundError``, so that a caller that knows nothing of it reports a program that was not found."""

    def __init__(self, reason: str, detail: str) -> None:
        super().__init__(detail)
        self.reason, self.detail = reason, detail


def side() -> str:
    """``windows``, ``wsl``, or ``""`` where a name needs no second look."""
    return "windows" if os.name == "nt" else "wsl" if wsl_paths.running_under_wsl() else ""


def ready(argv: Sequence[str], env: Mapping[str, str] | None = None, *, cwd: Any = None,
          held: bool = False) -> tuple[list[str], Mapping[str, str] | None]:
    """*argv* and *env* as they start here. ``held``: the program has to stay within a list of hosts.

    Raises :class:`ProgramRefused`. A name that leads nowhere is left as it is: the start says so."""
    words, here = [os.fspath(word) for word in argv], side()
    if not here or not words or not words[0]:
        return words, env
    if here == "wsl":
        return _under_wsl(words, env, cwd, held), env
    return _on_windows(words, env, cwd)


def _value(env: Mapping[str, str] | None, name: str) -> str:
    source = os.environ if env is None else env
    if name in source:
        return source[name]
    return next((value for key, value in source.items() if key.upper() == name), "")


def _folders(path: str) -> list[str]:
    return [entry.strip('"') for entry in path.split(os.pathsep) if os.path.isabs(entry.strip('"'))]


# ── WSL ──────────────────────────────────────────────────────────────────────


def _is_windows_program(path: str) -> bool:
    """A program for Windows, or the script with which one is started from here (``npm`` beside ``npm.cmd``)."""
    try:
        with open(path, "rb") as handle:
            if handle.read(2) == b"MZ":
                return True
    except OSError:
        return False
    real = os.path.realpath(path)
    return any(os.path.exists(real + ending) for ending in (".cmd", ".exe", ".bat", ".ps1")) and wsl_paths.on_windows_drive(real)


def which(name: str, path: str | None = None) -> str | None:
    """``shutil.which``, except that under WSL a program of Windows is not found: for what a feature needs by name."""
    if side() != "wsl" or os.path.dirname(name):
        return shutil.which(name, path=path)
    found = (shutil.which(name, path=folder) for folder in (_value(None, "PATH") if path is None else path).split(os.pathsep) if folder)
    return next((file for file in found if file and not _is_windows_program(file)), None)


def _under_wsl(words: list[str], env: Mapping[str, str] | None, cwd: Any, held: bool) -> list[str]:
    name = words[0]
    if "/" in name:
        found = os.path.join(os.fspath(cwd or "."), name)
        windows = found if _is_windows_program(found) else ""
    else:
        windows = ""
        for folder in _folders(_value(env, "PATH")):
            found = os.path.join(folder, name)
            if not os.path.isfile(found) or not os.access(found, os.X_OK):
                continue
            if not _is_windows_program(found):
                return [found, *words[1:]] if windows else words
            windows = windows or found
        if windows and not name.lower().endswith((".exe", *_SCRIPTS)):
            raise ProgramRefused(WINDOWS_PROGRAM, (
                f"{name} leads to the Windows program {windows}. It would work on the files of Windows, and Nerva could not "
                f"limit or end it. Nothing ran. Install {name} in this Linux, or name the whole file if you mean the one of Windows."))
    if windows and held:
        raise ProgramRefused(NOT_HELD, (
            f"{windows} is a program of Windows, and one started from this Linux cannot be held to the hosts it may reach. "
            "Nothing ran. Use a program of this Linux."))
    return words


# ── Windows ──────────────────────────────────────────────────────────────────


def _endings(env: Mapping[str, str] | None) -> list[str]:
    return [ending.lower() for ending in (_value(env, "PATHEXT") or _ENDINGS).split(";") if ending.startswith(".")]


def _file(path: str, endings: Sequence[str]) -> str | None:
    """The program that *path* names, with its ending or without. A file without an ending is a script for another shell."""
    named = os.path.splitext(path)[1].lower() in endings
    return next((path + ending for ending in ([""] if named else endings) if os.path.isfile(path + ending)), None)


def _system_folders() -> list[str]:
    """Where Windows looks before the PATH: beside the running program, then its own folders."""
    root = _value(None, "SYSTEMROOT")
    beside = os.path.dirname(getattr(sys, "_base_executable", "") or sys.executable)
    return [folder for folder in (beside, *((os.path.join(root, "System32"), root) if root else ())) if folder]


def saved_path() -> str:
    """The PATH that Windows keeps, for all users and for this one: what a new sign-in would get."""
    try:
        import winreg
    except ImportError:
        return ""
    found = []
    for hive, key in ((winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
                      (winreg.HKEY_CURRENT_USER, "Environment")):
        try:
            with winreg.OpenKey(hive, key) as opened:
                value, _kind = winreg.QueryValueEx(opened, "Path")
            found.append(winreg.ExpandEnvironmentStrings(str(value)))
        except OSError:
            continue
    return os.pathsep.join(found)


def git_bash(name: str = "bash", env: Mapping[str, str] | None = None) -> str | None:
    """Git's own ``bash`` or ``sh``. Never the ``bash.exe`` of Windows, which is the door to WSL."""
    def its_own(folder: str) -> bool:
        parts = {part.lower() for part in Path(folder).parts}
        return not parts & {"system32", "syswow64", "sysnative", "windowsapps"}

    folders = _folders(os.pathsep.join((_value(env, "PATH"), saved_path())))
    for folder in filter(its_own, folders):
        if found := _file(os.path.join(folder, name), [".exe"]):
            return found
    roots = [str(Path(folder).parent) for folder in folders if os.path.isfile(os.path.join(folder, "git.exe"))]
    roots += [os.path.join(base, *more) for base, *more in (
        (_value(None, "PROGRAMFILES"), "Git"), (_value(None, "PROGRAMW6432"), "Git"), (_value(None, "PROGRAMFILES(X86)"), "Git"),
        (_value(None, "LOCALAPPDATA"), "Programs", "Git")) if base]
    return next((found for root in roots if (found := _file(os.path.join(root, "bin", name), [".exe"]))), None)


def _on_windows(words: list[str], env: Mapping[str, str] | None, cwd: Any) -> tuple[list[str], Mapping[str, str] | None]:
    # Windows drops dots and spaces at the end of a name, so "npm.cmd." is a batch file too.
    name, endings = words[0].rstrip(" .") or words[0], _endings(env)
    stem = name[:-4].lower() if name.lower().endswith(".exe") else name.lower()
    if "/" in name or "\\" in name or ":" in name:
        whole = os.path.join(os.fspath(cwd or "."), name)
        found = _file(whole, endings) or (whole if os.path.isfile(whole) else None)
    elif stem in ("bash", "sh"):
        found = git_bash(stem, env)
        if found is None:
            raise ProgramRefused(NO_BASH, (
                f"{stem} needs Git for Windows, which is not installed. The bash that Windows brings starts WSL, another system with "
                "files of its own, so Nerva does not use it. Nothing ran. Install Git for Windows, or use a PowerShell command."))
    else:
        found = next((file for folder in (*_system_folders(), *_folders(_value(env, "PATH")))
                      if (file := _file(os.path.join(folder, name), endings))), None)
        if found is not None and not found.lower().endswith(_SCRIPTS) and _value(env, "PATH") == _value(None, "PATH"):
            return words, env                      # Windows finds this one by itself, in the same order
        if found is None:
            more = _folders(saved_path())
            found = next((file for folder in more if (file := _file(os.path.join(folder, name), endings))), None)
            if found is not None:          # what it starts itself is looked up there too
                source = dict(os.environ if env is None else env)
                key = next((key for key in source if key.upper() == "PATH"), "PATH")
                env = {**source, key: os.pathsep.join(filter(None, (source.get(key, ""), *more)))}
        if found is None and stem in _CMD_WORDS:
            raise ProgramRefused(SHELL_WORD, (
                f"{name} is a word of the Windows command line and no program of its own. Nothing ran. "
                f"Write cmd /c {name} … instead."))
    if found is None:
        return words, env
    if found.lower().endswith(_SCRIPTS):
        unsafe = next(((place, sign) for place, word in enumerate((found, *words[1:]), 1) for sign in word if sign in _CMD_SIGNS), None)
        if unsafe is not None:             # the word itself may be a key, and this text goes to the log
            place, sign = unsafe
            raise ProgramRefused(UNSAFE_WORD, (
                f"{os.path.basename(found)} is a script of the Windows command line, which would read the {sign.strip() or 'line end'} "
                f"in word {place} of the command as its own. Nothing ran. Leave it out, or start the program behind the script."))
    return [os.path.abspath(found), *words[1:]], env


# ── no window for each program ───────────────────────────────────────────────


def has_window() -> bool:
    """Whether this process has a console that somebody sees. On Windows a program without one would open its own."""
    if os.name != "nt":
        return True
    import ctypes

    return bool(ctypes.windll.kernel32.GetConsoleWindow())


def hide_child_windows(popen: Any = subprocess.Popen, *, visible: bool | None = None) -> bool:
    """While the hub has no window, a console program it starts gets none either. True when that is now so.

    The hub starts programs in many places, and Python has one door for all of them, asyncio's included. A caller
    that asks for a window of its own, or for none at all, keeps what it asked for."""
    if (has_window() if visible is None else visible) or getattr(popen.__init__, "_nerva_hides", False):
        return False
    start = popen.__init__
    own = (getattr(subprocess, "CREATE_NEW_CONSOLE", 0x10) | getattr(subprocess, "DETACHED_PROCESS", 0x8))
    hidden = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

    @functools.wraps(start)
    def quiet(self, *args, **kwargs):
        if len(args) < 14 and not kwargs.get("creationflags", 0) & own:       # the 14th place is creationflags
            kwargs["creationflags"] = kwargs.get("creationflags", 0) | hidden
        return start(self, *args, **kwargs)

    quiet._nerva_hides = True
    popen.__init__ = quiet
    return True


__all__ = ["NO_BASH", "NOT_HELD", "REASONS", "SHELL_WORD", "UNSAFE_WORD", "WINDOWS_PROGRAM", "ProgramRefused", "git_bash", "has_window",
           "hide_child_windows", "ready", "saved_path", "side", "which"]
