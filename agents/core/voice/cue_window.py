"""H222 — the small window that says a microphone is open.

The hub starts this file as a program of its own (:mod:`agents.core.voice.cue`), so no page and no
app window has to be open or awake for it. It imports nothing of Nerva and opens no network. It reads
one JSON line for each state on its input, ``{"n": 3, "state": "listening", "who": ""}``, and answers
each with ``{"n": 3, "shown": true}`` once the system says that the window is on the screen. It ends
when its input ends, so it never outlives the hub. A window that cannot be made is one line,
``{"failed": "no_display"}``.

The window cannot be clicked and takes no focus. It is drawn with tkinter; on Linux, where Python often
comes without it, with the X library itself.
"""
from __future__ import annotations

import ctypes
import json
import locale
import os
import queue
import sys
import threading
import time
import unicodedata

TITLE = "Nerva microphone"
TICK_S = 0.1
#: How often the window is put in front again: another program may have come over it.
RAISE_S = 0.5
MARGIN_RIGHT, MARGIN_BOTTOM = 16, 56        # above a task bar
BACK, INK, RED = "#1b1b1f", "#ffffff", "#ff4d4d"
TEXTS = {
    "en": {"listening": "Nerva is listening", "armed": "Microphone open: Nerva waits for its wake word",
           "page": "Microphone open: a Nerva page uses it"},
    "ro": {"listening": "Nerva ascultă", "armed": "Microfon deschis: Nerva așteaptă cuvântul de trezire",
           "page": "Microfon deschis: îl folosește o pagină Nerva"},
}


class CannotShow(Exception):
    """No window can be made here; the text is the reason's code."""


def text_for(state: str, who: str = "", language: str = "en") -> str:
    said = TEXTS[language].get(state) or TEXTS[language]["armed"]
    return f"{said} ({who[:40]})" if who else said


def without_accents(text: str) -> str:
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()


def language(told: str = "") -> str:
    """Romanian on a Romanian system, else English, as the tray of the desktop app. *told* is what the
    hub's environment says: a minimal system names its language and does not have its locale installed."""
    try:
        locale.setlocale(locale.LC_CTYPE, "")
        found = locale.getlocale(locale.LC_CTYPE)[0] or ""
    except (locale.Error, ValueError):
        found = ""
    return "ro" if any(name.lower().replace("-", "_").startswith(("ro_", "romanian")) or name.lower() == "ro"
                       for name in (told, found)) else "en"


class _Monitor(ctypes.Structure):                   # XineramaScreenInfo
    _fields_ = [("number", ctypes.c_int), ("x", ctypes.c_short), ("y", ctypes.c_short), ("width", ctypes.c_short),
                ("height", ctypes.c_short)]


class Monitors:
    """Where the first monitor of an X desktop ends, asked each time. X itself knows only the rectangle around
    all of them, whose corner may be on none, and keeps the one it started with."""

    def __init__(self) -> None:
        self._display = None
        if not sys.platform.startswith("linux"):
            return                                  # there the screen's size is that of the main monitor
        try:
            x, self._lib = ctypes.CDLL("libX11.so.6"), ctypes.CDLL("libXinerama.so.1")
        except OSError:
            return
        x.XOpenDisplay.restype, x.XOpenDisplay.argtypes = ctypes.c_void_p, [ctypes.c_char_p]
        x.XFree.argtypes = [ctypes.c_void_p]
        self._lib.XineramaQueryScreens.restype = ctypes.POINTER(_Monitor)
        self._lib.XineramaQueryScreens.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)]
        self._free, self._display = x.XFree, x.XOpenDisplay(None)

    def corner(self, width: int, height: int) -> tuple[int, int]:
        """The right and the lower edge; *width* and *height* where nothing tells the monitors."""
        count = ctypes.c_int()
        found = self._lib.XineramaQueryScreens(self._display, ctypes.byref(count)) if self._display else None
        if not found:
            return width, height
        if count.value:                             # the owner's main monitor comes first
            width, height = found[0].x + found[0].width, found[0].y + found[0].height
        self._free(found)
        return width, height


