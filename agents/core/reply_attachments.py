"""reply_attachments.py — the files a reply hands to the owner where they read it (H580).

A reply names a file it made with a line of its own (``MEDIA: outputs/report.pdf``). On Telegram
the adapter sends the file. Here is the same thing for the other places a reply is read: the
chat of the console, ``nerva chat``, and the run of a scheduled question.

* **Who.** Only a turn of the owner. A guest's reply loses the line and is told so.
* **What.** ``channels.media_delivery`` judges each path (approved folders, no link, no name of a
  key or a data store, the size limit) and reads the file once.
* **What was judged is what is handed over.** Those bytes are kept here as a copy with a random
  id, so a file that changes, moves or goes away afterwards changes nothing in the chat. The copy
  leaves only through ``GET /api/chat/attachments/{id}``, to the owner.
* **Also here.** The files the owner attaches to a question (:mod:`agents.core.chat_files`, H522)
  share the folder, the index and the limits below.
* **How long.** :data:`KEEP_DAYS` days, and the newest :data:`MAX_TOTAL` bytes: what is older goes
  first. A chat that is deleted, and a job that is deleted, takes its copies along. Forgetting
  everything empties the folder and the index, as it does every store of the data folder.

A client gets names, types, sizes and ids, never the path. A refusal is a sentence beside the
reply. The conversation keeps the reply as the model wrote it, so the model still knows what it
attached; :func:`for_display` turns a stored reply back into words and files.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import re
import sqlite3
import stat
import time
import uuid
from collections.abc import Iterable, Iterator, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .channels import media_delivery
from .security.store_seal import SealedConnection

logger = logging.getLogger("jarvis.reply_attachments")

KEEP_DAYS = 30
MAX_TOTAL = 256 * 1024 * 1024
MAX_FILES = 1000
#: How long one file may take to be judged and read.
READ_SECONDS = 10.0
NOTICE_CODE = "attachment_refused"
OWNER_ONLY = "Files are attached only for the owner of this hub; none were attached."
NOT_KEPT = "no copy of it is kept with this message"
_DAY = 86_400.0
#: A reply is stored and its files are kept within one turn; the copy is never older than the row.
_SAME_TURN = 600.0
_ID = re.compile(r"at-[0-9a-f]{32}")
NAME_BREAK = re.compile(r"[\\/]")
_FOLDER, _INDEX = "reply-attachments", "reply-attachments.db"
#: What a browser may show from this address. Anything else is only ever saved.
SHOWN = frozenset({
    "image/png", "image/jpeg", "image/gif", "image/webp",
    "audio/mpeg", "audio/wav", "audio/x-wav", "audio/ogg", "audio/mp4", "audio/webm", "audio/flac",
    "video/mp4", "video/webm", "video/ogg"})

_offered: ContextVar[bool] = ContextVar("nerva_reply_files_offered", default=False)


@contextlib.contextmanager
def offered(on: bool) -> Iterator[None]:
    """A turn whose reply is read where files can be handed over; *on* for the owner's."""
    token = _offered.set(bool(on))
    try:
        yield
    finally:
        _offered.reset(token)


def guidance() -> str:
    """How to attach a file, for a turn opened by :func:`offered`; "" in any other, and in one the
    hub started from it by itself (a loop), whose reply nobody waits for."""
    from .session_runtime import turn_is_the_hubs_own

    return media_delivery.guidance(below=True) if _offered.get() and not turn_is_the_hubs_own() else ""


def size_words(size: int) -> str:
    if size < 1024:
        return f"{size} bytes"
    return f"{size / 1024:.0f} KB" if size < 1024 * 1024 else f"{size / (1024 * 1024):.1f} MB"


def names(files: Sequence[dict]) -> str:
    """``report.pdf (1.2 MB), chart.png (80 KB)``"""
    return ", ".join(f"{file['name']} ({size_words(file['size'])})" for file in files)


@dataclass
class Kept:
    """What became of a reply: its words, the files beside it and a sentence for each refusal."""

    text: str
    files: list[dict[str, Any]] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


