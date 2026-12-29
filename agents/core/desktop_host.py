"""Optional, isolated Windows host driver for governed desktop actions.

The module owns no approval policy.  It is an actuation seam for
``GovernedDesktop`` and therefore requires the Action Kernel
(``requires_kernel = True``).  Optional Windows dependencies are imported only when
the corresponding host operation is first used, keeping normal CI dependency-free.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import inspect
import io
import itertools
import math
import os
import re
import subprocess  # nosec B404
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from agents.core.desktop_drivers import windows_input, windows_system
from agents.core.desktop_drivers.actions import (
    DesktopActions,
    InputState,
    OpenWindow,
    first_of,
    number_for,
    on_or_off,
    whole_level,
)
from agents.core.desktop_drivers.contract import (
    DISCOVERY_ACTIONS,
    MAX_ELEMENTS,
    MAX_SCROLL_NOTCHES,
    MAX_WINDOW_ELEMENTS,
    MUTATE_ACTIONS,
    OBSERVE_ACTIONS,
    SCROLL_DIRECTIONS,
    SYSTEM_ACTIONS,
    DriverError,
)
from agents.core.env_config import env_flag

_APP_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
# The vocabulary is the one every driver shares, so a plan that works on macOS does not
# silently do nothing on Windows. ``launch`` and the system actions (sound, brightness,
# media keys, lock, display) are the deliberate exceptions: only this driver has them.
_OBSERVE_ACTIONS = OBSERVE_ACTIONS
_MUTATE_ACTIONS = MUTATE_ACTIONS | SYSTEM_ACTIONS | {"launch"}
#: What a system action is given, as (its name in the step, the check). The others take nothing.
_SYSTEM_ARGUMENT = {"volume_set": ("level", whole_level), "brightness_set": ("level", whole_level),
                    "volume_mute": ("on", on_or_off)}
_MAX_SCROLL_NOTCHES = MAX_SCROLL_NOTCHES
_SCROLL_DIRECTIONS = SCROLL_DIRECTIONS
#: Show the window of a started program without making it the active one.
_SHOW_WITHOUT_FOCUS = 4
_FOCUS_WITHIN = 0.5
_LOCAL_PROVENANCE = frozenset({"local", "local-only", "local_only", "strict-local", "strict_local"})
_MAX_LOCAL_NUMERIC_MAGNITUDE = 1_000_000_000


class DesktopHostError(RuntimeError):
    """Base class for bounded desktop-host failures."""


class DesktopHostDisabled(DesktopHostError):
    """Desktop host actuation was not explicitly enabled and isolated."""


class DesktopDependencyUnavailable(DesktopHostError):
    """An optional host dependency is unavailable."""


class _ScreenshotTooLarge(DesktopHostError):
    """Screenshot bytes exceeded the configured budget before encoding."""


async def _resolve(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


async def _call_host(callable_: Callable[..., Any], /, *args, **kwargs) -> Any:
    is_async = inspect.iscoroutinefunction(callable_) or inspect.iscoroutinefunction(
        callable_.__call__
    )
    if is_async:
        return await callable_(*args, **kwargs)
    return await _resolve(await asyncio.to_thread(callable_, *args, **kwargs))


class _PywinautoBackend:
    """Small dependency-lazy adapter over pywinauto's UIA backend."""

    def __init__(self) -> None:
        try:
            from pywinauto import Desktop
        except ImportError:
            raise DesktopDependencyUnavailable("Windows accessibility backend is unavailable") from None
        self._desktop = Desktop(backend="uia")

    def accessibility_elements(self):
        for window in self._desktop.windows():
            controls = [window]
            with contextlib.suppress(Exception):
                controls.extend(window.descendants())
            yield from self._described(controls)

    @staticmethod
    def _described(controls):
        for control in controls:
            with contextlib.suppress(Exception):          # a control that went away while it was read
                info = control.element_info
                yield {
                    "name": getattr(info, "name", ""),
                    "role": getattr(info, "control_type", ""),
                    "automation_id": getattr(info, "automation_id", ""),
                    "enabled": bool(control.is_enabled()),
                    "_control": control,
                }

    # ── windows and the front of the screen ─────────────────────────────

    @staticmethod
    def _open_window(wrapper) -> OpenWindow:
        info = wrapper.element_info
        hwnd, pid = int(info.handle or 0), int(info.process_id or 0)
        return OpenWindow(
            key=windows_input.key_of(hwnd), title=str(info.name or ""), app=windows_input.program_name(pid),
            focused=hwnd == windows_input.front(), owner=str(pid), handle=wrapper,
            popup=info.control_type == "Menu" or info.class_name == "#32768",
        )

    def windows(self) -> list[OpenWindow]:
        out = []
        for wrapper in self._desktop.windows():
            with contextlib.suppress(Exception):          # a window that closed while it was read
                out.append(self._open_window(wrapper))
        return out

    def window_elements(self, window: OpenWindow, limit: int):
        """The controls of one window, and of a menu its program has open over it. A window
        that cannot be read is a failure here: what it says has to be known before a step."""
        menus = [one for one in self.windows() if one.popup and one.owner == window.owner]
        wrappers = [window.handle, *(menu.handle for menu in menus)]
        found = itertools.chain.from_iterable([wrapper, *wrapper.descendants()] for wrapper in wrappers)
        return list(itertools.islice(self._described(found), limit))

    def element_window(self, element) -> OpenWindow:
        return self._open_window(_control_of(element).top_level_parent())

    @staticmethod
    def activate(window: OpenWindow) -> None:
        windows_input.bring_front(int(window.key, 16))

    @staticmethod
    def in_front(window: OpenWindow) -> bool:
        return windows_input.is_front(int(window.key, 16))

    @staticmethod
    def input_state() -> InputState:
        hwnd = windows_input.front()
        return InputState(window=windows_input.key_of(hwnd) if hwnd else "",
                          owner=str(windows_input.owner_of(hwnd)) if hwnd else "", pointer=windows_input.pointer())

    @staticmethod
    def point(element) -> tuple[int, int]:
        control = _control_of(element)
        box = control.rectangle()
        x, y = (box.left + box.right) // 2, (box.top + box.bottom) // 2
        hidden = False
        with contextlib.suppress(Exception):
            hidden = bool(control.element_info.element.CurrentIsOffscreen)
        if hidden or box.right <= box.left or box.bottom <= box.top or not windows_input.on_screen(x, y):
            raise DriverError("element_off_screen")
        return x, y

    def shows(self, window: OpenWindow, x: int, y: int) -> bool:
        top = windows_input.key_of(windows_input.window_at(x, y))
        return top == window.key or any(one.popup and one.key == top and one.owner == window.owner
                                        for one in self.windows())

    @staticmethod
    def mouse() -> windows_input.WindowsMouse:
        return windows_input.WindowsMouse()

    @staticmethod
    def click(element) -> None:
        _control_of(element).invoke()

    @staticmethod
    def type(element, text: str) -> None:
        control = _control_of(element)
        setter = getattr(control, "set_edit_text", None)          # only on what reports the type Edit
        if callable(setter):
            setter(text)
            return
        value = _pattern(control, "iface_value")
        if value is None or bool(getattr(value, "CurrentIsReadOnly", False)):
            raise DriverError("element_not_editable")
        value.SetValue(text)

    @staticmethod
    def set_value(element, value: str) -> None:
        """Move a slider or counter to a number, or give a field its whole content."""
        control = _control_of(element)
        ranged = _pattern(control, "iface_range_value")
        if ranged is not None and not bool(getattr(ranged, "CurrentIsReadOnly", False)):
            ranged.SetValue(number_for(value, float(ranged.CurrentMinimum), float(ranged.CurrentMaximum)))
            return
        held = _pattern(control, "iface_value")
        if held is None or bool(getattr(held, "CurrentIsReadOnly", False)):
            raise DriverError("value_not_settable")
        held.SetValue(value)

    @staticmethod
    def focus(element) -> None:
        control = _control_of(element)
        control.set_focus()
        has_it, takes_it = (getattr(control, name, None) for name in ("has_keyboard_focus", "is_keyboard_focusable"))
        if not callable(has_it) or not callable(takes_it) or not takes_it():
            return
        until = time.monotonic() + _FOCUS_WITHIN
        while not has_it():
            if time.monotonic() > until:
                raise DriverError("focus_failed")         # pywinauto only warns; the next key would go elsewhere
            time.sleep(0.05)

    @staticmethod
    def scroll(element, direction: str, notches: int) -> None:
        try:
            _control_of(element).scroll(_UIA_SCROLL_AXIS[direction], _UIA_SCROLL_AMOUNT[direction], int(notches))
        except AttributeError:                            # what pywinauto raises for a control without a scroll pattern
            raise DriverError("element_not_scrollable") from None

    @staticmethod
    def key(chord: str) -> None:
        """Send one allowlisted chord through pywinauto's keyboard module.

        The chord reached here through ``keys.canonical_chord``, so it is one of a
        finite set; this only translates that set into pywinauto's own syntax. A
        chord is never passed through as typed.
        """
        from pywinauto import keyboard

        keys = _pywinauto_chord(chord)
        try:
            keyboard.send_keys(keys, pause=0.0)
        except Exception:
            if _PYWINAUTO_WIN_DOWN in keys:
                with contextlib.suppress(Exception):
                    keyboard.send_keys(_PYWINAUTO_WIN_UP, pause=0.0)
            raise

    # ── the computer itself ─────────────────────────────────────────────
    volume_set = staticmethod(windows_system.volume_set)
    volume_mute = staticmethod(windows_system.volume_mute)
    brightness_set = staticmethod(windows_system.brightness_set)
    media_playpause = staticmethod(windows_system.media_playpause)
    media_next = staticmethod(windows_system.media_next)
    media_prev = staticmethod(windows_system.media_prev)
    lock_screen = staticmethod(windows_system.lock_screen)
    sleep_display = staticmethod(windows_system.sleep_display)

    def close(self) -> None:
        self._desktop = None


