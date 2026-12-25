"""Strict CLI projection and create-only export of retained conversation text.

The hub supplies the redacted current history. This module neither loads local
session storage nor resumes a session.
"""

from __future__ import annotations

import json
import os
import stat
import tempfile
from contextlib import suppress
from pathlib import Path
from typing import Any

from agents.core.session_document import (
    MAX_TRANSCRIPT_BYTES,
    encode_document,
    project_transcript,
)
from agents.core.session_document import (
    MAX_TRANSCRIPT_TURNS as MAX_TRANSCRIPT_TURNS,
)
from agents.core.validation import is_valid_session_id

valid_session_id = is_valid_session_id


def encode_transcript(raw: Any, session_id: str, *, transfer: bool = False) -> bytes:
    return encode_document(project_transcript(raw, session_id, transfer=transfer))


def whole_transcript(client: Any, session_id: str) -> bytes:
    """Every message of a chat, those that left its window included, page by page."""
    invalid = "Invalid retained session transcript received from the hub"
    turns: list[dict] = []
    start = 0
    while True:
        raw = client.get(f"/sessions/{session_id}/transcript?from_turn={start}")
        page = project_transcript(raw, session_id)
        # A hub that does not know pages answers with the newest messages instead.
        if type(raw.get("from_turn")) is not int or raw["from_turn"] != start or (start == 0 and raw.get("earlier_turns")):
            raise ValueError(invalid)
        if any(type(row.get("turn")) is not int for row in raw["turns"]):
            raise ValueError(invalid)
        turns += [{"turn": row["turn"], **kept} for row, kept in zip(raw["turns"], page["turns"], strict=True)]
        following = raw.get("next_turn")
        if following is None:
            break
        if type(following) is not int or following <= start:
            raise ValueError(invalid)
        start = following
    return json.dumps({"schema_version": 1, "session_id": session_id, "scope": "whole_history",
                       "redacted": True, "turn_count": len(turns), "turns": turns},
                      ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")


def read_transcript_file(path: str) -> str:
    """Read one stable, regular UTF-8 transfer file within the import bound."""
    source = Path(path).expanduser().absolute()
    if any(part.is_symlink() for part in (source, *source.parents)):
        raise ValueError("Invalid transfer file")
    descriptor = os.open(source, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    try:
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode) or before.st_size > MAX_TRANSCRIPT_BYTES:
            raise ValueError("Invalid transfer file")
        with os.fdopen(descriptor, "rb", closefd=False) as handle:
            raw = handle.read(MAX_TRANSCRIPT_BYTES + 1)
        after = os.fstat(descriptor)
        if (len(raw) > MAX_TRANSCRIPT_BYTES or len(raw) != before.st_size
                or (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
                != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)):
            raise ValueError("Invalid transfer file")
        return raw.decode("utf-8")
    finally:
        os.close(descriptor)


def write_transcript_file(path: str, data: bytes) -> None:
    """Publish a fully written owner-only file atomically without replacing a path.

    Hard-link (POSIX) or non-replacing rename (Windows) is required: a failure has no
    overwrite fallback. Temporary cleanup happens inside a private directory and never
    unlinks the destination.
    """
    destination = Path(path)
    if os.name == "nt":
        if not callable(getattr(os, "rename", None)):
            raise OSError("Secure retained transcript file export is unavailable")
        from agents.core.persistence.private_file import (
            _close_windows_handle,
            _create_windows_private,
        )

        temporary = tempfile.TemporaryDirectory(
            prefix=".nerva-transcript-", dir=destination.parent
        )
        try:
            source = Path(temporary.name) / "transcript.json"
            win_handle = _create_windows_private(source)
            try:
                with open(source, "wb") as handle:
                    handle.write(data + b"\n")
                    handle.flush()
                    os.fsync(handle.fileno())
            finally:
                _close_windows_handle(win_handle)
            if destination.exists() or destination.is_symlink():
                raise FileExistsError(str(destination))
            os.rename(source, destination)
        finally:
            with suppress(OSError):
                temporary.cleanup()
        return
    if not callable(getattr(os, "fchmod", None)) or not callable(getattr(os, "link", None)):
        raise OSError("Secure retained transcript file export is unavailable")
    temporary = tempfile.TemporaryDirectory(prefix=".nerva-transcript-", dir=destination.parent)
    try:
        descriptor, source = tempfile.mkstemp(dir=temporary.name)
        with os.fdopen(descriptor, "wb") as handle:
            os.fchmod(handle.fileno(), 0o600)
            handle.write(data + b"\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.link(source, destination)
    finally:
        # A published file is complete even if its temporary link cannot be
        # cleaned up. Never remove the final path as part of recovery.
        with suppress(OSError):
            temporary.cleanup()