class Store:
    """The copies and their index below one data folder. Every call opens the index anew and holds
    its write lock while a copy is written, so two hubs' processes cannot count past the limit."""

    def __init__(self, root: Path | None = None) -> None:
        from .paths import data_root

        self.root = Path(root) if root is not None else data_root()
        self.folder, self.index = self.root / _FOLDER, self.root / _INDEX
        self._dropped: list[str] = []

    @contextlib.contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        """One transaction. The copies it drops go after it is written, so an index that could not
        be written still has every file it names."""
        self._dropped = []
        if self.folder.is_symlink() or self.index.is_symlink():
            raise OSError("the folder of the attachments is a link")
        self.root.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.index, timeout=10, factory=SealedConnection, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("CREATE TABLE IF NOT EXISTS replies (id INTEGER PRIMARY KEY, source TEXT NOT NULL, "
                         "said TEXT NOT NULL, created REAL NOT NULL, problems TEXT NOT NULL)")
            conn.execute("CREATE INDEX IF NOT EXISTS replies_said ON replies (said)")
            conn.execute("CREATE TABLE IF NOT EXISTS files (id TEXT PRIMARY KEY, reply INTEGER NOT NULL, "
                         "place INTEGER NOT NULL, name TEXT NOT NULL, mime TEXT NOT NULL, size INTEGER NOT NULL, "
                         "sha256 TEXT NOT NULL, path TEXT NOT NULL)")
            # H522: what the text of a file the owner attached to a question is (chat_files.py).
            conn.execute("CREATE TABLE IF NOT EXISTS uploads (file TEXT PRIMARY KEY, text_bytes INTEGER NOT NULL, "
                         "notes TEXT NOT NULL)")
            yield conn
            conn.execute("COMMIT")
            for name in self._dropped:
                (self.folder / name).unlink(missing_ok=True)
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def _there(self) -> bool:
        return self.index.is_file()

    def _drop(self, conn: sqlite3.Connection, replies: Iterable[int]) -> None:
        for reply in replies:
            self._dropped += [row["id"] for row in conn.execute("SELECT id FROM files WHERE reply=?", (reply,)).fetchall()]
            conn.execute("DELETE FROM uploads WHERE file IN (SELECT id FROM files WHERE reply=?)", (reply,))
            conn.execute("DELETE FROM files WHERE reply=?", (reply,))
            conn.execute("DELETE FROM replies WHERE id=?", (reply,))

    def _make_room(self, conn: sqlite3.Connection, now: float, size: int = 0, count: int = 0) -> None:
        rows = conn.execute(
            "SELECT r.id, r.created, COALESCE(SUM(f.size), 0) AS size, COUNT(f.id) AS files FROM replies AS r "
            "LEFT JOIN files AS f ON f.reply=r.id GROUP BY r.id ORDER BY r.created, r.id").fetchall()
        total, held = sum(row["size"] for row in rows) + size, sum(row["files"] for row in rows) + count
        for row in rows:
            if (row["created"] >= now - KEEP_DAYS * _DAY and total <= MAX_TOTAL and held <= MAX_FILES
                    and len(rows) <= 4 * MAX_FILES):
                break
            self._drop(conn, [row["id"]])
            total, held = total - row["size"], held - row["files"]
        known = {row["id"] for row in conn.execute("SELECT id FROM files").fetchall()}
        if self.folder.is_dir():           # a copy whose hub died before the index was written
            self._dropped += [path.name for path in self.folder.iterdir()
                              if path.name not in known and (path.is_symlink() or path.is_file())]

    def keep(self, source: str, reply: str, items: Sequence[tuple[str, media_delivery.DeliverableFile]],
             problems: Sequence[str], *, now: float | None = None, beside=None) -> list[dict[str, Any]]:
        """Copy the judged files of one reply; all of them or, when one cannot be written, none.
        *beside* writes what else belongs to them, in the same transaction."""
        now = time.time() if now is None else now
        written: list[Path] = []
        rows = []
        try:
            with self._db() as conn:
                self._make_room(conn, now, sum(len(item.data) for _, item in items), len(items))
                number = conn.execute("INSERT INTO replies (source, said, created, problems) VALUES (?,?,?,?)",
                                      (source, _digest(reply), now, json.dumps(list(problems)))).lastrowid
                if items:
                    self.folder.mkdir(mode=0o700, exist_ok=True)
                for place, (path, item) in enumerate(items):
                    row = {"id": f"at-{uuid.uuid4().hex}", "name": item.name, "mime": item.mime, "size": len(item.data)}
                    copy = self.folder / row["id"]
                    fd = os.open(copy, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
                    written.append(copy)
                    with os.fdopen(fd, "wb") as out:
                        out.write(item.data)
                        out.flush()
                        os.fsync(out.fileno())
                    conn.execute("INSERT INTO files VALUES (?,?,?,?,?,?,?,?)",
                                 (row["id"], number, place, item.name, item.mime, row["size"], item.sha256, path))
                    rows.append(row)
                if beside is not None:
                    beside(conn, rows)
        except BaseException:
            for copy in written:
                copy.unlink(missing_ok=True)
            raise
        return rows

    def read(self, file_id: str, *, now: float | None = None) -> tuple[dict[str, Any], bytes] | None:
        """The file with this id and what is known of it, or None when it is not (or no longer) kept."""
        if not isinstance(file_id, str) or not _ID.fullmatch(file_id) or not self._there():
            return None
        oldest = (time.time() if now is None else now) - KEEP_DAYS * _DAY
        with self._db() as conn:
            row = conn.execute("SELECT f.* FROM files AS f JOIN replies AS r ON r.id=f.reply "
                               "WHERE f.id=? AND r.created>=?", (file_id, oldest)).fetchone()
        if row is None:
            return None
        try:
            fd = os.open(self.folder / file_id, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
            with os.fdopen(fd, "rb") as stream:
                if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                    return None
                data = stream.read(row["size"] + 1)
        except OSError:
            return None
        if len(data) != row["size"] or hashlib.sha256(data).hexdigest() != row["sha256"]:
            logger.warning("a kept attachment is not what was kept; it is not handed over")
            return None
        return dict(row), data

    def of_sources(self, sources: Iterable[str], *, now: float | None = None) -> dict[str, dict[str, Any]]:
        """For each source that has one, its newest reply: ``{"files": [...], "problems": [...]}``."""
        wanted = [source for source in dict.fromkeys(sources) if source]
        if not wanted or not self._there():
            return {}
        oldest = (time.time() if now is None else now) - KEEP_DAYS * _DAY
        found: dict[str, dict[str, Any]] = {}
        with self._db() as conn:
            for source in wanted:
                row = conn.execute("SELECT * FROM replies WHERE source=? AND created>=? ORDER BY id DESC LIMIT 1",
                                   (source, oldest)).fetchone()
                if row is not None:
                    found[source] = _reply(conn, row)
        return found

    def of_replies(self, said: Iterable[str], *, now: float | None = None) -> dict[str, list[dict[str, Any]]]:
        """Every kept reply with one of these texts, oldest first."""
        wanted = list(dict.fromkeys(said))
        if not wanted or not self._there():
            return {}
        oldest = (time.time() if now is None else now) - KEEP_DAYS * _DAY
        with self._db() as conn:
            return {text: [{"source": row["source"], "created": row["created"], **_reply(conn, row)}
                           for row in conn.execute("SELECT * FROM replies WHERE said=? AND created>=? ORDER BY created, id",
                                                   (_digest(text), oldest)).fetchall()]
                    for text in wanted}

    def forget(self, source: str, *, below: bool = False) -> int:
        """Remove what one source kept (*below*: and every source under it); how many replies."""
        if not self._there():
            return 0
        with self._db() as conn:
            rows = [row["id"] for row in conn.execute("SELECT id, source FROM replies").fetchall()
                    if row["source"] == source or (below and row["source"].startswith(source + ":"))]
            self._drop(conn, rows)
        return len(rows)

    def sweep(self, *, now: float | None = None) -> None:
        """Remove what is past its time, also when no new file comes to push it out."""
        if self._there():
            with self._db() as conn:
                self._make_room(conn, time.time() if now is None else now)


def _digest(reply: str) -> str:
    """Of *reply* as the conversation stores it, without its keys (H495), so both sides match."""
    from .security.store_scrub import scrub_stored_text

    return hashlib.sha256(scrub_stored_text(reply).strip().encode("utf-8", "replace")).hexdigest()


def _reply(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    files = conn.execute("SELECT id, name, mime, size FROM files WHERE reply=? ORDER BY place", (row["id"],)).fetchall()
    return {"files": [dict(file) for file in files], "problems": json.loads(row["problems"])}


def session_source(session_id: object) -> str:
    return f"session:{session_id or ''}"


def run_source(job_id: object, run_id: object) -> str:
    return f"job:{job_id}:{run_id}"


def _judge(path: str) -> media_delivery.DeliverableFile | media_delivery.Refusal:
    return media_delivery.resolve(media_delivery.located(path))


async def _checked(path: str) -> media_delivery.DeliverableFile | media_delivery.Refusal:
    try:
        return await asyncio.wait_for(asyncio.to_thread(_judge, path), READ_SECONDS)
    except TimeoutError:
        return media_delivery.Refusal(media_delivery.REASON_TIMEOUT)


def _refused(index: int, refusal: media_delivery.Refusal) -> str:
    line = media_delivery.refusal_line(index, refusal)
    if refusal.reason in (media_delivery.REASON_OUTSIDE, media_delivery.REASON_NOT_ABSOLUTE):
        return line[:-1] + ". Ask for it in outputs/, or save it there."
    return line


async def collect(reply: str, *, source: str, owner: bool) -> Kept:
    """Take the files a finished reply names out of its words and keep a copy of each that may be
    handed over. A reply that names none comes back as it is, and nothing is written."""
    from .channels.ephemeral import EphemeralReply

    if isinstance(reply, EphemeralReply):
        return Kept(reply)                      # a line of the hub itself attaches nothing
    words, paths = media_delivery.split_reply(reply)
    if not paths:
        return Kept(reply)
    if not owner:
        return Kept(words or OWNER_ONLY, problems=[OWNER_ONLY])
    items, problems = [], []
    for index, path in enumerate(paths, start=1):
        if index > media_delivery.MAX_FILES_PER_REPLY:
            problems.append(media_delivery.refusal_line(index, media_delivery.Refusal(media_delivery.REASON_TOO_MANY)))
            break
        item = await _checked(path)
        if isinstance(item, media_delivery.Refusal):
            logger.info("attachment %d of a reply refused: %s", index, item.reason)
            problems.append(_refused(index, item))
        else:
            items.append((path, item))
    files: list[dict[str, Any]] = []
    try:
        files = await asyncio.to_thread(Store().keep, source, reply, items, problems)
    except (OSError, sqlite3.Error) as exc:
        logger.warning("the files of a reply could not be kept: %s", type(exc).__name__)
        if items:
            problems.append(f"{'The file was' if len(items) == 1 else 'The files were'} not attached: no copy could "
                            "be written in the hub's data folder. What the reply made is still where it was saved.")
    if not words.strip():
        words = f"Attached: {names(files)}" if files else "Nothing could be attached."
    return Kept(words, files, problems)


def note_problems(problems: Sequence[str]) -> None:
    """The refusals of one reply, as one line beside it (``turn_notices``)."""
    from .turn_notices import record_turn_notice

    if problems:
        record_turn_notice(NOTICE_CODE, " ".join(problems))


def _moment(value: object) -> float | None:
    try:
        when = datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None
    if when is None:
        return None
    return (when if when.tzinfo else when.replace(tzinfo=UTC)).timestamp()


def _of_row(row: dict, source: str, kept: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The kept files of one stored message among those of every message with its words: of this
    chat the first after it was stored; of another (this chat is a copy of it) the nearest."""
    stored = _moment(row.get("timestamp"))
    here = [item for item in kept if item["source"] == source]
    if stored is None:
        return (here or kept or [None])[-1]
    own = next((item for item in here if 0 <= item["created"] - stored <= _SAME_TURN), None)
    return own or min((item for item in kept if item["source"] != source),
                      key=lambda item: abs(item["created"] - stored), default=None)


def _displayed(session_id: str, rows: list[dict], owner: bool) -> list[dict]:
    named = {}
    for at, row in enumerate(rows):
        if row.get("role") == "assistant" and isinstance(row.get("content"), str):
            words, paths = media_delivery.split_reply(row["content"])
            if paths:
                named[at] = (words, paths)
    if not named:
        return rows
    kept: dict[str, list[dict[str, Any]]] = {}
    if owner:
        try:
            kept = Store().of_replies(rows[at]["content"] for at in named)
        except (OSError, sqlite3.Error, ValueError):
            logger.warning("the files of earlier replies could not be read", exc_info=True)
    shown = list(rows)
    for at, (words, paths) in named.items():
        found = _of_row(rows[at], session_source(session_id), kept.get(rows[at]["content"], []))
        if found is None:
            files = []
            notes = [f"{re.split(NAME_BREAK, path)[-1]}: {NOT_KEPT}." for path in paths] if owner else [OWNER_ONLY]
        else:
            files, notes = found["files"], found["problems"]
        shown[at] = {**rows[at], "content": words if words.strip() else (
            f"Attached: {names(files)}" if files else "Nothing could be attached."),
            **({"attachments": files} if files else {}), **({"attachment_notes": notes} if notes else {})}
    return shown


async def for_display(session_id: str, rows: list[dict], *, owner: bool) -> list[dict]:
    """The messages of a reopened chat with each ``MEDIA:`` line replaced by the file kept for it,
    or by a sentence when there is none. A copy: the stored messages stay as they are."""
    return await asyncio.to_thread(_displayed, session_id, rows, owner)


async def forget(source: str, *, below: bool = False) -> None:
    """Best effort beside a delete that has happened; :meth:`Store.sweep` takes what is left."""
    try:
        await asyncio.to_thread(Store().forget, source, below=below)
    except (OSError, sqlite3.Error):
        logger.warning("the files of %s could not be removed", source.split(":", 1)[0], exc_info=True)


__all__ = ["KEEP_DAYS", "MAX_TOTAL", "NOTICE_CODE", "SHOWN", "Kept", "Store", "collect", "for_display", "forget",
           "guidance", "names", "note_problems", "offered", "run_source", "session_source", "size_words"]
