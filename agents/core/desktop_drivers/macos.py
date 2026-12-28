"""macos.py — the macOS accessibility driver.

A thin adapter over :class:`AccessibilityDriver`: the observe/act policy, the
bounds and the kernel requirement all live in the base, so this file is only the
three platform seams plus the one macOS-specific rule that matters.

That rule is **Nerva never asks macOS for a permission**. `AXIsProcessTrusted`
with the prompt option ON puts a system dialog on the owner's screen, from a
background process, at a moment they did not choose. The host probe already reads
the grant with the prompt OFF, and this driver refuses
(`accessibility_permission_missing`) when it is absent. Granting is the owner's
deliberate act in System Settings, and `docs/OWNER_TASKS.md` says how.

Everything imports lazily: on a Linux CI runner this module is importable and
every seam refuses cleanly.
"""

from __future__ import annotations

import logging
from typing import Any

from agents.core.desktop_drivers.actions import InputState, OpenWindow, number_for
from agents.core.desktop_drivers.base import AccessibilityDriver, DriverError, DriverUnavailable
from agents.core.desktop_drivers.capture import capture
from agents.core.desktop_drivers.contract import MAX_WINDOWS

logger = logging.getLogger("jarvis.desktop_drivers")

# The AX attributes read per element. A fixed list keeps the snapshot bounded and
# predictable — and keeps the driver from hoovering up an entire window tree of
# text it has no reason to read.
AX_ATTRIBUTES = ("AXTitle", "AXRole", "AXValue", "AXDescription", "AXEnabled")


def _application_services():
    """Import the AX bridge, or refuse by name. Never prompts."""
    try:
        import ApplicationServices  # type: ignore[import-not-found]
    except ImportError as exc:
        raise DriverUnavailable("desktop_dependency_unavailable") from exc
    return ApplicationServices


def accessibility_trusted() -> bool:
    """Read the grant with the prompt option OFF — a check, never a request."""
    services = _application_services()
    try:
        return bool(
            services.AXIsProcessTrustedWithOptions(
                {services.kAXTrustedCheckOptionPrompt: False}
            )
        )
    except Exception:
        logger.debug("macOS AX trust check failed", exc_info=True)
        return False


def _attribute(services: Any, element: Any, name: str) -> Any:
    """One AX attribute, or None. A missing attribute is normal, not an error."""
    try:
        error, value = services.AXUIElementCopyAttributeValue(element, name, None)
    except Exception:
        return None
    return value if error == 0 else None


# Virtual keycodes (Carbon `Events.h`). Only the keys ``keys.ALLOWED_KEYS`` can
# name are here; a key that parses but is missing from this table is refused
# rather than approximated, because pressing a different key than the card said
# is worse than pressing none at all.
_MAC_KEYCODES: dict[str, int] = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9,
    "b": 11, "q": 12, "w": 13, "e": 14, "r": 15, "y": 16, "t": 17,
    "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23, "9": 25, "7": 26,
    "8": 28, "0": 29, "o": 31, "u": 32, "i": 34, "p": 35, "l": 37, "j": 38,
    "k": 40, "n": 45, "m": 46,
    "return": 36, "enter": 36, "tab": 48, "space": 49, "backspace": 51,
    "escape": 53, "delete": 117,
    "left": 123, "right": 124, "down": 125, "up": 126,
    "home": 115, "end": 119, "pageup": 116, "pagedown": 121,
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97, "f7": 98,
    "f8": 100, "f9": 101, "f10": 109, "f11": 103, "f12": 111,
}

# CGEventFlags. Named rather than imported so the table can be read (and tested)
# without Quartz present.
_MAC_MODIFIER_FLAGS: dict[str, int] = {
    "cmd": 1 << 20, "shift": 1 << 17, "alt": 1 << 19, "ctrl": 1 << 18,
}

# Which scroll bar a direction means, and which way its value (0 to 1) goes.
_SCROLL_VECTORS: dict[str, tuple[str, int]] = {
    "down": ("AXVerticalScrollBar", 1), "up": ("AXVerticalScrollBar", -1),
    "right": ("AXHorizontalScrollBar", 1), "left": ("AXHorizontalScrollBar", -1),
}
_NOTCHES_FOR_ALL = 20
_PARENTS = 60


def _quartz() -> Any:
    try:
        import Quartz  # type: ignore[import-not-found]
    except ImportError as exc:  # pragma: no cover - host-only
        raise DriverUnavailable("desktop_dependency_unavailable") from exc
    return Quartz


