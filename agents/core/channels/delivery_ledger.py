"""delivery_ledger.py — a durable receipt for every outbound reply, and the chats that are gone (H081).

Before this, a reply was fire-and-forget: ``ChannelManager.send`` returned a bool the
orchestrator never read, so a reply lost to an outage, a revoked bot or a crash left no
trace anywhere, while the audit log said a reply had been produced. Now every send through
the manager writes one row and moves it through honest checkpoints:

    pending      the row exists; nothing has been handed to the platform yet
    attempting   written immediately before the platform call
    sent         the platform acknowledged every part
    failed       the platform refused it, or it never left (connection refused, no chat id)
    partial      the platform took some parts and refused the rest
    unknown      the call may or may not have reached the platform (a read timeout, a crash
                 between "attempting" and the answer); not sent again while this process runs
    skipped      not sent because the target is registered dead, or a duplicate of a
                 delivery that already went out (``delivery_key``)

**A reply that was cut off is sent again after the restart.** At startup,
:meth:`ReliabilityStore.recover` closes the rows a dead process left open: ``pending``
becomes ``failed`` (provably never sent) and ``attempting`` becomes ``unknown`` (it may
have arrived). When the row is a *reply* (a message of a chat's turn, or one the hub made for
a chat by itself, such as a loop's answer), its text was kept beside the row in ``outbox``, and
:mod:`.redelivery` sends that text again once the channel works: a ``pending`` one as it was,
one that may have arrived with a line that says it may be a duplicate. Without a restart only
a failure in :data:`TRANSIENT` is sent again. The turn is never run again.

``outbox`` holds the text encrypted with the hub's at-rest key, for ``REPLY_KEEP_S`` at most.
It is deleted with the write that settles the row as sent, when the platform refused the
message for good, after ``MAX_ATTEMPTS`` tries, when the chat's conversation is deleted, and it
is left out of a backup. Without the key the reply is still sent, but nothing is kept.

**Every row has a key** (``turn_key``). A second send with the same key is suppressed while an
earlier one is sent, in flight or unknown; it may try again only after a definite failure, at
most ``MAX_ATTEMPTS`` times within the 24-hour key window. A caller that passes its own
``delivery_key`` gets more: it must use ``attempting_checked()`` and withhold transport on a
failed claim, while a message with an automatic key (``auto``) goes out even when the ledger
cannot be written. Callers with their own key are the restart notice, Telegram attachments (per
chat, turn and file) and governed ``channel.reply`` tasks, whose key ``ChannelReplyBroker``
derives from the queue task, so the worker running the same task again (also after a restart)
is recognised. A governed reply a dead hub was still delivering is not run again on that
window, and its text is never kept here: at the next start ``channel_reply.recover_interrupted``
reads its rows whatever their age (:meth:`ReliabilityStore.key_states`).

**No message bodies in a receipt.** A row keeps the channel, the target (the chat id the reply
was addressed to: the same identity ``channel_inbox`` already keeps), the length, the key and
the failure kind, nothing derived from the text (``GET /api/channels/deliveries``, admin).

**Which process left a row open.** Each process has a random boot id. At startup a row in
``pending``/``attempting`` from another boot is closed when its pid is gone, when its pid is
this very process (a container restarts the hub as the same PID every time) or a program that
started later (a reboot), or when it has not moved for ``STALE_OPEN_S``; a row of another live
process (a second hub on the same data root) is left to that process. The running hub looks
again with every sweep of :mod:`.redelivery`, so what it had to leave at startup is not lost.

What has a receipt: every ``send`` of a channel adapter, whoever calls it (``ChannelManager``
or the adapter directly), a reply Telegram shows while it is written (one row from its first
frame to its final text), a file, decision cards, and the manager's approval and prompt cards.
Owner-once and reusable-consent cards and the prompt for a rejection's reason are kept by what
offered them, under its own single-use id, and have none here. A
scheduled job's message has its receipt with the job instead (``autonomy.jobs_delivery``), and
the owner decides there about an uncertain one. Prompt cards retain their native
acknowledgment as the return value; supplied idempotency keys are refused for them because
the ledger cannot recover a native receipt for a duplicate.

**Dead targets.** A chat the platform says is gone for good — Telegram's 403 (bot blocked,
kicked, user deactivated) or a chat-level "chat not found" — is registered, and later sends
to it are skipped instead of retried on every job tick. A thread-level not-found (a deleted
forum topic) is never recorded. The flag heals by itself: a later successful send, or a new
inbound message from that chat, clears it; the owner can clear it too.

Retention: seven days for ordinary receipts. Up to 500 recent non-skipped keyed
attempts are protected for the 24-hour idempotency window, in addition to the
ordinary 500-row pruning allowance, open rows and rows whose text is kept. When protected
capacity is full, new claims under a caller's own key are refused instead of evicting
evidence; an automatic key takes no part in it, so it can never silence a chat.

Shape adapted from Hermes ``gateway/delivery_ledger.py`` and ``gateway/dead_targets.py``
(MIT, reference only).
"""

from __future__ import annotations

import contextlib
import contextvars
import logging
import os
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agents.core.security.store_seal import SealedConnection

from .unbegun import KEEP_MAX, KEEP_S, MAX_STARTS

logger = logging.getLogger("jarvis.channels.delivery")

MAX_ATTEMPTS = 3
#: A delivery_key is matched against rows this recent.
IDEMPOTENCY_WINDOW_S = 24 * 3600
RETENTION_S = 7 * 24 * 3600
MAX_ROWS = 500
#: Never evict recent keyed evidence to make room for another keyed send.
MAX_PROTECTED_KEYED_ROWS = MAX_ROWS
MAX_TARGET = 128
#: How long the text of a reply that did not arrive is kept, and of how many at once.
REPLY_KEEP_S = 24 * 3600
MAX_KEPT_REPLIES = 500
#: H683: which messages one reply is made of, and whom it answered, for as long as Telegram lets a
#: bot delete a message, and of how many messages at once.
SENT_KEEP_S = 48 * 3600
MAX_SENT_MESSAGES = 5000
#: An open row that has not moved for this long belongs to no live send.
STALE_OPEN_S = 3600
# WAL promotion can report BUSY immediately during concurrent first opens, even
# with the connection's normal ten-second busy timeout. Bound this one startup
# operation to three one-second attempts plus short pauses.
WAL_STARTUP_ATTEMPTS = 3
WAL_STARTUP_BUSY_TIMEOUT_MS = 1000
WAL_STARTUP_PAUSE_S = 0.05

