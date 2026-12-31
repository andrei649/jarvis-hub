"""H435: who spoke in each kept conversation, through which door, and who may read it back.

Every message of every surface passes ``MemoryManager.add_turn``. Just before a message's
text is stored, the conversation is told who is behind it: the surface (the turn's channel)
and one of

* ``owner``: an admin credential, the owner's browser session, a paired owner's chat, an MCP
  client or an API key of the owner's;
* ``house_guest``: someone signed in to the hub with the user token, on whichever page they
  type (the chat, a room, a workflow);
* ``guest``: anyone else a door let in (a paired guest, a website visitor, a webhook);
* ``unknown``: somebody the hub cannot place: whoever speaks into its own microphone, a
  caller on the user token while no owner credential is set up to tell the two apart, and
  whoever wrote what a conversation held before this record was kept;
* ``system``: a turn with nobody at the keyboard (a job, a heartbeat).

That record is the whole rule. The owner may read every conversation. A person on the user
token may read a conversation only when everything recorded in it is ``house_guest``: the
moment the owner, a visitor or a job writes there it is the owner's alone, and so is one
with no record at all (it is older than this ledger). Nobody else reads any of them.

The rule binds where the hub can tell the two apart: an owner credential and a user
credential are both configured. ``memory.guest_conversations`` = ``shared`` is the owner's
choice to let the household read and continue each other's conversations again; a setting
that cannot be read is not that choice.

The same person is a guest to the rest of the hub in every turn and tool call of the request
(:func:`request_principal`), on the pages that name nobody too, and the rule is asked again
once a queued message gets its turn (:func:`still_the_guests`).

A conversation of somebody else's never takes the owner's place either: it does not become
the one the hub is on (:func:`may_select`), the ``latest`` one, or a row in the owner's
default list when it came in through a public door (:data:`PUBLIC_ROWS_SQL`).
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import sqlite3
from collections.abc import AsyncIterator, Callable, Collection, Iterator
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from typing import Any

from .persistence.shared_file import reading

logger = logging.getLogger("jarvis.session_access")

#: Fields that hold what was said, in whichever row a page shows.
_WORDS = frozenset({"text_preview", "input_preview", "output_preview", "prompt"})
#: The fields of an intent-log entry that can say what the owner asked for or answered.
INTENT_WORDS = ("why", "cause", "reason", "detail")
SETTING = "memory.guest_conversations"
SHARED = "shared"
OWNER, HOUSE_GUEST, GUEST, SYSTEM = "owner", "house_guest", "guest", "system"
UNKNOWN = "unknown"
#: The surface recorded for text that is older than the first record of its conversation.
OLDER = "an earlier version"

#: How long a website visitor's, a webhook's or a foreign MCP client's conversation may lie
#: idle before the lifecycle sweep archives it. Archiving is reversible and deletes nothing.
PUBLIC_IDLE_DAYS = 7

#: Set while a request signed in with the user token runs on the guests' own conversation.
_guest_turn: ContextVar[bool] = ContextVar("nerva_h435_guest_turn", default=False)
#: Who sent the HTTP request in flight, for a turn a page starts without naming anybody.
_person: ContextVar[str | None] = ContextVar("nerva_h435_person", default=None)
#: The door (a channel name) while a turn runs for a caller outside the hub, on that caller's
#: own conversation.
_outside: ContextVar[str] = ContextVar("nerva_h435_outside", default="")
#: The door of a turn that runs under another channel's rules (the owner's API key: ``web``).
_surface: ContextVar[str | None] = ContextVar("nerva_h435_surface", default=None)

#: The one predicate (``{sid}`` is a column): something is recorded, and all of it is a
#: house guest's. Imported and derived histories are the owner's whatever is recorded.
_GUEST_SQL = ("({sid} IN (SELECT session_id FROM session_speakers GROUP BY session_id "
              "HAVING SUM(speaker<>'house_guest')=0) "
              "AND {sid} NOT IN (SELECT session_id FROM session_imports))")
GUEST_ROWS_SQL = _GUEST_SQL.format(sid="id")

#: Conversations of the public doors (``build_session_key``'s names for them) in which the
#: owner never spoke. There can be any number: they have a view of their own.
PUBLIC_ROWS_SQL = ("((id LIKE 'ch\\_widget\\_%' ESCAPE '\\' OR id LIKE 'ch\\_webhook\\_%' ESCAPE '\\' "
                   "OR id LIKE 'ch\\_mcp\\_%' ESCAPE '\\') "
                   "AND id NOT IN (SELECT session_id FROM session_speakers WHERE speaker='owner'))")
#: Conversations in which nobody but a guest is recorded, whichever door they used.
STRANGERS_SQL = ("((id IN (SELECT session_id FROM session_speakers GROUP BY session_id "  # nosec B608 - a constant, no value goes in
                 "HAVING SUM(speaker NOT IN ('guest','house_guest'))=0) "
                 "AND id NOT IN (SELECT session_id FROM session_imports)) OR " + PUBLIC_ROWS_SQL + ")")


def initialize(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS session_speakers (
        session_id TEXT NOT NULL, surface TEXT NOT NULL, speaker TEXT NOT NULL,
        messages INTEGER NOT NULL DEFAULT 0, first_at TEXT NOT NULL, last_at TEXT NOT NULL,
        PRIMARY KEY(session_id, surface, speaker))""")
    conn.execute("""CREATE TRIGGER IF NOT EXISTS session_speakers_on_delete
        AFTER DELETE ON sessions BEGIN
        DELETE FROM session_speakers WHERE session_id=OLD.id;
    END""")


