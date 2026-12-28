"""os_trash.py — put one file or folder in the trash of the computer the hub runs on (H142 · H184).

The Files page uses it for "move to trash" and for the file that a confirmed replace takes the
place of, so that neither loses anything: the owner takes it back from the trash, with the tools of
the system, until the trash is emptied. **It never deletes.** A place without a trash is refused with
the reason (:class:`TrashUnavailable`), and the caller changes nothing.

* **Linux and other Unix systems**: the freedesktop.org trash. The home trash
  (``$XDG_DATA_HOME/Trash``, else ``~/.local/share/Trash``) for a file on the same disk, else
  ``.Trash/<uid>`` or ``.Trash-<uid>`` at the top of the file's own disk. The file is renamed there,
  never copied, relative to the folder descriptor the caller checked.
* **Windows**: the Recycle Bin (``SHFileOperationW`` with ``FOF_ALLOWUNDO``). Windows deletes for good,
  without a word, what its bin cannot take, so a network or removable drive, a switched-off bin and a
  file larger than the bin are refused before the call.
* **macOS**: the Finder, through ``osascript`` with the path as an argument, never as script text.
"""
from __future__ import annotations

import contextlib
import errno
import os
import stat
import subprocess  # nosec B404 - one program of macOS, no shell
import sys
import time
import uuid
from pathlib import Path
from urllib.parse import quote

from agents.core.env_config import env_str

