"""Copy a stored conversation into a session that was just created for it.

``/undo``, ``/retry``, ``/branch`` and ``/compress`` never edit the conversation they start
from: they write the turns they keep into a new session and switch to that one. This is the
one place those turns are copied, so every door (the HUD, the CLI, a channel) carries the
same things across: the stored provenance of each reply, the source's standing for memory
and approvals (H443), its project, and its name with the next free number.

A branch copies the whole conversation up to one message (H195), so its rows are not said
again: :func:`write_rows` stores them as they are, with their times, agents, tools, images
and usage, the messages the source no longer loads included. Undoing and compressing go on
in the copy and take what the chat loads (:func:`copy_turns`).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import sqlite3
import time

logger = logging.getLogger("jarvis.session_copy")

#: Reply measurements the store keeps on assistant rows only.
_REPLY_FIELDS = ("model_calls", "tool_activity")


#: A copy another process may still be writing is not taken for one that was given up.
_ABANDONED_SECONDS = 600


def _window(rows: list[dict], max_turns: int) -> int:
    """Where the messages a chat loads begin: the newest *max_turns*, fewer when those are
    larger than one snapshot may be. A message that ends the earlier ones and also begins the
    window is read as one that a crash left in both files, so such a pair is not parted."""
    from .memory.earlier_turns import _shared
    from .session_continuation import MAX_PAGED_BYTES

    start, room = len(rows), MAX_PAGED_BYTES // 2        # the snapshot is indented
    while start and len(rows) - start < max(1, max_turns):
        room -= len(json.dumps(rows[start - 1], ensure_ascii=False).encode("utf-8", "replace"))
        if room < 0 and start < len(rows):
            break
        start -= 1
    while _shared(rows[:start], rows[start:]):
        start -= 1
    return start


def masked(rows: list[dict]) -> list[dict]:
    """*rows* as a copy may hold them (H495). A conversation from before credentials were masked
    can still have one in its record of earlier messages, and a copy must not write it again."""
    from .security.log_redaction import scrub_record

    return scrub_record(rows)


def write_rows(sid: str, instance: str, rows: list[dict], *, max_turns: int, complete: bool = True,
               foreign: dict | None = None) -> int:
    """Write *rows*, as they are, as the whole history of the new conversation *sid*; returns
    how many of them it loads. Blocking. Raises ``OSError`` or ``ContinuationRefused``."""
    from .memory import earlier_turns, persistence
    from .persistence.json_store import atomic_write_json
    from .session_continuation import seed_json

    start = _window(rows, max_turns)
    window = rows[start:]
    seed_json(window, paged=True)       # what a load would refuse is refused before it is written
    earlier_turns.begin(sid, instance, rows[:start], complete=complete)
    with persistence.session_snapshot_lock(sid):
        atomic_write_json(persistence.memory_dir() / f"{sid}.json", {
            "session_id": sid, "turns": window, "instance_id": instance, "revision": len(rows),
            **({"foreign_history": foreign} if foreign else {})})
    return len(window)


def begin_copy(sid: str) -> None:
    """Mark the files about to be written for *sid* as a copy that is not finished."""
    from .memory import persistence

    root = persistence.memory_dir()
    root.mkdir(parents=True, exist_ok=True)
    (root / f"{sid}{persistence.COPYING}").touch()


def end_copy(checkpoints, sid: str, *, keep_until: float | None = None) -> bool:
    """The copy *sid* is a conversation when its row was committed; without one its files are
    removed, unless it was begun after *keep_until*. Whether it is one. Blocking."""
    from .memory import earlier_turns, persistence

    root = persistence.memory_dir()
    with checkpoints._lock:
        made = checkpoints._conn.execute("SELECT 1 FROM sessions WHERE id=?", (sid,)).fetchone() is not None
        if not made and keep_until is not None and (
                root / f"{sid}{persistence.COPYING}").stat().st_mtime > keep_until:
            return False
        if not made:
            with checkpoints._conn as db:
                db.execute("DELETE FROM session_own_messages WHERE session_id=?", (sid,))
            (root / f"{sid}.json").unlink(missing_ok=True)
            earlier_turns.path_for(root, sid).unlink(missing_ok=True)
        (root / f"{sid}{persistence.COPYING}").unlink(missing_ok=True)
    return made


def sweep_copies(checkpoints) -> None:
    """Finish or remove what a hub that stopped in the middle of a copy left. Blocking."""
    from .memory import persistence
    from .validation import is_valid_session_id

    if getattr(checkpoints, "_conn", None) is None:
        return
    for mark in persistence.memory_dir().glob(f"*{persistence.COPYING}"):
        sid = mark.name.removesuffix(persistence.COPYING)
        try:
            if is_valid_session_id(sid):
                end_copy(checkpoints, sid, keep_until=time.time() - _ABANDONED_SECONDS)
        except (OSError, sqlite3.Error):
            logger.warning("an unfinished conversation copy could not be cleared", exc_info=True)


def age(sid: str, *beside: str | None) -> None:
    """Date the copy's file just before the conversations *beside* it. A hub that starts goes
    on in the newest one, and making a copy does not select it."""
    from .memory import persistence

    root, times = persistence.memory_dir(), []
    for other in beside:
        try:
            times.append((root / f"{other}.json").stat().st_mtime_ns)
        except OSError:
            continue            # nothing saved under that id
    if times:
        os.utime(root / f"{sid}.json", ns=(min(times) - 1_000_000,) * 2)


def reply_digest(reply: dict) -> str:
    """Marks the reply a copy was made with, which is not a new one (``session_read_state``)."""
    return hashlib.sha256(json.dumps(
        [reply.get("agent_id"), reply["timestamp"], reply["content"]]).encode()).hexdigest()


async def carry_standing(orch, source: str, target: str, rows: list[dict]) -> bool:
    """What must be known of *target* before its text can be read: whether its source holds
    words from elsewhere (H443), and which messages are the owner's. Whether it is unclean."""
    from . import own_messages

    inherit = getattr(orch, "inherit_conversation_standing", None)
    unclean = await inherit(source, target) if callable(inherit) else False
    checkpoints = getattr(orch, "checkpoints", None)

    def carry() -> None:
        own_messages.carry_others(checkpoints, source, target)
        own_messages.carry(checkpoints, source, target,
                           [row["content"] for row in rows if row.get("role") == "user"][-own_messages.KEEP:])

    if rows:
        await asyncio.to_thread(carry)
    return unclean


