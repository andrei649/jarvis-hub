"""windows_input.py: the pointer and the front of the screen on Windows, through user32.

Standard library only. pywinauto offers these too, but its clicks bring a window forward
by themselves and wait for the double-click time between two presses, and neither is what
a step says. Importable anywhere: user32 is loaded by the first call that needs it.
"""

from __future__ import annotations

import ctypes
import functools
import ntpath
from types import SimpleNamespace
from typing import Any

from agents.core.desktop_drivers.contract import DriverError

_FLAGS = {"left": (0x0002, 0x0004), "right": (0x0008, 0x0010), "middle": (0x0020, 0x0040)}
_MOUSE_MOVED = 0x0001
_BUTTONS_SWAPPED = 23
_VIRTUAL_SCREEN = (76, 77, 78, 79)                    # left, top, width, height
_RESTORE = 9
_ROOT, _ROOT_OWNER = 2, 3
_QUERY_LIMITED = 0x1000


@functools.cache
def _api() -> SimpleNamespace:
    from ctypes import wintypes

    user32, kernel32 = ctypes.WinDLL("user32"), ctypes.WinDLL("kernel32")     # type: ignore[attr-defined]
    handle, number, dword = wintypes.HWND, ctypes.c_int, wintypes.DWORD
    # A window handle is a pointer: without the types ctypes would cut it to 32 bits.
    for library, name, result, arguments in (
        (user32, "GetForegroundWindow", handle, ()),
        (user32, "GetCursorPos", wintypes.BOOL, (ctypes.POINTER(wintypes.POINT),)),
        (user32, "SetCursorPos", wintypes.BOOL, (number, number)),
        (user32, "mouse_event", None, (dword, dword, dword, dword, ctypes.c_size_t)),
        (user32, "GetSystemMetrics", number, (number,)),
        (user32, "WindowFromPoint", handle, (wintypes.POINT,)),
        (user32, "GetAncestor", handle, (handle, wintypes.UINT)),
        (user32, "GetWindowThreadProcessId", dword, (handle, ctypes.POINTER(dword))),
        (user32, "IsIconic", wintypes.BOOL, (handle,)),
        (user32, "ShowWindow", wintypes.BOOL, (handle, number)),
        (user32, "BringWindowToTop", wintypes.BOOL, (handle,)),
        (user32, "SetForegroundWindow", wintypes.BOOL, (handle,)),
        (user32, "AttachThreadInput", wintypes.BOOL, (dword, dword, wintypes.BOOL)),
        (user32, "PeekMessageW", wintypes.BOOL,
         (ctypes.POINTER(wintypes.MSG), handle, wintypes.UINT, wintypes.UINT, wintypes.UINT)),
        (user32, "keybd_event", None, (wintypes.BYTE, wintypes.BYTE, dword, ctypes.c_size_t)),
        (user32, "LockWorkStation", wintypes.BOOL, ()),
        (user32, "PostMessageW", wintypes.BOOL, (handle, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)),
        (kernel32, "GetSystemDirectoryW", wintypes.UINT, (wintypes.LPWSTR, wintypes.UINT)),
        (kernel32, "GetCurrentThreadId", dword, ()),
        (kernel32, "OpenProcess", wintypes.HANDLE, (dword, wintypes.BOOL, dword)),
        (kernel32, "CloseHandle", wintypes.BOOL, (wintypes.HANDLE,)),
        (kernel32, "QueryFullProcessImageNameW", wintypes.BOOL,
         (wintypes.HANDLE, dword, wintypes.LPWSTR, ctypes.POINTER(dword))),
    ):
        function = getattr(library, name)
        function.restype, function.argtypes = result, arguments
    return SimpleNamespace(user32=user32, kernel32=kernel32, types=wintypes)


def front() -> int:
    return int(_api().user32.GetForegroundWindow() or 0)


def owner_of(hwnd: int) -> int:
    """The process a window belongs to."""
    pid = _api().types.DWORD(0)
    _api().user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)


def program_name(pid: int) -> str:
    """The name of the program's file, never its path."""
    api = _api()
    process = api.kernel32.OpenProcess(_QUERY_LIMITED, False, pid)
    if not process:
        return ""
    try:
        size = api.types.DWORD(32_768)
        buffer = ctypes.create_unicode_buffer(size.value)
        if not api.kernel32.QueryFullProcessImageNameW(process, 0, buffer, ctypes.byref(size)):
            return ""
        return ntpath.splitext(ntpath.basename(buffer.value))[0]
    finally:
        api.kernel32.CloseHandle(process)


def pointer() -> tuple[int, int] | None:
    at = _api().types.POINT()
    return (int(at.x), int(at.y)) if _api().user32.GetCursorPos(ctypes.byref(at)) else None


def on_screen(x: int, y: int) -> bool:
    left, top, width, height = (_api().user32.GetSystemMetrics(which) for which in _VIRTUAL_SCREEN)
    return left <= x < left + width and top <= y < top + height


def window_at(x: int, y: int) -> int:
    """The window that lies on top at this place."""
    api = _api()
    return int(api.user32.GetAncestor(api.user32.WindowFromPoint(api.types.POINT(x, y)), _ROOT) or 0)


def is_front(hwnd: int) -> bool:
    """In front itself, or through a dialog of its own."""
    now = front()
    return bool(now) and hwnd in (now, int(_api().user32.GetAncestor(now, _ROOT_OWNER) or 0))


def bring_front(hwnd: int) -> None:
    """Ask Windows for the front. It refuses programs that do not have it, except the ones
    that share their input with the program that does. The caller looks whether it worked."""
    api = _api()
    if api.user32.IsIconic(hwnd):
        api.user32.ShowWindow(hwnd, _RESTORE)
    if api.user32.SetForegroundWindow(hwnd) and front() == hwnd:
        return
    api.user32.PeekMessageW(ctypes.byref(api.types.MSG()), None, 0, 0, 0)     # gives this thread an input queue
    mine, theirs = api.kernel32.GetCurrentThreadId(), api.user32.GetWindowThreadProcessId(front(), None)
    joined = bool(theirs) and theirs != mine and api.user32.AttachThreadInput(mine, theirs, True)
    try:
        api.user32.BringWindowToTop(hwnd)
        api.user32.SetForegroundWindow(hwnd)
    finally:
        if joined:
            api.user32.AttachThreadInput(mine, theirs, False)


class WindowsMouse:
    """The three primitives :mod:`pointer` needs."""

    @staticmethod
    def _send(flag: int) -> None:
        _api().user32.mouse_event(flag, 0, 0, 0, 0)

    @staticmethod
    def _button(name: str) -> tuple[int, int]:
        if _api().user32.GetSystemMetrics(_BUTTONS_SWAPPED):
            name = {"left": "right", "right": "left"}.get(name, name)
        return _FLAGS[name]

    def move(self, x: int, y: int) -> None:
        if not _api().user32.SetCursorPos(int(x), int(y)):
            raise DriverError("pointer_refused")           # a locked screen, or a question of Windows itself
        self._send(_MOUSE_MOVED)

    def press(self, button: str, count: int) -> None:      # noqa: ARG002 - Windows counts by itself
        self._send(self._button(button)[0])

    def release(self, button: str, count: int) -> None:    # noqa: ARG002
        self._send(self._button(button)[1])


def key_of(hwnd: Any) -> str:
    return format(int(hwnd or 0), "x")


__all__ = ["WindowsMouse", "bring_front", "front", "is_front", "key_of", "on_screen", "owner_of", "pointer",
           "program_name", "window_at"]
