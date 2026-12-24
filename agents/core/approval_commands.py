"""``/approve`` and ``/deny`` — answering a waiting request from the conversation (H065).

Owner-only and only in a direct conversation. Both answer through
``autonomy.approval_contract``, the path the Decision Inbox's own stores enforce; a command
never runs anything itself. They run beside a turn that is still going (the ``/btw`` lane), so
a request that turn is waiting on can be answered, and they are not added to the conversation.

``/approve`` lists what waits. ``/approve <id>`` shows one request whole, with a short code;
``/approve <id> <code>`` approves exactly that request, once. There is no ``/approve all``.
``/deny <id>[,<id>] [reason]`` and ``/deny all [reason]`` refuse; the reason goes back to
what asked.
"""

from __future__ import annotations

import logging
import re
from typing import Any

logger = logging.getLogger("jarvis.commands")

APPROVE_USAGE = "Usage: /approve | /approve <id> | /approve <id> <code>"
DENY_USAGE = "Usage: /deny <id>[,<id>] [reason] | /deny all [reason]"
EXPIRE_USAGE = "Usage: /approvals expire [30m|2h|1d|off]"
MAX_LISTED = 15
MAX_DENIED = 50


def names_requests(args: str) -> bool:
    """Whether ``/deny``'s text starts with a request id (or ``all``), so it is this command
    and not the reason of a reply to a card."""
    from .autonomy.approval_contract import parse_ref

    words = (args or "").split(maxsplit=1)
    return bool(words) and (words[0].lower() == "all"
                            or all(parse_ref(part) is not None for part in words[0].split(",")))


def responder_for(principal: Any):
    """Who is answering, as the turn established them."""
    import json

    from .autonomy.decision_reasons import Responder

    if principal.channel == "telegram":
        return Responder.telegram(principal.sender, principal.chat)
    if principal.channel == "web":
        return Responder.owner_web("chat")
    return Responder(json.dumps([str(principal.channel), str(principal.sender or "owner")],
                                separators=(",", ":")), str(principal.channel))


def _refusal(ctx: Any, verb: str) -> str | None:
    if not ctx.principal.admin:
        return f"Only the owner can {verb} a request; nothing changed."
    if ctx.principal.scope != "dm":
        return (f"Requests are the owner's: /{ctx.name} answers only in a direct conversation with "
                "you, never in a group. Nothing was read or changed.")
    if getattr(ctx.orch, "autonomy_queue", None) is None and getattr(ctx.orch, "action_approvals", None) is None:
        return "The approval queue is not available on this hub; nothing changed."
    return None


_WORDS_ONLY = re.compile(r"[A-Za-z0-9 .,;:()'-]*")


def literal(ctx: Any, text: str) -> str:
    """*text* as this conversation has to get it to show it as it is. Telegram is sent it as
    plain text; the desktop chat draws Markdown, so there it goes in a fence no line in it
    can close (``request`` makes the desktop wrap it, so nothing is left out of sight)."""
    if ctx.principal.channel != "web" or _WORDS_ONLY.fullmatch(text):
        return text
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}request\n{text}\n{fence}"


def _tier(card: dict) -> str:
    return "reversible" if card["reversible"] else "cannot be undone"


def _by(principal: Any) -> str:
    return "telegram" if principal.channel == "telegram" else "admin"


