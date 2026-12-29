"""session_search.py — the model searches what was actually said (Hermes absorption 3a).

Recall is rich over *derived* facts — entities, the bitemporal graph, episodes — and had
nothing over the raw transcripts: "what did we decide about the dentist" had no tool to
answer it. This is a read-only, local search of the session snapshots ``save_memory``
writes (``<sid>.json`` in the data root), offered to the tool loop as ``session_search``.

H574 — the search runs on the CJK-aware FTS5 index over every session
(``session_index``: one row per turn, CJK runs as unigrams + bigrams, the rest as
``unicode61`` words), so a 1-2 character CJK keyword reaches the whole history, not the
newest :data:`MAX_SESSIONS`. A CJK keyword narrows through its n-grams, any other keyword
through its ``unicode61`` words (the last one as a prefix), and every candidate is then
re-checked for each keyword as a substring of the turn, so the index never adds a hit the
scan would not. Because the index matches non-CJK keywords from the start of a word, a
keyword that begins inside a word (``ntist`` for ``dentist``) is found only by the scan.
When this SQLite has no FTS5 (or the index cannot be opened, or another connection holds
its lock past :data:`INDEX_BUSY_SECONDS`), the bounded scan below answers instead;
``engine`` in the result says which ran. Bringing the index in step is bounded too
(:data:`MAX_INDEX_SECONDS`): snapshots the sync did not reach are answered by the scan,
and ``stopped_by="indexing"`` says when that scan could not cover them all.

Containment, in the same spirit as the file tools:

* only files ``session_files`` recognises as sessions are read (name rule *and* payload
  rule), inside the data root; the scan reads them newest first, at most
  :data:`MAX_SESSIONS` of them and none over :data:`MAX_SNAPSHOT_BYTES`, and the index
  path reads at most :data:`MAX_INDEX_CANDIDATES` candidate turns;
* every hit is a bounded snippet, never the turn; a query is keywords that must all
  appear in one turn, never a regex (Python's ``re`` has no time bound);
* retrieved text is untrusted — a turn that trips the injection scanner is redacted the
  way ``rag_tool._sanitize_hit`` redacts a memory hit, says so, and raises the turn's
  recall taint (``recall_taint.mark_turn_recall_tainted``) so an action the model
  proposes after reading it is queued for approval rather than auto-executed;
* the scan has a wall-clock deadline; either path reports ``truncated`` when a cap
  stopped it.

H437 - in the hub the tool has four shapes, told apart by which arguments are set: a
``query`` searches, a ``session_id`` alone reads that conversation from its start, with
``around_turn`` it reads the messages around one of them, and no argument at all lists
conversations. Every shape is paged, under the caller's own authority (``history_search``):
guests cannot use the tool (a voice turn is one), a strictly local owner web turn also
reaches unopened imports and keeps the answer private, and any other permitted turn reaches
saved snapshots only. Unless the turn is bound to this machine, what was said with a
strictly local agent is held back from it.
"""

from __future__ import annotations

import asyncio
import logging
import re
import sqlite3
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from agents.core.memory import local_hold, session_index
from agents.core.memory.cjk_fts import has_cjk, match_expression, normalize, split_script_boundaries
from agents.core.memory.persistence import memory_dir
from agents.core.security.quarantine import detect_injection
from agents.core.security.rag_guard import REDACTION
from agents.core.security.recall_taint import mark_turn_recall_tainted
from agents.core.session_files import is_session_stem
from agents.core.tool_rpc import ToolRPCValidationError
from agents.core.validation import is_valid_session_id

logger = logging.getLogger("jarvis.session_search")

