"""H197 — the files one sub-agent touched.

Three things are kept, each from where it is known:

* what it read, through ``file_read``, and the files whose lines a ``file_search`` gave it;
* the edits and commands it asked for. They run later, in the approval queue and outside the
  sub-agent, so a row names its request and what became of it is read from the queue when
  somebody looks (:func:`view`): waiting, run, failed, refused, expired;
* what changed on disk: the folders an approved command changed (``session_checkouts``) and,
  for a sub-agent with a git worktree of its own, the files git says it changed.

What an approved command or script read is not known, and is not claimed. The rows are paths of
the owner's files, so only the admin routes give them; the list everybody with the user token
reads has their number.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from contextvars import ContextVar, Token
from pathlib import Path
from typing import Any

logger = logging.getLogger("jarvis.subagent_files")

#: Rows kept for one sub-agent. Past it the oldest read goes first, and ``more`` says so.
MAX_FILES = 50
PATH_CHARS = 1000
_LOOKED = ("read", "search")
#: Which row an approval-gated tool leaves.
ASKED_OPS = {"file_write": "write", "file_patch": "patch", "file_delete": "delete", "terminal_run": "command"}

_SINK: ContextVar[Callable[..., None] | None] = ContextVar("nerva_child_files", default=None)


class ChildFiles:
    """The rows of one sub-agent, written from its tool calls (any thread)."""

    def __init__(self, on_change: Callable[[], None] | None = None) -> None:
        self._lock = threading.Lock()
        self._rows: dict[tuple, dict[str, Any]] = {}
        self._more = False
        self._on_change = on_change

    def note(self, path: object, op: str, task_id: object = None) -> None:
        text = str(path or "")[:PATH_CHARS]
        if not text:
            return
        task = task_id if type(task_id) is int and task_id > 0 else None
        key = (text, op, task)
        with self._lock:
            new = key not in self._rows
            self._rows.pop(key, None)
            self._rows[key] = {"path": text, "op": op, "at": round(time.time(), 3),
                               **({"task_id": task} if task is not None else {})}
            if len(self._rows) > MAX_FILES:
                self._more = True
                del self._rows[next((k for k in self._rows if k[1] in _LOOKED), next(iter(self._rows)))]
        if new and self._on_change is not None:
            self._on_change()

    def kept(self) -> dict[str, Any]:
        with self._lock:
            return {"rows": [dict(row) for row in self._rows.values()], "more": self._more}

    def __len__(self) -> int:
        with self._lock:
            return len(self._rows)


def bind(files: ChildFiles | None) -> Token:
    """The code that runs in this context works for the sub-agent of *files* (None: for none)."""
    return _SINK.set(files.note if files is not None else None)


def reset(token: Token) -> None:
    _SINK.reset(token)


def note(path: object, op: str, task_id: object = None) -> None:
    """Called where a file is read, found or asked for; nothing outside a sub-agent."""
    sink = _SINK.get()
    if sink is None:
        return
    try:
        sink(path, op, task_id)
    except Exception:  # noqa: BLE001 — a list for the owner never breaks a tool call
        logger.warning("a file a sub-agent touched was not noted", exc_info=True)


def note_asked(tool: str, args: Mapping[str, Any], task_id: object) -> None:
    """A gated call of a sub-agent was queued as *task_id*."""
    op = ASKED_OPS.get(tool)
    if op is not None:
        note(args.get("path") if op != "command" else args.get("cwd") or "the default folder", op, task_id)


# ── what is shown ────────────────────────────────────────────────────────────


def _became(queue: Any, task_id: int) -> str:
    from . import subagent_approvals

    task = queue.get(task_id) if queue is not None else None
    if task is None:
        return "gone"
    settled = subagent_approvals.decisions(queue, [{"task_id": task_id}])
    if settled is not None:
        return str(settled[0][0]["outcome"])
    return "running" if str(getattr(task.status, "value", task.status)) in ("approved", "running") else "waiting"


def view(kept: object, *, queue: Any = None, checkouts: Any = None, spawn_id: str = "",
         worktree: object = None) -> dict[str, Any]:
    """``{"files": [{path, op, state, at?, task_id?}], "files_more": bool}``, newest first,
    and ``files_unknown`` when no list was kept (a row from before there was one).
    Reads the queue and the checkout record; blocking."""
    rows = kept.get("rows") if isinstance(kept, Mapping) else None
    found: list[dict[str, Any]] = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, Mapping) or not isinstance(row.get("path"), str):
            continue
        shown = {key: row[key] for key in ("path", "op", "at", "task_id") if key in row}
        if row.get("op") in _LOOKED:
            shown["state"] = "read"
        else:
            try:
                shown["state"] = _became(queue, int(row.get("task_id") or 0))
            except Exception:  # noqa: BLE001 — said as unknown, never as done
                logger.warning("what became of a sub-agent's request could not be read", exc_info=True)
                shown["state"] = "gone"
        found.append(shown)
    found.reverse()
    found = [*_changed_by_commands(checkouts, spawn_id), *_changed_in(worktree), *found]
    if not isinstance(kept, Mapping):
        return {"files": found, "files_more": False, "files_unknown": True}
    return {"files": found, "files_more": bool(kept.get("more"))}


def _changed_by_commands(checkouts: Any, spawn_id: str) -> Iterable[dict[str, Any]]:
    read = getattr(checkouts, "of_child", None)
    if not callable(read) or not spawn_id:
        return []
    out = []
    for row in read(spawn_id):
        via = row.get("via") or []
        if "command" not in via and "unsure" not in via:
            continue                     # an edit: its file has a row of its own
        state = "changed" if "command" in via else "unsure"
        out += [{"path": str(Path(row["path"]) / folder), "op": "folder", "state": state, "at": row.get("last_at")}
                for folder in row.get("folders") or ["."]]
    return out[:MAX_FILES]


def _changed_in(worktree: object) -> Iterable[dict[str, Any]]:
    if not isinstance(worktree, Mapping) or not isinstance(worktree.get("path"), str):
        return []
    return [{"path": str(Path(worktree["path"]) / str(name)), "op": "worktree", "state": "changed"}
            for name in (worktree.get("changed_files") or [])[:MAX_FILES]]


__all__ = ["ASKED_OPS", "ChildFiles", "MAX_FILES", "bind", "note", "note_asked", "reset", "view"]