def request_text(orch: Any, card: dict) -> tuple[str, str | None]:
    """One waiting request, whole, and the code that approves it (None when this request
    cannot be approved in a chat)."""
    from .autonomy import approval_contract as contract

    lines, partial = contract.scope_lines(card)
    elsewhere = contract.review_elsewhere(card)
    code = None if partial or elsewhere else contract.scope_code(orch, card["ref"])
    title = contract.one_line(card["title"])
    out = [f"Request {card['ref']}" + (f": {title}" if title != contract.one_line(card["tool"]) else ""),
           f"Tool: {contract.one_line(card['tool'], 80)}. Asked by: "
           f"{contract.one_line(card['agent'] or 'unknown', 80)}. Effect: {_tier(card)}."]
    risk = card.get("command_risk")
    if risk:
        out.append(f"Risk: {risk['summary']}")
    out += ["What it asks for:"] + [f"  {line}" for line in lines] if lines else ["It has no arguments."]
    if partial:
        out.append(f"  Not all of it is shown: {partial}.")
    out.append(contract.expiry_text(card))
    if code:
        out.append(f"Approve exactly this, once: /approve {card['ref']} {code}")
    else:
        out.append("It cannot be approved here: "
                   + (elsewhere or contract.approve_elsewhere(card)) + ".")
    if card["tool"] != contract._hermes_kind():
        out.append(f"Refuse it: /deny {card['ref']} [reason]")
    return "\n".join(out), code


async def approve_command(ctx: Any) -> str:
    return literal(ctx, await _approve(ctx))


async def deny_command(ctx: Any) -> str:
    return literal(ctx, await _deny(ctx))


async def _approve(ctx: Any) -> str:
    from .autonomy import approval_contract as contract

    refused = _refusal(ctx, "approve")
    if refused:
        return refused
    words = (ctx.args or "").split()
    if not words:
        waiting = contract.pending(ctx.orch)
        if not waiting:
            return "Nothing waits for your approval."
        lines = [f"{len(waiting)} request{'s' if len(waiting) != 1 else ''} wait"
                 f"{'s' if len(waiting) == 1 else ''} for you. None runs until you approve it."]
        for card in waiting[:MAX_LISTED]:
            lines.append(f"- {card['ref']}: {contract.one_line(card['title'], 120)} "
                         f"({contract.one_line(card['tool'], 60)}, asked by "
                         f"{contract.one_line(card['agent'] or 'unknown', 40)}, {_tier(card)})")
            lines.append(f"  {contract.expiry_text(card)}")
        if len(waiting) > MAX_LISTED:
            lines.append(f"…and {len(waiting) - MAX_LISTED} more in the Decision Inbox.")
        lines.append("See one whole and approve it with /approve <id>. Refuse with /deny <id> [reason].")
        return "\n".join(lines)
    if words[0].lower() == "all":
        return ("There is no way to approve everything at once: read each request with /approve <id>. "
                "Nothing changed. (/deny all refuses all of them.)")
    if len(words) > 2 or contract.parse_ref(words[0]) is None:
        return APPROVE_USAGE
    ref = str(contract.parse_ref(words[0])[1])
    card = contract.view(ctx.orch, ref)
    if card is None:
        return f"There is no request {ref}; nothing changed."
    if not card["waiting"]:
        return f"Request {ref} {contract.describe_answer(card)}. Nothing changed."
    if len(words) == 1:
        return request_text(ctx.orch, card)[0]
    try:
        result = await contract.respond(ctx.orch, ref, True, responder=responder_for(ctx.principal),
                                        by=_by(ctx.principal), code=words[1])
    except contract.ContractError as exc:
        again = f" See it again with /approve {ref}." if exc.code == "changed" else ""
        return f"{exc}{again}"
    return _outcome(ref, True, result)


def _outcome(ref: str, approve: bool, result: dict) -> str:
    from .autonomy import approval_contract as contract

    card = result["card"]
    if not result["ok"]:
        return f"Request {ref} {contract.describe_answer(card)}. Nothing changed."
    title = contract.one_line(card["title"], 120)
    if approve:
        return f"Approved request {ref}, once: {title}. Its result is reported where it runs."
    reason = (card.get("response") or {}).get("reason")
    return (f"Denied request {ref}: {title}. It will not run."
            + (f" Reason passed on: {contract.one_line(reason)}" if reason else ""))