TOOL_NAME = "session_search"
CAPABILITY_ID = "tool:session_search"
MAX_QUERY_CHARS = 256
MAX_TERMS = 8
DEFAULT_LIMIT = 5
MAX_LIMIT = 20
#: Messages in a page read around one of them: five on each side.
WINDOW_LIMIT = 11
MAX_AROUND_TURN = 1_000_000
MAX_TIMESTAMP_CHARS = 64
MAX_SESSIONS = 200
MAX_SNAPSHOT_BYTES = 8_000_000
MAX_TURN_CHARS = session_index.MAX_TURN_CHARS
MAX_INDEX_CANDIDATES = 5_000
MAX_TERM_SCORE = 10
SNIPPET_CHARS = 240
MAX_SEARCH_SECONDS = 5.0
#: The index path's share of :data:`MAX_SEARCH_SECONDS` for bringing the index in step
#: (a first search over a large history); the snapshots it does not reach are scanned.
MAX_INDEX_SECONDS = 2.0
#: How long a search waits on another connection's index lock before it scans instead.
INDEX_BUSY_SECONDS = 1.0
ROLES = ("user", "assistant")
CURSOR_PATTERN = r"^[1-9][0-9]{0,8}\.[0-9a-f]{64}$"

INPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "query": {"type": "string", "minLength": 1, "maxLength": MAX_QUERY_CHARS},
        "limit": {"type": "integer", "minimum": 1, "maximum": MAX_LIMIT},
        "session_id": {"type": "string", "minLength": 1, "maxLength": 128},
        "role": {"type": "string", "enum": list(ROLES)},
        "around_turn": {"type": "integer", "minimum": 0, "maximum": MAX_AROUND_TURN},
        "around_timestamp": {"type": "string", "minLength": 1, "maxLength": MAX_TIMESTAMP_CHARS},
        "cursor": {"type": "string", "maxLength": 74},
    },
    "additionalProperties": False,
}

DESCRIPTION = (
    "Find and read past conversations. With query, search saved text for all its words in "
    "one turn. With session_id alone, read that conversation from the start; add around_turn "
    "and around_timestamp (a hit's turn and timestamp) to read the messages around it. With no arguments, list conversations. "
    "Pass next_cursor as cursor with the same query and filters to continue. Restart on "
    "search_changed. In a strictly local owner web chat, this includes unopened imports and "
    "returns a private, unsaved reply. Other allowed callers reach saved snapshots only."
)

#: On every page for a model that may answer from elsewhere (``history_search``).
NOT_INCLUDED = ("what was said with a strictly local agent, questions that got no reply, and replies "
                "that do not record which agents took part")


# ── validation ───────────────────────────────────────────────────────────────

def _terms(query: object) -> list[str]:
    if not isinstance(query, str) or not query.strip() or len(query) > MAX_QUERY_CHARS:
        raise ToolRPCValidationError("bad_query")
    if "\x00" in query:
        raise ToolRPCValidationError("bad_query")
    # H574: CJK is written without spaces between scripts, so a keyword is also split
    # where CJK meets non-CJK (``明天dentist`` → ``明天``, ``dentist``); both sides are
    # NFKC- and case-folded, as in the memory store's CJK index.
    terms = list(dict.fromkeys(
        piece
        for part in normalize(query).split() if part
        for piece in split_script_boundaries(part) if piece.strip()
    ))
    if not terms or len(terms) > MAX_TERMS:
        raise ToolRPCValidationError("bad_query")
    return terms


def preflight(args: dict) -> Mapping:
    """Shape check shared by the ToolRPC seam and the function itself."""
    clean: dict[str, Any] = {}
    if "query" in args:
        clean["query"] = args["query"]
        _terms(clean["query"])
    if "limit" in args:
        value = args["limit"]
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ToolRPCValidationError("bad_limit")
        clean["limit"] = min(value, MAX_LIMIT)
    if args.get("session_id") is not None:
        sid = args["session_id"]
        if not isinstance(sid, str) or not is_valid_session_id(sid) or not is_session_stem(sid):
            raise ToolRPCValidationError("bad_session_id")
        clean["session_id"] = sid
    if args.get("role") is not None:
        role = args["role"]
        if role not in ROLES or not {"query", "session_id"} & clean.keys():
            raise ToolRPCValidationError("bad_role")
        clean["role"] = role
    if args.get("around_turn") is not None:
        turn = args["around_turn"]
        if (isinstance(turn, bool) or not isinstance(turn, int) or not 0 <= turn <= MAX_AROUND_TURN
                or "query" in clean or "session_id" not in clean):
            raise ToolRPCValidationError("bad_around_turn")
        clean["around_turn"] = turn
    if args.get("around_timestamp") is not None:
        stamp = args["around_timestamp"]
        if not isinstance(stamp, str) or not 0 < len(stamp) <= MAX_TIMESTAMP_CHARS or "around_turn" not in clean:
            raise ToolRPCValidationError("bad_around_timestamp")
        clean["around_timestamp"] = stamp
    if "cursor" in args:
        cursor = args["cursor"]
        if (not isinstance(cursor, str) or not re.fullmatch(CURSOR_PATTERN, cursor)
                or "around_turn" in clean):
            raise ToolRPCValidationError("bad_cursor")
        clean["cursor"] = cursor
    return clean


