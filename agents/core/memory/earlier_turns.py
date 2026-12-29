"""The messages a full chat no longer keeps in its snapshot (H640).

``ConversationMemory`` holds the newest ``memory.max_turns`` messages of a chat, and the
``<sid>.json`` snapshot is that window. Each message that leaves it is appended here, to
``<sid>.earlier.jsonl``, before the snapshot without it is written: search, reading and
export go through this file and the snapshot together, so a chat is complete however long it
grew. What is sent to a model is still the window alone.

* **Numbering.** A message's number is its place in the whole chat (:func:`joined`), so it
  stays the same while the window moves on.
* **One conversation.** A file is made of sections; each opens with a header that names the
  session instance it belongs to. Only the sections of the snapshot's own instance are read,
  so a session id used again never shows the text of the conversation that had it before.
* **Undone text stays out.** Undo takes messages off the end of the window. They were never
  written here, and nothing here is rebuilt from the append log once a section exists.
* **A crash between the two writes** leaves a message in both places. A reader counts it once.
  Equal words of one second, which an import can hold, look the same as that; where they fall on
  the edge, a line says how the window behind it began (``_BEFORE``), so that both are kept.

A chat that was full before this file existed has its older messages only in the append log
(``<sid>.jsonl``), or in the import or continuation it started from. :func:`settle` writes them
here once. The append log also holds undone messages and does not say which, so for a full
chat with an undo in its past the section says ``complete: false`` instead of guessing, and a
search over it reports that it did not see everything.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
import time
from collections import Counter
from datetime import UTC, timedelta
from pathlib import Path

from agents.core.conversation_clock import parse_started_at
from agents.core.memory import persistence

logger = logging.getLogger("jarvis.memory.earlier_turns")

SUFFIX = ".earlier.jsonl"
#: The most of one file that is read; a chat with more says it is not complete.
MAX_BYTES = 64_000_000
#: A session's row can be written a moment after its first message.
_BIRTH_SLACK = timedelta(minutes=1)
_HEADER = "earlier_of"
#: After the last message: the first messages of the window it left, as digests (:func:`_marks`).
_BEFORE = "before"


def path_for(root: Path, session_id: str) -> Path:
    return Path(root) / f"{session_id}{SUFFIX}"


def size_of(root: Path, session_id: str) -> int:
    try:
        return path_for(root, session_id).stat().st_size
    except OSError:
        return 0


def _key(turn: dict) -> tuple:
    return turn.get("role"), turn.get("timestamp"), turn.get("content")


def _marks(turns: list) -> list[str]:
    """Up to ``_TAIL`` messages, each as a short digest of what :func:`_key` compares."""
    return [hashlib.sha256(json.dumps(_key(turn), default=str).encode("utf-8", "replace")).hexdigest()[:12]
            for turn in turns[:_TAIL] if isinstance(turn, dict)]


def _is_turn(value: object) -> bool:
    return isinstance(value, dict) and isinstance(value.get("role"), str) and isinstance(value.get("content"), str)


def _lines(path: Path) -> tuple[list, bool]:
    """The JSON lines of *path*, and whether all of them could be read."""
    try:
        with path.open("rb") as stream:
            raw = stream.read(MAX_BYTES + 1)
    except FileNotFoundError:
        return [], True
    except OSError:
        return [], False
    if len(raw) > MAX_BYTES:
        return [], False
    found, whole = [], True
    for line in raw.split(b"\n"):
        if not line.strip():
            continue
        try:
            found.append(json.loads(line.decode("utf-8")))
        except ValueError:
            whole = False       # a line cut short by a crash; its message is still in the window
    return found, whole


def _sections(root: Path, session_id: str, instance: str | None) -> tuple[list[dict], bool, bool, list[str]]:
    """``(turns, complete, settled, before)`` of this instance's sections. A snapshot from before
    instances were recorded names none: its sections are those written last."""
    lines, whole = _lines(path_for(root, session_id))
    if instance is None:
        instance = next((value[_HEADER] for value in reversed(lines)
                         if isinstance(value, dict) and _HEADER in value), None)
    turns, complete, settled, mine, before = [], whole, False, False, []
    for value in lines:
        if isinstance(value, dict) and _HEADER in value:
            mine = value[_HEADER] == instance
            if mine:
                settled = True
                complete = complete and value.get("complete") is True
        elif mine and _is_turn(value):
            turns.append(value)
            before = []
        elif mine and isinstance(value, dict) and isinstance(value.get(_BEFORE), list):
            before = value[_BEFORE]
    return turns, complete, settled, before


def joined(root: Path, document: dict) -> tuple[list, int, bool]:
    """``(turns, first, complete)`` for one snapshot *document*: the whole chat oldest first,
    the number of the window's first message, and whether nothing is known to be missing."""
    window = document["turns"]
    session_id = str(document.get("session_id"))
    if not size_of(root, session_id):
        return window, 0, True
    turns, complete, _settled, before = _sections(root, session_id, document.get("instance_id"))
    earlier = turns[:len(turns) - _shared(turns, window, before)]
    return [*earlier, *window], len(earlier), complete


