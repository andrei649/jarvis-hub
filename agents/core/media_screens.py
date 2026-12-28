"""Screens: a browser page on a TV, a tablet or an old laptop as an output device (H535).

The owner opens ``/screen`` on the device and types the code that the hub shows. The page then holds
one key of its own (:data:`KEY_HEADER`). It opens nothing but this device's own commands, clip and
report. The key is shown to the page once; the hub keeps its digest.

* **One command at a time.** The hub holds what the screen should show; the page asks for it and says
  which one it holds, so a page that was away, a reload and a hub restart all end at the same thing.
* **The device's own word.** ``play`` answers yes only after the page reported that its player runs,
  and ``status`` repeats the page's last report. A page that went away reads as ``unreachable``.
* **What a screen gets.** A picture, a sound or a film of a kind a browser plays (:data:`KINDS`), as a
  file below the owner's media roots, by a ticket that ends with the command, or an address that the
  Media Director already allowed.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import math
import secrets
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import unquote, urlsplit

from agents.core.media_director import _MAX_DEVICES, MediaDevice, _BoundedJsonStore
from agents.core.paths import data_path

logger = logging.getLogger("jarvis.media.screens")

#: The device kind, which is also the driver's name in ``JARVIS_MEDIA_DRIVERS``.
SCREEN_KIND = "browser_tab"
KEY_HEADER = "x-nerva-screen"

#: What a browser plays or shows, by the end of the name. No SVG: opened by itself it is a program.
KINDS: dict[str, tuple[str, str]] = {
    ".mp3": ("audio", "audio/mpeg"), ".wav": ("audio", "audio/wav"), ".ogg": ("audio", "audio/ogg"),
    ".oga": ("audio", "audio/ogg"), ".opus": ("audio", "audio/ogg"), ".m4a": ("audio", "audio/mp4"),
    ".aac": ("audio", "audio/aac"), ".flac": ("audio", "audio/flac"),
    ".mp4": ("video", "video/mp4"), ".m4v": ("video", "video/mp4"), ".webm": ("video", "video/webm"),
    ".ogv": ("video", "video/ogg"), ".mov": ("video", "video/quicktime"),
    ".png": ("image", "image/png"), ".jpg": ("image", "image/jpeg"), ".jpeg": ("image", "image/jpeg"),
    ".gif": ("image", "image/gif"), ".webp": ("image", "image/webp"), ".avif": ("image", "image/avif"),
}

#: No 0/O, 1/I: it is typed with a remote control.
CODE_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
CODE_LENGTH = 8
CODE_SECONDS = 600.0
#: Wrong codes after which every waiting code ends: the owner asks for a new one.
MAX_WRONG_CODES = 50

#: How long a command waits for the page to say that it runs.
ANSWER_SECONDS = 8.0
#: How long one question of the page waits for something new.
POLL_SECONDS = 20.0
#: A page that has asked and reported nothing for this long is away.
AWAY_SECONDS = 15.0
#: A report about something that runs is believed for this long; the page repeats it every two seconds.
FRESH_SECONDS = 8.0

#: What the page may report, and the refusals it may name.
STATES = ("loading", "playing", "paused", "finished", "error", "idle")
PAGE_ERRORS = {
    "sound_not_allowed": "screen_sound_not_started",
    "cannot_play": "screen_cannot_play_it",
}


def media_type(name: str) -> tuple[str, str] | None:
    """``(audio | video | image, its media type)`` of a file name, or None for what no browser plays."""
    return KINDS.get(PurePosixPath(name.replace("\\", "/")).suffix.lower())


def content_type(content: Mapping[str, Any]) -> tuple[str, str] | None:
    value = str(content.get("value") or "")
    return media_type(unquote(urlsplit(value).path) if content.get("type") == "url" else value)


def _digest(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def _seconds(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        return None
    return float(value)


class _Screen:
    """One paired page: what it should show (kept on disk), and what it last said (not kept)."""

    def __init__(self, device_id: str, key: str, paired_at: float, command: dict | None = None) -> None:
        self.device_id, self.key, self.paired_at, self.command = device_id, key, paired_at, command
        self.report: dict | None = None
        self.reported = self.seen = -math.inf
        self.asking = 0
        self.page = ""                                      # the page that speaks for this screen now

    def row(self) -> dict:
        return {"device_id": self.device_id, "key": self.key, "paired_at": self.paired_at, "command": self.command}

    @property
    def wanted(self) -> int:
        """The number of the command the page should hold; 0 for an empty screen."""
        return 0 if self.command is None or self.command["done"] else self.command["seq"]

    def said(self) -> dict | None:
        """The page's report, when it is about what the screen should show."""
        return self.report if self.report is not None and self.report["seq"] == (
            self.command["seq"] if self.command is not None else 0) else None


