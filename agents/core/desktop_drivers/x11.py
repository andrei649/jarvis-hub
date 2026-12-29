"""x11.py: which window is in front, which one lies on top, and where the pointer is, on X11.

AT-SPI knows what a window contains, not how the windows lie on the screen, and a click at
a place goes to whichever window is on top there. libX11 is part of every X11 desktop, so
it is asked directly; each question opens and closes its own connection, because Xlib
connections must not be shared between threads.
"""

from __future__ import annotations

import contextlib
import ctypes
import ctypes.util
import functools
from collections.abc import Iterator
from types import SimpleNamespace

from agents.core.desktop_drivers.contract import DriverError

_ANY_TYPE = 0
_SUCCESS = 0
_VIEWABLE = 2
_INPUT_OUTPUT = 1
_CURRENT_TIME = 0
_REVERT_TO_PARENT = 2
_REDIRECT_AND_NOTIFY = (1 << 20) | (1 << 19)
_CLIENT_MESSAGE = 33

_ID = ctypes.c_ulong


class _Attributes(ctypes.Structure):
    """``XWindowAttributes``."""

    _fields_ = [
        ("x", ctypes.c_int), ("y", ctypes.c_int), ("width", ctypes.c_int), ("height", ctypes.c_int),
        ("border_width", ctypes.c_int), ("depth", ctypes.c_int), ("visual", ctypes.c_void_p), ("root", _ID),
        ("kind", ctypes.c_int), ("bit_gravity", ctypes.c_int), ("win_gravity", ctypes.c_int),
        ("backing_store", ctypes.c_int), ("backing_planes", _ID), ("backing_pixel", _ID),
        ("save_under", ctypes.c_int), ("colormap", _ID), ("map_installed", ctypes.c_int),
        ("map_state", ctypes.c_int), ("all_event_masks", ctypes.c_long), ("your_event_mask", ctypes.c_long),
        ("do_not_propagate_mask", ctypes.c_long), ("override_redirect", ctypes.c_int), ("screen", ctypes.c_void_p),
    ]


class _ClientMessage(ctypes.Structure):
    """``XClientMessageEvent``, padded to the size of ``XEvent``."""

    _fields_ = [
        ("type", ctypes.c_int), ("serial", _ID), ("send_event", ctypes.c_int), ("display", ctypes.c_void_p),
        ("window", _ID), ("message_type", _ID), ("format", ctypes.c_int), ("data", ctypes.c_long * 5),
        ("pad", ctypes.c_long * 24),
    ]


@functools.cache
def _xlib() -> ctypes.CDLL:
    lib = ctypes.CDLL(ctypes.util.find_library("X11") or "libX11.so.6")
    display, number, pointer = ctypes.c_void_p, ctypes.c_int, ctypes.POINTER
    for name, result, arguments in (
        ("XOpenDisplay", display, (ctypes.c_char_p,)),
        ("XCloseDisplay", number, (display,)),
        ("XDefaultRootWindow", _ID, (display,)),
        ("XInternAtom", _ID, (display, ctypes.c_char_p, number)),
        ("XGetWindowProperty", number, (
            display, _ID, _ID, ctypes.c_long, ctypes.c_long, number, _ID, pointer(_ID), pointer(number),
            pointer(_ID), pointer(_ID), pointer(ctypes.c_void_p))),
        ("XFree", number, (ctypes.c_void_p,)),
        ("XQueryTree", number, (display, _ID, pointer(_ID), pointer(_ID), pointer(pointer(_ID)),
                                pointer(ctypes.c_uint))),
        ("XGetWindowAttributes", number, (display, _ID, pointer(_Attributes))),
        ("XTranslateCoordinates", number, (display, _ID, _ID, number, number, pointer(number), pointer(number),
                                           pointer(_ID))),
        ("XQueryPointer", number, (display, _ID, pointer(_ID), pointer(_ID), pointer(number), pointer(number),
                                   pointer(number), pointer(number), pointer(ctypes.c_uint))),
        ("XGetInputFocus", number, (display, pointer(_ID), pointer(number))),
        ("XSetInputFocus", number, (display, _ID, number, _ID)),
        ("XRaiseWindow", number, (display, _ID)),
        ("XSendEvent", number, (display, _ID, number, ctypes.c_long, ctypes.c_void_p)),
        ("XSync", number, (display, number)),
        ("XKeysymToKeycode", ctypes.c_ubyte, (display, _ID)),
        ("XSetErrorHandler", ctypes.c_void_p, (ctypes.c_void_p,)),
    ):
        function = getattr(lib, name)
        function.restype, function.argtypes = result, arguments
    # A window may close between two questions. Xlib's own answer to that is to end the
    # whole program; here a failed question is just an empty answer.
    lib.XSetErrorHandler(ctypes.cast(_IGNORE_ERRORS, ctypes.c_void_p))
    return lib


