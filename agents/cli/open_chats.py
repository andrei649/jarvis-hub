"""H223 — which terminal chats are open on this computer, so that one that was killed can be found again.

``nerva chat -i`` keeps one small file of its own while it is open, beside the history
(``open_chats/``, owner-only): the hub, the conversation, how many messages waited, and the
process it belongs to. A chat that ends as it should removes it. A file whose process is gone is a
chat that did not: the next one offers its conversation. No word of a conversation is in it.

One file per chat, so two chats never write over each other. ``--no-history`` and
``NERVA_CHAT_HISTORY=off`` keep none.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import secrets
import socket
import threading
import time
from pathlib import Path
from typing import Any

FOLDER = "open_chats"
#: Chats that ended without closing are kept for the newest few only.
KEPT = 10
_LARGEST = 4096
_NAME = re.compile(r"[0-9a-f]{16}\.json\Z")
_SESSION_ID = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)


def _private(path: Path) -> None:
    if os.name == "nt":
        from agents.core.persistence.private_file import harden_private_file

        harden_private_file(path)


class OpenChat:
    """The file of one open chat. Nothing here ever stops a chat: a folder that cannot be written
    means only that a chat that is killed is not offered again."""

    def __init__(self, folder: Path, hub: str) -> None:
        from agents.core.exec_cache import _start_token

        self.folder, self.path = folder, folder / f"{secrets.token_hex(8)}.json"
        self.row: dict[str, Any] = {"hub": hub, "session": None, "waiting": 0, "host": socket.gethostname(),
                                    "pid": os.getpid(), "start": _start_token(os.getpid()), "at": time.time()}
        self._written: tuple[Any, ...] | None = None
        self._lock, self._over = threading.Lock(), False     # the keyboard and the running turn both write

    def note(self, session: str | None, waiting: int = 0) -> None:
        """The conversation this chat is in now, and how many messages wait here unsent."""
        with self._lock:
            if self._over or (session, waiting) == self._written:
                return
            self._written = (session, waiting)
            if session and _SESSION_ID.match(session):
                self._write(session, waiting)
            else:
                self._remove()                             # nothing to come back to

    def _write(self, session: str, waiting: int) -> None:
        self.row.update(session=session, waiting=waiting, at=time.time())
        temp = self.path.with_suffix(".tmp")
        try:
            self.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
            if self.folder.is_symlink() or self.folder.parent.is_symlink():
                return
            fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | _NOFOLLOW, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(self.row, handle)
                handle.flush()
                os.fsync(handle.fileno())                  # a power cut is a crash too
            _private(temp)
            os.replace(temp, self.path)
        except OSError:
            with contextlib.suppress(OSError):
                temp.unlink()

    def close(self) -> None:
        """The chat ended as it should; a turn that still runs behind it writes no file any more."""
        with self._lock:
            self._over = True
            self._remove()

    def _remove(self) -> None:
        with contextlib.suppress(OSError):
            self.path.unlink()


def _read(path: Path) -> dict[str, Any] | None:
    try:
        fd = os.open(path, os.O_RDONLY | _NOFOLLOW)
        with os.fdopen(fd, "rb") as handle:
            raw = handle.read(_LARGEST + 1)
        row = json.loads(raw) if len(raw) <= _LARGEST else None
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(row, dict) or type(row.get("pid")) is not int or not 0 < row["pid"] < 2**31:
        return None
    if not all(isinstance(row.get(key), str) for key in ("hub", "session", "host", "start")):
        return None
    if not _SESSION_ID.match(row["session"]) or type(row.get("at")) not in (int, float):
        return None
    waiting = row.get("waiting")
    row["waiting"] = waiting if type(waiting) is int and 0 < waiting < 10_000 else 0
    return row


def left_open(folder: Path, hub: str) -> list[dict[str, Any]]:
    """The chats of *hub* whose program is gone, newest first, one row per conversation. Each row
    names its files in ``paths``, for :func:`forget`. A chat of another computer that shares this
    folder is left alone: whether it still runs cannot be seen from here."""
    from agents.core.exec_cache import _pid_alive

    if folder.is_symlink():
        return []
    try:
        there = sorted(entry.name for entry in os.scandir(folder))
    except OSError:
        return []
    names = [name for name in there if _NAME.match(name)][:200]
    for name in there:                                     # killed in the middle of a write, a day ago or more
        if name.endswith(".tmp"):
            with contextlib.suppress(OSError):
                if time.time() - os.lstat(folder / name).st_mtime > 86_400:
                    os.unlink(folder / name)
    here, gone = socket.gethostname(), []
    for name in names:
        row = _read(folder / name)
        if row is None or row["host"] != here or _pid_alive(row["pid"], row["start"]):
            continue
        gone.append({**row, "paths": [folder / name]})
    gone.sort(key=lambda row: row["at"], reverse=True)
    forget(gone[KEPT:])
    found: dict[str, dict[str, Any]] = {}
    for row in gone[:KEPT]:
        if row["hub"] != hub:
            continue
        first = found.setdefault(row["session"], row)
        if first is not row:
            first["paths"] += row["paths"]
    return list(found.values())


def forget(rows: list[dict[str, Any]]) -> None:
    """These were offered, or their conversation is open again."""
    for row in rows:
        for path in row["paths"]:
            with contextlib.suppress(OSError):
                path.unlink()
