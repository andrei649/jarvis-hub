"""The files the owner attaches to a question in the app: PDF, Office, notebook and text files (H522).

* **What.** The type is read from the bytes. A file is taken only when its text can be read, so
  nothing is kept that a question could not use. A picture goes through the image door instead
  (:mod:`agents.core.image_source`).
* **Where.** Beside the files of the replies (:class:`agents.core.reply_attachments.Store`): a
  random id below the hub's data folder, never a name or a place the caller chose, with the same
  30 days and the same room. The copy belongs to one conversation and one agent, and goes with it.
* **When it is read.** A turn names ids (``attached_files``). Its text goes to the model after the
  message, fenced as file content, and taints the turn like any other attached text. A copy is
  bytes, never a path, and a page of the hub never runs it.
"""

from __future__ import annotations

import hashlib
import logging
import re
import sqlite3
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import file_tools
from .channels.media_delivery import DeliverableFile
from .context_refs import MAX_REF_BYTES
from .reply_attachments import _DAY, _ID, KEEP_DAYS, Store, session_source

logger = logging.getLogger("jarvis.chat_files")

MAX_BYTES = 10 * 1024 * 1024
MAX_NAME = 120
#: What one turn can carry (``context_refs.MAX_EDITOR_ITEMS``).
MAX_PER_TURN = 8
TAKES = "PDF, Word, Excel, PowerPoint, OpenDocument, EPUB, RTF, notebook and text files"
_ZIPPED = (".docx", ".xlsx", ".pptx", ".ods", ".odt", ".epub")
_UNSEEN = re.compile("[\x00-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff\"\\\\/:*?<>|]")

#: What the parsers made of the last few documents, so a question does not parse one again.
_parsed = file_tools.DocumentCache()


class FileRefused(ValueError):
    """A file that is not taken or not there. ``code`` is for programs, the text for a person."""

    def __init__(self, code: str, text: str, status: int = 422) -> None:
        super().__init__(text)
        self.code, self.status = code, status


def too_large() -> FileRefused:
    return FileRefused("file_too_large", f"the file is larger than {MAX_BYTES // (1024 * 1024)} MiB", 413)


@dataclass(frozen=True)
class Reading:
    """The text of one file, its type, and what of the file is not in the text."""

    text: str
    mime: str
    notes: list[str] = field(default_factory=list)


def plain_name(name: object) -> str:
    """The last part of a file name as one line, without what a path, a header or a reader of the
    page could take for something else."""
    last = re.split(r"[\\/]", str(name or ""))[-1]
    shown = " ".join(_UNSEEN.sub(" ", last.encode("utf-8", "ignore").decode("utf-8")).split()).strip(". ")
    if len(shown) > MAX_NAME:
        stem, dot, ending = shown.rpartition(".")
        shown = f"{stem[:MAX_NAME - len(ending) - 2]}….{ending}" if dot and len(ending) <= 10 else shown[:MAX_NAME]
    return shown or "file"


def _suffix(name: str, data: bytes) -> str:
    """How the file is read: the ending of a document type its bytes agree with, or "" for text."""
    ending = Path(name).suffix.lower()
    if data.startswith(b"%PDF-"):
        return ".pdf"
    if data.startswith(b"{\\rtf"):
        return ".rtf"
    if data.startswith(b"PK\x03\x04"):
        if ending in _ZIPPED:
            return ending
        raise FileRefused("file_type", f"an archive cannot be read here: attach one of its files ({TAKES})")
    return ending if ending == ".ipynb" else ""