_DIR = (os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_CLOEXEC", 0))
_FINDER = ("on run argv", 'tell application "Finder" to delete (POSIX file (item 1 of argv) as alias)', "end run")


class TrashUnavailable(Exception):
    """This file cannot go to a trash here. The text says why; nothing was changed."""


class Trashed:
    """One thing in the trash. ``where`` names the place; :meth:`put_back` undoes the move at once,
    when the system lets the hub do it, and never over something that is there by now."""

    def __init__(self, where: str, back=None) -> None:
        self.where = where
        self._back = back

    def put_back(self) -> bool:
        return bool(self._back and self._back())


# ── freedesktop.org ────────────────────────────────────────────────────────────

def _home_trash() -> Path:
    base = env_str("XDG_DATA_HOME")
    return (Path(base) if base and Path(base).is_absolute() else Path.home() / ".local" / "share") / "Trash"


def _device_of_nearest(path: Path) -> int:
    for place in (path, *path.parents):
        with contextlib.suppress(OSError):
            return place.stat().st_dev
    raise TrashUnavailable("the trash of this account cannot be looked at")


def _mount_top(folder: Path) -> Path:
    top = folder
    while not os.path.ismount(top) and top != top.parent:
        top = top.parent
    return top


def _candidates(folder: Path) -> list[tuple[Path, Path | None]]:
    """The trash folders for something in *folder*, best first, each with the top its paths are written from."""
    uid = os.getuid()
    home = _home_trash()
    found: list[tuple[Path, Path | None]] = []
    if _device_of_nearest(home) == folder.stat().st_dev:
        found.append((home, None))
    top = _mount_top(folder)
    shared = top / ".Trash"
    with contextlib.suppress(OSError):
        info = shared.lstat()
        if stat.S_ISDIR(info.st_mode) and info.st_mode & stat.S_ISVTX:
            found.append((shared / str(uid), top))
    if home.is_relative_to(top) and found:
        return found            # the home trash is on this very disk: no second one is started at its top
    return [*found, (top / f".Trash-{uid}", top)]


def _own_folder(path: Path, *, parents: bool = False) -> int:
    """A descriptor on *path*, made when it is missing: a real folder of this account, never a link."""
    if parents:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with contextlib.suppress(FileExistsError):
        os.mkdir(path, 0o700)
    fd = os.open(path, _DIR)
    if os.fstat(fd).st_uid != os.getuid():
        os.close(fd)
        raise PermissionError(errno.EPERM, "the trash belongs to somebody else")
    return fd


def _freedesktop(dfd: int, name: str, folder: Path) -> Trashed:
    why: OSError | None = None
    for place, top in _candidates(folder):
        opened: list[int] = []
        try:
            opened.append(_own_folder(place, parents=top is None))
            opened.append(_own_folder(place / "files"))
            opened.append(_own_folder(place / "info"))
            return _into(dfd, name, folder, top, place, opened[1], opened[2])
        except OSError as exc:
            why = exc
        finally:
            for fd in opened:
                os.close(fd)
    raise TrashUnavailable("its disk has no trash that this account may use") from why


def _into(dfd: int, name: str, folder: Path, top: Path | None, place: Path, files: int, info: int) -> Trashed:
    original = folder / name
    written = original if top is None else original.relative_to(top)
    text = (f"[Trash Info]\nPath={quote(os.fsencode(str(written)))}\n"
            f"DeletionDate={time.strftime('%Y-%m-%dT%H:%M:%S')}\n").encode("ascii")
    # A name of its own keeps two things of one name apart. The info file is made first and alone (O_EXCL).
    stem, dot, suffix = name.rpartition(".")
    kept = name
    for _attempt in range(50):
        try:
            fd = os.open(f"{kept}.trashinfo", os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_CLOEXEC", 0),
                         0o600, dir_fd=info)
        except FileExistsError:
            pass
        except OSError as exc:
            if exc.errno != errno.ENAMETOOLONG:
                raise
        else:
            if not _there(kept, files):
                break
            os.close(fd)        # a file without its info: somebody else's leftover, never written over
            os.unlink(f"{kept}.trashinfo", dir_fd=info)
        mark = uuid.uuid4().hex[:8]
        kept = f"{stem[:80]}.{mark}.{suffix[:20]}" if dot and stem else f"{name[:80]}.{mark}"
        while len(os.fsencode(kept)) > 200:
            kept = mark
    else:
        raise OSError(errno.EEXIST, "no free name in the trash")
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(text)
        os.rename(name, kept, src_dir_fd=dfd, dst_dir_fd=files)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(f"{kept}.trashinfo", dir_fd=info)
        raise

    def back() -> bool:
        try:
            source, target = os.open(place / "files", _DIR), os.open(folder, _DIR)
        except OSError:
            return False
        try:
            if _there(name, target):
                return False
            os.rename(kept, name, src_dir_fd=source, dst_dir_fd=target)
            (place / "info" / f"{kept}.trashinfo").unlink(missing_ok=True)
            return True
        except OSError:
            return False
        finally:
            os.close(source)
            os.close(target)

    return Trashed(str(place / "files" / kept), back)


def _there(name: str, dir_fd: int) -> bool:
    try:
        os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
        return True
    except FileNotFoundError:
        return False


# ── Windows ────────────────────────────────────────────────────────────────────

def bin_refusal(*, fixed_drive: bool, switched_off: bool, size: int, room: int, path: str) -> str | None:
    """Why the Recycle Bin would not keep this, or None. *room* is what the bin may hold, in bytes."""
    if not fixed_drive:
        return "only a fixed drive of this computer has a Recycle Bin"
    if switched_off:
        return "the Recycle Bin of this drive is switched off"
    if size > room:
        return "it is larger than the Recycle Bin of this drive may hold"
    if len(path) > 259:
        return "its path is too long for the Recycle Bin"
    return None


def _bin_settings(drive: str, total: int) -> tuple[bool, int]:
    """``(switched off, room in bytes)`` of the bin of *drive*, as Explorer keeps them for this account."""
    import ctypes
    import winreg

    def read(hive: int, key: str, name: str) -> int | None:
        try:
            with winreg.OpenKey(hive, key) as opened:
                return int(winreg.QueryValueEx(opened, name)[0])
        except (OSError, TypeError, ValueError):
            return None

    policy = r"Software\Microsoft\Windows\CurrentVersion\Policies\Explorer"
    off = any(read(hive, policy, "NoRecycleFiles") for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE))
    volume = ctypes.create_unicode_buffer(64)
    room = None
    if ctypes.windll.kernel32.GetVolumeNameForVolumeMountPointW(drive, volume, 64):
        guid = volume.value.rstrip("\\").rpartition("Volume")[2]
        key = rf"Software\Microsoft\Windows\CurrentVersion\Explorer\BitBucket\Volume\{guid}"
        off = off or bool(read(winreg.HKEY_CURRENT_USER, key, "NukeOnDelete"))
        room = read(winreg.HKEY_CURRENT_USER, key, "MaxCapacity")
    # Windows starts a bin at about a twentieth of its drive; nothing larger than a hundredth is assumed to fit.
    return off, room * 1024 * 1024 if room is not None else total // 100