def _control_of(element) -> Any:
    return element.get("_control") if isinstance(element, Mapping) else element


def _pattern(control, name: str) -> Any:
    """One UI Automation pattern of a control, or None when it does not have it."""
    try:
        return getattr(control, name, None)
    except Exception:                                      # pywinauto raises its own NoPatternInterfaceError
        return None


# pywinauto's ``scroll`` takes (axis, amount, count). The direction names describe
# what the reader sees moving, so "down" scrolls the content down the screen.
_UIA_SCROLL_AXIS: Mapping[str, str] = {
    "up": "up", "down": "down", "left": "left", "right": "right",
}
_UIA_SCROLL_AMOUNT: Mapping[str, str] = {
    "up": "line", "down": "line", "left": "line", "right": "line",
}

# pywinauto's send_keys syntax. ``^`` / ``%`` / ``+`` are *held* modifier
# prefixes; the Win key is not one of them — ``{VK_LWIN}`` on its own presses AND
# releases it, so a naive prefix would tap Win and then send the rest without it.
# Win is therefore emitted as an explicit down/up pair around the whole chord.
_PYWINAUTO_MODIFIERS: Mapping[str, str] = {
    "ctrl": "^", "alt": "%", "shift": "+",
}
_PYWINAUTO_WIN_DOWN = "{VK_LWIN down}"
_PYWINAUTO_WIN_UP = "{VK_LWIN up}"
_PYWINAUTO_KEYS: Mapping[str, str] = {
    "enter": "{ENTER}", "return": "{ENTER}", "tab": "{TAB}", "escape": "{ESC}",
    "space": "{SPACE}", "backspace": "{BACKSPACE}", "delete": "{DELETE}",
    "up": "{UP}", "down": "{DOWN}", "left": "{LEFT}", "right": "{RIGHT}",
    "home": "{HOME}", "end": "{END}", "pageup": "{PGUP}", "pagedown": "{PGDN}",
    **{f"f{n}": f"{{F{n}}}" for n in range(1, 13)},
}


