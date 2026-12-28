"""linux.py — the Linux accessibility driver, X11 and Wayland.

A thin adapter over :class:`AccessibilityDriver`, plus the one thing that is
genuinely harder on Linux than anywhere else: **input under Wayland**.

Wayland deliberately has no global synthetic-input API. The routes that exist are:

* the **RemoteDesktop portal** (``org.freedesktop.portal.RemoteDesktop``) — the
  supported one, consent-based, version 2+ for the input methods this needs;
* **libei** — the newer emulated-input protocol, also consent-based;
* ``uinput`` / ``ydotool`` — which need root or a group membership that grants
  every process on the box the ability to synthesise input to any window.

The third route is **refused by policy**, not merely unsupported. It works, and
that is the problem: it bypasses the compositor's consent model entirely, so
"Nerva can type" would silently become "anything running as the owner can type,
including into a password prompt". `wayland_input_unavailable` is the honest
answer when the portal is absent, and the probe's hint tells the owner what to
install rather than how to work around the consent model.

X11 has no such distinction — any client can synthesise input to any window — so
the X11 path uses AT-SPI actions directly and says so. The actions that need a real
pointer or key (drag, the other clicks, a chord, bringing a window forward) exist on
X11 only: Wayland tells no program where a window lies, so none of them could be aimed
there, and this driver does not offer them.

AT-SPI itself is the observation route on both. Its absence is `atspi_unavailable`.
Everything imports lazily; on a headless runner every seam refuses cleanly.
"""

from __future__ import annotations

import contextlib
import logging
import zlib
from itertools import islice
from typing import Any

from agents.core.desktop_drivers import x11
from agents.core.desktop_drivers.actions import InputState, OpenWindow, number_for, shown_title
from agents.core.desktop_drivers.base import (
    MAX_ELEMENTS,
    SUPPORTED_ACTIONS,
    AccessibilityDriver,
    DriverError,
    DriverUnavailable,
)
from agents.core.desktop_drivers.capture import capture
from agents.core.desktop_drivers.contract import POINTER_CLICKS
from agents.core.host_probe import portal_remote_desktop_version

logger = logging.getLogger("jarvis.desktop_drivers")

# The portal version that carries the input methods this driver needs. Below it,
# a portal exists but cannot do what a click requires.
MIN_PORTAL_VERSION = 2

# Input routes, in the order they are tried. `uinput`/`ydotool` are absent on
# purpose — see the module docstring; they are refused by policy, not missing.
WAYLAND_INPUT_ROUTES = ("portal", "libei")

_MAX_APPS = 16
#: What only X11 can do for a program: see where a window lies, and aim there.
X11_ONLY = frozenset({"key", "focus_app", "drag", *POINTER_CLICKS})


def _atspi():
    """Import AT-SPI through PyGObject, or refuse by name."""
    try:
        import gi  # type: ignore[import-not-found]

        gi.require_version("Atspi", "2.0")
        from gi.repository import Atspi  # type: ignore[import-not-found]
    except (ImportError, ValueError) as exc:
        raise DriverUnavailable("atspi_unavailable") from exc
    return Atspi


def wayland_input_route(
    *, version_reader: Any = None
) -> str:
    """Which consent-based input route Wayland offers here, or "".

    Never returns a uinput/ydotool route: those are refused by policy even when
    present, because they bypass the compositor's consent model.
    """
    read = version_reader or portal_remote_desktop_version
    try:
        version = read()
    except Exception:
        logger.debug("portal version probe failed", exc_info=True)
        version = None
    if isinstance(version, int) and version >= MIN_PORTAL_VERSION:
        return "portal"
    try:
        import libei  # type: ignore[import-not-found]  # noqa: F401

        return "libei"
    except ImportError:
        return ""