class TkWindow:
    def __init__(self) -> None:
        import tkinter
        import tkinter.font

        try:
            root = tkinter.Tk(className="Nerva")
        except tkinter.TclError as exc:
            raise CannotShow("no_display") from exc
        self._root, self._monitors = root, Monitors()
        if sys.platform == "darwin":        # a borderless window that takes no focus has its own name there
            root.tk.call("::tk::unsupported::MacWindowStyle", "style", root._w, "help", "noActivates")
        else:
            root.overrideredirect(True)
        root.attributes("-topmost", True)
        root.configure(background=BACK)
        mark = tkinter.Canvas(root, width=13, height=13, bg=BACK, highlightthickness=0)     # no letter: a font may lack it
        mark.create_oval(1, 1, 12, 12, fill=RED, outline=RED)
        mark.pack(side="left", padx=(10, 6), pady=6)
        self._font = tkinter.font.Font(root=root, size=10)
        self._label = tkinter.Label(root, fg=INK, bg=BACK, font=self._font)
        self._label.pack(side="left", padx=(0, 12), pady=5)

    def show(self, text: str) -> bool:
        if any(self._font.measure(letter) == 0 for letter in text):      # a Tk without scalable fonts leaves them out
            text = without_accents(text)
        self._root.title(f"{TITLE}: {text}")
        self._label.configure(text=text)
        self._root.update_idletasks()
        width, height = self._root.winfo_reqwidth(), self._root.winfo_reqheight()
        right, bottom = self._monitors.corner(self._root.winfo_screenwidth(), self._root.winfo_screenheight())
        left, top = max(0, right - width - MARGIN_RIGHT), max(0, bottom - height - MARGIN_BOTTOM)
        self._root.geometry(f"{width}x{height}+{left}+{top}")
        self.front()
        self._root.update()
        return bool(self._root.winfo_viewable())

    def front(self) -> None:
        self._root.attributes("-topmost", True)
        self._root.lift()

    def tick(self) -> None:
        self._root.update()


class _Attributes(ctypes.Structure):                # XSetWindowAttributes
    _fields_ = [("background_pixmap", ctypes.c_ulong), ("background_pixel", ctypes.c_ulong),
                ("border_pixmap", ctypes.c_ulong), ("border_pixel", ctypes.c_ulong), ("bit_gravity", ctypes.c_int),
                ("win_gravity", ctypes.c_int), ("backing_store", ctypes.c_int), ("backing_planes", ctypes.c_ulong),
                ("backing_pixel", ctypes.c_ulong), ("save_under", ctypes.c_int), ("event_mask", ctypes.c_long),
                ("do_not_propagate_mask", ctypes.c_long), ("override_redirect", ctypes.c_int),
                ("colormap", ctypes.c_ulong), ("cursor", ctypes.c_ulong)]


class _Color(ctypes.Structure):                     # XColor
    _fields_ = [("pixel", ctypes.c_ulong), ("red", ctypes.c_ushort), ("green", ctypes.c_ushort),
                ("blue", ctypes.c_ushort), ("flags", ctypes.c_char), ("pad", ctypes.c_char)]


class _Font(ctypes.Structure):                      # the head of XFontStruct
    _fields_ = [("ext_data", ctypes.c_void_p), ("fid", ctypes.c_ulong)]


class _Seen(ctypes.Structure):                      # XWindowAttributes
    _fields_ = [("x", ctypes.c_int), ("y", ctypes.c_int), ("width", ctypes.c_int), ("height", ctypes.c_int),
                ("border_width", ctypes.c_int), ("depth", ctypes.c_int), ("visual", ctypes.c_void_p),
                ("root", ctypes.c_ulong), ("c_class", ctypes.c_int), ("bit_gravity", ctypes.c_int),
                ("win_gravity", ctypes.c_int), ("backing_store", ctypes.c_int), ("backing_planes", ctypes.c_ulong),
                ("backing_pixel", ctypes.c_ulong), ("save_under", ctypes.c_int), ("colormap", ctypes.c_ulong),
                ("map_installed", ctypes.c_int), ("map_state", ctypes.c_int), ("all_event_masks", ctypes.c_long),
                ("your_event_mask", ctypes.c_long), ("do_not_propagate_mask", ctypes.c_long),
                ("override_redirect", ctypes.c_int), ("screen", ctypes.c_void_p)]


