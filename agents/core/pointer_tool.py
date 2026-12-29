"""H309 — the model points at the HUD: a one-line tip on an element, or a short tour.

Hermes can show the owner where something is instead of describing it. Here the model
calls ``canvas_point`` with a ``target`` and a ``caption`` (a tip), or a ``title`` and up to
:data:`~agents.core.canvas.MAX_TOUR_STEPS` ``steps`` (a tour). The element goes through
:class:`~agents.core.canvas.CanvasStore` like every other canvas element — sanitised, one
line per caption, bounded — and the HUD's pointer overlay draws it next to the named
element, paging a tour with Back and Next.

- **Ungated.** A tip runs nothing. It adds one element to the shared canvas, which every
  viewer with a user token already reads and can post to, so it shows on every viewer's
  HUD, not the owner's alone. Tips and tours keep to a small ring of their own there (at
  most twenty, each gone after ten minutes), so a flood of them never pushes a saved
  element off the canvas.
- **Named places only.** A target must be one of :data:`~agents.core.canvas.POINTER_ANCHORS`
  (the rail's modes, the preview of a page beside the conversation, the message box, the
  Decision Inbox panel, the Console button); the
  schema offers exactly that list, so a tip can never land on an approve or reject button.
- **The owner can turn it off (H663).** With *Tips* off on the Personalisation page nothing is
  posted and the answer says so, so the model cannot claim that it showed something. A setting that
  cannot be read counts as off. With it on, the HUD holds a tip back while the owner is busy.
- **Said who wrote it.** A tip written by an untrusted turn (an inbound channel, a
  recalled or fetched text) or by a turn that is not the owner's at the operator surface
  is marked ``untrusted``, and the HUD shows it as such. The mark is this tool's word to
  the canvas, never a field of the payload.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any

from agents.core.canvas import MAX_CAPTION, MAX_TOUR_STEPS, POINTER_ANCHORS, POINTER_TTL_SECONDS
from agents.core.capability_manifests import RollbackContract
from agents.core.tool_profiles import PRINCIPAL_OWNER, SURFACE_OPERATOR

logger = logging.getLogger("jarvis.pointer_tool")
_OWNER_AT_THE_HUD = f"{SURFACE_OPERATOR}/{PRINCIPAL_OWNER}"

TOOL_NAME = "canvas_point"
CAPABILITY_ID = "tool:canvas_point"
#: H325 — ungated, but it does post on the owner's HUD.
ROLLBACK = RollbackContract(
    mode="cancel",
    description=(f"A tip or tour ages out of its own ring after {POINTER_TTL_SECONDS} seconds "
                 "and never evicts another canvas element; DELETE /api/canvas/{id} removes it "
                 "sooner, and the owner closes it on the HUD."),
)
DESCRIPTION = (
    "Point at part of the owner's HUD. Pass target + caption for one tip, or title + steps "
    "(each a target + caption) for a short tour the owner pages through. Captions are one line. "
    "It shows when the owner is not busy; if the owner turned tips off, the answer says so and "
    "nothing is shown."
)
_STEP = {
    "type": "object",
    "properties": {
        "target": {"type": "string", "enum": list(POINTER_ANCHORS)},
        "caption": {"type": "string", "maxLength": MAX_CAPTION * 2},
    },
    "required": ["target", "caption"],
    "additionalProperties": False,
}
INPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "target": _STEP["properties"]["target"],
        "caption": _STEP["properties"]["caption"],
        "title": {"type": "string", "maxLength": 200},
        "steps": {"type": "array", "minItems": 1, "maxItems": MAX_TOUR_STEPS, "items": _STEP},
    },
    "additionalProperties": False,
}


def _turn_origin() -> str:
    from agents.core.action_origin import current_action_origin

    return current_action_origin()


def tips_refusal() -> dict | None:
    """Why no tip or tour may be shown now, or None. Reads the settings database: call it in a thread."""
    from agents.core.appearance import read_appearance

    try:
        wanted = read_appearance()["preferences"]["tips"] == "on"
    except Exception:
        logger.warning("canvas_point: the owner's choice about tips could not be read; nothing is shown", exc_info=True)
        return {"ok": False, "reason": "tips_unknown",
                "detail": "whether the owner wants tips could not be read; nothing was shown"}
    return None if wanted else {"ok": False, "reason": "tips_off",
                                "detail": "the owner turned tips and tours off; nothing was shown"}


def register_pointer_tool(
    server: Any,
    *,
    canvas: Callable[[], Any],
    posture: Callable[[], str] | None = None,
    origin: Callable[[], str] = _turn_origin,
) -> str:
    """Expose ``canvas_point`` on a ToolRPC server (ungated). ``canvas`` returns the live
    CanvasStore (read per call); ``posture`` and ``origin`` say whose turn this is — a
    getter that fails counts as untrusted."""
    from agents.core.security.taint import is_untrusted_source

    def _untrusted() -> bool:
        try:
            if is_untrusted_source(origin()):
                return True
            where = posture() if posture is not None else _OWNER_AT_THE_HUD
            return str(where) != _OWNER_AT_THE_HUD
        except Exception:
            logger.warning("canvas_point: the turn's origin could not be read; marked untrusted", exc_info=True)
            return True

    async def _handle(args: dict) -> dict:
        from agents.core.tool_rpc import current_tool_actor

        steps, target = args.get("steps"), args.get("target")
        if steps is not None and target is not None:
            return {"ok": False, "reason": "tip_or_tour", "detail": "pass target + caption, or steps — not both"}
        if steps is None and target is None:
            return {"ok": False, "reason": "nothing_to_point_at"}
        store = canvas()
        if store is None:
            return {"ok": False, "reason": "canvas_unavailable"}
        refused = await asyncio.to_thread(tips_refusal)
        if refused:
            return refused
        untrusted = _untrusted()
        if steps is not None:
            el_type, payload = "tour", {"title": args.get("title"), "steps": steps}
        else:
            el_type, payload = "tip", {"target": target, "caption": args.get("caption")}
        try:
            el = store.post(current_tool_actor() or "jarvis", el_type, payload, untrusted=untrusted)
        except ValueError as exc:
            return {"ok": False, "reason": "invalid", "detail": str(exc)[:200]}
        return {"ok": True, "id": el["id"], "type": el_type, "untrusted": untrusted,
                "shown": "it waits on the owner's HUD, next to the named element, until the owner is not busy; "
                         "without an open page in the next ten minutes nobody sees it"}

    server.register_tool(
        TOOL_NAME,
        _handle,
        gated=False,
        description=DESCRIPTION,
        input_schema=INPUT_SCHEMA,
        capability_id=CAPABILITY_ID,
        risk="reversible",
        rollback=ROLLBACK,
    )
    return TOOL_NAME


__all__ = ["CAPABILITY_ID", "DESCRIPTION", "INPUT_SCHEMA", "ROLLBACK", "TOOL_NAME", "register_pointer_tool", "tips_refusal"]
