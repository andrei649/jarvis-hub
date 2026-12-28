"""H438 — ``/sessions`` in chat, with the verbs of ``nerva sessions`` that are safe there.

``find`` and ``stats`` take the shared filter; ``pin``, ``unpin``, ``archive`` and
``unarchive`` act on the conversation named, or on this one. All of them can be undone with
the opposite word. A delete is not here: it is confirmed against a review of exactly what
goes, which a chat line cannot show, so the answer says where to do it. The owner only.
"""
from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from agents.core import session_prune, session_words
from agents.core.session_filter import FilterFields
from agents.core.session_words import cost_line, stats_lines

STAMPS = ("pin", "unpin", "archive", "unarchive")
VERBS = ("find", "stats", "pinned", *STAMPS)
USAGE = ("[find [<filter>] | stats [<filter>] | pinned | pin [<title or ID>] | unpin [<title or ID>] | "
         "archive [<title or ID>] | unarchive [<title or ID>]]")
_SHOWN = 10
_NOT_HERE = ("Deleting asks for a review of exactly what goes, so it is not done from chat. Use Console → "
             "Sessions, or nerva sessions prune on the hub's machine. /sessions archive only puts a chat away.")


def _rule(text: str) -> FilterFields:
    try:
        return FilterFields(**session_words.from_words(text))
    except ValidationError as exc:
        first = exc.errors()[0]
        field = str(first["loc"][0]).replace("_", " ") if first["loc"] else "filter"
        raise ValueError(f"{field}: {first['msg'].removeprefix('Value error, ')}") from None


def _line(row: dict) -> str:
    marks = [name for name in ("pinned", "archived", "in_use") if row[name]]
    count = row["turns"]
    return (f"{row['session_id']}  {row['title'] or 'Untitled'}  ({count} message{'' if count == 1 else 's'}, last used "
            f"{(row['last_activity'] or 'unknown')[:10]}, {cost_line(row)}"
            + "".join(f", {'open now' if mark == 'in_use' else mark}" for mark in marks) + ")")


async def _find(orch: Any, rule: FilterFields, pinned: bool | None) -> str:
    from agents.core import own_messages
    from agents.core.commands import note_outside_words

    found = await session_prune.find(orch, rule, pinned=pinned, limit=_SHOWN)
    if not found["chats"]:
        return "No chat is pinned." if pinned and not found["filter"] else "No chat matches."
    if any(row["source"] != "native" or own_messages.others(orch.checkpoints, row["session_id"])
           for row in found["chats"]):
        note_outside_words()                       # H443: someone else's opening words
    rest = found["total"] - len(found["chats"])
    return "\n".join([f"{found['total']} chat{'' if found['total'] == 1 else 's'}, the one used last first:",
                      *map(_line, found["chats"]),
                      *([f"{rest} more; narrow the filter, or see them all in Console → Sessions."] if rest else [])])


def _stamp(orch: Any, verb: str, name: str) -> str:
    from agents.core.session_archive import forget_skill_loads
    from agents.core.session_selectors import SessionSelectionError, resolve

    store, here = orch.checkpoints, str(getattr(orch, "session_id", None) or "")
    try:
        sid = resolve(store, name) if name else here
    except SessionSelectionError as exc:
        if exc.candidates:
            return "More than one chat goes by that name; use its id. Nothing changed."
        return ("The session store is unavailable. Nothing changed." if exc.status == 503
                else "No chat goes by that name or id. Nothing changed.")
    if not sid:
        return "There is no conversation here. Name one by its title or id."
    if verb == "unarchive":
        done = store.unarchive(sid)
    elif verb == "archive":
        done = store.set_archived(sid, True, reason="manual")
    else:
        done = store.set_pinned(sid, verb == "pin")
    if done is None:
        return "The session store is unavailable. Nothing changed."
    if not done:
        return "That chat was not found. Nothing changed."
    if verb == "archive":
        for member in store.lineage_members(sid) or [sid]:
            forget_skill_loads(member)
    which = "This chat" if sid == here else f"{sid}"
    return which + {
        "pin": " is pinned: it is never archived by age and never deleted by age.",
        "unpin": " is no longer pinned.",
        "archive": " is archived: out of the list, nothing deleted. /sessions unarchive brings it back.",
        "unarchive": " is back in the list."}[verb]


async def run(orch: Any, text: str) -> str | None:
    """The answer to ``/sessions <text>``; None when there is no verb, for the plain list."""
    import asyncio

    words = text.strip().split(None, 1)
    if not words:
        return None
    verb, rest = words[0].lower(), words[1].strip() if len(words) > 1 else ""
    if verb in ("delete", "prune"):
        return _NOT_HERE
    if verb not in VERBS:
        return f"Use /sessions {USAGE}. Nothing changed."
    if getattr(orch, "checkpoints", None) is None:
        return "The session store is unavailable."
    if verb in STAMPS:
        return await asyncio.to_thread(_stamp, orch, verb, rest)
    try:
        rule = _rule(rest)
    except ValueError as exc:
        return f"That filter was not understood ({exc}). An example: /sessions find --older-than 90 --source hermes"
    try:
        if verb == "stats":
            return "\n".join(stats_lines(await session_prune.stats(orch, rule)))
        return await _find(orch, rule, True if verb == "pinned" else None)
    except session_prune.PruneRefused:
        return "The session store is unavailable."


__all__ = ["USAGE", "VERBS", "run"]