# X11 keysyms for every key ``keys.ALLOWED_KEYS`` can name. Letters and digits
# are their ASCII codepoints; the named keys come from ``keysymdef.h``.
_X_KEYSYMS: dict[str, int] = {
    **{c: ord(c) for c in "abcdefghijklmnopqrstuvwxyz"},
    **{d: ord(d) for d in "0123456789"},
    "return": 0xFF0D, "enter": 0xFF0D, "tab": 0xFF09, "escape": 0xFF1B,
    "space": 0x0020, "backspace": 0xFF08, "delete": 0xFFFF,
    "left": 0xFF51, "up": 0xFF52, "right": 0xFF53, "down": 0xFF54,
    "home": 0xFF50, "end": 0xFF57, "pageup": 0xFF55, "pagedown": 0xFF56,
    "f1": 0xFFBE, "f2": 0xFFBF, "f3": 0xFFC0, "f4": 0xFFC1, "f5": 0xFFC2,
    "f6": 0xFFC3, "f7": 0xFFC4, "f8": 0xFFC5, "f9": 0xFFC6, "f10": 0xFFC7,
    "f11": 0xFFC8, "f12": 0xFFC9,
}

# The canonical modifiers, as keysyms to hold down. ``cmd`` is Super on Linux —
# the same physical key the canonicaliser folds cmd/meta/super/win onto.
_X_MODIFIER_KEYSYMS: dict[str, int] = {
    "ctrl": 0xFFE3, "shift": 0xFFE1, "alt": 0xFFE9, "cmd": 0xFFEB,
}

# Which scroll bar a direction means, and which way it goes.
_ATSPI_SCROLL: dict[str, tuple[str, int]] = {
    "up": ("vertical", -1), "down": ("vertical", 1),
    "left": ("horizontal", -1), "right": ("horizontal", 1),
}
# One notch is a twentieth of the whole way, where a scroll bar names no step of its own.
_NOTCHES_FOR_ALL = 20
_BUTTON_NUMBERS = {"left": 1, "middle": 2, "right": 3}


def _component_iface(handle: Any) -> Any:
    return _iface(handle, "get_component_iface", "queryComponent")