def _speaker() -> str:
    """Who is behind the turn in flight. A turn that cannot be placed is nobody's friend:
    ``guest`` never widens who may read."""
    try:
        from .action_origin import current_action_origin
        from .orchestrator import _turn_principal
        from .tool_profiles import PRINCIPAL_OWNER, PRINCIPAL_SYSTEM, classify_turn

        principal, origin = _turn_principal.get(), current_action_origin()
        if principal is None:
            if _outside.get():
                return GUEST                      # a workflow a webhook started
            if _mcp_guest() is not None:
                return GUEST                      # a tool an MCP client called
            if guest_turn():
                return HOUSE_GUEST                # a room, a workflow page: the turn names nobody
            if _turn_channel() == "voice":
                return OWNER                      # the hub's own terminal: nobody else has that door
            from .mcp.inbox_tools import current_transport_owner

            if current_transport_owner():
                return OWNER
            if _person.get():
                return str(_person.get())
        posture = classify_turn(principal, origin)
        if posture.principal == PRINCIPAL_OWNER:
            return OWNER
        if posture.principal == PRINCIPAL_SYSTEM:
            return SYSTEM
        if getattr(principal, "channel", "") == "voice" and not getattr(principal, "sender", None):
            return UNKNOWN
        # Only the hub's own HTTP door binds a ``web`` principal. A turn that took in outside
        # text on the way (a web page, a file) is still the same person's.
        if getattr(principal, "channel", "") != "web":
            return GUEST
        return UNKNOWN if _person.get() == UNKNOWN else HOUSE_GUEST
    except Exception:
        logger.warning("a conversation's speaker could not be placed", exc_info=True)
        return GUEST


def _mcp_guest() -> str | None:
    """The MCP client in flight, unless it signed in as the owner. None: there is no client."""
    from .mcp.inbox_tools import transport_guest

    return transport_guest()


def _turn_channel() -> str:
    """The door of the turn in flight, for a message (a reply) stored without naming it."""
    try:
        from .skills.switches import current_channel

        return current_channel()
    except Exception:
        return ""


def request_principal() -> Any:
    """The principal of a turn or a tool call nobody bound one to, when somebody who is not
    the owner started it: a room, the arena, notes, an eval, a workflow page, the tool route,
    a route an MCP client calls as a tool, or a webhook that runs a workflow. Without it such a turn passed for the hub's own, and
    was given the owner's recall and tools. None: nobody is known to have started it."""
    from .commands import Principal

    if _outside.get():
        return Principal(channel=_outside.get())
    if _mcp_guest() is not None:
        return Principal(channel="mcp")
    return Principal(channel="web") if _person.get() not in (None, OWNER) else None


def _older_text(db: sqlite3.Connection, session_id: str) -> int:
    """How many messages a conversation held before anybody was recorded in it (0: it is new,
    or it already has a record). The saved file is asked too: a row can be younger than it."""
    if db.execute("SELECT 1 FROM session_speakers WHERE session_id=?", (session_id,)).fetchone():
        return 0
    row = db.execute("SELECT turn_count FROM sessions WHERE id=?", (session_id,)).fetchone()
    if row and row[0]:
        return int(row[0])
    from .memory.persistence import load_memory_snapshot

    turns = load_memory_snapshot(session_id, as_written=True).get("turns")   # not what is queued behind this
    return len(turns) if isinstance(turns, list) else 0


