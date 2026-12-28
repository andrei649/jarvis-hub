"""H218 — archived chats: put a conversation away, bring it back, or delete it for good.

Hermes keeps an Archived Chats view beside the chat list. Nerva's sessions could only be
listed and resumed; the only deletion was the install-wide ``/api/admin/forget``. Here:

- **Archive / unarchive.** A stamp (``archived_at``) in the session's metadata row. An
  archived session leaves ``GET /sessions`` and is listed by ``GET /sessions?archived=1``;
  nothing about it is deleted, and resuming it brings it back.
- **Auto-archive.** ``memory.auto_archive_days`` (0 = off) archives a session whose last
  activity is older than that many days, in the lifecycle sweep's archive phase (H262,
  ``agents/core/lifecycle_sweep.py``); a pinned session, and one a chat is on, is never touched.
- **Delete permanently.** Backup first, like the install-wide forget: what the hub keeps
  under the session's id (its rows — the session, checkpoints, clock, continuation seed
  and history binding —, the transcript snapshot and log, the compaction archive, its
  checklist and its note) is written, encrypted, to ``<id>-<stamp>.c-<key>.json.enc``
  beside the pre-forget archives, outside the data root (:func:`default_backup_dir`),
  fsynced and read back; only then is it deleted, with the chat's turn embeddings in
  long-term recall. A backup that did not land deletes nothing, and the backups of the
  newest few conversations are kept (``<key>`` names the conversation: the backups of a
  continued chat's sessions are kept or pruned together, :func:`backup_sets`). The
  route is admin-only, needs ``?confirm=DELETE`` and holds the session's turn lease; the
  session in use, and one another chat continues, cannot be deleted. Facts already
  extracted into the knowledge graph and the append-only audit log are not touched.
- **Retention (H262).** :func:`delete_expired` is the same delete, taken by the lifecycle
  sweep for an archived, unpinned session idle past the retention horizon and archived at
  least ``retention.DELETE_GRACE_DAYS`` ago; it repeats that check inside the turn lease,
  again just before the chat's embeddings are forgotten, and a last time in the SQL that
  deletes the session row, in the same transaction as the other rows and before any file
  (a pin, unarchive or resume in between keeps the chat: ``no_longer_expired``; the backup
  just written is removed and the recall embeddings are stored again). It leaves the backups
  unpruned until the sweep is done, so a bulk sweep never prunes the backups of its own deletes.
- **Several at once, and undo (H141).** ``agents/core/session_prune.py`` reviews a selection
  or a rule, deletes the chats through :func:`delete_leased` with one ``batch`` in the names
  of their backups, and puts a kept set back.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import json
import logging
import os
import re
import tempfile
import threading
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

logger = logging.getLogger("jarvis.session_archive")

SETTING_AUTO_DAYS = "memory.auto_archive_days"
MAX_AUTO_DAYS = 3650
CONFIRM = "DELETE"
BACKUP_SUFFIX = ".json.enc"
#: How many per-session backups are kept, newest first (``JARVIS_SESSION_BACKUP_KEEP``).
BACKUP_KEEP_DEFAULT = 10
_presence_lock = threading.Lock()
_presence_waiters: dict[str, set[tuple[asyncio.AbstractEventLoop, asyncio.Event]]] = {}
_MAX_PRESENCE_WAITERS = 256


def watch_removal(session_id: str) -> tuple[asyncio.AbstractEventLoop, asyncio.Event] | None:
    """Subscribe before probing identity so a concurrent delete cannot be missed."""
    watcher = (asyncio.get_running_loop(), asyncio.Event())
    with _presence_lock:
        if sum(map(len, _presence_waiters.values())) >= _MAX_PRESENCE_WAITERS:
            return None
        _presence_waiters.setdefault(session_id, set()).add(watcher)
    return watcher


def unwatch_removal(session_id: str, watcher: tuple[asyncio.AbstractEventLoop, asyncio.Event]) -> None:
    with _presence_lock:
        waiting = _presence_waiters.get(session_id)
        if waiting is not None:
            waiting.discard(watcher)
            if not waiting:
                del _presence_waiters[session_id]


def _publish_removal(session_id: str) -> None:
    from .chat_reconnect import forget

    forget(session_id)
    with _presence_lock:
        waiting = tuple(_presence_waiters.get(session_id, ()))
    for loop, event in waiting:
        with contextlib.suppress(RuntimeError):  # loop closed after the request was cancelled
            loop.call_soon_threadsafe(event.set)


class SessionDeleteError(RuntimeError):
    """A permanent delete refused, with a reason a route can name."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(reason)
        self.reason = reason
        #: Which file or service stands in the way and what to do about it, for the owner; "" when not known.
        self.detail = detail


def _in_the_way(exc: Exception) -> str:
    """The text of *exc* when it was written for the owner, else ``""``."""
    from .memory.providers import DeletedLater
    from .memory.sqlite_vectors import DamagedSearchFile

    return str(exc) if isinstance(exc, (DamagedSearchFile, DeletedLater)) else ""


