"""base.py — what every real desktop driver has in common.

`WindowsDesktopDriver` (``desktop_host.py``) proved the shape: observe through the
accessibility tree first, act only on a named element, and never touch pixels when
the tree can answer. This module lifts that shape so macOS and Linux drivers are
thin platform adapters rather than three parallel implementations of the same
policy — three copies of a safety rule is three chances to get it wrong.

The rules every driver inherits, none of them platform-specific:

* **Accessibility first, pixels last.** ``observe`` / ``read`` / ``locate`` answer
  from the tree. A screenshot is a separate, explicitly requested action, and the
  visual locator is a *fallback* after the tree has failed to find the element.
* **A mutation needs a named element that exists right now.** ``click`` and
  ``type`` re-snapshot and match by exact name immediately before acting, so a
  stale coordinate from an earlier turn cannot click something else.
* **Every bound is enforced here.** Element counts, name lengths, typed text and
  screenshot bytes are capped by this class, so a platform adapter cannot widen
  them by forgetting to check.
* **`requires_kernel = True`, always.** A real driver may only be reached through
  ``DesktopActionExecutor`` and the Action Kernel. The attribute is set on the
  base class rather than per driver, so a new driver cannot omit it. One caller asks a
  driver directly: ``desktop_access.check_here``, the owner's own check at a terminal with
  no hub, and all it can ask for is one look and one picture.
* **A missing dependency is a refusal, not a crash.** Adapters raise
  :class:`DriverUnavailable` with a reason from the host-probe vocabulary; the
  base turns that into a bounded ``{"ok": False, "reason": …}``.

Nothing here imports a platform library. Adapters import theirs lazily, inside the
call that needs them, so importing this package costs nothing on a CI runner.
"""

from __future__ import annotations

import base64
import inspect
import logging
from collections.abc import Mapping, Sequence
from typing import Any

from agents.core.desktop_drivers.actions import DesktopActions, OpenWindow, first_of
from agents.core.desktop_drivers.contract import (
    BACKGROUND_ACTIONS,
    DISCOVERY_ACTIONS,
    FOREGROUND_ACTIONS,
    MAX_ELEMENTS,
    MAX_NAME_CHARS,
    MAX_SCREENSHOT_BYTES,
    MAX_SCROLL_NOTCHES,
    MAX_TYPE_CHARS,
    MAX_WINDOW_ELEMENTS,
    MUTATE_ACTIONS,
    OBSERVE_ACTIONS,
    SCROLL_DIRECTIONS,
    SUPPORTED_ACTIONS,
    UNTARGETED_ACTIONS,
    DriverError,
    DriverUnavailable,
)

logger = logging.getLogger("jarvis.desktop_drivers")


async def maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


def normalize_element(raw: Mapping[str, Any] | Any, index: int) -> dict[str, Any]:
    """One accessibility element, bounded and flattened to plain JSON.

    Everything a classifier or a model will read passes through here, so this is
    where untrusted UI text stops being arbitrarily long.
    """
    def _field(name: str) -> str:
        value = (
            raw.get(name) if isinstance(raw, Mapping) else getattr(raw, name, None)
        )
        return str(value)[:MAX_NAME_CHARS] if isinstance(value, (str, int, float)) else ""

    return {
        "index": index,
        "name": _field("name"),
        "role": _field("role"),
        "value": _field("value"),
        "text": _field("text"),
        "enabled": bool(
            raw.get("enabled", True) if isinstance(raw, Mapping)
            else getattr(raw, "enabled", True)
        ),
    }


