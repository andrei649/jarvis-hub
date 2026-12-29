"""H064 ``/save``: write this conversation to a JSON file, and hand the file to the chat.

The file is written through the ``report.export`` contract and kernel check of the day
report. With the Action Kernel on, that check asks for a person: ``/save`` then queues one
approval in the irreversible tier (``autonomy.irreversible``) and writes nothing, and
:func:`apply_approved` writes the file once a human has accepted that card. The card names
the conversation, never its words. What is written is the conversation as it stands at that
moment: the command and its answer have already been added to it by then.
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

from . import owner_clock
from .day_report import APPROVAL_REQUIRED, KIND, DayReportExporter
from .session_commands import state_line

logger = logging.getLogger("jarvis.session_save")

_BOUND = ("session_id", "instance", "format", "date", "path", "route")


async def save_command(ctx) -> str:
    """``/save``: this conversation as a JSON file, attached to the chat when it can be."""
    from .session_continuation import ContinuationRefused
    from .session_transcript import read_transcript

    orch, sid = ctx.orch, getattr(ctx.orch, "session_id", None)
    if ctx.principal.scope != "dm":
        return "A conversation is saved only from a private chat, so its text does not reach a group."
    if not sid:
        return "There is no conversation here to save."
    try:
        raw = await read_transcript(orch, str(sid), page=True)
    except ContinuationRefused as exc:
        return f"The conversation was not saved ({exc.reason.replace('_', ' ')})."
    done = await asyncio.to_thread(_exporter(orch).export_transcript, raw)
    if done["ok"]:
        sent = await _attach(orch, ctx.principal, raw, done)
        note = {True: " It is attached here.", None: "",
                False: " It could not be attached here; the file is on the hub."}[sent]
        earlier = json.loads(raw).get("earlier_turns", 0)
        if earlier:
            note += (f" It starts at message {earlier + 1}; `nerva sessions transcript {sid} --all` "
                     "writes the earlier ones too.")
        answer = f"Saved {done['bytes']:,} bytes to {done['path']}. Known secrets are redacted.{note}"
    elif done["reason"] == APPROVAL_REQUIRED:
        answer = await _ask(ctx, str(sid))
    else:
        answer = f"The conversation was not saved ({done['reason']})."
    return f"{answer}\n{await state_line(orch, sid)}"


def _exporter(orch) -> DayReportExporter:
    from .kernel.binding import make_action_kernel

    return DayReportExporter(authorizer=make_action_kernel(orch))


def _adapter(orch, channel: str):
    """The channel's adapter when it can send a file to a chat."""
    adapter = (getattr(orch, "channels", None) or {}).get(channel)
    return adapter if callable(getattr(adapter, "send_file", None)) else None


async def _attach(orch, principal, raw: bytes, done: dict) -> bool | None:
    """Send the saved file to *principal*'s chat: whether it went, None when it takes none."""
    from .channels.media_delivery import DeliverableFile

    adapter = _adapter(orch, principal.channel)
    if adapter is None or not principal.chat:
        return None
    try:
        file = DeliverableFile(Path(done["path"]).name, raw, "application/json", done["sha256"])
        topic = {"message_thread_id": int(principal.thread)} if principal.thread else {}
        return bool(await adapter.send_file(int(principal.chat), file, **topic))
    except Exception:
        logger.warning("a saved conversation could not be attached", exc_info=True)
        return False


# ── when the kernel asks for a person ────────────────────────────────────────


def _card(payload: dict) -> dict:
    """What the approval shows: which conversation, where the file goes and who gets it."""
    chat = payload["route"]
    topic = f", topic {chat['topic']}" if chat and chat.get("topic") else ""
    return {"conversation": payload["session_id"], "folder": payload["path"],
            "attached_to": (f"{chat['channel']} chat {chat['chat']}{topic}" if chat
                            else "nobody; the file stays on the hub"),
            "contents": "The conversation as it stands when you approve, with known secrets redacted."}