def _now() -> datetime:
    return datetime.now(UTC)


def auto_archive_days(value: Any) -> int:
    """The setting as a whole number of days (0 = off); anything else is off."""
    if isinstance(value, bool):
        return 0
    try:
        days = int(value)
    except (TypeError, ValueError):
        return 0
    return days if 0 < days <= MAX_AUTO_DAYS else 0


def run_auto_archive(checkpoints: Any, days: int, *, active: str | Iterable[str] | None = None,
                     now: datetime | None = None) -> list[str]:
    """Archive every unarchived, unpinned session idle for more than ``days`` — never one
    in ``active`` (one id, or every session a chat is on).

    H440 review: a continued chat is archived as one conversation (``stale_sessions``
    measures the lineage, ``set_archived`` stamps every member), and never while a chat is
    on any of its members."""
    if days <= 0 or checkpoints is None:
        return []
    live = {active} if isinstance(active, str) else set(active or ())
    moment = now or _now()
    before = (moment - timedelta(days=days)).isoformat()
    done: list[str] = []
    import inspect

    members = getattr(checkpoints, "lineage_members", None)
    accepts_reason = "reason" in inspect.signature(checkpoints.set_archived).parameters
    for sid in checkpoints.stale_sessions(before):
        if sid in live or (callable(members) and live.intersection(members(sid))):
            continue
        archived = (
            checkpoints.set_archived(sid, True, at=moment.isoformat(), reason="auto_idle")
            if accepts_reason
            else checkpoints.set_archived(sid, True, at=moment.isoformat())
        )
        if archived:
            done.append(sid)
            forget_skill_loads(sid)
    if done:
        logger.info("auto-archived %d idle session(s) older than %d day(s)", len(done), days)
    return done


def forget_skill_loads(session_id: str) -> None:
    """H326: a session put away or deleted stops carrying the skills it loaded."""
    try:
        from agents.core.skills.tools import LEDGER

        LEDGER.forget(session_id)
    except Exception:
        logger.debug("skill-load ledger not cleared for a session", exc_info=True)


def default_backup_dir() -> Path:
    """Where a permanent delete's backups go: beside the pre-forget archives, outside the
    data root, so a copy of a deleted chat never sits in the folder it was deleted from
    (AUDIT-2c). ``JARVIS_FORGET_ARCHIVE_DIR`` moves both."""
    from agents.core.backup import pre_forget_dir

    return pre_forget_dir() / "sessions"


def _parse_lines(text: str) -> list[Any]:
    out: list[Any] = []
    # H141: only a newline ends a record. ``splitlines`` also cuts at U+2028, U+2029 and
    # U+0085, which the writers leave as they are inside a turn's text.
    for line in text.split("\n"):
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except ValueError:
            out.append(line)
    return out


def _rejoin(lines: list[Any]) -> list[str]:
    """The text of each record. A copy made before ``_parse_lines`` was right holds a turn with
    such a separator in pieces: they are one record again when joined they parse. Which of
    the three separators stood there was not kept."""
    texts = [line if isinstance(line, str) else json.dumps(line, ensure_ascii=False) for line in lines]
    out, at = [], 0
    while at < len(texts):
        end = at + 1
        if isinstance(lines[at], str) and texts[at].startswith("{"):
            for stop in range(at + 1, len(texts)):
                if isinstance(lines[stop], dict):
                    break
                if texts[stop].endswith("}"):
                    try:
                        json.loads("\u2028".join(texts[at:stop + 1]))
                    except ValueError:
                        continue
                    end = stop + 1
                    break
        out.append("\u2028".join(texts[at:end]))
        at = end
    return out


def file_bytes(record: dict, name: str) -> bytes | None:
    """H141 — one of :func:`_files` as the copy ``record`` holds it, None when there was none.
    For a copy :func:`collect` makes now these are the bytes of the file."""
    if name in (record.get("raw") or {}):
        return record["raw"][name].encode("utf-8")
    value = record.get(name)
    if name in (record.get("unreadable") or []):
        return base64.b64decode(value)
    if name == "snapshot":
        return None if value is None else json.dumps(value, ensure_ascii=False, indent=2).encode("utf-8")
    return ("\n".join(_rejoin(value)) + "\n").encode("utf-8") if value else None


def _reproduces(record: dict, name: str, raw: bytes) -> bool:
    try:
        return file_bytes(record, name) == raw
    except (ValueError, RecursionError):
        return False