class AccessibilityDriver(DesktopActions):
    """The shared observe/act policy. Adapters implement the seams.

    A subclass provides:
      * ``_elements()`` → a sequence of ``(normalized_dict, native_handle)``
      * ``_click(handle)`` / ``_type(handle, text)``
      * ``_screenshot()`` → PNG bytes
    and may raise :class:`DriverUnavailable` from any of them. What more its system can
    do it adds under the names :mod:`actions` asks for: ``_windows()``,
    ``_window_elements(window, limit)``, ``_element_window(handle)``, ``_activate(window)``,
    ``_in_front(window)``, ``_input_state()``, ``_scroll``, ``_focus``, ``_key``,
    ``_set_value(handle, value)``, ``_mouse()``, ``_point(handle)`` and
    ``_shows(window, x, y)``. A name it leaves out is refused as ``desktop_<name>_unsupported``:
    a fact about the adapter, which the host probe's vocabulary (what a person can change on
    their machine) must not be borrowed for.
    """

    # Set here, not per driver: a new adapter cannot forget it and thereby take
    # the legacy direct path that skips the kernel.
    requires_kernel = True
    platform = "unknown"
    #: What :meth:`perform` accepts; desktop_run advertises it (H296).
    supported_actions = SUPPORTED_ACTIONS

    def __init__(self, *, locator: Any = None, max_type_chars: int = MAX_TYPE_CHARS) -> None:
        self._start_actions()
        self._locator = locator
        self.max_type_chars = max(1, min(int(max_type_chars), MAX_TYPE_CHARS))

    # ── the entry point ──────────────────────────────────────────────────

    async def perform(self, action: str, args: Mapping[str, Any]) -> dict[str, Any]:
        """One governed step. Never raises: a failure is a bounded refusal."""
        act = str(action or "").strip().lower()
        if act not in self.supported_actions:
            return {"ok": False, "reason": "unsupported_action", "action": act}
        params = dict(args or {})
        try:
            if act == "screenshot":
                return await self._do_screenshot()
            if act in DISCOVERY_ACTIONS:
                return await self._discover(act)
            if act in OBSERVE_ACTIONS:
                return await self._do_observe(act, params)
            return await self._act(act, params)
        except DriverError as exc:
            return {"ok": False, "reason": exc.reason, "action": act}
        except Exception:
            # Host exception text can carry window titles and paths; never surface it.
            logger.warning("desktop driver step failed: %s", act, exc_info=True)
            return {"ok": False, "reason": "driver_error", "action": act}

    # ── observing ────────────────────────────────────────────────────────

    async def _read_controls(self, window: OpenWindow | None, limit: int | None = None
                    ) -> tuple[list[tuple[dict, Any]], bool]:
        if window is None:
            most = MAX_ELEMENTS
            raw = await self._call("elements")
        else:
            most = MAX_WINDOW_ELEMENTS
            raw = await self._call("window_elements", window, most + 1)
        rows, truncated = first_of(raw or (), min(most, limit or most))
        out: list[tuple[dict, Any]] = []
        for index, item in enumerate(rows):
            normalized, handle = item if isinstance(item, tuple) else (item, item)
            out.append((normalize_element(normalized, index), handle))
        return out, truncated

    async def _do_observe(self, action: str, args: Mapping[str, Any]) -> dict[str, Any]:
        window = await self._window_of(args)
        if action == "observe":
            # The look before a plan reads the whole of the window the plan then works in.
            snapshot, truncated = await self._read_controls(window, None if args.get("whole") is True else MAX_ELEMENTS)
            return {
                "ok": True, "source": "accessibility", "platform": self.platform,
                "elements": [row for row, _handle in snapshot], "truncated": truncated,
            }
        snapshot, _truncated = await self._read_controls(window)
        query = str(args.get("query") or "").strip()[:MAX_NAME_CHARS]
        if not query:
            return {"ok": False, "reason": "query_required"}
        match = find_element(snapshot, query, exact=False)
        if match is not None:
            row, _handle = match
            if action == "read":
                return {
                    "ok": True, "source": "accessibility",
                    "text": row.get("value") or row.get("text") or row.get("name", ""),
                    "element": row,
                }
            return {"ok": True, "source": "accessibility", "element": row}
        if action == "read":
            return {"ok": False, "reason": "not_found"}
        if window is not None:
            # A picture shows the whole screen, so it cannot answer for one window.
            return {"ok": False, "reason": "not_found", "source": "accessibility"}
        # Only now — the tree could not answer — is the visual fallback allowed.
        return await self._locate_visually(query)

    async def _locate_visually(self, query: str) -> dict[str, Any]:
        """Ask the screen locator, and only if it is provably local.

        A cloud vision model here would ship the owner's screen off the box, so a
        locator that cannot prove it resolves to loopback is refused by name
        rather than quietly used.
        """
        if self._locator is None:
            return {"ok": False, "reason": "not_found", "source": "accessibility"}
        if not bool(getattr(self._locator, "proven_local", False)):
            return {"ok": False, "reason": "local_vlm_not_proven_local"}
        image = await self._capped_screenshot()
        result = await maybe_await(self._locator.locate(query, image))
        if not isinstance(result, Mapping) or not result.get("ok"):
            return {"ok": False, "reason": "not_found", "source": "visual"}
        point = result.get("point")
        if (not isinstance(point, Sequence) or isinstance(point, (str, bytes))
                or len(point) != 2):
            return {"ok": False, "reason": "invalid_locator_result"}
        return {
            "ok": True, "source": "visual", "platform": self.platform,
            "point": [int(point[0]), int(point[1])],
            "confidence": float(result.get("confidence") or 0.0),
        }

    async def _do_screenshot(self) -> dict[str, Any]:
        image = await self._capped_screenshot()
        return {
            "ok": True, "source": "screenshot", "platform": self.platform,
            "mime": "image/png", "bytes": len(image),
            "image_base64": base64.b64encode(image).decode("ascii"),
        }

    async def _capped_screenshot(self) -> bytes:
        image = await self._call("screenshot")
        if not isinstance(image, (bytes, bytearray)):
            raise DriverError("screenshot_failed")
        if len(image) > MAX_SCREENSHOT_BYTES:
            raise DriverError("screenshot_too_large")
        return bytes(image)

    # ── acting ───────────────────────────────────────────────────────────

    def _one(self, rows: list[tuple[dict, Any]], name: str) -> tuple[dict, Any]:
        match = find_element(rows, name, exact=True)
        if match is None:
            raise DriverError("element_not_found")
        return match

    def _did(self, action: str, **more) -> dict[str, Any]:
        return {"ok": True, "action": action, "platform": self.platform, **more}

    async def _seam(self, name: str) -> Any:
        return getattr(self, f"_{name}", None)

    async def close(self) -> None:
        """Let go of anything a step left pressed."""
        try:
            await self.host_calls.run(self.release_inputs)
        except Exception:
            logger.warning("desktop driver could not release its inputs", exc_info=True)

    # ── seams an adapter implements ──────────────────────────────────────

    def _elements(self) -> Any:  # pragma: no cover - abstract
        raise DriverUnavailable("desktop_dependency_unavailable")

    def _click(self, handle: Any) -> Any:  # pragma: no cover - abstract
        raise DriverUnavailable("desktop_dependency_unavailable")

    def _type(self, handle: Any, text: str) -> Any:  # pragma: no cover - abstract
        raise DriverUnavailable("desktop_dependency_unavailable")

    def _screenshot(self) -> Any:  # pragma: no cover - abstract
        raise DriverUnavailable("wayland_capture_unavailable")

    # An adapter that has not written one of these is refused by that name and keeps
    # working for the rest, instead of breaking the day the vocabulary grew.
    _key: Any = None
    _scroll: Any = None
    _focus: Any = None