def _shared(written: list, following: list, before: list[str] | None = None) -> int:
    """How many messages end *written* and also begin *following*: a crash or a failed save
    between the two files left them in both. Only that run is counted once, so a chat that
    says the same thing twice keeps both. None when *following* begins as *before* says the
    window did that *written* was cut off from: then what is equal there was said twice."""
    if not written or not following:
        return 0
    if before and (now := _marks(following)) and all(a == b for a, b in zip(before, now, strict=False)):
        return 0
    ends, starts = ([_key(turn) if isinstance(turn, dict) else None for turn in turns]
                    for turns in (written[-len(following):], following[:len(written)]))
    return next((size for size in range(len(ends), 0, -1)
                 if ends[-size] == starts[0] and ends[-size:] == starts[:size]), 0)


#: What this process last wrote for a chat: ``{path: (instance, stamp, newest messages, before)}``. While
#: the file is as it was left, the next message goes in without reading all of it again.
_written: dict[Path, tuple] = {}
_TAIL = 50
_MAX_WRITTEN = 256


def _file_stamp(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


def _append(root: Path, session_id: str, values: list[dict]) -> None:
    from agents.core.memory.private_db import PRIVATE_MODE

    if not values:
        return
    path = path_for(root, session_id)
    # "replace": half of an emoji cannot be encoded, and one such message must not keep out all later ones.
    data = b"".join(json.dumps(value, ensure_ascii=False).encode("utf-8", "replace") + b"\n" for value in values)
    created = not path.exists()
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_APPEND | getattr(os, "O_BINARY", 0)
                 | getattr(os, "O_NOFOLLOW", 0), PRIVATE_MODE)
    try:
        size = os.fstat(fd).st_size
        if size:
            os.lseek(fd, size - 1, os.SEEK_SET)
            if os.read(fd, 1) != b"\n":         # a crash cut the last line short
                data = b"\n" + data
        view = memoryview(data)
        while view:
            view = view[os.write(fd, view):]
        os.fsync(fd)
    finally:
        os.close(fd)
    if created and os.name == "nt":
        from agents.core.persistence.private_file import harden_private_file

        harden_private_file(path)


def keep(session_id: str, instance: str | None, left: list[dict], *, window: list[dict], checkpoints=None) -> None:
    """Record the messages in *left*, which have just left the *window* of a full chat.
    Raises ``OSError`` when they could not be written; the caller tries them again."""
    root = persistence.memory_dir()
    root.mkdir(parents=True, exist_ok=True)
    path = path_for(root, session_id)
    known = _written.pop(path, None)
    if known is None or known[:2] != (instance, _file_stamp(path)):
        known = None
        settle(session_id, instance, checkpoints, window=[*left, *window])
    with persistence.session_snapshot_lock(session_id):
        settled = True
        if known is None:
            tail, _complete, settled, before = _sections(root, session_id, instance)
        else:
            tail, before = known[2:]
        new = left[_shared(tail, [*left, *window], before):]
        tail = [*tail, *new][-_TAIL:]
        before = _marks(window) if _shared(tail, window) else []
        _append(root, session_id, [*([] if settled else [{_HEADER: instance, "complete": True}]), *new,
                                   *([{_BEFORE: before}] if before else [])])
        if len(_written) >= _MAX_WRITTEN:
            _written.clear()
        _written[path] = (instance, _file_stamp(path), tail, before)