def unplaced(checkpoints: Any) -> frozenset[str]:
    """The conversations held back from guests whatever their rows say: somebody who is not one
    wrote there, and the record of it failed or is still on its way to the disk."""
    kept = getattr(checkpoints, "__dict__", {})
    return frozenset((*tuple(kept.get("_unrecorded_speakers", ())), *tuple(kept.get("_speakers_on_the_way", ()))))


def on_its_way(checkpoints: Any, session_id: str) -> Callable[[], None]:
    """H426: the turn in flight writes into *session_id* and :func:`record` will say so a moment
    later, just before the message is saved. Until the returned function is called, nobody
    is let in by the rows that were there before."""
    if _speaker() == HOUSE_GUEST:
        return lambda: None
    waiting = checkpoints.__dict__.setdefault("_speakers_on_the_way", [])
    waiting.append(session_id)
    return lambda: waiting.remove(session_id)


def record(checkpoints: Any, session_id: str, channel: str | None, *, speaker: str | None = None,
           messages: int = 1) -> bool:
    """Record who is writing into *session_id*, before the message is stored. Text that was
    there before the first record is recorded as nobody's (``unknown``), so a guest who writes
    in an older conversation never makes it theirs. When it cannot be written the conversation
    is held back from guests for as long as this hub runs, and for good from the next message
    that can be recorded."""
    conn = getattr(checkpoints, "_conn", None)
    if conn is None:
        return False
    who = speaker or _speaker()
    surface = str(_surface.get() or channel or _turn_channel() or SYSTEM).strip().lower()[:64]
    now = datetime.now(UTC).isoformat()
    try:
        with checkpoints._lock, conn as db:
            older = _older_text(db, session_id)
            if session_id in checkpoints.__dict__.get("_unrecorded_speakers", ()):
                older = max(older, 1)            # a message nobody could be recorded for: say so for good
            for row in ([(session_id, OLDER, UNKNOWN, older, now, now)] if older else []) + [
                    (session_id, surface, who, messages, now, now)]:
                db.execute(
                    "INSERT INTO session_speakers(session_id,surface,speaker,messages,first_at,last_at) "
                    "VALUES (?,?,?,?,?,?) ON CONFLICT(session_id,surface,speaker) DO UPDATE SET "
                    "messages=messages+excluded.messages, last_at=excluded.last_at", row)
        checkpoints.__dict__.get("_unrecorded_speakers", set()).discard(session_id)   # the row says it now
        return True
    except sqlite3.Error as exc:
        logger.warning("a conversation's speaker could not be recorded (%s)", type(exc).__name__)
        if who != HOUSE_GUEST:
            checkpoints.__dict__.setdefault("_unrecorded_speakers", set()).add(session_id)
        return False


def speakers(checkpoints: Any, session_ids: list[str]) -> dict[str, list[dict]]:
    """``{session: [{surface, speaker, messages, last_at}]}`` for the owner's list."""
    conn = getattr(checkpoints, "_conn", None)
    out: dict[str, list[dict]] = {}
    if conn is None:
        return out
    try:
        with reading(checkpoints) as conn:
            for sid in session_ids:
                out[sid] = [dict(zip(("surface", "speaker", "messages", "last_at"), row, strict=True))
                            for row in conn.execute(
                                "SELECT surface, speaker, messages, last_at FROM session_speakers "
                                "WHERE session_id=? ORDER BY last_at DESC, surface, speaker LIMIT 20", (sid,))]
    except sqlite3.Error:
        logger.warning("conversation speakers could not be read", exc_info=True)
        return {}
    return out


def guest_may_read(checkpoints: Any, session_id: str) -> bool:
    """Whether a person on the user token may read *session_id*. Blocking; fails closed."""
    conn = getattr(checkpoints, "_conn", None)
    if conn is None or not session_id or session_id in unplaced(checkpoints):
        return False
    try:
        with reading(checkpoints) as conn:
            return conn.execute("SELECT 1 FROM sessions WHERE id=? AND " + GUEST_ROWS_SQL,  # nosec B608 - fixed text
                                (session_id,)).fetchone() is not None
    except sqlite3.Error:
        logger.warning("a conversation's readers could not be checked", exc_info=True)
        return False


