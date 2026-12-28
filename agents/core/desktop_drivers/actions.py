"""actions.py: how a step is carried out, the same on Windows, macOS and Linux.

A driver brings what its system can do (its *seams*: read a window, press a control, move
the pointer). What is decided is decided here, once: which window a step means, that a
name fits exactly one control in it, whether that control can be used, that the pointer
only goes where the named window really lies on top, and whether a step that should have
stayed in the background did.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import re
import threading
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from agents.core.desktop_drivers.contract import (
    BACKGROUND_ACTIONS,
    DEFAULT_SCROLL_NOTCHES,
    MAX_NAME_CHARS,
    MAX_SCROLL_NOTCHES,
    MAX_VALUE_CHARS,
    MAX_WINDOWS,
    POINTER_CLICKS,
    SCROLL_DIRECTIONS,
    DriverError,
)
from agents.core.desktop_drivers.pointer import PointerWork

#: How long one call into the system may take. A program that hangs holds up whoever asks it.
STEP_SECONDS = 60.0
#: How long a cancelled step is waited for: a drag needs a moment to go back and let go.
ENDS_WITHIN = 5.0
#: A program that comes to the front by itself does so a moment after it was used.
FOCUS_SETTLE = 0.15
_FRONT_WITHIN = 1.5

_WINDOW_REF = re.compile(r"(?P<title>.*) \[#(?P<key>[0-9a-z]{1,32})\]", re.DOTALL)
_NO_TITLE = "(no title)"


def shown_title(title: Any, limit: int = MAX_NAME_CHARS) -> str:
    """A title as one plain line: what is approved must read the way it is written, so a
    line break or a character that turns the text around becomes a space."""
    text = "".join(ch if ch.isprintable() else " " for ch in str(title or "")[:limit * 4])
    return " ".join(text.split())[:limit].strip()


@dataclass(frozen=True)
class OpenWindow:
    """One window as the system knows it now. ``key`` stays the same while it is open."""

    key: str
    title: str
    app: str = ""
    focused: bool = False
    #: The process it belongs to, comparable with :class:`InputState`.
    owner: str = ""
    #: A menu or list that a program opened over its window, not a window of its own.
    popup: bool = False
    handle: Any = field(default=None, repr=False, compare=False)

    @property
    def ref(self) -> str:
        """What a step names it by when a title alone would not do."""
        return f"{shown_title(self.title) or _NO_TITLE} [#{self.key}]"


@dataclass(frozen=True)
class InputState:
    """Who has the front of the screen (nobody, when it says nothing), and where the pointer is."""

    window: str = ""
    owner: str = ""
    pointer: tuple[int, int] | None = None


class HostCalls:
    """Runs calls into the system off the event loop, and knows when one is still going."""

    def __init__(self) -> None:
        #: Set by the runtime: has the owner taken the desktop?
        self.stop_requested: Callable[[], bool] = lambda: False
        self._cancelled = threading.Event()
        self._running: set[asyncio.Future] = set()

    def stopped(self) -> bool:
        return self._cancelled.is_set() or bool(self.stop_requested())

    async def run(self, fn: Callable[..., Any], /, *args, **kwargs) -> Any:
        if inspect.iscoroutinefunction(fn) or inspect.iscoroutinefunction(type(fn).__call__):
            return await fn(*args, **kwargs)
        work = asyncio.ensure_future(asyncio.to_thread(fn, *args, **kwargs))
        self._running.add(work)
        work.add_done_callback(self._ended)
        try:
            done, _ = await asyncio.wait({work}, timeout=STEP_SECONDS)
        except asyncio.CancelledError:
            # The thread goes on whatever happens to this task. Tell it to stop, and give it
            # the moment it needs to let go of the pointer.
            self._cancelled.set()
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.wait({work}, timeout=ENDS_WITHIN)
            raise
        if not done:
            self._cancelled.set()
            raise DriverError("no_answer_in_time")
        value = work.result()
        return await value if inspect.isawaitable(value) else value

    def _ended(self, work: asyncio.Future) -> None:
        self._running.discard(work)
        if not work.cancelled():
            work.exception()                     # read, so that nobody warns about it later

    def when_idle(self, then: Callable[[], None]) -> None:
        """*then* now, or when the last call that is still going has ended."""
        left = set(self._running)
        if not left:
            then()
            return

        def one_ended(work: asyncio.Future) -> None:
            left.discard(work)
            if not left:
                then()

        for work in tuple(left):
            work.add_done_callback(one_ended)


class DesktopActions:
    """The shared part of every driver. A driver answers :meth:`_seam` and :meth:`_read_controls`."""

    max_name_chars = MAX_NAME_CHARS
    max_type_chars = 4_000
    focus_settle = FOCUS_SETTLE

    def _start_actions(self) -> None:
        self.host_calls = HostCalls()
        #: The window each name meant when this plan first used it.
        self._meant: dict[str, str] = {}
        self._pointer: PointerWork | None = None

    # ── what a driver provides ───────────────────────────────────────────

    async def _seam(self, name: str) -> Callable[..., Any] | None:  # pragma: no cover - abstract
        raise NotImplementedError

    async def _read_controls(self, window: OpenWindow | None, limit: int | None = None
                    ) -> tuple[list[tuple[dict, Any]], bool]:  # pragma: no cover - abstract
        raise NotImplementedError

    def _one(self, rows: list[tuple[dict, Any]], name: str) -> tuple[dict, Any]:  # pragma: no cover - abstract
        raise NotImplementedError

    def _did(self, action: str, **more) -> dict[str, Any]:
        return {"ok": True, "action": action, **more}

    async def _call(self, name: str, *args, gap: str = "") -> Any:
        """One seam, or the plain word that nobody wrote it for this system."""
        seam = await self._seam(name)
        if not callable(seam):
            raise DriverError(f"desktop_{gap or name}_unsupported")
        return await self.host_calls.run(seam, *args)

    # ── windows ──────────────────────────────────────────────────────────

    async def _windows_now(self) -> list[OpenWindow]:
        return list(await self._call("windows"))

    async def _discover(self, action: str) -> dict[str, Any]:
        windows = [one for one in await self._windows_now() if not one.popup]
        if action == "list_windows":
            rows = [{"window": one.ref, "title": shown_title(one.title), "app": shown_title(one.app),
                     "focused": one.focused} for one in windows]
            return self._did(action, windows=rows[:MAX_WINDOWS], truncated=len(rows) > MAX_WINDOWS)
        apps: dict[str, dict[str, Any]] = {}
        for one in windows:
            row = apps.setdefault(one.owner or one.app, {"app": shown_title(one.app), "windows": 0, "focused": False})
            row["windows"] += 1
            row["focused"] = row["focused"] or one.focused
        return self._did(action, apps=list(apps.values())[:MAX_WINDOWS], truncated=len(apps) > MAX_WINDOWS)

    async def _window_of(self, args: Mapping[str, Any]) -> OpenWindow | None:
        """The one window a step names, or None when it names none. Never the nearest one."""
        raw = args.get("window")
        if raw is None:
            return None
        wanted = raw.strip() if isinstance(raw, str) else ""
        if not wanted:
            raise DriverError("window_not_found")
        windows = await self._windows_now()
        # A title changes while one works ("*" in front once a text is unsaved), and another
        # window can take it over. So a plan keeps to the window it began with.
        if wanted in self._meant:
            same = [one for one in windows if one.key == self._meant[wanted]]
            if not same:
                raise DriverError("window_closed")
            return same[0]
        needle = shown_title(wanted).casefold()
        found = [one for one in windows if needle and shown_title(one.title).casefold() == needle]
        if len(found) > 1:
            raise DriverError("window_ambiguous")
        if not found:
            named = _WINDOW_REF.fullmatch(wanted)
            numbered = [one for one in windows if named and one.key == named["key"]]
            if not numbered:
                raise DriverError("window_not_found")
            if numbered[0].ref.casefold() != shown_title(named["title"]).casefold() + f" [#{named['key']}]":
                raise DriverError("window_changed")
            found = numbered
        self._meant[wanted] = found[0].key
        return found[0]

    async def _home_of(self, window: OpenWindow | None, handle: Any) -> OpenWindow | None:
        """The window a control sits in: the named one, or what the system says."""
        if window is not None:
            return window
        if not callable(await self._seam("element_window")):
            return None
        return await self._call("element_window", handle)

    # ── the front of the screen ──────────────────────────────────────────

    async def _input_now(self) -> InputState | None:
        """What the system says, or None where it cannot tell. It only watches: a question that
        fails here must not turn a step that was carried out into one that was not."""
        try:
            state = await self._call("input_state")
        except Exception:
            return None
        return state if isinstance(state, InputState) else None

    async def _bring_front(self, window: OpenWindow) -> None:
        await self._call("activate", window, gap="focus_app")
        if not callable(await self._seam("in_front")):
            return
        waited = 0.0
        while True:
            if await self._call("in_front", window) is not False:
                return
            if waited >= _FRONT_WITHIN:
                raise DriverError("window_not_in_front")
            await asyncio.sleep(0.05)
            waited += 0.05

    async def _in_background(self, handle: Any, window: OpenWindow | None, granted: bool,
                             act: Callable[[], Any]) -> tuple[bool, dict[str, Any]]:
        """Do *act* and say whether its program took the front. ``(may go on, what to report)``."""
        before, home = await self._input_now(), None
        if before is not None:
            with contextlib.suppress(Exception):           # without it, any change of the front counts
                home = await self._home_of(window, handle)
        await act()
        after = None
        if before is not None:
            await asyncio.sleep(self.focus_settle)
            after = await self._input_now()
        if before is None or after is None:
            return True, {"focus_kept": None, "pointer_kept": None}
        # The person at the computer may have changed windows in the same moment. Only a
        # change to the program that was worked in, from another one, is taken focus. When a
        # third program came forward, nobody can say who called it, so nothing is claimed.
        moved = (before.window, before.owner) != (after.window, after.owner)
        ours = home is None or not home.owner or after.owner == home.owner
        taken = moved and ours and (before.owner != after.owner or not after.owner)
        third = moved and before.owner != after.owner and not taken
        kept = {"focus_kept": None if third else not taken, "pointer_kept": before.pointer == after.pointer}
        return granted or not taken, kept

    # ── acting ───────────────────────────────────────────────────────────

    async def _act(self, action: str, args: Mapping[str, Any]) -> dict[str, Any]:
        granted = args.get("foreground") is True
        if action == "key":
            return await self._act_key(args)
        if action == "focus_app":
            window = await self._window_of({"window": args.get("window") or ""})
            assert window is not None                                  # nosec B101 - a name was given
            await self._bring_front(window)
            return self._did(action, window=shown_title(window.title))

        name = self._named(args, "name")
        extra = self._extras(action, args)
        window = await self._window_of(args)
        # Read again right before acting: a handle from an earlier step may be another control now.
        rows, truncated = await self._read_controls(window)
        if truncated:
            raise DriverError("element_list_truncated")
        row, handle = self._usable(rows, name)
        shown = row.get("name", "")
        if action in BACKGROUND_ACTIONS:
            seam_args = (extra["direction"], extra["notches"]) if action == "scroll" else tuple(extra.values())
            go_on, kept = await self._in_background(
                handle, window, granted, lambda: self._call(action, handle, *seam_args))
            said = {"direction": extra["direction"], "notches": extra["notches"]} if action == "scroll" else {}
            if not go_on:
                return {"ok": False, "reason": "focus_stolen", "action": action, "element": shown, **said, **kept}
            return self._did(action, element=shown, **said, **kept)
        if action == "focus":
            if window is not None:
                await self._bring_front(window)
            await self._call("focus", handle)
            return self._did(action, element=shown)
        if action == "drag":
            target, target_handle = self._usable(rows, extra["to"])
            await self._with_pointer(window, handle, target_handle)
            return self._did(action, element=shown, to=target.get("name", ""))
        await self._with_pointer(window, handle, None, *POINTER_CLICKS[action])
        return self._did(action, element=shown)

    def _named(self, args: Mapping[str, Any], key: str) -> str:
        raw = args.get(key)
        name = raw.strip() if isinstance(raw, str) else ""
        if not name:
            raise DriverError("named_element_required")
        if len(name) > self.max_name_chars:
            raise DriverError("element_name_too_large")
        return name

    def _usable(self, rows: list[tuple[dict, Any]], name: str) -> tuple[dict, Any]:
        row, handle = self._one(rows, name)
        if row.get("enabled", True) is False:
            raise DriverError("element_disabled")
        return row, handle

    def _extras(self, action: str, args: Mapping[str, Any]) -> dict[str, Any]:
        """What the action needs beside the name, checked before anything is read or touched."""
        if action == "type":
            text = args.get("text")
            if not isinstance(text, str):
                raise DriverError("text_required")
            if len(text) > self.max_type_chars:
                raise DriverError("text_too_large")
            return {"text": text}
        if action == "set_value":
            value = args.get("value")
            if not isinstance(value, str):
                raise DriverError("value_required")
            if len(value) > MAX_VALUE_CHARS:
                raise DriverError("value_too_large")
            return {"value": value}
        if action == "scroll":
            direction = str(args.get("direction") or "").strip().lower()
            if direction not in SCROLL_DIRECTIONS:
                raise DriverError("scroll_direction_required")
            return {"direction": direction, "notches": whole_notches(args.get("notches", DEFAULT_SCROLL_NOTCHES))}
        if action == "drag":
            return {"to": self._named(args, "to")}
        return {}

    async def _act_key(self, args: Mapping[str, Any]) -> dict[str, Any]:
        """Press one allowlisted chord in the named window, or in the one in front.

        There is no control to match against, so the allowlist is the whole of the safety
        story here. There is no keycode path: a card that says "press Cmd+S" has a bounded
        set of meanings, and one that says "send keycode 0x1F" has none a person can check.
        """
        from agents.core.desktop_drivers.keys import KeyRefused, canonical_chord

        try:
            chord = canonical_chord(args.get("chord") or args.get("key") or "")
        except KeyRefused as exc:
            return {"ok": False, "reason": exc.reason, "action": "key", "detail": exc.detail[:200]}
        window = await self._window_of(args)
        if window is not None:
            await self._bring_front(window)
        await self._call("key", chord)
        return self._did("key", chord=chord)

    async def _with_pointer(self, window: OpenWindow | None, handle: Any, target: Any = None,
                            button: str = "", count: int = 0) -> None:
        """Click *handle*, or drag it onto *target*, only where its own window is on top."""
        gap = "drag" if target is not None else "pointer"
        mouse = await self._call("mouse", gap=gap)
        home = await self._home_of(window, handle)
        if home is None:
            raise DriverError(f"desktop_{gap}_unsupported")
        await self._bring_front(home)
        points = [await self._call("point", one, gap=gap) for one in (handle, target) if one is not None]
        for x, y in points:
            if await self._call("shows", home, x, y, gap=gap) is not True:
                raise DriverError("element_covered")
        self._pointer = PointerWork(mouse, stopped=self.host_calls.stopped)
        if target is not None:
            await self.host_calls.run(self._pointer.drag, *points)
        else:
            await self.host_calls.run(self._pointer.click, points[0], button, count)

    def release_inputs(self) -> None:
        """Let go of whatever a step still holds down. Safe to call at any time, twice too."""
        if self._pointer is not None:
            self._pointer.release()


def whole_notches(raw: Any) -> int:
    """A whole number of notches in bounds. Refused rather than clamped: a step that asked
    for 500 meant something different from one that asked for 20, and silently doing the
    smaller thing hides that the plan was wrong."""
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise DriverError("scroll_notches_invalid")
    if raw < 1 or raw > MAX_SCROLL_NOTCHES:
        raise DriverError("scroll_notches_out_of_range")
    return raw


def whole_level(raw: Any) -> int:
    """A volume or brightness in percent. Refused rather than clamped, as with notches."""
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise DriverError("level_invalid")
    if not 0 <= raw <= 100:
        raise DriverError("level_out_of_range")
    return raw


def on_or_off(raw: Any) -> bool:
    if not isinstance(raw, bool):
        raise DriverError("on_or_off_required")
    return raw


def number_for(value: str, low: float, high: float) -> float:
    """The number a slider or counter is set to, only when it takes that number."""
    try:
        number = float(value.strip())
    except ValueError:
        raise DriverError("value_not_a_number") from None
    if not low <= number <= high:                    # also refuses "nan"
        raise DriverError("value_out_of_range")
    return number


def first_of(rows: Iterable[Any], limit: int) -> tuple[list[Any], bool]:
    """The first *limit* rows and whether there were more, without reading the rest."""
    out: list[Any] = []
    for row in rows:
        if len(out) == limit:
            return out, True
        out.append(row)
    return out, False


__all__ = [
    "DesktopActions",
    "HostCalls",
    "InputState",
    "OpenWindow",
    "first_of",
    "number_for",
    "on_or_off",
    "shown_title",
    "whole_level",
    "whole_notches",
]