def _files(session_id: str, archive_root: Path | None) -> dict[str, Path]:
    from agents.core.memory import earlier_turns
    from agents.core.memory.persistence import memory_dir
    from agents.core.memory.precompress import TranscriptArchive
    from agents.core.trajectory import path_for as trajectory_path_for

    base = memory_dir()
    return {
        "snapshot": base / f"{session_id}.json",
        "log": base / f"{session_id}.jsonl",
        # H640: the messages that left a full chat's window.
        "earlier": earlier_turns.path_for(base, session_id),
        "compaction_archive": TranscriptArchive(archive_root).path_for(session_id),
        # H652: the session's saved full turns (opt-in training capture), backed up and
        # deleted with the rest of it.
        "trajectory": trajectory_path_for(session_id),
    }


def collect(session_id: str, *, checkpoints: Any, todos: Any, notes: Any = None,
            archive_root: Path | None = None, outcomes_queue: Any = None,
            session_instance: str | None = None) -> dict:
    """Everything the hub keeps under one session's id, as one JSON-able record. A file
    that is not UTF-8, or a snapshot that does not parse (a torn write), is kept byte for
    byte, base64, and named in ``unreadable``. H141: the text of a file that its parsed form
    would not reproduce exactly (:func:`file_bytes`) is kept beside it, in ``raw``."""
    record: dict[str, Any] = {"session_id": session_id, "taken_at": _now().isoformat(), "unreadable": [],
                              "mtimes": {}}
    record.update(checkpoints.session_rows_for_backup(session_id) if checkpoints is not None else {})
    extras = getattr(checkpoints, "session_extras_for_backup", None)
    record["extras"] = extras(session_id) if callable(extras) else {}
    if outcomes_queue is not None and session_instance is not None:
        record["chat_approval_outcomes"] = outcomes_queue.chat_outcomes_for_backup(
            session_id, session_instance=session_instance)
    for name, path in _files(session_id, archive_root).items():
        if not path.is_file():
            record[name] = None if name == "snapshot" else []
            continue
        raw = path.read_bytes()
        record["mtimes"][name] = path.stat().st_mtime_ns       # H141: an undo is not a new chat
        try:
            text = raw.decode("utf-8")
            record[name] = json.loads(text) if name == "snapshot" else _parse_lines(text)
            if not _reproduces(record, name, raw):
                record.setdefault("raw", {})[name] = text
        except ValueError:
            record[name] = base64.b64encode(raw).decode("ascii")
            record["unreadable"].append(name)
    record["todo"] = todos.read(session_id) if todos is not None else None
    record["note"] = notes.get(session_id) if notes is not None else None
    return record


#: In a backup but not part of what the chat holds: when and from where it was read, the
#: chats after it (gone first in a bulk delete), and what is derived from its turns.
_NOT_CONTENT = {"taken_at", "mtimes", "continued_by", "recall", "editor", "copy"}


def record_digest(record: dict, *, ignore_undo: bool = False) -> str:
    """H141 — a digest of everything the hub keeps under one session's id, the same for
    :func:`collect`'s record and for that record read back from its backup.
    ``ignore_undo`` leaves out the two marks an undo writes, to compare a chat with a copy."""
    content = {key: value for key, value in record.items() if key not in _NOT_CONTENT}
    if not content.get("earlier"):
        content.pop("earlier", None)                       # H640: a copy made before it was kept has no such part
    session = dict(content.get("session") or {})
    session.pop("title_key", None)                         # an index on the title in the metadata
    if ignore_undo:
        try:
            meta = json.loads(session.get("metadata") or "{}")
        except ValueError:
            meta = None
        if isinstance(meta, dict):
            session["metadata"] = {k: v for k, v in meta.items() if k not in ("kept_at", "restored_copies")}
    content["session"] = session
    clock = content.get("clock") or {}
    if not clock.get("revision") and not clock.get("compaction_sha256"):
        content["clock"] = None                            # made when first asked for, says nothing yet
    content["checkpoints"] = [{k: v for k, v in row.items() if k != "id"} for row in content.get("checkpoints") or []]
    return hashlib.sha256(json.dumps(content, sort_keys=True, default=str).encode()).hexdigest()


def _pack_embeddings(rows: list[dict] | None) -> list[dict] | None:
    """The chat's recall entries for its backup, each vector as base64 of 32-bit floats."""
    from array import array

    return None if rows is None else [
        {"id": row["id"], "metadata": row["metadata"],
         "vector": base64.b64encode(array("f", row["vector"]).tobytes()).decode("ascii")} for row in rows]


def unpack_embeddings(rows: list[dict] | None) -> list[dict]:
    """:func:`_pack_embeddings`, read back."""
    from array import array

    return [{**row, "vector": array("f", base64.b64decode(row["vector"])).tolist()} for row in rows or []]


def _is_session(session_id: str, record: dict) -> bool:
    """Whether the id names a conversation, never another store in the data root
    (``notes.json``, ``kill_switch.json`` and ``autonomy_journal.jsonl`` live beside the
    transcripts): a session stem, and a snapshot that is this session's — or one that
    cannot be read, beside the session's row or log."""
    from agents.core.session_files import is_session_snapshot_payload, is_session_stem

    if not is_session_stem(session_id):
        return False
    snapshot = record.get("snapshot")
    if snapshot is not None and "snapshot" not in record["unreadable"]:
        return is_session_snapshot_payload(snapshot) and snapshot.get("session_id") == session_id
    return record.get("session") is not None or bool(record.get("log"))


