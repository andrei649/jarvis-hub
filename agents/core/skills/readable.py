"""readable.py — a skill's files as the owner reads them, bounded.

One reader for three views: a quarantined skill before its approval (H331), an installed
skill on the Skills page and a source's skill before its install (H147). A file cut short,
binary, unreadable, behind a link or left out says so; nothing behind a link is read.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path

MAX_FILES = 50
FILE_CHARS = 64 * 1024
TOTAL_CHARS = 512 * 1024

#: What stands for the bytes of a link, and of a file that could not be read.
LINK = "symlink"
UNREADABLE = "unreadable"


def folder_entries(root: Path, *, skip: Callable[[str], bool]) -> Iterator[tuple[str, bytes | str]]:
    """``(relative path, bytes)`` of every file under ``root``, or :data:`LINK` /
    :data:`UNREADABLE` in place of the bytes. A link is named and never followed; when
    ``root`` is one itself, it is the only entry, under its own name."""
    from .signing import _is_link_like

    if _is_link_like(root):
        yield root.name, LINK
        return
    for current, folders, files in os.walk(root, followlinks=False):
        here = Path(current)
        linked = [name for name in sorted(folders) if _is_link_like(here / name)]
        folders[:] = [name for name in sorted(folders) if name not in linked]
        for name in [*linked, *sorted(files)]:
            path = here / name
            rel = path.relative_to(root).as_posix()
            if skip(rel):
                continue
            if name in linked or _is_link_like(path):
                yield rel, LINK
                continue
            try:
                yield rel, path.read_bytes()
            except OSError:
                yield rel, UNREADABLE


def bounded(entries: Iterable[tuple[str, bytes | str]], *, max_files: int = MAX_FILES,
            file_chars: int = FILE_CHARS, total_chars: int = TOTAL_CHARS) -> tuple[list[dict], int]:
    """``(files, how many were left out)``: SKILL.md first, then by path."""
    files: list[dict] = []
    shown = more = 0
    for rel, content in sorted(entries, key=lambda e: (e[0] != "SKILL.md", e[0])):
        if len(files) >= max_files:
            more += 1
            continue
        entry: dict = {"path": rel, "text": None}
        files.append(entry)
        if isinstance(content, str):
            entry[content] = True
            continue
        entry["size"] = len(content)
        entry["sha256"] = hashlib.sha256(content).hexdigest()
        try:
            text = content.decode("utf-8")
        except UnicodeDecodeError:
            entry["binary"] = True
            continue
        room = max(0, min(file_chars, total_chars - shown))
        entry["text"] = text[:room]
        entry["truncated"] = len(text) > room
        shown += len(entry["text"])
    return files, more
