"""windows_console.py: the pseudo-console of Windows 10 1809 and later, for :mod:`.pseudo_terminal` (H138, H185).

``subprocess`` cannot hand a program a pseudo-console, so the program is created here. What it writes is read by a
thread of its own, since the pipe of a console cannot be waited for in the hub's loop; another waits for its end and
then closes the console, which is what ends the reading. An older Windows has no such console: ``start`` raises
``OSError`` and the program runs on pipes instead. Importable everywhere, usable on Windows.
"""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import subprocess  # nosec B404 - only its quoting of a command line; nothing is started with it
import threading
import time
from collections import deque
from collections.abc import Mapping, Sequence
from functools import lru_cache
from typing import Any

from .pseudo_terminal import Attached, Terminal

_PSEUDOCONSOLE, _EXTENDED, _UNICODE_ENV, _USE_STD_HANDLES = 0x00020016, 0x00080000, 0x00000400, 0x00000100
_FOREVER = 0xFFFFFFFF
_CHUNK = 65_536
#: How many pieces may wait to be read, and how long the console may take to write the last of them.
_WAITING, _LAST_SECONDS = 16, 0.2


class _Coord(ctypes.Structure):
    _fields_ = (("X", ctypes.c_short), ("Y", ctypes.c_short))


class _Startup(ctypes.Structure):
    _fields_ = (("cb", ctypes.c_uint32), ("lpReserved", ctypes.c_wchar_p), ("lpDesktop", ctypes.c_wchar_p), ("lpTitle", ctypes.c_wchar_p),
                *((name, ctypes.c_uint32) for name in ("dwX", "dwY", "dwXSize", "dwYSize", "dwXCountChars", "dwYCountChars",
                                                       "dwFillAttribute", "dwFlags")),
                ("wShowWindow", ctypes.c_uint16), ("cbReserved2", ctypes.c_uint16), ("lpReserved2", ctypes.c_void_p),
                ("hStdInput", ctypes.c_void_p), ("hStdOutput", ctypes.c_void_p), ("hStdError", ctypes.c_void_p))


class _StartupEx(ctypes.Structure):
    _fields_ = (("StartupInfo", _Startup), ("lpAttributeList", ctypes.c_void_p))


class _Created(ctypes.Structure):
    _fields_ = (("hProcess", ctypes.c_void_p), ("hThread", ctypes.c_void_p), ("dwProcessId", ctypes.c_uint32), ("dwThreadId", ctypes.c_uint32))


@lru_cache(maxsize=1)
def _kernel() -> Any:
    k = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    handle, number, pointer = ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p
    if not hasattr(k, "CreatePseudoConsole"):
        raise OSError("this Windows has no pseudo-console")
    for name, answer, asked in (
            ("CreatePipe", ctypes.c_int, (pointer, pointer, pointer, number)),
            ("CreatePseudoConsole", ctypes.c_long, (_Coord, handle, handle, number, pointer)),
            ("ResizePseudoConsole", ctypes.c_long, (handle, _Coord)),
            ("ClosePseudoConsole", None, (handle,)),
            ("InitializeProcThreadAttributeList", ctypes.c_int, (pointer, number, number, pointer)),
            ("UpdateProcThreadAttribute", ctypes.c_int, (pointer, number, ctypes.c_size_t, handle, ctypes.c_size_t, pointer, pointer)),
            ("DeleteProcThreadAttributeList", None, (pointer,)),
            ("CreateProcessW", ctypes.c_int, (ctypes.c_wchar_p, pointer, pointer, pointer, ctypes.c_int, number, pointer,
                                              ctypes.c_wchar_p, pointer, pointer)),
            ("ReadFile", ctypes.c_int, (handle, pointer, number, pointer, pointer)),
            ("WriteFile", ctypes.c_int, (handle, pointer, number, pointer, pointer)),
            ("WaitForSingleObject", number, (handle, number)),
            ("GetExitCodeProcess", ctypes.c_int, (handle, pointer)),
            ("TerminateProcess", ctypes.c_int, (handle, number)),
            ("SetConsoleCtrlHandler", ctypes.c_int, (pointer, ctypes.c_int)),
            ("CloseHandle", ctypes.c_int, (handle,))):
        function = getattr(k, name)
        function.restype, function.argtypes = answer, asked
    return k