def _write_backup(record: dict, target: Path) -> Path:
    """Encrypt, write, fsync (file and folder) and read back; raise when any step fails.

    Always encrypted, as the pre-forget archive is: the backup cipher's key lives under
    ``$JARVIS_KEY_DIR``, never beside the backup."""
    from agents.core.backup import _backup_cipher

    target.parent.mkdir(parents=True, exist_ok=True)
    payload = _backup_cipher(None).encrypt_bytes(
        json.dumps(record, ensure_ascii=False, default=str).encode("utf-8"))
    fd, tmp = tempfile.mkstemp(prefix=".session-", suffix=".tmp", dir=str(target.parent))   # created 0600
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        from agents.core.persistence.private_file import harden_private_file

        harden_private_file(tmp)
        os.replace(tmp, target)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    try:
        dir_fd = os.open(str(target.parent), os.O_RDONLY)
    except OSError:
        dir_fd = None                      # a platform without directory fds (Windows)
    if dir_fd is not None:
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    if target.read_bytes() != payload:
        raise OSError("the backup did not read back")
    return target


def read_backup(path: str | Path) -> dict:
    """A permanent delete's backup, decrypted: the way back to what was deleted."""
    from agents.core.backup import _backup_cipher

    return json.loads(_backup_cipher(None).decrypt_bytes(Path(path).read_bytes()))


#: H141: ``.b-<run>`` in front of the conversation key names the bulk delete a copy is from.
_SET_RE = re.compile(r"(?:\.b-([0-9a-f]{16}))?\.c-([0-9a-f]{16})" + re.escape(BACKUP_SUFFIX) + "$")


#: ``<session>-<stamp>.c-<key>.json.enc`` → the session id (the stamp has no dash).
_COPY_RE = re.compile(r"(.+)-(\d{8}T\d{12}Z)(?:\.b-[0-9a-f]{16})?\.c-[0-9a-f]{16}" + re.escape(BACKUP_SUFFIX) + "$")


def conversation_key(record: dict) -> str:
    """H440 third review — what the backups of one conversation have in common: a digest
    of its lineage root (the root's id and the instance that id named when the
    conversation was made, so a later chat that reuses the id is another conversation).
    A chat nobody continued is a conversation of one. Never a secret: it only groups
    files that already carry their session ids."""
    continuation = record.get("continuation") or {}
    session = record.get("session") or {}
    root = continuation.get("root_id") or record.get("session_id") or ""
    instance = continuation.get("root_instance_id") if continuation else session.get("instance_id")
    return hashlib.sha256(f"{root}\x00{instance or ''}".encode()).hexdigest()[:16]


def backup_name(session_id: str, stamp: str, key: str, batch: str | None = None) -> str:
    """``<session>-<stamp>.c-<conversation key>.json.enc``; H141: ``.b-<batch>`` before the
    key for a chat deleted together with others."""
    return f"{session_id}-{stamp}{f'.b-{batch}' if batch else ''}.c-{key}{BACKUP_SUFFIX}"


def set_id(name: str) -> str:
    """H141 — the set a backup file belongs to, as ``b-<batch>`` or ``c-<conversation
    key>``; ``""`` for a name written before sets existed."""
    match = _SET_RE.search(name)
    if match is None:
        return ""
    return f"b-{match.group(1)}" if match.group(1) else f"c-{match.group(2)}"


def backup_sets(root: Path) -> list[list[Path]]:
    """The session backups under ``root`` as sets, newest set first: the backups of one
    conversation (the same ``.c-<key>`` in their names) are one set, whenever and however
    its sessions were deleted; a backup written before sets existed is a set of its own.
    H141: the backups of one bulk delete (the same ``.b-<batch>``) are one set too, so an
    undo of a long selection is whole or gone, never half of it.
    A set is as new as its newest file."""
    sets: dict[str, list[tuple[int, str, Path]]] = {}
    for path in root.glob(f"*{BACKUP_SUFFIX}"):
        try:
            modified = path.stat().st_mtime_ns
        except OSError:
            continue
        sets.setdefault(set_id(path.name) or f"/{path.name}", []).append((modified, path.name, path))
    ordered = sorted(sets.values(), key=max, reverse=True)
    return [[path for _modified, _name, path in sorted(files, reverse=True)] for files in ordered]


