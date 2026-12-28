"""Owner-only projection of the exact session's retained conversation text.

This is neither the compacted archive nor the opt-in training trajectory store.
Loading uses the existing identity/import/rewind fences and never resumes a session.
"""

import asyncio
import hashlib
import json
import logging
from contextlib import asynccontextmanager

from .memory import earlier_turns, persistence
from .memory.manager import RewindRefused
from .persistence.shared_file import reading
from .security.scanner import SecretScanner
from .session_continuation import (
    MAX_TURNS,
    ContinuationRefused,
    identity,
    load_for_paging,
    prepare_session,
)
from .validation import is_valid_session_id

logger = logging.getLogger("jarvis.session_transcript")

MAX_TRANSCRIPT_TURNS = MAX_TURNS
MAX_TRANSCRIPT_BYTES = 2 * 1024 * 1024


def _encode(document):
    raw = json.dumps(document, ensure_ascii=False, allow_nan=False,
                     separators=(",", ":")).encode("utf-8")
    if len(raw) > MAX_TRANSCRIPT_BYTES:
        raise ContinuationRefused("transcript_too_large", 413)
    return raw


def _revision(identity_value, session_id, row):
    material = [identity_value[0].isoformat(), identity_value[1], session_id,
                row["turn"], row["role"], row["timestamp"], row["agent_id"], row["content"]]
    return hashlib.sha256(json.dumps(material, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


async def read_transcript(orch, session_id, *, references=False, transfer=False, read_state=False,
                          page=False, from_turn=None):
    """Return bounded UTF-8 JSON while holding the addressed session's turn lease."""
    async with reviewed_transcript(orch, session_id, references=references, transfer=transfer,
                                   page=page, from_turn=from_turn) as (raw, expected, history):
        if read_state:
            from .session_read_state import read_state_locked

            cp = orch.checkpoints
            with reading(cp) as conn:
                state = read_state_locked(conn, session_id, expected[1], history)
            return _encode({**json.loads(raw), **state})
        return raw


@asynccontextmanager
async def _leased(orch, session_id, **lease):
    """Hold the turn lease of one existing session and yield the identity it has now."""
    if not is_valid_session_id(session_id):
        raise ContinuationRefused("invalid_identifier", 422)
    async with orch.turn_lease(session_id, reads=True, **lease) as acquired:
        if not acquired:
            raise ContinuationRefused("source_busy")
        cp = orch.checkpoints
        if cp._conn is None:
            raise ContinuationRefused("continuation_unavailable", 503)
        with reading(cp) as conn:
            expected = identity(conn, session_id)
            if expected is None:
                raise ContinuationRefused("session_not_found", 404)
        yield expected


def read_whole(orch, session_id, instance, window):
    """``(turns, first, complete)``: the stored rows of the whole chat, the number of the first
    message of *window*, the messages it still loads (H640), and whether no message is known to
    be missing. The others come from its record of earlier messages."""
    earlier_turns.settle_one(orch.checkpoints, session_id, instance)
    return earlier_turns.joined(
        persistence.memory_dir(), {"session_id": session_id, "instance_id": instance, "turns": window})


def whole_history(orch, session_id, instance, window):
    """The ``(turns, first)`` of :func:`read_whole`."""
    return read_whole(orch, session_id, instance, window)[:2]


def _lineage(orch, session_id, foreign, history):
    """An imported chat's older messages pass the same check as those it still loads."""
    from .foreign_history import validate_turn_lineage

    if foreign:
        validate_turn_lineage(orch.checkpoints, session_id, history)


def _rows(history, ineligible, *, references):
    """The user and assistant turns of *history*, and for each whether it may be cited as the
    owner's own: nothing after foreign, image-derived or quoted text may."""
    turns, eligible = [], []
    for turn, row in enumerate(history):
        if not isinstance(row, dict) or row.get("role") not in {"user", "assistant", "system"}:
            raise ContinuationRefused("invalid_history")
        if row["role"] == "system":
            continue
        if references and (row.get("media") or row.get("foreign_origin") or row.get("history_source")):
            ineligible = True
        content, agent, timestamp = row.get("content"), row.get("agent_id"), row.get("timestamp")
        if (not isinstance(content, str) or not isinstance(timestamp, str)
                or (agent is not None and not isinstance(agent, str))):
            raise ContinuationRefused("invalid_history")
        turns.append({"turn": turn, "role": row["role"], "content": content,
                      "agent_id": agent, "timestamp": timestamp})
        eligible.append(not ineligible)
    return turns, eligible


async def _mark_cut_off(cp, session_id, instance, history, turns):
    """H678: a question whose reply was cut off says so here too, with the words that are kept.
    A copy or an import (``transfer``) holds only what the conversation itself holds."""
    from .memory.interrupted import for_display

    shown = await for_display(cp, session_id, instance, history)
    for row in turns:
        cut = shown[row["turn"]].get("interrupted_reply")
        if cut and not cut.get("live"):
            row["interrupted_reply"] = dict(cut)


def reader_scanner(checkpoints):
    """The scanner for text that the owner reads: the IDs of this hub's own conversations stay as they
    are, as in the answer of /title. The IDs are read once, when a text has something like one."""
    held = None

    def ours(session_id):
        nonlocal held
        if held is None:
            try:
                held = checkpoints.session_ids()
            except Exception:        # noqa: BLE001 - unknown IDs stay masked
                logger.debug("the IDs of the conversations could not be read", exc_info=True)
                held = frozenset()
        return session_id in held

    scanner = SecretScanner()
    scanner.own_ids = ours
    return scanner


def redact_row(scanner, row):
    """Mask recognized secrets in the text fields of *row*, in place."""
    for field in ("content", "agent_id", "timestamp"):
        if row[field] is not None:
            value = scanner.redact(row[field])
            if not isinstance(value, str):
                raise RuntimeError("transcript redaction unavailable")
            row[field] = value
    return row


def _page(turns, from_turn):
    """``(positions, next)``: the rows of *turns* on one page and the number the next page
    starts at. Without *from_turn* it is the last page."""
    room = MAX_TRANSCRIPT_BYTES - 4096      # the document around the rows

    def cost(row):
        return len(json.dumps(row, ensure_ascii=False).encode("utf-8", "replace")) + 80

    if from_turn is None:
        start = len(turns)
        while start and len(turns) - start < MAX_TRANSCRIPT_TURNS:
            room -= cost(turns[start - 1])
            if room < 0 and start < len(turns):
                break
            start -= 1
        return range(start, len(turns)), None
    start = next((index for index, row in enumerate(turns) if row["turn"] >= from_turn), len(turns))
    end = start
    while end < len(turns) and end - start < MAX_TRANSCRIPT_TURNS:
        room -= cost(turns[end])
        if room < 0 and end > start:
            break
        end += 1
    return range(start, end), turns[end]["turn"] if end < len(turns) else None


async def read_page_rows(orch, session_id, *, max_wait):
    """All turns of a chat for a reader that shows a page of them at a time.

    The same identity, import and rewind fences as a transcript, but without a transcript's
    size limits: a chat the owner keeps longer than a copy may be is still searched and read.
    The text here is NOT redacted; pass every row that is shown through :func:`redact_row`.
    ``trusted`` is False for a row that could not be cited, ``held`` True for one that a model
    which may answer from elsewhere must not see (``local_hold``). *max_wait* bounds the wait for a
    conversation that is answering.
    """
    from .foreign_history import ForeignHistoryRefused, status_locked
    from .memory.local_hold import held_turns

    cp = orch.checkpoints
    async with _leased(orch, session_id, max_wait=max_wait) as expected:
        try:
            async with orch.memory._lock:
                orch.memory._ensure_rewind_ready(session_id, activate=False)
            history = await load_for_paging(orch, session_id)
            with reading(cp) as conn:
                if identity(conn, session_id) != expected:
                    raise ContinuationRefused("history_identity_changed")
                foreign = status_locked(conn, session_id).tainted
            history, _first = await asyncio.to_thread(whole_history, orch, session_id, expected[1], history)
            await asyncio.to_thread(_lineage, orch, session_id, foreign, history)
        except (RewindRefused, ForeignHistoryRefused) as exc:
            raise ContinuationRefused("invalid_history") from exc
    turns, eligible = _rows(history, foreign, references=True)
    held = held_turns(history)
    return [{**turn, "trusted": trusted, "held": held[turn["turn"]]}
            for turn, trusted in zip(turns, eligible, strict=True)]


@asynccontextmanager
async def reviewed_transcript(orch, session_id, *, references=False, transfer=False, page=False, from_turn=None):
    """Keep the same turn lease through a caller's checked copy or move.

    The text is that of the messages the chat still loads, and is refused when they are more
    than a copy may hold. With *page* it is never too many: the newest messages that fit, or
    those from number *from_turn* on. The document then says in ``earlier_turns`` how many
    messages come before it, and in ``next_turn`` where the next page starts."""
    async with _leased(orch, session_id) as expected:
        cp = orch.checkpoints
        try:
            # Cold rewind snapshots are quarantined by ConversationMemory until the
            # manager verifies their durable head. Restore through that protocol
            # before prepare_session sees a cached copy, preserving active selection.
            async with orch.memory._lock:
                orch.memory._ensure_rewind_ready(session_id, activate=False)
            await prepare_session(orch, session_id)
            history = await orch.memory.get_history(session_id)
        except RewindRefused as exc:
            raise ContinuationRefused("invalid_history") from exc
        with reading(cp) as conn:
            if identity(conn, session_id) != expected:
                raise ContinuationRefused("history_identity_changed")
        if not isinstance(history, list):
            raise ContinuationRefused("invalid_history")
        if len(history) > MAX_TRANSCRIPT_TURNS and not page:
            raise ContinuationRefused("transcript_too_large", 413)
        from .foreign_history import ForeignHistoryRefused, status_locked
        try:
            with reading(cp) as conn:
                foreign = status_locked(conn, session_id).tainted
            whole, first = await asyncio.to_thread(whole_history, orch, session_id, expected[1], history)
            await asyncio.to_thread(_lineage, orch, session_id, foreign, whole)
        except ForeignHistoryRefused as exc:
            raise ContinuationRefused("invalid_history") from exc
        turns, eligible = _rows(whole, references and foreign, references=references)
        if page and not references:
            await _mark_cut_off(cp, session_id, expected[1], whole, turns)
        after = None
        if page:
            shown, after = _page(turns, from_turn)
        else:
            shown = [index for index, row in enumerate(turns) if row["turn"] >= first]
        turns, eligible = [turns[index] for index in shown], [eligible[index] for index in shown]
        document = {"schema_version": 1, "session_id": session_id,
                    "scope": "retained_current_history", "redacted": True,
                    "turn_count": len(turns), "turns": turns}
        if shown and shown[0] and not transfer:
            document["earlier_turns"] = shown[0]
        if from_turn is not None:
            document["from_turn"] = from_turn
        if after is not None:
            document["next_turn"] = after
        # Refuse a large projection before running the scanner, and again after it.
        _encode(document)
        # Another hub, where a copy may go, does not know the IDs of this one, and checks the text.
        scanner = SecretScanner() if transfer else reader_scanner(cp)
        for row, can_reference in zip(turns, eligible, strict=True):
            redact_row(scanner, row)
            if "interrupted_reply" in row:
                row["interrupted_reply"]["text"] = scanner.redact(row["interrupted_reply"]["text"])
            if references and can_reference:
                row["reference_revision"] = _revision(expected, session_id, row)
        with reading(cp) as conn:
            if identity(conn, session_id) != expected:
                raise ContinuationRefused("history_identity_changed")
            if transfer:
                from .session_import import placement_fields
                row = conn.execute("SELECT metadata FROM sessions WHERE id=?", (session_id,)).fetchone()
                placement = placement_fields(json.loads(row[0] or "{}"))
                if placement["title"]:
                    placement["title"] = scanner.redact(placement["title"])
                document.update(schema_version=2, placement=placement)
        if transfer:
            # Local turn numbers are not references in a different profile.
            for row in turns:
                del row["turn"]
        raw = _encode(document)
        if transfer:
            from .session_import import prepare_transfer
            try:
                prepare_transfer(raw.decode("utf-8"))
            except ForeignHistoryRefused as exc:
                raise ContinuationRefused("not_transferable", exc.status) from exc
        yield raw, expected, history


async def resolve_history_reference(orch, reference):
    """Verify a reviewed, native source and return data for the fenced chat attachment."""
    from .security.quarantine import detect_injection_normalized

    document = json.loads(await read_transcript(orch, reference.session_id, references=True,
                                                page=True, from_turn=reference.turn))
    row = next((row for row in document["turns"] if row["turn"] == reference.turn), None)
    if row is None or row.get("reference_revision") != reference.revision:
        raise ContinuationRefused("history_source_changed", 409)
    if detect_injection_normalized(row["content"]):
        raise ContinuationRefused("history_source_untrusted", 409)
    if reference.excerpt not in row["content"]:
        raise ContinuationRefused("history_excerpt_changed", 409)
    trust = getattr(orch, "session_trust", None)
    if callable(trust) and await asyncio.to_thread(trust, reference.session_id) == "unclean":
        raise ContinuationRefused("history_source_untrusted", 409)
    citation = {"session_id": reference.session_id, "message": row["turn"] + 1,
                "role": row["role"], "agent_id": row["agent_id"], "timestamp": row["timestamp"]}
    return {"name": f"History {reference.session_id} #{row['turn'] + 1}",
            "text": f"Source: {json.dumps(citation, ensure_ascii=False)}\n\n{reference.excerpt}"}, {
                "session_id": reference.session_id, "turn": row["turn"],
                "revision": reference.revision, "role": row["role"]}
