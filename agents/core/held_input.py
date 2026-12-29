"""H060: what a person writes after Stop waits on the hub until they say to go on.

Stopping a turn that had begun pauses its conversation for the person who stopped it. From
then on an ordinary message of theirs, from whichever window, device, terminal or chat it
comes, is stored here instead of being run, and answered once with a receipt. It is sent
only when they send that message, by its number or its id, or after they resume the chat.

- The pause and the messages are rows of the checkpoint database, so a second window, a
  reload and a restart of the hub all see the same list. They belong to the conversation
  *instance*: deleting, replacing or forgetting the conversation removes them.
- Everything is kept per :func:`scope_for`: the owner is one person on every door, any other
  sign-in is itself only. Nobody lists, sends or drops another person's messages, and one
  person's pause does not hold another's messages.
- :func:`take` moves a message from ``held`` to ``sent`` in one write, under the
  conversation's turn lease. Whoever asks second gets the receipt of the first, never a
  second turn. A message that was sent and whose turn did not end on this hub run reads as
  *unconfirmed*: it may have had effects, and it is not sent again.
- Emergency stop, approvals, answers to a question and every command that only controls the
  hub are never held (:func:`waits`).
"""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from .owner_language import say
from .persistence.shared_file import reading
from .security.store_seal import SealUnavailable, unopened

logger = logging.getLogger("jarvis.held_input")

SETTING = "channels.hold_after_stop"
OWNER = "owner"
MAX_WAITING = 32
MAX_BYTES = 32 * 1024
#: Receipts of messages already sent or dropped, kept without their text.
MAX_RECEIPTS = 64
#: Names this hub process: a message sent by another one never ended as far as this one knows.
RUN = uuid.uuid4().hex

#: Hub commands that hand the model an instruction: they wait like any message.
_ASK_THE_MODEL = frozenset({"plan", "bundle", "moa"})
_VERBS = frozenset({"send", "edit", "drop", "hold", "resume"})

#: Pauses that could not be written. This process still honours them.
_unsaved: set[tuple[str, str]] = set()
#: When each conversation was last stopped by a ``/stop`` typed in a chat (``perf_counter``). A
#: message that arrived earlier and is still on its way to its turn was written before the Stop.
_stopped_at: dict[str, float] = {}


@dataclass(frozen=True)
class Receipt:
    """What happened to one message; ``text`` is the sentence every door answers with."""

    state: str
    text: str
    id: str = ""
    number: int = 0
    waiting: int = 0

    def public(self) -> dict:
        return {"state": self.state, "id": self.id, "number": self.number, "waiting": self.waiting}


@dataclass
class Taken:
    """A held message whose one turn is this one (:meth:`Entry.running` says how it ended)."""

    id: str
    number: int
    text: str
    agent: str
    options: dict = field(default_factory=dict)


# ── storage ──────────────────────────────────────────────────────────────────