def prune_backups(root: Path, keep: int | None = None) -> list[str]:
    """Keep only the newest ``keep`` sets of session backups (``JARVIS_SESSION_BACKUP_KEEP``,
    else :data:`BACKUP_KEEP_DEFAULT`, never fewer than the one just written); what was removed.
    A copy of a deleted chat is a safety net, not an archive kept forever.

    H440 third review: ``keep`` counts conversations, not files (:func:`backup_sets`). A
    conversation's backups stay together or go together — pruning by file cut a long
    conversation deleted a moment ago down to a few parts without its beginning."""
    from agents.core.env_config import env_int

    if keep is None:
        keep = env_int("JARVIS_SESSION_BACKUP_KEEP", BACKUP_KEEP_DEFAULT, minimum=1)
    removed: list[str] = []
    sets = backup_sets(root)
    stale_files = [stale for stale_set in sets[max(1, keep):] for stale in stale_set]
    # H440 fourth review: a delete that fails after its backup was written is retried by
    # every sweep, and each retry writes the session again under the same key. A kept set
    # holds one copy of each session, the newest (a set lists its files newest first).
    for kept_set in sets[:max(1, keep)]:
        seen: set[str] = set()
        for path in kept_set:
            match = _COPY_RE.match(path.name)
            if match is None:
                continue
            if match.group(1) in seen:
                stale_files.append(path)
            seen.add(match.group(1))
    for stale in stale_files:
        try:
            stale.unlink()
            removed.append(stale.name)
        except OSError:
            logger.warning("could not prune the stale session backup %s", stale.name)
    return removed


def _delete_traces(session_id: str, checkpoints: Any, files: dict[str, Path],
                   expired: tuple[str, str] | None = None,
                   unchanged: Callable[[dict], bool] | None = None) -> dict:
    """The rows (only while ``unchanged``, retention's also only while still expired, else
    nothing at all), then the files."""
    if checkpoints is None:
        rows: Any = {}
    else:
        differs: list[bool] = []

        def same(now: dict) -> bool:
            if not unchanged(now):
                differs.append(True)
            return not differs

        rows = checkpoints.delete_session_rows(session_id, expired=expired, unchanged=same if unchanged else None)
        if rows is None:
            raise SessionDeleteError("changed" if differs else "no_longer_expired")
    try:
        removed: dict[str, Any] = {"rows": rows}
        for name, path in files.items():
            try:
                path.unlink()
                removed[name] = True
            except FileNotFoundError:
                removed[name] = False
        # H574: the transcript's turns leave the session-search index in the same delete.
        snapshot = files.get("snapshot")
        if snapshot is not None:
            from agents.core.memory import session_index

            removed["search_index"] = bool(session_index.forget_sessions(snapshot.parent, [session_id]))
        return removed
    finally:
        if isinstance(rows, dict) and rows.get("sessions") == 1:
            _publish_removal(session_id)


def _memory_locks(memory: Any) -> list[asyncio.Lock]:
    """The memory manager's lock, then its conversation's — the order a turn takes them.
    While both are held no turn writes the transcript, so the backup and the delete see
    the same one."""
    locks: list[asyncio.Lock] = []
    for owner in (memory, getattr(memory, "conversation", None)):
        lock = getattr(owner, "_lock", None)
        if isinstance(lock, asyncio.Lock) and all(lock is not held for held in locks):
            locks.append(lock)
    return locks


def _unused(backup: Path, session_id: str, checkpoints: Any, record: dict, exc: Exception) -> bool:
    """H141 — a delete that stopped before any row went leaves no copy: it would be listed as
    a delete that can be undone, and push a real one out of the kept few. Whether it was so."""
    row = record.get("session")
    if not isinstance(exc, SessionDeleteError):          # raised only while everything is still there
        now = checkpoints.session_rows_for_backup(session_id)["session"] if row else None
        if now is None or now.get("instance_id") != row.get("instance_id"):
            return False
    try:
        backup.unlink(missing_ok=True)
    except OSError:                                      # the refusal is what the caller must hear
        logger.warning("the copy of a chat that was kept could not be removed: %s", backup.name)
    return True


async def _recall_back(memory: Any, session_id: str, rows: list[dict] | None, elsewhere: Any = None) -> None:
    """H141 — the chat stays after its recall entries went: store the missing ones again, *elsewhere*
    those that another embedding model or a store not in use holds."""
    try:
        if elsewhere is not None:
            await memory.keep_session_rows(elsewhere)
    except Exception:  # noqa: BLE001 - as below
        logger.warning("recall entries of a chat that was kept could not be stored again", exc_info=True)
    put, listed = getattr(memory, "restore_session_embeddings", None), getattr(memory, "session_embeddings", None)
    if not rows or not callable(put) or not callable(listed):
        return
    try:
        here = {row["id"] for row in await listed(session_id) or []}
        await put(session_id, [row for row in rows if row["id"] not in here])
    except Exception:  # noqa: BLE001 - the chat and its transcript are untouched; only recall is short
        logger.warning("recall entries of a chat that was kept could not be stored again", exc_info=True)