async def copy_exactly(orch, source: str, target: str, rows: list[dict], *, complete: bool) -> bool:
    """Write *rows*, everything *source* holds up to a message, into the empty session
    *target* the owner is about to go on in. False when this hub keeps no conversation
    files: nothing was written."""
    from .memory import persistence
    from .session_access import record
    from .session_continuation import current_instance

    conversation, checkpoints = orch.memory.conversation, getattr(orch, "checkpoints", None)
    instance = current_instance(checkpoints, target)
    if not getattr(conversation, "persist", False) or instance is None or not rows:
        return False
    rows = await asyncio.to_thread(masked, rows)
    await carry_standing(orch, source, target, rows)
    await asyncio.to_thread(record, checkpoints, target, None, messages=len(rows))
    async with orch.memory._lock, conversation._lock:
        loaded = await asyncio.to_thread(write_rows, target, instance, rows, max_turns=conversation.max_turns,
                                         complete=complete)
        conversation.sessions.pop(target, None)
        conversation.instances[target] = instance
        conversation.evicted[target] = loaded           # read back from disk by the reload below
    await conversation.reload_evicted(target)
    checkpoints.update_session(target, turn_count=loaded)
    await asyncio.to_thread(persistence.reindex_session, target)
    await _carry_interrupted(orch, source, rows, target)
    return True


async def _carry_interrupted(orch, source: str, rows: list[dict], target: str) -> None:
    """H678: a question that was never answered in full is one in the copy too, with the words
    of its reply, and what each turn did (H194). The copy is whole without them, so a failure here never undoes it."""
    from .memory.interrupted import carry
    from .turn_events import carry as carry_events

    try:
        await asyncio.to_thread(carry, orch.checkpoints, source, rows, target, await orch.memory.get_history(target))
        await asyncio.to_thread(carry_events, orch.checkpoints, source, rows, target)       # H194
    except Exception:
        logger.warning("the interrupted replies of %s could not be copied to %s", source, target, exc_info=True)