# ── the scan ─────────────────────────────────────────────────────────────────

def _candidates(root: Path, session_id: str | None) -> list[Path]:
    if session_id is not None:
        path = root / f"{session_id}.json"
        return [path] if path.is_file() else []
    try:
        files = [p for p in root.glob("*.json") if is_session_stem(p.stem)]
    except OSError:
        return []
    keyed: list[tuple[int, str, Path]] = []
    for path in files:
        try:
            keyed.append((path.stat().st_mtime_ns, path.stem, path))
        except OSError:
            continue
    keyed.sort(reverse=True)
    return [path for _mtime, _stem, path in keyed]


def _snippet(text: str, index: int) -> str:
    if len(text) <= SNIPPET_CHARS:
        return text
    start = max(0, index - SNIPPET_CHARS // 3)
    end = min(len(text), start + SNIPPET_CHARS)
    start = max(0, end - SNIPPET_CHARS)
    out = text[start:end]
    if start > 0:
        out = "…" + out
    if end < len(text):
        out = out + "…"
    return out


def _match_turn(turn: object, terms: list[str], role: str | None) -> tuple[int, int, str] | None:
    """``(score, first_index, hay)`` when every term is in the turn, else None."""
    if not isinstance(turn, dict):
        return None
    if turn.get("role") not in ROLES:
        return None
    content = turn.get("content")
    if not isinstance(content, str) or not content:
        return None
    if role is not None and str(turn.get("role") or "") != role:
        return None
    hay = content[:MAX_TURN_CHARS]
    low = normalize(hay)
    score = 0
    first = len(low)
    for term in terms:
        index = low.find(term)
        if index < 0:
            return None
        first = min(first, index)
        score += min(MAX_TERM_SCORE, low.count(term))
    if len(low) != len(hay):
        first = _original_index(hay, first)
    return score, first, hay


def _original_index(hay: str, folded_index: int) -> int:
    """Where in *hay* the character at *folded_index* of ``normalize(hay)`` came from:
    NFKC and case folding can change the length, so each original character's folded
    length is walked rather than rescaled."""
    seen = 0
    for position, char in enumerate(hay):
        seen += len(normalize(char))
        if seen > folded_index:
            return position
    return len(hay)


def _hit(sid: str, index: int, turn: Mapping, score: int, first: int, hay: str) -> dict[str, Any]:
    """One bounded hit; a turn the injection scanner flags is redacted, never quoted."""
    flags = detect_injection(hay)
    hit: dict[str, Any] = {
        "session_id": sid,
        "turn": index,
        "role": str(turn.get("role") or ""),
        "timestamp": turn.get("timestamp") if isinstance(turn.get("timestamp"), str) else None,
        "agent_id": turn.get("agent_id") if isinstance(turn.get("agent_id"), str) else None,
        "snippet": REDACTION if flags else _snippet(hay, first),
        "score": score,
    }
    if flags:
        hit["injection_flagged"] = True
        hit["flags"] = flags
    if turn.get("media"):
        hit["image_derived"] = True   # H586: a committed image reading is untrusted input
    return hit


Ranked = list[tuple[int, int, int, dict]]


def _scan(root: Path, terms: list[str], role: str | None, session_id: str | None, *,
          paths: list[Path] | None = None,
          deadline: float | None = None, open_only: bool = False) -> tuple[Ranked, int, int, str | None]:
    """The bounded scan of the newest snapshots: the whole answer when there is no FTS5,
    and the index path's answer for the snapshots its sync did not reach (*paths*)."""
    if deadline is None:
        deadline = time.monotonic() + MAX_SEARCH_SECONDS
    ranked: Ranked = []
    scanned = skipped = 0
    stopped_by: str | None = None
    for path in (_candidates(root, session_id) if paths is None else paths):
        if time.monotonic() > deadline:
            stopped_by = "deadline"
            break
        if scanned >= MAX_SESSIONS:
            stopped_by = "max_sessions"
            break
        payload, classification = session_index.read_history(path, MAX_SNAPSHOT_BYTES)
        if payload is None:
            skipped += classification == "skipped"
            continue
        scanned += 1
        skipped += payload["partial"]
        try:
            mtime = path.stat().st_mtime_ns
        except OSError:
            mtime = 0
        sid = str(payload.get("session_id"))
        held = local_hold.held_turns(payload["turns"]) if open_only else None
        for index, turn in enumerate(payload["turns"]):
            if held is not None and held[index]:
                continue
            matched = _match_turn(turn, terms, role)
            if matched is None:
                continue
            score, first, hay = matched
            ranked.append((score, mtime, index, _hit(sid, index, turn, score, first, hay)))
    return ranked, scanned, skipped, stopped_by


#: H693 — what a search says about the index: it was in step, it is still being filled (the
#: rest was read from the saved chats), it was damaged (every match comes from the saved chats
#: and it is made again), this computer or another program keeps it from being used, or the
#: words asked for do not need it.
INDEX_STATES = ("current", "filling", "damaged", "unavailable", "unused")
#: The states a reader is told about.
INDEX_TOLD = ("filling", "damaged", "unavailable")


def match_for_terms(terms: list[str]) -> str | None:
    """The FTS5 ``MATCH`` that narrows to turns that can hold every term, or None when no
    term gives the index anything to match on (punctuation only): then the scan answers.

    A CJK term is its n-grams (``cjk_fts.match_expression``); any other term is one quoted
    phrase of its ``unicode61`` words with the last one as a prefix. Every piece is a
    quoted string, so FTS5 syntax in the owner's words is never parsed."""
    parts: list[str] = []
    for term in terms:
        if has_cjk(term):
            expression = match_expression(term)
            if expression:
                parts.append(expression)
        elif any(char.isalnum() for char in term):
            parts.append('"' + term.replace('"', '""') + '"*')
    return " AND ".join(parts) if parts else None


def _search_index(root: Path, terms: list[str], role: str | None,
                  session_id: str | None, open_only: bool = False,
                  ) -> tuple[tuple[str, Ranked, int, int, str | None] | None, str]:
    """The FTS5 path: ``(match, ranked, scanned, skipped, stopped_by)``, or None when the
    index cannot answer (no FTS5, a busy lock, no matchable term, an SQLite error, lost rows)
    and the scan must; and what the index was good for (:data:`INDEX_STATES`).

    The sync that brings the index in step is bounded by :data:`MAX_INDEX_SECONDS`: the
    snapshots it did not reach (a first search over a large history) are answered by the
    bounded scan within what is left of :data:`MAX_SEARCH_SECONDS`, never from their stale
    rows, and ``stopped_by="indexing"`` says when even that scan could not cover them."""
    match = match_for_terms(terms)
    if match is None:
        return None, "unused"
    started = time.monotonic()
    try:
        conn = session_index.open_index(root, timeout=INDEX_BUSY_SECONDS)
    except session_index.IndexUnavailable as exc:
        logger.info("session index unavailable, scanning instead: %s", exc)
        return None, "unavailable"
    if conn is None:
        return None, "unused"
    state = "damaged" if conn.replaced else "current"
    try:
        synced = session_index.sync(conn, root, deadline=started + MAX_INDEX_SECONDS)
        if session_index.lost_rows(conn):
            logger.warning("the session index lost rows; scanning instead, and it is made again")
            session_index.condemn(conn)
            return None, "damaged"
        rows = conn.execute(
            "SELECT t.stem, t.session_id, t.turn_idx, t.role, t.content, t.ts, t.agent_id, t.media,"
            " s.mtime_ns FROM turn_fts JOIN turns t ON t.id = turn_fts.rowid"
            " JOIN sessions s ON s.stem = t.stem"
            " WHERE turn_fts MATCH ? AND t.role IN ('user','assistant')"
            " AND (? IS NULL OR t.stem = ?) AND (? IS NULL OR t.role = ?)"
            + (f" AND {session_index.OPEN_TURN}" if open_only else "") +  # nosec B608 - a constant; values bound
            " ORDER BY s.mtime_ns DESC, t.turn_idx DESC, t.session_id DESC LIMIT ?",
            (match, session_id, session_id, role, role, MAX_INDEX_CANDIDATES + 1),
        ).fetchall()
        recorded = conn.execute(
            "SELECT stem, indexed, digest, partial FROM sessions WHERE ? IS NULL OR stem = ?",
            (session_id, session_id),
        ).fetchall()
    except sqlite3.Error as exc:
        logger.warning("session index query failed (%s); scanning instead", type(exc).__name__)
        if not session_index.is_damage(exc):
            return None, "unavailable"
        session_index.condemn(conn)
        return None, "damaged"
    finally:
        conn.close()
    pending = [stem for stem in synced["pending"] if session_id is None or stem == session_id]
    unsynced = set(pending)
    scanned = sum(1 for row in recorded if row["indexed"] and row["stem"] not in unsynced)
    skipped = sum(1 for row in recorded if (row["partial"] or not row["indexed"])
                  and row["digest"] != session_index.NON_SESSION_DIGEST
                  and row["stem"] not in unsynced)
    stopped_by = None
    if len(rows) > MAX_INDEX_CANDIDATES:
        rows = rows[:MAX_INDEX_CANDIDATES]
        stopped_by = "max_candidates"
    ranked: Ranked = []
    present: dict[str, bool] = {}
    for row in rows:
        stem = row["stem"]
        if stem in unsynced:
            continue                       # stale rows: the scan below answers for it
        if stem not in present:
            # The rows were synced a moment ago; a snapshot removed since never answers.
            present[stem] = (root / f"{stem}.json").is_file()
        if not present[stem]:
            continue
        turn = {"role": row["role"], "content": row["content"], "timestamp": row["ts"],
                "agent_id": row["agent_id"], "media": bool(row["media"])}
        matched = _match_turn(turn, terms, role)   # the index narrows, the substring decides
        if matched is None:
            continue
        score, first, hay = matched
        index = int(row["turn_idx"])
        ranked.append((score, int(row["mtime_ns"]), index,
                       _hit(str(row["session_id"]), index, turn, score, first, hay)))
    if pending:
        extra, extra_scanned, extra_skipped, scan_stop = _scan(
            root, terms, role, session_id, paths=[root / f"{stem}.json" for stem in pending],
            deadline=started + MAX_SEARCH_SECONDS, open_only=open_only)
        ranked.extend(extra)
        scanned += extra_scanned
        skipped += extra_skipped
        if scan_stop is not None:
            stopped_by = "indexing"
        state = "filling" if state == "current" else state
    return (match, ranked, scanned, skipped, stopped_by), state


def _ranked_search(clean: Mapping, directory: Path | None, *, open_only: bool = False) -> tuple[Ranked, dict]:
    terms = _terms(clean["query"])
    role = clean.get("role")
    root = Path(directory) if directory is not None else memory_dir()
    indexed, state = _search_index(root, terms, role, clean.get("session_id"), open_only)
    if indexed is not None:
        engine = "fts5"
        match, ranked, scanned, skipped, stopped_by = indexed
    else:
        engine, match = "scan", None
        ranked, scanned, skipped, stopped_by = _scan(root, terms, role, clean.get("session_id"),
                                                      open_only=open_only)
    ranked.sort(key=lambda row: (row[0], row[1], row[2], row[3]["session_id"]), reverse=True)
    out = {
        "ok": True,
        "engine": engine,
        "index": state,
        "query": clean["query"],
        "terms": terms,
        "total_matches": len(ranked),
        "sessions_scanned": scanned,
        "sessions_skipped": skipped,
        "truncated": stopped_by is not None,
        "stopped_by": stopped_by,
    }
    if match is not None:
        out["match"] = match
    return ranked, out


def owner_candidates(query: str, *, session_id: str | None = None, role: str | None = None,
                     open_only: bool = False) -> dict:
    """Rank the bounded snapshot pool before the owner route checks readable turns.

    Only the durable transcript reader may supply text to this route. *open_only* leaves held
    turns (``local_hold``) out here, so that neither a position nor a cap counts them.
    """
    ranked, result = _ranked_search({"query": query, "session_id": session_id, "role": role}, None,
                                    open_only=open_only)
    return {
        "terms": result["terms"],
        "index": result["index"],
        "stopped_by": result["stopped_by"] or ("history_unavailable" if result["sessions_skipped"] else None),
        "hits": [{key: hit[key] for key in ("session_id", "turn", "role", "injection_flagged") if key in hit}
                 for _, _, _, hit in ranked],
    }


def search_sessions(
    query: object,
    *,
    directory: Path | None = None,
    limit: int = DEFAULT_LIMIT,
    session_id: str | None = None,
    role: str | None = None,
) -> dict:
    """Search the session snapshots for *query*'s keywords. Never raises for bad input —
    the refusal is a bounded ``reason`` the model can act on."""
    try:
        clean = preflight({"query": query, "limit": limit, "session_id": session_id, "role": role})
    except ToolRPCValidationError as exc:
        return {"ok": False, "reason": exc.reason}
    ranked, out = _ranked_search(clean, directory)
    limit = int(clean["limit"])
    hits = [row[3] for row in ranked[:limit]]
    if any(hit.get("injection_flagged") or hit.get("image_derived") for hit in hits):
        # SEC-B5, as for search_memory: the model is about to read text the scanner
        # flagged, or (H586) an image reading, so this turn's actions land in the
        # approval inbox, not on auto.
        mark_turn_recall_tainted()
    out["hits"] = hits
    if len(ranked) > limit and out["stopped_by"] is None:
        out.update(truncated=True, stopped_by="limit")
    return out


async def _page(orch: Any, args: Mapping, *, saved_only: bool, local_reader: bool) -> dict:
    """One page of the shape *args* ask for, or the reason there is none."""
    from .history_search import (
        HistoryUnavailable,
        SearchChanged,
        TurnNotFound,
        list_page,
        read_page,
        search_page,
    )

    session_id, cursor, around = args.get("session_id"), args.get("cursor"), args.get("around_turn")
    limit = args.get("limit", DEFAULT_LIMIT if around is None else WINDOW_LIMIT)
    scope = {"saved_only": saved_only, "local_reader": local_reader}
    try:
        if "query" in args:
            page = await search_page(orch, args["query"], limit=limit, cursor=cursor, session_id=session_id,
                                     role=args.get("role"), for_model=True, **scope)
        elif session_id is not None:
            page = await read_page(orch, session_id, limit=limit, cursor=cursor, around_turn=around,
                                   around_timestamp=args.get("around_timestamp"), role=args.get("role"), **scope)
        else:
            page = await list_page(orch, limit=limit, cursor=cursor, **scope)
    except SearchChanged:
        return {"ok": False, "reason": "search_changed"}
    except HistoryUnavailable:
        return {"ok": False, "reason": "session_unavailable"}
    except TurnNotFound:
        return {"ok": False, "reason": "turn_not_found"}
    except Exception:
        logger.warning("Retained conversation pages unavailable")
        return {"ok": False, "reason": "session_search_unavailable"}
    if not local_reader:
        # Said on every such page, matching or not: a flag only when something was held
        # back would tell the model that the words it asked for occur there.
        page["not_included"] = NOT_INCLUDED
    return {"ok": True, **page}


# ── the ToolRPC seam ─────────────────────────────────────────────────────────

def register_session_search(server: Any, *, directory: Path | None = None, orch: Any = None,
                            trust: Any = None, is_clean: Any = None) -> str:
    """Expose ``session_search`` on a ToolRPC server (ungated, read-only). H443:
    *trust* (``session_id -> "clean" | "unproven" | "unclean"``, the review ledger's
    standing with the hub's evidence; *is_clean*, a clean-list-only check, is read as
    clean / unproven) — a hit from a conversation known to be unclean (a stranger's, a
    guest's, a channel's, an imported one) makes the result ``tainted``; a hit from one
    merely not proven clean (the owner's own, older than the ledger) does not, and is
    noted on the turn so its own conversation's automatic memory writes are held."""
    from ..learning.memory_proposals import (
        TRUST_UNCLEAN,
        TRUST_UNPROVEN,
        as_trust,
        hits_trust,
        note_unproven_read,
    )

    standing = as_trust(trust if trust is not None else is_clean)

    def posture():
        from ..action_origin import current_action_origin
        from ..orchestrator import current_principal
        from ..tool_profiles import classify_turn

        principal = current_principal()
        return principal, classify_turn(principal, current_action_origin())

    def readable(caller) -> bool:
        # H278: past conversations are the owner's, so not a guest's and not a group's to read.
        return caller.principal != "guest" and caller.audience == "private"

    def visible() -> bool:
        return readable(posture()[1])

    async def _handle(args: dict) -> dict:
        from ..llm.physical_local import physical_local_required
        from . import turn_tools
        from .second_brain import begin_private_read, history_backend_local

        principal, caller = posture()
        if not readable(caller):
            return {"ok": False, "reason": "tool_not_allowed"}
        if orch is not None:
            private = (caller.key == "operator/owner" and principal.channel == "web"
                       and principal.admin is True and history_backend_local())
            if private and not begin_private_read(TOOL_NAME, history_backend_local):
                return {"ok": False, "reason": "private_history_unavailable"}
            result = await _page(orch, args, saved_only=not private, local_reader=physical_local_required())
            if private and result["ok"]:
                result["private"] = True
            if physical_local_required():
                turn_tools.mark_held_read()     # its reply may repeat what is held elsewhere
        elif "query" not in args or "cursor" in args:
            return {"ok": False, "reason": "session_search_unavailable"}   # no hub to page through
        else:
            result = await asyncio.to_thread(
                search_sessions, args.get("query"), directory=directory,
                limit=args.get("limit", DEFAULT_LIMIT), session_id=args.get("session_id"), role=args.get("role"),
            )
        # The mark search_sessions sets runs in to_thread's context copy and cannot reach
        # the turn; declare it on the result, as search_memory does, so the tool loop and
        # the ToolRPC broker raise the turn's origin (H586 image readings, SEC-B5 flags).
        if result.get("ok"):
            hits = [row for key in ("hits", "messages", "sessions") for row in result.get(key, [])]
            verdict = await asyncio.to_thread(hits_trust, hits, standing) if hits else "clean"
            result["tainted"] = (any(hit.get("image_derived") or hit.get("injection_flagged")
                                     or hit.get("untrusted_source") for hit in hits)
                                 or verdict == TRUST_UNCLEAN)
            if verdict == TRUST_UNPROVEN:
                note_unproven_read()
        return result

    server.register_tool(
        TOOL_NAME,
        _handle,
        gated=False,
        description=DESCRIPTION,
        input_schema=INPUT_SCHEMA,
        capability_id=CAPABILITY_ID,
        visible=visible,
        preflight=preflight,
        risk="read_only",  # H325
    )
    return TOOL_NAME


__all__ = [
    "CAPABILITY_ID", "DEFAULT_LIMIT", "DESCRIPTION", "INPUT_SCHEMA", "MAX_LIMIT",
    "MAX_INDEX_CANDIDATES", "MAX_QUERY_CHARS", "MAX_SEARCH_SECONDS", "MAX_SESSIONS", "MAX_SNAPSHOT_BYTES", "MAX_TERMS",
    "ROLES", "SNIPPET_CHARS", "TOOL_NAME", "match_for_terms", "preflight", "register_session_search",
    "search_sessions",
]