async def delete_session(session_id: str, *, checkpoints: Any, memory: Any = None, todos: Any = None,
                         notes: Any = None, active: str | None = None, backup_root: Path | None = None,
                         archive_root: Path | None = None, prune: bool = True,
                         expired: tuple[str, str] | None = None, outcomes_queue: Any = None,
                         batch: str | None = None, matches: Callable[[dict], bool] | None = None) -> dict:
    """Back the session up, then delete it. Raises :class:`SessionDeleteError`
    (``active_session``, ``not_found``, ``has_continuations``, ``backup_failed``,
    ``changed``, ``recall_unavailable``) before anything is deleted; the copy it had written is
    then removed again. ``prune=False`` leaves the older backups for the caller to prune once
    (the lifecycle sweep's bulk delete).

    H141: what is deleted is what the backup holds. Whatever is kept under the id is read
    again after the backup was written, and the rows, the note and the checklist a last time
    inside the transaction that deletes the rows; a pin, a new title or a note that landed
    since keeps the chat (``changed``).

    ``expired`` (``(before, archived_before)``, retention's delete): the session must
    still be expired just before its embeddings are forgotten and in the row delete's own
    transaction, else ``no_longer_expired`` with nothing deleted.

    ``matches`` (H141, a delete the owner confirmed from a review): asked about the very
    record the backup is written from; when it says no, ``changed`` with nothing deleted.

    The caller holds the session's turn lease (the route does). The memory locks are held
    here from the first read to the last delete, so a turn written meanwhile is in the
    backup, or lands after the delete in a conversation of its own. The file, SQLite and
    fsync work runs on worker threads, never on the event loop."""
    from agents.core.secrets import SecretStoreError

    if session_id == active:
        raise SessionDeleteError("active_session")
    root = Path(backup_root) if backup_root is not None else default_backup_dir()
    async with contextlib.AsyncExitStack() as held:
        for lock in _memory_locks(memory):
            await held.enter_async_context(lock)
        settled = getattr(getattr(memory, "conversation", memory), "settled", None)
        if callable(settled) and not await settled(session_id):      # H426: what is deleted is what was saved
            raise SessionDeleteError("session_busy")
        def read() -> dict:
            return collect(session_id, checkpoints=checkpoints, todos=todos, notes=notes, archive_root=archive_root,
                           outcomes_queue=outcomes_queue, session_instance=instance)

        def unchanged(now: dict) -> bool:               # called inside the row delete's transaction
            return not now["continued_by"] and record_digest({
                **record, **now, "note": notes.get(session_id) if notes is not None else None,
                "todo": todos.read(session_id) if todos is not None else None}) == digest

        try:
            snapshot = (await asyncio.to_thread(checkpoints.clock_snapshot, session_id)
                        if outcomes_queue is not None else None)
            instance = snapshot.instance_id if snapshot is not None else None
            record = await asyncio.to_thread(read)
        except Exception as exc:
            logger.warning("session delete refused: the session could not be read (%s)", type(exc).__name__)
            raise SessionDeleteError("backup_failed") from exc
        if not _is_session(session_id, record):
            raise SessionDeleteError("not_found")
        if matches is not None and not matches(record):
            raise SessionDeleteError("changed")
        digest = record_digest(record)
        embedded = getattr(memory, "session_embeddings", None)
        recall = await embedded(session_id) if callable(embedded) else None
        record["recall"] = _pack_embeddings(recall)
        if session_id.startswith("acp_"):
            from agents.core.acp import sessions as acp_sessions

            record["editor"] = await asyncio.to_thread(acp_sessions.known, session_id)
        if record.get("continued_by"):
            # A continued chat walks its ancestry back to this one; delete it first.
            raise SessionDeleteError("has_continuations")
        stamp = _now().strftime("%Y%m%dT%H%M%S%fZ")
        try:
            backup = await asyncio.to_thread(
                _write_backup, record, root / backup_name(session_id, stamp, conversation_key(record), batch))
        except (OSError, ValueError, TypeError, SecretStoreError) as exc:
            logger.warning("session delete refused: the backup did not land (%s)", type(exc).__name__)
            raise SessionDeleteError("backup_failed") from exc
        forgetting, elsewhere = False, None
        try:
            if expired is not None and not await asyncio.to_thread(
                    checkpoints.is_expired, session_id, expired[0], archived_before=expired[1]):
                raise SessionDeleteError("no_longer_expired")
            # Turns wait for the locks held here; a pin, a title, a note or a schedule does not.
            if await asyncio.to_thread(lambda: record_digest(read())) != digest:
                raise SessionDeleteError("changed")
            forget = getattr(memory, "forget_session_embeddings", None)
            beyond = getattr(memory, "session_rows_elsewhere", None)
            forgetting = True
            try:
                elsewhere = await beyond(session_id) if callable(beyond) else None
                embeddings = await forget(session_id) if callable(forget) else 0
            except Exception as exc:
                logger.warning("session delete refused: its turn embeddings could not be removed (%s)",
                               type(exc).__name__)
                raise SessionDeleteError("recall_unavailable", _in_the_way(exc)) from exc
            removed = await asyncio.to_thread(_delete_traces, session_id, checkpoints,
                                              _files(session_id, archive_root), expired, unchanged)
        except Exception as exc:       # not a cancellation: the thread may still be deleting then
            kept = await asyncio.to_thread(_unused, backup, session_id, checkpoints, record, exc)
            if kept and forgetting:
                await _recall_back(memory, session_id, recall, elsewhere)
            raise
        outcome_cleanup_error = None
        if outcomes_queue is not None and instance is not None:
            try:
                removed["chat_approval_outcomes"] = await asyncio.to_thread(
                    outcomes_queue.purge_chat_outcomes, session_id, session_instance=instance)
            except Exception as exc:
                # Identity was removed first: a recreated session cannot see these rows.
                # delete_leased retries orphan cleanup only while no identity exists.
                outcome_cleanup_error = exc
        removed["embeddings"] = embeddings
        conversation = getattr(memory, "conversation", memory)
        for live in (getattr(conversation, "sessions", None), getattr(conversation, "instances", None),
                     getattr(conversation, "foreign_origins", None), getattr(conversation, "evicted", None),
                     getattr(conversation, "_leaving", None), getattr(conversation, "_rewound_at", None)):
            if isinstance(live, dict):
                live.pop(session_id, None)
        getattr(conversation, "_unsaved", set()).discard(session_id)
        from agents.core import prompt_prefix, side_fork

        prompt_prefix.forget(session_id)
        side_fork.forget(session_id)
        removed["todo"] = bool(todos.forget(session_id)) if todos is not None else False
        removed["note"] = bool(notes.clear(session_id)) if notes is not None else False
    if outcome_cleanup_error is not None:
        raise SessionDeleteError("approval_outcomes_unavailable") from outcome_cleanup_error
    forget_skill_loads(session_id)
    from agents.core import reply_attachments

    await reply_attachments.forget(reply_attachments.session_source(session_id), below=True)     # H580, H522
    if session_id.startswith("acp_"):
        # H542 review: a deleted editor conversation leaves the editors' list too.
        from agents.core.acp import sessions as acp_sessions

        try:
            await asyncio.to_thread(acp_sessions.forget, session_id)
        except Exception:  # noqa: BLE001 - the delete itself is done; a stale row only lists
            logger.warning("editor index row of %s could not be removed", session_id)
    pruned = await asyncio.to_thread(prune_backups, root) if prune else []
    logger.info("session %s deleted; backup at %s", session_id, backup)
    return {"ok": True, "session": session_id, "backup": str(backup), "removed": removed, "pruned": pruned}