class ScreenRefused(Exception):
    """The page is refused; ``reason`` is one of a fixed few."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


class ScreenHub:
    """The paired screens of this hub. Safe to call from any thread; only :meth:`play`,
    :meth:`stop`, :meth:`pause` and :meth:`resume` wait, so they stay off the event loop."""

    def __init__(self, path: Path | None, *, clock: Callable[[], float] = time.time,
                 now: Callable[[], float] = time.monotonic, answer_seconds: float = ANSWER_SECONDS) -> None:
        self.path = path
        self._store = _BoundedJsonStore(path, _MAX_DEVICES)
        self._clock, self._now = clock, now
        self.answer_seconds = answer_seconds
        self._changed = threading.Condition(threading.RLock())
        self._codes: dict[str, tuple[str, float]] = {}      # digest of a code -> (device, end)
        self._wrong = 0
        self._sleepers: dict[str, list[tuple[asyncio.AbstractEventLoop, asyncio.Event]]] = {}
        self._screens: dict[str, _Screen] = {}
        for row in self._store.load():
            screen = _kept(row)
            if screen is not None:
                self._screens[screen.device_id] = screen
        self._last_seq = max((s.command["seq"] for s in self._screens.values() if s.command), default=0)

    # ── pairing ─────────────────────────────────────────────────────────────

    def new_code(self, device_id: str) -> tuple[str, float]:
        """A code for one device and how many seconds it works; an earlier one of that device ends."""
        code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))
        with self._changed:
            now, self._wrong = self._now(), 0
            self._codes = {key: (device, end) for key, (device, end) in self._codes.items()
                           if device != device_id and end > now}
            self._codes[_digest(code)] = (device_id, now + CODE_SECONDS)
        return f"{code[:4]}-{code[4:]}", CODE_SECONDS

    def pair(self, code: str) -> tuple[str, str] | None:
        """``(device id, the key of the page)`` for a waiting code, once; None for any other."""
        typed = _digest("".join(ch for ch in str(code).upper() if ch.isalnum()))
        with self._changed:
            found = self._codes.pop(typed, None)
            if found is None or found[1] <= self._now():
                self._wrong += 1
                if self._wrong >= MAX_WRONG_CODES:
                    self._codes.clear()
                return None
            device_id, key = found[0], secrets.token_urlsafe(32)
            before = self._screens.get(device_id)
            self._screens[device_id] = _Screen(device_id, _digest(key), self._clock(),
                                               before.command if before is not None else None)
            self._save()
            self._tell(device_id)
        return device_id, key

    def forget(self, device_id: str) -> bool:
        """The screen's key and any waiting code of it end now."""
        with self._changed:
            self._codes = {key: found for key, found in self._codes.items() if found[0] != device_id}
            known = self._screens.pop(device_id, None) is not None
            if known:
                self._save()
                self._tell(device_id)
        return known

    def by_key(self, key: str) -> str | None:
        """The device a page's key belongs to."""
        given = _digest(str(key or ""))
        with self._changed:
            return next((s.device_id for s in self._screens.values() if hmac.compare_digest(s.key, given)), None)

    def rows(self) -> dict[str, dict]:
        """What the owner's page shows of each paired screen: no key, no content."""
        with self._changed:
            return {s.device_id: {"paired_at": s.paired_at, "connected": self._connected(s),
                                  "state": self._state(s)["state"]} for s in self._screens.values()}

    # ── the page's side ──────────────────────────────────────────────────────

    async def ask(self, device_id: str, page: str, have: int, *, wait: float = POLL_SECONDS) -> dict | None:
        """What the screen should show, when that is not what the page holds; None after *wait*
        seconds without a change. The newest *page* of a screen speaks for it: an earlier one gets
        ``screen_taken_over``."""
        until = self._now() + wait
        event = asyncio.Event()
        sleeper = (asyncio.get_running_loop(), event)
        with self._changed:
            screen = self._of(device_id)
            if have == 0 and screen.page != page:           # a page that has just begun
                if screen.command is not None:
                    screen.command["position"] = self._reached(screen)
                screen.page, screen.report = page, None
                self._tell(device_id)                       # the one before it hears that it is over
            screen.asking += 1
            self._sleepers.setdefault(device_id, []).append(sleeper)
        try:
            while True:
                event.clear()
                with self._changed:
                    if self._of(device_id) is not screen:
                        raise ScreenRefused("screen_not_paired")
                    self._speaks(screen, page)
                    screen.seen = self._now()
                    if screen.wanted != have:
                        return self._told(screen)
                left = until - self._now()
                if left <= 0:
                    return None
                try:
                    await asyncio.wait_for(event.wait(), left)
                except TimeoutError:
                    return None
        finally:
            with self._changed:
                screen.asking -= 1
                left_over = [one for one in self._sleepers.pop(device_id) if one is not sleeper]
                if left_over:
                    self._sleepers[device_id] = left_over

    def hear(self, device_id: str, page: str, report: Mapping[str, Any]) -> int:
        """Take the page's report; answers the number of the command it should hold."""
        with self._changed:
            screen = self._of(device_id)
            self._speaks(screen, page)
            now = self._now()
            screen.seen = now
            if report["seq"] == (screen.command["seq"] if screen.command is not None else 0):
                screen.report, screen.reported = dict(report), now
                if screen.command is not None and not screen.command["done"]:
                    if report["state"] == "finished":
                        screen.command["done"] = True
                        self._save_quietly()
                    elif report["state"] == "error":        # the page kept what it had: so does the hub
                        screen.command["failed"] = PAGE_ERRORS.get(report.get("error"), "screen_cannot_play_it")
                        self._back(screen)
            self._tell(device_id)
            return screen.wanted

    def clip(self, ticket: str) -> str | None:
        """The local file behind a ticket: that of a command some screen should show now."""
        given = _digest(str(ticket or ""))
        with self._changed:
            for screen in self._screens.values():
                for command in (screen.command, (screen.command or {}).get("before")):
                    if command and command["ticket"] and not command["done"] and hmac.compare_digest(
                            _digest(command["ticket"]), given):
                        return command["content"]["value"]
        return None

    # ── the hub's side ───────────────────────────────────────────────────────

    def refusal(self, device_id: str, content: Mapping[str, Any]) -> str | None:
        """Why *content* could not play there now, asked before a person is."""
        if content_type(content) is None:
            return "unsupported_media_type"
        with self._changed:
            screen = self._screens.get(device_id)
            if screen is None:
                return "screen_not_paired"
            return None if self._connected(screen) else "screen_not_connected"

    def play(self, device_id: str, content: Mapping[str, Any], *, duration: float | None = None,
             position: float | None = None) -> dict:
        refused = self.refusal(device_id, content)
        if refused is not None:
            return _no(refused)
        kind, _type = content_type(content)
        with self._changed:
            screen = self._screens.get(device_id)
            if screen is None:
                return _no("screen_not_paired")
            before = ({**screen.command, "before": None, "position": self._reached(screen)}
                      if screen.wanted else None)
            command = {
                "seq": self._next(), "kind": kind, "content": {k: str(content[k]) for k in ("type", "value")},
                "ticket": secrets.token_urlsafe(24) if content.get("type") == "local" else "",
                "position": position or 0.0, "duration": duration, "paused": False, "done": False, "before": before}
            screen.command, screen.report = command, None
            try:
                self._save()
            except OSError:
                screen.command = before
                return _no("media_state_unwritable")
            self._tell(device_id)
            state = self._await(screen, command, ("playing", "finished"))
            if not state:
                if screen.command is command:
                    self._back(screen)
                    self._tell(device_id)
                return _no(command.get("failed") or "screen_not_answering")
            command["before"] = None                        # what was there is over
            self._save_quietly()
            return {"ok": True, "state": state}

    def stop(self, device_id: str) -> dict:
        """Empty the screen. It stays meant to be empty when the page does not answer."""
        with self._changed:
            screen = self._screens.get(device_id)
            if screen is None:
                return _no("screen_not_paired")
            screen.command, screen.report = None, None
            try:
                self._save()
            except OSError:
                return _no("media_state_unwritable")
            self._tell(device_id)
            if not self._connected(screen):
                return _no("screen_not_connected")
            return {"ok": True, "state": "idle"} if self._await(screen, None, ("idle",)) else _no("screen_not_answering")

    def pause(self, device_id: str, paused: bool = True) -> dict:
        with self._changed:
            screen = self._screens.get(device_id)
            if screen is None:
                return _no("screen_not_paired")
            if not screen.wanted:
                return {"ok": False, "state": "idle", "reason": "nothing_playing"}
            command = screen.command = {**screen.command, "seq": self._next(), "position": self._reached(screen),
                                        "paused": paused, "same_as": screen.command["seq"]}
            screen.report = None
            self._save_quietly()
            self._tell(device_id)
            state = "paused" if paused else "playing"
            return ({"ok": True, "state": state} if self._await(screen, command, (state, "finished"))
                    else _no("screen_not_answering"))

    def status(self, device_id: str) -> dict:
        with self._changed:
            screen = self._screens.get(device_id)
            return _no("screen_not_paired") if screen is None else self._state(screen)

    # ── inside the lock ──────────────────────────────────────────────────────

    def _of(self, device_id: str) -> _Screen:
        screen = self._screens.get(device_id)
        if screen is None:
            raise ScreenRefused("screen_not_paired")
        return screen

    @staticmethod
    def _speaks(screen: _Screen, page: str) -> None:
        if screen.page and screen.page != page:
            raise ScreenRefused("screen_taken_over")
        screen.page = page                                  # after a restart of the hub: whoever is there

    def _next(self) -> int:
        """Never a number that a page may still hold from before a restart."""
        self._last_seq = max(self._last_seq + 1, int(self._clock() * 1000))
        return self._last_seq

    def _connected(self, screen: _Screen) -> bool:
        return screen.asking > 0 or self._now() - screen.seen < AWAY_SECONDS

    def _reached(self, screen: _Screen) -> float:
        """How far the page got with the command it holds."""
        said = screen.said()
        return said["position"] if said is not None else (screen.command or {}).get("position", 0.0)

    def _state(self, screen: _Screen) -> dict:
        command, said = screen.command, screen.said()
        if not self._connected(screen):
            return _no("screen_not_connected")
        if command is None:
            return {"ok": True, "state": "idle", "content": {}}
        if said is None and not command["done"] or (
                said is not None and said["state"] in ("loading", "playing")
                and self._now() - screen.reported > FRESH_SECONDS):
            return _no("screen_not_answering")
        shown = {"ok": True, "state": "finished" if command["done"] else said["state"], "content": {}}
        if said is None or said["src"] == _source(command):
            shown["content"] = dict(command["content"])
        if said is not None:
            shown["position_seconds"] = said["position"]
            if said["limit"] is not None:
                shown["duration_seconds"] = said["limit"]
        return shown

    def _back(self, screen: _Screen) -> None:
        """The command does not play: what was there before it is what the screen should show."""
        screen.command, screen.report = (screen.command or {}).get("before"), None
        self._save_quietly()

    def _await(self, screen: _Screen, command: dict | None, states: tuple[str, ...]) -> str:
        """The state in *states* that the page reports for *command*; "" when it does not get there."""
        until = self._now() + self.answer_seconds
        while screen.command is command and self._screens.get(screen.device_id) is screen:
            said = screen.said()
            if said is not None and said["state"] in states:
                return said["state"]
            left = until - self._now()
            if left <= 0:
                break
            self._changed.wait(min(left, 0.25))
        return ""

    def _told(self, screen: _Screen) -> dict:
        if not screen.wanted:
            return {"seq": 0}
        command = screen.command
        return {"seq": command["seq"], "kind": command["kind"], "src": _source(command),
                "position": self._reached(screen), "limit": command["duration"], "paused": command["paused"],
                "same_as": command.get("same_as", 0)}

    def _tell(self, device_id: str) -> None:
        for loop, event in self._sleepers.get(device_id, ()):
            loop.call_soon_threadsafe(event.set)
        self._changed.notify_all()

    def _save(self) -> None:
        self._store.save([screen.row() for screen in self._screens.values()])

    def _save_quietly(self) -> None:
        """For a change that already happened on the screen: a full disk does not undo it."""
        try:
            self._save()
        except OSError:
            logger.warning("the state of the screens could not be written")


