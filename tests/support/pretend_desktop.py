"""A pretend Windows desktop: windows, controls, the pointer and the front of the screen.

It stands where pywinauto and user32 stand (the backend of ``WindowsDesktopDriver``), so the
driver, the plan runner, the kernel and the queue above it are the real ones. Everything that
is done to it goes into ``log``, in order.
"""
from __future__ import annotations

from agents.core.desktop_drivers.actions import InputState, OpenWindow


class PretendDesktop:
    def __init__(self) -> None:
        self.log: list[tuple] = []
        self.windows_open: list[dict] = []
        self.front, self.at = "", (5, 5)
        self.held: list[str] = []
        self.on_top: str | None = None          # a window that lies over every other
        self.refuses_front = False
        self.sound = {"level": 70, "muted": False}
        self.after = {}                          # what a program does when an action reaches it

    def window(self, key, title, *names, app="Editor", owner=None, **more) -> dict:
        controls = [name if isinstance(name, dict) else {"name": name} for name in names]
        for nth, control in enumerate(controls):
            control.setdefault("role", "Button")
            control.setdefault("place", (len(self.windows_open) * 400 + 50, 20 + 10 * nth))
        made = {"key": key, "title": title, "app": app, "owner": owner or f"p-{key}", "controls": controls,
                "popup": False, **more}
        for control in controls:
            control["_window"] = made
        self.windows_open.append(made)
        self.front = self.front or key
        return made

    def _of(self, key) -> dict:
        return next(one for one in self.windows_open if one["key"] == key)

    def _open(self, one) -> OpenWindow:
        return OpenWindow(key=one["key"], title=one["title"], app=one["app"], focused=one["key"] == self.front,
                          owner=one["owner"], popup=one["popup"], handle=one)

    def _did(self, *what) -> None:
        self.log.append(what)
        self.after.get(what[0], lambda *_: None)(*what[1:])

    # ── reading ──────────────────────────────────────────────────────────
    def accessibility_elements(self):
        return [control for one in self.windows_open for control in one["controls"]]

    def windows(self):
        return [self._open(one) for one in self.windows_open]

    def window_elements(self, window, limit):
        return [control for one in self.windows_open for control in one["controls"]
                if one["key"] == window.key or (one["popup"] and one["owner"] == window.owner)][:limit]

    def element_window(self, element):
        return self._open(element["_window"])

    def input_state(self):
        return InputState(window=self.front, owner=self._of(self.front)["owner"] if self.front else "", pointer=self.at)

    def in_front(self, window):
        return self.front == window.key

    def point(self, element):
        return element["place"]

    def shows(self, window, _x, _y):
        return self.on_top in (None, window.key)

    # ── acting ───────────────────────────────────────────────────────────
    def activate(self, window):
        self._did("activate", window.title)
        if not self.refuses_front:
            self.front = window.key

    def click(self, element):
        self._did("click", element["name"], element["_window"]["title"])

    def type(self, element, text):
        self._did("type", element["name"], text)

    def set_value(self, element, value):
        self._did("set_value", element["name"], value)

    def scroll(self, element, direction, notches):
        self._did("scroll", element["name"], direction, notches)

    def focus(self, element):
        self._did("focus", element["name"])

    def key(self, chord):
        self._did("key", chord)

    def mouse(self):
        return self

    def move(self, x, y):
        self.at = (x, y)
        self.after.get("move", lambda *_: None)(x, y)

    def press(self, button, count):
        self.held.append(button)
        self._did("press", button, count, self.at)

    def release(self, button, count):
        self._did("release", button, count, self.at)
        self.held.remove(button)

    # ── the computer itself ──────────────────────────────────────────────
    def volume_set(self, level):
        self._did("volume_set", level)
        self.sound["level"] = level
        return dict(self.sound)

    def volume_mute(self, on):
        self._did("volume_mute", on)
        self.sound["muted"] = on
        return dict(self.sound)

    def brightness_set(self, level):
        self._did("brightness_set", level)

    def media_playpause(self):
        self._did("media_playpause")

    def media_next(self):
        self._did("media_next")

    def media_prev(self):
        self._did("media_prev")

    def lock_screen(self):
        self._did("lock_screen")

    def sleep_display(self):
        self._did("sleep_display")

    def close(self):
        pass