def shut_out(checkpoints: Any, session_id: str) -> bool:
    """Whether somebody other than the guests has spoken in *session_id*. Unlike
    :func:`guest_may_read` an empty conversation nobody is recorded in is open: a guest may be
    the first to speak in it. Blocking; an unreadable store answers yes."""
    conn = getattr(checkpoints, "_conn", None)
    if conn is None or not session_id:
        return False                             # nothing is kept here
    if session_id in unplaced(checkpoints):
        return True
    try:
        with reading(checkpoints) as conn:
            return conn.execute(
                "SELECT 1 FROM sessions WHERE id=:sid AND NOT " + GUEST_ROWS_SQL + " AND (turn_count > 0 "  # nosec B608 - fixed text
                "OR id IN (SELECT session_id FROM session_speakers) OR id IN (SELECT session_id FROM session_imports))",
                {"sid": session_id}).fetchone() is not None
    except sqlite3.Error:
        logger.warning("a conversation's speakers could not be checked", exc_info=True)
        return True


async def still_the_guests(orch: Any, session_id: str) -> bool:
    """Whether the turn in flight may run on *session_id*: always, unless it is a guest's and
    the owner (or anybody else) has written there since the request was let in."""
    import asyncio

    return not guest_turn() or not await asyncio.to_thread(
        shut_out, getattr(orch, "checkpoints", None), session_id)


def reader_hits(checkpoints: Any, hits: list) -> list:
    """Recall hits for whoever the turn in flight speaks for. Blocking.

    The owner and the hub's own turns see all of them. A person on the user token sees what
    :func:`guest_hits` leaves. Any other guest (a phone chat, a visitor, a client) sees no
    message remembered from a conversation: none of those is theirs to search."""
    if guest_turn():
        return guest_hits(checkpoints, hits)
    if _speaker() != GUEST:
        return hits
    return guest_hits(None, hits)


#: How far down its list a search goes for a guest at most.
DEEPEST = 2000


async def reader_search(search: Any, checkpoints: Any, top_k: int) -> list:
    """What *search* (``await search(k)``: the best k hits) finds for whoever the turn in flight speaks
    for. When what they may not read fills the first *top_k* places it goes further down: a guest whose
    question looks like many of the owner's messages still finds the shared facts below them."""
    asked = top_k
    while True:
        hits = await search(asked)
        kept = await asyncio.to_thread(reader_hits, checkpoints, hits)
        if len(kept) >= top_k or len(kept) == len(hits) or len(hits) < asked or asked >= DEEPEST:
            return kept[:max(0, top_k)]
        asked = min(asked * 10, DEEPEST)


def guest_hits(checkpoints: Any, hits: list) -> list:
    """Recall hits a guest may see: a message remembered from a conversation only when the
    conversation is one they may read. A hit that names no conversation is unchanged."""
    readable: dict[str, bool] = {}
    kept = []
    for hit in hits:
        payload = hit.get("payload") if isinstance(hit, dict) else getattr(hit, "payload", None)
        payload = payload if isinstance(payload, dict) else {}
        metadata = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else payload
        sid = metadata.get("session")
        if sid is not None:
            sid = str(sid)
            if sid not in readable:
                readable[sid] = guest_may_read(checkpoints, sid)
            if not readable[sid]:
                continue
        kept.append(hit)
    return kept


def kept_apart() -> bool:
    """Whether the request in flight comes from somebody the owner's words are kept from: a
    person on the user token, an MCP client that is not the owner, or whoever knocked on a
    public door."""
    return guest_turn() or _mcp_guest() is not None or bool(_outside.get()) or _speaker() == GUEST


def without_words(row: Any, *words: str) -> Any:
    """*row* as the caller may see it. A trace, a run or a review item opens with the turn's
    first words, and so does each step of a workflow run; *words* names the other fields of
    this kind of row that hold what somebody said. Whoever is kept apart from the owner gets
    its counts, times and outcome, and nobody's words."""
    return _blank(row, _WORDS.union(words)) if kept_apart() else row


def signature() -> dict[str, str]:
    """What a store that keeps who made a row adds to it: a mark on what a guest made, nothing
    on the rest. :func:`may_see` reads it back."""
    return {"made_by": HOUSE_GUEST} if guest_turn() else {}


