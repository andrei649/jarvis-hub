"""Facts brought in by ``nerva import``, and the owner's decision on each (SW-02).

``nerva import apply`` runs in a process of its own, with or without a hub: it writes each
line of another assistant's MEMORY.md into ``<data>/imports/imports.db``
(:class:`PendingMemoryStore`) and nothing else. The hub offers those lines in the memory
review it already has (:func:`offer`): one proposal and one approval card per line, so each is
read and decided by itself, with the file it came from. What the ledger's card says is the
decision, and it is written back here (``approved`` / ``rejected``, both final), so the same
line is not asked about after a restart or a second import.

* A line is offered while its row is pending, no open proposal holds it and the ledger does not
  say that it was decided. At most :data:`MAX_OFFERED` wait in the review at once; the next ones
  come as those are decided.
* A line whose approval could not be saved (memory is off, the agent notes are full), or that
  nobody decided in time, is still undecided: it is offered again.
* A forget closes what was waiting (``MemoryProposalStore.forgot_at``); the file goes with the
  forget's own sweep.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import textwrap
import threading
import time
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

from ..security import taint
from ..security.store_seal import SealedConnection

logger = logging.getLogger("jarvis.learning.imported_memory")

KG_WRITE_KIND = "kg.write"
ORIGIN = "memory_import"
REASON = "imported_memory"
#: Imported lines waiting in the memory review at once. Below the places untrusted text has
#: there (``memory_proposals.MAX_UNTRUSTED``), so an import never fills the review.
MAX_OFFERED = 20
#: One entry of the agent notes (``memory_tool.MAX_FACT_CHARS``). A longer line is saved as
#: several entries, all or none.
ENTRY_CHARS = 300
#: Where an import cut a longer line before it kept the line itself (``imported_line``), without saying so.
OLD_CUT_CHARS = 500
CUT_NOTE = " (an earlier version of Nerva cut lines at 500 characters, so the end of this one may be missing)"

#: What a remover answers when the text is not in the agent notes any more (:func:`take_back`).
ABSENT = "absent"

PENDING = "pending"
APPROVED = "approved"
REJECTED = "rejected"
_TRANSITIONS: dict[str, frozenset[str]] = {
    PENDING: frozenset({APPROVED, REJECTED}),
    APPROVED: frozenset(),
    REJECTED: frozenset(),
}
_SCHEMA_VERSION = 1


class PendingMemoryStore:
    """SQLite (WAL) queue of imported facts awaiting owner approval.

    Strict transition table (``pending → approved | rejected``; terminals never
    exit), one ``threading.Lock`` per store, fingerprint-keyed (a fact is queued
    once). A row here is never memory: :func:`offer` puts it in the memory review, and an
    approved line is written by the review's own writer.
    """

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS pending_memory ("
                " fingerprint TEXT PRIMARY KEY, kind TEXT NOT NULL, source TEXT NOT NULL,"
                " subject TEXT NOT NULL, predicate TEXT NOT NULL, object TEXT NOT NULL,"
                " origin_file TEXT NOT NULL, taint_source TEXT NOT NULL,"
                " injection_flags TEXT NOT NULL, status TEXT NOT NULL,"
                " created_at REAL NOT NULL, decided_at REAL)"
            )
            # The line as it was written. Its own table, so an older Nerva still reads the file.
            conn.execute("CREATE TABLE IF NOT EXISTS imported_line ("
                         " fingerprint TEXT PRIMARY KEY, line TEXT NOT NULL)")
            if int(conn.execute("PRAGMA user_version").fetchone()[0]) < _SCHEMA_VERSION:
                conn.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.path), timeout=5.0, factory=SealedConnection)
        conn.row_factory = sqlite3.Row
        return conn

    def enqueue(self, fact: Any, now: float | None = None) -> bool:
        with self._lock, self._connect() as conn:
            if fact.line:
                conn.execute("INSERT OR IGNORE INTO imported_line VALUES (?,?)", (fact.fingerprint, fact.line))
            cur = conn.execute(
                "INSERT OR IGNORE INTO pending_memory VALUES (?,?,?,?,?,?,?,?,?,?,?,NULL)",
                (fact.fingerprint, KG_WRITE_KIND, fact.source, fact.subject, fact.predicate,
                 fact.object, fact.origin_file, fact.taint_source,
                 json.dumps(list(fact.injection_flags)), PENDING,
                 time.time() if now is None else float(now)),
            )
            return cur.rowcount == 1

    def list(self, status: str | None = None) -> list[dict]:
        query = "SELECT p.*, l.line FROM pending_memory p LEFT JOIN imported_line l USING (fingerprint)"
        params: tuple = ()
        if status is not None:
            query += " WHERE p.status = ?"
            params = (status,)
        with self._lock, self._connect() as conn:
            rows = conn.execute(query + " ORDER BY p.created_at, p.rowid", params).fetchall()
        out = []
        for row in rows:
            item = dict(row)
            item["injection_flags"] = json.loads(item["injection_flags"])
            item["metadata"] = taint.mark({}, item["taint_source"])
            item["may_be_cut"] = item["line"] is None and len(item["object"]) == OLD_CUT_CHARS
            # A row queued before the line itself was kept: the closest reading of its parts.
            item["line"] = item["line"] or (item["object"] if item["predicate"] == "note" else
                                            f"{item['predicate'].replace('_', ' ')}: {item['object']}")
            out.append(item)
        return out

    def status(self, fingerprint: str) -> str | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT status FROM pending_memory WHERE fingerprint = ?", (fingerprint,)).fetchone()
        return row["status"] if row else None

    def transition(self, fingerprint: str, new_status: str, now: float | None = None) -> bool:
        if new_status not in _TRANSITIONS:
            raise ValueError(f"unknown status: {new_status!r}")
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT status FROM pending_memory WHERE fingerprint = ?", (fingerprint,)
            ).fetchone()
            if row is None or new_status not in _TRANSITIONS[row["status"]]:
                return False
            conn.execute(
                "UPDATE pending_memory SET status = ?, decided_at = ? WHERE fingerprint = ?",
                (new_status, time.time() if now is None else float(now), fingerprint),
            )
            return True

    def count(self, status: str | None = None) -> int:
        return len(self.list(status))

    def drop(self, fingerprints: Any) -> None:
        """Take rows out for good: their import was undone (:func:`take_back`)."""
        with self._lock, self._connect() as conn:
            for fingerprint in fingerprints:
                conn.execute("DELETE FROM pending_memory WHERE fingerprint = ?", (fingerprint,))
                conn.execute("DELETE FROM imported_line WHERE fingerprint = ?", (fingerprint,))


class ImportedMemoryView:
    """What an import's file says about a fact, for a plan: nothing is created or changed."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def status(self, fingerprint: str) -> str | None:
        if not self.path.is_file():
            return None
        # A plain read-only open can leave -wal and -shm files behind; without a -wal nobody writes.
        live = self.path.with_name(self.path.name + "-wal").exists()
        uri = f"{self.path.resolve().as_uri()}?mode=ro{'' if live else '&immutable=1'}"
        try:
            with closing(sqlite3.connect(uri, uri=True, timeout=5.0)) as conn:
                row = conn.execute("SELECT status FROM pending_memory WHERE fingerprint = ?", (fingerprint,)).fetchone()
        except sqlite3.Error:
            return None               # not a file of an import: what an apply makes of it is its to say
        return row[0] if row else None