async def copy_turns(orch, source: str, target: str, turns: list[dict]) -> None:
    """Write *turns* (rows of *source*) into the empty session *target*. With no turns the
    standing still goes along: the copy keeps the source's project and name."""
    from . import own_messages
    from .memory.manager import untrusted_embeddings

    # H443: the copy stands as its source does, before any copied turn is stored.
    inherit = getattr(orch, "inherit_conversation_standing", None)
    unclean = await inherit(source, target) if callable(inherit) else False
    # The copy itself is never on the clean list, so its replies are judged by the source.
    clean = getattr(orch, "conversation_clean", None)
    with untrusted_embeddings(unclean, source_clean=clean(source) if callable(clean) else None):
        for turn in turns:
            extra = {}
            if not unclean and turn.get("role") == "assistant":
                extra = {name: turn[name] for name in _REPLY_FIELDS if name in turn}
                if "model_calls" in turn and "reply_usage" in turn:
                    extra["reply_usage"] = turn["reply_usage"]
            # H437: who may read the copy, and which reply is whose.
            extra.update({name: turn[name] for name in ("contributors", "exchange") if name in turn})
            await orch.memory.add_turn(target, turn["role"], turn["content"],
                                       agent_id=turn.get("agent_id"), tools=turn.get("tools"),
                                       media=turn.get("media"), **extra)   # H586: image provenance
    if turns:
        own_messages.carry_others(getattr(orch, "checkpoints", None), source, target)
    own_messages.carry(getattr(orch, "checkpoints", None), source, target,
                       [turn["content"] for turn in turns if turn.get("role") == "user"][-own_messages.KEEP:])
    if turns:
        await _carry_interrupted(orch, source, turns, target)
        from .after_turn import settled

        await settled(orch, target)     # H426: its files are read and dated next


def _automatic(meta: dict) -> str | None:
    """The source of a name the hub made from what was said first, else None. The numbered
    name of a copy remembers it as ``title_root``, so a copy of a copy still knows."""
    from .session_titles import FIRST_WORDS, LINEAGE, MODEL

    source = meta.get("title_source")
    root = meta.get("title_root") if source == LINEAGE else source
    return root if root in (FIRST_WORDS, MODEL) else None


def drop_automatic_name(checkpoints, sid: str) -> None:
    """*sid* was emptied in place: a name made from words that are gone goes with them, and
    the next first message names it. One the owner gave stays."""
    from .session_titles import OPEN_TITLE

    conn = getattr(checkpoints, "_conn", None)
    if conn is None:
        return
    try:
        with checkpoints._lock, conn:
            row = conn.execute("SELECT metadata FROM sessions WHERE id=?", (sid,)).fetchone()
            meta = json.loads((row[0] if row else None) or "{}")
            if isinstance(meta, dict) and meta.get("title") and _automatic(meta):
                for key in ("title", "title_source", "title_root", OPEN_TITLE):
                    meta.pop(key, None)
                checkpoints._write_title_locked(sid, meta)
    except (sqlite3.Error, ValueError, TypeError):
        logger.warning("an emptied conversation keeps its automatic name", exc_info=True)


def carry_identity(checkpoints, source: str, target: str, *, branch_from: dict | None = None,
                   emptied: bool = False) -> None:
    """Give *target* its source's project and, when the source has a name, that name with
    the next free ``#N``. A name the hub made from the first words is not given to a copy
    that kept no message (*emptied*): its next first message names it. Best effort: an
    unnamed copy is still a whole conversation."""
    conn = getattr(checkpoints, "_conn", None)
    if conn is None:
        return
    from .session_continuation import _lineage_title, _title_standing

    try:
        with checkpoints._lock, conn:
            rows = dict(conn.execute("SELECT id,metadata FROM sessions WHERE id IN (?,?)", (source, target)))
            if target not in rows:
                return
            kept, meta = json.loads(rows.get(source) or "{}"), json.loads(rows[target] or "{}")
            if not isinstance(kept, dict) or not isinstance(meta, dict):
                return
            if kept.get("project_id") is not None:
                meta["project_id"] = kept["project_id"]
            if not emptied and conn.execute(
                    f"SELECT 1 FROM sessions WHERE id=? AND {checkpoints.TELEGRAM_SQL}",  # nosec B608 - fixed SQL
                    (source,)).fetchone():
                meta["delivery_channel"] = "telegram"     # D45: the copy holds those messages too
            if branch_from is not None:
                meta["branch_from"] = branch_from
            automatic = _automatic(kept)
            title = "" if meta.get("title") or (emptied and automatic) else _lineage_title(conn, source, source)
            if title:
                meta.update({"title": title, "title_source": "lineage", **_title_standing(conn, source, source),
                             **({"title_root": automatic} if automatic else {})})
            checkpoints._write_title_locked(target, meta)
    except (sqlite3.Error, ValueError, TypeError):
        logger.warning("a copied conversation keeps no name or project", exc_info=True)