STATE_PENDING = "pending"
STATE_ATTEMPTING = "attempting"
STATE_SENT = "sent"
STATE_FAILED = "failed"
STATE_PARTIAL = "partial"
STATE_UNKNOWN = "unknown"
STATE_SKIPPED = "skipped"
STATES = (STATE_PENDING, STATE_ATTEMPTING, STATE_SENT, STATE_FAILED, STATE_PARTIAL,
          STATE_UNKNOWN, STATE_SKIPPED)
#: States a delivery_key may not send over again (sent, in flight, or maybe delivered).
_BLOCKING = (STATE_PENDING, STATE_ATTEMPTING, STATE_SENT, STATE_PARTIAL, STATE_UNKNOWN)

#: Failures that prove nothing arrived and that pass by themselves, and how long to wait before
#: the kept reply is tried again. Only these are sent again without a restart. A refused key
#: (``unauthorized``, ``not_found``) passes when the channel works again with a good one.
TRANSIENT = {"not_connected": 15.0, "rate_limited": 30.0, "unauthorized": 15.0, "not_found": 15.0}
#: The platform's last word on this message or this chat: the same text would be refused again.
_FOR_GOOD = frozenset({"forbidden", "chat_not_found", "thread_not_found", "dead_target", "not_sent",
                       "recipient_not_allowed", "copy_unreadable"})

# One id per process: rows another process left open are recovered at startup.
_BOOT = uuid.uuid4().hex


class KeyedDeliveryCapacity(RuntimeError):
    """The bounded ledger cannot admit another keyed delivery safely."""


def valid_delivery_key(value: object) -> bool:
    """None is unkeyed; explicit keys must survive storage byte-for-byte."""
    return value is None or (type(value) is str and 0 < len(value) <= 200
                             and all(32 <= ord(ch) <= 126 for ch in value))


def this_boot() -> str:
    """What tells this process from the one that ran before it."""
    return _BOOT


def _refused_for_good(error: str | None) -> bool:
    return error in _FOR_GOOD or str(error or "").startswith("http_")


def _clip(value: Any, limit: int = MAX_TARGET) -> str:
    text = "".join(ch for ch in str(value if value is not None else "") if 32 <= ord(ch) < 127)
    return text[:limit]


def _pid_alive(pid: int) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    if pid == os.getpid():
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _started_after(pid: int, moment: float) -> bool:
    """Whether the program that has *pid* now surely started after *moment*: another one than
    wrote a row then (a reboot hands the numbers out again). False when nobody can tell."""
    try:
        import psutil

        return psutil.Process(pid).create_time() > moment + 2
    except Exception:  # noqa: BLE001 (psutil missing, or it may not look: the pid stands)
        return False


# ── what an adapter says about a failed send ────────────────────────────────


@dataclass
class SendOutcome:
    """Filled by an adapter while ``ChannelManager.send`` waits on it."""

    kind: str | None = None
    ambiguous: bool = False
    dead: bool = False
    partial: bool = False
    fatal: str | None = None
    #: How long the platform asked to wait (429).
    retry_after: float | None = None
    #: H090: the closed kind (``send_result.KINDS``) when *kind* alone does not say it.
    family: str | None = None
    #: The platform's ids of the messages it confirmed.
    message_ids: list[int] = field(default_factory=list)
    #: The common resend rule (``ChannelAdapter.with_retry``): when this message was first tried,
    #: how often it went again, and whether its failure is final.
    first_try: float | None = None
    resends: int = 0
    settled: bool = False

    def forget_failure(self) -> None:
        """A new try begins: only what it says counts. What already arrived stays noted."""
        self.kind = self.family = self.fatal = self.retry_after = None
        self.dead = self.settled = False


_OUTCOME: contextvars.ContextVar[SendOutcome | None] = contextvars.ContextVar(
    "channel-send-outcome", default=None)

_DEAD_400_PHRASES = ("chat not found", "user is deactivated", "group chat was deleted",
                     "chat was deleted", "peer_id_invalid")
_THREAD_PHRASES = ("thread not found", "topic", "message to reply not found",
                   "message to be replied not found")


def classify_send_failure(*, status: int | None = None, description: str = "",
                          exc: BaseException | None = None) -> SendOutcome:
    """What a failed platform send means for the ledger and the dead-target registry."""
    text = str(description or "").lower()
    if exc is not None and status is None:
        try:
            import httpx
        except ImportError:  # pragma: no cover
            httpx = None
        if httpx is not None and isinstance(exc, httpx.HTTPStatusError):
            status = exc.response.status_code
            try:
                body = exc.response.json()
                text = str(body.get("description") or "").lower() if isinstance(body, dict) else ""
            except Exception:
                text = ""
        elif httpx is not None and isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout,
                                                    httpx.PoolTimeout, httpx.ProxyError)):
            return SendOutcome(kind="not_connected")
        elif httpx is not None and isinstance(exc, httpx.RequestError):
            # Decoding and redirect errors also follow a request that may have
            # reached the platform. Only the pre-connect cases above are safe.
            return SendOutcome(kind="no_answer", ambiguous=True)
        elif isinstance(exc, (TimeoutError, ConnectionResetError)):
            return SendOutcome(kind="no_answer", ambiguous=True)
        else:
            return SendOutcome(kind="error")
    if status is None:
        return SendOutcome(kind="error")
    if status == 401:
        return SendOutcome(kind="unauthorized", fatal="unauthorized")
    if status == 404 and "chat" not in text:
        return SendOutcome(kind="not_found", fatal="not_found")
    if status == 403:
        return SendOutcome(kind="forbidden", dead=True)
    if status in (400, 404) and any(p in text for p in ("message thread not found", "topic_closed", "topic_deleted")):
        return SendOutcome(kind="thread_not_found")       # the chat lives; its topic does not
    if status in (400, 404) and any(p in text for p in _DEAD_400_PHRASES):
        if any(p in text for p in _THREAD_PHRASES):
            return SendOutcome(kind="thread_not_found")
        return SendOutcome(kind="chat_not_found", dead=True)
    if status == 429:
        return SendOutcome(kind="rate_limited", retry_after=_asked_wait(exc))
    if 500 <= status <= 599:
        # The platform failed while handling it; it may have stored the message.
        return SendOutcome(kind="server_error", ambiguous=True)
    return SendOutcome(kind=f"http_{int(status)}", family=_family_of_refusal(text))


