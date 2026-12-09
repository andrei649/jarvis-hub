"""Shared, bounded search pages over owner-readable retained transcripts."""

import asyncio
import hashlib
import json
import time

from agents.core.memory import persistence
from agents.core.security.quarantine import detect_injection_normalized
from agents.core.session_continuation import ContinuationRefused
from agents.core.session_transcript import read_transcript

_SEARCH_PAGE_BUDGET = 100
_SEED_SCAN_MAX_ROWS = 10_000
_SEED_SCAN_SECONDS = 3.0
_SEED_MAX_MATCHES = 5_000


class SearchChanged(Exception):
    """The cursor no longer identifies the same ranked candidate prefix."""


def _search_cursor(terms, candidates, position, session_id, role):
    prefix = [(c["session_id"], c["turn"], c["role"]) for c in candidates[:position + 1]]
    material = [terms, prefix] if session_id is None and role is None else [terms, session_id, role, prefix]
    digest = hashlib.sha256(json.dumps(material).encode()).hexdigest()
    return f"{position}.{digest}"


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


async def search_page(orch, query, *, limit, cursor=None, session_id=None, role=None, for_model=False):
    """Return one page, rechecking candidates against redacted current history."""
    from agents.core.memory.session_search import _match_turn, _snippet, owner_candidates, preflight

    clean = preflight({"query": query, "limit": limit, "session_id": session_id, "role": role})
    candidates = await asyncio.to_thread(owner_candidates, clean["query"],
                                          session_id=session_id, role=role)
    terms = candidates["terms"]
    seen_pairs = {(c["session_id"], c["turn"]) for c in candidates["hits"]}
    seed_hits, seed_capped = await asyncio.to_thread(
        _seed_search_candidates, orch.checkpoints, terms, seen_pairs, session_id, role
    )
    combined = list(candidates["hits"]) + seed_hits
    start = 0
    if cursor:
        start = int(cursor.split(".", 1)[0])
        if start >= len(combined) or cursor != _search_cursor(terms, combined, start, session_id, role):
            raise SearchChanged
    last_sid = None
    turns = {}
    hits = []
    unavailable = False
    next_cursor = None
    page_stop = None
    for pos in range(start, len(combined)):
        if pos - start >= _SEARCH_PAGE_BUDGET:
            page_stop = "page_budget"
            next_cursor = _search_cursor(terms, combined, pos, session_id, role)
            break
        candidate = combined[pos]
        if candidate.get("injection_flagged"):
            continue
        sid = candidate["session_id"]
        if sid != last_sid:
            last_sid = sid
            try:
                history = json.loads(await read_transcript(orch, sid, references=for_model))["turns"]
                turns = {row["turn"]: row for row in history}
            except ContinuationRefused:
                turns = {}
                unavailable = True
        turn = turns.get(candidate["turn"])
        if turn is None or turn["role"] != candidate["role"]:
            continue
        matched = _match_turn(turn, terms, role)
        if matched is None or detect_injection_normalized(turn["content"]):
            continue
        if len(hits) == clean["limit"]:
            page_stop = "limit"
            next_cursor = _search_cursor(terms, combined, pos, session_id, role)
            break
        _, first, redacted = matched
        hit = {"session_id": sid, "turn": turn["turn"], "role": turn["role"],
               "timestamp": turn["timestamp"], "agent_id": turn["agent_id"],
               "snippet": _snippet(redacted, first)}
        if for_model:
            hit["untrusted_source"] = "reference_revision" not in turn
        hits.append(hit)
    stopped_by = candidates["stopped_by"] or (
        "scan_cap" if seed_capped else
        "history_unavailable" if unavailable else page_stop
    )
    result = {"hits": hits, "truncated": stopped_by is not None, "stopped_by": stopped_by}
    if next_cursor:
        result["next_cursor"] = next_cursor
    return result
