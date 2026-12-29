"""Shared, bounded pages over owner-readable retained transcripts: search, list, read.

A conversation is all its messages, those that left a full chat's window included
(``earlier_turns``, H640); a message keeps its number while the chat grows.

One rule decides what a caller may page through. The owner's own doors (the admin route,
the terminal, the strictly local desktop chat) reach every retained conversation. Any
other permitted model turn (*saved_only*) reaches the saved snapshots, never an import or
a continuation nobody has opened. Text always comes from ``read_page_rows`` and leaves through
``redact_row``, so identity, rewind and redaction checks are the same for everyone, and a
cursor made under one scope is not valid under the other. A model that may answer from
elsewhere (*local_reader* False) does not get what ``local_hold`` holds: only messages whose
record shows that no strictly local agent took part.
Who may ask at all is the caller's to decide.
"""

import asyncio
import hashlib
import hmac
import json
import logging
import secrets
import time

from agents.core.memory import earlier_turns, persistence
from agents.core.memory.local_hold import held_turns
from agents.core.security.quarantine import detect_injection_normalized
from agents.core.security.rag_guard import REDACTION
from agents.core.session_continuation import ContinuationRefused
from agents.core.session_transcript import read_page_rows, reader_scanner, redact_row

logger = logging.getLogger("jarvis.history_search")

_SEARCH_PAGE_BUDGET = 100
_SEED_SCAN_MAX_ROWS = 10_000
_SEED_SCAN_SECONDS = 3.0
_SEED_MAX_MATCHES = 5_000
#: One search's share of gathering what full chats dropped before those messages were kept.
_SETTLE_SECONDS = 2.0
#: How long a page waits for a conversation that is answering before it goes on without it.
#: A turn that searches holds its own lease, so two searching turns must not wait on each
#: other for the length of a turn.
_BUSY_WAIT_SECONDS = 0.5
MAX_READ_CHARS = 2_000
#: What a model that may answer from elsewhere sees in place of such a message or title.
HELD_LOCAL = "[held: may have been said with a strictly local agent]"
#: A read cursor covers the stored text before it. It is keyed so that it cannot be used to
#: guess what redaction hides; it ends with the process.
_READ_KEY = secrets.token_bytes(32)


class SearchChanged(Exception):
    """The cursor no longer identifies the same ranked candidate prefix."""


class HistoryUnavailable(Exception):
    """No such conversation for this caller, or it cannot be read now."""


class TurnNotFound(Exception):
    """The conversation has no such message."""


def _cursor(position, material):
    digest = hashlib.sha256(json.dumps(material).encode()).hexdigest()
    return f"{position}.{digest}"


def _search_cursor(terms, candidates, position, session_id, role, saved_only=False):
    prefix = [(c["session_id"], c["turn"], c["role"]) for c in candidates[:position + 1]]
    material = [terms, prefix] if session_id is None and role is None else [terms, session_id, role, prefix]
    return _cursor(position, ["saved", material] if saved_only else material)


def _start(cursor, count, digest):
    """The position *cursor* names, once ``digest(position)`` says it still holds there."""
    if not cursor:
        return 0
    start = int(cursor.split(".", 1)[0])
    if start >= count or cursor != digest(start):
        raise SearchChanged
    return start


def _has_snapshot(session_id):
    return (persistence.memory_dir() / f"{session_id}.json").is_file()


async def _read_rows(orch, session_id, local_reader):
    rows = await read_page_rows(orch, session_id, max_wait=_BUSY_WAIT_SECONDS)
    return [{**row, "held": False} for row in rows] if local_reader else rows


