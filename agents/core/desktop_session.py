"""desktop_session.py: who has the desktop, the agent or the person at it.

One desktop, one pointer and one keyboard: so there is one lease for the whole process, and
every plan takes it before it looks at the screen and holds it until its last step has let
go. The owner can take the desktop at any moment. The step in progress is told to stop (a
drag goes back and lets go of the button), nothing after it is tried, and every new plan is
refused until the owner hands the desktop back.

Handing back never resumes a plan. What it was planned for may have changed meanwhile, so a
new plan has to be asked for and approved, and that begins with a fresh look.

That the owner has the desktop is kept in a file: a hub that restarts must not start on an
approved plan while the owner is still at work.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

logger = logging.getLogger("jarvis.desktop_session")

IDLE, AGENT, HUMAN = "idle", "agent", "human"
#: How long a plan waits for another one to end before it is refused.
WAITS_FOR = 30.0
_POLL = 0.05


class DesktopLease:
    """One plan's hold on the desktop."""

    def __init__(self, session: DesktopSession, number: int, steps: int) -> None:
        self._session, self._number, self.steps = session, number, steps
        self._revoked = False

    def taken_over(self) -> bool:
        """Has the owner taken the desktop? Asked before every step, and within a drag. It
        stays so for this plan when the desktop was handed back a moment later."""
        return self._revoked

    def revoke(self) -> None:
        self._revoked = True

    def at(self, index: int, action: str, window: str = "") -> None:
        self._session._at(self._number, index, action, window)

    def end(self) -> None:
        """Give the desktop back. Only the first call counts."""
        self._session._end(self._number)


class DesktopSession:
    """The lease and what the Operator page shows of it. Safe to use from any thread."""

    def __init__(self, path: Path | None = None) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._numbers = itertools.count(1)
        self._holder: DesktopLease | None = None
        self._holder_number = 0
        self._step: dict[str, Any] = {}
        # A file that says nothing readable still says that somebody took over.
        self.human = path is not None and path.exists()
        self._since: float | None = self._kept_since() if self.human else None

    def _kept_since(self) -> float | None:
        try:
            return float(json.loads(self._path.read_text(encoding="utf-8"))["since"]) if self._path else None
        except (OSError, ValueError, TypeError, KeyError):
            return None

    async def begin(self, steps: int) -> DesktopLease | str:
        """The desktop for one plan, or why not: ``human_control`` or ``desktop_busy``."""
        until = time.monotonic() + WAITS_FOR
        while True:
            with self._lock:
                if self.human:
                    return "human_control"
                if self._holder is None:
                    self._holder_number = next(self._numbers)
                    self._holder = DesktopLease(self, self._holder_number, steps)
                    self._step, self._since = {}, time.time()
                    return self._holder
            if time.monotonic() >= until:
                return "desktop_busy"
            await asyncio.sleep(_POLL)

    def _at(self, number: int, index: int, action: str, window: str) -> None:
        with self._lock:
            if number == self._holder_number and self._holder is not None:
                self._step = {"step": index + 1, "action": action, "window": window}

    def _end(self, number: int) -> None:
        with self._lock:
            if number == self._holder_number and self._holder is not None:
                self._holder, self._step = None, {}
                if not self.human:
                    self._since = None

    def take_over(self) -> dict[str, Any]:
        """The owner has the desktop from this moment on. Safe to say twice."""
        with self._lock:
            already, self.human = self.human, True
            if self._holder is not None:
                self._holder.revoke()
            if not already:
                self._since = time.time()
        if not already and self._path is not None:
            from agents.core.persistence.json_store import atomic_write_json

            try:
                atomic_write_json(self._path, {"since": self._since})
            except OSError:
                # It holds for this hub all the same; only a restart would forget it.
                logger.warning("the takeover of the desktop could not be kept for a restart", exc_info=True)
        return self.snapshot()

    async def step_ended(self, within: float = 3.0) -> bool:
        """After a takeover: has the plan let go of the desktop?"""
        until = time.monotonic() + within
        while self._holder is not None:
            if time.monotonic() >= until:
                return False
            await asyncio.sleep(_POLL)
        return True

    def hand_back(self) -> dict[str, Any]:
        """New plans may be asked for again. A plan that was stopped is not resumed."""
        if self._path is not None:
            self._path.unlink(missing_ok=True)          # first: a failure must not leave it half given back
        with self._lock:
            self.human = False
            if self._holder is None:
                self._since = None
        return self.snapshot()

    def snapshot(self) -> dict[str, Any]:
        """What is going on, without what is typed."""
        with self._lock:
            running: Mapping[str, Any] = {"steps": self._holder.steps, **self._step} if self._holder else {}
            return {"state": HUMAN if self.human else AGENT if self._holder else IDLE, "since": self._since,
                    "running": bool(self._holder), "step": running.get("step", 0), "steps": running.get("steps", 0),
                    "action": running.get("action", ""), "window": running.get("window", "")}


_session: DesktopSession | None = None


def desktop_session() -> DesktopSession:
    """The one of this process."""
    global _session
    if _session is None:
        from agents.core.paths import data_path

        _session = DesktopSession(data_path("desktop_owner_control.json"))
    return _session


__all__ = ["AGENT", "HUMAN", "IDLE", "DesktopLease", "DesktopSession", "desktop_session"]
