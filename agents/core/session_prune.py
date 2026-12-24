"""H141 — delete several chats at once, after a review, with a way back.

Two steps. :func:`review` turns a selection (the chats the owner ticked, or a rule: idle for
so many days, empty, from one source) into the exact list of chats that would go, each with a
``revision``: a digest of everything the hub keeps under the chat's ids, taken from the very
record a backup holds (``session_archive.record_digest``). :func:`prune` deletes that list
and nothing else. A chat that changed since the review (a turn, a pin, a note, a checklist
item, a new part) or that someone is on stops the whole request before anything is deleted.

A chat here is a conversation: every session of a continued chat goes, and comes back,
together. Each session is deleted through ``session_archive.delete_leased`` (turn lease,
encrypted backup first, then its rows, files and recall entries), the newest first. A delete
that stops between two parts says how many are gone. The same request goes on from there: the
copies of the parts it deleted and the parts still here must together be what was confirmed.
What is kept under an id is compared with its copy once more inside the transaction that
deletes its rows: a pin or a title that lands while the copy is written keeps that chat
(``changed``, in ``failed``), and a delete that stops before the rows leaves no copy behind.

:func:`restore` is the undo. The backups of one request share a name (``.b-<batch>``), so
``session_archive.prune_backups`` keeps or drops them together, and the set stays until
``JARVIS_SESSION_BACKUP_KEEP`` newer deletes were made. A restored chat is marked with the copy
it came from, so an older version that is open is never taken for a newer copy. What comes back: the transcript, the
title, pin, archive and project marks, the lineage, the standing of imported text, the
checklist, the note, the recall entries and the place in the search index. What does not:
the results of approved actions, a ``/personality`` choice, a channel's binding, loaded
skills; a schedule comes back paused, and a task that was running is not started again.

A rule never matches a pinned chat, one with a schedule or one that is open; ticking a
pinned chat is the owner's own choice, and the review marks it.
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from agents.core import session_archive as archive
from agents.core.foreign_history import SOURCES
from agents.core.session_titles import title_fields

logger = logging.getLogger("jarvis.session_prune")

#: The most chats one request reviews and deletes; a review says how many more match.
MAX_CHATS = 200
MAX_DAYS = 36500
SOURCE_CHOICES = ("native", *sorted(SOURCES))
#: What the list of deleted sets opens to show titles.
_TITLES_PER_SET = 5
_TITLE_BYTES = 64 * 1024 * 1024
_REASONS = {"id_in_use", "imported_again", "parent_missing", "copy_unreadable", "other_version"}


class PruneRefused(RuntimeError):
    """The request was refused and nothing was deleted; ``details`` are fields of the answer:
    which chats are not as reviewed, and what the same request had deleted before."""

    def __init__(self, reason: str, status: int = 409, details: dict | None = None) -> None:
        super().__init__(reason)
        self.reason, self.status, self.details = reason, status, details or {}


@dataclass(frozen=True)
class Selection:
    session_ids: tuple[str, ...] = ()
    older_than_days: int | None = None
    empty_only: bool = False
    source: str | None = None
    archived: str = "any"          # any | active | archived


@dataclass
class _Session:
    id: str
    instance: str
    activity: str | None
    turns: int
    metadata: str | None
    root: str
    made: str
    source: str | None
    seeded: bool
    scheduled: bool

    @property
    def meta(self) -> dict:
        try:
            meta = json.loads(self.metadata or "{}")
        except ValueError:
            return {}
        return meta if isinstance(meta, dict) else {}


@dataclass
class _Chat:
    """One conversation: its sessions, the root first."""
    sessions: list[_Session]
    shown: str = ""                # the session id this chat is reviewed under
    metas: list[dict] = field(default_factory=list)
    digests: dict[str, str] = field(default_factory=dict)      # by session id, from _seal

    def __post_init__(self) -> None:
        self.metas = [session.meta for session in self.sessions]
        self.shown = self.shown or self.sessions[-1].id

    @property
    def title(self) -> str:
        titles = {s.id: title_fields(s.metadata)["title"] for s in self.sessions}
        return titles[self.shown] or next((title for title in titles.values() if title), "")

    def marked(self, key: str) -> bool:
        return any(meta.get(key) for meta in self.metas)

    @property
    def archived(self) -> bool:
        return all(meta.get("archived_at") for meta in self.metas)

    @property
    def scheduled(self) -> bool:
        return any(session.scheduled for session in self.sessions)

    @property
    def activity(self) -> str | None:
        return max((s.activity for s in self.sessions if s.activity), default=None)

    @property
    def revision(self) -> str:
        return _digest(sorted(self.digests.values()))

    def row(self, *, empty: bool = False) -> dict:
        return {"session_id": self.shown, "title": self.title, "revision": self.revision,
                "turns": max(s.turns for s in self.sessions), "last_activity": self.activity,
                "source": next((s.source for s in self.sessions if s.source), "native"),
                "archived": self.archived, "pinned": self.marked("pinned_at"), "scheduled": self.scheduled,
                "sessions": len(self.sessions), "empty": empty}


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=True, separators=(",", ":")).encode()).hexdigest()


_READ_SQL = """SELECT s.id, s.instance_id, s.started_at, s.ended_at, s.turn_count, s.metadata,
    COALESCE(c.root_id, s.id), COALESCE(c.created_at, ''), i.source, c.session_id IS NOT NULL OR i.session_id IS NOT NULL,
    COALESCE((SELECT 1 FROM session_heartbeats h WHERE h.session_id=s.id
              AND json_extract(h.state,'$.status') IN ('active','running')), 0)
      OR COALESCE((SELECT 1 FROM session_history_instances b WHERE b.session_id=s.id
              AND json_extract(b.background_task,'$.status') IN ('queued','running')), 0)
    FROM sessions s LEFT JOIN session_continuations c ON c.session_id=s.id
    LEFT JOIN session_imports i ON i.session_id=s.id"""


def _session(row: tuple) -> _Session:
    sid, instance, started, ended, turns, metadata, root, made, source, seeded, scheduled = row
    session = _Session(sid, instance, None, int(turns or 0), metadata, root, made, source, bool(seeded),
                       bool(scheduled))
    kept = session.meta.get("kept_at")
    session.activity = max((at for at in (ended or started, kept) if isinstance(at, str)), default=None)
    return session


def _connection(checkpoints: Any) -> sqlite3.Connection:
    conn = getattr(checkpoints, "_conn", None)
    if conn is None:
        raise PruneRefused("store_unavailable", 503)
    return conn


def _find(checkpoints: Any, session_id: str) -> _Chat | None:
    """The conversation ``session_id`` is part of, read now; None when there is none."""
    conn = _connection(checkpoints)
    with checkpoints._lock:
        sessions = [_session(conn.execute(f"{_READ_SQL} WHERE s.id=?", (sid,)).fetchone())
                    for sid in checkpoints._lineage_locked(session_id)]
    return _Chat(sessions, session_id) if sessions else None


def _all(checkpoints: Any) -> list[_Chat]:
    conn = _connection(checkpoints)
    with checkpoints._lock:
        rows = conn.execute(_READ_SQL).fetchall()
    chats: dict[str, list[_Session]] = {}
    for row in rows:
        session = _session(row)
        chats.setdefault(session.root, []).append(session)
    return [_Chat(sorted(sessions, key=lambda s: (s.made, s.id))) for sessions in chats.values()]


def _record(orch: Any, session: _Session) -> dict:
    """What a backup of this session would hold now, recall and the editor row aside."""
    from agents.core import todo_tool

    return archive.collect(session.id, checkpoints=orch.checkpoints, todos=todo_tool.TODOS,
                           notes=getattr(orch, "notes", None), outcomes_queue=getattr(orch, "autonomy_queue", None),
                           session_instance=session.instance)


def _seal(orch: Any, chat: _Chat) -> bool:
    """Read everything the chat holds and set its revision; False when it cannot be read."""
    try:
        chat.digests = {session.id: archive.record_digest(_record(orch, session)) for session in chat.sessions}
        return True
    except Exception:  # noqa: BLE001 - what cannot be read cannot be backed up, so it is not offered
        logger.warning("a chat could not be read for a review", exc_info=True)
        return False


def revision_of(orch: Any, session_id: str) -> str | None:
    """The revision a review would show for this chat now (an import's undo is bound to it)."""
    chat = _find(orch.checkpoints, session_id)
    return chat.revision if chat and _seal(orch, chat) else None


def _in_use(orch: Any) -> set[str]:
    return archive.live_session_ids(orch) | {getattr(orch, "session_id", None)}


def _has_content(orch: Any, session: _Session) -> bool:
    """Whether anything was ever said or kept in this session. A transcript that cannot be
    read counts as content: "empty" is a claim, never a guess."""
    from agents.core.todo_tool import TODOS

    memory = getattr(orch, "memory", None)
    notes = getattr(orch, "notes", None)
    if (session.turns or session.seeded
            or getattr(getattr(memory, "conversation", None), "sessions", {}).get(session.id)
            or TODOS.read(session.id)["todos"] or (notes is not None and notes.get(session.id))):
        return True
    for name, path in archive._files(session.id, None).items():
        try:
            if name != "snapshot":
                if path.stat().st_size:
                    return True
            elif json.loads(path.read_text(encoding="utf-8"))["turns"]:
                return True
        except FileNotFoundError:
            continue
        except (OSError, ValueError, KeyError, TypeError):
            return True
    return False


def _placeholder(chat: _Chat) -> bool:
    """The blank session a start makes; the lists hide it, so a rule does not count it."""
    return all(meta.get("startup_placeholder") and not s.turns and not meta.get("title")
               for s, meta in zip(chat.sessions, chat.metas, strict=True))


def _review(orch: Any, selection: Selection) -> dict:
    checkpoints, live = orch.checkpoints, _in_use(orch)
    skipped: list[dict] = []
    found: list[_Chat] = []

    def skip(chat: _Chat, reason: str) -> None:
        skipped.append({"session_id": chat.shown, "title": chat.title, "reason": reason})

    def empty(chat: _Chat) -> bool:
        return not any(_has_content(orch, session) for session in chat.sessions)

    if selection.session_ids:
        seen: set[str] = set()
        for sid in dict.fromkeys(selection.session_ids):
            chat = _find(checkpoints, sid)
            if chat is None:
                skipped.append({"session_id": sid, "title": "", "reason": "not_found"})
                continue
            ids = {s.id for s in chat.sessions}
            if ids & seen:
                continue
            seen |= ids
            if ids & live:
                skip(chat, "in_use")
                continue
            found.append(chat)
    else:
        cutoff = (None if selection.older_than_days is None
                  else (datetime.now(UTC) - timedelta(days=selection.older_than_days)).isoformat())
        for chat in sorted(_all(checkpoints), key=lambda c: (c.activity or "", c.shown)):
            if (_placeholder(chat)
                    or (cutoff is not None and not (chat.activity and chat.activity < cutoff))
                    or (selection.source and chat.row()["source"] != selection.source)
                    or (selection.archived != "any" and chat.archived != (selection.archived == "archived"))):
                continue
            if selection.empty_only and not empty(chat):
                continue
            if {s.id for s in chat.sessions} & live:
                skip(chat, "in_use")
            elif chat.marked("pinned_at"):
                skip(chat, "pinned")
            elif chat.scheduled:
                skip(chat, "scheduled")
            else:
                found.append(chat)
    more = max(0, len(found) - MAX_CHATS)
    rows = []
    for chat in found[:MAX_CHATS]:
        if not _seal(orch, chat):
            skip(chat, "unreadable")
            continue
        # After the revision: what is written from here on is a change the delete refuses.
        blank = empty(chat)
        if blank or not selection.empty_only:
            rows.append(chat.row(empty=blank))
    return {"chats": rows, "total": len(rows) + more, "more": more,
            "skipped": skipped[:MAX_CHATS], "skipped_total": len(skipped), "undo": _window(),
            "review_sha256": _digest([[row["session_id"], row["revision"]] for row in rows])}


async def review(orch: Any, selection: Selection) -> dict:
    """What a delete of ``selection`` would remove. Reads only."""
    return await asyncio.to_thread(_review, orch, selection)


def _keep() -> int:
    from agents.core.env_config import env_int

    return env_int("JARVIS_SESSION_BACKUP_KEEP", archive.BACKUP_KEEP_DEFAULT, minimum=1)


def _window() -> dict:
    return {"kept_until_newer_deletes": _keep()}


def _lock(orch: Any) -> asyncio.Lock:
    """One bulk delete or undo at a time: a repeated click waits and then finds the work done."""
    return orch.__dict__.setdefault("_session_prune_lock", asyncio.Lock())


def _batch(request_id: str) -> str:
    return hashlib.sha256(f"nerva:prune:{request_id}".encode()).hexdigest()[:16]


def _newest_copies(files: Iterable[Path]) -> dict[str, Path]:
    """The newest backup of each session in a set (which lists its files newest first)."""
    copies: dict[str, Path] = {}
    for path in files:
        match = archive._COPY_RE.match(path.name)
        if match is not None:
            copies.setdefault(match.group(1), path)
    return copies


def _set_files(set_id: str) -> list[Path]:
    return next((files for files in archive.backup_sets(archive.default_backup_dir())
                 if archive.set_id(files[0].name) == set_id), [])


@dataclass
class _Asked:
    """One chat of a confirmed request, as it is now."""
    session_id: str
    chat: _Chat | None = None                           # what is still here of it
    gone: dict[str, Path] = field(default_factory=dict)  # parts this same request deleted before, by id
    title: str = ""
    reason: str = ""                                    # why it is not what was confirmed

    def row(self, **more: Any) -> dict:
        left = self.chat.sessions if self.chat else []
        return {"session_id": self.session_id, "title": self.title, "sessions": len(self.gone),
                "parts": len(self.gone) + len(left), "left": left[-1].id if left else None, **more}


def _key(path: Path) -> str:
    return path.name.rsplit(".c-", 1)[-1].removesuffix(archive.BACKUP_SUFFIX)


def _asked(orch: Any, session_id: str, revision: str, copies: dict[str, Path], live: set[str]) -> _Asked:
    """Whether the chat is what the owner confirmed. The revision covers every part, so parts
    this request deleted before count with what their copies hold: nothing else can make up
    the same revision, and a part that came back or changed since does not."""
    asked = _Asked(session_id, _find(orch.checkpoints, session_id))
    try:
        if asked.chat is None:
            if session_id not in copies:
                asked.reason = "not_found"
                return asked
            root = (archive.read_backup(copies[session_id]).get("continuation") or {}).get("root_id")
            asked.chat = _find(orch.checkpoints, root) if root and root != session_id else None
            key = _key(copies[session_id])
        here = {session.id for session in asked.chat.sessions} if asked.chat else set()
        digests = []
        if asked.chat:
            asked.title = asked.chat.title
            records = [_record(orch, session) for session in asked.chat.sessions]
            key = archive.conversation_key(records[0])
            digests = [archive.record_digest(record) for record in records]
            asked.chat.digests = dict(zip((s.id for s in asked.chat.sessions), digests, strict=True))
        asked.gone = {sid: path for sid, path in copies.items() if sid not in here and _key(path) == key}
        for sid, path in asked.gone.items():
            record = archive.read_backup(path)
            digests.append(archive.record_digest(record))
            title = title_fields((record.get("session") or {}).get("metadata"))["title"] or ""
            asked.title = (title or asked.title) if sid == session_id else asked.title or title
    except Exception:  # noqa: BLE001 - what cannot be read cannot vouch for itself
        logger.warning("a chat of a bulk delete, or its copy, could not be read", exc_info=True)
        asked.reason = "unreadable"
        return asked
    if _digest(sorted(digests)) != revision:
        asked.reason = "changed"
    elif here & live:
        asked.reason = "in_use"
    return asked


def _check(orch: Any, chats: list[dict], batch: str) -> list[_Asked]:
    """Every chat of the request; raises when one is not what the owner confirmed."""
    copies, live = _newest_copies(_set_files(f"b-{batch}")), _in_use(orch)
    current = [_asked(orch, chat["session_id"], chat["revision"], copies, live) for chat in chats]
    if any(asked.reason for asked in current):
        gone = any(asked.gone for asked in current)
        raise PruneRefused("changed", 409, {
            "changed": [asked.row(reason=asked.reason) for asked in current if asked.reason],
            # What can still be reviewed again, and the set an earlier try of this request left.
            "left": [asked.chat.sessions[-1].id for asked in current if asked.chat],
            "set_id": f"b-{batch}" if gone else None})
    return current


def _still_there(checkpoints: Any, session_id: str) -> bool:
    conn = _connection(checkpoints)
    with checkpoints._lock:
        return conn.execute("SELECT 1 FROM sessions WHERE id=?", (session_id,)).fetchone() is not None


async def _delete_chat(orch: Any, asked: _Asked, batch: str) -> str:
    """Delete what is left of a conversation, newest first, moving each part that went from
    ``asked.chat`` to ``asked.gone``; why it stopped, or ``""`` when nothing is left."""
    chat, checkpoints = asked.chat, orch.checkpoints
    expected = chat.revision if chat else ""

    def whole() -> bool:                       # a part added since is seen before the first goes
        now = _find(checkpoints, chat.shown)
        return now is not None and _seal(orch, now) and now.revision == expected

    first = bool(chat and len(chat.sessions) > 1)
    unfinished = set(asked.gone)               # rows known gone, their files perhaps not
    while chat and chat.sessions:
        session, reason = chat.sessions[-1], ""
        try:
            await archive.delete_leased(
                orch, session.id, live=_in_use(orch), still_eligible=whole if first else None, prune=False,
                batch=batch, matches=lambda record, was=chat.digests[session.id]: archive.record_digest(record) == was)
        except archive.SessionDeleteError as exc:
            # approval_outcomes_unavailable: the chat itself is gone, only those records stayed.
            reason = {"no_longer_expired": "changed", "has_continuations": "changed", "active_session": "in_use",
                      "not_found": "changed", "approval_outcomes_unavailable": ""}.get(exc.reason, exc.reason)
        except (OSError, sqlite3.Error, PruneRefused):
            logger.warning("a chat of a bulk delete could not be deleted", exc_info=True)
            reason = "store_unavailable"
        first = False
        if reason and await asyncio.to_thread(_still_there, checkpoints, session.id):
            return reason
        copy = (await asyncio.to_thread(lambda: _newest_copies(_set_files(f"b-{batch}")))).get(session.id)
        if copy is None:                       # gone, and not by this request
            return reason or "store_unavailable"
        chat.sessions.pop()
        asked.gone[session.id] = copy
        if reason:
            unfinished.add(session.id)
    asked.chat = None
    for sid in sorted(unfinished):
        if not await _clear_rest(orch, sid, asked.gone[sid]):
            return "files_left"
    return ""


async def _clear_rest(orch: Any, session_id: str, copy: Path) -> bool:
    """Remove what is still kept under the id of a deleted chat, if it is what the copy
    holds; whether nothing of it is left. A delete that stops after the rows (a file another
    program holds open) leaves the files, the note and the checklist behind."""
    from agents.core import todo_tool
    from agents.core.memory import session_index

    memory, notes, todos = getattr(orch, "memory", None), getattr(orch, "notes", None), todo_tool.TODOS
    conversation = getattr(memory, "conversation", memory)

    def files() -> bool:
        record, left = archive.read_backup(copy), False
        instance = (record.get("session") or {}).get("instance_id")
        if getattr(conversation, "instances", {}).get(session_id) in (None, instance):
            for name in ("sessions", "instances", "foreign_origins"):
                getattr(conversation, name, {}).pop(session_id, None)
        now = archive.collect(session_id, checkpoints=None, todos=None)
        for name, path in archive._files(session_id, None).items():
            if path.is_file() and archive.file_bytes(now, name) == archive.file_bytes(record, name):
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    left = True
        if todos.read(session_id) == record.get("todo"):
            todos.forget(session_id)
        if notes is not None and record.get("note") and notes.get(session_id) == record["note"]:
            notes.clear(session_id)
        session_index.forget_sessions(archive._files(session_id, None)["snapshot"].parent, [session_id])
        return not left

    async with contextlib.AsyncExitStack() as held:
        if not await held.enter_async_context(orch.turn_lease(session_id)):
            return False
        for lock in archive._memory_locks(memory):
            await held.enter_async_context(lock)
        try:
            if await asyncio.to_thread(_still_there, orch.checkpoints, session_id):
                return True
            return await asyncio.to_thread(files)
        except Exception:  # noqa: BLE001 - said as "a file is left", and tried again with the request
            logger.warning("what a deleted chat left could not be removed", exc_info=True)
            return False


async def prune(orch: Any, chats: list[dict], request_id: str) -> dict:
    """Delete exactly the reviewed ``chats`` (``{session_id, revision}``).

    Raises :class:`PruneRefused` with nothing deleted when the purge contract refuses or
    when any chat is not what was reviewed. After that check each chat stands alone: one
    that cannot be deleted (busy, its backup did not land) is named in ``failed`` and the
    rest go. A row says how many of the chat's ``parts`` are gone (``sessions``) and, when
    some stay, which session is ``left``. The same ``request_id`` again goes on where an
    interrupted or failed run stopped, also in the middle of a continued chat."""
    from agents.core.data_purge import purge_contract_denial

    denied = purge_contract_denial(source="api.sessions.prune", backup_first=True, memory=True,
                                   session_count=len(chats))
    if denied is not None:
        raise PruneRefused(f"contract denied: {denied}", 403)
    batch = _batch(request_id)
    async with _lock(orch):
        current = await asyncio.to_thread(_check, orch, chats, batch)
        deleted: list[dict] = []
        failed: list[dict] = []
        for asked in current:
            earlier = asked.chat is None
            reason = await _delete_chat(orch, asked, batch)
            if reason:
                failed.append(asked.row(reason=reason))
            else:
                deleted.append(asked.row(**({"earlier": True} if earlier else {})))
        any_gone = any(asked.gone for asked in current)
        if any_gone:
            # Once, after the run, the usual few sets on top of this one (delete_lineage does the same).
            await asyncio.to_thread(archive.prune_backups, archive.default_backup_dir(), _keep() + 1)
    logger.info("bulk delete: %d chat(s) deleted, %d left", len(deleted), len(failed))
    return {"ok": not failed, "set_id": f"b-{batch}" if any_gone else None, "deleted": deleted,
            "failed": failed, "undo": _window()}


def _held(orch: Any, session_id: str, copy: Path, *, record: dict | None = None) -> str:
    """What the hub has under a copy's id: ``""`` (nothing), ``back`` (this copy was put back,
    or the chat holds exactly what it holds), ``other_version`` (the same chat in another
    state) or ``id_in_use`` (another chat)."""
    row = orch.checkpoints.session_row(session_id)
    if row is None:
        return ""
    stamp = archive._COPY_RE.match(copy.name).group(2)
    here = _find(orch.checkpoints, session_id)
    session = next((s for s in here.sessions if s.id == session_id), None) if here else None
    if session is None:
        return ""
    restored = session.meta.get("restored_copies")
    if isinstance(restored, list) and stamp in restored:
        return "back"
    try:
        record = record or archive.read_backup(copy)
        if (record.get("session") or {}).get("instance_id") != session.instance:
            return "id_in_use"
        same = (archive.record_digest(_record(orch, session), ignore_undo=True)
                == archive.record_digest(record, ignore_undo=True))
    except Exception:  # noqa: BLE001 - a copy that does not open is not known to be back
        logger.warning("a deleted chat's copy could not be compared", exc_info=True)
        return "other_version"
    return "back" if same else "other_version"


def _sets(orch: Any) -> list[dict]:
    _connection(orch.checkpoints)
    out, budget = [], _TITLE_BYTES
    for files in archive.backup_sets(archive.default_backup_dir()):
        name = archive.set_id(files[0].name)
        copies = _newest_copies(files)
        if not name or not copies:
            continue
        chats: dict[str, Path] = {}
        for path in files:                          # the root is deleted last: its copy comes first
            chats.setdefault(path.name.rsplit(".c-", 1)[-1], path)
        titles, readable = [], True
        for path in list(chats.values())[:_TITLES_PER_SET]:
            try:
                budget -= path.stat().st_size
                if budget < 0:
                    break
                titles.append(title_fields((archive.read_backup(path).get("session") or {}).get("metadata"))["title"]
                              or "Untitled")
            except Exception:  # noqa: BLE001 - any copy that does not open is reported as such
                readable = False
        states = {_held(orch, sid, path) for sid, path in copies.items()}
        stamp = max(archive._COPY_RE.match(path.name).group(2) for path in copies.values())
        out.append({"set_id": name, "conversations": len(chats), "sessions": len(copies), "titles": titles,
                    "readable": readable, "back": states == {"back"}, "other_version": "other_version" in states,
                    "deleted_at": datetime.strptime(stamp, "%Y%m%dT%H%M%S%fZ").replace(tzinfo=UTC).isoformat()})
    return out


async def deleted_sets(orch: Any) -> dict:
    """The deletes that can still be undone, newest first."""
    return {"sets": await asyncio.to_thread(_sets, orch), "undo": _window()}


def _mtime(record: dict, name: str) -> int:
    known = (record.get("mtimes") or {}).get(name)
    if isinstance(known, int):
        return known
    session = record.get("session") or {}
    try:
        return int(datetime.fromisoformat(session.get("ended_at") or session.get("started_at")).timestamp() * 1e9)
    except (TypeError, ValueError):
        return 0


def _write_back(checkpoints: Any, records: list[dict], missing: set[str]) -> dict[str, dict]:
    """The files, then the rows: a stop in between leaves no chat without its transcript,
    and what this call wrote is taken away again when the rows do not land."""
    from agents.core.persistence.private_file import atomic_private_write

    written: list[Path] = []
    try:
        for record in records:
            if record["session_id"] not in missing:
                continue
            for name, path in archive._files(record["session_id"], None).items():
                payload = archive.file_bytes(record, name)
                if payload is None:
                    continue
                path.parent.mkdir(parents=True, exist_ok=True)
                try:
                    atomic_private_write(path, lambda stage, data=payload: stage.write_bytes(data), exclusive=True)
                    written.append(path)
                except FileExistsError:
                    if path.read_bytes() != payload:      # not what a stopped undo left: someone's
                        raise ValueError("id_in_use") from None
                # Its old time, not now: the hub opens the newest transcript when it starts.
                os.utime(path, ns=(_mtime(record, name),) * 2)
        return checkpoints.restore_session_rows(records, at=datetime.now(UTC).isoformat())
    except BaseException:
        for path in written:
            path.unlink(missing_ok=True)
        raise


def _missing(orch: Any, records: list[dict], files: dict[str, Path]) -> tuple[set[str], set[str]]:
    """The sessions to put back, and those open in another version, which stay as they are.
    Raises when that is all there is to say: nothing would come back."""
    held = {record["session_id"]: _held(orch, record["session_id"], files[record["session_id"]], record=record)
            for record in records}
    missing = {sid for sid, state in held.items() if not state}
    other = {sid for sid, state in held.items() if state == "other_version"}
    if "id_in_use" in held.values():
        raise ValueError("id_in_use")
    if other and not missing:
        raise ValueError("other_version")
    return missing, other


def _read_set(files: dict[str, Path]) -> list[dict]:
    """The copies of one conversation, each after the session it continues."""
    from agents.core.session_files import is_session_stem

    waiting: dict[str, dict] = {}
    for sid, path in files.items():
        try:
            record = archive.read_backup(path)
            valid = record["session_id"] == sid and is_session_stem(sid) and isinstance(record["session"], dict)
        except Exception as exc:  # noqa: BLE001 - wrong key, damaged or not a copy at all
            logger.warning("a deleted chat's copy could not be read (%s)", type(exc).__name__)
            valid = False
        if not valid:
            raise ValueError("copy_unreadable")
        waiting[sid] = {**record, "copy": archive._COPY_RE.match(path.name).group(2)}
    ordered: list[dict] = []
    while waiting:
        ready = [sid for sid, record in waiting.items()
                 if (record.get("continuation") or {}).get("parent_id") not in waiting]
        if not ready:
            raise ValueError("copy_unreadable")
        ordered += [waiting.pop(sid) for sid in sorted(ready)]
    return ordered


async def _restore_chat(orch: Any, files: dict[str, Path]) -> dict:
    from agents.core.memory import earlier_turns, persistence
    from agents.core.todo_tool import TODOS

    checkpoints, memory = orch.checkpoints, getattr(orch, "memory", None)
    records = await asyncio.to_thread(_read_set, files)
    conversation = getattr(memory, "conversation", memory)
    async with contextlib.AsyncExitStack() as held:
        for record in records:
            if not await held.enter_async_context(orch.turn_lease(record["session_id"])):
                raise ValueError("session_busy")
        for lock in archive._memory_locks(memory):
            await held.enter_async_context(lock)
        missing, other = await asyncio.to_thread(_missing, orch, records, files)
        for sid in missing:
            if getattr(conversation, "sessions", {}).get(sid):
                raise ValueError("id_in_use")
            for name in ("sessions", "instances", "foreign_origins", "revisions"):
                getattr(conversation, name, {}).pop(sid, None)
            for name in ("rewound_sessions", "pending_rewinds"):
                getattr(conversation, name, set()).discard(sid)
        states = await asyncio.to_thread(_write_back, checkpoints, records, missing)
        for record in records:
            sid = record["session_id"]
            if sid not in missing:
                continue
            TODOS.put_back(sid, record.get("todo") or {})
            notes = getattr(orch, "notes", None)
            if notes is not None and record.get("note") and not notes.get(sid):
                await asyncio.to_thread(notes.set, sid, record["note"])
    recall: int | None = 0
    for record in records:
        sid = record["session_id"]
        if sid not in missing:
            continue
        # H640: a copy from before a full chat's older messages were kept has them only in its log.
        await asyncio.to_thread(earlier_turns.settle_saved, sid, record["session"].get("instance_id"), checkpoints,
                                only_found=True)
        await asyncio.to_thread(persistence.reindex_session, sid)
        put = getattr(memory, "restore_session_embeddings", None)
        if record.get("recall") is None:
            recall = None
        elif record["recall"] and callable(put) and recall is not None:
            try:
                recall += await put(sid, archive.unpack_embeddings(record["recall"]))
            except Exception:  # noqa: BLE001 - the chat is back; only recall is not, and the answer says so
                logger.warning("a restored chat's recall entries could not be stored", exc_info=True)
                recall = None
        if record.get("editor"):
            from agents.core.acp import sessions as editor

            row = record["editor"]
            await asyncio.to_thread(editor.remember, sid, Path(row["cwd"]), parent=row.get("parent"))
    shown = records[-1]["session_id"]
    return {"session_id": shown, "title": states[shown]["title"], "sessions": len(records),
            "existing": not missing, "other_version": bool(other), "recall": recall}


async def restore(orch: Any, set_id: str) -> dict:
    """Undo one delete: put every chat of the set back as it was, each on its own (one that
    cannot come back is named in ``failed``). Running it twice changes nothing. A chat that is
    open in another version than the copy holds is never called back: it fails as
    ``other_version``, or, when only some of its parts are, comes back with that flag."""
    async with _lock(orch):
        copies = _newest_copies(await asyncio.to_thread(_set_files, set_id))
        if not copies:
            raise PruneRefused("not_found", 404)
        chats: dict[str, dict[str, Path]] = {}
        for sid, path in copies.items():
            chats.setdefault(path.name.rsplit(".c-", 1)[-1], {})[sid] = path
        restored: list[dict] = []
        failed: list[dict] = []
        for files in chats.values():
            try:
                restored.append(await _restore_chat(orch, files))
            except (ValueError, KeyError, TypeError) as exc:
                reason = str(exc) if str(exc) in _REASONS | {"session_busy"} else "copy_unreadable"
                failed.append({"session_id": next(iter(files)), "reason": reason})
            except (OSError, sqlite3.Error, PruneRefused):
                logger.warning("a deleted chat could not be put back", exc_info=True)
                failed.append({"session_id": next(iter(files)), "reason": "store_unavailable"})
    logger.info("undo of a delete: %d chat(s) back, %d not", len(restored), len(failed))
    return {"ok": not failed, "set_id": set_id, "restored": restored, "failed": failed}


__all__ = ["MAX_CHATS", "MAX_DAYS", "SOURCE_CHOICES", "PruneRefused", "Selection", "deleted_sets", "prune",
           "restore", "review", "revision_of"]
