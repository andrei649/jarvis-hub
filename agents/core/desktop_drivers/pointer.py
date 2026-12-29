"""pointer.py: the real mouse pointer, moved on purpose and always let go.

A drag is the one action that leaves the computer in a bad state when it ends half way: a
button that stays down turns the owner's next move into a drag of its own. So the button is
released on every way out, and a drag that is stopped is first carried back to where it
began, because letting go anywhere else would drop the item there.
"""

from __future__ import annotations

import contextlib
import time
from collections.abc import Callable
from typing import Protocol

from agents.core.desktop_drivers.contract import DriverError

Point = tuple[int, int]

#: One drag is this many small moves. Programs start a drag only after a few of them, and
#: each is a moment at which the owner's "take control" is seen.
DRAG_MOVES = 24
_MOVE_PAUSE = 0.02
_HOLD_PAUSE = 0.08


class Mouse(Protocol):
    """What a system has to offer: three primitives, in screen coordinates."""

    def move(self, x: int, y: int) -> None: ...

    def press(self, button: str, count: int) -> None: ...

    def release(self, button: str, count: int) -> None: ...


class PointerWork:
    """Clicks and drags through one :class:`Mouse`, remembering which button is down."""

    def __init__(self, mouse: Mouse, *, stopped: Callable[[], bool] = lambda: False,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self._mouse, self._stopped, self._sleep = mouse, stopped, sleep
        self._held: str | None = None

    def _press(self, button: str, count: int = 1) -> None:
        # Noted before the call: a press that reports an error may still have arrived.
        self._held = button
        self._mouse.press(button, count)

    def release(self) -> None:
        """Let go of a button that is down. Does nothing when none is."""
        if self._held is not None:
            self._mouse.release(self._held, 1)
            self._held = None

    def click(self, at: Point, button: str, count: int) -> None:
        self._mouse.move(*at)
        self._sleep(_MOVE_PAUSE)
        try:
            for nth in range(1, count + 1):
                self._press(button, nth)
                self._mouse.release(button, nth)
                self._held = None
        finally:
            self.release()

    def drag(self, start: Point, end: Point) -> None:
        self._mouse.move(*start)
        self._sleep(_HOLD_PAUSE)
        if self._stopped():
            raise DriverError("interrupted")
        try:
            self._press("left")
            self._sleep(_HOLD_PAUSE)
            for nth in range(1, DRAG_MOVES + 1):
                self._mouse.move(*(round(a + (b - a) * nth / DRAG_MOVES) for a, b in zip(start, end, strict=True)))
                self._sleep(_MOVE_PAUSE)
                if self._stopped():
                    raise DriverError("interrupted")
            self._sleep(_HOLD_PAUSE)
            if self._stopped():
                raise DriverError("interrupted")
        except BaseException:
            with contextlib.suppress(Exception):
                self._mouse.move(*start)
                self._sleep(_MOVE_PAUSE)
            raise
        finally:
            self.release()


__all__ = ["DRAG_MOVES", "Mouse", "Point", "PointerWork"]