def begin(session_id: str, instance: str, earlier: list[dict], *, complete: bool) -> None:
    """The first section of a chat that starts as a copy of another: the messages before its
    window. *complete* is what is known of the chat they come from. Raises ``OSError``."""
    if not earlier and complete:
        return
    root = persistence.memory_dir()
    root.mkdir(parents=True, exist_ok=True)
    with persistence.session_snapshot_lock(session_id):
        _append(root, session_id, [{_HEADER: instance, "complete": complete}, *earlier])


def settle(session_id: str, instance: str | None, checkpoints, *, window: list[dict] | None = None,
           mark: bool = False, only_found: bool = False) -> None:
    """Give a chat its first section, from the append log and what the chat started from.
    One that already has a section is left alone. *window* is the oldest run of messages the
    chat is known to hold (default: its snapshot). With *mark*, a chat that lost nothing gets
    an empty section, which says so for good: an undo is about to make the append log unusable.
    With *only_found*, nothing is written unless older messages were found."""
    root = persistence.memory_dir()
    if _sections(root, session_id, instance)[2]:
        return
    document = persistence.load_memory_snapshot(session_id)
    own = document.get("session_id") == session_id and document.get("instance_id") in (None, instance)
    if window is None:
        if not own or not isinstance(document.get("turns"), list):
            return
        window = document["turns"]
    earlier, complete = _from_log(root, session_id, instance, window, checkpoints,
                                  own and document.get("rewound") is True)
    if not earlier and (only_found or (complete and not mark)):
        return
    with persistence.session_snapshot_lock(session_id):
        if not _sections(root, session_id, instance)[2]:
            before = _marks(window) if _shared(earlier, window) else []
            _append(root, session_id, [{_HEADER: instance, "complete": complete}, *earlier,
                                       *([{_BEFORE: before}] if before else [])])


def _origin(checkpoints, session_id: str, instance: str | None) -> tuple[list[dict], object] | None:
    """``(seed, birth)``: what the chat started from and when, or None when it is not known
    whose messages the append log holds. *birth* is None when the id was never used before."""
    conn = getattr(checkpoints, "_conn", None)
    if conn is None:
        return ([], None) if instance is None else None
    with checkpoints._lock:
        row = conn.execute(
            "SELECT s.started_at, h.allow_legacy FROM sessions s JOIN session_history_instances h"
            " ON h.session_id=s.id AND h.instance_id=s.instance_id WHERE s.id=? AND s.instance_id=?",
            (session_id, instance)).fetchone()
        seed = conn.execute(
            "SELECT seed_json FROM session_imports WHERE session_id=? AND instance_id=? "
            "UNION ALL SELECT seed_json FROM session_continuations WHERE session_id=? AND instance_id=? LIMIT 1",
            (session_id, instance, session_id, instance)).fetchone()
    if row is None:
        return None
    try:
        turns = json.loads(seed[0]) if seed else []
    except (TypeError, ValueError):
        turns = []
    return [turn for turn in turns if _is_turn(turn)], None if row[1] else _utc(row[0])


def _utc(value: object):
    at = parse_started_at(value)
    return at.replace(tzinfo=UTC) if at is not None and at.tzinfo is None else at


