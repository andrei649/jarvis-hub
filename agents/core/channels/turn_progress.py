"""What a chat is shown while a long turn runs (H068).

The typing sign says that an answer is being worked on. A turn that lasts minutes needs more: on a
channel that can edit a message, a turn that has been silent for :data:`SILENT_S` seconds shows one
quiet message, "Still working, 2 min.", which is edited in place and removed once the answer has
begun. When the answer pauses halfway, the same line stands under its text instead.

Each chat has a level: ``quiet`` (that line), ``tools`` (it also names the tools the turn uses) or
``log`` (as quiet, and the tools go to a file on this hub). ``channels.tool_progress`` is the level
of a chat that has none of its own; ``/verbose`` sets one, and so does the verbosity the owner gave
the place (H114, :mod:`.profile`). Only a tool's name and how it ended are
shown or kept, never an argument or a result. The names are for the owner: a guest's turn never
shows them, and a group shows them only when the owner chose so in that group.

The line is a sign, like the typing one: it has no delivery receipt, is not copied to the chat's
inbox thread and is never spoken. The ledger's cursor table holds the ids of the messages that
show it, so that a hub that starts after a crash removes what the dead one left standing. A line
under a half-written answer is part of that answer, and stays with it when the hub dies.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import threading
import time
import uuid
from collections import OrderedDict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agents.core.paths import data_path

from ..persistence import JsonStore
from . import delivery_ledger
from .reply_stream import can_edit
from .voice_mode import _key

logger = logging.getLogger("jarvis.channels.turn_progress")

QUIET, TOOLS, LOG = "quiet", "tools", "log"
LEVELS: tuple[str, ...] = (QUIET, TOOLS, LOG)
#: What a chat shows where the owner set the verbosity ``quiet`` (H114, :mod:`.profile`): nothing.
OFF = "off"
SETTING = "channels.tool_progress"
DESCRIPTIONS: dict[str, str] = {
    OFF: "a long turn says nothing before its answer",
    QUIET: "a long turn says that it is still working",
    TOOLS: "a long turn also names the tools it uses",
    LOG: "a long turn says that it is still working, and the tools it uses go to a file on this hub",
}

#: How long a turn is silent before the line appears (level ``tools``: at its first tool).
SILENT_S = 20.0
#: How often the turn is looked at, and the least time between two changes of the line: a group
#: takes twenty messages and edits a minute from a bot.
TICK_S = 1.0
EDIT_EVERY_S = 4.0
#: How long the end of a turn waits for the line to be gone; after that it is removed beside it.
CLOSE_WAIT_S = 2.0
#: When a line the platform did not remove is tried again after the turn. The next hub tries once more.
REMOVE_AGAIN_S = (3.0, 30.0)
WAITING = "Waiting for an answer."
#: What replaces a line that the platform will not delete.
OVER, INTERRUPTED = "Finished.", "Interrupted: Nerva restarted."
_MAX_NAMES, _MAX_SHOWN, _MAX_CALLS = 6, 50, 512
_CURSOR = "turn-progress"
_CLOSING: set[asyncio.Task] = set()


def _now() -> float:
    return time.monotonic()


def _elapsed(seconds: float) -> str:
    minutes = int(seconds // 60)
    if minutes < 1:
        return "Working on it."
    hours, rest = divmod(minutes, 60)
    return f"Still working, {f'{hours} h {rest} min' if hours else f'{minutes} min'}."


def _tool_name(value: Any) -> str:
    """A tool's name as it may stand in a chat: an MCP server chose some of them, so no link, no
    markup and no line break."""
    return re.sub(r"[^A-Za-z0-9_-]+", "_", str(value or ""))[:48] or "tool"


# ── the level of a chat ──────────────────────────────────────────────────────


class ProgressLevels(JsonStore):
    """``{"telegram:42": "tools"}``: what ``/verbose`` chose. Any other value is no choice."""

    def __init__(self, path: str | Path | None) -> None:
        self._levels: dict[str, str] = {}
        super().__init__(path)

    def _serialize(self):
        return dict(self._levels)

    def _deserialize(self, raw) -> None:
        rows = raw.items() if isinstance(raw, dict) else ()
        self._levels = {key: value for key, value in rows if isinstance(key, str) and value in LEVELS}

    def get(self, channel: str, chat: object) -> str | None:
        try:
            key = _key(channel, chat)
        except ValueError:
            return None
        with self._lock:
            return self._levels.get(key)

    def chats(self) -> list[str]:
        """The chats with a level of their own."""
        with self._lock:
            return sorted(self._levels)

    def set(self, channel: str, chat: object, level: str | None) -> None:
        """The chat's own level; None gives it back to ``channels.tool_progress``."""
        if level is not None and level not in LEVELS:
            raise ValueError(f"unknown progress level {level!r}")
        key = _key(channel, chat)
        with self._lock:
            if level is None:
                self._levels.pop(key, None)
            else:
                self._levels[key] = level
            self._save()