def _family_of_refusal(text: str) -> str | None:
    """H090: what a refused request was refused for, when the platform's words say it."""
    if "too long" in text or "too big" in text or "too large" in text:
        return "too_long"
    return None


def _asked_wait(exc: BaseException | None) -> float | None:
    from .reconnect import classify_exception

    return classify_exception(exc).retry_after if exc is not None else None


def note_send_failure(*, status: int | None = None, description: str = "",
                      exc: BaseException | None = None, partial: bool = False,
                      channel_level: bool = False) -> None:
    """An adapter's report of why a send failed; a no-op outside ``ChannelManager.send``.
    ``channel_level``: the channel has one configured destination, so a
    refusal is the channel's credential, never a dead chat."""
    outcome = _OUTCOME.get()
    if outcome is None:
        return
    try:
        found = classify_send_failure(status=status, description=description, exc=exc)
    except Exception:
        found = SendOutcome(kind="error")
    if channel_level and found.dead:
        found.dead, found.fatal = False, found.kind
    outcome.kind, outcome.family = found.kind, found.family
    outcome.ambiguous = outcome.ambiguous or found.ambiguous
    outcome.dead = found.dead
    outcome.fatal = found.fatal or outcome.fatal
    outcome.retry_after = found.retry_after
    outcome.partial = outcome.partial or partial


def note_partial() -> None:
    outcome = _OUTCOME.get()
    if outcome is not None:
        outcome.partial = True


def note_unconfirmed_ack() -> None:
    """A 2xx transport response lacked proof that the platform accepted the send.

    The adapter must return False after this note. Earlier accepted parts remain
    partial; an otherwise unconfirmed send becomes unknown, never retryable.
    """
    outcome = _OUTCOME.get()
    if outcome is not None:
        outcome.kind, outcome.family = "missing_ack", None
        outcome.ambiguous = True


def note_message_id(message_id: int) -> None:
    """The platform confirmed a message under this id."""
    outcome = _OUTCOME.get()
    if outcome is not None and message_id not in outcome.message_ids:
        outcome.message_ids.append(message_id)


def watched() -> bool:
    """Whether a caller already records the send this code runs in."""
    return _OUTCOME.get() is not None


def current_outcome() -> SendOutcome | None:
    """What the caller of this send is watching, or None when nobody is."""
    return _OUTCOME.get()


def begin_outcome() -> tuple[SendOutcome, contextvars.Token]:
    outcome = SendOutcome()
    return outcome, _OUTCOME.set(outcome)


@contextlib.contextmanager
def outcome_scope():
    """The outcome the caller already watches, or one of its own when nobody does."""
    current = _OUTCOME.get()
    if current is not None:
        yield current
        return
    outcome, token = begin_outcome()
    try:
        yield outcome
    finally:
        end_outcome(token)


def end_outcome(token: contextvars.Token) -> None:
    try:
        _OUTCOME.reset(token)
    except ValueError:  # pragma: no cover - reset from another context
        _OUTCOME.set(None)


# ── the store ───────────────────────────────────────────────────────────────


