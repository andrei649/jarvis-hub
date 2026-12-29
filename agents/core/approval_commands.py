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

from .owner_language import say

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
        return Responder.owner_web("chat")      # or the terminal it was typed in
    return Responder(json.dumps([str(principal.channel), str(principal.sender or "owner")],
                                separators=(",", ":")), str(principal.channel))


def _refusal(ctx: Any, verb: str) -> str | None:
    if not ctx.principal.admin:
        return say(f"Only the owner can {verb} a request; nothing changed.",
                   f"Doar proprietarul poate {'aproba' if verb == 'approve' else 'refuza'} o cerere; nu s-a schimbat nimic.")
    if ctx.principal.scope != "dm":
        return say(f"Requests are the owner's: /{ctx.name} answers only in a direct conversation with "
                   "you, never in a group. Nothing was read or changed.",
                   f"Cererile sunt ale proprietarului: /{ctx.name} răspunde doar într-o conversație directă cu tine, "
                   "niciodată într-un grup. Nu s-a citit și nu s-a schimbat nimic.")
    if getattr(ctx.orch, "autonomy_queue", None) is None and getattr(ctx.orch, "action_approvals", None) is None:
        return say("The approval queue is not available on this hub; nothing changed.",
                   "Coada de aprobări nu este disponibilă pe acest hub; nu s-a schimbat nimic.")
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
    from .autonomy.file_undo import undo_label

    label = undo_label(card, "reversible", "cannot be undone")
    return say(label, {"reversible": "se poate anula", "restorable": "se poate reface",
                       "copy kept": "copie păstrată"}.get(label, "nu se poate anula"))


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
    tool, asked = contract.one_line(card["tool"], 80), contract.one_line(card["agent"] or say("unknown", "necunoscut"), 80)
    out = [f"{say('Request', 'Cererea')} {card['ref']}" + (f": {title}" if title != contract.one_line(card["tool"]) else ""),
           say(f"Tool: {tool}. Asked by: {asked}. Effect: ", f"Instrument: {tool}. Cerută de: {asked}. Efect: ")
           + f"{_tier(card)}."]
    from .autonomy.file_undo import kept_line
    from .child_terminal import card_facts

    if kept := kept_line(card):
        out.append(f"{say('Undo', 'Anulare')}: {kept}")
    risk = card.get("command_risk")
    if risk:
        out.append(f"{say('Risk', 'Risc')}: {risk['summary']}")
    if where := card_facts(card.get("request")):              # H402: the folder and the branch are in the list below too
        out.append(say(f"Runs in: the sub-agent's own copy of the project, on branch {contract.one_line(where[1])}. "
                       "It can write nothing else on this computer and has no network.",
                       f"Rulează în: copia de proiect a sub-agentului, pe ramura {contract.one_line(where[1])}. "
                       "Nu poate scrie altceva pe acest calculator și nu are rețea."))
    out += ([say("What it asks for:", "Ce cere:")] + [f"  {line}" for line in lines] if lines
            else [say("It has no arguments.", "Nu are argumente.")])
    if partial:
        out.append(f"  {say('Not all of it is shown', 'Nu este arătată toată')}: {partial}.")
    out.append(contract.expiry_text(card))
    if code:
        out.append(f"{say('Approve exactly this, once', 'Aprobă exact asta, o singură dată')}: /approve {card['ref']} {code}")
    else:
        out.append(say("It cannot be approved here: ", "Nu poate fi aprobată aici: ")
                   + (elsewhere or contract.approve_elsewhere(card)) + ".")
    if card["tool"] != contract._hermes_kind():
        out.append(say(f"Refuse it: /deny {card['ref']} [reason]", f"Refuz-o: /deny {card['ref']} [motiv]"))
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
            return say("Nothing waits for your approval.", "Nimic nu așteaptă aprobarea ta.")
        lines = [say(f"{len(waiting)} request{'s' if len(waiting) != 1 else ''} wait"
                     f"{'s' if len(waiting) == 1 else ''} for you. None runs until you approve it.",
                     ("O cerere te așteaptă. Nu rulează" if len(waiting) == 1 else
                      f"{len(waiting)}{' de' if len(waiting) >= 20 else ''} cereri te așteaptă. Niciuna nu rulează")
                     + " până nu aprobi.")]
        for card in waiting[:MAX_LISTED]:
            lines.append(f"- {card['ref']}: {contract.one_line(card['title'], 120)} "
                         f"({contract.one_line(card['tool'], 60)}, {say('asked by', 'cerută de')} "
                         f"{contract.one_line(card['agent'] or 'unknown', 40)}, {_tier(card)})")
            lines.append(f"  {contract.expiry_text(card)}")
        if len(waiting) > MAX_LISTED:
            more = len(waiting) - MAX_LISTED
            lines.append(say(f"…and {more} more in the Decision Inbox.", f"…și încă {more} în Decision Inbox."))
        lines.append(say("See one whole and approve it with /approve <id>. Refuse with /deny <id> [reason].",
                         "Vezi una întreagă și aprob-o cu /approve <id>. Refuză cu /deny <id> [motiv]."))
        return "\n".join(lines)
    if words[0].lower() == "all":
        return say("There is no way to approve everything at once: read each request with /approve <id>. "
                   "Nothing changed. (/deny all refuses all of them.)",
                   "Nu poți aproba totul deodată: citește fiecare cerere cu /approve <id>. "
                   "Nu s-a schimbat nimic. (/deny all le refuză pe toate.)")
    if len(words) > 2 or contract.parse_ref(words[0]) is None:
        return APPROVE_USAGE
    ref = str(contract.parse_ref(words[0])[1])
    card = contract.view(ctx.orch, ref)
    if card is None:
        return say(f"There is no request {ref}; nothing changed.", f"Nu există cererea {ref}; nu s-a schimbat nimic.")
    if not card["waiting"]:
        return _unchanged(ref, card)
    if len(words) == 1:
        return request_text(ctx.orch, card)[0]
    try:
        result = await contract.respond(ctx.orch, ref, True, responder=responder_for(ctx.principal),
                                        by=_by(ctx.principal), code=words[1])
    except contract.ContractError as exc:
        again = say(f" See it again with /approve {ref}.", f" Vezi-o din nou cu /approve {ref}.") if exc.code == "changed" else ""
        return f"{exc}{again}"
    return _outcome(ref, True, result)