_levels: ProgressLevels | None = None


def levels() -> ProgressLevels:
    global _levels
    path = data_path("turn_progress.json")
    if _levels is None or _levels.path != Path(path):
        _levels = ProgressLevels(path)
    return _levels


def level_and_source(get_setting: Any, channel: str, chat: object, *, owner: bool, group: bool,
                     said: tuple[str, str] | None = None) -> tuple[str, str]:
    """What the turn being answered may show, and who says so. *said* is the verbosity the owner set
    and for what (``profile.set_level``). A topic's comes before the chat's ``/verbose``, which comes
    before the chat's and the channel's; ``normal`` leaves it to ``channels.tool_progress``. A level
    that cannot be read is ``quiet``."""
    verbosity, place = said or ("", "")
    try:
        chosen, everywhere = levels().get(channel, chat), get_setting(SETTING, QUIET)
    except Exception:
        logger.warning("the progress level of a chat cannot be read; it stays quiet", exc_info=True)
        return (OFF, place) if verbosity == "quiet" else (QUIET, "global")
    if chosen and place != "topic":
        level, source = chosen, "verbose"
    elif verbosity in ("quiet", "detailed"):
        level, source = {"quiet": OFF, "detailed": TOOLS}[verbosity], place
    else:
        level, source = everywhere if everywhere in LEVELS else QUIET, "global"
    if level == TOOLS and not (owner and (not group or source in ("verbose", "topic", "chat"))):
        return QUIET, source
    return level, source


def level_for(get_setting: Any, channel: str, chat: object, *, owner: bool, group: bool,
              said: tuple[str, str] | None = None) -> str:
    """The level of :func:`level_and_source`."""
    return level_and_source(get_setting, channel, chat, owner=owner, group=group, said=said)[0]


# ── the file ─────────────────────────────────────────────────────────────────


class ToolLog:
    """One JSON line per finished tool call, in a file that is turned over when it is full."""

    MAX_BYTES, KEPT = 1_000_000, 3

    def __init__(self) -> None:
        self._lock = threading.Lock()

    @staticmethod
    def path() -> Path:
        return Path(data_path("channel_tools.jsonl"))

    def append(self, rows: list[dict]) -> None:
        lines = "".join(json.dumps(row) + "\n" for row in rows)
        with self._lock:
            path = self.path()
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists() and path.stat().st_size + len(lines) > self.MAX_BYTES:
                for number in range(self.KEPT - 1, 0, -1):
                    older = path.with_name(f"{path.name}.{number}")
                    if older.exists():
                        older.replace(path.with_name(f"{path.name}.{number + 1}"))
                path.replace(path.with_name(f"{path.name}.1"))
            with open(path, "a", encoding="utf-8", newline="") as file:
                file.write(lines)


TOOL_LOG = ToolLog()


# ── the lines on screen, for the hub that starts after a crash ───────────────


def _on_screen(store: Any, cursor: str = _CURSOR) -> list[list]:
    try:
        rows = json.loads(store.cursor(cursor) or "[]")
    except ValueError:
        return []
    return [row for row in (rows if isinstance(rows, list) else ())
            if isinstance(row, list) and len(row) == 4 and isinstance(row[1], str) and type(row[3]) is int]