# ── the memory review ────────────────────────────────────────────────────────


def valid_origins(value: Any) -> bool:
    """Whether *value* is what a proposal keeps about the imported rows it decides."""
    return (isinstance(value, list) and bool(value) and all(
        isinstance(item, dict) and all(isinstance(item.get(key), str) and item[key]
                                       for key in ("fingerprint", "source", "file")) for item in value))


def _decision(rec: dict) -> str | None:
    """What a closed proposal says about its line, or None while the line is undecided."""
    if rec.get("status") == "applied":
        return APPROVED
    if rec.get("status") == "rejected":
        return REJECTED
    outcomes = {op.get("outcome") for op in rec.get("operations") or []}
    # The scan refused it: asking again would change nothing.
    return REJECTED if rec.get("status") == "failed" and outcomes == {"blocked"} else None


def offer(store: Any, queue: Any, path: Path | None = None) -> dict:
    """Write the owner's decisions back to the import file and offer the next lines:
    ``{"waiting": lines not offered yet}``, or ``{"error": "unreadable"}``. Kept on the ledger
    as ``store.imports`` for the surfaces that list it. Blocking; run off the event loop."""
    if path is None:
        from ..paths import data_path

        path = data_path("imports", "imports.db")
    with store.imports_lock:
        store.imports = _offer(store, queue, path)
        return store.imports


