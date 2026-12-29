"""H409: signed lifecycle events, sent to addresses that the owner registered.

The outbound half of ``webhooks.py``. An admin registers a subscriber: an address and the
events it hears. From then on each of those events is one signed JSON POST to it::

    {"id": "whd_...", "event": "tool.completed", "occurred_at": "2026-01-02T03:04:05.678Z",
     "data": {"tool": "web_search", "status": "ok"}}

* **What leaves** is the event catalogue's own allowlist (``extensions.events.FIELDS``): names,
  states and ids, never a message, an answer, an argument or a result. The two ``approval.smart.*`` events carry an excerpt of a command, so no
  subscriber hears them unless they were chosen by name. Every text is masked by
  ``scrub_record`` and cut to 200 characters before it is stored, and a body has at most
  :data:`MAX_BODY_BYTES`.
* **The signature** is ``X-Signature-256: sha256=<HMAC-SHA256 of the raw body>``, the form that
  Nerva's own signed inbound hooks and GitHub use. The delivery id and the time are inside the
  signed body, and a repeat has the same body, so a receiver that keeps the ids it has seen acts
  once.
* **Governed egress.** Each request goes through :class:`RequiredEgressHTTPClient` under the
  plugin id :data:`PLUGIN`: only the hosts of the subscribers that are on, the owner's website
  rules, the pinned address check, the egress ledger, and a live kernel ``plugin.egress``
  decision whether or not ``JARVIS_ACTION_KERNEL`` is set. While the emergency stop, a spent
  budget or the approval mode refuses, nothing is sent and no attempt is used: what waits is
  sent afterwards.
* **Retries are bounded**: :data:`MAX_ATTEMPTS` tries in all, on a network fault, 408, 425, 429
  and 5xx, after :data:`BACKOFF_SECONDS` or the receiver's ``Retry-After`` when that is longer
  (at most :data:`MAX_RETRY_AFTER`). A redirect is never followed and is final, like any other
  answer: the signed body goes to the address the owner wrote and nowhere else.
* **Emission never waits.** :meth:`OutboundWebhooks.publish` puts the event in a bounded list in
  memory; the worker masks it, writes one row per subscriber and sends. The rows are on disk, so
  a restart goes on where it was. Each subscriber has its own lane: a dead one delays no other.

The address and the signing secret are stored encrypted with the hub's at-rest key. A list, a
log line and an audit row show the address without its path, and the secret nowhere.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import random
import secrets
import sqlite3
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

logger = logging.getLogger("jarvis.outbound_webhooks")

PLUGIN = "outbound-webhooks"
DB_NAME = "outbound_webhooks.db"
PING = "webhook.ping"

MAX_SUBSCRIBERS = 16
MAX_WAITING = 1000              # deliveries that wait, of all subscribers
MAX_WAITING_EACH = 250          # and of one, so that a dead one leaves room for the others
MAX_IN_MEMORY = 512             # events that no row holds yet
MAX_KEPT = 500                  # finished deliveries that the list still shows
KEEP_SECONDS = 7 * 86400
MAX_URL_CHARS = 2048
MAX_NAME_CHARS = 80
MAX_TEXT_CHARS = 200
MAX_BODY_BYTES = 8 * 1024

MAX_ATTEMPTS = 5
BACKOFF_SECONDS = (5.0, 30.0, 120.0, 600.0)
MAX_RETRY_AFTER = 600.0
RETRY_STATUSES = frozenset({408, 425, 429})
REQUEST_TIMEOUT = 10.0
HOLD_SECONDS = 5.0              # how often a stopped feed looks whether it may go on
TIDY_SECONDS = 3600.0
FAULT_SECONDS = 30.0            # after an error of this hub itself, such as a full disk

#: The plain sentence for each reason a delivery or the feed can show.
REASONS = {
    "delivered": "delivered",
    "redirect": "the address answered with a redirect, which is never followed; add a webhook with the new address",
    "rejected": "the receiver refused it",
    "server_error": "the receiver had a fault",
    "timeout": "no answer in time",
    "unreachable": "the address could not be reached",
    "not_allowed": "a rule of this hub does not allow the address",
    "unreadable": "the stored address or signing secret cannot be read with this hub's key; delete "
                  "the webhook and add it again",
    "expired": "it waited for a week and was given up",
    "interrupted": "the hub stopped during the last try, so the answer is not known",
    "not_running": "the hub is starting or stopping, so nothing is sent now",
    "safe_mode": "the hub runs in safe mode; it sends again after a normal start",
    "emergency_stop": "the emergency stop is on; it sends again when you lift it",
    "plugin_off": "the plugin Outbound webhooks is switched off",
    "governance_unavailable": "the hub cannot check its rules now",
}


class WebhookRefused(ValueError):
    """A request the owner can correct: a stable code and a plain sentence."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


# ── the events ─────────────────────────────────────────────────────────────────