def _source(command: Mapping[str, Any]) -> str:
    """What the page loads. A clip is named by its ticket, relative to the page."""
    return f"api/media/screen/clip/{command['ticket']}" if command["ticket"] else command["content"]["value"]


def _no(reason: str) -> dict:
    away = reason in ("screen_not_connected", "screen_not_answering")
    return {"ok": False, "state": "unreachable" if away else "error", "reason": reason}


def _kept(row: Mapping[str, Any]) -> _Screen | None:
    """A screen as it was written, or None for a row nobody here wrote."""
    device_id, key, command = row.get("device_id"), row.get("key"), row.get("command")
    if not isinstance(device_id, str) or not isinstance(key, str) or len(key) != 64:
        return None
    try:
        if command is not None:
            command = {
                "seq": int(command["seq"]), "kind": str(command["kind"]),
                "content": {k: str(command["content"][k]) for k in ("type", "value")},
                "ticket": str(command["ticket"]), "position": _seconds(command["position"]) or 0.0,
                "duration": _seconds(command["duration"]), "paused": command["paused"] is True,
                "done": command["done"] is True, "before": None}
    except (KeyError, TypeError, ValueError):
        command = None
    return _Screen(device_id, key, _seconds(row.get("paired_at")) or 0.0, command)


class BrowserTabDriver:
    """The Media Director's driver for a paired screen."""

    supports_duration = True
    supports_position = True

    def __init__(self, screens: Callable[[], ScreenHub] | None = None) -> None:
        self._screens = screens or hub

    def refusal(self, device: MediaDevice, content: Mapping[str, Any]) -> str | None:
        return self._screens().refusal(device.id, content)

    def play(self, device: MediaDevice, content: dict, *, duration_seconds: float | None = None,
             position_seconds: float | None = None) -> dict:
        return self._screens().play(device.id, content, duration=duration_seconds, position=position_seconds)

    def pause(self, device: MediaDevice) -> dict:
        return self._screens().pause(device.id)

    def resume(self, device: MediaDevice) -> dict:
        return self._screens().pause(device.id, False)

    def stop(self, device: MediaDevice) -> dict:
        return self._screens().stop(device.id)

    def status(self, device: MediaDevice) -> dict:
        return self._screens().status(device.id)


_hub: ScreenHub | None = None
_hub_lock = threading.Lock()


def hub() -> ScreenHub:
    """The screens of this hub's data folder: one for the driver and the routes."""
    global _hub
    path = Path(data_path("media")) / "screens.json"
    with _hub_lock:
        if _hub is None or _hub.path != path:
            _hub = ScreenHub(path)
        return _hub


__all__ = [
    "ANSWER_SECONDS", "BrowserTabDriver", "CODE_SECONDS", "KEY_HEADER", "KINDS", "PAGE_ERRORS", "SCREEN_KIND",
    "STATES", "ScreenHub", "ScreenRefused", "content_type", "hub", "media_type",
]