def _unchanged(ref: str, card: dict) -> str:
    from .autonomy import approval_contract as contract

    answer = contract.describe_answer(card)
    return say(f"Request {ref} {answer}. Nothing changed.", f"Cererea {ref} {answer}. Nu s-a schimbat nimic.")


def _outcome(ref: str, approve: bool, result: dict) -> str:
    from .autonomy import approval_contract as contract

    card = result["card"]
    if not result["ok"]:
        return _unchanged(ref, card)
    title = contract.one_line(card["title"], 120)
    if approve:
        return say(f"Approved request {ref}, once: {title}. Its result is reported where it runs.",
                   f"Am aprobat cererea {ref}, o singură dată: {title}. Rezultatul apare acolo unde rulează.")
    reason = (card.get("response") or {}).get("reason")
    return (say(f"Denied request {ref}: {title}. It will not run.", f"Am refuzat cererea {ref}: {title}. Nu va rula.")
            + (f" {say('Reason passed on', 'Motivul transmis')}: {contract.one_line(reason)}" if reason else ""))


async def _deny(ctx: Any) -> str:
    from .autonomy import approval_contract as contract
    from .autonomy.decision_reasons import normalize_reason

    refused = _refusal(ctx, "deny")
    if refused:
        return refused
    if not names_requests(ctx.args):
        waiting = len(contract.pending(ctx.orch))
        return f"{DENY_USAGE}\n" + say(f"{waiting} waiting; /approve lists them. Nothing changed.",
                                       f"În așteptare: {waiting}; /approve le arată. Nu s-a schimbat nimic.")
    # Split as names_requests did: the reason may follow on a new line or after a tab.
    first, *rest = ctx.args.split(maxsplit=1)
    try:
        reason = normalize_reason(rest[0] if rest else None)
    except ValueError:
        return say("Use a reason of at most 280 characters; nothing changed.",
                   "Motivul poate avea cel mult 280 de caractere; nu s-a schimbat nimic.")
    kept = 0
    if first.lower() == "all":
        waiting = contract.pending(ctx.orch)
        # A held memory or skill proposal is a review with its own screen, not an action.
        chosen = [card["ref"] for card in waiting if contract.review_elsewhere(card) is None
                  or card["source"] == "mcp"]
        kept = len(waiting) - len(chosen)
        if not chosen:
            return say("No request waits for you; nothing changed.",
                       "Nicio cerere nu te așteaptă; nu s-a schimbat nimic.") + _left(kept)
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
        lines.insert(0, say(f"Denied {denied} of {len(chosen)} requests.", f"Cereri refuzate: {denied} din {len(chosen)}."))
    if more > 0:
        lines.append(say(f"{more} more wait; send /deny all again.", f"Mai așteaptă {more}; trimite din nou /deny all."))
    return "\n".join(lines) + _left(kept)


def _left(kept: int) -> str:
    if not kept:
        return ""
    return "\n" + say(f"{kept} held proposal{'s' if kept != 1 else ''} left alone: memory, skill and runtime "
                      "requests are answered one by one.",
                      f"Propuneri reținute, lăsate neatinse: {kept}. Cererile de memorie, de abilități și de runtime "
                      "se rezolvă una câte una.")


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