def _seed_search_candidates(checkpoints, terms, seen_pairs, session_id=None, role=None):
    """Find unopened imported/continued seeds, reporting when coverage is incomplete."""
    from agents.core.memory.session_search import _match_turn

    conn = getattr(checkpoints, "_conn", None)
    lock = getattr(checkpoints, "_lock", None)
    if conn is None or lock is None:
        return [], False
    deadline = time.monotonic() + _SEED_SCAN_SECONDS
    with lock:
        rows = conn.execute(
            "SELECT session_id, instance_id FROM ("
            "  SELECT i.session_id, i.instance_id, COALESCE(s.started_at, i.created_at) AS ts "
            "  FROM session_imports i JOIN sessions s ON s.id = i.session_id AND s.instance_id = i.instance_id "
            "  WHERE (? IS NULL OR i.session_id = ?) "
            "  UNION ALL "
            "  SELECT c.session_id, c.instance_id, COALESCE(s.started_at, c.created_at) AS ts "
            "  FROM session_continuations c JOIN sessions s ON s.id = c.session_id AND s.instance_id = c.instance_id "
            "  WHERE (? IS NULL OR c.session_id = ?)"
            ") ORDER BY ts DESC, session_id DESC LIMIT ?",
            (session_id, session_id, session_id, session_id, _SEED_SCAN_MAX_ROWS + 1),
        ).fetchall()
    capped = len(rows) > _SEED_SCAN_MAX_ROWS
    out = []
    seen_sids = set()
    mem_dir = persistence.memory_dir()
    for sid, instance in rows[:_SEED_SCAN_MAX_ROWS]:
        if time.monotonic() >= deadline:
            return out, True
        if sid in seen_sids:
            continue
        seen_sids.add(sid)
        if (mem_dir / f"{sid}.json").is_file():
            continue
        with lock:
            row = conn.execute(
                "SELECT seed_json FROM session_imports WHERE session_id=? AND instance_id=? "
                "UNION ALL SELECT seed_json FROM session_continuations WHERE session_id=? AND instance_id=? LIMIT 1",
                (sid, instance, sid, instance),
            ).fetchone()
        if row is None:
            continue
        try:
            seed_turns = json.loads(row[0])
        except (TypeError, ValueError):
            continue
        if not isinstance(seed_turns, list):
            continue
        for idx, turn in enumerate(seed_turns):
            if time.monotonic() >= deadline:
                return out, True
            if (sid, idx) in seen_pairs or not isinstance(turn, dict):
                continue
            if _match_turn(turn, terms, role) is not None:
                if len(out) >= _SEED_MAX_MATCHES:
                    return out, True
                seen_pairs.add((sid, idx))
                out.append({"session_id": sid, "turn": idx, "role": turn.get("role")})
    return out, capped


def _hit(scanner, row, terms, role, for_model):
    """The search hit for one current message, or None when it may not be shown or, once
    redacted, no longer matches."""
    from agents.core.memory.session_search import _match_turn, _snippet

    row = redact_row(scanner, dict(row))
    matched = _match_turn(row, terms, role)
    if matched is None or detect_injection_normalized(row["content"]):
        return None
    _, first, redacted = matched
    hit = {**{key: row[key] for key in ("turn", "role", "timestamp", "agent_id")}, "snippet": _snippet(redacted, first)}
    return {**hit, "untrusted_source": not row["trusted"]} if for_model else hit