def live_session_ids(orch: Any) -> set[str]:
    """Every session a chat is on right now (the orchestrator's own accessor), else the
    session in use."""
    accessor = getattr(orch, "live_session_ids", None)
    if callable(accessor):
        return set(accessor())
    current = getattr(orch, "session_id", None)
    return {current} if current else set()


async def delete_leased(orch: Any, session_id: str, *, live: Iterable[str] | None = None,
                        still_eligible: Callable[[], bool] | None = None, prune: bool = True,
                        expired: tuple[str, str] | None = None, batch: str | None = None,
                        matches: Callable[[dict], bool] | None = None) -> dict:
    """The permanent delete with what the orchestrator adds around it: refuse a live session
    (``live``, by default the session in use), hold the session's turn lease
    (``session_busy`` when a turn keeps it past the wait), repeat ``still_eligible`` inside
    it (``no_longer_expired``), delete with the chat's checklist and note (``expired``,
    ``matches``: see :func:`delete_session`), and forget the channel binding. Shared by ``DELETE
    /sessions/{id}`` and the lifecycle sweep."""
    from agents.core import todo_tool

    active = getattr(orch, "session_id", None)
    refused = set(live) if live is not None else {active}
    if session_id in refused:
        raise SessionDeleteError("active_session")
    async with orch.turn_lease(session_id) as acquired:
        if not acquired:
            raise SessionDeleteError("session_busy")
        from agents.core.after_turn import settled

        if not await settled(orch, session_id):      # H426: a late write would bring it back
            raise SessionDeleteError("session_busy")
        if still_eligible is not None and not await asyncio.to_thread(still_eligible):
            raise SessionDeleteError("no_longer_expired")
        queue = getattr(orch, "autonomy_queue", None)
        try:
            result = await delete_session(
                session_id, checkpoints=orch.checkpoints, memory=getattr(orch, "memory", None), todos=todo_tool.TODOS,
                notes=getattr(orch, "notes", None), active=active, prune=prune, expired=expired,
                outcomes_queue=queue, batch=batch, matches=matches)
        except SessionDeleteError as exc:
            if (exc.reason == "approval_outcomes_unavailable"
                    and await asyncio.to_thread(orch.checkpoints.clock_snapshot, session_id) is None):
                forget = getattr(orch, "forget_channel_session", None)
                if callable(forget):
                    forget(session_id)
            if (exc.reason != "not_found" or queue is None
                    or await asyncio.to_thread(orch.checkpoints.clock_snapshot, session_id) is not None):
                raise
            # Same turn lease plus absent identity prevents racing a recreated chat.
            try:
                count = await asyncio.to_thread(queue.purge_chat_outcomes, session_id)
            except Exception as cleanup_exc:
                raise SessionDeleteError("approval_outcomes_unavailable") from cleanup_exc
            if not count:
                raise
            result = {"ok": True, "session": session_id, "backup": None,
                      "removed": {"chat_approval_outcomes": count}, "pruned": []}
        # H487: a tool card this chat asked for stops naming the deleted conversation.
        purge_cards = getattr(getattr(orch, "action_approvals", None), "purge_chat_outcomes", None)
        if callable(purge_cards):
            try:
                await asyncio.to_thread(purge_cards, session_id)
            except Exception as exc:
                raise SessionDeleteError("approval_outcomes_unavailable") from exc
        forget = getattr(orch, "forget_channel_session", None)
        if callable(forget):
            forget(session_id)
    return result