class LinuxDesktopDriver(AccessibilityDriver):
    """Drives Linux through AT-SPI. Kernel-mediated by inheritance.

    ``platform`` is the detected session (``linux-x11`` or ``linux-wayland``) and
    decides the input and capture routes — not a preference, a hard constraint.
    """

    def __init__(
        self,
        *,
        platform: str = "linux-x11",
        locator: Any = None,
        atspi: Any = None,
        roots: Any = None,
        capture_fn: Any = None,
        input_route: str | None = None,
    ) -> None:
        super().__init__(locator=locator)
        if platform not in {"linux-x11", "linux-wayland"}:
            raise DriverUnavailable("desktop_platform_unsupported")
        self.platform = platform
        if platform != "linux-x11":
            self.supported_actions = SUPPORTED_ACTIONS - X11_ONLY
        self._atspi_mod = atspi
        self._roots = roots
        self._capture = capture_fn
        self._input_route = input_route

    def _bridge(self) -> Any:
        if self._atspi_mod is None:
            self._atspi_mod = _atspi()
        return self._atspi_mod

    def input_route(self) -> str:
        """The route a mutation will take. X11 needs no portal; Wayland does."""
        if self._input_route is not None:
            return self._input_route
        if self.platform == "linux-x11":
            return "atspi"
        self._input_route = wayland_input_route()
        return self._input_route

    # ── seams ────────────────────────────────────────────────────────────

    def _elements(self) -> list[tuple[dict, Any]]:
        """Walk bounded AT-SPI app trees so nested controls can be targeted."""
        atspi = self._bridge()
        if self._roots is not None:
            roots = list(islice(self._roots(), _MAX_APPS + 1))
        else:
            desktop = atspi.get_desktop(0)
            count = _count(desktop)
            if count > _MAX_APPS:
                raise DriverError("element_list_truncated")
            roots = [
                _child(desktop, i) for i in range(count)
            ]
        if len(roots) > _MAX_APPS or any(root is None for root in roots):
            raise DriverError("element_list_truncated")
        rows: list[tuple[dict, Any]] = []
        pending = [(root, False) for root in reversed(roots)]
        while pending:
            node, include = pending.pop()
            if include:
                if len(rows) >= MAX_ELEMENTS:
                    raise DriverError("element_list_truncated")
                rows.append((self._describe(node), node))
            count = _count(node)
            if len(rows) + len(pending) + count > MAX_ELEMENTS + len(roots):
                raise DriverError("element_list_truncated")
            for index in reversed(range(count)):
                child = _child(node, index)
                if child is None:
                    raise DriverError("element_list_truncated")
                pending.append((child, True))
        return rows

    def _describe(self, node: Any) -> dict[str, Any]:
        states = _state_names(node)
        return {
            "name": _text(node, "get_name"),
            "role": _text(node, "get_role_name"),
            "value": _text(node, "get_description"),
            "text": _text(node, "get_description"),
            # A control that says nothing of itself is taken as usable; one that lists its
            # states and is neither enabled nor sensitive is greyed out.
            "enabled": "defunct" not in states and (not states or bool(states & {"enabled", "sensitive"})),
        }

    # ── windows, and the front of the screen ─────────────────────────────

    def _windows(self) -> list[OpenWindow]:
        desktop = self._bridge().get_desktop(0)
        out = []
        for app in filter(None, (_child(desktop, index) for index in range(_count(desktop)))):
            try:
                count = _count(app)
            except DriverError:                              # a program that is closing
                continue
            for window in filter(None, (_child(app, index) for index in range(count))):
                states = _state_names(window)
                if "defunct" in states or (states and "visible" not in states):
                    continue
                out.append(self._open_window(app, window, states))
        return out

    @staticmethod
    def _open_window(app: Any, window: Any, states: set[str]) -> OpenWindow:
        owner, title = str(_number(app, "get_process_id")), _text(window, "get_name")
        return OpenWindow(
            key=format(zlib.crc32(f"{owner} {getattr(window, 'path', None) or title}".encode()), "x"),
            title=title, app=_text(app, "get_name"), focused="active" in states, owner=owner, handle=window,
            popup=not title and _text(window, "get_role_name") in {"window", "menu", "popup menu", "tool tip"},
        )

    def _window_elements(self, window: OpenWindow, limit: int) -> list[tuple[dict, Any]]:
        """The controls of one window, and of a menu its program has open over it."""
        menus = [one.handle for one in self._windows() if one.popup and one.owner == window.owner]
        rows: list[tuple[dict, Any]] = []
        pending = [*reversed(menus), window.handle]
        while pending and len(rows) < limit:
            node = pending.pop()
            rows.append((self._describe(node), node))
            # A table can have a million cells: never more of them than can still be used.
            children = [_child(node, index) for index in range(min(_count(node), limit - len(rows)))]
            if any(child is None for child in children):
                raise DriverError("element_list_truncated")
            pending.extend(reversed(children))
        return rows

    def _element_window(self, handle: Any) -> OpenWindow:
        node = handle
        for _ in range(100):
            parent = node.get_parent()
            if parent is None:
                break
            if _text(parent, "get_role_name") == "application":
                return self._open_window(parent, node, _state_names(node))
            node = parent
        raise DriverError("element_off_screen")

    @staticmethod
    def _on_x11(now: Any, window: OpenWindow) -> int:
        """The X11 window behind an AT-SPI one: same program, same title."""
        mine = [one for one in now.programs() if str(now.owner(one)) == window.owner]
        same = [one for one in mine if shown_title(now.title(one)) == shown_title(window.title)]
        found = same or mine
        if len(found) != 1:
            raise DriverError("window_not_in_front")
        return found[0]

    def _activate(self, window: OpenWindow) -> None:
        with x11.screen() as now:
            now.raise_to_front(self._on_x11(now, window))

    def _in_front(self, window: OpenWindow) -> bool:
        with x11.screen() as now:
            return now.front() == self._on_x11(now, window)

    def _input_state(self) -> InputState | None:
        if self.platform != "linux-x11":
            return None                                      # Wayland tells no program either of the two
        try:
            state = x11.state()
        except DriverError:
            return None
        return InputState(window=format(state.front, "x") if state.front else "",
                          owner=str(state.owner or ""), pointer=state.pointer)

    def _shows(self, window: OpenWindow, x: int, y: int) -> bool:
        with x11.screen() as now:
            top = now.top_at(x, y)
            return top == self._on_x11(now, window) or (now.is_popup(top) and str(now.owner(top)) == window.owner)

    def _point(self, handle: Any) -> tuple[int, int]:
        component = _component_iface(handle)
        if component is None or "showing" not in _state_names(handle):
            raise DriverError("element_off_screen")
        box = component.get_extents(self._bridge().CoordType.SCREEN)
        x, y = box.x + box.width // 2, box.y + box.height // 2
        with x11.screen() as now:
            whole = now.box(now.root)
        if (box.width < 1 or box.height < 1 or whole is None
                or not (0 <= x < whole[2] and 0 <= y < whole[3])):
            raise DriverError("element_off_screen")
        return x, y

    def _mouse(self) -> _AtspiMouse:
        self._require_input_route()
        return _AtspiMouse(self._bridge())

    # ── acting on a control ──────────────────────────────────────────────

    def _click(self, handle: Any) -> None:
        """AT-SPI's own ``click`` action — the element acts on itself.

        Under Wayland this still needs a consent-based input route to exist,
        because a toolkit may implement the action by synthesising input; the
        check is up front so the refusal is `wayland_input_unavailable` rather
        than a mysterious no-op.
        """
        self._require_input_route()
        action = _action_iface(handle)
        if action is None:
            raise DriverError("element_not_actionable")
        try:
            if not bool(action.do_action(0)):
                raise DriverError("press_failed")
        except DriverError:
            raise
        except Exception as exc:
            raise DriverError("press_failed") from exc

    def _type(self, handle: Any, text: str) -> None:
        """Set the element's text through the EditableText interface.

        Setting the value beats synthesising keystrokes for the same reason as on
        macOS: keys go to whatever is focused now, which may not be the element
        that was matched a moment ago.
        """
        self._require_input_route()
        editable = _editable_iface(handle)
        if editable is None:
            raise DriverError("element_not_editable")
        try:
            if not bool(editable.set_text_contents(text)):
                raise DriverError("type_failed")
        except DriverError:
            raise
        except Exception as exc:
            raise DriverError("type_failed") from exc

    def _set_value(self, handle: Any, value: str) -> None:
        """Move a slider or counter to a number, or give a field its whole content."""
        self._require_input_route()
        held = _iface(handle, "get_value_iface", "get_value")
        if held is not None:
            number = number_for(value, held.get_minimum_value(), held.get_maximum_value())
            if not bool(held.set_current_value(number)):
                raise DriverError("value_not_settable")
            return
        if _editable_iface(handle) is None:
            raise DriverError("value_not_settable")
        self._type(handle, value)

    def _focus(self, handle: Any) -> None:
        """Grab focus through AT-SPI's Component interface.

        Focusing is not clicking: on a control that acts on press, a click to
        focus also does the thing. This changes only where the next keystroke
        lands, which is what "focus this field, then type" actually means.
        """
        self._require_input_route()
        component = _component_iface(handle)
        if component is None:
            raise DriverError("element_not_focusable")
        try:
            if not bool(component.grab_focus()):
                raise DriverError("focus_failed")
        except DriverError:
            raise
        except Exception as exc:
            raise DriverError("focus_failed") from exc

    def _key(self, chord: str) -> None:
        """Press one allowlisted chord through AT-SPI's own key synthesis.

        Deliberately AT-SPI and not uinput/ydotool: those work, and that is the
        problem — they bypass the compositor's consent model, which is the same
        reason they are refused as an input route. Under Wayland this still
        requires a consent-based route to exist, so a chord cannot become the one
        way to sidestep the check every other mutation passes.

        This is the only mutation with no element to re-verify against, so the
        allowlist in ``keys.py`` is the whole check — and it has already run.
        """
        self._require_input_route()
        from agents.core.desktop_drivers.keys import parse_chord

        atspi = self._bridge()
        mods, base = parse_chord(chord)
        keysym = _X_KEYSYMS.get(base)
        with x11.screen() as now:
            code = now.keycode(keysym) if keysym is not None else 0
            held = [now.keycode(_X_MODIFIER_KEYSYMS[m]) for m in mods]
        if not code or not all(held):
            # Parsed but unmapped: refused rather than approximated, because
            # pressing a different key than the card named is worse than none.
            raise DriverError("key_not_mapped")
        kinds = atspi.KeySynthType
        down: list[int] = []
        try:
            for one in held:
                down.append(one)
                if not atspi.generate_keyboard_event(one, None, kinds.PRESS):
                    raise DriverError("key_failed")
            if not atspi.generate_keyboard_event(code, None, kinds.PRESSRELEASE):
                raise DriverError("key_failed")
        except DriverError:
            raise
        except Exception as exc:
            raise DriverError("key_failed") from exc
        finally:
            for one in reversed(down):
                # A modifier left down would change every key the owner presses after this step.
                with contextlib.suppress(Exception):
                    atspi.generate_keyboard_event(one, None, kinds.RELEASE)

    def _scroll(self, handle: Any, direction: str, notches: int) -> None:
        """Move the scroll bar of the area a named element is in, or that it is itself.

        The bar is moved through its own value, so the pointer stays where it is."""
        self._require_input_route()
        axis, sign = _ATSPI_SCROLL[direction]
        bar, node = None, handle
        for _ in range(100):
            if node is None or bar is not None:
                break
            if _text(node, "get_role_name") == "scroll pane":
                bar = next((held for held in (_child(node, index) for index in range(_count(node)))
                            if held is not None and _text(held, "get_role_name") == "scroll bar"
                            and axis in _state_names(held)), None)
            node = node.get_parent()
        value = _iface(bar, "get_value_iface", "get_value") if bar is not None else None
        if value is None:
            raise DriverError("element_not_scrollable")
        try:
            low, high = value.get_minimum_value(), value.get_maximum_value()
            step = value.get_minimum_increment() or (high - low) / _NOTCHES_FOR_ALL
            goal = min(high, max(low, value.get_current_value() + sign * step * int(notches)))
            if not bool(value.set_current_value(goal)):
                raise DriverError("scroll_failed")
        except DriverError:
            raise
        except Exception as exc:
            raise DriverError("scroll_failed") from exc

    def _require_input_route(self) -> None:
        route = self.input_route()
        if not route:
            # Wayland with no portal and no libei. uinput/ydotool would work here
            # and are refused: they bypass the compositor's consent model.
            raise DriverUnavailable("wayland_input_unavailable")

    def _screenshot(self) -> bytes:
        if self._capture is not None:
            return self._capture()
        return capture(self.platform)


