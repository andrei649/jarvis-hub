"""pseudo_terminal.py: a program that finds a terminal around it, with a size that can change (H138, H185).

:func:`spawner` answers what ``LocalHostTransport`` takes as its ``spawn``: a start with the same arguments, whose
program has a pseudo-terminal as its output and as its controlling terminal. So Ctrl+C reaches the program that
stands in front, a new size reaches it as SIGWINCH, and it writes its lines as they come instead of in blocks.

Its standard input is the terminal only when *typed*; otherwise it is empty (``/dev/null``), so a program that
nobody may type into reads the end of its input instead of waiting for it. On Windows the console of a program is
one piece, so there the hub alone keeps what is typed away (:meth:`Terminal.write` is not called).

Where the computer gives no terminal, the program runs on pipes: its output comes and it can be typed into,
but it has no size and no Ctrl+C (:attr:`Terminal.real` says which it is).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import shutil
import sys
from collections.abc import Awaitable, Callable
from typing import Any

logger = logging.getLogger("jarvis.pseudo_terminal")

#: What the pane draws: the colours of xterm. It says nothing of itself that a program could ask back for.
TERM = {"TERM": "xterm-256color", "COLORTERM": "truecolor"}
COLS, ROWS = (20, 400), (5, 200)
#: The program that makes the terminal the controlling one, and then becomes the command. A ``preexec_fn`` would do
#: the same between fork and exec of a process with threads, where it can hang. Python ignores two signals that a
#: command expects to end it, and an ignored signal stays ignored in what is started.
_TAKE = ("import fcntl,os,signal,sys,termios\n"
         "fcntl.ioctl(1, termios.TIOCSCTTY, 0)\n"
         "for name in ('SIGPIPE', 'SIGXFSZ'):\n"
         "    if hasattr(signal, name): signal.signal(getattr(signal, name), signal.SIG_DFL)\n"
         "os.execvpe(sys.argv[1], sys.argv[1:], os.environ)\n")
_CHUNK = 65_536


def bounded(cols: int, rows: int) -> tuple[int, int]:
    return max(COLS[0], min(int(cols), COLS[1])), max(ROWS[0], min(int(rows), ROWS[1]))


class Terminal:
    """The terminal of one program: what it wrote, what is typed, its size."""

    #: Whether it is a terminal. False: pipes.
    real = True

    async def read(self, limit: int = _CHUNK) -> bytes:
        raise NotImplementedError

    def write(self, data: bytes) -> None:
        raise NotImplementedError

    def resize(self, cols: int, rows: int) -> None:
        """Tell the program its new size."""

    def echoes(self) -> bool:
        """Whether the program shows what is typed. It does not while it asks for a password."""
        return True

    def close(self) -> None:
        """Let go of it, once the program and what it wrote are at their end."""


class Attached:
    """A process and its terminal, as the programs of the hub are kept: ``stdout`` is what the terminal shows."""

    def __init__(self, process: Any, terminal: Terminal) -> None:
        self._process, self.stdout, self.terminal = process, terminal, terminal

    @property
    def pid(self) -> int:
        return self._process.pid

    @property
    def returncode(self) -> int | None:
        return self._process.returncode

    async def wait(self) -> int:
        return await self._process.wait()

    def kill(self) -> None:
        self._process.kill()


class _Posix(Terminal):
    def __init__(self, master: int) -> None:
        self._master = master
        os.set_blocking(master, False)

    async def read(self, limit: int = _CHUNK) -> bytes:
        loop = asyncio.get_running_loop()
        while self._master >= 0:
            try:
                return os.read(self._master, limit)
            except BlockingIOError:
                pass
            except OSError:                       # EIO: nobody has the other end any more
                return b""
            ready = loop.create_future()
            loop.add_reader(self._master, lambda ready=ready: ready.done() or ready.set_result(None))
            try:
                await ready
            finally:
                if self._master >= 0:
                    loop.remove_reader(self._master)
        return b""

    def write(self, data: bytes) -> None:
        """At most what the program has room for: its terminal holds a few thousand bytes nobody read yet."""
        if self._master < 0:
            raise BrokenPipeError
        sent = os.write(self._master, data)
        if sent < len(data):
            raise BlockingIOError(sent)

    def resize(self, cols: int, rows: int) -> None:
        if self._master >= 0:
            _set_size(self._master, cols, rows)

    def echoes(self) -> bool:
        import termios

        try:
            local = termios.tcgetattr(self._master)[3]
            return bool(local & termios.ECHO) or not local & termios.ICANON      # the second draws what is typed itself
        except (termios.error, OSError, ValueError):
            return True

    def close(self) -> None:
        master, self._master = self._master, -1
        if master >= 0:
            with contextlib.suppress(Exception):
                asyncio.get_running_loop().remove_reader(master)
            os.close(master)


def _set_size(descriptor: int, cols: int, rows: int) -> None:
    import fcntl
    import struct
    import termios

    with contextlib.suppress(OSError):
        fcntl.ioctl(descriptor, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))


class _Pipes(Terminal):
    real = False

    def __init__(self, process: Any) -> None:
        self._process = process

    async def read(self, limit: int = _CHUNK) -> bytes:
        return await self._process.stdout.read(limit)

    def write(self, data: bytes) -> None:
        if self._process.stdin is None or self._process.stdin.is_closing():
            raise BrokenPipeError
        if data == b"\x04":
            self._process.stdin.close()          # the end of the input, as Ctrl+D says it in a terminal
        else:
            self._process.stdin.write(data.replace(b"\r", b"\n"))       # a terminal does this to the Enter key

    def close(self) -> None:
        if self._process.stdin is not None:
            with contextlib.suppress(Exception):
                self._process.stdin.close()


def _environment(env: dict[str, str]) -> dict[str, str]:
    """The size is the terminal's to say, and changes: a fixed one would be believed over it."""
    return {**{name: value for name, value in env.items() if name.upper() not in ("COLUMNS", "LINES")}, **TERM}