_OVERRIDE_REDIRECT, _IS_VIEWABLE, _CIRCLE = 1 << 9, 2, 360 * 64
_FONTS = (b"10x20", b"9x15bold", b"fixed")          # the X server's own; none of them is a file here


class XWindow:
    """The same window with the X library alone. Its fonts have no Romanian letters, so ``ă`` is ``a``."""

    def __init__(self) -> None:
        try:
            x = ctypes.CDLL("libX11.so.6")
        except OSError as exc:
            raise CannotShow("no_tkinter") from exc
        display, xid, integer, text = ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_char_p
        for name, result, takes in (
            ("XOpenDisplay", display, [text]), ("XDefaultScreen", integer, [display]),
            ("XDefaultRootWindow", xid, [display]), ("XDefaultColormap", xid, [display, integer]),
            ("XDisplayWidth", integer, [display, integer]), ("XDisplayHeight", integer, [display, integer]),
            ("XAllocNamedColor", integer, [display, xid, text, ctypes.POINTER(_Color), ctypes.POINTER(_Color)]),
            ("XCreateSimpleWindow", xid, [display, xid, integer, integer, ctypes.c_uint, ctypes.c_uint, ctypes.c_uint, xid, xid]),
            ("XChangeWindowAttributes", integer, [display, xid, xid, ctypes.POINTER(_Attributes)]),
            ("XStoreName", integer, [display, xid, text]), ("XLoadQueryFont", ctypes.POINTER(_Font), [display, text]),
            ("XTextWidth", integer, [ctypes.POINTER(_Font), text, integer]),
            ("XCreateGC", ctypes.c_void_p, [display, xid, xid, ctypes.c_void_p]),
            ("XSetFont", integer, [display, ctypes.c_void_p, xid]), ("XSetForeground", integer, [display, ctypes.c_void_p, xid]),
            ("XMoveResizeWindow", integer, [display, xid, integer, integer, ctypes.c_uint, ctypes.c_uint]),
            ("XMapRaised", integer, [display, xid]), ("XRaiseWindow", integer, [display, xid]),
            ("XClearWindow", integer, [display, xid]), ("XSync", integer, [display, integer]),
            ("XFillArc", integer, [display, xid, ctypes.c_void_p, integer, integer, ctypes.c_uint, ctypes.c_uint, integer, integer]),
            ("XDrawString", integer, [display, xid, ctypes.c_void_p, integer, integer, text, integer]),
            ("XGetWindowAttributes", integer, [display, xid, ctypes.POINTER(_Seen)]),
        ):
            function = getattr(x, name)
            function.restype, function.argtypes = result, takes
        self._x, self._display = x, x.XOpenDisplay(None)
        if not self._display:
            raise CannotShow("no_display")
        screen, root = x.XDefaultScreen(self._display), x.XDefaultRootWindow(self._display)
        self._size = x.XDisplayWidth(self._display, screen), x.XDisplayHeight(self._display, screen)
        self._monitors = Monitors()
        colours = x.XDefaultColormap(self._display, screen)
        back, self._ink, self._red = (self._colour(colours, name) for name in (BACK, INK, RED))
        self._window = x.XCreateSimpleWindow(self._display, root, 0, 0, 10, 10, 0, back, back)
        wanted = _Attributes(override_redirect=1)
        x.XChangeWindowAttributes(self._display, self._window, _OVERRIDE_REDIRECT, ctypes.byref(wanted))
        self._font = next((found for name in _FONTS if (found := x.XLoadQueryFont(self._display, name))), None)
        if self._font is None:
            raise CannotShow("no_tkinter")
        self._gc = x.XCreateGC(self._display, self._window, 0, None)
        x.XSetFont(self._display, self._gc, self._font.contents.fid)
        self._text = b""

    def _colour(self, colours: int, name: str) -> int:
        near, exact = _Color(), _Color()
        self._x.XAllocNamedColor(self._display, colours, name.encode(), ctypes.byref(near), ctypes.byref(exact))
        return near.pixel

    def show(self, text: str) -> bool:
        plain = without_accents(text).encode()
        width, height = self._x.XTextWidth(self._font, plain, len(plain)) + 44, 32
        right, bottom = self._monitors.corner(*self._size)
        self._x.XMoveResizeWindow(self._display, self._window, max(0, right - width - MARGIN_RIGHT),
                                  max(0, bottom - height - MARGIN_BOTTOM), width, height)
        self._x.XMapRaised(self._display, self._window)
        if plain != self._text:
            self._text = plain
            self._x.XStoreName(self._display, self._window, f"{TITLE}: ".encode() + plain)
            self._x.XClearWindow(self._display, self._window)
        self._draw()
        seen = _Seen()
        return bool(self._x.XGetWindowAttributes(self._display, self._window, ctypes.byref(seen))
                    and seen.map_state == _IS_VIEWABLE)

    def _draw(self) -> None:
        x, display, window, gc = self._x, self._display, self._window, self._gc
        x.XSetForeground(display, gc, self._red)
        x.XFillArc(display, window, gc, 12, 10, 12, 12, 0, _CIRCLE)
        x.XSetForeground(display, gc, self._ink)
        x.XDrawString(display, window, gc, 32, 21, self._text, len(self._text))
        x.XSync(display, 0)

    def front(self) -> None:
        self._x.XRaiseWindow(self._display, self._window)
        self._draw()            # what lay over it has taken its picture away

    def tick(self) -> None:
        """Nothing to do: the window asks for no events."""