def _pywinauto_chord(chord: str) -> str:
    """One canonical chord in pywinauto's send_keys syntax.

    The chord already passed ``keys.canonical_chord``, so this only translates a
    finite set; nothing is ever passed through as typed.
    """
    from agents.core.desktop_drivers.keys import parse_chord

    mods, base = parse_chord(chord)
    prefix = "".join(_PYWINAUTO_MODIFIERS[m] for m in mods if m in _PYWINAUTO_MODIFIERS)
    body = prefix + _PYWINAUTO_KEYS.get(base, base)
    if "cmd" in mods:
        # Held explicitly, and released explicitly: a Win key left down outlives
        # this step and changes every key the owner presses afterwards.
        return f"{_PYWINAUTO_WIN_DOWN}{body}{_PYWINAUTO_WIN_UP}"
    return body


def _default_screenshotter() -> bytes:
    try:
        from PIL import ImageGrab
    except ImportError:
        raise DesktopDependencyUnavailable("Windows screenshot backend is unavailable") from None
    image = ImageGrab.grab()
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


class WindowsDesktopDriver(DesktopActions):
    """Bounded accessibility-first host driver for an isolated Windows desktop."""

    requires_kernel = True
    #: What :meth:`perform` accepts; desktop_run advertises it (H296).
    supported_actions = _OBSERVE_ACTIONS | _MUTATE_ACTIONS

    def __init__(
        self,
        *,
        host_enabled: bool = False,
        isolated: bool = False,
        backend_factory: Callable[[], Any] | None = None,
        screenshotter: Callable[[], Any] | None = None,
        local_vlm_locator: Callable[..., Any] | None = None,
        app_launchers: Mapping[str, Sequence[str]] | None = None,
        max_elements: int = MAX_ELEMENTS,
        max_text_chars: int = 512,
        max_type_chars: int = 20_000,
        max_screenshot_bytes: int = 5_000_000,
    ) -> None:
        for label, value in (("host_enabled", host_enabled), ("isolated", isolated)):
            if type(value) is not bool:
                raise TypeError(f"{label} must be a literal bool")
        for label, value in (
            ("max_elements", max_elements),
            ("max_text_chars", max_text_chars),
            ("max_type_chars", max_type_chars),
            ("max_screenshot_bytes", max_screenshot_bytes),
        ):
            if int(value) <= 0:
                raise ValueError(f"{label} must be positive")

        self._start_actions()
        self.host_enabled = host_enabled
        self.isolated = isolated
        self.max_elements = int(max_elements)
        self.max_text_chars = self.max_name_chars = int(max_text_chars)
        self.max_type_chars = int(max_type_chars)
        self.max_screenshot_bytes = int(max_screenshot_bytes)
        self._backend_factory = backend_factory or _PywinautoBackend
        self._screenshotter = screenshotter or _default_screenshotter
        self._local_vlm_locator = local_vlm_locator
        self._app_launchers = self._normalize_launchers(app_launchers or {})
        self._backend = None

    @classmethod
    def from_env(cls, **kwargs) -> WindowsDesktopDriver:
        """Construct only after both explicit host and isolation opt-ins are enabled."""
        if not env_flag("JARVIS_DESKTOP_HOST") or not env_flag("JARVIS_DESKTOP_ISOLATED"):
            raise DesktopHostDisabled("isolated desktop host actuation is disabled")
        kwargs.setdefault("host_enabled", True)
        kwargs.setdefault("isolated", True)
        return cls(**kwargs)

    async def __aenter__(self) -> WindowsDesktopDriver:
        self._ensure_enabled()
        return self

    async def __aexit__(self, *_exc) -> None:
        await self.close()

    async def perform(self, action: str, args: dict) -> dict:
        """Perform one already-governed action with bounded, redacted results."""
        self._ensure_enabled()
        if not isinstance(args, Mapping):
            return {"ok": False, "reason": "invalid_args"}
        action = str(action or "").strip().lower()
        try:
            if action in DISCOVERY_ACTIONS:
                return await self._discover(action)
            if action in _OBSERVE_ACTIONS:
                return await self._observe(action, dict(args))
            if action == "launch":
                return await self._launch(dict(args))
            if action in SYSTEM_ACTIONS:
                return await self._system(action, args)
            if action in _MUTATE_ACTIONS:
                return await self._act(action, dict(args))
            return {"ok": False, "reason": "unsupported_action"}
        except DriverError as exc:
            return {"ok": False, "reason": exc.reason}
        except _ScreenshotTooLarge:
            return {"ok": False, "reason": "screenshot_too_large"}
        except DesktopDependencyUnavailable:
            return {"ok": False, "reason": "desktop_dependency_unavailable"}
        except Exception:
            # Never carry host exception text, paths, titles, or dependency details upward.
            return {"ok": False, "reason": "desktop_host_failed"}

    async def close(self) -> None:
        """Idempotently release an accessibility backend if one was started."""
        with contextlib.suppress(Exception):
            await self.host_calls.run(self.release_inputs)
        backend, self._backend = self._backend, None
        if backend is None:
            return
        close = getattr(backend, "close", None)
        if close is None:
            return
        try:
            await _call_host(close)
        except Exception:
            # Cleanup failure is intentionally redacted and cannot turn into raw audit text.
            return

    def _ensure_enabled(self) -> None:
        if not self.host_enabled or not self.isolated:
            raise DesktopHostDisabled("isolated desktop host actuation is disabled")

    async def _ensure_backend(self):
        if self._backend is None:
            self._backend = await _call_host(self._backend_factory)
        return self._backend

    async def _seam(self, name: str) -> Any:
        return getattr(await self._ensure_backend(), "accessibility_elements" if name == "elements" else name, None)

    async def _observe(self, action: str, args: dict) -> dict:
        if action == "screenshot":
            image = await self._screenshot_bytes()
            return {
                "ok": True,
                "source": "screenshot",
                "mime": "image/png",
                "bytes": len(image),
                "image_base64": base64.b64encode(image).decode("ascii"),
            }

        window = await self._window_of(args)
        limit = self.max_elements if action == "observe" and args.get("whole") is not True else None
        snapshot, truncated = await self._read_controls(window, limit)
        if action == "observe":
            return {
                "ok": True,
                "source": "accessibility",
                "elements": [normalized for normalized, _raw in snapshot],
                "truncated": truncated,
            }

        query = self._bounded_arg(args.get("query"))
        if not query:
            return {"ok": False, "reason": "query_required"}
        match = self._find(snapshot, query)
        if match is not None:
            normalized, _raw = match
            if action == "read":
                text = normalized.get("value") or normalized.get("text") or normalized.get("name", "")
                return {
                    "ok": True,
                    "source": "accessibility",
                    "text": text,
                    "element": normalized,
                }
            return {"ok": True, "source": "accessibility", "element": normalized}

        if action == "read":
            return {"ok": False, "reason": "not_found"}
        if window is not None:
            # A picture shows the whole screen, so it cannot answer for one window.
            return {"ok": False, "reason": "not_found"}
        return await self._locate_with_local_vlm(query)

    async def _launch(self, args: dict) -> dict:
        raw_key = args.get("app")
        if not isinstance(raw_key, str):
            return {"ok": False, "reason": "invalid_app_key"}
        key = raw_key.strip().lower()
        if not _APP_KEY_RE.fullmatch(key):
            return {"ok": False, "reason": "invalid_app_key"}
        refused = self.launch_refusal(key)
        if refused is not None:
            return {"ok": False, **refused}
        from agents.core.desktop_launchers import not_started_detail
        from agents.core.environments import scrub_child_env

        # argv comes from the owner configuration; request-provided arguments never enter it.
        # The program starts without the hub's keys, and a console program in its own window
        # rather than in the hub's.
        # It is asked to appear without taking the front; a program can still decide otherwise.
        quietly = {}
        if hasattr(subprocess, "STARTUPINFO"):
            quietly["startupinfo"] = subprocess.STARTUPINFO(
                dwFlags=subprocess.STARTF_USESHOWWINDOW, wShowWindow=_SHOW_WITHOUT_FOCUS)
        try:
            await _call_host(
                subprocess.Popen, list(self._app_launchers[key]), shell=False,
                env=scrub_child_env(os.environ),
                creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0), **quietly,
            )
        except OSError:
            return {"ok": False, "reason": "app_launch_failed", "detail": not_started_detail(key)}
        return {"ok": True, "action": "launch", "app": key}

    async def _system(self, action: str, args: Mapping[str, Any]) -> dict:
        """One change of the computer itself, with what the system says it is now."""
        given: dict[str, Any] = {}
        if action in _SYSTEM_ARGUMENT:
            name, checked = _SYSTEM_ARGUMENT[action]
            given[name] = checked(args.get(name))
        now = await self._call(action, *given.values())
        return self._did(action, **{**given, **(now if isinstance(now, Mapping) else {})})

    def launch_refusal(self, app: str) -> dict | None:
        """``{"reason", ...}`` when this driver has no program for *app*, else None."""
        if app in self._app_launchers:
            return None
        from agents.core.desktop_launchers import APPS, NOT_SET, not_set_detail

        if app in APPS:
            return {"reason": NOT_SET, "detail": not_set_detail(app)}
        return {"reason": "app_not_allowlisted"}

    async def _read_controls(self, window: OpenWindow | None, limit: int | None = None
                    ) -> tuple[list[tuple[dict, Any]], bool]:
        if window is None:
            most = self.max_elements
            raw_elements = await self._call("elements")
        else:
            most = max(self.max_elements, MAX_WINDOW_ELEMENTS)
            raw_elements = await self._call("window_elements", window, most + 1)
        bounded, truncated = await self.host_calls.run(first_of, raw_elements or (), min(most, limit or most))
        return [(self._normalize_element(raw, index), raw) for index, raw in enumerate(bounded)], truncated

    def _one(self, rows: list[tuple[dict, Any]], name: str) -> tuple[dict, Any]:
        """The one control with exactly this name, compared before the name is cut for display."""
        wanted = name.casefold()
        found = [(row, raw) for row, raw in rows
                 if str(self._element_value(raw, "name") or "").strip().casefold() == wanted]
        if len(found) > 1:
            raise DriverError("element_ambiguous")
        if not found:
            raise DriverError("element_not_found")
        return found[0]

    def _normalize_element(self, raw: Any, index: int) -> dict:
        normalized: dict[str, Any] = {"id": f"element-{index}"}
        for field in ("name", "role", "text", "value", "automation_id"):
            value = self._element_value(raw, field)
            if value not in (None, ""):
                normalized[field] = str(value)[: self.max_text_chars]
        enabled = self._element_value(raw, "enabled")
        if isinstance(enabled, bool):
            normalized["enabled"] = enabled
        return normalized

    @staticmethod
    def _element_value(raw: Any, field: str) -> Any:
        if isinstance(raw, Mapping):
            return raw.get(field)
        return getattr(raw, field, None)

    def _bounded_arg(self, value: Any) -> str:
        if not isinstance(value, str):
            return ""
        return value.strip()[: self.max_text_chars]

    @staticmethod
    def _find(snapshot: list[tuple[dict, Any]], query: str):
        wanted = query.casefold()
        for normalized, raw in snapshot:
            name = str(normalized.get("name", "")).casefold()
            if name == wanted:
                return normalized, raw
        for normalized, raw in snapshot:
            for field in ("name", "text", "value", "role", "automation_id"):
                if wanted in str(normalized.get(field, "")).casefold():
                    return normalized, raw
        return None

    async def _locate_with_local_vlm(self, query: str) -> dict:
        locator = self._local_vlm_locator
        if locator is None:
            return {"ok": False, "reason": "not_found"}
        if not self._is_proven_local(locator):
            return {"ok": False, "reason": "local_vlm_not_proven_local"}
        image = await self._screenshot_bytes()
        result = await _call_host(locator, query=query, screenshot=image)
        if not isinstance(result, Mapping) or not result:
            return {"ok": False, "reason": "not_found"}
        normalized = self._normalize_local_result(result)
        if not normalized:
            return {"ok": False, "reason": "local_vlm_result_invalid"}
        return {
            "ok": True,
            "source": "local_vlm",
            "provenance": "local",
            "element": normalized,
        }

    @staticmethod
    def _is_proven_local(locator: Any) -> bool:
        if getattr(locator, "is_local", False) is True:
            return True
        if getattr(locator, "local_only", False) is True:
            return True
        provenance = str(getattr(locator, "provenance", "")).strip().lower()
        return provenance in _LOCAL_PROVENANCE

    def _normalize_local_result(self, result: Mapping) -> dict:
        normalized = {}
        for key, value in itertools.islice(result.items(), 16):
            safe_key = str(key)[:64]
            if isinstance(value, str):
                normalized[safe_key] = value[: self.max_text_chars]
            elif (
                value is None
                or isinstance(value, bool)
                or (isinstance(value, int) and abs(value) <= _MAX_LOCAL_NUMERIC_MAGNITUDE)
                or (
                    isinstance(value, float)
                    and math.isfinite(value)
                    and abs(value) <= _MAX_LOCAL_NUMERIC_MAGNITUDE
                )
            ):
                normalized[safe_key] = value
        return normalized

    async def _screenshot_bytes(self) -> bytes:
        image = await _call_host(self._screenshotter)
        if not isinstance(image, (bytes, bytearray, memoryview)):
            raise DesktopHostError("desktop screenshot failed")
        value = bytes(image)
        if len(value) > self.max_screenshot_bytes:
            raise _ScreenshotTooLarge("screenshot exceeds configured byte budget")
        return value

    @staticmethod
    def _normalize_launchers(values: Mapping[str, Sequence[str]]) -> dict[str, tuple[str, ...]]:
        normalized: dict[str, tuple[str, ...]] = {}
        for raw_key, raw_argv in values.items():
            if not isinstance(raw_key, str):
                continue
            key = raw_key.strip().lower()
            if not _APP_KEY_RE.fullmatch(key):
                continue
            if isinstance(raw_argv, (str, bytes)):
                continue
            argv = tuple(raw_argv)
            if not argv or len(argv) > 16:
                continue
            if not all(isinstance(part, str) and 0 < len(part) <= 2_048 for part in argv):
                continue
            normalized[key] = argv
        return normalized


__all__ = [
    "DesktopDependencyUnavailable",
    "DesktopHostDisabled",
    "DesktopHostError",
    "WindowsDesktopDriver",
]
