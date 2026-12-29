"""H598: the owner stops one picture, waiting, approved or being made.

A picture that is being made runs through :func:`stoppable`, as a child of the worker's own task, so
that stopping it ends that picture and nothing else the worker does. :func:`stop` writes a durable
marker first and then ends the child. The marker is what holds after a crash and for a hub in another
process: the image runtimes read it at each check, before they send and before they keep a picture.
A picture that is about to be published first claims that (:func:`publishing`), so a stop comes either
before, and nothing is kept, or after, and is answered with "already made".
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import threading
import time
from collections.abc import Awaitable, Callable, Coroutine
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

#: The reason a stopped picture's task keeps, and the one the image runtimes refuse with.
CANCELLED = "cancelled_by_owner"
#: How long :func:`stop` waits for the picture to end before it answers that this goes on.
STOP_SECONDS = 15.0
_WRITTEN_DOWN = 2.0


class AlreadyMade(Exception):
    """The picture is there, so there is nothing left to stop."""


@dataclass
class _Run:
    loop: asyncio.AbstractEventLoop
    child: asyncio.Task
    on_stop: Callable[[], None] | None
    lock: threading.Lock = field(default_factory=threading.Lock)
    asked: bool = False
    published: bool = False
    over: threading.Event = field(default_factory=threading.Event)
    ended_at: float = 0.0

    def written_down(self) -> bool:
        """Whether the worker has had the time to write into the task how this ended."""
        return self.over.is_set() and (not self.asked or time.monotonic() - self.ended_at > _WRITTEN_DOWN)

    def end(self) -> None:
        if self.on_stop is not None:
            self.on_stop()
        self.child.cancel()


_running: dict[str, _Run] = {}
_current: ContextVar[list[_Run] | None] = ContextVar("image_being_made", default=None)


async def stoppable(marker: Path, work: Coroutine[Any, Any, dict], *, ended: Callable[[], Awaitable[dict]],
                    on_stop: Callable[[], None] | None = None) -> dict:
    """The answer of *work*, or of *ended* when :func:`stop` ended it: what became of the request."""
    here: list[_Run] = []
    token = _current.set(here)
    try:
        child = asyncio.ensure_future(work)
    finally:
        _current.reset(token)
    run = _Run(asyncio.get_running_loop(), child, on_stop)
    here.append(run)
    for key in [key for key, other in _running.items() if other.written_down()]:
        del _running[key]
    _running[str(marker)] = run
    try:
        return await child
    except asyncio.CancelledError:
        if run.asked and not asyncio.current_task().cancelling():
            return await ended()
        raise                                   # the worker itself is being stopped
    finally:
        run.ended_at = time.monotonic()
        run.over.set()


def _here(marker: Path) -> _Run | None:
    run = _running.get(str(marker))
    return None if run is None or run.written_down() else run


def publishing() -> bool:
    """Claim the publication of the picture that this context makes. False: the owner stopped it."""
    here = _current.get()
    if not here:
        return True                             # made outside a task that can be stopped
    with here[0].lock:
        if here[0].asked:
            return False
        here[0].published = True
        return True


def stopping(marker: Path) -> bool:
    """Whether a picture that was told to stop has not ended yet, in this process."""
    run = _here(marker)
    return run is not None and run.asked


def marked(marker: Path) -> dict | None:
    """What :func:`stop` wrote, or None. A marker that cannot be read still says "stopped"."""
    try:
        if not os.path.lexists(marker):
            return None
        value = json.loads(marker.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def stopped(result: object) -> dict | None:
    """What a task's *result* says of a picture that the owner stopped, such as ``sent`` and
    ``stopped``; None for any other result."""
    if type(result) is not dict:
        return None
    inner = result["result"] if type(result.get("result")) is dict else result
    if result.get("reason") == CANCELLED:
        return {"sent": False, **inner}
    if inner.get("detail") == CANCELLED:            # it was made meanwhile, and not kept
        return {"sent": True, "stopped": True, "handoff": inner.get("handoff")}
    return None


async def stop(marker: Path, *, by: str, write: Callable[[Path, dict], None], wait: float = STOP_SECONDS) -> bool:
    """Stop the picture of *marker*, whether it is made here, in another process or nowhere any more.
    True when it was being made in this process. Raises AlreadyMade. *write* creates the marker durably and raises FileExistsError on a second."""
    def mark() -> None:
        with contextlib.suppress(FileExistsError):      # stopped before: the first one stands
            write(marker, {"by": by, "at": time.time(), "reason": CANCELLED})

    run = _here(marker)
    if run is None:
        mark()
        run = _here(marker)                     # it may have begun meanwhile, on another thread
        if run is None:
            return False
    with run.lock:
        if run.published:
            raise AlreadyMade
        mark()
        first, run.asked = not run.asked, True
    if first:
        run.loop.call_soon_threadsafe(run.end)
    until = time.monotonic() + wait
    while not run.over.is_set() and time.monotonic() < until:
        await asyncio.sleep(0.02)
    return True


__all__ = ["AlreadyMade", "CANCELLED", "STOP_SECONDS", "marked", "publishing", "stop",
           "stoppable", "stopped", "stopping"]