def _failed() -> OSError:
    """The last error, as Python tells it: a program that is missing is a ``FileNotFoundError``."""
    return ctypes.WinError(ctypes.get_last_error())  # type: ignore[attr-defined]


def _pipe(k: Any) -> tuple[ctypes.c_void_p, ctypes.c_void_p]:
    reads, writes = ctypes.c_void_p(), ctypes.c_void_p()
    if not k.CreatePipe(ctypes.byref(reads), ctypes.byref(writes), None, 0):
        raise _failed()
    return reads, writes


def _environment(env: Mapping[str, str]) -> Any:
    rows = sorted((f"{name}={value}" for name, value in env.items() if name and "\0" not in name + value), key=str.upper)
    return ctypes.create_unicode_buffer("\0".join(rows) + "\0")      # and the one a buffer ends with


class _Console(Terminal):
    def __init__(self, k: Any, console: ctypes.c_void_p, reads: ctypes.c_void_p, writes: ctypes.c_void_p) -> None:
        self._k, self._console, self._reads, self._writes = k, console, reads, writes
        self._lock = threading.Lock()                # of the two handles that are closed while they may be in use
        self._loop, self._came = asyncio.get_running_loop(), asyncio.Event()
        self._chunks: deque[bytes] = deque()
        self._room = threading.Semaphore(_WAITING)
        self._over, self._closed = False, False

    def listen(self) -> None:
        threading.Thread(target=self._listen, name="nerva-console-output", daemon=True).start()

    def _listen(self) -> None:
        buffer, count = ctypes.create_string_buffer(_CHUNK), ctypes.c_uint32()
        while self._k.ReadFile(self._reads, buffer, _CHUNK, ctypes.byref(count), None) and count.value:
            self._room.acquire()
            if self._closed:                         # nobody reads any more; the console must still be emptied
                self._room.release()
                continue
            self._chunks.append(buffer.raw[:count.value])
            self._tell()
        self._k.CloseHandle(self._reads)
        self._over = True
        self._tell()

    def _tell(self) -> None:
        with contextlib.suppress(RuntimeError):      # the loop has ended
            self._loop.call_soon_threadsafe(self._came.set)

    async def read(self, limit: int = _CHUNK) -> bytes:
        while True:
            self._came.clear()
            if self._chunks:
                self._room.release()
                return self._chunks.popleft()
            if self._over or self._closed:
                return b""
            await self._came.wait()

    def write(self, data: bytes) -> None:
        if data == b"\x04":
            data = b"\x1a\r"                         # the end of the input, as Windows says it
        data = data.replace(b"\r\n", b"\r").replace(b"\n", b"\r")     # a console ends a line with Enter alone
        done = ctypes.c_uint32()
        with self._lock:
            if self._writes is None or not self._k.WriteFile(self._writes, data, len(data), ctypes.byref(done), None):
                raise BrokenPipeError
        if done.value < len(data):
            raise BlockingIOError(done.value)

    def resize(self, cols: int, rows: int) -> None:
        with self._lock:
            if self._console is not None:
                self._k.ResizePseudoConsole(self._console, _Coord(cols, rows))

    def end(self) -> None:
        """The program has ended. What the console still holds is written out, and then the reading ends."""
        with self._lock:
            console, self._console = self._console, None
            writes, self._writes = self._writes, None
        if writes is not None:
            self._k.CloseHandle(writes)
        if console is not None:
            self._k.ClosePseudoConsole(console)

    def close(self) -> None:
        self._closed = True
        self._room.release()
        self._tell()


