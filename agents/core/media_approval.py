"""The approval a ``media.present`` or ``media.restore`` waits for when the kernel asks a person.

The policy knows neither kind, so it always asks. The request then becomes one card in the decision
queue (:mod:`agents.core.autonomy.irreversible`), and an accept runs exactly what the card shows,
once, through the same facade and Action Kernel as before. A request that could only be refused gets
its reason at once and no card.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Mapping
from typing import Any

from agents.core.media_director import MediaDirector, media_director_enabled

logger = logging.getLogger(__name__)

PRESENT_KIND = MediaDirector.KIND
RESTORE_KIND = MediaDirector.RESTORE_KIND
_VERBS = {"play": "Play", "show": "Show", "announce": "Announce"}

_REQUEST_LOCK = threading.Lock()
#: What each accepted card answered. The worker runs a task again when its result could not be
#: written down; the device is not driven a second time for that.
_ran: dict[tuple, dict] = {}
_RAN_MAX = 64


def _shown(value: Any) -> str:
    """*value* as the person reads it: a character that hides or reorders text is written out."""
    return "".join(ch if ch.isprintable() else f"\\u{ord(ch):04x}" for ch in str(value))


# ── what a card holds ────────────────────────────────────────────────────────────────────


def _request(director: MediaDirector, kind: str, asked: Mapping[str, Any]) -> tuple[dict | None, dict | None]:
    """``(the fields of the card, None)``, or ``(None, the director's refusal)``. A search, a catalog
    id or a room is settled here, to the file and the device the card then names."""
    if kind == RESTORE_KIND:
        plan = director.plan_restore(str(asked.get("device_id") or ""))
        if plan.get("ok") is False:
            return None, plan
        return {"device_id": plan["device"]["id"], "device": plan["device"],
                "session": plan["session"], "back_to": plan["back_to"]}, None
    plan = director.plan_present(dict(asked))
    if plan.get("ok") is False:
        return None, plan
    target = str(asked["target"])
    content = {key: plan["content"][key] for key in ("type", "value")}
    return {
        "content": content,
        # The owner's room is checked again when the card runs; any other name is settled now.
        "target": target if target == MediaDirector.PRESENCE_TARGET else plan["device"]["id"],
        **{key: asked.get(key) or default for key, default in (
            ("mode", "play"), ("privacy", "household"), ("urgency", "normal"))},
        "duration_seconds": asked.get("duration_seconds"),
        "device": plan["device"],
    }, None


_FIELDS = {
    PRESENT_KIND: ("content", "target", "mode", "privacy", "urgency", "duration_seconds", "device"),
    RESTORE_KIND: ("device_id", "device", "session", "back_to"),
}


def _private(kind: str, fields: Mapping[str, Any]) -> bool:
    """Whether the card is about content marked ``private``."""
    if kind == PRESENT_KIND:
        return fields["privacy"] == "private"
    return "private" in (fields["session"]["privacy"], (fields["back_to"] or {}).get("privacy"))


def _card(kind: str, fields: Mapping[str, Any]) -> tuple[str, dict]:
    """The title and the lines a person reads before deciding. The title also goes out in the
    daily brief, so it does not name private content; the lines do."""
    private = _private(kind, fields)

    def named(value: Any) -> str:
        return "private content" if private else _shown(value)

    device = fields["device"]
    where = f"{_shown(device['name'])} ({_shown(device['id'])})"
    lines = {"device": where, **({"room": _shown(device["room"])} if device["room"] else {})}
    if kind == RESTORE_KIND:
        now, back_to = fields["session"]["content"], fields["back_to"]
        lines["playing now"] = _shown(now["value"])
        if back_to is None:
            return f"Stop {named(now['value'])} on {where}", {
                **lines, "effect": "Stops the device. Nothing played there before."}
        return f"Go back to {named(back_to['content']['value'])} on {where}", {
            **lines, "content": _shown(back_to["content"]["value"]),
            "effect": "Starts again what played before."}
    value = _shown(fields["content"]["value"])
    seconds = fields["duration_seconds"]
    lines = {"content": value, **lines, "privacy": fields["privacy"], "urgency": fields["urgency"],
             **({"duration": f"{seconds} seconds".replace(".0 ", " ")} if seconds is not None else {})}
    if fields["urgency"] == "high":
        lines["effect"] = "May stop what plays there. That uses one of the day's interruptions."
    return f"{_VERBS[fields['mode']]} {named(fields['content']['value'])} on {where}", lines


# ── asking ───────────────────────────────────────────────────────────────────────────────


def request_approval(orch: Any, director: MediaDirector, kind: str, asked: Mapping[str, Any]) -> dict:
    """Put one request in the decision queue; no device is touched here. ``{"pending": task id}``;
    ``{"refusal": the director's answer}`` for one that could not run; or ``{"refused": reason}``
    when the queue did not take it. The same request again names the card that is still open."""
    from agents.core.autonomy import irreversible

    fields, refusal = _request(director, kind, asked)
    if fields is None:
        return {"refusal": refusal}
    with _REQUEST_LOCK:
        for task in _open_cards(orch, kind):
            if _fields_of(task, kind) == fields:
                return {"pending": int(task.id)}
        title, preview = _card(kind, fields)
        private = _private(kind, fields)
        if kind == PRESENT_KIND:       # each name spelled out: the source is read for the kinds it queues
            return irreversible.enqueue(orch, PRESENT_KIND, title=title, payload=fields, preview=preview,
                                        private=private)
        return irreversible.enqueue(orch, RESTORE_KIND, title=title, payload=fields, preview=preview,
                                    private=private)


def _fields_of(task: Any, kind: str) -> dict:
    payload = task.payload if isinstance(task.payload, Mapping) else {}
    return {key: payload.get(key) for key in _FIELDS[kind]}


def _open_cards(orch: Any, kind: str) -> list[Any]:
    """The cards of *kind* that wait for a decision, or were accepted and have not run."""
    from agents.core.autonomy import irreversible

    waiting = irreversible.pending(orch, kind)
    listing = getattr(getattr(getattr(orch, "autonomy", None), "queue", None), "list", None)
    try:
        accepted = listing(status="approved", kind=kind) if callable(listing) else []
    except Exception:  # as ``irreversible.pending``: at worst a second card, never a second run
        logger.warning("the approval queue could not list the accepted %s cards", kind, exc_info=True)
        accepted = []
    return [*waiting, *accepted]


# ── running an accepted card ─────────────────────────────────────────────────────────────


def held_here(task: Any = None) -> str | None:
    """The hub holds the devices and what plays on them: another process that works the same
    queue leaves an accepted card for it."""
    from agents.core.install_identity import hub_lock_held_elsewhere

    return "hub_drives_media" if hub_lock_held_elsewhere() else None


async def apply_approved(task: Any, orch: Any) -> dict:
    """A person accepted the card: run what it shows, once."""
    if str(getattr(task, "decision", "") or "").strip().lower() not in ("accept", "approve"):
        return _refused("edit_not_supported")
    fields = _shown_fields(task)
    if fields is None:
        return _refused("card_does_not_match")
    key = (getattr(task, "id", None), getattr(task, "created_at", None))
    if key in _ran:
        return dict(_ran[key])
    if (getattr(task, "attempts", 0) or 0) > 1:
        # The hub stopped between the first attempt and its result: it may have played.
        return {"status": "failed", "reason": "earlier_attempt_not_confirmed"}
    result = await _run(task, fields)
    _ran[key] = result
    while len(_ran) > _RAN_MAX:
        _ran.pop(next(iter(_ran)))
    return dict(result)


def _shown_fields(task: Any) -> dict | None:
    """The fields of the card, when its title and its lines say exactly what they do."""
    from agents.core.autonomy.irreversible import card_title

    fields = _fields_of(task, task.kind)
    try:
        title, preview = _card(task.kind, fields)
    except (AttributeError, KeyError, TypeError, ValueError):   # a payload nobody made here
        return None
    if (task.title, task.payload.get("preview")) != (card_title(title), preview):
        return None
    return fields


def card_lines(task: Any) -> list[tuple[str, str]]:
    """The lines of a card this module made and nobody changed, for the surfaces that show one."""
    if getattr(task, "kind", None) not in _FIELDS or _shown_fields(task) is None:
        return []
    return list(task.payload["preview"].items())


async def _run(task: Any, fields: dict) -> dict:
    from agents.core.routers import media_director as route

    if not media_director_enabled():
        return _refused("media_director_disabled")
    fresh, refusal = _request(route.get_director(), task.kind, fields)
    if fresh is None:
        return _refused(str((refusal or {}).get("reason") or "media_refused"))
    if fresh["device"] != fields["device"]:
        return _refused("device_changed")
    if fresh != fields:
        return _refused("session_changed" if task.kind == RESTORE_KIND else "content_changed")
    if task.kind == RESTORE_KIND:
        params = {"device_id": fields["device_id"]}
    else:
        params = {name: fields[name] for name in _FIELDS[PRESENT_KIND] if name != "device"}
    result = await route.perform_media(f"action:{task.kind}", params, title=task.title,
                                       agent="owner", origin="manual", authorize=_accepted)
    if result.status in ("refused", "disabled", "queued"):
        return _refused(result.reason or "kernel_denied")
    output = result.output if isinstance(result.output, Mapping) else {}
    if result.status == "completed" and output.get("ok") is True:
        return {"status": "ok", **{name: output[name] for name in (
            "device", "verified", "verification", "restored") if name in output}}
    reason = str(output.get("reason") or result.reason or "media_action_failed")
    # The plan above holds, so what is left is the day's interruptions or the device itself.
    return _refused(reason) if reason.startswith("interrupt_budget_") else {"status": "failed", "reason": reason}


def _accepted(kernel: Callable) -> Callable:
    """The kernel, asked again as the card runs: it may still say no (the emergency stop, a
    budget), and its wish for a person's approval is the accept this card already carries."""
    from agents.core.kernel import Decision, Verdict

    def authorize(action, capability=None):
        decision = kernel(action, capability=capability)
        if isinstance(decision, Decision) and decision.verdict is Verdict.QUEUE:
            return Decision(Verdict.GRANT, reason="approved_by_a_person", tier=decision.tier, card=decision.card)
        return decision

    return authorize


def _refused(reason: str) -> dict:
    return {"status": "refused", "reason": reason}