def _in_the_services_session() -> bool:
    """A Windows service has a desktop of its own that nobody sees."""
    if sys.platform != "win32":
        return False
    session = ctypes.c_ulong()
    kernel32 = ctypes.windll.kernel32
    return bool(kernel32.ProcessIdToSessionId(kernel32.GetCurrentProcessId(), ctypes.byref(session))) and session.value == 0


def open_window() -> TkWindow | XWindow:
    if _in_the_services_session():
        raise CannotShow("no_display")
    try:
        return TkWindow()
    except ImportError as exc:
        if not sys.platform.startswith("linux"):
            raise CannotShow("no_tkinter") from exc
    return XWindow()


def _read(lines: queue.Queue) -> None:
    for line in sys.stdin.buffer:
        try:
            told = json.loads(line)
        except ValueError:
            continue
        if isinstance(told, dict):
            lines.put(told)
    lines.put(None)


def _say(**answer: object) -> None:
    sys.stdout.write(json.dumps(answer) + "\n")
    sys.stdout.flush()


def main(make=open_window, told: str = "") -> int:
    lines: queue.Queue = queue.Queue()
    threading.Thread(target=_read, args=(lines,), daemon=True).start()
    try:
        window = make()
    except CannotShow as why:
        _say(failed=str(why))
        return 3
    spoken, raised = language(told), 0.0
    while True:
        try:
            told = lines.get(timeout=TICK_S)
        except queue.Empty:
            window.tick()
            if time.monotonic() - raised >= RAISE_S:
                window.front()
                raised = time.monotonic()
            continue
        if told is None:
            return 0
        _say(n=told.get("n"), shown=window.show(text_for(str(told.get("state")), str(told.get("who") or ""), spoken)))


if __name__ == "__main__":
    # at once: the thread that reads the input may still wait in it, and an orderly end would trip over that
    os._exit(main(told="".join(sys.argv[1:2])))
