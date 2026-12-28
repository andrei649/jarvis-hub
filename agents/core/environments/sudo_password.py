"""The owner's `sudo` password for one approved command, typed in the terminal that approves it (H226).

A command such as ``sudo apt-get install jq`` on this computer waits for the owner like any other. The
hub has no terminal, so ``sudo`` cannot ask there and the command fails even once it is approved. This
module lets the owner hand the password over with the yes, for that one command and nothing else:

* it is asked for only when the command *is* ``sudo`` (never a shell or a script that starts one), on
  this computer, and the request came from no untrusted text;
* it is held in this process's memory, for :data:`KEEP_SECONDS` at most, bound to the exact request it
  was typed for, and it is used once. It is in no file, log, card, command line or conversation;
* it goes to the system's own ``sudo`` and to nothing named like it on a search path: the program must
  belong to root, carry the set-user-ID bit and be writable by nobody else;
* ``sudo`` fetches it through its askpass helper, so a command that turns out to need no password
  never finds it on its input, and a wrong password ends the command instead of asking again.

What a command may do is not decided here. The approval, the kernel and the floor of commands that
never run come first and are unchanged.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import os
import shutil
import stat
import tempfile
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from typing import Any

from agents.core.security.taint import is_tainted, is_untrusted_source

#: How long a typed password waits for its command. The yes follows it at once.
KEEP_SECONDS = 120.0
MAX_CHARS = 1024
_KEPT = 16
_SUDO_PATHS = ("/usr/bin/sudo", "/bin/sudo", "/usr/local/bin/sudo", "/run/wrappers/bin/sudo")
#: The options that leave `sudo` running one named command, and whether each takes a value. With any
#: other (a login shell, an edit, a password from its input) nothing is asked and nothing is added.
_OPTIONS = {"-u": True, "--user": True, "-g": True, "--group": True, "-H": False, "--set-home": False}


def _runs_one_command(argv: Sequence[str]) -> bool:
    if not argv or (argv[0] != "sudo" and argv[0] not in _SUDO_PATHS):
        return False
    words = list(argv[1:])
    while words and words[0].startswith("-"):
        word = words.pop(0)
        if word == "--":
            break
        name, joined, _ = word.partition("=")
        takes = _OPTIONS.get(name)
        if takes is None or (joined and not (takes and name.startswith("--"))):
            return False
        if takes and not joined:
            if not words:
                return False
            words.pop(0)
    return bool(words) and not words[0].startswith("-") and "=" not in words[0]


def system_sudo() -> str | None:
    """The system's own `sudo`, or None where there is none that only root can have put there."""
    if os.name != "posix":
        return None
    for path in _SUDO_PATHS:
        try:
            found = os.stat(path)
        except OSError:
            continue
        if (stat.S_ISREG(found.st_mode) and found.st_uid == 0 and found.st_mode & stat.S_ISUID
                and not found.st_mode & (stat.S_IWGRP | stat.S_IWOTH)):
            return path
    return None


def _request(task: Any) -> str:
    """The digest of exactly what this task was asked to run."""
    return hashlib.sha256(json.dumps([task.id, task.created_at, task.agent, task.payload],
                                     sort_keys=True, default=str).encode("utf-8")).hexdigest()