class ReliabilityStore:
    """One SQLite file for the delivery ledger, dead targets and inbound cursors."""

    def __init__(self, path: str | Path | None = None) -> None:
        if path is None:
            from agents.core.paths import data_path
            path = data_path("channel_reliability.db")
        self.path = Path(path)
        self._lock = threading.RLock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False, timeout=10,
                                     factory=SealedConnection)
        try:
            with contextlib.suppress(OSError):
                os.chmod(self.path, 0o600)
            with self._lock, self._conn:
                self._configure_wal()
                self._conn.execute("PRAGMA secure_delete=ON")   # a kept text that is deleted is zeroed
                self._conn.execute(
                    "CREATE TABLE IF NOT EXISTS deliveries (id TEXT PRIMARY KEY, channel TEXT NOT NULL, "
                    "target TEXT NOT NULL, key TEXT, state TEXT NOT NULL, attempt INTEGER NOT NULL, "
                    "error TEXT, chars INTEGER NOT NULL, pid INTEGER NOT NULL, "
                    "boot TEXT NOT NULL, created REAL NOT NULL, updated REAL NOT NULL)")
                self._conn.execute("CREATE INDEX IF NOT EXISTS deliveries_key ON deliveries(key)")
                columns = {row[1] for row in self._conn.execute("PRAGMA table_info(deliveries)")}
                if "auto" not in columns:     # 1: the key is the hub's own, not a caller's claim
                    self._conn.execute("BEGIN IMMEDIATE")    # another program may be adding it just now
                    if "auto" not in {row[1] for row in self._conn.execute("PRAGMA table_info(deliveries)")}:
                        self._conn.execute("ALTER TABLE deliveries ADD COLUMN auto INTEGER NOT NULL DEFAULT 0")
                # ready: may be sent again (from retry_at on). uncertain: an earlier try may have
                # arrived; once set it stays, so every later copy says so.
                self._conn.execute(
                    "CREATE TABLE IF NOT EXISTS outbox (id TEXT PRIMARY KEY, body BLOB NOT NULL, route TEXT, "
                    "uncertain INTEGER NOT NULL DEFAULT 0, ready INTEGER NOT NULL DEFAULT 0, "
                    "retry_at REAL NOT NULL DEFAULT 0, created REAL NOT NULL)")
                self._conn.execute(
                    "CREATE TABLE IF NOT EXISTS dead_targets (channel TEXT NOT NULL, target TEXT NOT NULL, "
                    "reason TEXT NOT NULL, marked REAL NOT NULL, PRIMARY KEY (channel, target))")
                self._conn.execute(
                    "CREATE TABLE IF NOT EXISTS cursors (name TEXT PRIMARY KEY, value TEXT NOT NULL, "
                    "updated REAL NOT NULL)")
                # H683: asker is the person a reply answered; NULL for a message nobody asked for.
                self._conn.execute(
                    "CREATE TABLE IF NOT EXISTS sent_messages (channel TEXT NOT NULL, target TEXT NOT NULL, "
                    "message_id INTEGER NOT NULL, delivery TEXT NOT NULL, asker TEXT, created REAL NOT NULL, "
                    "PRIMARY KEY (channel, target, message_id))")
                # tries: how many starts have read it back (:mod:`.unbegun`).
                self._conn.execute(
                    "CREATE TABLE IF NOT EXISTS unbegun (name TEXT NOT NULL, update_id INTEGER NOT NULL, "
                    "body BLOB NOT NULL, tries INTEGER NOT NULL DEFAULT 0, created REAL NOT NULL, "
                    "PRIMARY KEY (name, update_id))")
        except BaseException:
            with contextlib.suppress(Exception):
                self._conn.close()
            raise

    def _configure_wal(self) -> None:
        self._conn.execute(f"PRAGMA busy_timeout={WAL_STARTUP_BUSY_TIMEOUT_MS}")
        for attempt in range(WAL_STARTUP_ATTEMPTS):
            try:
                self._conn.execute("PRAGMA journal_mode=WAL")
                break
            except sqlite3.OperationalError as exc:
                code = getattr(exc, "sqlite_errorcode", None)
                locked = type(code) is int and (code & 0xFF) in {
                    sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED,
                }
                if not locked or attempt == WAL_STARTUP_ATTEMPTS - 1:
                    raise
                time.sleep(WAL_STARTUP_PAUSE_S * (attempt + 1))
        self._conn.execute("PRAGMA busy_timeout=10000")

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ── deliveries ──

    def open_delivery(self, channel: str, target: Any, body: Any, *,
                      key: str | None = None, auto: bool = False, keep: KeptReply | None = None,
                      now: float | None = None) -> Delivery:
        """Atomically claim a key, or write an unkeyed pending row.

        An invalid key or full protected-key quota raises. The caller must not
        dispatch a keyed transport unless this claim and its checked attempt land.
        *auto*: the key is the hub's own, so a failed claim does not withhold the message.
        *keep*: the encrypted reply, written with the row so that no crash comes between them.
        """
        if not valid_delivery_key(key):
            raise ValueError("invalid delivery key")
        now = time.time() if now is None else now
        channel, target = _clip(channel, 32), _clip(target)
        text = str(body if body is not None else "")
        attempt = 1
        with self._lock, self._conn:
            # sqlite3.Connection.__enter__ does not begin a write transaction. The
            # key lookup and insertion must be one cross-process writer claim.
            self._conn.execute("BEGIN IMMEDIATE")
            self._prune(now)
            if key is not None:
                rows = self._conn.execute(
                    "SELECT state FROM deliveries WHERE key=? AND channel=? AND created>=? "
                    "ORDER BY created DESC, rowid DESC", (key, channel, now - IDEMPOTENCY_WINDOW_S)).fetchall()
                states = [r[0] for r in rows if r[0] != STATE_SKIPPED]
                if any(s in _BLOCKING for s in states):
                    duplicate_of_sent = STATE_SENT in states
                    row_id = self._insert(channel, target, key, STATE_SKIPPED, len(states) + 1,
                                          "duplicate", text, now, auto)
                    self._prune(now)
                    return Delivery(self, row_id, send=False, already_sent=duplicate_of_sent)
                if len(states) >= MAX_ATTEMPTS:
                    row_id = self._insert(channel, target, key, STATE_SKIPPED, len(states) + 1,
                                          "attempts_exhausted", text, now, auto)
                    self._prune(now)
                    return Delivery(self, row_id, send=False)
                attempt = len(states) + 1
                # This try replaces the earlier ones, so none of them is sent again beside it.
                self._conn.execute("DELETE FROM outbox WHERE id IN (SELECT id FROM deliveries WHERE key=? "
                                   "AND channel=?)", (key, channel))
            dead = self._conn.execute(
                "SELECT 1 FROM dead_targets WHERE channel=? AND target=?",
                (channel, target),
            ).fetchone() is not None
            if dead:
                row_id = self._insert(channel, target, key, STATE_SKIPPED, attempt, "dead_target",
                                      text, now, auto)
                self._prune(now)
                return Delivery(self, row_id, send=False, dead=True)
            if key is not None and not auto and self._protected_keyed_count(now) >= MAX_PROTECTED_KEYED_ROWS:
                raise KeyedDeliveryCapacity("keyed delivery capacity reached")
            row_id = self._insert(channel, target, key, STATE_PENDING, attempt, None, text, now, auto)
            if keep is not None:
                self._keep(row_id, keep, now)
            self._prune(now)
        return Delivery(self, row_id, send=True)

    def _insert(self, channel, target, key, state, attempt, error, text, now, auto=False) -> str:
        row_id = uuid.uuid4().hex
        self._conn.execute(
            "INSERT INTO deliveries (id, channel, target, key, state, attempt, error, chars, "
            "pid, boot, created, updated, auto) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (row_id, channel, target, key, state, attempt, error, len(text),
             os.getpid(), _BOOT, now, now, int(auto)))
        return row_id

    def _set_state(self, row_id: str, state: str, error: str | None = None,
                   retry_after: float | None = None) -> None:
        now = time.time()
        with self._lock, self._conn:
            self._conn.execute("UPDATE deliveries SET state=?, error=?, updated=? WHERE id=?",
                               (state, _clip(error, 40) if error else None, now, row_id))
            if state not in (STATE_PENDING, STATE_ATTEMPTING):
                self._settle_kept(row_id, state, error, now + (retry_after or TRANSIENT.get(str(error), 0.0)))

    # ── the text of a reply that has not arrived ──

    def _keep(self, row_id: str, reply: KeptReply, now: float) -> None:
        kept = int(self._conn.execute("SELECT COUNT(*) FROM outbox").fetchone()[0])
        if kept >= MAX_KEPT_REPLIES:
            logger.warning("%d replies already wait for delivery; the text of this one is not kept", kept)
            return
        self._conn.execute("INSERT INTO outbox (id, body, route, created) VALUES (?,?,?,?)",
                           (row_id, reply.body, reply.route, now))

    def _settle_kept(self, row_id: str, state: str, error: str | None, retry_at: float) -> None:
        """What the outcome of one try means for the kept text: delete it, or say when it may go."""
        row = self._conn.execute("SELECT attempt FROM deliveries WHERE id=?", (row_id,)).fetchone()
        if (state in (STATE_SENT, STATE_SKIPPED) or row is None or row[0] >= MAX_ATTEMPTS
                or (state in (STATE_FAILED, STATE_PARTIAL) and _refused_for_good(error))):
            self._conn.execute("DELETE FROM outbox WHERE id=?", (row_id,))
            return
        ready = state == STATE_FAILED and error in TRANSIENT
        # "error" is an exception nobody classified: no proof that nothing arrived.
        maybe = state in (STATE_UNKNOWN, STATE_PARTIAL) or error == "error"
        self._conn.execute("UPDATE outbox SET ready=?, retry_at=?, uncertain=MAX(uncertain, ?) WHERE id=?",
                           (int(ready), retry_at, int(maybe), row_id))

    def keep_reply(self, row_id: str, reply: KeptReply, chars: int) -> None:
        """Keep the text of an open row that was started before its text was complete."""
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            self._conn.execute("UPDATE deliveries SET chars=? WHERE id=?", (chars, row_id))
            self._keep(row_id, reply, time.time())

    # ── the messages of a reply, for the person who takes it back (H683) ──

    def note_sent(self, row_id: str, message_ids: list[int], asker: str | None, *,
                  now: float | None = None) -> None:
        now = time.time() if now is None else now
        with self._lock, self._conn:
            self._conn.executemany(
                "INSERT OR IGNORE INTO sent_messages (channel, target, message_id, delivery, asker, created) "
                "SELECT channel, target, ?, id, ?, ? FROM deliveries WHERE id=?",
                [(number, asker, now, row_id) for number in message_ids])
            self._conn.execute("DELETE FROM sent_messages WHERE created < ?", (now - SENT_KEEP_S,))
            self._conn.execute("DELETE FROM sent_messages WHERE rowid NOT IN (SELECT rowid FROM sent_messages "
                               "ORDER BY created DESC, rowid DESC LIMIT ?)", (MAX_SENT_MESSAGES,))

    def sent_reply(self, channel: str, target: Any, message_id: int, *, now: float | None = None) -> SentReply | None:
        """The reply *message_id* is a part of, or None: it is none, or too old to be deleted."""
        now = time.time() if now is None else now
        where = (_clip(channel, 32), _clip(target))
        with self._lock:
            row = self._conn.execute(
                "SELECT delivery, asker FROM sent_messages WHERE channel=? AND target=? AND message_id=? "
                "AND created >= ?", (*where, message_id, now - SENT_KEEP_S)).fetchone()
            parts = [] if row is None else self._conn.execute(
                "SELECT message_id FROM sent_messages WHERE channel=? AND target=? AND delivery=? ORDER BY message_id",
                (*where, row[0])).fetchall()
        return None if row is None else SentReply(row[0], row[1], tuple(number for (number,) in parts))

    def taken_back(self, reply: SentReply, message_ids: list[int]) -> None:
        """These messages of *reply* are deleted. Its kept text goes too: it is not sent again."""
        with self._lock, self._conn:
            self._conn.executemany("DELETE FROM sent_messages WHERE delivery=? AND message_id=?",
                                   [(reply.delivery, number) for number in message_ids])
            self._conn.execute("DELETE FROM outbox WHERE id=?", (reply.delivery,))

    def withdraw(self, row_id: str) -> None:
        """Remove an open row whose message provably never left and is about to go another way."""
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM outbox WHERE id=?", (row_id,))
            self._conn.execute("DELETE FROM deliveries WHERE id=? AND boot=?", (row_id, _BOOT))

    def waiting(self, channel: str, *, now: float | None = None) -> bool:
        """Whether a kept reply on *channel* may be sent again now. Reads only."""
        with self._lock:
            return self._next_waiting(channel, time.time() if now is None else now) is not None

    def _next_waiting(self, channel: str, now: float):
        return self._conn.execute(
            "SELECT o.id, o.body, o.uncertain, d.target FROM outbox o JOIN deliveries d ON d.id=o.id "
            "WHERE d.channel=? AND o.ready=1 AND o.retry_at<=? AND o.created>=? ORDER BY d.created, d.rowid LIMIT 1",
            (_clip(channel, 32), now, now - REPLY_KEEP_S)).fetchone()

    def claim_waiting(self, channel: str, *, now: float | None = None) -> WaitingReply | None:
        """Take the oldest kept reply of *channel* for one more try. The row becomes this
        process's own open row again, in one writer claim, so no other hub takes it too."""
        now = time.time() if now is None else now
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            row = self._next_waiting(channel, now)
            if row is None:
                return None
            self._conn.execute("UPDATE outbox SET ready=0 WHERE id=?", (row[0],))
            self._conn.execute(
                "UPDATE deliveries SET state=?, error=NULL, attempt=attempt+1, pid=?, boot=?, updated=? WHERE id=?",
                (STATE_PENDING, os.getpid(), _BOOT, now, row[0]))
        return WaitingReply(row[0], bytes(row[1]), bool(row[2]), row[3])

    def drop_expired(self, *, now: float | None = None) -> int:
        """Delete the kept texts that are too old to send, and any whose receipt is gone."""
        oldest = (time.time() if now is None else now) - REPLY_KEEP_S
        with self._lock:
            # Asked every few seconds: only a text that has to go takes the write lock.
            if self._conn.execute("SELECT 1 FROM outbox WHERE created < ? OR id NOT IN "
                                  "(SELECT id FROM deliveries) LIMIT 1", (oldest,)).fetchone() is None:
                return 0
            with self._conn:
                return self._conn.execute("DELETE FROM outbox WHERE created < ? OR id NOT IN "
                                          "(SELECT id FROM deliveries)", (oldest,)).rowcount

    def forget_kept(self, routes: list[str]) -> int:
        """Delete the kept texts of these conversations (session ids)."""
        with self._lock, self._conn:
            return sum(self._conn.execute("DELETE FROM outbox WHERE route=?", (route,)).rowcount
                       for route in routes)

    def _set_pending_attempting(self, row_id: str) -> bool:
        """Commit this process's exact pending claim before any transport attempt."""
        with self._lock, self._conn:
            changed = self._conn.execute(
                "UPDATE deliveries SET state=?, updated=? WHERE id=? AND state=? AND pid=? AND boot=?",
                (STATE_ATTEMPTING, time.time(), row_id, STATE_PENDING, os.getpid(), _BOOT),
            ).rowcount
            return changed == 1

    def _protected_keyed_count(self, now: float) -> int:
        return int(self._conn.execute(
            "SELECT COUNT(*) FROM deliveries WHERE key IS NOT NULL AND auto=0 AND "
            "(state IN (?, ?) OR (state != ? AND created >= ?))",
            (STATE_PENDING, STATE_ATTEMPTING, STATE_SKIPPED, now - IDEMPOTENCY_WINDOW_S),
        ).fetchone()[0])

    def _prune(self, now: float) -> None:
        self._conn.execute("DELETE FROM deliveries WHERE updated < ? AND state NOT IN (?, ?)",
                           (now - RETENTION_S, STATE_PENDING, STATE_ATTEMPTING))
        self._conn.execute(
            "DELETE FROM deliveries WHERE id NOT IN (SELECT id FROM deliveries ORDER BY created DESC, rowid DESC "
            "LIMIT ?) AND state NOT IN (?, ?) AND id NOT IN (SELECT id FROM outbox) AND NOT "
            "(key IS NOT NULL AND auto=0 AND state != ? AND created >= ?)",
            (MAX_ROWS, STATE_PENDING, STATE_ATTEMPTING, STATE_SKIPPED,
             now - IDEMPOTENCY_WINDOW_S))

    def key_states(self, key: str) -> tuple[str, ...]:
        """What became of every send under *key* that this ledger still knows, newest first,
        however old. The held-back duplicates (``skipped``) are not sends."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT state FROM deliveries WHERE key=? AND state != ? ORDER BY created DESC, rowid DESC",
                (key, STATE_SKIPPED)).fetchall()
        return tuple(row[0] for row in rows)

    def remembers_since(self, moment: float, *, now: float | None = None) -> bool:
        """Whether a keyed send made after *moment* would still have its row, so that finding
        none means there was none. :meth:`_prune` keeps a keyed row for the idempotency window;
        after that it goes with age, or once :data:`MAX_ROWS` newer rows exist."""
        age = (time.time() if now is None else now) - moment
        if age < IDEMPOTENCY_WINDOW_S:
            return True
        with self._lock:
            rows = int(self._conn.execute("SELECT COUNT(*) FROM deliveries").fetchone()[0])
        return age < RETENTION_S and rows < MAX_ROWS

    def recover(self, *, alive=None) -> dict:
        """Close the rows a dead process left open, and let the replies it did not get through be
        sent again: a ``pending`` row never reached the platform (``failed``), an ``attempting``
        one may have (``unknown``). Sends nothing itself (:mod:`.redelivery` does)."""
        alive = alive or _pid_alive
        counts = {"failed": 0, "unknown": 0}
        waiting, now = 0, time.time()
        self.drop_expired(now=now)
        with self._lock, self._conn:
            rows = self._conn.execute(
                "SELECT id, state, pid, boot, updated FROM deliveries WHERE state IN (?, ?) "
                "OR id IN (SELECT id FROM outbox WHERE ready=0)",
                (STATE_PENDING, STATE_ATTEMPTING)).fetchall()
            for row_id, state, pid, boot, updated in rows:
                if boot == _BOOT:
                    continue
                # Another boot: dead unless a different, live process still owns it. The
                # same pid under another boot is this PID reused (PID 1 in a container).
                if (pid != os.getpid() and now - float(updated or 0) < STALE_OPEN_S
                        and alive(pid) and not _started_after(pid, float(updated or 0))):
                    continue
                if state in (STATE_PENDING, STATE_ATTEMPTING):
                    closed, error = ((STATE_FAILED, "interrupted_before_send") if state == STATE_PENDING
                                     else (STATE_UNKNOWN, "interrupted_during_send"))
                    changed = self._conn.execute(
                        "UPDATE deliveries SET state=?, error=?, updated=? "
                        "WHERE id=? AND state=? AND pid=? AND boot=?",
                        (closed, error, now, row_id, state, pid, boot),
                    ).rowcount
                    if changed != 1:
                        continue
                    counts[closed] += 1
                    self._settle_kept(row_id, closed, error, 0.0)
                waiting += self._conn.execute("UPDATE outbox SET ready=1, retry_at=0 WHERE id=?",
                                              (row_id,)).rowcount
        if counts["failed"] or counts["unknown"]:
            logger.warning("Delivery ledger: %d message(s) interrupted before sending, %d during "
                           "sending (may have arrived)", counts["failed"], counts["unknown"])
        if waiting:
            logger.info("Delivery ledger: %d reply(ies) will be sent again when their channel works", waiting)
        return counts

    def recent(self, limit: int = 50, *, channel: str | None = None,
               states: tuple[str, ...] | None = None) -> list[dict]:
        limit = max(1, min(int(limit or 50), MAX_ROWS))
        query = self._ROWS
        where, args = [], []
        if channel:
            where.append("channel=?")
            args.append(_clip(channel, 32))
        if states:
            where.append(f"state IN ({','.join('?' * len(states))})")
            args.extend(states)
        if where:
            query += " WHERE " + " AND ".join(where)
        query += " ORDER BY created DESC, rowid DESC LIMIT ?"
        args.append(limit)
        with self._lock:
            rows = self._conn.execute(query, args).fetchall()
        return [self._row(r) for r in rows]

    _ROWS = ("SELECT id, channel, target, state, attempt, error, chars, created, updated, "
             "key IS NOT NULL AND auto=0, id IN (SELECT id FROM outbox) FROM deliveries")

    @staticmethod
    def _row(r) -> dict:
        # "keyed": its caller's own key protects it. "kept": its text still waits in the outbox.
        return {"id": r[0], "channel": r[1], "target": r[2], "state": r[3], "attempt": r[4],
                "error": r[5], "chars": r[6], "created": round(r[7], 3), "updated": round(r[8], 3),
                "keyed": bool(r[9]), "kept": bool(r[10])}

    def get(self, row_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(self._ROWS + " WHERE id=?", (row_id,)).fetchone()
        return self._row(row) if row else None

    def stats(self) -> dict:
        with self._lock:
            rows = self._conn.execute("SELECT state, COUNT(*) FROM deliveries GROUP BY state").fetchall()
            dead = int(self._conn.execute("SELECT COUNT(*) FROM dead_targets").fetchone()[0])
        counts = dict.fromkeys(STATES, 0)
        counts.update(dict(rows))
        return {"by_state": counts, "needs_attention": counts[STATE_FAILED] + counts[STATE_PARTIAL]
                + counts[STATE_UNKNOWN], "dead_targets": dead}

    def receipt_snapshot(self, limit: int = 50, *, states: tuple[str, ...] | None = None,
                         dead_limit: int = 200) -> dict:
        """One bounded read version for the owner receipt view across live processes."""
        dead_limit = max(1, min(int(dead_limit), 200))
        with self._lock, self._conn:
            self._conn.execute("BEGIN")
            stats = self.stats()
            deliveries = self.recent(limit, states=states)
            targets = self.dead_targets(limit=dead_limit + 1)
            retention = {
                "window_seconds": IDEMPOTENCY_WINDOW_S,
                "protected_limit": MAX_PROTECTED_KEYED_ROWS,
                "protected_count": self._protected_keyed_count(time.time()),
                "retention_seconds": RETENTION_S,
                "ordinary_row_limit": MAX_ROWS,
            }
            resend = {
                "kept_count": int(self._conn.execute("SELECT COUNT(*) FROM outbox").fetchone()[0]),
                "keep_seconds": REPLY_KEEP_S,
                "max_attempts": MAX_ATTEMPTS,
            }
            return {"stats": stats, "deliveries": deliveries,
                    "dead_targets": targets[:dead_limit],
                    "dead_targets_truncated": len(targets) > dead_limit,
                    "retention": retention, "resend": resend}

    # ── dead targets ──

    def is_dead(self, channel: str, target: Any) -> bool:
        key = (_clip(channel, 32), _clip(target))
        with self._lock:
            return self._conn.execute(
                "SELECT 1 FROM dead_targets WHERE channel=? AND target=?", key,
            ).fetchone() is not None

    def mark_dead(self, channel: str, target: Any, reason: str) -> bool:
        key = (_clip(channel, 32), _clip(target))
        if not key[1]:
            return False
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            new = self._conn.execute(
                "SELECT 1 FROM dead_targets WHERE channel=? AND target=?", key,
            ).fetchone() is None
            self._conn.execute(
                "INSERT OR REPLACE INTO dead_targets (channel, target, reason, marked) VALUES (?,?,?,?)",
                (*key, _clip(reason, 40), time.time()))
        if new:
            logger.info("Delivery: a %s chat is unreachable (%s); later sends to it are skipped "
                        "until it writes again or a send succeeds", key[0], reason)
        return new

    def clear_dead(self, channel: str, target: Any) -> bool:
        key = (_clip(channel, 32), _clip(target))
        with self._lock, self._conn:
            changed = self._conn.execute(
                "DELETE FROM dead_targets WHERE channel=? AND target=?", key,
            ).rowcount
        return changed == 1

    def dead_targets(self, limit: int = 200) -> list[dict]:
        limit = max(1, min(int(limit), 201))
        with self._lock:
            rows = self._conn.execute(
                "SELECT channel, target, reason, marked FROM dead_targets "
                "ORDER BY marked DESC, channel, target LIMIT ?", (limit,),
            ).fetchall()
        return [{"channel": c, "target": t, "reason": r, "marked": round(m, 3)} for c, t, r, m in rows]

    # ── inbound cursors (H116) ──

    def cursor(self, name: str) -> str | None:
        with self._lock:
            row = self._conn.execute("SELECT value FROM cursors WHERE name=?", (name,)).fetchone()
        return row[0] if row else None

    def set_cursor(self, name: str, value: str) -> None:
        with self._lock, self._conn:
            self._conn.execute("INSERT OR REPLACE INTO cursors (name, value, updated) VALUES (?,?,?)",
                               (name, str(value)[:16_384], time.time()))

    def take_update(self, name: str, position: str, update_id: int, body: bytes) -> None:
        """Move the read position past *update_id* and keep its copy, in one write: a crash leaves
        both or neither, so the message is neither lost nor read twice."""
        now = time.time()
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            self._conn.execute("INSERT OR REPLACE INTO cursors (name, value, updated) VALUES (?,?,?)",
                               (name, position, now))
            if int(self._conn.execute("SELECT COUNT(*) FROM unbegun").fetchone()[0]) < KEEP_MAX:
                self._conn.execute("INSERT OR REPLACE INTO unbegun (name, update_id, body, created) VALUES (?,?,?,?)",
                                   (name, update_id, body, now))

    def begun(self, name: str, update_ids: list[int]) -> None:
        """The turns of these updates begin, or none will: they are never read back."""
        with self._lock, self._conn:
            self._conn.executemany("DELETE FROM unbegun WHERE name=? AND update_id=?",
                                   [(name, number) for number in update_ids])

    def left_unbegun(self, name: str, *, but: set[int] | frozenset[int] = frozenset(),
                     now: float | None = None) -> list[tuple[int, bytes]]:
        """What was taken and never begun, oldest first, without the updates *but* (they still wait
        in this process). Each reading counts: :data:`~.unbegun.MAX_STARTS` of them, and it is gone."""
        now = time.time() if now is None else now
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            self._conn.execute("DELETE FROM unbegun WHERE created < ? OR tries >= ?", (now - KEEP_S, MAX_STARTS))
            rows = [row for row in self._conn.execute(
                "SELECT update_id, body FROM unbegun WHERE name=? ORDER BY update_id", (name,)) if row[0] not in but]
            self._conn.executemany("UPDATE unbegun SET tries=tries+1 WHERE name=? AND update_id=?",
                                   [(name, number) for number, _body in rows])
        return rows


@dataclass(frozen=True)
class KeptReply:
    """A reply as ``outbox`` stores it: encrypted, with the session id of its conversation."""

    body: bytes
    route: str | None = None


@dataclass(frozen=True)
class SentReply:
    """The messages one reply is made of, and the sender it answered."""

    delivery: str
    asker: str | None
    message_ids: tuple[int, ...]


@dataclass(frozen=True)
class WaitingReply:
    """A kept reply claimed for one more try. *uncertain*: an earlier try may have arrived."""

    id: str
    body: bytes
    uncertain: bool
    target: str


class Delivery:
    """One send's ledger row; ``attempting_checked`` may raise on store failure."""

    def __init__(self, store: ReliabilityStore | None, row_id: str | None, *,
                 send: bool, already_sent: bool = False, dead: bool = False,
                 sent_note: str | None = None, asker: str | None = None) -> None:
        self.store = store
        self.asker = asker              # whom a reply sent again answered; else the running turn says
        self.id = row_id
        self.send = send
        self.already_sent = already_sent
        self.dead = dead
        self.sent_note = sent_note      # what a "sent" receipt adds, for a reply sent again

    def _set(self, state: str, error: str | None = None, retry_after: float | None = None) -> None:
        if self.store is None or self.id is None:
            return
        try:
            self.store._set_state(self.id, state, error, retry_after)
        except Exception:
            logger.warning("Delivery ledger write failed (%s)", state, exc_info=True)

    def attempting(self) -> None:
        self._set(STATE_ATTEMPTING)

    def attempting_checked(self) -> bool:
        """True only after this pending row becomes attempting durably."""
        return bool(self.send and self.store is not None and self.id is not None
                    and self.store._set_pending_attempting(self.id))

    def arrived(self, message_ids: list[int]) -> None:
        """These messages of it are in the chat, whatever becomes of the rest (H683)."""
        if self.store is None or self.id is None or not message_ids:
            return
        from . import turn_key

        try:
            turn = turn_key.current()
            row = self.store.get(self.id)
            of_turn = (turn is not None and row is not None
                       and (turn.channel, turn.chat) == (row["channel"], row["target"]))
            self.store.note_sent(self.id, message_ids, self.asker or (turn.sender if of_turn else None))
        except Exception:
            logger.warning("Delivery ledger write failed (messages of a reply)", exc_info=True)

    def finished(self, ok: bool, outcome: SendOutcome | None = None, *, card: bool = False) -> str:
        """How it ended. A *card* stays: it is a question, not an answer someone may take back."""
        outcome = outcome or SendOutcome()
        if not card:
            self.arrived(outcome.message_ids)
        if ok:
            state, error = STATE_SENT, self.sent_note
        elif outcome.partial:
            state, error = STATE_PARTIAL, outcome.kind or "partial"
        elif outcome.ambiguous:
            state, error = STATE_UNKNOWN, outcome.kind or "no_answer"
        else:
            state, error = STATE_FAILED, outcome.kind or "not_sent"
        self._set(state, error, outcome.retry_after)
        return state

    def give_up(self, why: str) -> None:
        """Not sent, and never will be: *why* is one of the refusals that end a kept reply."""
        self._set(STATE_FAILED, why)

    def unfinished(self) -> None:
        """What was sent is only the start of a message whose rest never came to be."""
        self._set(STATE_UNKNOWN, "turn_ended")

    def raised(self, exc: BaseException) -> None:
        # The adapter raised mid-send: it may or may not have reached the platform.
        self._set(STATE_UNKNOWN, type(exc).__name__)