_IGNORE_ERRORS = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)(lambda _display, _error: 0)


class _Screen:
    """One connection, for one question."""

    def __init__(self, lib: ctypes.CDLL, display: int) -> None:
        self._lib, self._display = lib, display
        self.root = lib.XDefaultRootWindow(display)

    def atom(self, name: str) -> int:
        return self._lib.XInternAtom(self._display, name.encode(), 0)

    def words(self, window: int, name: str) -> list[int]:
        """A property that holds numbers (or window ids)."""
        kind, size, count, rest = _ID(), ctypes.c_int(), _ID(), _ID()
        data = ctypes.c_void_p()
        failed = self._lib.XGetWindowProperty(self._display, window, self.atom(name), 0, 1024, 0, _ANY_TYPE,
                                              *map(ctypes.byref, (kind, size, count, rest, data)))
        if failed != _SUCCESS or not data.value:
            return []
        try:
            # 32-bit items arrive as C longs.
            return list(ctypes.cast(data, ctypes.POINTER(_ID))[:count.value]) if size.value == 32 else []
        finally:
            self._lib.XFree(data)

    def title(self, window: int) -> str:
        kind, size, count, rest = _ID(), ctypes.c_int(), _ID(), _ID()
        for name in ("_NET_WM_NAME", "WM_NAME"):
            data = ctypes.c_void_p()
            failed = self._lib.XGetWindowProperty(self._display, window, self.atom(name), 0, 1024, 0, _ANY_TYPE,
                                                  *map(ctypes.byref, (kind, size, count, rest, data)))
            if failed == _SUCCESS and data.value:
                try:
                    if size.value == 8 and count.value:
                        return ctypes.string_at(data, count.value).decode("utf-8", "replace")
                finally:
                    self._lib.XFree(data)
        return ""

    def keycode(self, keysym: int) -> int:
        return int(self._lib.XKeysymToKeycode(self._display, keysym))

    def owner(self, window: int) -> int:
        found = self.words(window, "_NET_WM_PID")
        return found[0] if found else 0

    def children(self, window: int) -> list[int]:
        """From the bottom of the pile to the top."""
        root, parent, count = _ID(), _ID(), ctypes.c_uint()
        rows = ctypes.POINTER(_ID)()
        if not self._lib.XQueryTree(self._display, window, *map(ctypes.byref, (root, parent, rows, count))):
            return []
        try:
            return list(rows[:count.value]) if rows else []
        finally:
            if rows:
                self._lib.XFree(rows)

    def box(self, window: int) -> tuple[int, int, int, int] | None:
        """Where a window that can be seen lies on the screen."""
        of = _Attributes()
        if (not self._lib.XGetWindowAttributes(self._display, window, ctypes.byref(of))
                or of.map_state != _VIEWABLE or of.kind != _INPUT_OUTPUT):
            return None
        x, y, child = ctypes.c_int(), ctypes.c_int(), _ID()
        self._lib.XTranslateCoordinates(self._display, window, self.root, 0, 0,
                                        *map(ctypes.byref, (x, y, child)))
        return x.value, y.value, of.width, of.height

    def client(self, window: int) -> int:
        """The program's own window inside the frame that a window manager puts around it."""
        if self.owner(window):
            return window
        for child in self.children(window):
            found = self.client(child)
            if found:
                return found
        return 0

    def upward(self, window: int) -> int:
        """The program's own window that *window* is a part of."""
        while window and window != self.root:
            if self.owner(window):
                return window
            root, parent, count = _ID(), _ID(), ctypes.c_uint()
            rows = ctypes.POINTER(_ID)()
            if not self._lib.XQueryTree(self._display, window, *map(ctypes.byref, (root, parent, rows, count))):
                return 0
            if rows:
                self._lib.XFree(rows)
            window = parent.value
        return 0

    def programs(self) -> list[int]:
        """Every window of a program: the window manager's list, or without one what is on screen."""
        listed = self.words(self.root, "_NET_CLIENT_LIST")
        if listed:
            return listed
        found = [self.client(top) for top in self.children(self.root) if self.box(top) and not self.is_popup(top)]
        return [window for window in found if window]

    def is_popup(self, window: int) -> bool:
        """A menu or a list: put on the screen past the window manager."""
        of = _Attributes()
        return bool(self._lib.XGetWindowAttributes(self._display, window, ctypes.byref(of)) and of.override_redirect)

    def top_at(self, x: int, y: int) -> int:
        for window in reversed(self.children(self.root)):
            box = self.box(window)
            if box and box[0] <= x < box[0] + box[2] and box[1] <= y < box[1] + box[3]:
                return self.client(window) or window
        return 0

    def front(self) -> int:
        active = self.words(self.root, "_NET_ACTIVE_WINDOW")
        if active and active[0]:
            return active[0]
        focused, revert = _ID(), ctypes.c_int()
        self._lib.XGetInputFocus(self._display, ctypes.byref(focused), ctypes.byref(revert))
        return self.upward(focused.value) if focused.value > 1 else 0            # 0 and 1: nothing, or the pointer's

    def pointer(self) -> tuple[int, int] | None:
        root, child, mask = _ID(), _ID(), ctypes.c_uint()
        numbers = [ctypes.c_int() for _ in range(4)]
        if not self._lib.XQueryPointer(self._display, self.root, *map(ctypes.byref, (root, child, *numbers, mask))):
            return None
        return numbers[0].value, numbers[1].value

    def raise_to_front(self, window: int) -> None:
        if self.words(self.root, "_NET_SUPPORTING_WM_CHECK"):
            message = _ClientMessage(type=_CLIENT_MESSAGE, window=window, message_type=self.atom("_NET_ACTIVE_WINDOW"),
                                     format=32)
            message.data[0] = 2                                                  # asked for by a person's tool
            self._lib.XSendEvent(self._display, self.root, 0, _REDIRECT_AND_NOTIFY, ctypes.byref(message))
        else:
            self._lib.XRaiseWindow(self._display, window)
            self._lib.XSetInputFocus(self._display, window, _REVERT_TO_PARENT, _CURRENT_TIME)
        self._lib.XSync(self._display, 0)


@contextlib.contextmanager
def screen() -> Iterator[_Screen]:
    try:
        lib = _xlib()
    except OSError as exc:
        raise DriverError("x11_unavailable") from exc
    display = lib.XOpenDisplay(None)
    if not display:
        raise DriverError("x11_unavailable")
    try:
        yield _Screen(lib, display)
    finally:
        lib.XCloseDisplay(display)


def state() -> SimpleNamespace:
    """``front`` (a window), ``owner`` (its process) and ``pointer``."""
    with screen() as now:
        front = now.front()
        return SimpleNamespace(front=front, owner=now.owner(front) if front else 0, pointer=now.pointer())


__all__ = ["screen", "state"]