def _windows_refusal(path: Path, size: int) -> str | None:
    import ctypes
    import shutil

    drive = path.drive + "\\"
    fixed = len(path.drive) == 2 and ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(drive)) == 3
    off, room = _bin_settings(drive, shutil.disk_usage(drive).total) if fixed else (False, 0)
    return bin_refusal(fixed_drive=fixed, switched_off=off, size=size, room=room, path=str(path))


def _recycle(path: Path) -> Trashed:
    import ctypes
    from ctypes import wintypes as w

    class Operation(ctypes.Structure):
        _fields_ = [("hwnd", w.HWND), ("wFunc", w.UINT), ("pFrom", w.LPCWSTR), ("pTo", w.LPCWSTR),
                    ("fFlags", ctypes.c_ushort), ("fAnyOperationsAborted", w.BOOL),
                    ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", w.LPCWSTR)]

    # FO_DELETE; ALLOWUNDO, NOCONFIRMATION, SILENT and NOERRORUI. The list of paths ends in two NULs.
    listed = ctypes.create_unicode_buffer(str(path) + "\0")
    asked = Operation(None, 3, ctypes.cast(listed, w.LPCWSTR), None, 0x40 | 0x10 | 0x4 | 0x400, False, None, None)
    failed = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(asked))
    if failed or asked.fAnyOperationsAborted or os.path.lexists(path):
        raise TrashUnavailable("the Recycle Bin did not take it")
    return Trashed("the Recycle Bin")


# ── macOS ──────────────────────────────────────────────────────────────────────

def _finder(path: Path) -> Trashed:
    from agents.core.os_reveal import desktop_env

    argv = ["/usr/bin/osascript", *(part for line in _FINDER for part in ("-e", line)), str(path)]
    try:
        done = subprocess.run(argv, env=desktop_env(), stdin=subprocess.DEVNULL,  # nosec B603
                              capture_output=True, timeout=30, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        raise TrashUnavailable("the Finder did not answer; it needs somebody signed in at this Mac") from exc
    if done.returncode != 0 or os.path.lexists(path):
        raise TrashUnavailable("the Finder did not take it; it needs somebody signed in at this Mac")
    return Trashed("the Trash of this Mac")


# ── the two calls ──────────────────────────────────────────────────────────────

def _size_of(path: Path) -> int:
    """What the trash has to hold: a file's size, or all of a folder's."""
    if path.is_symlink() or not path.is_dir():
        return path.lstat().st_size
    total = 0
    for base, _folders, names in os.walk(path):
        for name in names:
            with contextlib.suppress(OSError):
                total += os.lstat(os.path.join(base, name)).st_size
    return total


def refusal(folder: Path, name: str) -> str | None:
    """Why *name* in *folder* could not go to a trash, or None. It changes nothing."""
    try:
        if os.name == "nt":
            return _windows_refusal(folder / name, _size_of(folder / name))
        if sys.platform == "darwin":
            return None if os.path.exists("/usr/bin/osascript") else "this Mac has no Finder to ask"
        for place, _top in _candidates(folder):
            near = next((p for p in (place / "files", place, *place.parents) if p.exists()), None)
            if near is not None and os.access(near, os.W_OK | os.X_OK):
                return None
    except TrashUnavailable as exc:
        return str(exc)
    except OSError:
        pass
    return "its disk has no trash that this account may use"


def trash(folder: Path, name: str, *, dir_fd: int | None = None) -> Trashed:
    """Put *name* of *folder* in the trash, or raise :class:`TrashUnavailable` with nothing changed.
    *dir_fd* is the caller's own descriptor on *folder*, so a swapped folder is not followed."""
    if os.name == "nt" or sys.platform == "darwin":
        why = refusal(folder, name)
        if why:
            raise TrashUnavailable(why)
        return _recycle(folder / name) if os.name == "nt" else _finder(folder / name)
    fd = os.dup(dir_fd) if dir_fd is not None else os.open(folder, _DIR)
    try:
        return _freedesktop(fd, name, folder)
    finally:
        os.close(fd)


__all__ = ["TrashUnavailable", "Trashed", "bin_refusal", "refusal", "trash"]