def may_see(row: Any, mark: str = "made_by") -> bool:
    """Whether the caller may see a row of a store that signs its rows (:func:`signature`).
    Everybody who is not kept apart sees all of them; a person on the user token those the
    guests made (*mark* names the field that says so). A row without a mark is the owner's."""
    return not kept_apart() or (guest_turn() and isinstance(row, dict) and row.get(mark) == HOUSE_GUEST)


def _blank(value: Any, words: frozenset[str]) -> Any:
    if isinstance(value, dict):
        return {key: type(one)() if key in words and isinstance(one, (str, dict, list)) else _blank(one, words)
                for key, one in value.items()}
    return [_blank(one, words) for one in value] if isinstance(value, list) else value


def isolation_on(orch: Any) -> bool:
    """The owner's choice; anything but a readable ``shared`` keeps the two apart."""
    reader = getattr(orch, "get_setting", None)
    if not callable(reader):
        return True
    try:
        return reader(SETTING, "own") != SHARED
    except Exception:
        logger.warning("%s could not be read; guests keep to their own conversations", SETTING)
        return True


def guest_turn() -> bool:
    return _guest_turn.get()


def bind_person(who: str) -> None:
    """Remember who sent the request in flight (``owner``, ``house_guest`` or ``unknown``).
    Pages that start a turn themselves (a room, a workflow, the arena) name nobody, and their
    messages were then nobody's."""
    _person.set(who)


@contextmanager
def through(surface: str) -> Iterator[None]:
    """Record the messages of this turn under *surface*, whichever channel's rules it runs on."""
    token = _surface.set(surface)
    try:
        yield
    finally:
        _surface.reset(token)


def may_select() -> bool:
    """Whether the turn or request in flight may change which conversation the hub is on: the
    one the nightly reflection learns from and a restart comes back to. Only the owner's side
    does; a guest or a visitor opening their own conversation leaves it where it was."""
    return not (_outside.get() or guest_turn() or _speaker() == GUEST)


def strangers_only(checkpoints: Any, session_id: str) -> bool:
    """Whether nobody but guests ever spoke in *session_id*. Blocking; an unreadable store
    answers yes, so nothing is learned from a conversation that cannot be placed."""
    conn = getattr(checkpoints, "_conn", None)
    if conn is None:
        return False                             # nothing is recorded on this hub at all
    try:
        with reading(checkpoints) as conn:
            return conn.execute("SELECT 1 FROM sessions WHERE id=? AND " + STRANGERS_SQL,  # nosec B608 - fixed text
                                (session_id,)).fetchone() is not None
    except sqlite3.Error:
        logger.warning("a conversation's speakers could not be checked", exc_info=True)
        return True


def newest_own(checkpoints: Any) -> list[str]:
    """The newest conversations that are not only a stranger's, for a hub that starts up."""
    conn = getattr(checkpoints, "_conn", None)
    if conn is None:
        return []
    with reading(checkpoints) as conn:
        return [row[0] for row in conn.execute(
            "SELECT id FROM sessions WHERE turn_count > 0 AND id NOT IN (SELECT session_id FROM session_imports) "  # nosec B608 - fixed text
            "AND NOT " + STRANGERS_SQL + " ORDER BY COALESCE(ended_at, started_at) DESC, id DESC LIMIT 5")]


def idle_public(checkpoints: Any, now: datetime) -> list[str]:
    """The public doors' conversations nobody wrote in for :data:`PUBLIC_IDLE_DAYS`."""
    conn = getattr(checkpoints, "_conn", None)
    if conn is None:
        return []
    with reading(checkpoints) as conn:
        public = {row[0] for row in conn.execute("SELECT id FROM sessions WHERE " + PUBLIC_ROWS_SQL)}  # nosec B608
    return [sid for sid in checkpoints.stale_sessions(
        (now - timedelta(days=PUBLIC_IDLE_DAYS)).isoformat(), limit=100_000) if sid in public] if public else []


def _newest_guest_session(orch: Any) -> str | None:
    cp = orch.checkpoints
    with reading(cp) as conn:
        held = unplaced(cp)
        rows = conn.execute(
            "SELECT id FROM sessions WHERE json_extract(CASE WHEN json_valid(metadata) THEN metadata ELSE '{}' END, "  # nosec B608 - fixed text
            "'$.archived_at') IS NULL AND id NOT LIKE 'ch\\_%' ESCAPE '\\' AND " + GUEST_ROWS_SQL
            + " ORDER BY COALESCE(ended_at, started_at) DESC, id DESC LIMIT 5").fetchall()
    default = getattr(orch, "_session_id_default", None)
    return next((sid for (sid,) in rows if sid != default and sid not in held), None)