async def search_page(orch, query, *, limit, cursor=None, session_id=None, role=None, for_model=False,
                      saved_only=False, local_reader=True):
    """Return one page, rechecking candidates against redacted current history."""
    from agents.core.memory.session_search import INDEX_TOLD, owner_candidates, preflight

    clean = preflight({"query": query, "limit": limit, "session_id": session_id, "role": role})
    settled = await asyncio.to_thread(earlier_turns.settle_all, orch.checkpoints, seconds=_SETTLE_SECONDS)
    candidates = await asyncio.to_thread(owner_candidates, clean["query"],
                                          session_id=session_id, role=role, open_only=not local_reader)
    terms = candidates["terms"]
    seen_pairs = {(c["session_id"], c["turn"]) for c in candidates["hits"]}
    seed_hits, seed_capped = ([], False) if saved_only else await asyncio.to_thread(
        _seed_search_candidates, orch.checkpoints, terms, seen_pairs, session_id, role
    )
    combined = list(candidates["hits"]) + seed_hits

    def cursor_at(position):
        return _search_cursor(terms, combined, position, session_id, role, saved_only)

    start = _start(cursor, len(combined), cursor_at)
    scanner = reader_scanner(orch.checkpoints)
    read = {}  # one read, and at most one wait, per conversation on the page
    hits = []
    unavailable = False
    next_cursor = None
    page_stop = None
    for pos in range(start, len(combined)):
        if pos - start >= _SEARCH_PAGE_BUDGET:
            page_stop = "page_budget"
            next_cursor = cursor_at(pos)
            break
        candidate = combined[pos]
        if candidate.get("injection_flagged"):
            continue
        sid = candidate["session_id"]
        if sid not in read:
            try:
                read[sid] = {row["turn"]: row for row in await _read_rows(orch, sid, local_reader)}
            except ContinuationRefused:
                read[sid] = {}
                unavailable = True
        row = read[sid].get(candidate["turn"])
        if row is None or row["role"] != candidate["role"] or row["held"]:
            continue
        hit = await asyncio.to_thread(_hit, scanner, row, terms, role, for_model)
        if hit is None:
            continue
        if len(hits) == clean["limit"]:
            page_stop = "limit"
            next_cursor = cursor_at(pos)
            break
        hits.append({"session_id": sid, **hit})
    stopped_by = candidates["stopped_by"] or (
        "indexing" if not settled else
        "scan_cap" if seed_capped else
        "history_unavailable" if unavailable else page_stop
    )
    result = {"hits": hits, "truncated": stopped_by is not None, "stopped_by": stopped_by}
    if (state := candidates.get("index")) in INDEX_TOLD:
        result["index"] = state                  # H693: the saved chats answered, not the index alone
    if next_cursor:
        result["next_cursor"] = next_cursor
    return result