class _Process:
    def __init__(self, k: Any, handle: ctypes.c_void_p, pid: int, console: _Console) -> None:
        self._k, self._handle, self.pid, self._console = k, handle, pid, console
        self.returncode: int | None = None
        self._ended, self._loop = asyncio.Event(), asyncio.get_running_loop()
        self._lock = threading.Lock()
        threading.Thread(target=self._watch, name="nerva-console-program", daemon=True).start()

    def _watch(self) -> None:
        code = ctypes.c_uint32()
        self._k.WaitForSingleObject(self._handle, _FOREVER)
        self._k.GetExitCodeProcess(self._handle, ctypes.byref(code))
        with self._lock:
            handle, self._handle = self._handle, None
        self._k.CloseHandle(handle)
        self.returncode = code.value
        with contextlib.suppress(RuntimeError):
            self._loop.call_soon_threadsafe(self._ended.set)
        time.sleep(_LAST_SECONDS)
        self._console.end()

    async def wait(self) -> int:
        await self._ended.wait()
        return self.returncode if self.returncode is not None else -1

    def kill(self) -> None:
        with self._lock:
            if self._handle is None:
                raise ProcessLookupError
            self._k.TerminateProcess(self._handle, 1)


async def start(argv: Sequence[str], env: Mapping[str, str], cwd: str | None, cols: int, rows: int) -> Attached:
    """*argv* with a console of *cols* by *rows*. ``OSError`` when this computer has none to give."""
    k = _kernel()
    typed, writes = _pipe(k)
    try:
        reads, shown = _pipe(k)
    except OSError:
        k.CloseHandle(typed)
        k.CloseHandle(writes)
        raise
    console = ctypes.c_void_p()
    answer = k.CreatePseudoConsole(_Coord(cols, rows), typed, shown, 0, ctypes.byref(console))
    k.CloseHandle(typed)                             # the console has its own of both
    k.CloseHandle(shown)
    if answer < 0:
        k.CloseHandle(writes)
        k.CloseHandle(reads)
        raise OSError(f"no pseudo-console ({answer & 0xFFFFFFFF:#x})")
    terminal = _Console(k, console, reads, writes)
    terminal.listen()
    try:
        created = _create(k, argv, env, cwd, console)
    except BaseException:
        terminal.close()
        await asyncio.to_thread(terminal.end)
        raise
    k.CloseHandle(created.hThread)
    return Attached(_Process(k, ctypes.c_void_p(created.hProcess), created.dwProcessId, terminal), terminal)


def _create(k: Any, argv: Sequence[str], env: Mapping[str, str], cwd: str | None, console: ctypes.c_void_p) -> _Created:
    size = ctypes.c_size_t()
    k.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(size))
    attributes = ctypes.create_string_buffer(size.value)
    if not k.InitializeProcThreadAttributeList(attributes, 1, 0, ctypes.byref(size)):
        raise _failed()
    try:
        if not k.UpdateProcThreadAttribute(attributes, 0, _PSEUDOCONSOLE, console, ctypes.sizeof(ctypes.c_void_p), None, None):
            raise _failed()
        startup, created = _StartupEx(), _Created()
        startup.StartupInfo.cb = ctypes.sizeof(startup)
        # Without this the program would take over the hub's own output where that is not a console.
        startup.StartupInfo.dwFlags = _USE_STD_HANDLES
        startup.lpAttributeList = ctypes.cast(attributes, ctypes.c_void_p)
        command = ctypes.create_unicode_buffer(subprocess.list2cmdline(argv))
        k.SetConsoleCtrlHandler(None, False)         # a program inherits "ignore Ctrl+C" from who starts it
        if not k.CreateProcessW(None, command, None, None, False, _EXTENDED | _UNICODE_ENV, _environment(env), cwd,
                                ctypes.byref(startup), ctypes.byref(created)):
            raise _failed()
        return created
    finally:
        k.DeleteProcThreadAttributeList(attributes)


__all__ = ["start"]