_WORDS = {
    "command.started": "a slash command begins: its name",
    "command.completed": "a slash command ended: its name and status",
    "session.started": "a conversation begins: its id",
    "session.ended": "a conversation ended: its id",
    "tool.completed": "a tool call ended: the tool's name and status",
    "approval.smart.requested": "a command waits for the smart approval: an excerpt of the command",
    "approval.smart.decided": "the smart approval decided: an excerpt of the command, and the answer",
    "message.received": "a message arrives: its channel, conversation and length",
    "turn.completed": "an answer ended: channel, conversation, status and time",
    "session.reset": "a chat moved on to a new conversation: both ids",
    "model.requested": "a language model is asked: which one, and by which agent",
    "model.completed": "a language model answered: which one, and how long it took",
    "model.failed": "a request to a language model failed: which one, and the kind of failure",
    "subagent.started": "a sub-agent begins: its id and agent",
    "subagent.stopped": "a sub-agent ended: its id, status and time",
    "task.claimed": "a card of the board is taken: its id, board and agent",
    "task.completed": "a card of the board is done: its id, board and agent",
    "task.blocked": "a card of the board is blocked: its id, board and agent",
    "approval.waiting": "a request waits for you: its number, kind and agent",
    "job.completed": "a run of a job ended: which job, status and time",
    "context.compacted": "older messages left what the model reads: how many, and how",
    "reaction.changed": "somebody put an emoji on a message, or took one away: which ones",
}


def catalogue() -> dict[str, tuple[str, ...]]:
    """``{event: the fields it carries}``: the shared catalogue, nothing of its own."""
    from .extensions.events import FIELDS

    return dict(FIELDS)


def event_choices() -> list[dict]:
    from .extensions.events import SMART_EVENTS

    return [{"event": name, "about": _WORDS.get(name, name), "fields": list(fields),
             "carries_command_text": name in SMART_EVENTS} for name, fields in catalogue().items()]


def _data(event: str, fields: dict) -> dict:
    """What one event carries: the allowlisted fields, masked, then cut. Raises on a field
    that no such event has."""
    if event == PING:
        return {"message": "a test from Nerva"}
    from .extensions.events import SMART_EVENTS, prepare_smart_event_fields
    from .security.log_redaction import scrub_record

    allowed = catalogue()[event]
    if set(fields) - set(allowed):
        raise ValueError("unknown_event_field")
    if event in SMART_EVENTS:
        fields = prepare_smart_event_fields(event, fields)
    # Masked before it is cut: half a key is no key that a scanner knows.
    clean = scrub_record({name: fields.get(name) for name in allowed})
    out: dict[str, Any] = {}
    for name in allowed:
        value = clean.get(name)
        if isinstance(value, str):
            out[name] = value if len(value) <= MAX_TEXT_CHARS else value[:MAX_TEXT_CHARS - 1] + "…"
        elif value is None or type(value) in (bool, int):
            out[name] = value
        else:
            raise ValueError("invalid_event_field")
    return out