def _offer(store: Any, queue: Any, path: Path) -> dict:
    if not path.is_file():
        return {"waiting": 0}
    try:
        file = PendingMemoryStore(path)
        rows = [row for row in file.list(PENDING) if row["created_at"] > store.forgot_at]
    except (sqlite3.Error, OSError, ValueError):
        logger.warning("imported facts: %s could not be read; none was offered", path.name, exc_info=True)
        return {"error": "unreadable"}
    offered, decided, texts = set(), {}, set()
    count = 0
    # Read after the rows: a line decided in between is then seen as decided, never as new.
    for rec in store.list():
        origins = rec.get("imported")
        if not valid_origins(origins):
            continue
        prints = {item["fingerprint"] for item in origins}
        if rec["status"] in ("pending", "applying"):
            offered |= prints
            texts.add(_text(rec["operations"]))
            count += 1
        elif verdict := _decision(rec):
            decided.update(dict.fromkeys(prints, verdict))
    waiting: dict[str, list[dict]] = {}
    for row in rows:
        verdict = decided.get(row["fingerprint"])
        if verdict:
            try:
                file.transition(row["fingerprint"], verdict)
            except sqlite3.Error:
                # The ledger holds the decision; the next pass writes it here.
                logger.warning("an imported fact's decision could not be written to %s yet", path.name)
        elif row["fingerprint"] not in offered and any(map(str.isalnum, row["line"])):   # "---": an earlier import took it for a fact
            waiting.setdefault(" ".join(row["line"].split()), []).append(row)
    for text in list(waiting):
        if count >= MAX_OFFERED:
            break
        if text in texts:           # the same line from another file is being asked about now
            continue
        pieces = textwrap.wrap(text, ENTRY_CHARS, break_on_hyphens=False)
        rec = store.propose([{"target": "memory", "text": piece} for piece in pieces],
                            origin=ORIGIN, session_id="", reason=REASON, tainted=True,
                            imported=[{"fingerprint": row["fingerprint"], "source": row["source"],
                                       "file": (file or "unknown file") + (CUT_NOTE if row["may_be_cut"] else "")}
                                      for row in waiting[text] for file in row["origin_file"].split("\n")])
        if rec is None:             # the review is full: it stays in the file
            break
        del waiting[text]
        count += 1
        try:
            store.queue_card(rec["id"], queue, agent=ORIGIN)
        except Exception:
            # The proposal is saved; the next settle gives it its card.
            logger.warning("memory proposal %s: its approval card could not be queued yet", rec["id"], exc_info=True)
    return {"waiting": len(waiting)}


def take_back(store: Any, queue: Any, path: Path, fingerprints: list[str],
              remove: Callable[[str], str]) -> dict[str, str]:
    """Undo the import of these lines (H642): ``{fingerprint: why it stays, or ""}``.

    A line nobody decided leaves the review with its card. What an approved line saved is taken
    out of the agent notes through *remove* (``text -> ""``, :data:`ABSENT` or why not), only what
    that approval itself added. A declined line stays declined, so a later import does not ask
    again. One question can stand for the same line of several files: give all the lines of one
    import together. Blocking."""
    with store.imports_lock:
        file = PendingMemoryStore(path) if path.is_file() else None
        asked: dict[str, dict] = {}
        for rec in store.list():               # oldest first: the newest proposal of a line counts
            if valid_origins(rec.get("imported")):
                asked.update(dict.fromkeys((item["fingerprint"] for item in rec["imported"]), rec))
        out: dict[str, str] = {}
        for fingerprint in fingerprints:
            if fingerprint in out:
                continue
            rec = asked.get(fingerprint)
            together = [fingerprint] if rec is None else list(dict.fromkeys(
                item["fingerprint"] for item in rec["imported"] if item["fingerprint"] in fingerprints))
            # The same line of an import that is not being undone. One undone before has no row.
            shared = rec is not None and file is not None and any(
                file.status(item["fingerprint"]) for item in rec["imported"] if item["fingerprint"] not in together)
            why = "" if rec is None else _take_back_one(store, queue, rec, shared, remove)
            out.update(dict.fromkeys(together, why))
            if not why and file is not None:
                file.drop([item for item in together if file.status(item) != REJECTED])
        return out


def _take_back_one(store: Any, queue: Any, rec: dict, shared: bool, remove: Callable[[str], str]) -> str:
    status = rec["status"]
    if status in ("pending", "applying"):
        if shared:                             # the other import still asks
            return ""
        status = store.withdraw_import(rec["id"], queue)
    if status == "applying":
        return "your answer to it is still being saved; try again in a moment"
    if status != "applied":
        return ""
    if shared:
        return "the same line came with another import too, so it stays in memory"
    added = [op["text"] for op in (store.get(rec["id"]) or rec)["operations"] if op.get("outcome") == "added"]
    gone = 0
    for text in added:
        why = remove(text)
        if why == ABSENT:
            gone += 1
        elif why:
            return why
    if added and gone == len(added):
        return "you changed or removed it in memory since, so nothing was taken out"
    store.import_taken_out(rec["id"])
    return ""


def _text(operations: list[dict]) -> str:
    return " ".join(str(op.get("text") or "") for op in operations)


__all__ = ["ABSENT", "APPROVED", "ENTRY_CHARS", "KG_WRITE_KIND", "MAX_OFFERED", "ORIGIN", "PENDING", "PendingMemoryStore",
           "REASON", "REJECTED", "offer", "take_back", "valid_origins"]
