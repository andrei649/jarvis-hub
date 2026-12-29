"""H426 — saved conversations are written off the turn, in order, and drained when the hub stops.

One worker thread writes every transcript: turn N's save lands before turn N+1's, and a disk
that does not answer holds that thread, not a reply. The turn gives its own save
:data:`SAVE_GRACE` seconds, so on an ordinary disk the exchange is on disk when the reply is
handed over (and a failed save is said beside it); past that the turn ends, says that the
exchange is still being saved, and the save goes on here.

What the rest of the hub relies on:

- a reader of a snapshot is given the newest queued document (:meth:`SaveLane.document`), so a
  save that waits is never read as a conversation without its last exchange;
- whoever deletes, copies or moves a conversation waits for its saves (:meth:`SaveLane.settled`)
  or drops them (:meth:`SaveLane.forget`), so a late write cannot bring a deleted chat back;
- the hub's stop closes the lane and gives it a budget (:meth:`SaveLane.drain`), then says how
  many messages were not confirmed. A process that ends without that stop still gives it
  :data:`EXIT_BUDGET` seconds.

The thread is a daemon: a wedged write cannot hold the process open.
"""
from __future__ import annotations

import asyncio
import atexit
import contextvars
import logging
import threading
import time
from collections import deque
from collections.abc import Callable
from concurrent.futures import Future
from contextlib import contextmanager, suppress
from pathlib import Path

logger = logging.getLogger("jarvis.memory.persist_lane")

#: How long a turn waits for its own save before it ends without it.
SAVE_GRACE = 0.25
#: How long a reader, a copy or a conversation change waits for the saves queued before it.
SETTLE_BUDGET = 5.0
#: How long an exiting process that never ran the hub's stop waits.
EXIT_BUDGET = 5.0


class Save:
    """One message to write: *write* takes ``newest`` (False when a later message of the same
    conversation is already queued: its snapshot holds this one too). Without *message*, a small
    record about the conversation that keeps its place between the messages."""

    __slots__ = ("key", "write", "document", "skippable", "message", "context", "future", "queued_at",
                 "dropped", "replaced")

    def __init__(self, key: str, write: Callable[[bool], object], document: dict | None, skippable: bool,
                 message: bool):
        self.key, self.write, self.document, self.skippable = key, write, document, skippable
        self.message = message
        self.context = contextvars.copy_context()
        self.future: Future = Future()
        self.queued_at = time.monotonic()
        self.dropped = self.replaced = False