async def delete_lineage(orch: Any, session_id: str) -> dict:
    """H440 review — the permanent delete of a whole conversation: ``session_id`` and every
    session of its lineage (every branch), newest first (a chat is deleted before the one
    it continues), each through :func:`delete_leased` — its own turn lease, its own backup
    first.

    Nothing is deleted when a chat is on any member (``active_session``), and a member a
    chat opens while the run is under way is not deleted either: the live sessions are
    read again before each member. A member that cannot be deleted stops the run; the
    error carries ``deleted``, ``backups`` and ``pruned`` for what was done.

    Older backups are pruned once, after the run, keeping the usual few conversations *on
    top of* this one — so every backup the answer lists is on disk however long the
    conversation was. Third review: the run's backups are one set (:func:`backup_sets`),
    which later prunes — the next single delete, the lifecycle sweep — keep whole or
    remove whole, never in part. The answer is the root's own delete result plus
    ``deleted`` (ids, in order), ``backups`` and the real ``pruned``."""
    from agents.core.env_config import env_int

    members = getattr(orch.checkpoints, "lineage_members", None)
    ids = (await asyncio.to_thread(members, session_id) if callable(members) else []) or [session_id]

    def live() -> set:
        return live_session_ids(orch) | {getattr(orch, "session_id", None)}

    if set(ids) & live():
        raise SessionDeleteError("active_session")
    deleted: list[str] = []
    backups: list[Any] = []
    result: dict = {}
    failure: SessionDeleteError | None = None
    for sid in reversed(ids):
        try:
            result = await delete_leased(orch, sid, live=live(), prune=False)
        except SessionDeleteError as exc:
            failure = exc
            break
        deleted.append(sid)
        backups.append(result.get("backup"))
    pruned: list[str] = []
    if deleted:
        keep = env_int("JARVIS_SESSION_BACKUP_KEEP", BACKUP_KEEP_DEFAULT, minimum=1)
        pruned = await asyncio.to_thread(prune_backups, default_backup_dir(), keep + 1)
    if failure is not None:
        failure.deleted, failure.backups, failure.pruned = deleted, backups, pruned
        raise failure
    return {**result, "session": session_id, "deleted": deleted, "backups": backups, "pruned": pruned}


async def delete_expired(orch: Any, session_id: str, before: str, *, archived_before: str | None = None) -> dict:
    """H262 — retention's delete of one archived, unpinned session idle since before
    ``before`` and archived at or before ``archived_before`` (default: the grace before
    now): never a session a chat is on, re-checked inside the turn lease and in the row
    delete itself, backups left for the sweep to prune once."""
    checkpoints = orch.checkpoints
    cutoff = archived_before
    if cutoff is None:
        from agents.core.retention import DELETE_GRACE_DAYS

        cutoff = (_now() - timedelta(days=DELETE_GRACE_DAYS)).isoformat()
    return await delete_leased(
        orch, session_id, live=live_session_ids(orch), prune=False, expired=(before, cutoff),
        still_eligible=lambda: checkpoints.is_expired(session_id, before, archived_before=cutoff))


__all__ = [
    "BACKUP_KEEP_DEFAULT", "BACKUP_SUFFIX", "CONFIRM", "MAX_AUTO_DAYS", "SETTING_AUTO_DAYS",
    "SessionDeleteError", "auto_archive_days", "backup_name", "backup_sets", "collect", "conversation_key",
    "default_backup_dir", "delete_expired", "file_bytes", "set_id", "unpack_embeddings", "delete_leased",
    "delete_lineage",
    "delete_session", "live_session_ids", "prune_backups", "read_backup", "record_digest", "run_auto_archive",
]