async def _open(orch: Any, sid: str) -> bool:
    """Bring a kept conversation into memory, so a new message joins it instead of starting
    its file over after a restart."""
    if sid in orch.memory.conversation.sessions:
        return True
    from .session_continuation import ContinuationRefused, prepare_session

    try:
        await prepare_session(orch, sid)
        return True
    except ContinuationRefused as exc:
        logger.info("a guest conversation could not be reopened (%s)", exc.reason)
        return False


async def bind_guest(orch: Any) -> None:
    """Put this request on the guests' own conversation, in place of the one the owner's HUD
    is on. Every route that falls back to ``orch.session_id`` then reads and writes that one."""
    if not _guest_turn.get():                    # a route guarded twice is one request
        await move_guest(orch)


async def move_guest(orch: Any) -> None:
    """Put the guest's request on a conversation that is the guests' own right now."""
    import asyncio

    from . import orchestrator as runtime

    async with orch.__dict__.setdefault("_guest_bind_lock", asyncio.Lock()):
        try:
            sid = await _guest_session(orch)
        except Exception:                        # the store failed: never fall back to the owner's
            logger.warning("the guests' conversation could not be opened; this one is not kept in the list",
                           exc_info=True)
            sid = f"guest_{secrets.token_hex(16)}"
    _guest_turn.set(True)
    runtime._active_session.set(sid)
    runtime._session_is_shared.set(False)


async def _guest_session(orch: Any) -> str:
    """The conversation the guests were last on, else their newest, else a fresh one."""
    import asyncio

    sid = orch.__dict__.get("_guest_session_id")
    cp = getattr(orch, "checkpoints", None)
    if getattr(cp, "_conn", None) is None:
        sid = sid or f"guest_{secrets.token_hex(16)}"       # nothing is kept; still never the owner's
    elif not (sid and sid != getattr(orch, "_session_id_default", None)
              and await asyncio.to_thread(guest_may_read, cp, sid) and await _open(orch, sid)):
        sid = await asyncio.to_thread(_newest_guest_session, orch)
        if sid is None or not await _open(orch, sid):
            sid = f"guest_{secrets.token_hex(16)}"
            await open_session(orch, sid, "web", HOUSE_GUEST)
    orch.__dict__["_guest_session_id"] = sid
    return sid


async def open_session(orch: Any, sid: str, channel: str, speaker: str) -> None:
    """Start an empty kept conversation that belongs to *speaker* from its first moment."""
    import asyncio

    from .extensions.events import tell_session_moved

    await orch.memory.new_session(sid, startup_placeholder=True, select=False)
    await asyncio.to_thread(orch.memory.conversation._save_snapshot, sid)
    await asyncio.to_thread(record, orch.checkpoints, sid, channel, speaker=speaker, messages=0)
    tell_session_moved(None, sid)


def public_door(channel: str) -> bool:
    """A door anyone on the internet can knock on: ``memory.cross_channel_sessions`` (one
    conversation for every channel) never puts such a caller on the owner's. Nor somebody who writes
    through a messenger that a package added (H091): the owner never speaks there."""
    return channel in {"widget", "webhook"} or str(channel or "").startswith("ext-")


def public_session(session_id: Any) -> bool:
    """A conversation :func:`build_session_key` made for a website visitor, a webhook or an
    MCP caller who is not the owner. There can be any number of them, so the tools that keep
    something per conversation in a bounded store (``todo``) stay refused there: strangers
    can never push the owner's own plans out."""
    return str(session_id or "").startswith(("ch_widget_", "ch_webhook_", "ch_mcp_"))


class OutsideRefused(RuntimeError):
    """The hub did not start this caller's turn. str() of it is what the hub says instead."""