class _AtspiMouse:
    """The pointer on X11, moved by AT-SPI's own registry."""

    def __init__(self, atspi: Any) -> None:
        self._atspi = atspi
        self._at = (0, 0)

    def _send(self, event: str) -> None:
        if not self._atspi.generate_mouse_event(*self._at, event):
            raise DriverError("pointer_refused")

    def move(self, x: int, y: int) -> None:
        self._at = (int(x), int(y))
        self._send("abs")

    def press(self, button: str, count: int) -> None:      # noqa: ARG002 - the program counts by itself
        self._send(f"b{_BUTTON_NUMBERS[button]}p")

    def release(self, button: str, count: int) -> None:    # noqa: ARG002
        self._send(f"b{_BUTTON_NUMBERS[button]}r")


# ── small AT-SPI helpers, each tolerant of a missing method ─────────────────

def _text(node: Any, method: str) -> str:
    try:
        value = getattr(node, method)()
    except Exception:
        return ""
    return str(value) if isinstance(value, (str, int, float)) else ""


def _count(node: Any) -> int:
    try:
        count = int(node.get_child_count())
        if count < 0:
            raise ValueError("negative child count")
        return count
    except Exception as exc:
        raise DriverError("element_list_truncated") from exc


def _child(node: Any, index: int) -> Any:
    try:
        return node.get_child_at_index(index)
    except Exception:
        return None


def _number(node: Any, method: str) -> int:
    try:
        return int(getattr(node, method)())
    except Exception:
        return 0


def _state_names(node: Any) -> set[str]:
    """The states a node reports, by their short names (``sensitive``, ``showing``)."""
    try:
        return {str(getattr(state, "value_nick", state)) for state in node.get_state_set().get_states()}
    except Exception:
        return set()


def _iface(node: Any, *spellings: str) -> Any:
    """One interface of a node, or None. AT-SPI renamed these accessors between versions."""
    for name in spellings:
        try:
            iface = getattr(node, name)()
        except Exception:  # nosec B112 - the wrong spelling for this AT-SPI version is an absent method, not an error
            continue
        if iface is not None:
            return iface
    return None


def _action_iface(node: Any) -> Any:
    return _iface(node, "get_action_iface", "get_action")


def _editable_iface(node: Any) -> Any:
    return _iface(node, "get_editable_text_iface", "get_editable_text")


__all__ = [
    "MIN_PORTAL_VERSION",
    "WAYLAND_INPUT_ROUTES",
    "LinuxDesktopDriver",
    "wayland_input_route",
]