async def _ask(ctx, sid: str) -> str:
    """Queue the save for a decision, or name the card that already waits for it."""

    from .autonomy import irreversible
    from .session_continuation import current_instance
    from .session_loops import _route_of
    from .turn_approvals import record_pending_approval

    orch = ctx.orch
    attached = _adapter(orch, ctx.principal.channel) is not None and bool(ctx.principal.chat)
    payload = {"session_id": sid, "instance": current_instance(orch.checkpoints, sid), "format": "json",
               "date": owner_clock.shown(form="%Y-%m-%d"),
               "path": str(_exporter(orch).reports_dir.resolve()),
               "route": _route_of(ctx.principal) if attached else None}

    def queue() -> dict:
        for task in irreversible.pending(orch, KIND):
            if all(task.payload.get(name) == payload[name] for name in _BOUND if name != "date"):
                return {"pending": task.id}
        return irreversible.enqueue(orch, KIND, title=f"Save conversation {sid}", payload=payload,
                                    preview=_card(payload))

    queued = await asyncio.to_thread(queue)
    if "pending" not in queued:
        return ("The conversation was not saved: this hub asks for your approval before it writes the file, "
                "and its approval queue did not take the request "
                f"({queued.get('detail') or queued['refused'].replace('_', ' ')}).")
    record_pending_approval(queued["pending"])
    return (f"Not saved yet: approval #{queued['pending']} waits for your decision. Once you approve it, the "
            f"conversation is written to {payload['path']}" + (" and sent here." if attached else "."))


async def apply_approved(task, orch) -> dict:
    """Write the file an accepted card names. Only ``irreversible.execute`` calls this, after
    its check that a human decided; the stop and the chat's owner are judged again here. The
    chat that asked gets the file, or the reason why there is none."""
    from .autonomy import irreversible
    from .session_loops import _deliver, _tick_principal
    from .validation import is_valid_session_id

    payload = task.payload
    if task.decision not in ("accept", "approve") or task.risk_tier != irreversible.RISK_TIER:
        return _refused("unchanged_human_approval_required")
    route = payload.get("route")
    if (not all(name in payload for name in _BOUND) or not (route is None or isinstance(route, dict))
            or not isinstance(payload["session_id"], str) or not is_valid_session_id(payload["session_id"])
            or not isinstance(payload["instance"], str) or payload.get("preview") != _card(payload)):
        return _refused("payload_changed")
    done, raw = await _write(orch, payload)
    principal = _tick_principal(orch, route)[0] if route else None
    if done["status"] == "ok":
        done["sent"] = principal is not None and bool(await _attach(orch, principal, raw, done))
    if principal is not None and not done.get("sent"):
        await _deliver(orch, route, _not_attached(task.id, done), session=payload["session_id"])
    return done


def _refused(reason: str) -> dict:
    return {"status": "refused", "reason": reason}


def _not_attached(number: int, done: dict) -> str:
    if done["status"] == "ok":
        return f"Approval #{number}: saved to {done['path']}. It could not be attached here; the file is on the hub."
    why = ("another reply was still running in it" if done["reason"] == "source_busy"
           else done["reason"].replace("_", " "))
    return f"Approval #{number}: the conversation was not saved ({why}). Send /save again if you still want the file."


async def _write(orch, payload: dict) -> tuple[dict, bytes]:
    """Write the conversation an unchanged card names: the outcome, and the file's bytes."""
    from .session_continuation import ContinuationRefused, current_instance
    from .session_transcript import read_transcript

    sid = payload["session_id"]
    if await asyncio.to_thread(current_instance, orch.checkpoints, sid) != payload["instance"]:
        return _refused("conversation_replaced"), b""
    exporter = _exporter(orch)
    if str(exporter.reports_dir.resolve()) != payload["path"]:
        return _refused("folder_changed"), b""
    try:
        raw = await read_transcript(orch, sid, page=True)
    except ContinuationRefused as exc:
        return _refused(exc.reason), b""
    done = await asyncio.to_thread(exporter.export_transcript, raw, approved=True)
    if not done["ok"]:
        return {"status": "failed" if done["reason"] == "write_failed" else "refused", "reason": done["reason"]}, b""
    return {"status": "ok", "path": done["path"], "bytes": done["bytes"], "sha256": done["sha256"], "sent": False}, raw


__all__ = ["apply_approved", "save_command"]