class SaveLane:
    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._queue: deque[Save] = deque()
        self._running: Save | None = None
        self._thread: threading.Thread | None = None
        #: ``key -> [lock, users]``: held while one conversation's file is written; a direct
        #: save takes it too.
        self._writing: dict[str, list] = {}
        self._drained = False

    # -- queueing ---------------------------------------------------------------------------
    def submit(self, key: str | Path, write: Callable[[bool], object], *, document: dict | None = None,
               skippable: bool = True, message: bool = True) -> Save:
        save = Save(str(key), write, document, skippable, message)
        with self._cond:
            self._queue.append(save)
            if self._thread is None:
                self._thread = threading.Thread(target=self._work, name="nerva-save-lane", daemon=True)
                self._thread.start()
        return save

    def _work(self) -> None:
        while True:
            with self._cond:
                if not self._queue:
                    self._thread = None
                    return
                save = self._running = self._queue.popleft()
            result, error = None, None
            try:
                with self.writing(save.key):
                    with self._cond:        # asked with the file held: a direct save may have come first
                        dropped = save.dropped
                        newest = not save.replaced and not (save.skippable and any(
                            later.key == save.key and later.document is not None for later in self._queue))
                    if not dropped:
                        result = save.context.run(save.write, newest)
            except BaseException as exc:  # noqa: BLE001 - handed to whoever waits on the save
                error = exc
            with self._cond:
                self._running = None
                self._cond.notify_all()
            self._finish(save, result, error)

    @staticmethod
    def _finish(save: Save, result: object = None, error: BaseException | None = None) -> None:
        if error is None:
            save.future.set_result(result)
        else:
            save.future.set_exception(error)

    @contextmanager
    def writing(self, key: str | Path):
        """No queued save of this conversation is being written while the body runs."""
        key = str(key)
        with self._cond:
            entry = self._writing.setdefault(key, [threading.Lock(), 0])
            entry[1] += 1
        try:
            with entry[0]:
                yield
        finally:
            with self._cond:
                entry[1] -= 1
                if not entry[1]:
                    del self._writing[key]

    @contextmanager
    def instead(self, key: str | Path):
        """A direct save in place of the queued ones: they write their own lines, and none of
        them its (older) snapshot. Blocking while one is being written."""
        with self._cond:
            for save in self._open(key):        # one that has begun too: it asks once it holds the file
                save.replaced, save.document = True, None
        with self.writing(key):
            yield

    # -- reading ----------------------------------------------------------------------------
    def _open(self, key: str | Path | None) -> list[Save]:
        """Queued and running saves, oldest first. The caller holds ``_cond``."""
        saves = [*([self._running] if self._running is not None else []), *self._queue]
        return [save for save in saves if key is None or save.key == str(key)]

    def busy(self, key: str | Path | None = None) -> bool:
        with self._cond:
            return bool(self._open(key))

    def document(self, key: str | Path) -> dict | None:
        """The newest snapshot still on its way to disk, or None. Not to be changed."""
        with self._cond:
            return next((save.document for save in reversed(self._open(key))
                         if save.document is not None and not save.dropped), None)

    def behind(self) -> bool:
        """Whether the disk already failed to answer within a turn's grace: the next turn does
        not wait for it again."""
        with self._cond:
            saves = self._open(None)
            return bool(saves) and time.monotonic() - saves[0].queued_at > SAVE_GRACE

    # -- waiting ----------------------------------------------------------------------------
    async def settled(self, key: str | Path | None = None, timeout: float | None = SETTLE_BUDGET) -> bool:
        """Wait until every save queued before this call (of one conversation, or of all) has
        ended, written or not. False when *timeout* seconds were not enough."""
        with self._cond:
            saves = self._open(key)
        return not saves or await self.ended(saves[-1], timeout)

    @staticmethod
    async def ended(save: Save, timeout: float | None) -> bool:
        if save.future.done():
            return True
        done = asyncio.get_running_loop().create_future()

        def tell(_future: Future) -> None:
            with suppress(RuntimeError):        # that event loop is closed: nobody waits any more
                done.get_loop().call_soon_threadsafe(lambda: done.done() or done.set_result(None))

        save.future.add_done_callback(tell)
        await asyncio.wait({done}, timeout=timeout)
        return save.future.done()

    def settled_blocking(self, key: str | Path | None = None, timeout: float = SETTLE_BUDGET) -> bool:
        """:meth:`settled` for a worker thread. Not while holding a lock a save needs."""
        deadline = time.monotonic() + timeout
        with self._cond:
            waiting = self._open(key)
            while any(save is self._running or save in self._queue for save in waiting):
                left = deadline - time.monotonic()
                if left <= 0:
                    return False
                self._cond.wait(left)
        return True

    # -- dropping ---------------------------------------------------------------------------
    def drop(self, key: str | Path | None = None) -> int:
        """The queued saves of a conversation (or all) are not written; how many. One already
        being written is not taken back: :meth:`forget` waits for it."""
        with self._cond:
            gone = [save for save in self._queue if key is None or save.key == str(key)]
            for save in gone:
                save.dropped = True
            self._queue = deque(save for save in self._queue if not save.dropped)
            if self._running is not None and (key is None or self._running.key == str(key)):
                self._running.dropped = True
            self._cond.notify_all()
        for save in gone:
            self._finish(save)
        return len(gone)

    def forget(self, key: str | Path, timeout: float = SETTLE_BUDGET) -> None:
        """Before a conversation's files are deleted: nothing queued for it is written later.
        Blocking. Raises ``TimeoutError`` when a write under way does not end."""
        self.drop(key)
        if not self.settled_blocking(key, timeout):
            raise TimeoutError("this conversation is still being saved")

    # -- stopping ---------------------------------------------------------------------------
    @property
    def drained(self) -> bool:
        """The hub's stop has emptied the lane: a later turn waits for its save to the end."""
        return self._drained

    async def drain(self, budget: float) -> dict:
        """The hub's stop: every queued message gets at most *budget* seconds together, oldest
        first. ``abandoned`` counts those whose save had not ended by then (one that ended
        without being written is the conversation's to count: ``ConversationMemory.unsaved``),
        ``notes`` the small records about a conversation that were still behind them."""
        with self._cond:
            saves = self._open(None)
            self._drained = True
        if saves:
            await self.ended(saves[-1], max(0.0, float(budget)))
        left = [save for save in saves if not save.future.done()]
        lost = [save for save in left if save.message]
        return {"queued": sum(save.message for save in saves), "abandoned": len(lost),
                "conversations": len({save.key for save in lost}), "notes": len(left) - len(lost)}

    def reopen(self) -> None:
        self._drained = False


#: The hub's one lane: every conversation file of the process goes through it.
LANE = SaveLane()


@atexit.register
def _drain_at_exit() -> None:
    # A terminal session, a script or a hub that was not stopped in order.
    if not LANE.drained and not LANE.settled_blocking(None, EXIT_BUDGET):
        logger.warning("the process ended before every chat message was confirmed on disk")