def _plain_text(data: bytes) -> str:
    from .image_source import sniff

    try:
        text = data.decode("utf-16" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig")
    except UnicodeDecodeError:
        text = "\x00"
    if "\x00" in text:          # only now: a text may begin with the letters of a picture, as "BMW" does
        if sniff(data) not in ("", "SVG"):
            raise FileRefused("file_is_image", "this is a picture: attach it with Attach image")
        raise FileRefused("file_type", f"this file cannot be read as text. Nerva reads {TAKES}; save a text "
                                       "file in the UTF-8 encoding")
    return text


def _missing(annotations: dict[str, Any]) -> list[str]:
    """What of a document its text does not hold, in words for the person and for the model."""
    notes = []
    stopped = annotations.get("extraction_incomplete")
    if stopped:
        notes.append(f"only the first {stopped['units_read']} of its {stopped['units_total']} "
                     f"{stopped['unit']}s were read")
    warning = annotations.get("coverage_warning") or {}
    if warning.get("reason") == "docx_content_not_extracted":
        notes.append("its equations are not in the text")
    elif warning:
        notes.append("some of its pages hold no text that can be read, such as a scan")
    if annotations.get("visual_content"):
        notes.append("its pictures and charts are not in the text")
    return notes


def read(name: str, data: bytes) -> Reading:
    """The text of *data*, or :class:`FileRefused`. Heavy for a document: call it off the event loop."""
    if not data:
        raise FileRefused("file_empty", "the file is empty")
    if len(data) > MAX_BYTES:
        raise too_large()
    suffix = _suffix(name, data)
    if not suffix:
        reading = Reading(_plain_text(data), "text/plain")
    else:
        if not file_tools._parser_available(suffix):
            raise FileRefused("parser_missing", f"this hub cannot read {suffix} files: the "
                                                f"{file_tools._DOCUMENT_PARSERS[suffix]} package is not installed", 503)
        key = (suffix, hashlib.sha256(data).hexdigest())
        parsed = _parsed.get(key)
        if parsed is None:
            try:
                parsed = file_tools._parse_document(suffix, data, Path(name))
            except Exception:  # noqa: BLE001 - whatever a parser says, the file cannot be used
                logger.info("an attached %s could not be read", suffix, exc_info=True)
                parsed = None
            if parsed is None:
                raise FileRefused("file_unreadable", f"the file is damaged, protected with a password, or no {suffix} file")
            if parsed.annotations.get("extraction_incomplete", {}).get("reason") != "time_limit":
                _parsed.put(key, parsed)
        mime = {".pdf": "application/pdf", ".rtf": "application/rtf"}.get(suffix, "application/octet-stream")
        reading = Reading(parsed.text.decode("utf-8"), mime, _missing(parsed.annotations))
    if not reading.text.strip():
        raise FileRefused("file_no_text", "there is no text in this file. If it is a scan, attach pictures of its pages")
    return reading


def source(session_id: str, agent: str) -> str:
    """Whose the file is; ``session_archive`` removes everything below the conversation's name."""
    return f"{session_source(session_id)}:files:{agent}"


def _public(row: sqlite3.Row) -> dict[str, Any]:
    size = row["text_bytes"]
    return {"id": row["id"], "name": row["name"], "size": row["size"], "text_bytes": size,
            "sent_bytes": min(size, MAX_REF_BYTES), "notes": [note for note in row["notes"].split("\n") if note],
            "kept_until": datetime.fromtimestamp(row["created"] + KEEP_DAYS * _DAY, UTC).isoformat()}


class ChatFiles(Store):
    """The attached files of the conversations, in the store of the reply files."""

    _ROWS = ("SELECT f.id, f.name, f.size, f.sha256, r.created, u.text_bytes, u.notes FROM files AS f "
             "JOIN replies AS r ON r.id=f.reply JOIN uploads AS u ON u.file=f.id WHERE r.source=? AND r.created>=? ")

    def take(self, session_id: str, agent: str, name: str, data: bytes, *, now: float | None = None) -> dict[str, Any]:
        """Read, keep and describe one file. The same file again is the copy that is there."""
        now = time.time() if now is None else now
        name, digest = plain_name(name), hashlib.sha256(data).hexdigest()
        reading, owner = read(name, data), source(session_id, agent)
        for row in self._rows(owner, now):
            if (row["name"], row["sha256"]) == (name, digest) and self.read(row["id"], now=now) is not None:
                return _public(row)
        item = DeliverableFile(name, data, reading.mime, digest)

        def described(conn, rows):
            conn.execute("INSERT INTO uploads VALUES (?,?,?)",
                         (rows[0]["id"], len(reading.text.encode("utf-8")), "\n".join(reading.notes)))

        (kept,) = self.keep(owner, f"file:{digest}", [("", item)], [], now=now, beside=described)
        return next(_public(row) for row in self._rows(owner, now) if row["id"] == kept["id"])

    def _rows(self, owner: str, now: float) -> list[sqlite3.Row]:
        if not self._there():
            return []
        with self._db() as conn:
            return conn.execute(self._ROWS + "ORDER BY r.id", (owner, now - KEEP_DAYS * _DAY)).fetchall()

    def of(self, session_id: str, agent: str) -> list[dict[str, Any]]:
        """The kept files of one conversation with one agent, oldest first."""
        return [_public(row) for row in self._rows(source(session_id, agent), time.time())]

    def texts(self, session_id: str, agent: str, ids: list[str]) -> list[tuple[str, Reading]]:
        """The names and texts of the files a turn names, in its order."""
        names = {row["id"]: row["name"] for row in self._rows(source(session_id, agent), time.time())}
        out = []
        for file_id in ids:
            found = self.read(file_id) if file_id in names else None
            if found is None:
                raise FileRefused("attachment_not_kept", "an attached file is no longer kept for this conversation and "
                                                         "agent. Attach it again", 410)
            out.append((names[file_id], read(names[file_id], found[1])))
        return out

    def discard(self, session_id: str, agent: str, file_id: str | None = None) -> int:
        """Remove one attached file, or all of this conversation's with this agent; how many went."""
        if not self._there() or file_id is not None and not _ID.fullmatch(file_id):
            return 0
        with self._db() as conn:
            gone = [row["reply"] for row in conn.execute(
                "SELECT f.id, f.reply FROM files AS f JOIN replies AS r ON r.id=f.reply JOIN uploads AS u ON u.file=f.id "
                "WHERE r.source=?", (source(session_id, agent),)).fetchall() if file_id in (None, row["id"])]
            self._drop(conn, gone)
        if gone:                    # nor does its text stay in memory
            _parsed.clear()
        return len(gone)


__all__ = ["MAX_BYTES", "MAX_PER_TURN", "ChatFiles", "FileRefused", "Reading", "plain_name", "read", "source"]