@asynccontextmanager
async def outside_session(orch: Any, *, channel: str, who: str, beside: bool = False,
                          one_turn: bool = True) -> AsyncIterator[str]:
    """Run what is inside on the own kept conversation of a caller who is not the owner: every
    turn in it, however many and however they are started, reads and writes that one, and the
    owner's stays where it was. *who* names the caller inside the door (a webhook's id, a
    visitor's own id).

    What is inside is one turn, which the caller's next message waits for; it takes one of the
    hub's places, and without one it never starts (:class:`OutsideRefused`). Not with
    *one_turn* off (a workflow): there every step is a turn that takes its own place (H061).
    With *beside* a caller that is a program (a webhook) does not wait for itself: while one
    delivery is answered, the next gets a conversation next to it."""
    from . import orchestrator as runtime
    from .kernel.unattended import through_channel
    from .turn_runtime import refusal_reply

    memory = getattr(orch, "memory", None)
    lease = getattr(orch, "turn_lease", None)
    kept = callable(lease) and getattr(memory, "conversation", None) is not None
    taken = vars(orch).setdefault("_outside_now", set()) if kept else set()
    sid = _own_conversation(channel, who, taken if beside else ())
    first = sid not in taken
    taken.add(sid)
    outside = _outside.set(channel)
    session, shared = runtime._active_session.set(sid), runtime._session_is_shared.set(False)
    try:
        with through_channel(channel):           # H676: whatever starts in here came through it
            if not kept:
                yield sid                        # a stand-in hub without session memory
            elif one_turn:
                async with lease(sid) as acquired:
                    if not acquired:
                        raise OutsideRefused(refusal_reply(runtime.TURN_BUSY_REPLY))
                    await _opened(orch, sid)
                    yield sid
            else:
                async with lease(sid, max_wait=_OPENING_SECONDS) as acquired:     # no answer, so no place
                    if acquired:                 # else a turn is running on it, and it is open
                        await _opened(orch, sid)
                yield sid
    finally:
        runtime._session_is_shared.reset(shared)
        runtime._active_session.reset(session)
        _outside.reset(outside)
        if first:
            taken.discard(sid)


#: How many conversations one webhook has at most (:func:`_own_conversation`), and how long a
#: workflow waits to open one that somebody is speaking in.
_SIDE_BY_SIDE, _OPENING_SECONDS = 8, 5.0


def _own_conversation(channel: str, who: str, taken: Collection[str]) -> str:
    """The caller's conversation, or the first one next to it that nothing runs in."""
    from .channels.session import SessionSource, build_session_key

    mine = [build_session_key(SessionSource(channel=channel, client_id=who if not n else f"{who} beside {n}"))
            for n in range(_SIDE_BY_SIDE if taken else 1)]
    return next((sid for sid in mine if sid not in taken), mine[0])


async def _opened(orch: Any, sid: str) -> None:
    from .extensions.events import tell_session_moved

    if not await orch.memory.resume_session(sid):
        await orch.memory.new_session(sid)
        tell_session_moved(None, sid)
    await _back_in_the_list(orch, sid)


async def _back_in_the_list(orch: Any, sid: str) -> None:
    """A conversation the sweep put away for lying idle is no longer idle."""
    import asyncio

    reopen = getattr(getattr(orch, "checkpoints", None), "reopen_idle", None)
    if callable(reopen):
        await asyncio.to_thread(reopen, sid)


async def outside_turn(orch: Any, text: str, *, channel: str, who: str, beside: bool = False, **kwargs) -> str:
    """One turn from a door that is not the owner's, on that caller's own conversation
    (:func:`outside_session`): it never reads the owner's, and nothing it says lands there.
    A turn the hub had no place for, or ended because it stood still, answers with that."""
    from .turn_runtime import TurnStopped

    try:
        async with outside_session(orch, channel=channel, who=who, beside=beside) as sid:
            return await orch.handle_input(text, channel=channel, session_id=sid, **kwargs)
    except (OutsideRefused, TurnStopped) as exc:
        return str(exc)


__all__ = ["GUEST_ROWS_SQL", "INTENT_WORDS", "OutsideRefused", "PUBLIC_ROWS_SQL", "SETTING", "STRANGERS_SQL", "bind_guest",
           "bind_person", "guest_hits", "guest_may_read", "guest_turn", "idle_public", "initialize", "isolation_on",
           "kept_apart", "may_see", "may_select", "move_guest", "newest_own", "outside_session", "outside_turn", "public_door", "public_session",
           "reader_hits", "reader_search", "record", "request_principal", "shut_out", "signature", "speakers", "still_the_guests", "strangers_only",
           "through", "without_words"]