class SudoPasswords:
    """The passwords typed for requests that wait. *registry* answers the hub's named targets."""

    def __init__(self, registry: Callable[[], Any], *, clock: Callable[[], float] = time.monotonic) -> None:
        self._registry = registry
        self._clock = clock
        self._lock = threading.Lock()
        self._kept: dict[int, tuple[str, str, float]] = {}

    def __repr__(self) -> str:
        return f"<SudoPasswords {len(self._kept)}>"

    def asks(self, task: Any) -> bool:
        """Whether the owner may type a password for *task*."""
        payload = task.payload if isinstance(getattr(task, "payload", None), dict) else {}
        args = payload.get("args")
        if (task.kind != "toolrpc.terminal_run" or not isinstance(args, dict)
                or args.get("background_minutes") is not None
                or any(key in payload for key in ("kanban_child", "child_tree", "owner_terminal"))
                or is_tainted(payload) or is_untrusted_source(task.origin) or system_sudo() is None):
            return False
        from .execution import parse_argv

        argv, _refused = parse_argv(str(args.get("command") or ""))
        try:
            return bool(argv) and _runs_one_command(argv) and getattr(
                self._registry().snapshot(args.get("target")), "backend", "") == "local"
        except Exception:
            return False

    def keep(self, task: Any, password: str) -> None:
        """Hold *password* for *task* until it runs or :data:`KEEP_SECONDS` have passed."""
        if (not isinstance(password, str) or not 0 < len(password) <= MAX_CHARS
                or any(char in password for char in "\0\r\n")):
            raise ValueError("a password is one line")
        with self._lock:
            self._drop_old()
            if len(self._kept) >= _KEPT and task.id not in self._kept:
                raise ValueError("too many passwords wait for their commands")
            self._kept[task.id] = (password, _request(task), self._clock() + KEEP_SECONDS)
        timer = threading.Timer(KEEP_SECONDS + 1, self._sweep)      # none stays because nobody asked again
        timer.daemon = True
        timer.start()

    def take(self, task: Any) -> str | None:
        """The password for exactly this request, once."""
        with self._lock:
            self._drop_old()
            kept = self._kept.pop(getattr(task, "id", None), None)
        return kept[0] if kept is not None and kept[1] == _request(task) else None

    def forget(self, task_id: int) -> None:
        with self._lock:
            self._kept.pop(task_id, None)

    def _sweep(self) -> None:
        with self._lock:
            self._drop_old()

    def _drop_old(self) -> None:
        now = self._clock()
        for task_id in [key for key, kept in self._kept.items() if kept[2] <= now]:
            del self._kept[task_id]


def _hand_over(path: Path, password: str, ended: threading.Event) -> None:
    """Write *password* once to whoever opens the pipe, then take the pipe away."""
    while not ended.is_set():
        try:
            handle = os.open(path, os.O_WRONLY | os.O_NONBLOCK)
        except OSError as exc:
            if exc.errno != errno.ENXIO:           # ENXIO: nobody reads yet
                return
            ended.wait(0.02)
            continue
        with contextlib.suppress(OSError):
            path.unlink()                          # a second asking finds nothing, and sudo gives up
        try:
            os.write(handle, password.encode("utf-8") + b"\n")
        except OSError:
            pass
        finally:
            os.close(handle)
        return


@contextlib.contextmanager
def answering(argv: Sequence[str], password: str | None) -> Iterator[tuple[list[str], dict[str, str]]]:
    """*argv* as it is started, and what its environment gains, so that `sudo` can ask for *password*.

    The command stays the approved one: ``sudo`` becomes the system's own, ``-A`` tells it to ask
    through the helper, and ``-k`` to remember nothing: otherwise every `sudo` the hub starts in the
    next quarter of an hour would need no password either. Without a password, or for anything but one `sudo` command, nothing changes."""
    program = system_sudo() if password is not None and _runs_one_command(argv) else None
    if program is None:
        yield list(argv), {}
        return
    folder = Path(tempfile.mkdtemp(prefix="nerva-ask-"))      # 0700, this account's
    ended = threading.Event()
    helper, pipe = folder / "ask", folder / "answer"
    writer = threading.Thread(target=_hand_over, args=(pipe, password, ended), name="sudo-askpass", daemon=True)
    try:
        os.mkfifo(pipe, 0o600)
        helper.write_text('#!/bin/sh\nexec cat -- "${0%/*}/answer"\n', encoding="utf-8")
        helper.chmod(0o700)
        writer.start()
        yield [program, "-k", "-A", *argv[1:]], {"SUDO_ASKPASS": str(helper)}
    finally:
        ended.set()
        if writer.ident is not None:
            writer.join(2)
        shutil.rmtree(folder, ignore_errors=True)


__all__ = ["KEEP_SECONDS", "SudoPasswords", "answering", "system_sudo"]