def _split(chord: str) -> tuple[tuple[str, ...], str]:
    """Canonical modifiers and base key. The chord is already allowlisted."""
    from agents.core.desktop_drivers.keys import parse_chord

    return parse_chord(chord)


class MacDesktopDriver(AccessibilityDriver):
    """Drives macOS through the accessibility API. Kernel-mediated by inheritance."""

    platform = "macos"

    def __init__(self, *, locator: Any = None, services: Any = None,
                 app_elements: Any = None, capture_fn: Any = None) -> None:
        super().__init__(locator=locator)
        # Injectable seams keep the tests hermetic on a Linux runner: production
        # passes none of them and everything resolves lazily below.
        self._services = services
        self._app_elements = app_elements
        self._capture = capture_fn

    def _bridge(self) -> Any:
        if self._services is None:
            self._services = _application_services()
            if not accessibility_trusted():
                raise DriverUnavailable("accessibility_permission_missing")
        return self._services

    # ── seams ────────────────────────────────────────────────────────────

    def _elements(self) -> list[tuple[dict, Any]]:
        """The focused application's accessibility children, flattened one level.

        One level on purpose: a full recursive walk of an Electron window can run
        to tens of thousands of nodes, and a driver that spends ten seconds
        enumerating before every click is not usable. The visual fallback exists
        for what a shallow walk cannot see.
        """
        services = self._bridge()
        if self._app_elements is not None:
            return list(self._app_elements())

        system = services.AXUIElementCreateSystemWide()
        focused = _attribute(services, system, "AXFocusedApplication")
        if focused is None:
            raise DriverError("no_focused_application")
        windows = _attribute(services, focused, "AXWindows") or []
        rows: list[tuple[dict, Any]] = []
        for window in list(windows)[:8]:
            for child in list(_attribute(services, window, "AXChildren") or []):
                rows.append((self._describe(services, child), child))
        return rows

    def _describe(self, services: Any, element: Any) -> dict[str, Any]:
        values = {name: _attribute(services, element, name) for name in AX_ATTRIBUTES}
        return {
            "name": values.get("AXTitle") or values.get("AXDescription") or "",
            "role": values.get("AXRole") or "",
            "value": values.get("AXValue") or "",
            "text": values.get("AXDescription") or "",
            "enabled": values.get("AXEnabled") is not False,
        }

    # ── windows, and the front of the screen ─────────────────────────────

    def _on_screen(self) -> list[Any]:
        """The windows of the window server, the one on top first. It answers a program that
        runs no event loop too, where the list of running programs would go stale."""
        quartz = _quartz()
        chosen = quartz.kCGWindowListOptionOnScreenOnly | quartz.kCGWindowListExcludeDesktopElements
        return [one for one in quartz.CGWindowListCopyWindowInfo(chosen, quartz.kCGNullWindowID) or ()
                if one.get("kCGWindowOwnerName") != "Window Server"]

    def _pid(self, element: Any) -> int:
        error, pid = self._bridge().AXUIElementGetPid(element, None)
        return int(pid) if error == 0 else 0

    def _front_program(self) -> Any:
        services = self._bridge()
        return _attribute(services, services.AXUIElementCreateSystemWide(), "AXFocusedApplication")

    def _open_window(self, element: Any, pid: int, app: str, focused: bool) -> OpenWindow:
        return OpenWindow(key=format(hash(element) & 0xFFFFFFFFFFFF, "x"),
                          title=str(_attribute(self._bridge(), element, "AXTitle") or ""), app=app,
                          focused=focused, owner=str(pid), handle=element)

    def _windows(self) -> list[OpenWindow]:
        services = self._bridge()
        names = {}
        for one in self._on_screen():
            if one.get("kCGWindowLayer") == 0:
                names.setdefault(int(one["kCGWindowOwnerPID"]), str(one.get("kCGWindowOwnerName") or ""))
        front = self._front_program()
        front_pid = self._pid(front) if front is not None else 0
        out: list[OpenWindow] = []
        for pid, app in list(names.items())[:MAX_WINDOWS]:
            program = services.AXUIElementCreateApplication(pid)
            focused = _attribute(services, program, "AXFocusedWindow") if pid == front_pid else None
            out += [self._open_window(window, pid, app, focused is not None and window == focused)
                    for window in _attribute(services, program, "AXWindows") or ()]
        return out

    def _window_elements(self, window: OpenWindow, limit: int) -> list[tuple[dict, Any]]:
        services = self._bridge()
        rows: list[tuple[dict, Any]] = []
        pending = [window.handle]
        while pending and len(rows) < limit:
            element = pending.pop()
            rows.append((self._describe(services, element), element))
            pending.extend(reversed(list(_attribute(services, element, "AXChildren") or ())[:limit]))
        return rows

    def _element_window(self, handle: Any) -> OpenWindow:
        window = _attribute(self._bridge(), handle, "AXWindow") or handle
        return self._open_window(window, self._pid(window), "", False)

    def _activate(self, window: OpenWindow) -> None:
        services = self._bridge()
        program = services.AXUIElementCreateApplication(int(window.owner))
        services.AXUIElementSetAttributeValue(program, "AXFrontmost", True)
        services.AXUIElementPerformAction(window.handle, "AXRaise")
        services.AXUIElementSetAttributeValue(window.handle, "AXMain", True)

    def _in_front(self, window: OpenWindow) -> bool:
        front = self._front_program()
        return (front is not None and str(self._pid(front)) == window.owner
                and _attribute(self._bridge(), front, "AXFocusedWindow") == window.handle)

    def _input_state(self) -> InputState | None:
        if self._services is not None and not hasattr(self._services, "AXUIElementGetPid"):
            return None
        quartz, front = _quartz(), self._front_program()
        at = quartz.CGEventGetLocation(quartz.CGEventCreate(None))
        window = _attribute(self._bridge(), front, "AXFocusedWindow") if front is not None else None
        return InputState(window=format(hash(window) & 0xFFFFFFFFFFFF, "x") if window is not None else "",
                          owner=str(self._pid(front)) if front is not None else "", pointer=(int(at.x), int(at.y)))

    def _box(self, element: Any) -> tuple[float, float, float, float]:
        services = self._bridge()
        found = []
        for name, kind in (("AXPosition", services.kAXValueCGPointType), ("AXSize", services.kAXValueCGSizeType)):
            value = _attribute(services, element, name)
            fits, pair = services.AXValueGetValue(value, kind, None) if value is not None else (False, None)
            if not fits:
                raise DriverError("element_off_screen")
            found += [pair.x, pair.y] if name == "AXPosition" else [pair.width, pair.height]
        return found[0], found[1], found[2], found[3]

    def _point(self, handle: Any) -> tuple[int, int]:
        services = self._bridge()
        left, top, width, height = self._box(handle)
        x, y = int(left + width / 2), int(top + height / 2)
        program = services.AXUIElementCreateApplication(self._pid(handle))
        error, node = services.AXUIElementCopyElementAtPosition(program, x, y, None)
        # A control that is scrolled out of sight has a place too; something else is there then.
        for _ in range(_PARENTS):
            if error != 0 or node is None:
                break
            if node == handle:
                return x, y
            node = _attribute(services, node, "AXParent")
        raise DriverError("element_off_screen")

    def _shows(self, window: OpenWindow, x: int, y: int) -> bool:
        left, top, width, height = self._box(window.handle)
        for one in self._on_screen():
            box = one["kCGWindowBounds"]
            if box["X"] <= x < box["X"] + box["Width"] and box["Y"] <= y < box["Y"] + box["Height"]:
                return (str(one["kCGWindowOwnerPID"]) == window.owner
                        and abs(box["X"] - left) + abs(box["Y"] - top) < 2
                        and abs(box["Width"] - width) + abs(box["Height"] - height) < 2)
        return False

    def _mouse(self) -> _QuartzMouse:
        return _QuartzMouse(_quartz())

    # ── acting on a control ──────────────────────────────────────────────

    def _click(self, handle: Any) -> None:
        """AXPress — the element's own action, not a synthetic click at a point.

        Pressing the control is safer than moving the cursor and clicking: it
        cannot land on whatever moved under the pointer between the snapshot and
        the click, and it works with the window unfocused.
        """
        services = self._bridge()
        try:
            error = services.AXUIElementPerformAction(handle, "AXPress")
        except Exception as exc:
            raise DriverError("press_failed") from exc
        if error != 0:
            raise DriverError("press_failed")

    def _type(self, handle: Any, text: str) -> None:
        """Set AXValue rather than synthesising keystrokes.

        Synthetic keys go to whatever is focused *now*, which may not be the
        element that was matched; setting the value targets the control itself.
        """
        services = self._bridge()
        try:
            error = services.AXUIElementSetAttributeValue(handle, "AXValue", text)
        except Exception as exc:
            raise DriverError("type_failed") from exc
        if error != 0:
            raise DriverError("type_failed")

    def _set_value(self, handle: Any, value: str) -> None:
        """Move a slider or counter to a number, or give a field its whole content."""
        services = self._bridge()
        error, settable = services.AXUIElementIsAttributeSettable(handle, "AXValue", None)
        if error != 0 or not settable:
            raise DriverError("value_not_settable")
        now = _attribute(services, handle, "AXValue")
        if isinstance(now, str) or now is None:
            self._type(handle, value)
            return
        low, high = (_attribute(services, handle, name) for name in ("AXMinValue", "AXMaxValue"))
        number = number_for(value, float("-inf") if low is None else float(low),
                            float("inf") if high is None else float(high))
        if services.AXUIElementSetAttributeValue(handle, "AXValue", number) != 0:
            raise DriverError("value_not_settable")

    def _focus(self, handle: Any) -> None:
        """Set AXFocused rather than clicking to focus.

        A click to focus is a click: on a control that also acts on press, it
        does the thing as well as focusing it. Setting the attribute focuses and
        nothing else, which is what "focus this field, then type" means.
        """
        services = self._bridge()
        try:
            error = services.AXUIElementSetAttributeValue(handle, "AXFocused", True)
        except Exception as exc:
            raise DriverError("focus_failed") from exc
        if error != 0:
            raise DriverError("focus_failed")

    def _key(self, chord: str) -> None:
        """Press one allowlisted chord through CGEvent.

        This is the one action with no element handle, so unlike every other
        mutation it cannot re-verify its target — the chord allowlist in
        ``keys.py`` is the whole of the check, and it runs before this is called.
        """
        Quartz = _quartz()
        mods, base = _split(chord)
        keycode = _MAC_KEYCODES.get(base)
        if keycode is None:
            # A key that parsed but has no macOS code is refused rather than
            # approximated: pressing a different key than the card named is worse
            # than pressing none.
            raise DriverError("key_not_mapped")
        flags = 0
        for mod in mods:
            flags |= _MAC_MODIFIER_FLAGS.get(mod, 0)
        try:
            for down in (True, False):
                event = Quartz.CGEventCreateKeyboardEvent(None, keycode, down)
                if event is None:
                    raise DriverError("key_failed")
                if flags:
                    Quartz.CGEventSetFlags(event, flags)
                Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)
        except DriverError:
            raise
        except Exception as exc:
            raise DriverError("key_failed") from exc

    def _scroll(self, handle: Any, direction: str, notches: int) -> None:
        """Move the scroll bar of the area a named element is in.

        A wheel event would go to whatever lies under the pointer, not to the named element;
        the bar's own value goes to the right place and leaves the pointer alone."""
        services = self._bridge()
        bar_name, sign = _SCROLL_VECTORS[direction]
        node, bar = handle, None
        for _ in range(_PARENTS):
            if node is None or bar is not None:
                break
            bar = _attribute(services, node, bar_name)
            node = _attribute(services, node, "AXParent")
        now = _attribute(services, bar, "AXValue") if bar is not None else None
        if now is None:
            raise DriverError("element_not_scrollable")
        goal = min(1.0, max(0.0, float(now) + sign * int(notches) / _NOTCHES_FOR_ALL))
        if services.AXUIElementSetAttributeValue(bar, "AXValue", goal) != 0:
            raise DriverError("scroll_failed")

    def _screenshot(self) -> bytes:
        if self._capture is not None:
            return self._capture()
        return capture("macos")