def spawner(cols: int, rows: int, *, typed: bool, opened: Callable[[Terminal], None]) -> Callable[..., Awaitable[Attached]]:
    """A ``spawn`` whose program has a terminal of *cols* by *rows*. *opened* is told the terminal, also of a
    program that is refused afterwards, so that its owner can always let go of it."""

    async def spawn(*argv: str, stdin: Any = None, stdout: Any = None, stderr: Any = None, env: dict[str, str] | None = None,
                    cwd: str | None = None, **more: Any) -> Attached:
        env = _environment(env if env is not None else dict(os.environ))
        if os.name == "nt":
            started = await _windows(argv, env, cwd, cols, rows)
        else:
            started = await _posix(argv, env, cwd, cols, rows, typed, more)
        if started is None:
            process = await asyncio.create_subprocess_exec(
                *argv, stdin=asyncio.subprocess.PIPE if typed else asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT, env=env, cwd=cwd, **more)
            started = Attached(process, _Pipes(process))
        opened(started.terminal)
        return started

    return spawn


async def _posix(argv: tuple[str, ...], env: dict[str, str], cwd: str | None, cols: int, rows: int, typed: bool,
                 more: dict[str, Any]) -> Attached | None:
    # The command is looked for here, so that one that is missing is refused as it is without a terminal.
    name = os.path.join(cwd or "", argv[0]) if os.path.dirname(argv[0]) else argv[0]
    if shutil.which(name, path=env.get("PATH", os.defpath)) is None:
        raise (PermissionError if os.path.isfile(name) else FileNotFoundError)(argv[0])
    try:
        master, slave = os.openpty()
    except OSError:
        logger.warning("this computer gave no terminal, so a program runs without one", exc_info=True)
        return None
    try:
        _set_size(slave, cols, rows)
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-I", "-S", "-c", _TAKE, *argv, stdin=slave if typed else asyncio.subprocess.DEVNULL,
            stdout=slave, stderr=slave, env=env, cwd=cwd, **{**more, "start_new_session": True})
    except BaseException:
        os.close(master)
        raise
    finally:
        os.close(slave)
    return Attached(process, _Posix(master))


async def _windows(argv: tuple[str, ...], env: dict[str, str], cwd: str | None, cols: int, rows: int) -> Attached | None:
    from . import windows_console

    try:
        return await windows_console.start(argv, env, cwd, cols, rows)
    except (FileNotFoundError, PermissionError):
        raise
    except OSError:
        logger.warning("this computer gave no console, so a program runs without one", exc_info=True)
        return None


__all__ = ["COLS", "ROWS", "TERM", "Attached", "Terminal", "bounded", "spawner"]