async def _deny(ctx: Any) -> str:
    from .autonomy import approval_contract as contract
    from .autonomy.decision_reasons import normalize_reason

    refused = _refusal(ctx, "deny")
    if refused:
        return refused
    if not names_requests(ctx.args):
        waiting = len(contract.pending(ctx.orch))
        return f"{DENY_USAGE}\n{waiting} waiting; /approve lists them. Nothing changed."
    # Split as names_requests did: the reason may follow on a new line or after a tab.
    first, *rest = ctx.args.split(maxsplit=1)
    try:
        reason = normalize_reason(rest[0] if rest else None)
    except ValueError:
        return "Use a reason of at most 280 characters; nothing changed."
    kept = 0
    if first.lower() == "all":
        waiting = contract.pending(ctx.orch)
        # A held memory or skill proposal is a review with its own screen, not an action.
        chosen = [card["ref"] for card in waiting if contract.review_elsewhere(card) is None
                  or card["source"] == "mcp"]
        kept = len(waiting) - len(chosen)
        if not chosen:
            return "No request waits for you; nothing changed." + _left(kept)
    else:
        chosen = list(dict.fromkeys(str(contract.parse_ref(part)[1]) for part in first.split(",")))
    more, chosen = len(chosen) - MAX_DENIED, chosen[:MAX_DENIED]
    lines, denied = [], 0
    for ref in chosen:
        try:
            result = await contract.respond(ctx.orch, ref, False, responder=responder_for(ctx.principal),
                                            by=_by(ctx.principal), reason=reason)
        except contract.ContractError as exc:
            lines.append(f"{ref}: {exc}")
            continue
        denied += bool(result["ok"])
        lines.append(_outcome(ref, False, result))
    if len(chosen) > 1:
        lines.insert(0, f"Denied {denied} of {len(chosen)} requests.")
    if more > 0:
        lines.append(f"{more} more wait; send /deny all again.")
    return "\n".join(lines) + _left(kept)


def _left(kept: int) -> str:
    if not kept:
        return ""
    return (f"\n{kept} held proposal{'s' if kept != 1 else ''} left alone: memory, skill and runtime "
            "requests are answered one by one.")


async def expire_command(ctx: Any, words: list[str]) -> str:
    """``/approvals expire [30m|off]`` — how long a new request waits unanswered."""
    import asyncio

    from .autonomy import approval_contract as contract
    from .autonomy import mode

    def state(minutes: int) -> str:
        if not minutes:
            return "Requests wait until you answer them: they never run unanswered, and never expire."
        return (f"New requests expire after {contract.span(minutes * 60)} without an answer. An expired "
                "request does not run.")

    if not words:
        return f"{state(contract.expiry_minutes(ctx.orch))} {EXPIRE_USAGE}"
    if not ctx.principal.admin:
        return "Only the owner can change how long requests wait; nothing changed."
    wanted = contract.parse_expiry(words[0]) if len(words) == 1 else None
    if wanted is None:
        return f"{EXPIRE_USAGE} (at most 7 days)\nNothing changed."
    actor = f"{ctx.principal.channel}:{ctx.principal.sender or 'owner'}"
    try:
        result = await asyncio.to_thread(contract.set_expiry_minutes, ctx.orch, wanted,
                                         actor=actor, surface="chat")
    except mode.ModeManaged as exc:
        return f"{exc}. Nothing changed. {state(contract.expiry_minutes(ctx.orch))}"
    except Exception:  # noqa: BLE001 — a store that refused the write: say what still holds
        logger.warning("/approvals expire: the limit could not be saved", exc_info=True)
        return f"The limit could not be saved. {state(contract.expiry_minutes(ctx.orch))}"
    reply = state(result["minutes"])
    if result["minutes"] != wanted:
        reply = f"The requested limit did not take effect. {reply}"
    reply += " Requests already waiting keep the limit they were made with."
    if not result["audited"]:
        reply += " The change could not be recorded in the audit log."
    return reply