def note_screen(row: list, *, shown: bool, cursor: str = _CURSOR) -> None:
    """*row*: the hub's boot, the channel, the chat and the message."""
    try:
        store = delivery_ledger.store()
        if store is None:
            return
        # The message is noted once, also when the hub before this one noted it too (H116: its turn
        # waited there and runs here).
        rows = [other for other in _on_screen(store, cursor) if other[1:] != row[1:]]
        store.set_cursor(cursor, json.dumps([*rows, row][-_MAX_SHOWN:] if shown else rows))
    except Exception:
        logger.warning("a progress line on screen could not be noted", exc_info=True)


async def clear_left(manager: Any, ready: Any, held: Any) -> int:
    """Remove the lines a dead hub left on each channel that is *ready*, each tried once, and none
    while nothing may leave (*held*)."""
    return await clear_rows(manager, ready, held, _CURSOR,
                            lambda adapter, chat, message: adapter.clear_progress(chat, message, INTERRUPTED))


async def clear_rows(manager: Any, ready: Any, held: Any, cursor: str, clear: Any) -> int:
    """:func:`clear_left` for the messages noted under *cursor*, each taken back with *clear*."""
    store = delivery_ledger.store()
    cleared = 0
    for row in _on_screen(store, cursor) if store is not None else ():
        boot, channel, chat, message_id = row
        if boot == delivery_ledger.this_boot() or not ready(channel) or held():
            continue
        note_screen(row, shown=False, cursor=cursor)
        with contextlib.suppress(Exception):
            cleared += bool(await clear(manager.get(channel), chat, message_id))
    return cleared


# ── one turn ─────────────────────────────────────────────────────────────────