class UnavailableDriver:
    """Stands in when this host has no usable driver, and refuses every step.

    NOT a null driver: a null one records a step and answers "deferred", which
    reads like the work is pending. This one answers the host probe's own reason
    every time, so a caller learns *why* the desktop cannot be driven at the same
    place it would have learned that a step failed.

    It still carries ``requires_kernel``, so the ordering the product promises is
    preserved: the posture flags (`JARVIS_UNIFIED_ACTION_API`,
    `JARVIS_ACTION_KERNEL`) are checked by the executor BEFORE this driver is
    reached. The owner therefore sees "the feature is off" before "your machine
    cannot do it" — which is the right order, because turning it on is their
    first step and the host question only matters afterwards.
    """

    requires_kernel = True

    def __init__(self, reason: str, *, hint: str = "", platform: str = "") -> None:
        self.reason = str(reason or "desktop_platform_unsupported")
        self.hint = str(hint or "")
        self.platform = str(platform or "")

    async def perform(self, action: str, args: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "ok": False, "reason": self.reason, "hint": self.hint,
            "platform": self.platform, "action": str(action or ""),
        }


def find_element(
    snapshot: Sequence[tuple[dict, Any]], query: str, *, exact: bool
) -> tuple[dict, Any] | None:
    """Match by name, then by role/text. ``exact`` is required for a mutation.

    Exactness matters: a substring match is fine for "where is the Save button",
    and dangerous for "click Save" when the screen also holds "Save and delete".
    """
    needle = query.strip().casefold()
    if not needle:
        return None
    named = [(row, handle) for row, handle in snapshot
             if row.get("name", "").strip().casefold() == needle]
    if exact:
        if len(named) > 1:
            raise DriverError("element_ambiguous")
        return named[0] if named else None
    if named:
        return named[0]
    for row, handle in snapshot:
        haystack = " ".join(
            str(row.get(key, "")) for key in ("name", "role", "value", "text")
        ).lower()
        if needle in haystack:
            return row, handle
    return None


__all__ = [
    "BACKGROUND_ACTIONS",
    "FOREGROUND_ACTIONS",
    "MAX_ELEMENTS",
    "MAX_NAME_CHARS",
    "MAX_SCREENSHOT_BYTES",
    "MAX_SCROLL_NOTCHES",
    "MAX_TYPE_CHARS",
    "MAX_WINDOW_ELEMENTS",
    "MUTATE_ACTIONS",
    "OBSERVE_ACTIONS",
    "SCROLL_DIRECTIONS",
    "SUPPORTED_ACTIONS",
    "UNTARGETED_ACTIONS",
    "AccessibilityDriver",
    "DriverError",
    "DriverUnavailable",
    "UnavailableDriver",
    "find_element",
    "maybe_await",
    "normalize_element",
]