def note_target(store: ReliabilityStore | None, channel: str, target: str, ok: bool,
                outcome: SendOutcome) -> None:
    """What one send says about its chat: a delivery lifts the "gone" flag, a refusal sets it."""
    if store is None:
        return
    try:
        if ok:
            store.clear_dead(channel, target)
        elif outcome.dead and target != "default":
            store.mark_dead(channel, target, outcome.kind or "gone")
    except Exception:
        logger.warning("Dead-target registry unavailable", exc_info=True)


_STORE: ReliabilityStore | None = None
_STORE_LOCK = threading.Lock()


def store() -> ReliabilityStore | None:
    """The process store (``<data>/channel_reliability.db``), or None when it cannot open."""
    global _STORE
    with _STORE_LOCK:
        if _STORE is not None and not _STORE.path.exists():
            # The data root was purged under a running hub: start a fresh store.
            with contextlib.suppress(Exception):
                _STORE.close()
            _STORE = None
        if _STORE is None:
            try:
                _STORE = ReliabilityStore()
            except Exception:
                logger.warning("Channel reliability store unavailable", exc_info=True)
                return None
        return _STORE


def set_store(value: ReliabilityStore | None) -> None:
    """Swap the process store (tests; a profile switch)."""
    global _STORE
    with _STORE_LOCK:
        _STORE = value


__all__ = [
    "Delivery", "IDEMPOTENCY_WINDOW_S", "KeptReply", "KeyedDeliveryCapacity", "MAX_ATTEMPTS",
    "MAX_KEPT_REPLIES", "MAX_PROTECTED_KEYED_ROWS", "MAX_ROWS", "REPLY_KEEP_S", "ReliabilityStore",
    "RETENTION_S", "STATES", "SendOutcome", "TRANSIENT", "WaitingReply", "begin_outcome", "classify_send_failure",
    "end_outcome", "outcome_scope", "note_partial", "note_send_failure", "note_target", "note_unconfirmed_ack",
    "set_store", "store",
    "valid_delivery_key", "watched",
]