class _QuartzMouse:
    """The pointer through CGEvent. macOS wants to be told that a move is a drag."""

    _KINDS = {"left": ("Left", 0), "right": ("Right", 1), "middle": ("Other", 2)}

    def __init__(self, quartz: Any) -> None:
        self._quartz = quartz
        self._at = (0, 0)
        self._held: str | None = None

    def _post(self, kind: str, button: int, count: int = 1) -> None:
        event = self._quartz.CGEventCreateMouseEvent(None, getattr(self._quartz, f"kCGEvent{kind}"), self._at, button)
        if event is None:
            raise DriverError("pointer_refused")
        self._quartz.CGEventSetIntegerValueField(event, self._quartz.kCGMouseEventClickState, count)
        self._quartz.CGEventPost(self._quartz.kCGHIDEventTap, event)

    def move(self, x: int, y: int) -> None:
        self._at = (int(x), int(y))
        if self._held is None:
            self._post("MouseMoved", 0)
        else:
            name, button = self._KINDS[self._held]
            self._post(f"{name}MouseDragged", button)

    def press(self, button: str, count: int) -> None:
        name, number = self._KINDS[button]
        self._held = button
        self._post(f"{name}MouseDown", number, count)

    def release(self, button: str, count: int) -> None:
        name, number = self._KINDS[button]
        self._post(f"{name}MouseUp", number, count)
        self._held = None


__all__ = ["AX_ATTRIBUTES", "MacDesktopDriver", "accessibility_trusted"]