def _from_log(root: Path, session_id: str, instance: str | None, window: list[dict], checkpoints,
              rewound: bool) -> tuple[list[dict], bool]:
    """What a chat lost from its window before this file existed: ``(turns, complete)``."""
    origin = _origin(checkpoints, session_id, instance)
    if origin is None:
        return [], True
    seed, birth = origin
    log, complete = _lines(root / f"{session_id}.jsonl")
    own = [turn for turn in log if _is_turn(turn)]
    if birth is not None:
        own = [turn for turn in own if (at := _utc(turn.get("timestamp"))) is None
               or at >= birth - _BIRTH_SLACK]
    # Equal messages of one second in an import are two; the same line of the log twice is one message.
    held, kept = Counter(_key(turn) for turn in window if isinstance(turn, dict)), []
    for turn in reversed(seed):
        if held[_key(turn)]:
            held[_key(turn)] -= 1
        else:
            kept.append(turn)
    own_from, history = len(kept), [*reversed(kept), *own]
    first = next((at for turn in window if isinstance(turn, dict)
                  and (at := _utc(turn.get("timestamp"))) is not None), None)
    seen = {_key(turn) for turn in window if isinstance(turn, dict)}
    older = []
    for index, turn in enumerate(history):
        at = _utc(turn.get("timestamp"))
        if (index >= own_from and _key(turn) in seen) or (first is not None and at is not None and at > first):
            continue
        if at is None:
            complete = False        # nothing says when it was written: not known to be older
            continue
        seen.add(_key(turn))
        older.append(turn)
    if rewound:
        # Undone, or dropped by age? Only a chat that outgrew its window can have dropped any.
        from agents.core.settings_db import get_value

        return [], not older or len(seed) + len(own) <= int(get_value("memory", "max_turns", 100))
    return older, complete


def _progress(conn) -> tuple[str, bool]:
    conn.execute("CREATE TABLE IF NOT EXISTS session_earlier_settled"
                 " (one INTEGER PRIMARY KEY CHECK (one=1), position TEXT NOT NULL, done INTEGER NOT NULL)")
    row = conn.execute("SELECT position, done FROM session_earlier_settled").fetchone()
    return (row[0], bool(row[1])) if row else ("", False)


def settle_all(checkpoints, *, seconds: float) -> bool:
    """Settle every chat saved before this file existed, once for each installation; whether
    that is done. It goes on where it stopped when *seconds* were not enough."""
    conn = getattr(checkpoints, "_conn", None)
    if conn is None or getattr(checkpoints, "_earlier_settled", False):
        return True
    deadline = time.monotonic() + seconds
    root = persistence.memory_dir()
    while True:
        with checkpoints._lock:
            position, done = _progress(conn)
            rows = [] if done else conn.execute(
                "SELECT id, instance_id FROM sessions WHERE id > ? ORDER BY id LIMIT 200", (position,)).fetchall()
        if not rows:
            _advance(checkpoints, position, True)
            checkpoints._earlier_settled = True
            return True
        for session_id, instance in rows:
            if time.monotonic() > deadline:
                _advance(checkpoints, position, False)
                return False
            if (root / f"{session_id}.json").is_file():
                settle_saved(session_id, instance, checkpoints)
            position = session_id
        _advance(checkpoints, position, False)


def settle_saved(session_id: str, instance: str, checkpoints, *, only_found: bool = False) -> None:
    """:func:`settle` for a chat as it is on disk; a failure is logged and tried again at its next message."""
    try:
        settle(session_id, instance, checkpoints, only_found=only_found)
    except (OSError, ValueError, TypeError, sqlite3.Error):
        logger.warning("the older messages of one conversation could not be gathered", exc_info=True)


def _advance(checkpoints, position: str, done: bool) -> None:
    with checkpoints._lock:
        checkpoints._conn.execute("INSERT OR REPLACE INTO session_earlier_settled VALUES (1, ?, ?)",
                                  (position, int(done)))
        checkpoints._conn.commit()


def settle_one(checkpoints, session_id: str, instance: str) -> None:
    """What :func:`settle_all` does, for a chat somebody opens before it got there."""
    conn = getattr(checkpoints, "_conn", None)
    if conn is not None and not getattr(checkpoints, "_earlier_settled", False) and size_of(
            persistence.memory_dir(), session_id) == 0:
        settle_saved(session_id, instance, checkpoints)
