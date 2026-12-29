"""reply_files.py — the files a reply handed over, in the terminal (H580).

The hub keeps a copy of each and names it beside the reply; the bytes come from
``GET /api/chat/attachments/{id}``. A terminal draws no picture, so it says what there is and saves
what is asked for. What a hub sends as a name is only ever a file name here, and a file that
exists is never written over.
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from .chat_prompts import card_safe

#: More than any one attachment (the hub's own ceiling is 50 MiB).
MAX_BYTES = 64 * 1024 * 1024
DOWNLOAD_SECONDS = 120.0
_ID = re.compile(r"at-[0-9a-f]{32}")
_RESERVED = re.compile(r"(?i)^(con|prn|aux|nul|com[0-9]|lpt[0-9])(\\..*)?$")


def listed(reply: Any) -> list[dict[str, Any]]:
    """The files of one reply, each ``{"id", "name", "size"}``; anything malformed is left out."""
    rows = reply.get("attachments") if isinstance(reply, dict) else None
    files = []
    for row in rows if isinstance(rows, list) else []:
        if (isinstance(row, dict) and isinstance(row.get("id"), str) and _ID.fullmatch(row["id"])
                and type(row.get("size")) is int and row["size"] >= 0):
            files.append({"id": row["id"], "name": file_name(row.get("name")), "size": row["size"]})
    return files


def file_name(name: Any) -> str:
    plain = re.split(r"[\\/]", card_safe(name))[-1]
    plain = re.sub(r"[^A-Za-z0-9._ -]", "_", plain).strip(" .")[:96]
    return f"_{plain}" if not plain or _RESERVED.match(plain) else plain


def size_words(size: int) -> str:
    if size < 1024:
        return f"{size} bytes"
    return f"{size / 1024:.0f} KB" if size < 1024 * 1024 else f"{size / (1024 * 1024):.1f} MB"


def refusals(reply: Any) -> list[str]:
    """Why a file the reply named was not attached, when the hub said so."""
    notices = reply.get("notices") if isinstance(reply, dict) else None
    return [card_safe(row["text"]) for row in (notices if isinstance(notices, list) else [])
            if isinstance(row, dict) and row.get("code") == "attachment_refused" and isinstance(row.get("text"), str)]


def save(client: Any, file: dict[str, Any], where: Path) -> Path:
    """Write *file* to *where* (a folder, or a new file); ``OSError`` or ``ValueError`` says why not."""
    target = where / file["name"] if where.is_dir() else where
    if os.path.lexists(target):
        raise FileExistsError(f"{target} exists already; nothing was written")
    data = client.fetch(f"/api/chat/attachments/{file['id']}", limit=MAX_BYTES, timeout=DOWNLOAD_SECONDS)
    if len(data) != file["size"]:
        raise ValueError(f"{file['name']} did not arrive whole; nothing was written")
    try:
        with open(target, "xb") as out:
            out.write(data)
    except FileExistsError:
        raise FileExistsError(f"{target} exists already; nothing was written") from None
    except OSError:
        target.unlink(missing_ok=True)
        raise
    return target


__all__ = ["DOWNLOAD_SECONDS", "MAX_BYTES", "file_name", "listed", "refusals", "save", "size_words"]
