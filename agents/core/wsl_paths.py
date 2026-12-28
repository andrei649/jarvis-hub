"""H217: one folder, two spellings. Windows writes ``C:\\src\\app``, its Linux (WSL) ``/mnt/c/src/app``.

A person who works on both sides pastes either one, whichever side Nerva runs on. Every place that takes a
path from outside asks :func:`local_spelling` first, then confines the answer like any other path: this module
only reads spellings and grants nothing.

Standard library only, so the command line can use it in a broken install.
"""
from __future__ import annotations

import functools
import os
import re
from xml.sax.saxutils import escape  # nosec B406 - it writes text, nothing is parsed

#: A drive path: the letter, a separator, the rest. ``c:`` alone and the drive-relative ``c:name`` stay as they
#: are (on the Linux side they may be the name of a file).
_DRIVE = re.compile(r"/?([A-Za-z]):[\\/](.*)\Z", re.S)
_SHARE = re.compile(r"(?:\\\\|//)wsl(?:\$|\.localhost)[\\/]([^\\/]+)(?:[\\/](.*))?\Z", re.S | re.I)
_MOUNTED = re.compile(r"/mnt/([A-Za-z])(?:/(.*))?\Z", re.S)
_WINDOWS_FOLDER = re.compile(r"(?:^|;)path=([^;]*)")
_WHOLE_DRIVE = re.compile(r"([A-Za-z]):[\\/]?\Z")
MOUNTS = "/proc/self/mounts"


class OtherDistribution(ValueError):
    """The path lies in another Linux of this Windows, which cannot be reached by a path from here."""


@functools.lru_cache(maxsize=1)
def running_under_wsl() -> bool:
    """True inside Windows Subsystem for Linux (the kernel names itself ``microsoft``)."""
    try:
        with open("/proc/sys/kernel/osrelease", encoding="ascii", errors="replace") as handle:
            return "microsoft" in handle.read(256).lower()
    except OSError:
        return False


def _unescaped(word: str) -> str:
    return re.sub(r"\\([0-7]{3})", lambda match: chr(int(match.group(1), 8)), word)


def _windows_mounts(mounts: str) -> list[tuple[str, str]]:
    """``(what of Windows, where it is here)`` for each folder of Windows this WSL shows, in the order mounted."""
    found = []
    try:
        with open(mounts, encoding="utf-8", errors="replace") as handle:
            for line in handle:
                source, folder, kind, options = ([*line.split(" "), "", "", ""])[:4]
                named = _WINDOWS_FOLDER.search(options.replace(",", ";")) if kind == "9p" and "aname=drvfs" in options else None
                what = named.group(1) if named else _unescaped(source) if kind in ("drvfs", "9p", "virtiofs") else ""
                if re.match(r"[A-Za-z]:", what):
                    found.append((what, _unescaped(folder)))
    except OSError:
        return []
    return found


def drives(mounts: str = MOUNTS) -> dict[str, str]:
    """``{"c": "/mnt/c"}``: where this WSL shows the drives of Windows. The owner can move them (``/etc/wsl.conf``)."""
    found: dict[str, str] = {}
    for what, folder in _windows_mounts(mounts):
        if whole := _WHOLE_DRIVE.match(what):
            found.setdefault(whole.group(1).lower(), folder)
    return found


def on_windows_drive(path: str, mounts: str = MOUNTS) -> bool:
    """Whether *path* lies on a drive of Windows, as this WSL sees it."""
    real = os.path.realpath(path)
    return any(real == folder or real.startswith(folder.rstrip("/") + "/") for _what, folder in _windows_mounts(mounts))


def local_spelling(raw: str, *, wsl: bool | None = None, windows: bool | None = None, distro: str | None = None) -> str:
    """*raw* as this side writes it, or unchanged when it is no spelling of the other side.

    Under WSL ``C:\\x\\y`` and ``/C:/y`` (the path of a ``file:///C:/y`` address) become the folder where the drive
    is mounted, and ``\\\\wsl$\\<distro>\\home\\me`` and ``\\\\wsl.localhost\\<distro>\\…`` become ``/home/me``, for this
    distribution only: another one is :class:`OtherDistribution`. On Windows ``/mnt/c/x`` becomes ``C:\\x``."""
    if running_under_wsl() if wsl is None else wsl:
        share = _SHARE.fullmatch(raw)
        if share:
            if distro is None:
                from agents.core.env_config import env_str

                distro = env_str("WSL_DISTRO_NAME", "").strip()
            if not distro or share.group(1).lower() != distro.lower():
                raise OtherDistribution(share.group(1))
            return "/" + (share.group(2) or "").replace("\\", "/")
        drive = _DRIVE.fullmatch(raw)
        if drive:
            letter = drive.group(1).lower()
            folder = drives().get(letter, f"/mnt/{letter}").rstrip("/")
            return f"{folder}/{drive.group(2).replace(chr(92), '/')}".rstrip("/")
    elif os.name == "nt" if windows is None else windows:
        mounted = _MOUNTED.fullmatch(raw)
        if mounted:
            return f"{mounted.group(1).upper()}:\\" + (mounted.group(2) or "").replace("/", "\\")
    return raw


def windows_fonts(folder: str | os.PathLike[str], *, wsl: bool | None = None, mounts: str = MOUNTS) -> str | None:
    """A font configuration in *folder* that adds the fonts of Windows to those of this Linux, or None.

    A fresh WSL has a handful of fonts, so a page in Chinese or with emoji is a picture of empty boxes."""
    if not (running_under_wsl() if wsl is None else wsl):
        return None
    fonts = next((path for drive in drives(mounts).values()
                  if os.path.isdir(path := os.path.join(drive, "Windows", "Fonts"))), None)
    if fonts is None:
        return None
    path = os.path.join(folder, "nerva-fonts.conf")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write('<?xml version="1.0"?>\n<!DOCTYPE fontconfig SYSTEM "fonts.dtd">\n<fontconfig>\n'
                     '  <include ignore_missing="yes">/etc/fonts/fonts.conf</include>\n'
                     f"  <dir>{escape(fonts)}</dir>\n</fontconfig>\n")
    return path


__all__ = ["OtherDistribution", "drives", "local_spelling", "on_windows_drive", "running_under_wsl", "windows_fonts"]