class TurnProgress:
    """The line of one turn. ``start`` it, ``stop`` it before the answer is delivered, ``close`` it
    after. *draft* is the answer written in place, when there is one; *waits* counts the answers
    of a person the turn waits for."""

    def __init__(self, adapter: Any, chat: Any, *, level: str, draft: Any = None, waits: Any = None) -> None:
        self._adapter, self._chat, self._level = adapter, chat, level
        self._draft, self._waits = draft, waits
        self._begun = self._silent_since = _now()
        self._rested_since: float | None = None
        self._written = 0
        self._line = ""
        self._next_change = self._next_removal = 0.0
        self._message: int | None = None
        self._given_up = False
        self._ended = asyncio.Event()
        self._task: asyncio.Task | None = None
        # Tool events may come from a worker thread.
        self._lock = threading.Lock()
        self._turn = uuid.uuid4().hex[:12]
        self._calls: dict[str, float] = {}
        self._tools: OrderedDict[str, list] = OrderedDict()
        self._records: list[dict] = []

    def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="turn-progress")

    def tool_event(self, row: dict) -> None:
        """One step of a tool call of this turn (``tool_events.turn_listener``)."""
        state = {"tool_started": "running", "tool_result": "done", "tool_failed": "failed"}.get(str(row.get("event")))
        if state is None or self._level == QUIET or self._ended.is_set():
            return
        name, call = _tool_name(row.get("tool")), str(row.get("call_id"))
        with self._lock:
            fresh = call not in self._calls
            began = self._calls.setdefault(call, _now())
            if state != "running":
                self._calls.pop(call)       # a model may use the id again for its next call
            if len(self._calls) > _MAX_CALLS:
                self._calls.pop(next(iter(self._calls)))
            if self._level == TOOLS:
                entry = self._tools.setdefault(name, [0, state, 0])
                entry[:] = [entry[0] + fresh, state, self._length()]
                self._tools.move_to_end(name)
            elif state != "running":
                self._records.append({"at": datetime.now(UTC).isoformat(timespec="seconds"), "turn": self._turn,
                                      "channel": self._adapter.channel_id, "tool": name, "ended": state,
                                      "seconds": round(_now() - began, 1)})

    def _length(self) -> int:
        return 0 if self._draft is None else len(self._draft.text)

    def stop(self) -> None:
        """The answer is ready: the line changes no more."""
        self._ended.set()

    async def close(self) -> None:
        """Take the line off the screen. A slow platform does not hold the chat's next turn."""
        self.stop()
        task = asyncio.create_task(self._finish(), name="turn-progress-close")
        _CLOSING.add(task)
        task.add_done_callback(_CLOSING.discard)
        await asyncio.wait({task}, timeout=CLOSE_WAIT_S)

    async def _finish(self) -> None:
        if self._task is not None:
            await asyncio.wait({self._task})        # a line being posted now has no id to delete yet
        if self._draft is not None and not self._draft.finished:
            await self._draft.refresh("")           # cut off halfway: nothing works on it any more
        await self._write_log()
        await self._remove()
        for pause in REMOVE_AGAIN_S:
            if self._message is None:
                return
            await asyncio.sleep(pause)
            await self._remove()

    async def _run(self) -> None:
        while True:
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._ended.wait(), TICK_S)
            if self._ended.is_set():
                return
            try:
                await self._look()
                await self._write_log()
            except Exception as exc:
                logger.debug("turn progress skipped: %s", type(exc).__name__)

    async def _look(self) -> None:
        now = _now()
        waiting = self._waits is not None and self._waits.open > 0
        if waiting and self._rested_since is None:
            self._rested_since = now
        elif not waiting and self._rested_since is not None:    # the wait was not work, nor silence
            rested, self._rested_since = now - self._rested_since, None
            self._begun, self._silent_since = self._begun + rested, self._silent_since + rested
        written = self._draft is not None and self._draft.started
        if written:
            if now >= self._next_removal:
                await self._remove()
                self._next_removal = _now() + EDIT_EVERY_S * 5
            if (length := self._length()) != self._written:
                self._written, self._silent_since, self._line = length, now, ""
                with self._lock:            # what ended before the new text is no news; the rest is
                    for name in [name for name, (_count, state, at) in self._tools.items()
                                 if state != "running" and at < length]:
                        del self._tools[name]
                return
        with self._lock:
            tools = [(name, count, state) for name, (count, state, _at) in self._tools.items()]
        if waiting:
            if not self._line:
                return                                          # the question itself is in the chat
            line = WAITING
        elif self._line or tools or now - self._silent_since >= SILENT_S:
            line = "\n".join([_elapsed(now - self._begun), *self._names(tools)])
        else:
            return
        if line == self._line or now < self._next_change:
            return
        if written:
            shown = await self._draft.refresh(line)
        else:
            shown = await self._show(line)
        if shown:
            self._line = line
        self._next_change = _now() + EDIT_EVERY_S * (1 if shown else 5)

    @staticmethod
    def _names(tools: list[tuple[str, int, str]]) -> list[str]:
        lines = [f"{name}{f' ×{count}' if count > 1 else ''}: {state}" for name, count, state in tools[-_MAX_NAMES:]]
        earlier = len(tools) - len(lines)
        return ([f"{earlier} earlier"] if earlier else []) + lines

    async def _show(self, line: str) -> bool:
        if self._given_up:
            return False
        shown = await self._adapter.show_progress(self._chat, line, message_id=self._message)
        if self._message is None:
            if not shown:
                self._given_up = shown is None      # it may stand there without an id: never a second one
                return False
            self._message = shown
            note_screen(self._row(), shown=True)
        return bool(shown)

    def _row(self) -> list:
        return [delivery_ledger.this_boot(), self._adapter.channel_id, self._chat, self._message]

    async def _remove(self) -> None:
        if self._message is None:
            return
        self._given_up, self._line = True, ""
        if await self._adapter.clear_progress(self._chat, self._message, OVER):
            note_screen(self._row(), shown=False)
            self._message = None

    async def _write_log(self) -> None:
        with self._lock:
            records, self._records = self._records, []
        if records:
            try:
                await asyncio.to_thread(TOOL_LOG.append, records)
            except OSError:
                logger.warning("the tools of a channel turn could not be written down", exc_info=True)


def begin(adapter: Any, chat: Any, **options: Any) -> TurnProgress | None:
    """The started progress of a turn that answers *chat*; None on a channel that cannot edit."""
    if chat is None or options.get("level") == OFF or not can_edit(adapter) or not callable(getattr(adapter, "show_progress", None)):
        return None
    progress = TurnProgress(adapter, chat, **options)
    progress.start()
    return progress


__all__ = ["DESCRIPTIONS", "LEVELS", "LOG", "OFF", "QUIET", "SETTING", "TOOLS", "TOOL_LOG", "ProgressLevels", "ToolLog",
           "TurnProgress", "begin", "clear_left", "clear_rows", "level_and_source", "level_for", "levels", "note_screen"]