def initialize(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS held_inputs (
        id TEXT PRIMARY KEY, session_id TEXT NOT NULL, instance TEXT NOT NULL, scope TEXT NOT NULL,
        number INTEGER NOT NULL, request_id TEXT NOT NULL, text TEXT NOT NULL, agent TEXT NOT NULL,
        options TEXT NOT NULL, surface TEXT NOT NULL, state TEXT NOT NULL, run TEXT NOT NULL DEFAULT '',
        created_at REAL NOT NULL, changed_at REAL NOT NULL,
        UNIQUE(scope, request_id), UNIQUE(session_id, scope, number))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS held_pauses (
        session_id TEXT NOT NULL, scope TEXT NOT NULL, instance TEXT NOT NULL,
        surface TEXT NOT NULL, paused_at REAL NOT NULL, PRIMARY KEY(session_id, scope))""")
    for table in ("held_inputs", "held_pauses"):
        conn.execute(f"""CREATE TRIGGER IF NOT EXISTS {table}_delete AFTER DELETE ON sessions BEGIN
            DELETE FROM {table} WHERE session_id=OLD.id; END""")  # nosec B608 - fixed table names
        conn.execute(f"""CREATE TRIGGER IF NOT EXISTS {table}_replace AFTER UPDATE OF instance_id ON sessions
            WHEN OLD.instance_id IS NOT NEW.instance_id BEGIN
            DELETE FROM {table} WHERE session_id=OLD.id; END""")  # nosec B608 - fixed table names


def _store(orch: Any):
    """The checkpoint store, or None for a hub (or a stand-in) without one."""
    from .checkpoint import CheckpointManager

    cp = getattr(orch, "checkpoints", None)
    return cp if isinstance(cp, CheckpointManager) and cp._conn is not None else None


def _instance(db: sqlite3.Connection, session: str) -> str | None:
    row = db.execute("SELECT instance_id FROM sessions WHERE id=?", (session,)).fetchone()
    return row[0] if row else None


def clear(cp: Any, session: str | None) -> None:
    """Forget what waits in one conversation, or in all of them, when its history is forgotten."""
    _unsaved.difference_update({key for key in _unsaved if session is None or key[0] == session})
    with cp._lock, cp._conn as db:
        for table in ("held_inputs", "held_pauses"):
            db.execute(f"DELETE FROM {table} WHERE ? IS NULL OR session_id=?", (session, session))  # nosec B608 - fixed table names


def follow(orch: Any, old: str, new: str, *, messages: bool = True, fresh: bool = False) -> None:
    """A chat goes on in another conversation: with *messages* what waits goes along, each
    under the number it had. So does the pause (``/undo``, ``/retry``, ``/compress``), unless
    the person asked for a *fresh* conversation (``/new``), where new messages run."""
    cp = _store(orch)
    if cp is None or not old or not new or old == new:
        return
    try:
        with cp._lock, cp._conn as db:
            db.execute("BEGIN IMMEDIATE")
            instance = _instance(db, new)
            if instance is None:
                return
            if not fresh:
                db.execute("INSERT OR IGNORE INTO held_pauses SELECT ?,scope,?,surface,paused_at FROM held_pauses "
                           "WHERE session_id=?", (new, instance, old))
            if not messages:
                return
            for (scope,) in db.execute("SELECT DISTINCT scope FROM held_inputs WHERE session_id=?", (old,)).fetchall():
                # Numbers stay as the person knows them unless the other chat already uses them.
                shift = db.execute("SELECT COALESCE(MAX(number),0) FROM held_inputs WHERE session_id=? AND scope=?",
                                   (new, scope)).fetchone()[0]
                db.execute("UPDATE held_inputs SET session_id=?, instance=?, number=number+? "
                           "WHERE session_id=? AND scope=?", (new, instance, shift, old, scope))
            db.execute("DELETE FROM held_pauses WHERE session_id=?", (old,))
            for scope in {scope for sid, scope in _unsaved if sid == old}:
                _unsaved.discard((old, scope))
                if not fresh:
                    _unsaved.add((new, scope))
    except sqlite3.Error:
        logger.warning("held messages could not follow %s to %s; they stay there", old, new, exc_info=True)


def unfinished(orch: Any, session: str | None) -> bool:
    """Whether somebody's messages wait in this conversation, or it is paused."""
    cp = _store(orch)
    if cp is None or not session:
        return False
    with reading(cp) as conn:
        return conn.execute(
            "SELECT EXISTS(SELECT 1 FROM held_pauses WHERE session_id=?) OR EXISTS(SELECT 1 FROM held_inputs "
            "WHERE session_id=? AND state IN ('held','sent'))", (session, session)).fetchone()[0] == 1


def elsewhere(orch: Any, session: str | None, scope: str | None) -> list[tuple[str, int]]:
    """``(conversation, how many)`` of *scope*'s messages that wait outside this one."""
    cp = _store(orch)
    if cp is None or not scope:
        return []
    with reading(cp) as conn:
        return conn.execute(
            "SELECT session_id,COUNT(*) FROM held_inputs WHERE scope=? AND state='held' AND session_id<>? "
            "GROUP BY session_id ORDER BY MAX(created_at) DESC LIMIT 5", (scope, str(session or ""))).fetchall()


# ── whose, and what waits ────────────────────────────────────────────────────


def scope_for(principal: Any, actor: str | None = None) -> str | None:
    """Who the messages belong to: the owner on any door, else the one sign-in *actor*
    (:func:`agents.core.routers.chat_pending.http_actor`). None: nobody a message can wait for."""
    if getattr(principal, "admin", None) is True:
        return OWNER
    return f"actor:{actor}" if actor else None


def waits(orch: Any, text: str) -> bool:
    """Whether *text* is input for the model. A command that only shows or controls something
    acts at once, also in a paused chat; a skill, a bundle and ``/plan`` ask the model."""
    from .commands import ALIASES, CommandRegistry
    from .plan_commands import only_controls
    from .quick_commands import alias_call

    parsed = CommandRegistry.parse(text) if isinstance(text, str) else None
    if parsed is None:
        return True
    name, args = parsed
    name = ALIASES.get(name, name)
    asks, words = alias_call(name, args) or (name, args)
    if asks == "plan":
        return not only_controls(words)      # alone it plans what was talked about
    if asks in _ASK_THE_MODEL:
        return bool(words)
    taken = getattr(orch, "_command_name_taken", None)
    if not callable(taken) or taken(name) is True:
        return False
    try:
        from .skills import bundles, slash_load

        return (bundles.invocation(text, taken=taken) is not None
                or slash_load.resolve(text, getattr(orch, "skills", None), taken=taken) is not None)
    except Exception:
        logger.warning("could not tell whether a command asks the model; it waits", exc_info=True)
        return True


def queue_words(text: Any) -> tuple[str, str] | None:
    """``(verb, rest)`` of a ``/queue`` message; the verb is ``""`` for the bare list and
    ``"?"`` for a word it does not know. None when *text* is not ``/queue``."""
    from .commands import CommandRegistry

    parsed = CommandRegistry.parse(text) if isinstance(text, str) else None
    if parsed is None or parsed[0] != "queue":
        return None
    verb, _, rest = parsed[1].strip().partition(" ")
    verb = verb.lower()
    return ("" if not verb else verb if verb in _VERBS else "?"), rest.strip()


def number_in(words: str) -> int | None:
    """The message number in ``2`` or ``#2``."""
    digits = words.strip().removeprefix("#")
    return int(digits) if digits.isascii() and digits.isdigit() and 0 < len(digits) < 10 else None


# ── the pause ────────────────────────────────────────────────────────────────


def pause(orch: Any, session: str | None, scope: str | None, *, surface: str) -> bool:
    """Hold later input of *scope* in *session*; whether it is held. Off with
    ``channels.hold_after_stop``. One that cannot be written holds until the hub restarts."""
    session = str(session or "")
    if not session or not scope:
        return False
    try:
        if orch.get_setting(SETTING, True) is False:
            return False
    except Exception:
        logger.debug("the hold setting could not be read; its default applies", exc_info=True)
    cp = _store(orch)
    if cp is None:
        return False
    try:
        with cp._lock, cp._conn as db:
            instance = _instance(db, session)
            if instance is None:          # nothing of it is saved, so nothing could wait in it
                return False
            db.execute("INSERT INTO held_pauses VALUES(?,?,?,?,?) ON CONFLICT(session_id,scope) DO UPDATE "
                       "SET instance=excluded.instance, surface=excluded.surface, paused_at=excluded.paused_at",
                       (session, scope, instance, surface, time.time()))
            return True
    except sqlite3.Error:
        logger.warning("a pause could not be saved; it holds until the hub restarts", exc_info=True)
    _unsaved.add((session, scope))
    return True


def paused(orch: Any, session: str | None, scope: str | None) -> bool:
    session = str(session or "")
    if (session, scope) in _unsaved:
        return True
    cp = _store(orch)
    if cp is None or not scope:
        return False
    with reading(cp) as conn:
        return _paused(conn, session, scope)


def _paused(db: sqlite3.Connection, session: str, scope: str) -> bool:
    return db.execute("SELECT 1 FROM held_pauses WHERE session_id=? AND scope=?", (session, scope)).fetchone() is not None


def resume(orch: Any, session: str | None, scope: str | None) -> bool:
    """New messages run again. What already waits stays until it is sent or dropped."""
    session = str(session or "")
    known = (session, scope) in _unsaved
    _unsaved.discard((session, str(scope)))
    cp = _store(orch)
    if cp is None or not scope:
        return known
    with cp._lock, cp._conn as db:
        return db.execute("DELETE FROM held_pauses WHERE session_id=? AND scope=?",
                          (session, scope)).rowcount > 0 or known


def went_on(orch: Any, session: str | None, scope: str | None) -> None:
    """The person sent the stopped message again with ``/retry``, or the last one that waited.
    With nothing left waiting there is nothing to choose from, so the chat goes on."""
    if paused(orch, session, scope) and not any(
            item["state"] == "held" for item in listing(orch, session, scope)["items"]):
        resume(orch, session, scope)


# ── one message ──────────────────────────────────────────────────────────────


def _waiting(db: sqlite3.Connection, session: str, scope: str) -> int:
    return db.execute("SELECT COUNT(*) FROM held_inputs WHERE session_id=? AND scope=? AND state='held'",
                      (session, scope)).fetchone()[0]


def _receipt(db: sqlite3.Connection, row: tuple, *, first: bool = False) -> Receipt:
    """The receipt of a stored message as it is now; *first* when this call stored it."""
    ident, session, scope, number, state, run = row
    waiting = _waiting(db, session, scope)
    if state == "held":
        on = _paused(db, session, scope) or (session, scope) in _unsaved
        text = say(("Held, not sent" if first else "Already held, not sent") + f" (#{number}). "
                   + ("You stopped a reply here, so new messages wait. " if on else "")
                   + f"/queue send {number} sends it" + ("; /queue resume lets new messages run again." if on else "."),
                   ("Reținut, netrimis" if first else "Deja reținut, netrimis") + f" (#{number}). "
                   + ("Ai oprit aici un răspuns, așa că mesajele noi așteaptă. " if on else "")
                   + f"/queue send {number} îl trimite" + ("; /queue resume lasă mesajele noi să se trimită." if on else "."))
        return Receipt("held" if first else "already_held", text, ident, number, waiting)
    if state == "dropped":
        return Receipt("dropped", say(f"Message #{number} was dropped. Nothing was sent.",
                                      f"Mesajul #{number} a fost șters. Nu s-a trimis nimic."), ident, number, waiting)
    if state == "sent" and run != RUN:
        return Receipt("unconfirmed", say(
            f"Message #{number} was sent before, and its reply was cut off. It may have had "
            "effects: check the conversation and activity. Nothing was sent again.",
            f"Mesajul #{number} a mai fost trimis, iar răspunsul s-a întrerupt. Se poate să fi avut "
            "efecte: verifică în conversație și în activitate. Nu s-a mai trimis nimic."), ident, number, waiting)
    return Receipt("already_sent", say(f"Message #{number} was already sent. Nothing was sent again.",
                                          f"Mesajul #{number} a fost deja trimis. Nu s-a mai trimis nimic."), ident, number, waiting)


_ROW = "id,session_id,scope,number,state,run"


def _key(request_id: str, text: str) -> str:
    """One send of one text. An edited message keeps its id and is still a new message."""
    return f"{request_id}:{hashlib.sha256(f'{request_id}|{text}'.encode('utf-8', 'surrogatepass')).hexdigest()[:32]}"


def seen(orch: Any, scope: str | None, request_id: str | None, text: str) -> Receipt | None:
    """The receipt this request already got: a retry after a lost answer changes nothing."""
    cp = _store(orch)
    if cp is None or not scope or not request_id:
        return None
    with reading(cp) as conn:
        row = conn.execute(f"SELECT {_ROW} FROM held_inputs WHERE scope=? AND request_id=?",  # nosec B608 - fixed columns
                               (scope, _key(request_id, text))).fetchone()
        return _receipt(conn, row) if row else None


def hold(orch: Any, session: str | None, scope: str | None, text: str, *, agent: str = "", surface: str,
         options: dict | None = None, request_id: str | None = None) -> Receipt:
    """Store *text* instead of running it, once per *request_id*."""
    session = str(session or "")
    cp = _store(orch)
    if cp is None or not session or not scope:
        return Receipt("refused", say("Not sent and not kept: this hub cannot hold messages here.",
                                      "Nu a fost trimis și nu s-a păstrat: hub-ul nu poate reține mesaje aici."))
    if len(text.encode("utf-8", "surrogatepass")) > MAX_BYTES:
        return Receipt("refused", say(
            f"Not sent and not kept: a message that waits can hold {MAX_BYTES // 1024} KB. "
            "Resume the chat (/queue resume), then send it again.",
            f"Nu a fost trimis și nu s-a păstrat: un mesaj care așteaptă poate avea {MAX_BYTES // 1024} KB. "
            "Reia conversația (/queue resume), apoi trimite-l din nou."))
    now, ident = time.time(), uuid.uuid4().hex
    key = _key(request_id, text) if request_id else ident
    try:
        with cp._lock, cp._conn as db:
            db.execute("BEGIN IMMEDIATE")
            known = db.execute(f"SELECT {_ROW} FROM held_inputs WHERE scope=? AND request_id=?",  # nosec B608 - fixed columns
                               (scope, key)).fetchone()
            if known:
                return _receipt(db, known)
            instance = _instance(db, session)
            if instance is None:
                return Receipt("refused", say("Not sent and not kept: this conversation is not saved on the hub.",
                                              "Nu a fost trimis și nu s-a păstrat: conversația aceasta nu este salvată pe hub."))
            waiting = _waiting(db, session, scope)
            if waiting >= MAX_WAITING:
                return Receipt("full", say(
                    f"Not sent and not kept: {waiting} messages already wait in this chat. "
                    "Send or drop one first (/queue lists them).",
                    f"Nu a fost trimis și nu s-a păstrat: aici așteaptă deja {waiting} mesaje. "
                    "Trimite sau șterge întâi unul (/queue le arată)."), waiting=waiting)
            number = db.execute("SELECT COALESCE(MAX(number),0)+1 FROM held_inputs WHERE session_id=? AND scope=?",
                                (session, scope)).fetchone()[0]
            db.execute("INSERT INTO held_inputs VALUES(?,?,?,?,?,?,?,?,?,?,'held','',?,?)",
                       (ident, session, instance, scope, number, key, text, agent,
                        json.dumps(options or {}), surface, now, now))
            db.execute("DELETE FROM held_inputs WHERE session_id=? AND scope=? AND state IN ('done','dropped') "
                       "AND number NOT IN (SELECT number FROM held_inputs WHERE session_id=? AND scope=? AND "
                       "state IN ('done','dropped') ORDER BY number DESC LIMIT ?)",
                       (session, scope, session, scope, MAX_RECEIPTS))
            return _receipt(db, (ident, session, scope, number, "held", ""), first=True)
    except SealUnavailable:
        logger.warning("a held message could not be encrypted, so it was not kept")
        return Receipt("refused", say(
            "Not sent and not kept: your message holds a credential, and the hub could not encrypt "
            "it. Resume the chat (/queue resume), then send it again.",
            "Nu a fost trimis și nu s-a păstrat: mesajul conține o cheie sau o parolă, iar hub-ul nu a putut-o cripta. "
            "Reia conversația (/queue resume), apoi trimite-l din nou."))
    except sqlite3.Error:
        logger.warning("a held message could not be saved", exc_info=True)
        return Receipt("refused", say(
            "Not sent and not kept: the hub could not save it. Copy your text, "
            "check the hub's disk, then send it again.",
            "Nu a fost trimis și nu s-a păstrat: hub-ul nu l-a putut salva. Copiază-ți textul, verifică discul hub-ului, "
            "apoi trimite-l din nou."))


def gate(orch: Any, session: str | None, scope: str | None, text: str, *, agent: str = "", surface: str,
         options: dict | None = None, request_id: str | None = None, plain: bool = True) -> Receipt | None:
    """The one question every door asks before it starts a turn: None when *text* may run now,
    else the receipt to answer with. *plain* is False when the message carries something that
    cannot wait here (an attachment, a reviewed source)."""
    if not waits(orch, text):
        return None
    known = seen(orch, scope, request_id, text)
    if known is not None:
        return known
    if not paused(orch, session, scope):
        return None
    if not plain:
        return Receipt("refused", say(
            "Not sent. You stopped a reply here, so new messages wait, and one with an "
            "attachment or a reviewed source cannot. Resume the chat (/queue resume), then send it again.",
            "Nu a fost trimis. Ai oprit aici un răspuns, așa că mesajele noi așteaptă, iar unul cu atașament "
            "sau cu o sursă revăzută nu poate. Reia conversația (/queue resume), apoi trimite-l din nou."))
    return hold(orch, session, scope, text, agent=agent, surface=surface, options=options, request_id=request_id)


def find(orch: Any, session: str | None, scope: str | None, *, ident: str | None = None,
         number: int | None = None) -> dict | None:
    """One stored message of *scope* in this conversation, whatever became of it."""
    cp = _store(orch)
    if cp is None or not scope or (ident is None) == (number is None):
        return None
    key, value = ("id", ident) if ident is not None else ("number", number)
    with reading(cp) as conn:
        row = conn.execute(f"SELECT id,number,text,agent,options,state FROM held_inputs "  # nosec B608 - fixed column names
                               f"WHERE session_id=? AND scope=? AND {key}=?", (str(session or ""), scope, value)).fetchone()
    if row is None:
        return None
    return {"id": row[0], "number": row[1], "text": row[2], "agent": row[3], "options": json.loads(row[4]), "state": row[5]}


def take(orch: Any, session: str | None, scope: str | None, ident: str, *, was: str | None = None) -> Taken | Receipt:
    """Claim a held message for the turn that is about to run it. The caller holds the
    conversation's turn lease, so nothing else runs in between. *was*: the words the send named
    when it arrived; edited while it waited for the lease (H193), the message stays unsent."""
    session = str(session or "")
    cp = _store(orch)
    gone = Receipt("unknown", say("There is no such waiting message in this chat. Nothing was sent.",
                                  "Niciun astfel de mesaj nu așteaptă aici. Nu s-a trimis nimic."))
    if cp is None or not scope:
        return gone
    with cp._lock, cp._conn as db:
        db.execute("BEGIN IMMEDIATE")
        waits_as = db.execute("SELECT number,text FROM held_inputs WHERE id=? AND session_id=? AND scope=? AND state='held'",
                              (ident, session, scope)).fetchone()
        if waits_as is not None and unopened(waits_as[1]):          # H495: not the words that were written
            return Receipt("refused", say(
                f"Message #{waits_as[0]} was not sent: it holds a credential that was encrypted with "
                f"a key this hub no longer has. Drop it (/queue drop {waits_as[0]}) and write it again.",
                f"Mesajul #{waits_as[0]} nu a fost trimis: conține o cheie sau o parolă criptată cu "
                f"o cheie pe care hub-ul nu o mai are. Șterge-l (/queue drop {waits_as[0]}) și scrie-l din nou."),
                           ident, waits_as[0], _waiting(db, session, scope))
        if waits_as is not None and was is not None and waits_as[1] != was:
            return Receipt("changed", f"Message #{waits_as[0]} was not sent: its words were changed meanwhile. It still waits "
                           f"with the new ones: /queue send {waits_as[0]} sends it.",
                           ident, waits_as[0], _waiting(db, session, scope))
        won = db.execute("UPDATE held_inputs SET state='sent', run=?, changed_at=? WHERE id=? AND session_id=? "
                         "AND scope=? AND state='held'", (RUN, time.time(), ident, session, scope)).rowcount == 1
        row = db.execute(f"SELECT {_ROW},text,agent,options FROM held_inputs WHERE id=? AND session_id=? AND scope=?",  # nosec B608 - fixed columns
                         (ident, session, scope)).fetchone()
        if row is None:
            return gone
        if not won:
            return _receipt(db, row[:6])
    return Taken(row[0], row[3], row[6], row[7], json.loads(row[8]))


def _settle(orch: Any, ident: str, ended: bool) -> None:
    cp = _store(orch)
    if cp is None:
        return
    try:
        with cp._lock, cp._conn as db:
            # Its words are in the conversation now. A cut-off one keeps them until it is dropped.
            db.execute("UPDATE held_inputs SET state='done', text='', changed_at=? WHERE id=? AND state='sent'"
                       if ended else "UPDATE held_inputs SET run='', changed_at=? WHERE id=? AND state='sent'",
                       (time.time(), ident))
    except sqlite3.Error:
        logger.warning("the end of a sent message could not be saved; it reads as unconfirmed after a restart",
                       exc_info=True)


def drop(orch: Any, session: str | None, scope: str | None, ident: str) -> Receipt:
    """Remove a waiting or an unconfirmed message; one that is being answered stays."""
    session = str(session or "")
    cp = _store(orch)
    if cp is None or not scope:
        return Receipt("unknown", say("There is no such waiting message in this chat.",
                                      "Niciun astfel de mesaj nu așteaptă aici."))
    with cp._lock, cp._conn as db:
        db.execute("BEGIN IMMEDIATE")
        done = db.execute("UPDATE held_inputs SET state='dropped', text='', changed_at=? WHERE id=? AND session_id=? "
                          "AND scope=? AND (state='held' OR (state='sent' AND run<>?))",
                          (time.time(), ident, session, scope, RUN)).rowcount == 1
        row = db.execute(f"SELECT {_ROW} FROM held_inputs WHERE id=? AND session_id=? AND scope=?",  # nosec B608 - fixed columns
                         (ident, session, scope)).fetchone()
        if row is None:
            return Receipt("unknown", say("There is no such waiting message in this chat.",
                                      "Niciun astfel de mesaj nu așteaptă aici."))
        found = _receipt(db, row)
    if not done:
        return found
    return Receipt("dropped", say(
        f"Dropped message #{found.number}. It was not sent" + (" again." if row[5] else "."),
        f"Am șters mesajul #{found.number}. Nu a" + (" mai fost trimis." if row[5] else " fost trimis.")), ident, found.number, found.waiting)


def edit(orch: Any, session: str | None, scope: str | None, ident: str, text: str, *, was: str) -> Receipt:
    """H193: new words for a message that still waits. *was* is what the person saw when they
    changed it: a message that reads otherwise by now, or that was sent or dropped, keeps its own.
    Its number, agent and options stay; a send that names the old words is then refused."""
    session = str(session or "")
    cp = _store(orch)
    gone = Receipt("unknown", say("There is no such waiting message in this chat. Nothing was changed.",
                                  "Niciun astfel de mesaj nu așteaptă aici. Nu s-a schimbat nimic."))
    if cp is None or not scope:
        return gone
    if not text.strip() or not waits(orch, text):
        return Receipt("refused", say("A command does not wait; send it on its own. Nothing was changed.",
                                      "O comandă nu așteaptă; trimite-o singură. Nu s-a schimbat nimic.") if text.strip()
                       else say("A message needs words. Nothing was changed.",
                                "Un mesaj are nevoie de cuvinte. Nu s-a schimbat nimic."))
    if len(text.encode("utf-8", "surrogatepass")) > MAX_BYTES:
        return Receipt("refused", say(
            f"Nothing was changed: a message that waits can hold {MAX_BYTES // 1024} KB.",
            f"Nu s-a schimbat nimic: un mesaj care așteaptă poate avea {MAX_BYTES // 1024} KB."))
    try:
        with cp._lock, cp._conn as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(f"SELECT {_ROW},text FROM held_inputs WHERE id=? AND session_id=? AND scope=?",  # nosec B608 - fixed columns
                             (ident, session, scope)).fetchone()
            if row is None:
                return gone
            if row[4] != "held":
                return _receipt(db, row[:6])
            number, waiting = row[3], _waiting(db, session, scope)
            if row[6] not in (was, text):
                return Receipt("changed", say(
                    f"Message #{number} was changed somewhere else meanwhile, so it was left as it "
                    "is. Look at it (/queue), then change it again.",
                    f"Mesajul #{number} a fost schimbat între timp din altă parte, așa că a rămas cum este. "
                    "Uită-te la el (/queue), apoi schimbă-l din nou."), ident, number, waiting)
            db.execute("UPDATE held_inputs SET text=?, changed_at=? WHERE id=?", (text, time.time(), ident))
            return Receipt("edited", say(
                f"Changed message #{number}. It still waits: /queue send {number} sends it.",
                f"Am schimbat mesajul #{number}. Încă așteaptă: /queue send {number} îl trimite."), ident, number, waiting)
    except SealUnavailable:
        logger.warning("new words for a held message could not be encrypted, so they were not kept")
        return Receipt("refused", say(
            "Nothing was changed: the new words hold a credential, and the hub could not encrypt it.",
            "Nu s-a schimbat nimic: textul nou conține o cheie sau o parolă, iar hub-ul nu a putut-o cripta."))
    except sqlite3.Error:
        logger.warning("new words for a held message could not be saved", exc_info=True)
        return Receipt("refused", say(
            "Nothing was changed: the hub could not save it. Copy your text, "
            "check the hub's disk, then try again.",
            "Nu s-a schimbat nimic: hub-ul nu l-a putut salva. Copiază-ți textul, verifică discul hub-ului, "
            "apoi încearcă din nou."))


def listing(orch: Any, session: str | None, scope: str | None) -> dict:
    """What a window shows: whether the chat is paused, and every message that waits or whose
    end is not known, in the order it was written."""
    session = str(session or "")
    out = {"paused": paused(orch, session, scope), "items": []}
    cp = _store(orch)
    if cp is None or not scope:
        return out
    with reading(cp) as conn:
        rows = conn.execute(
            "SELECT id,number,text,agent,surface,state,created_at FROM held_inputs WHERE session_id=? AND scope=? "
            "AND (state='held' OR (state='sent' AND run<>?)) ORDER BY number", (session, scope, RUN)).fetchall()
    out["items"] = [{"id": r[0], "number": r[1], "text": r[2], "agent": r[3], "surface": r[4],
                     "state": "held" if r[5] == "held" else "unconfirmed", "created_at": r[6]} for r in rows]
    return out


def private_to_hub(agent: str, surface: str) -> bool:
    """Whether a message for *agent* stays in Nerva's own windows: a strictly local agent's
    words are neither shown nor sent from a chat that goes through someone else's servers."""
    from .llm.hybrid_router import LOCAL_ONLY_AGENTS

    return agent in LOCAL_ONLY_AGENTS and surface not in {"web", "cli", "voice"}


class Entry:
    """One message at a door, from its arrival to the end of its turn.

    A door calls :meth:`early` before it waits for the conversation's lease (a message in a
    paused chat is answered at once), :meth:`admit` once it holds it, and runs the turn inside
    :meth:`running`. ``text``, ``agent`` and ``options`` are then what to run: those of the
    held message when this one is a ``/queue send N``, or names one (*ident*)."""

    def __init__(self, orch: Any, scope: str | None, text: str, *, surface: str, agent: str = "",
                 options: dict | None = None, request_id: str | None = None, plain: bool = True,
                 ident: str | None = None, arrived: float | None = None) -> None:
        self.orch, self.scope, self.surface = orch, scope, surface
        self.text, self.agent, self.options = text, agent, options or {}
        self.request_id, self.plain, self.ident, self.arrived = request_id, plain, ident, arrived
        words = queue_words(text)
        self.number = number_in(words[1]) if words and words[0] == "send" else None
        self.taken: Taken | None = None
        self.begun = False

    def _new(self, session: str | None) -> Receipt | None:
        return gate(self.orch, session, self.scope, self.text, agent=self.agent, surface=self.surface,
                    options=self.options, request_id=self.request_id, plain=self.plain)

    def early(self, session: str | None) -> Receipt | None:
        return None if self.ident or self.number is not None else self._new(session)

    def admit(self, session: str | None) -> Receipt | None:
        """None when the turn may run now; the conversation's lease is held."""
        ident = self.ident
        if self.number is not None and self.scope == OWNER:
            found = find(self.orch, session, self.scope, number=self.number)
            if found is None:
                return None                     # the command itself answers that there is none
            if private_to_hub(found["agent"], self.surface):
                return Receipt("refused", say(
                    f"Message #{self.number} is for {found['agent']}, which answers only in "
                    "Nerva's own window or terminal. It still waits there.",
                    f"Mesajul #{self.number} este pentru {found['agent']}, care răspunde doar în "
                    "fereastra sau în terminalul Nervei. Încă așteaptă acolo."), found["id"], self.number)
            ident = found["id"]
        if ident is not None and (kept := self._elsewhere(session, ident)) is not None:
            return kept
        if ident is None:
            if (self.arrived is not None and self.arrived < _stopped_at.get(str(session or ""), 0.0)
                    and waits(self.orch, self.text)):
                pause(self.orch, session, self.scope, surface=self.surface)
            return self._new(session)
        taken = take(self.orch, session, self.scope, ident, was=self.text if self.ident else None)
        if isinstance(taken, Receipt):
            return taken
        self.taken = taken
        self.text, self.agent, self.options = taken.text, taken.agent, taken.options
        return None

    def _elsewhere(self, session: str | None, ident: str) -> Receipt | None:
        """H085: a message that waits is not taken while its conversation is at another hub, which
        would refuse it: it would be marked as sent, and its words gone."""
        moves = getattr(self.orch, "session_moves", None)
        said = moves.refusal(session) if moves is not None else ""
        found = find(self.orch, session, self.scope, ident=ident) if said else None
        if found is None or found["state"] != "held":
            return None
        return Receipt("refused", f"{said} Message #{found['number']} still waits here.", ident, found["number"])

    async def note_sent(self, session: str | None) -> None:
        """Called last before the turn's own work: from here on it may have had effects. Only
        now does sending the last one that waited end the pause; one that never began does not."""
        if self.taken is not None:
            await record(self.orch, "chat.held.send", session=session, surface=self.surface, number=self.taken.number)
        self.begun = True
        if self.taken is not None:
            try:
                went_on(self.orch, session, self.scope)
            except sqlite3.Error:
                logger.warning("the pause of a chat could not be lifted; /queue resume lifts it", exc_info=True)

    def give_back(self) -> None:
        """A Stop or a lost client that came between the claim and the turn's own work: nothing
        of the message ran, so it waits again."""
        taken, cp = self.taken, _store(self.orch)
        if taken is None or self.begun or cp is None:
            return
        self.taken = None
        try:
            with cp._lock, cp._conn as db:
                db.execute("UPDATE held_inputs SET state='held', run='', changed_at=? WHERE id=? AND state='sent'",
                           (time.time(), taken.id))
        except sqlite3.Error:
            logger.warning("a message that did not run could not be put back; it reads as unconfirmed after a restart",
                           exc_info=True)

    @contextmanager
    def running(self) -> Iterator[None]:
        """Around the turn. One that finished, failed or was stopped here ended; one that was
        cut off (the hub stopping, a lost client) stays unconfirmed; one that never began waits
        again (:meth:`give_back`, also called by a door that ends before it gets here)."""
        ended = False
        try:
            yield
            ended = True
        except Exception:
            ended = True
            raise
        finally:
            self.give_back()
            if self.taken is not None:
                _settle(self.orch, self.taken.id, ended)


def stopped_now(session: str | None, arrived: float | None) -> None:
    """A ``/stop`` typed in this chat at *arrived* (``perf_counter``; now when unknown)."""
    if len(_stopped_at) >= 256:
        _stopped_at.pop(next(iter(_stopped_at)))
    _stopped_at[str(session or "")] = time.perf_counter() if arrived is None else arrived


# ── the audit chain ──────────────────────────────────────────────────────────


async def record(orch: Any, action: str, *, session: str | None, surface: str, **details: Any) -> None:
    """Write a stop, a resume, a send, an edit or a drop to the signed intent log: which door, with the
    origin its actions carry, never what the message says. A log that cannot be written never
    keeps a turn from being stopped."""
    import asyncio

    from .action_origin import origin_for_channel

    log = getattr(getattr(orch, "intent_log", None), "record", None)
    if not callable(log):
        return
    try:
        await asyncio.to_thread(log, actor=surface, action=action, why="asked for by the person in this chat",
                                cause=f"session:{session or ''}",
                                metadata={"surface": surface, "session_id": str(session or ""),
                                          "origin": origin_for_channel(surface), **details})
    except Exception:
        logger.warning("%s could not be recorded in the audit log", action, exc_info=True)