def _body(delivery: str, event: str, at: float, data: dict) -> str:
    when = datetime.fromtimestamp(at, UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    text = json.dumps({"id": delivery, "event": event, "occurred_at": when, "data": data},
                      ensure_ascii=True, separators=(",", ":"))
    if len(text) > MAX_BODY_BYTES:
        raise ValueError("body_too_large")
    return text


# ── what the owner enters ──────────────────────────────────────────────────────

def _printable(text: str) -> bool:
    return all(ch.isprintable() for ch in text)


def checked_name(name: Any, url: str) -> str:
    name = str(name or "").strip()
    if len(name) > MAX_NAME_CHARS or not _printable(name):
        raise WebhookRefused("name", f"a name has at most {MAX_NAME_CHARS} characters, on one line")
    return name or (urlsplit(url).hostname or "")


def checked_events(events: Any) -> list[str]:
    known = catalogue()
    if not isinstance(events, (list, tuple)) or not events or any(type(name) is not str for name in events):
        raise WebhookRefused("events", "choose at least one event: " + ", ".join(known))
    unknown = [name for name in events if name not in known]
    if unknown:
        raise WebhookRefused("events", f"no such event: {unknown[0][:60]!r}; the events are " + ", ".join(known))
    return [name for name in known if name in set(events)]


def checked_url(url: Any) -> str:
    """The address as it is stored. https, or plain http to an address of this computer or the
    local network; a name that leads to a private address is refused when it is looked up."""
    from .http_client import _address_mode
    from .security.ssrf import resolve_and_validate

    url = str(url or "").strip()
    if not url or len(url) > MAX_URL_CHARS or not url.isascii() or not _printable(url) or " " in url or "\\" in url:
        raise WebhookRefused("url", f"enter a web address of at most {MAX_URL_CHARS} ASCII characters")
    try:
        parts = urlsplit(url)
        host, port = (parts.hostname or "").rstrip("."), parts.port
    except ValueError:
        raise WebhookRefused("url", "the address cannot be read") from None
    if parts.scheme not in ("https", "http") or not host or port == 0:
        raise WebhookRefused("url", "the address starts with https:// and names a host")
    if "@" in parts.netloc:
        raise WebhookRefused("url", "the address must not hold a user name or a password; each delivery is signed instead")
    if "#" in url:
        raise WebhookRefused("url", "the address must not have a # part: it is never sent")
    local = _address_mode(host) == "lan"
    if parts.scheme == "http" and not local:
        raise WebhookRefused("url", "http:// is only for an address of this computer or of your network, such as "
                                    "http://192.168.1.20/hook; everything else needs https://")
    if local or host.replace(".", "").isdigit() or ":" in host:
        _ips, error = resolve_and_validate(host, mode="lan" if local else "public")
        if error:
            raise WebhookRefused("url", "this hub does not send to that address")
    if local and _is_this_hub(host, port or (443 if parts.scheme == "https" else 80)):
        raise WebhookRefused("url", "that is this hub itself: each delivery would start new events, without an end")
    return url


def _is_this_hub(host: str, port: int) -> bool:
    import ipaddress

    from .env_config import env_int

    if port != env_int("JARVIS_PORT", 8080):
        return False
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return True             # localhost and its other names; anything else is not "lan"


def shown_url(url: str) -> str:
    """The address without what can be a key in it: many services put one in the path."""
    parts = urlsplit(url)
    rest = parts.path not in ("", "/") or bool(parts.query)
    return f"{parts.scheme}://{parts.netloc}/{'…' if rest else ''}"


# ── the store ──────────────────────────────────────────────────────────────────

_SCHEMA = """
CREATE TABLE IF NOT EXISTS subscribers (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, url TEXT NOT NULL, secret TEXT NOT NULL, events TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1, created_at REAL NOT NULL,
    delivered INTEGER NOT NULL DEFAULT 0, failed INTEGER NOT NULL DEFAULT 0, dropped INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS deliveries (
    id TEXT PRIMARY KEY, subscriber TEXT NOT NULL, event TEXT NOT NULL, body TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'waiting', attempts INTEGER NOT NULL DEFAULT 0, next_at REAL NOT NULL,
    created_at REAL NOT NULL, tried_at REAL, status INTEGER, reason TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS deliveries_due ON deliveries (state, subscriber, next_at);
"""


@dataclass(frozen=True, slots=True)
class Outcome:
    """What one try came to. ``held``: a rule of this hub stopped it before anything was sent."""

    reason: str
    status: int | None = None
    again: bool = False
    after: float = 0.0
    held: bool = False


class SubscriberStore:
    """One SQLite file in the data folder. Every method blocks: the hub calls it off its loop."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None
        self._cipher: Any = None

    def _db(self) -> sqlite3.Connection:
        from .persistence.private_file import harden_private_file
        from .security.store_seal import SealedConnection

        if self._conn is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(self.path, check_same_thread=False, timeout=10.0, isolation_level=None,
                                   factory=SealedConnection)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA secure_delete=ON")
            conn.executescript(_SCHEMA)
            harden_private_file(self.path)
            self._conn = conn
        return self._conn

    @contextlib.contextmanager
    def _write(self):
        with self._lock:
            conn = self._db()
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")

    @property
    def used(self) -> bool:
        """Whether anything was ever registered: a hub without webhooks makes no file for them."""
        return self._conn is not None or self.path.exists()

    def _rows(self, sql: str, *values: Any) -> list[sqlite3.Row]:
        with self._lock:
            return [] if not self.used else self._db().execute(sql, values).fetchall()

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    def _key(self):
        from .paths import data_path
        from .secrets import SecretStore

        if self._cipher is None:
            self._cipher = SecretStore(data_path("security", "secrets.enc"))
        return self._cipher

    def _hide(self, text: str) -> str:
        return self._key().encrypt_value(text)

    def _open(self, text: str) -> str | None:
        try:
            return self._key().decrypt_value(text) or None
        except Exception:  # noqa: BLE001, the key of another hub, or a damaged row: shown as unreadable
            return None

    # ── subscribers ──────────────────────────────────────────────────────────
    def create(self, *, url: Any, events: Any, name: Any = "", now: float) -> tuple[dict, str]:
        """The new subscriber as a list shows it, and its signing secret, this once."""
        url = checked_url(url)
        name, events = checked_name(name, url), checked_events(events)
        ident, key = "whs_" + secrets.token_hex(8), secrets.token_urlsafe(32)
        with self._write() as conn:
            if conn.execute("SELECT COUNT(*) FROM subscribers").fetchone()[0] >= MAX_SUBSCRIBERS:
                raise WebhookRefused("full", f"there are {MAX_SUBSCRIBERS} subscribers already; delete one first")
            conn.execute("INSERT INTO subscribers (id, name, url, secret, events, created_at) VALUES (?,?,?,?,?,?)",
                         (ident, name, self._hide(url), self._hide(key), json.dumps(events), now))
        return self.shown(ident), key

    def change(self, ident: str, *, name: Any = None, url: Any = None, events: Any = None,
               enabled: bool | None = None) -> dict | None:
        """Change what is given and keep the rest; what waits goes to the new address."""
        rows = self._rows("SELECT url FROM subscribers WHERE id = ?", ident)
        if not rows:
            return None
        new_url = checked_url(url) if url is not None else None
        new_name = checked_name(name, new_url or self._open(rows[0]["url"]) or "") if name is not None else None
        new_events = json.dumps(checked_events(events)) if events is not None else None
        with self._write() as conn:
            conn.execute("UPDATE subscribers SET url = COALESCE(?, url), name = COALESCE(?, name), "
                         "events = COALESCE(?, events), enabled = COALESCE(?, enabled) WHERE id = ?",
                         (self._hide(new_url) if new_url else None, new_name, new_events,
                          None if enabled is None else int(enabled), ident))
        return self.shown(ident)

    def new_secret(self, ident: str) -> str | None:
        key = secrets.token_urlsafe(32)
        if not self.used:
            return None
        with self._write() as conn:
            done = conn.execute("UPDATE subscribers SET secret = ? WHERE id = ?", (self._hide(key), ident)).rowcount
        return key if done else None

    def drop(self, ident: str) -> dict | None:
        """Delete a subscriber with what waits for it. It comes back as it was, or None."""
        gone = self.shown(ident)
        if gone is not None:
            with self._write() as conn:
                conn.execute("DELETE FROM deliveries WHERE subscriber = ?", (ident,))
                conn.execute("DELETE FROM subscribers WHERE id = ?", (ident,))
        return gone

    def everyone(self) -> list[dict]:
        with self._lock:
            return [self._shown(row) for row in self._rows("SELECT * FROM subscribers ORDER BY created_at, id")]

    def shown(self, ident: str) -> dict | None:
        with self._lock:
            rows = self._rows("SELECT * FROM subscribers WHERE id = ?", ident)
            return self._shown(rows[0]) if rows else None

    def _shown(self, row: sqlite3.Row) -> dict:
        url = self._open(row["url"])
        waiting = self._rows("SELECT COUNT(*) AS n FROM deliveries WHERE subscriber = ? AND state = 'waiting'",
                             row["id"])[0]["n"]
        last = self._rows("SELECT * FROM deliveries WHERE subscriber = ? AND tried_at IS NOT NULL "
                          "ORDER BY tried_at DESC LIMIT 1", row["id"])
        return {"id": row["id"], "name": row["name"], "url": shown_url(url) if url else "", "readable": bool(
                    url and self._open(row["secret"])),
                "events": json.loads(row["events"]), "enabled": bool(row["enabled"]), "created_at": row["created_at"],
                "waiting": waiting, "delivered": row["delivered"], "failed": row["failed"], "dropped": row["dropped"],
                "last": delivery_view(last[0]) if last else None}

    def target(self, ident: str) -> tuple[str, str] | None:
        """The address and the signing secret, or None when they cannot be read."""
        rows = self._rows("SELECT url, secret FROM subscribers WHERE id = ?", ident)
        url, key = (self._open(rows[0]["url"]), self._open(rows[0]["secret"])) if rows else (None, None)
        return (url, key) if url and key else None

    def reach(self) -> tuple[frozenset[str], list[str]]:
        """The events that a subscriber that is on hears, and the addresses of those."""
        rows = self._rows("SELECT url, events FROM subscribers WHERE enabled = 1")
        return (frozenset(name for row in rows for name in json.loads(row["events"])),
                [url for row in rows if (url := self._open(row["url"]))])

    # ── deliveries ───────────────────────────────────────────────────────────
    def queue(self, events: list[tuple[str, dict, float]], *, now: float) -> None:
        """One row per event and per subscriber that hears it. A full queue counts what it leaves out."""
        with self._lock:
            hearers = [(row["id"], frozenset(json.loads(row["events"])))
                       for row in self._rows("SELECT id, events FROM subscribers WHERE enabled = 1")]
        made: list[tuple[str, str, float, dict]] = []
        for event, fields, at in events:
            hears = [ident for ident, names in hearers if event in names]
            if not hears:
                continue
            try:
                data = _data(event, fields)
            except Exception as exc:  # noqa: BLE001, an event that cannot be masked is not sent
                logger.warning("a %s event was not prepared for its webhooks (%s)", event, type(exc).__name__)
                continue
            made += [(ident, event, at, data) for ident in hears]
        if not made:
            return
        with self._write() as conn:
            waiting = {row[0]: row[1] for row in conn.execute(
                "SELECT subscriber, COUNT(*) FROM deliveries WHERE state = 'waiting' GROUP BY subscriber")}
            for ident, event, at, data in made:
                if sum(waiting.values()) >= MAX_WAITING or waiting.get(ident, 0) >= MAX_WAITING_EACH:
                    conn.execute("UPDATE subscribers SET dropped = dropped + 1 WHERE id = ?", (ident,))
                    continue
                self._insert(conn, ident, event, at, data, now)
                waiting[ident] = waiting.get(ident, 0) + 1

    @staticmethod
    def _insert(conn: sqlite3.Connection, ident: str, event: str, at: float, data: dict, now: float) -> str:
        delivery = "whd_" + secrets.token_hex(12)
        conn.execute("INSERT INTO deliveries (id, subscriber, event, body, next_at, created_at) VALUES (?,?,?,?,?,?)",
                     (delivery, ident, event, _body(delivery, event, at, data), now, now))
        return delivery

    def queue_ping(self, ident: str, *, now: float) -> str:
        with self._write() as conn:
            waits = conn.execute("SELECT COUNT(*) FROM deliveries WHERE subscriber = ? AND state = 'waiting' AND event = ?",
                                 (ident, PING)).fetchone()[0]
            if waits >= 5:
                raise WebhookRefused("busy", "earlier tests of this subscriber still wait; see its deliveries")
            return self._insert(conn, ident, PING, now, _data(PING, {}), now)

    def due(self, now: float, busy: list[str]) -> tuple[list[str], float | None]:
        """The subscribers with something to send now, and when the next one after that is due."""
        rows = [row for row in self._rows(
            "SELECT d.subscriber AS who, MIN(d.next_at) AS at FROM deliveries d JOIN subscribers s ON s.id = d.subscriber "
            "WHERE d.state = 'waiting' AND s.enabled = 1 GROUP BY d.subscriber") if row["who"] not in busy]
        later = [row["at"] for row in rows if row["at"] > now]
        return [row["who"] for row in rows if row["at"] <= now], min(later) if later else None

    def begin(self, ident: str, now: float) -> dict | None:
        """The next delivery of *ident*, its try counted before it is made: a hub that dies in
        the middle has used the try, so a crash can never repeat it without an end."""
        with self._write() as conn:
            conn.execute("UPDATE deliveries SET state = 'failed', reason = 'interrupted', tried_at = ? "
                         "WHERE subscriber = ? AND state = 'waiting' AND attempts >= ? AND next_at <= ?",
                         (now, ident, MAX_ATTEMPTS, now))
            if ended := conn.execute("SELECT changes()").fetchone()[0]:
                conn.execute("UPDATE subscribers SET failed = failed + ? WHERE id = ?", (ended, ident))
            row = conn.execute(
                "SELECT d.* FROM deliveries d JOIN subscribers s ON s.id = d.subscriber WHERE d.subscriber = ? "
                "AND s.enabled = 1 AND d.state = 'waiting' AND d.next_at <= ? "
                "ORDER BY d.event = ? DESC, d.next_at, d.rowid LIMIT 1", (ident, now, PING)).fetchone()
            if row is None:
                return None
            tries = row["attempts"] + 1
            conn.execute("UPDATE deliveries SET attempts = ?, next_at = ? WHERE id = ?",
                         (tries, now + _backoff(tries), row["id"]))
            return {**dict(row), "attempts": tries}

    def settle(self, item: dict, outcome: Outcome, now: float) -> str:
        """Write what the try came to; the state of the delivery after it."""
        tries = item["attempts"]
        with self._write() as conn:
            if outcome.held:                         # nothing left this computer: the try is given back
                conn.execute("UPDATE deliveries SET attempts = ?, next_at = ? WHERE id = ?",
                             (tries - 1, now + HOLD_SECONDS, item["id"]))
                return "waiting"
            state = ("delivered" if outcome.reason == "delivered"
                     else "waiting" if outcome.again and tries < MAX_ATTEMPTS else "failed")
            conn.execute("UPDATE deliveries SET state = ?, next_at = ?, tried_at = ?, status = ?, reason = ? WHERE id = ?",
                         (state, now + max(_backoff(tries), outcome.after), now, outcome.status, outcome.reason, item["id"]))
            if state != "waiting":
                conn.execute("UPDATE subscribers SET delivered = delivered + ?, failed = failed + ? WHERE id = ?",
                             (int(state == "delivered"), int(state == "failed"), item["subscriber"]))
            return state

    def tidy(self, now: float) -> None:
        if not self.used:
            return
        with self._write() as conn:
            old = now - KEEP_SECONDS
            for row in conn.execute("SELECT subscriber, COUNT(*) AS n FROM deliveries WHERE state = 'waiting' "
                                    "AND created_at < ? GROUP BY subscriber", (old,)).fetchall():
                conn.execute("UPDATE subscribers SET failed = failed + ? WHERE id = ?", (row["n"], row["subscriber"]))
            conn.execute("UPDATE deliveries SET state = 'failed', reason = 'expired', tried_at = ? "
                         "WHERE state = 'waiting' AND created_at < ?", (now, old))
            conn.execute("DELETE FROM deliveries WHERE state != 'waiting' AND (tried_at < ? OR rowid NOT IN "
                         "(SELECT rowid FROM deliveries WHERE state != 'waiting' ORDER BY tried_at DESC LIMIT ?))",
                         (old, MAX_KEPT))

    def recent(self, ident: str, limit: int = 50) -> list[dict]:
        return [delivery_view(row) for row in self._rows(
            "SELECT * FROM deliveries WHERE subscriber = ? ORDER BY created_at DESC, rowid DESC LIMIT ?",
            ident, max(1, min(int(limit), 200)))]

    def delivery(self, ident: str) -> dict | None:
        rows = self._rows("SELECT * FROM deliveries WHERE id = ?", ident)
        return delivery_view(rows[0]) if rows else None


def _backoff(tries: int) -> float:
    """How long after try number *tries* the next one is due, with a little spread so that many
    deliveries that failed together do not come back together."""
    wait = BACKOFF_SECONDS[min(tries, len(BACKOFF_SECONDS)) - 1]
    return wait * (1.0 + random.random() * 0.1)  # noqa: S311  # nosec B311, no secret depends on it


def delivery_view(row: Any) -> dict:
    waits = row["state"] == "waiting"
    return {"id": row["id"], "event": row["event"], "state": row["state"], "attempts": row["attempts"],
            "max_attempts": MAX_ATTEMPTS, "created_at": row["created_at"], "tried_at": row["tried_at"],
            "next_at": row["next_at"] if waits else None, "status": row["status"], "reason": row["reason"],
            "detail": reason_text(row["reason"])}


def reason_text(reason: str) -> str:
    from .autonomy.policy import MODE_REASON

    if reason.startswith(MODE_REASON):
        return ("the approval mode makes outgoing requests wait for you; "
                "it sends again when the mode is Auto")
    if reason.startswith("budget:"):
        return f"a budget of this hub is spent ({reason[7:].strip()})"
    return REASONS.get(reason, reason)


def retry_after(value: str | None, now: float) -> float:
    """The receiver's ``Retry-After`` in seconds: a number or a date, at most :data:`MAX_RETRY_AFTER`."""
    text = str(value or "").strip()
    if text.isascii() and text.isdigit():
        return min(float(text[:9]), MAX_RETRY_AFTER)
    with contextlib.suppress(ValueError, TypeError, OverflowError):
        return min(max(0.0, parsedate_to_datetime(text).timestamp() - now), MAX_RETRY_AFTER)
    return 0.0


def outcome_of(status: int, again_in: float = 0.0) -> Outcome:
    if 200 <= status < 300:
        return Outcome("delivered", status)
    if 300 <= status < 400:
        return Outcome("redirect", status)
    if status in RETRY_STATUSES or status >= 500:
        return Outcome("server_error" if status >= 500 else "rejected", status, again=True, after=again_in)
    return Outcome("rejected", status)


# ── the worker ─────────────────────────────────────────────────────────────────

class OutboundWebhooks:
    """The registry, the queue and the task that sends. One per hub: :data:`OUTBOUND`."""

    def __init__(self, path: Callable[[], Path] | None = None, *, clock: Callable[[], float] = time.time) -> None:
        self._path = path
        self.clock = clock
        self._store: SubscriberStore | None = None
        self._making = threading.Lock()
        self._refreshing = threading.Lock()
        self._orch: Any = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._wake: asyncio.Event | None = None
        self._task: asyncio.Task | None = None
        self._lanes: dict[str, asyncio.Task] = {}
        self._wanted: frozenset[str] = frozenset()
        self._new: deque[tuple[str, dict, float]] = deque()
        self._new_lock = threading.Lock()
        self._missed = 0
        self._tidied = float("-inf")

    @property
    def store(self) -> SubscriberStore:
        from .paths import data_path

        path = self._path() if self._path is not None else data_path(DB_NAME)
        with self._making:
            if self._store is None or self._store.path != Path(path):
                if self._store is not None:
                    self._store.close()
                self._store = SubscriberStore(path)
            return self._store

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    # ── the hub's side ───────────────────────────────────────────────────────
    async def start(self, orch: Any) -> None:
        from . import safe_mode

        if safe_mode.enabled():
            safe_mode.note("outbound_webhooks")
            return
        self._orch, self._loop, self._wake = orch, asyncio.get_running_loop(), asyncio.Event()
        try:
            await asyncio.to_thread(self.refresh)
        except Exception:  # noqa: BLE001, a damaged file must not keep the hub from starting; the worker looks again
            logger.warning("the registered webhooks could not be read", exc_info=True)
        self._task = asyncio.create_task(self._run(), name="outbound-webhooks")

    async def stop(self) -> None:
        """No request begins after this. What an event of the closing hub adds is still kept."""
        tasks = [task for task in (self._task, *self._lanes.values()) if task is not None]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.wait(tasks)
        self._task, self._wake = None, None
        self._lanes.clear()

    def close(self) -> None:
        """Write what is still in memory, for the next start, and let go of the file."""
        self._wanted, last = frozenset(), self._wanted
        try:
            if last:
                self._take_in()
        except Exception:  # noqa: BLE001, a full disk must not keep the hub from closing
            logger.warning("the last webhook events were not saved", exc_info=True)
        if self._store is not None:
            self._store.close()
        self._orch = self._loop = None

    def refresh(self) -> None:
        """Take over what the store holds now: which events are wanted, which hosts may be reached."""
        from .plugin_gate import set_dynamic_domains

        with self._refreshing:          # of two changes at once, the later reading is the one that stays
            wanted, urls = self.store.reach()
            set_dynamic_domains(PLUGIN, urls)
            self._wanted = wanted if self._loop is not None else frozenset()

    def poke(self) -> None:
        loop, wake = self._loop, self._wake
        if loop is not None and wake is not None:
            with contextlib.suppress(RuntimeError):       # the loop closed a moment ago
                loop.call_soon_threadsafe(wake.set)

    def hears(self, event: str) -> bool:
        return event in self._wanted

    def publish(self, event: str, fields: dict) -> None:
        """Hand one event over. From any thread, at once, and never an error for the caller."""
        if not self.hears(event):
            return
        at = self.clock()
        with self._new_lock:
            if len(self._new) >= MAX_IN_MEMORY:
                self._missed += 1
                return
            self._new.append((event, dict(fields), at))
        self.poke()

    # ── the loop ─────────────────────────────────────────────────────────────
    async def _run(self) -> None:
        wake, faults = self._wake, 0
        while True:
            wake.clear()
            try:
                wait, faults = await self._pass(), 0
            except Exception:  # noqa: BLE001, a full disk or a locked file: the feed goes on when it can
                logger.warning("the webhook deliveries could not be worked on", exc_info=True)
                wait, faults = FAULT_SECONDS * 2 ** min(faults, 5), faults + 1
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(wake.wait(), wait)

    async def _pass(self) -> float:
        """Take in the new events, start a lane for each subscriber that is due, and say how
        long there is nothing to do."""
        await asyncio.to_thread(self._take_in)
        now = self.clock()
        due, later = await asyncio.to_thread(self.store.due, now, list(self._lanes))
        if due:
            if await asyncio.to_thread(self.stopped) is not None:
                return HOLD_SECONDS
            for ident in due:
                lane = asyncio.create_task(self._lane(ident), name=f"outbound-webhook-{ident}")
                self._lanes[ident] = lane
                lane.add_done_callback(lambda _task, ident=ident: self._lane_ended(ident))
        return min(TIDY_SECONDS, max(0.01, later - now)) if later is not None else TIDY_SECONDS

    def _lane_ended(self, ident: str) -> None:
        self._lanes.pop(ident, None)
        self.poke()

    def _take_in(self) -> None:
        """What is new, from memory to the disk; once an hour also what is old, off it."""
        with self._new_lock:
            events, self._new = list(self._new), deque()
            missed, self._missed = self._missed, 0
        if missed:
            logger.warning("%d events came too fast for the webhooks and were left out", missed)
        now = self.clock()
        if events:
            try:
                self.store.queue(events, now=now)
            except Exception:
                with self._new_lock:               # a full disk: they wait here, within the bound
                    room = MAX_IN_MEMORY - len(self._new)
                    self._missed += max(0, len(events) - room)
                    self._new.extendleft(reversed(events[:room]))
                raise
        if now - self._tidied >= TIDY_SECONDS:
            self.store.tidy(now)
            self.refresh()
            self._tidied = now

    async def _lane(self, ident: str) -> None:
        try:
            await self._deliver(ident)
        except Exception:  # noqa: BLE001, a full disk: the lane rests while it still holds its place
            logger.warning("the deliveries of webhook %s could not be worked on", ident, exc_info=True)
            await asyncio.sleep(FAULT_SECONDS)

    async def _deliver(self, ident: str) -> None:
        """The due deliveries of one subscriber, one after another."""
        while (item := await asyncio.to_thread(self.store.begin, ident, self.clock())) is not None:
            outcome = await self._send(item)
            state = await asyncio.to_thread(self.store.settle, item, outcome, self.clock())
            if outcome.held:
                return
            if state == "failed":
                logger.warning("webhook %s did not get %s after %d tries: %s%s", ident, item["event"], item["attempts"],
                               outcome.reason, f" (HTTP {outcome.status})" if outcome.status else "")

    # ── one request ──────────────────────────────────────────────────────────
    def _action(self, host: str = "") -> Any:
        from .kernel import Action

        return Action(kind="plugin.egress", agent=PLUGIN, title="a lifecycle event to a webhook the owner registered",
                      payload={"plugin": PLUGIN, "method": "POST", "host": host, "risk_tier": 2}, origin="generated")

    def _kernel(self) -> Any:
        from .kernel.binding import make_action_kernel

        return make_action_kernel(self._orch, budget_ledger=getattr(self._orch, "budget_ledger", None))

    def stopped(self) -> str | None:
        """Why nothing may be sent now, or None. It writes no audit row, so a long stop leaves none."""
        from . import estop, safe_mode
        from .kernel import Verdict

        try:
            if safe_mode.enabled():
                return "safe_mode"
            switch = getattr(self._orch, "kill_switch", None)
            if estop.is_engaged() or (switch is not None and switch.is_halted()):
                return "emergency_stop"
            manifest = getattr(getattr(self._orch, "permission_gate", None), "plugins", {}).get(PLUGIN)
            if manifest is None or not manifest.enabled:
                return "plugin_off"
            kernel = self._kernel()
            if kernel is None:
                return "governance_unavailable"
            decision = kernel.revalidate(self._action())
            return None if decision.verdict is Verdict.GRANT else decision.reason or "governance_unavailable"
        except Exception:  # noqa: BLE001, a stop that cannot be read counts as one
            logger.warning("the rules for outgoing webhooks could not be read", exc_info=True)
            return "governance_unavailable"

    def _authorize(self, allowed_host: str, refused: list[str]) -> Callable[[str, str, str, str], str | None]:
        from .kernel import Verdict

        def decide(plugin: str, method: str, _url: str, host: str) -> str | None:
            why = "not_allowed" if (plugin, method, host) != (PLUGIN, "POST", allowed_host) else self.stopped()
            if why is None:
                decision = self._kernel()(self._action(host))
                why = None if decision.verdict is Verdict.GRANT else decision.reason or "governance_unavailable"
            if why is not None:
                refused.append(why)
            return why

        return decide

    async def _send(self, item: dict) -> Outcome:
        from .connector_failures import connector_io
        from .http_client import (
            PluginEgressError,
            PluginTimeouts,
            RequiredEgressHTTPClient,
            name_lookup_failed,
        )
        from .plugin_gate import dynamic_domains
        from .resilience import CircuitBreaker
        from .webhooks import compute_signature

        target = await asyncio.to_thread(self.store.target, item["subscriber"])
        if target is None:
            return Outcome("unreadable", again=True)
        url, key = target
        body = item["body"].encode("utf-8")
        headers = {"Content-Type": "application/json", "User-Agent": "Nerva-Webhooks/1", "Accept": "*/*",
                   "X-Nerva-Event": item["event"], "X-Nerva-Delivery": item["id"],
                   "X-Signature-256": compute_signature(key, body)}
        refused: list[str] = []
        host = (urlsplit(url).hostname or "").lower().rstrip(".")
        # A client and a breaker of its own: the retries here are the ones that count.
        client = RequiredEgressHTTPClient(
            PLUGIN, PluginTimeouts(connect=REQUEST_TIMEOUT, read=REQUEST_TIMEOUT, total=REQUEST_TIMEOUT),
            CircuitBreaker(failure_threshold=MAX_ATTEMPTS * 10, key=PLUGIN),
            authorize_egress=self._authorize(host, refused))
        try:
            with connector_io():            # the HTTP library would log the address with its path
                async with asyncio.timeout(REQUEST_TIMEOUT), client, client.stream(
                        "POST", url, content=body, headers=headers, follow_redirects=False) as answer:
                    # Only the status counts: a receiver's text is neither read nor kept.
                    return outcome_of(answer.status_code, retry_after(answer.headers.get("retry-after"), self.clock()))
        except TimeoutError:
            return Outcome("timeout", again=True)
        except PluginEgressError as exc:
            if refused:
                return Outcome(refused[-1], held=True)
            if host not in dynamic_domains(PLUGIN):      # the owner changes the webhook at this moment
                return Outcome("not_allowed", held=True)
            if name_lookup_failed(exc):
                return Outcome("unreachable", again=True)
            return Outcome("not_allowed", again="policy_unavailable" in str(exc))
        except Exception as exc:  # noqa: BLE001, whatever the transport says; its text can hold the address
            timed_out = "timeout" in type(exc).__name__.lower()
            return Outcome("timeout" if timed_out else "unreachable", again=True)

    # ── what the routes ask ──────────────────────────────────────────────────
    async def test(self, ident: str, *, wait: float = 15.0) -> dict:
        """Send ``webhook.ping`` the way every event goes, and say what the first try came to.
        While the feed is stopped nothing is queued: the answer says why."""
        hold = await asyncio.to_thread(self.stopped) if self.running else "not_running"
        if hold is not None:
            return {"delivery": None, "hold": hold, "hold_text": reason_text(hold)}
        delivery = await asyncio.to_thread(self.store.queue_ping, ident, now=self.clock())
        self.poke()
        until = time.monotonic() + wait
        while True:
            found = await asyncio.to_thread(self.store.delivery, delivery)
            done = found is None or found["tried_at"] is not None or found["state"] != "waiting"
            if done or time.monotonic() >= until:
                return {"delivery": found, "hold": None, "hold_text": ""}
            await asyncio.sleep(0.05)

    def status(self) -> dict:
        from . import safe_mode

        hold = self.stopped() if self.running else "safe_mode" if safe_mode.enabled() else "not_running"
        return {"running": self.running, "hold": hold, "hold_text": reason_text(hold) if hold else ""}


OUTBOUND = OutboundWebhooks()


def publish(event: str, fields: dict) -> None:
    """What the event sources call. It never waits and never raises."""
    try:
        OUTBOUND.publish(event, fields)
    except Exception:  # noqa: BLE001, observation never breaks what it observes
        logger.debug("a webhook event was not taken", exc_info=True)


__all__ = ["OUTBOUND", "PING", "PLUGIN", "OutboundWebhooks", "SubscriberStore", "WebhookRefused",
           "catalogue", "event_choices", "publish"]
