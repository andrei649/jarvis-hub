"""Copy a stored conversation into a session that was just created for it.

``/undo``, ``/retry``, ``/branch`` and ``/compress`` never edit the conversation they start
from: they write the turns they keep into a new session and switch to that one. This is the
one place those turns are copied, so every door (the HUD, the CLI, a channel) carries the
same things across: the stored provenance of each reply, the source's standing for memory
and approvals (H443), its project, and its name with the next free number.
"""

from __future__ import annotations

import json
import logging
import sqlite3

logger = logging.getLogger("jarvis.session_copy")

#: Reply measurements the store keeps on assistant rows only.
_REPLY_FIELDS = ("model_calls", "tool_activity")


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
