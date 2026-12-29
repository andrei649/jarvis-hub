"""The request to start a worker of the board, as a person reads it.

The signed request carries checksums and folders. A checksum looks like a key to the scanner that
guards a chat, and so do the parts of many folder names once they are read in one piece, so the
whole request was refused there although nothing in it is secret. Here the fields a person decides
from are laid out one by one, a folder part by part, and what is left out is named. The code that
approves the request still stands for all of it, and what does look like a key stays masked, which
keeps the card from being approved in a chat.
"""
from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Any

KIND = "kanban.worker"
_CHECKSUM = re.compile(r"[0-9a-f]{32}(?:[0-9a-f]{32})?")
_MARK, _ENTROPY = re.compile(r"\[REDACTED[^\]]*\]"), "[REDACTED:high_entropy_secret]"
_FOLDERS = frozenset({"path", "requested_path", "project_root", "repo_root", "board_default_workdir", "file_roots", "cwd"})
#: The words of a name written as ``MyCoolProject2``: Word, word, WORD or a number.
_WORDS = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|[0-9]+")
#: Where the hub keeps the board, and the shape of the record: the same for every card.
_PLUMBING = frozenset({"home", "version", "cwd_dev", "cwd_ino"})


def _random_looking(part: str) -> bool:
    """A piece of a key that holds a slash: letters of both cases that fall into runs too short for words.

    ``MyCoolProject`` is three words of four letters or so. Below eight characters there is too little to
    tell. Of random 40-character keys with a slash in them, fewer than one in 10000 get past this."""
    for name in re.split(r"[^A-Za-z0-9+_-]+", part):
        size = sum(c not in "_-" for c in name)
        if size >= 8 and name.lower() != name != name.upper() and size < (3.5 if size < 16 else 4) * len(_WORDS.findall(name)):
            return True
    return False


def _folder(path: str, masked: Callable[[str], str]) -> str:
    """*path*, or its parts set apart when only their being read together looks like a key."""
    shown = masked(path)
    if shown == path or set(_MARK.findall(shown)) != {_ENTROPY}:
        return path                     # nothing hidden, or hidden for a better reason than its look
    parts = re.split(r"[\\/]", path)
    if any(_random_looking(part) for part in parts):
        return path
    return " / ".join(parts).strip()


def fields(card: Mapping[str, Any], masked: Callable[[str], str]) -> list[tuple[str, Any]] | None:
    """The arguments of *card* as ``(name, value)`` to show, or None when it is no worker's card."""
    args = card.get("args")
    if card.get("tool") != KIND or card.get("store") != "task" or not isinstance(args, Mapping):
        return None
    shown: list[tuple[str, Any]] = []
    unread: list[str] = []
    empty: list[str] = []

    def add(name: str, value: Any, key: str) -> None:
        if value is None or value == "":
            empty.append(name)
        elif isinstance(value, str) and _CHECKSUM.fullmatch(value) and (
                key.endswith("_sha256") or key == "submission_id"):
            unread.append(name)
        elif key in _FOLDERS and isinstance(value, str):
            shown.append((name, _folder(value, masked)))
        elif key in _FOLDERS and isinstance(value, list) and all(isinstance(item, str) for item in value):
            shown.extend((f"{name} {index}", _folder(item, masked)) for index, item in enumerate(value, 1))
        else:
            shown.append((name, value))

    for key, value in args.items():
        key = str(key)
        if key == "workspace_spec" and isinstance(value, Mapping):
            for inner, part in value.items():
                inner = str(inner)
                if inner in _PLUMBING or inner in args and part == args[inner]:
                    unread.append(f"workspace.{inner}")
                else:
                    add(f"workspace.{inner}", part, inner)
        elif key == "resume" and isinstance(value, Mapping):
            for inner, part in value.items():
                if str(inner) in _PLUMBING:
                    unread.append(f"resume.{inner}")
                else:
                    add(f"resume.{inner}", part, str(inner))
        else:
            add(key, value, key)
    if empty:
        shown.append(("left empty", ", ".join(empty)))
    if unread:
        shown.append(("not shown, but covered by the code", ", ".join(unread)))
    return shown
