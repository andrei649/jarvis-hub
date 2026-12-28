"""H390 — what a compaction leaves in the audit log, and what the chat says about it.

A compaction decides what the model does not read any more. Each one that a request was built from
gets one row in the hash-chained audit log (``context.compacted {...}``): the conversation, how many
messages left, whether a model or the hub's fixed digest wrote the text in their place, why a digest
stood in for the model, the hash of that text and of the summary it was built on, and the revision
of the session store that accepted it. A turn that was refused because its context could not be
prepared gets a ``context.refused {...}`` row with the reason. No row holds text of the conversation.

The chat says it when the summary model was switched on and did not write the summary, and when a
turn was refused. "Recorded" in that line is a check, not a claim: the row was read back from the log
and its hash computed again, the hash in it is the one of the text the model gets, and the session
store holds that revision. When any of it cannot be shown, the line says so. The reply is never lost
or held for more than :data:`RECORD_SECONDS` by its record.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from . import turn_status

logger = logging.getLogger("jarvis.compaction")

COMPACTED = "context.compacted "
REFUSED = "context.refused "
DIGEST_NOTICE = "context_digest"
REFUSED_NOTICE = "context_refused"
#: How long a reply waits for its record. A record that is slower still lands, unconfirmed here.
RECORD_SECONDS = 2.0

#: Why the hub's digest stands where the owner asked for a model's summary.
FALLBACKS = {
    "failed": "The summary model failed",
    "unusable": "The summary model gave no usable text",
    "stalled": "The summary model stopped before it finished",
    "no_model": "There is no model on this computer that can write the summary now",
    "late": "The summary model was not ready in time",
    "paused": "The summary model failed a moment ago and is not asked again for a minute",
}

#: Why a turn was refused, and what to do. The refusal itself is one fixed reply that clients know.
REFUSALS = {
    "too_long": "This message and what goes with it are longer than the model reads at once. Shorten the message, "
                "start again with /new, or choose a model that reads more with /model.",
    "checkpoint": "Older messages have to be kept before they are summarised (Settings, Memory), and that did not "
                  "work. Without a summary the conversation is too long. Try again, or start again with /new.",
    "timeout": "Shortening this conversation took longer than Settings, Memory allows for one pass. Try again, or "
               "start again with /new.",
    "changed": "The conversation changed while this message was being prepared. Send the message again.",
    "handoff": "The last entry of this conversation is a hand-over note, not a message from you. Send your message "
               "again.",
    "route": "The model for this message could not be prepared. Send the message again; if this repeats, choose "
             "another model with /model.",
    "unavailable": "The conversation could not be prepared for the model. Send the message again; if this repeats, "
                   "start again with /new.",
}


def sha(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def fallback_reason(exc: BaseException) -> str:
    """The :data:`FALLBACKS` name of what kept the summary model from answering."""
    from .compaction_hold import NoSummaryModel, SummaryPaused, SummaryStalled, SummaryUnusable

    for kind, reason in ((SummaryPaused, "paused"), (SummaryStalled, "stalled"),
                         (TimeoutError, "late"), (NoSummaryModel, "no_model"), ((SummaryUnusable, ValueError), "unusable")):
        if isinstance(exc, kind):
            return reason
    return "failed"


@dataclass
class Receipt:
    """One accepted compaction on its way into the log."""

    row: dict
    text: str                                           # what stands for the older messages
    held: Callable[[], bool] | None = None              # whether the session store has it
    load: Callable[[], dict | None] | None = None       # reads the row from the store that has it
    quiet: bool = False                                 # the chat was told in another line (H674)
    confirmed: bool = False
    task: asyncio.Task | None = None


def _write(audit: Any, action: str, row: dict) -> bool:
    """Append one row and read it back. Whether the log holds exactly it."""
    if audit is None:
        return False
    from .security.types import SecurityEvent, SecurityEventType

    text = action + json.dumps(row, sort_keys=False, ensure_ascii=True)
    kept = audit.log(SecurityEvent(event_type=SecurityEventType.AUDIT_LOG, timestamp=time.time(), findings=[],
                                   action_taken=text))
    return audit.holds(kept, text)


def _tell(row: dict) -> None:
    """H408: the same event for the hooks, the extensions and the outbound webhooks: numbers and how it was
    done, never a word of the conversation or of the summary."""
    from .extensions.events import tell

    tell("context.compacted", session_id=str(row.get("session") or ""), kind=str(row.get("kind") or ""),
         method=str(row.get("method") or ""), messages_left_out=int(row.get("evicted_turns") or 0))


def _record(audit: Any, receipt: Receipt) -> None:
    try:
        if receipt.load is not None:
            stored = receipt.load()
            if stored is None:
                return
            receipt.row = stored
        _tell(receipt.row)
        logged = _write(audit, COMPACTED, receipt.row)
        receipt.confirmed = (logged and receipt.row.get("summary_sha256") == sha(receipt.text)
                             and (receipt.held is None or receipt.held()))
    except Exception:  # noqa: BLE001 — losing the record is bad, losing the turn is worse
        logger.warning("a compaction was not recorded in the audit log", exc_info=True)


_running: set[asyncio.Task] = set()


def begin(orch: Any, receipt: Receipt) -> Receipt:
    """Start writing *receipt*, off the loop. A turn that is cancelled now does not stop it."""
    audit = getattr(orch, "audit", None)
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        _record(audit, receipt)
        return receipt
    receipt.task = asyncio.create_task(asyncio.to_thread(_record, audit, receipt), name="compaction-record")
    _running.add(receipt.task)
    receipt.task.add_done_callback(_running.discard)
    return receipt


def begin_rolling(orch: Any, checkpoints: Any, clock: Any, summary: str, fallback: str) -> Receipt:
    """The rolling summary of older replies that was accepted on top of *clock*, as it is stored."""
    def load() -> dict | None:
        view = checkpoints.load_micro_view(clock.session_id)
        if view is None or view["summary"] != summary:
            return None                                  # replaced or rewound since: not this one
        revision, sha256 = checkpoints.compaction_identity(clock.session_id)
        return row_for(view["lineage"], kind="rolling", session=clock.session_id,
                       clock_revision=revision, compaction_sha256=sha256)

    return begin(orch, Receipt({"kind": "rolling", "fallback": fallback}, summary, load=load))


async def settle(receipt: Receipt | None) -> str:
    """Wait a moment for the record; say in chat what stood in for the model. The line, or ""."""
    if receipt is None:
        return ""
    if receipt.task is not None:
        await asyncio.wait({receipt.task}, timeout=RECORD_SECONDS)
    line = "" if receipt.quiet else fallback_line(receipt)
    if line:
        from .turn_notices import record_turn_notice

        record_turn_notice(DIGEST_NOTICE, line)
    return line


async def record_command(orch: Any, session_id: str, lineage: dict, stored: str) -> str:
    """``/compress``: the new conversation *session_id* starts with the summary *stored*. What the
    answer says about the record: something when a digest stands in for the model, or when the
    record could not be confirmed."""
    receipt = begin(orch, Receipt(row_for(lineage, kind="command", session=session_id), stored))
    receipt.quiet = True
    await settle(receipt)
    return f" {proof(receipt)}" if receipt.row.get("fallback") or not receipt.confirmed else ""


def done_line(row: dict) -> str:
    """What a compaction a turn made left out, for the line shown while it goes on (H412)."""
    count, images = int(row.get("evicted_turns") or 0), int(row.get("images_dropped") or 0)
    parts = [f"{images} older {'image' if images == 1 else 'images'} left out"] if images else []
    if count:
        cause = FALLBACKS.get(str(row.get("fallback") or ""))
        how = {"model": "summarised", "reused": "covered by the summary there was already",
               "left_out": "left out"}.get(str(row.get("method")), "replaced by a fixed digest")
        what = f"{count} older {'message' if count == 1 else 'messages'}"
        parts.append(f"{cause}: {what} {how}" if cause else f"{what} {how}")
    return "Compacted for this message: " + ("; ".join(parts) or "the older text was shortened")


def fallback_line(receipt: Receipt) -> str:
    cause = FALLBACKS.get(str(receipt.row.get("fallback") or ""))
    if cause is None:
        return ""
    count = int(receipt.row.get("evicted_turns") or 0)
    what = ("the rolling summary holds a fixed digest of older replies" if receipt.row.get("kind") == "rolling"
            else f"a fixed digest of {count} older {'message' if count == 1 else 'messages'} went with this message")
    return (f"{cause}, so {what}. Details can be missing from it; the "
            f"conversation itself is not shortened. {proof(receipt)}")


def proof(receipt: Receipt) -> str:
    if receipt.confirmed:
        return f"Checked and recorded in the audit log ({str(receipt.row.get('summary_sha256'))[:12]})."
    return "This could not be confirmed in the audit log."


async def refuse(orch: Any, exc: BaseException, session_id: Any, *, agent: str = "") -> None:
    """Record a turn refused for its context, and say in chat why."""
    from .turn_notices import record_turn_notice

    reason = getattr(exc, "reason", "")
    reason = reason if reason in REFUSALS else "unavailable"
    record_turn_notice(REFUSED_NOTICE, REFUSALS[reason])
    if turn_status.unfinished(turn_status.COMPACTION):
        turn_status.say(turn_status.COMPACTION, turn_status.DONE, REFUSALS[reason], outcome="refused")
    row = {"session": str(session_id or "")[:128], "reason": reason, **({"agent": str(agent)[:64]} if agent else {})}
    audit = getattr(orch, "audit", None)

    def write() -> None:
        try:
            if not _write(audit, REFUSED, row):
                logger.warning("a refused turn (%s) was not recorded in the audit log", reason)
        except Exception:  # noqa: BLE001
            logger.warning("a refused turn (%s) was not recorded in the audit log", reason, exc_info=True)

    task = asyncio.create_task(asyncio.to_thread(write), name="refusal-record")
    _running.add(task)
    task.add_done_callback(_running.discard)
    await asyncio.wait({task}, timeout=RECORD_SECONDS)


def row_for(lineage: dict, *, kind: str, session: str, **values: Any) -> dict:
    """The audit row of *lineage*. The conversation comes first: :func:`last` finds it by that."""
    return {"session": str(session or "")[:128], "kind": kind, **lineage, **values}


def last(audit: Any, session_id: str) -> dict | None:
    """The newest compaction recorded for *session_id*, and whether its row is still as written."""
    if audit is None or not callable(getattr(audit, "newest", None)):
        return None
    prefix = COMPACTED + '{"session": ' + json.dumps(str(session_id or "")[:128]) + ","
    found = audit.newest(prefix)
    if not isinstance(found, tuple):
        return None
    at, text, verified = found
    try:
        row = json.loads(text[len(COMPACTED):])
    except ValueError:
        return None
    keys = ("kind", "method", "fallback", "written_by", "evicted_turns", "images_dropped", "summary_sha256")
    shown = {"at": at, "verified": verified, **{key: row.get(key) for key in keys},
             **{key: row[key] for key in ("details", "details_kept") if type(row.get(key)) is int}}      # H646
    return {**shown, "words": describe(shown)}


def describe(last_one: dict) -> str:
    """One line about the last compaction, for ``/context`` and the meter page."""
    rolling = last_one.get("kind") == "rolling"
    count, images = int(last_one.get("evicted_turns") or 0), int(last_one.get("images_dropped") or 0)
    how = {"model": "summarised by the cloud model you chose" if last_one.get("written_by") == "cloud-auxiliary"
           else "summarised by the local model",
           "reused": "covered by the summary there was already",
           "left_out": "left out"}.get(str(last_one.get("method")), "replaced by the fixed digest")
    older = "older replies" if rolling else f"{count} older {'message' if count == 1 else 'messages'}"
    parts = [f"{older} {how}"] if count else []
    parts += [f"{images} older {'image' if images == 1 else 'images'} dropped"] if images else []
    cause = FALLBACKS.get(str(last_one.get("fallback") or ""))
    if cause:
        parts.append(cause[0].lower() + cause[1:])
    if last_one.get("details"):
        parts.append(f"{last_one.get('details_kept', 0)} of the {last_one['details']} names, numbers, dates, files and "
                     "links in them stayed in the request")
    check = (f"recorded in the audit log ({str(last_one.get('summary_sha256'))[:12]})" if last_one.get("verified")
             else "its record in the audit log does not match its hash")
    return "; ".join([*parts, check]) + "."