async def read_page(orch, session_id, *, limit, cursor=None, around_turn=None, around_timestamp=None,
                    role=None, saved_only=False, local_reader=True):
    """Return *limit* messages of one conversation for a model, oldest first.

    A cursor stays valid while the messages before it are the same, so a chat that grows can be
    read on, a full one too. *around_turn* centres the page on that message; with
    *around_timestamp* (both come with a hit) it is found by its time, so also after a chat
    from an older version got its first messages back, and is TurnNotFound once it is gone.
    """
    if saved_only and not await asyncio.to_thread(_has_snapshot, session_id):
        raise HistoryUnavailable
    try:
        rows = await _read_rows(orch, session_id, local_reader)
    except ContinuationRefused as exc:
        raise HistoryUnavailable from exc
    if role is not None:
        rows = [row for row in rows if row["role"] == role]

    def cursor_at(position):
        before = [(row["turn"], row["role"], row["content"]) for row in rows[:position]]
        material = json.dumps(["read", saved_only, session_id, role, before]).encode()
        return f"{position}.{hmac.new(_READ_KEY, material, hashlib.sha256).hexdigest()}"

    def page():
        start = _start(cursor, len(rows), cursor_at)
        if around_turn is not None:
            named = [i for i, row in enumerate(rows)
                     if (row["turn"] == around_turn if around_timestamp is None
                         else row["timestamp"] == around_timestamp)]
            if not named:
                raise TurnNotFound
            found = min(named, key=lambda i: abs(rows[i]["turn"] - around_turn))
            start = max(0, min(found - limit // 2, len(rows) - limit))
        scanner = reader_scanner(orch.checkpoints)
        result = {"session_id": session_id, "total_messages": len(rows),
                  "messages": [_message(scanner, session_id, row) for row in rows[start:start + limit]]}
        if start + limit < len(rows):
            result["next_cursor"] = cursor_at(start + limit)
        return result

    return await asyncio.to_thread(page)


def _message(scanner, session_id, row):
    row = redact_row(scanner, dict(row))
    message = {"session_id": session_id, **{key: row[key] for key in ("turn", "role", "timestamp", "agent_id")},
               "untrusted_source": not row["trusted"]}
    return {**message, "text": HELD_LOCAL} if row["held"] else _model_text(message, "text", row["content"])


def _model_text(row, key, text):
    """Put stored *text* on *row* the way a search hit carries it: bounded, never flagged text."""
    if detect_injection_normalized(text):
        return {**row, key: REDACTION, "injection_flagged": True}
    row = {**row, key: text[:MAX_READ_CHARS]}
    return {**row, f"{key}_truncated": True} if len(text) > MAX_READ_CHARS else row


def _listed(checkpoints, wanted, saved_only):
    """The first *wanted* conversations: active ones newest first, then archived ones."""
    rows = []
    for archived in (False, True):
        before, more = None, True
        while more and len(rows) < wanted:
            page, more = checkpoints.get_sessions_page(100, archived=archived, before=before)
            if page:
                before = (page[-1].get("started_at"), page[-1]["id"])
            rows += [(row, archived) for row in page if not saved_only or _has_snapshot(row["id"])]
    return rows[:wanted]


def _title_held(row):
    """Whether a conversation's title may repeat held text. One the hub made from the first
    question is shown only when that question was recorded as open: the question itself may have
    dropped out of a full chat. One the owner typed or imported is held while a kept message is,
    or when the messages cannot be read; so is the name a continued chat has from it."""
    from agents.core.memory.session_index import MAX_INDEX_SNAPSHOT_BYTES, read_history
    from agents.core.session_titles import OPEN_TITLE, TITLE_ORIGIN, TYPED_TITLES

    meta = json.loads(row["metadata"])
    if meta.get("title_source") not in TYPED_TITLES and meta.get(TITLE_ORIGIN) not in TYPED_TITLES:
        return meta.get(OPEN_TITLE) is not True
    payload, _ = read_history(persistence.memory_dir() / f"{row['id']}.json", MAX_INDEX_SNAPSHOT_BYTES)
    return payload is None or any(held_turns(payload["turns"]))


def _listing(checkpoints, scanner, row, archived, local_reader):
    """What a model sees of one listed conversation."""
    from agents.core.foreign_history import status
    from agents.core.session_titles import title_fields

    listed = {"session_id": row["id"], "started_at": row.get("started_at"), "archived": archived,
              "untrusted_source": status(checkpoints, row["id"]).tainted}
    title = title_fields(row.get("metadata"))["title"]
    if title and not local_reader and _title_held(row):
        return {**listed, "title": HELD_LOCAL}
    return _model_text(listed, "title", scanner.redact(title))


async def list_page(orch, *, limit, cursor=None, saved_only=False, local_reader=True):
    """Return *limit* conversations for a model to choose from, with their titles. One whose
    origin record is inconsistent is left out, and the page then says it is incomplete."""
    from agents.core.foreign_history import ForeignHistoryRefused

    position = int(cursor.split(".", 1)[0]) if cursor else 0
    if position > _SEED_SCAN_MAX_ROWS:
        raise SearchChanged
    rows = await asyncio.to_thread(_listed, orch.checkpoints, position + limit + 1, saved_only)

    def cursor_at(at):
        return _cursor(at, ["list", saved_only, [(row["id"], archived) for row, archived in rows[:at + 1]]])

    start = _start(cursor, len(rows), cursor_at)
    scanner = reader_scanner(orch.checkpoints)
    result = {"sessions": []}
    for row, archived in rows[start:start + limit]:
        try:
            result["sessions"].append(await asyncio.to_thread(
                _listing, orch.checkpoints, scanner, row, archived, local_reader))
        except ForeignHistoryRefused:
            logger.warning("a conversation was left out of a history page: its origin record is inconsistent")
            result.update(truncated=True, stopped_by="history_unavailable")
    if len(rows) > start + limit:
        result["next_cursor"] = cursor_at(start + limit)
    return result
