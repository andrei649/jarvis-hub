"""write_behind.py — a small file of numbers that is added to from the event loop (H047, H048).

What is counted goes into memory at once and to the disk a moment later, from a thread, before a
report and at the interpreter's exit. Several programs on one data folder add up: each write reads
the file again under ``locked_store`` and adds to it.

A file that cannot be read is never replaced. What was counted meanwhile waits in memory, the next
write tries again, and :meth:`WriteBehind.state` says what is wrong. For names and numbers only:
nothing here masks or seals a text.
"""

from __future__ import annotations

import atexit
import contextlib
import json
import logging
import threading
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agents.core.extensions.store_lock import StoreLockError, locked_store

logger = logging.getLogger("jarvis.write_behind")

#: How long the writer gathers before it writes, in seconds.
WRITE_AFTER = 1.0

Document = dict[str, Any]


class StoreUnreadable(ValueError):
    """The stored numbers cannot be read. Its text is written for the owner."""


class WriteBehind:
    """One per process and file. A subclass says what a document is."""

    #: The file's name in the data folder, and what happens once a damaged one is moved away.
    file = ""
    again = "counting starts again"

    def __init__(self) -> None:
        self._lock = threading.Lock()           # the figures below; never held over the disk
        self._writing = threading.RLock()       # one writer at a time, and a forget holds it off
        self._pending: dict[Path, Document] = {}
        self._errors: dict[Path, str] = {}
        self._thread: threading.Thread | None = None
        self._exit_hook = False

    # ── what a subclass says ─────────────────────────────────────────────────

    def empty(self) -> Document:
        raise NotImplementedError

    def merge(self, into: Document, more: Document) -> None:
        """Add *more*, which came later, to *into*. It must leave *more* as it is."""
        raise NotImplementedError

    def checked(self, raw: Any) -> Document:
        """The document in *raw*, or any of the usual exceptions when it is not one."""
        raise NotImplementedError

    # ── adding ───────────────────────────────────────────────────────────────

    def path(self) -> Path:
        from agents.core.paths import data_path

        return data_path(self.file)

    def add(self, change: Callable[[Document], None]) -> None:
        """Let *change* add to what waits for this data folder's file. It must not block."""
        path = self.path()
        with self._lock:
            change(self._pending.setdefault(path, self.empty()))
            if self._thread is None:
                self._thread = threading.Thread(target=self._work, name=f"nerva-{self.file}", daemon=True)
                self._thread.start()
            if not self._exit_hook:
                atexit.register(self.flush)
                self._exit_hook = True

    def _work(self) -> None:
        pause = threading.Event()
        while True:
            pause.wait(WRITE_AFTER)
            try:
                written = self.flush()
            except Exception:
                logger.warning("%s could not be written", self.file, exc_info=True)
                written = False
            with self._lock:
                if not self._pending or not written:    # what is left goes with the next one, or a report
                    self._thread = None
                    return

    def flush(self) -> bool:
        """Write what waits. False when some of it has to stay in memory."""
        with self._writing:
            with self._lock:
                batch, self._pending = self._pending, {}
            done = True
            for path, waiting in batch.items():
                try:
                    with locked_store(path):
                        stored = self.read(path)
                        self.merge(stored, waiting)
                        self._save(path, stored)
                except (StoreUnreadable, StoreLockError, OSError) as exc:
                    done = False
                    why = str(exc) if isinstance(exc, StoreUnreadable) else f"{path.name} could not be written"
                    with self._lock:
                        if self._errors.get(path) != why:
                            logger.warning("kept in memory only: %s", why)
                        self._errors[path] = why
                        if path in self._pending:
                            self.merge(waiting, self._pending[path])
                        self._pending[path] = waiting
                else:
                    with self._lock:
                        self._errors.pop(path, None)
            return done

    @staticmethod
    def _save(path: Path, document: Document) -> None:
        from .json_store import atomic_write_json

        atomic_write_json(path, {"version": 1, **document,
                                 "saved_at": datetime.now(UTC).isoformat(timespec="seconds")}, indent=0)

    @contextlib.contextmanager
    def forgetting(self, root: str | Path) -> Iterator[None]:
        """Run a forget of the data folder *root*: what was counted for it before is dropped,
        and nothing is written there until the forget is over."""
        with self._writing:
            with self._lock:
                for path in [path for path in self._pending if path.is_relative_to(Path(root))]:
                    del self._pending[path]
            yield

    # ── reading ──────────────────────────────────────────────────────────────

    def read(self, path: Path) -> Document:
        """The stored document, checked. A missing file, or what "forget me" leaves of one, is empty."""
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raw = {}
        except (OSError, ValueError, RecursionError) as exc:
            raise StoreUnreadable(f"{path.name} in the data folder cannot be read ({type(exc).__name__}). "
                                  f"Move it away and {self.again}") from exc
        if raw == {}:
            return {**self.empty(), "saved_at": None}
        try:
            saved = raw["saved_at"]
            return {**self.checked(raw), "saved_at": None if saved is None else datetime.fromisoformat(saved).isoformat()}
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            raise StoreUnreadable(f"{path.name} in the data folder is damaged. Move it away and {self.again}") from exc

    def document(self) -> Document:
        """This data folder's numbers, the ones still in memory added. Raises :class:`StoreUnreadable`."""
        with self._lock:
            waiting = bool(self._pending)
        if waiting:
            self.flush()
        path = self.path()
        stored = self.read(path)
        with self._lock:
            if path in self._pending:
                self.merge(stored, self._pending[path])
        return stored

    def state(self) -> tuple[Document, Document, str | None]:
        """``(the document, what is only in memory, what is wrong)``, whatever is wrong."""
        try:
            found, error = self.document(), None
        except StoreUnreadable as exc:
            found, error = {**self.empty(), "saved_at": None}, str(exc)
        path, unsaved = self.path(), self.empty()
        with self._lock:
            if path in self._pending:
                self.merge(unsaved, self._pending[path])
                error = error or self._errors.get(path)
        return found, unsaved, error


__all__ = ["StoreUnreadable", "WriteBehind"]
