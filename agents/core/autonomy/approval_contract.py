"""One answer to one question, whichever part of the hub asked and wherever the owner is.

H487 / H065. Two stores hold what waits for the owner, and both stay the only place a
decision is made:

* the task queue (``autonomy_queue``) holds everything the Action Kernel mediates —
  terminal, file, browser and other tool calls, channel sends, restarts;
* the tool-card queue (``action_approvals``) holds what a producer asks outside it — an MCP
  server's sampling or question, the older browser agent, skill, curator and memory
  proposals, a request posted by a client.

This module gives both one card (:func:`view`) and one answer (:func:`respond`)::

    {"answer": "approved" | "rejected" | "expired" | "withdrawn" | "deferred",
     "by", "principal", "surface", "reason", "at"}

``expired`` is never ``rejected``: silence is not consent, and it is not the owner's no
either. The answer is written by the store in the same save as the decision, so it survives
a restart, and a second answer to the same card changes nothing and says what stood.

An approval from chat names the exact card the owner read: :func:`scope_code` is a digest of
the whole request, shown with it, and a request that changed since is refused. A request
that cannot be shown whole in a chat (too long, or holding what looks like a secret) can be
denied there but not approved: the Decision Inbox shows it whole and approves it. One with
its own review screen is approved on that screen. Nothing here approves more than one card.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from datetime import UTC, datetime
from typing import Any

from agents.core import owner_clock
from agents.core.owner_language import say

from .action_approvals import REVIEW_TOOLS
from .decision_reasons import Responder, responder_scope

logger = logging.getLogger("jarvis.autonomy.approval_contract")

APPROVED, REJECTED, EXPIRED = "approved", "rejected", "expired"
WITHDRAWN, DEFERRED = "withdrawn", "deferred"

CODE_LENGTH = 6
EXPIRY_SETTING = "autonomy.approval_expiry_minutes"
MAX_EXPIRY_MINUTES = 7 * 24 * 60

_TASK_REF = re.compile(r"#?([1-9][0-9]{0,17})")
_CARD_REF = re.compile(r"#?([0-9a-f]{12})")
_TASK_ANSWERS = {"accept": APPROVED, "edit": APPROVED, "once": APPROVED, "session": APPROVED,
                 "always": APPROVED, "reject": REJECTED, "deny": REJECTED, "defer": DEFERRED}
#: Where a card with its own review screen is approved instead of in chat.
_REVIEW_ELSEWHERE = {
    "memory.write_proposal": "read the held facts with /memory pending, then /memory approve <id>",
    "skill.install": "read its source on the Acquisition page of the console and approve it there",
    "skill.": "read the change in the Skills panel and approve it there",
}
_REVIEW_ELSEWHERE_RO = {
    "memory.write_proposal": "citește faptele reținute cu /memory pending, apoi /memory approve <id>",
    "skill.install": "citește-i sursa pe pagina Acquisition din consolă și aprob-o acolo",
    "skill.": "citește modificarea în panoul Skills și aprob-o acolo",
}
_MAX_VALUE = 1_200
_MAX_SCOPE = 2_400
#: How far past the part that can be shown a text is still scanned, so that a value cut in
#: two is recognised as the secret it is. The rest is never shown, so it is not scanned.
_LOOKAHEAD = 16_384


class ContractError(ValueError):
    """The answer was not applied; ``code`` is stable, the text is for the owner."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


# ── references ───────────────────────────────────────────────────────────────

def parse_ref(word: object) -> tuple[str, int | str] | None:
    """``("task", 12)`` or ``("card", "3f0a…")`` for what a person typed, else None. Twelve
    digits name a tool card (its ids are twelve hex characters), never a task."""
    text = word.strip().lower() if isinstance(word, str) else ""
    card = _CARD_REF.fullmatch(text)
    if card:
        return "card", card.group(1)
    task = _TASK_REF.fullmatch(text)
    return ("task", int(task.group(1))) if task else None


def _tasks(orch: Any) -> Any:
    return getattr(orch, "autonomy_queue", None)


def _cards(orch: Any) -> Any:
    return getattr(orch, "action_approvals", None)


# ── the answer ───────────────────────────────────────────────────────────────

def _iso(value: object) -> str | None:
    if type(value) in (int, float):
        try:
            return datetime.fromtimestamp(value, UTC).isoformat(timespec="seconds")
        except (OverflowError, OSError, ValueError):
            return None
    return value if isinstance(value, str) and value else None


def _answer(answer: str, *, by=None, principal=None, surface=None, reason=None, at=None) -> dict:
    return {"answer": answer, "by": by, "principal": principal, "surface": surface,
            "reason": reason, "at": at}


def task_response(task: Any, queue: Any = None) -> dict | None:
    """The answer a queued task got, or None while it waits (or when no one was asked).
    *queue* names who answered where the record itself is signed and cannot."""
    status = str(getattr(task, "status", ""))
    if status in ("proposed", "blocked"):
        return None
    if status == EXPIRED:
        return _answer(EXPIRED, by="system", at=_iso(getattr(task, "expired_at", None)))
    record = getattr(task, "human_decision", None)
    answer = _TASK_ANSWERS.get(record.get("action")) if isinstance(record, dict) else None
    if answer is None:
        return None
    if answer == APPROVED and status == REJECTED:
        answer = WITHDRAWN         # the owner's yes was taken back by the hub before it was used
    who = record
    if not (record.get("principal_key") and record.get("surface")) and queue is not None:
        who = {**record, **queue.answer_responder(task.id, record.get("id"))}
    return _answer(answer, by=record.get("by"), principal=who.get("principal_key"),
                   surface=who.get("surface"), reason=record.get("reason") or record.get("reply_reason"),
                   at=record.get("at"))


def card_response(item: dict) -> dict | None:
    """The answer a tool card got, or None while it waits. A card decided before the answer
    was stored whole is read from the fields it has."""
    status = str(item.get("status") or "")
    if status == "pending":
        return None
    kept = item.get("response")
    if isinstance(kept, dict) and kept.get("answer"):
        return _answer(kept["answer"], by=kept.get("by"), principal=kept.get("principal_key"),
                       surface=kept.get("surface"), reason=kept.get("reason"), at=kept.get("at"))
    if status not in (APPROVED, REJECTED, EXPIRED):
        return None
    return _answer(status, by="system" if status == EXPIRED else item.get("decided_by"),
                   reason=item.get("human_reason"),
                   at=_iso(item.get("expired_at") if status == EXPIRED else item.get("decided_at")))


def public_response(response: dict | None) -> dict | None:
    """The answer as a list shows it: who and where, without the raw principal key."""
    if response is None:
        return None
    shown = {key: value for key, value in response.items() if key != "principal"}
    shown["owner"] = bool(response.get("principal"))
    return shown


# ── the card ─────────────────────────────────────────────────────────────────

def _source(tool: str, agent: str) -> str:
    if tool.startswith("browser"):
        return "browser"
    if tool.startswith("mcp.") or agent.startswith("mcp:"):
        return "mcp"
    if tool.startswith(REVIEW_TOOLS):
        return "review"
    if tool.startswith(("channel.", "telegram.", "email.", "message.")) or tool in ("send_message", "send_email"):
        return "channel"
    return "tool"


def _task_tool(task: Any) -> tuple[str, dict, dict]:
    """The tool a task runs, the arguments it was asked with, and what else the request
    carries. Nothing in the payload is left out, and the two are never mixed: an argument
    cannot pass for a part the hub added."""
    payload = dict(task.payload) if isinstance(task.payload, dict) else {}
    kind = str(task.kind or "")
    if not kind.startswith("toolrpc."):
        return kind, payload, {}
    args = payload.pop("args", None)
    tool = str(payload.pop("tool", None) or kind.removeprefix("toolrpc."))
    if payload.get("target") == tool:
        payload.pop("target")
    if kind != f"toolrpc.{tool}":
        payload["kind"] = kind
    return (tool, args, payload) if isinstance(args, dict) else (tool, {}, {**payload, "args": args})


def _task_view(task: Any, queue: Any = None) -> dict:
    from .file_undo import kept_copy
    from .queue import approval_is_pending, approved_before_expiry
    from .terminal_risk import task_risk

    tool, args, request = _task_tool(task)
    tier = int(task.risk_tier)
    kept = kept_copy(task.kind, getattr(queue, "mediation_mode", None))
    return {**({"kept_copy": kept} if kept else {}), "ref": str(task.id), "store": "task", "source": _source(tool, str(task.agent)),
            "tool": tool, "agent": str(task.agent or ""), "title": str(task.title or ""), "args": args,
            "request": request, "tier": tier, "reversible": tier <= 1, "state": str(task.status),
            # A postponed request still waits: the queue takes a later yes or no.
            "waiting": task.status == DEFERRED or approval_is_pending(task),
            "approved_too_long_ago": approved_before_expiry(task),
            "guardian_denied": queue is not None and queue.guardian_denied(task),
            "command_risk": task_risk(task),
            "created_at": task.created_at, "expires_at": _iso(task.approval_deadline_at),
            "response": task_response(task, queue)}


def _card_view(item: dict) -> dict:
    """A tool card. Its tier is what the requester itself said (the store never classifies
    it), so it is not repeated as a fact: every card is shown as one that cannot be undone."""
    tool, agent = str(item.get("tool") or ""), str(item.get("agent") or "")
    args, preview = item.get("args"), item.get("preview")
    title = str(item.get("summary") or "")
    if not title or title == (preview or {}).get("summary"):
        title = tool               # the store's own summary says what the card already does
    return {"ref": str(item.get("id")), "store": "card", "source": _source(tool, agent),
            "tool": tool, "agent": agent, "title": title,
            "args": args if isinstance(args, dict) else {},
            "request": {} if isinstance(args, dict) or not args else {"args": args},
            "tier": 2, "reversible": False,
            "state": str(item.get("status")), "waiting": item.get("status") == "pending",
            "created_at": _iso(item.get("created_at")), "expires_at": _iso(item.get("expires_at")),
            "response": card_response(item)}


def _load(orch: Any, ref: object) -> tuple[str, Any] | None:
    parsed = parse_ref(ref if isinstance(ref, str) else str(ref))
    if parsed is None:
        return None
    store, key = parsed
    queue = _tasks(orch) if store == "task" else _cards(orch)
    record = queue.get(key) if queue is not None else None
    return (store, record) if record is not None else None


def view(orch: Any, ref: object) -> dict | None:
    """The card *ref* names, in either store, or None."""
    found = _load(orch, ref)
    if found is None:
        return None
    store, record = found
    return _task_view(record, _tasks(orch)) if store == "task" else _card_view(record)


def pending(orch: Any, limit: int = 100) -> list[dict]:
    """Every card waiting for the owner, postponed ones too, oldest first within each store."""
    tasks = _tasks(orch)
    rows = [_task_view(task, tasks) for task in
            (tasks.pending_decisions(limit=limit, postponed=True) if tasks is not None else ())]
    return [row for row in rows if row["waiting"]] + pending_cards(orch, limit)


def pending_cards(orch: Any, limit: int = 100) -> list[dict]:
    """The waiting requests that are tool cards, oldest first."""
    cards = _cards(orch)
    waiting = cards.list("pending") if cards is not None else []
    return [_card_view(item) for item in
            sorted(waiting, key=lambda item: item.get("created_at") or 0)[:limit]]


def scope_code(orch: Any, ref: object) -> str | None:
    """A short digest of the exact request *ref* names: what an approval from chat quotes."""
    found = _load(orch, ref)
    if found is None:
        return None
    store, record = found
    if store == "task":
        digest = type(_tasks(orch)).execution_fingerprint(record)
    else:
        from .approval_grouping import member_snapshot

        digest = member_snapshot(record)
    return digest[:CODE_LENGTH] if isinstance(digest, str) else None


def _masked(text: str) -> str:
    """*text* without what looks secret, by the scanner and by the gate every message to a
    chat passes (which also knows the hub's own stored values). A long value soon after a
    word such as key or password is one too: in plain words it reads as a file's name."""
    from agents.core.channels.outbound_safety import redact_secrets
    from agents.core.security.scanner import SecretScanner, mask_stated

    return redact_secrets(mask_stated(SecretScanner().redact(text)))


def one_line(value: object, limit: int = 300) -> str:
    """*value* as one visible line: no control, bidi or zero-width character, secrets masked."""
    text = " ".join("".join(ch if ch.isprintable() else " " for ch in str(value)).split())
    head = text[:limit + _LOOKAHEAD]
    shown = _masked(head)
    return shown if len(head) == len(text) and len(shown) <= limit else shown[:limit] + "…"


_PLAIN_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*")


def _hidden(text: str) -> bool:
    """Whether *text* holds a character a screen leaves out or draws as a blank."""
    from agents.core.security.quarantine import strip_format_chars

    return not text.isprintable() or strip_format_chars(text) != text


def _quoted(text: str) -> str:
    """*text* as a JSON string in which every such character is an escape."""
    return "".join(json.dumps(ch)[1:-1] if _hidden(ch) else ch
                   for ch in json.dumps(text, ensure_ascii=False))


def _exact(value: str) -> str:
    """*value* as a reader sees exactly what it is: as it stands, or quoted when part of it
    could not be seen."""
    return _quoted(value) if not value or value != value.strip() or value[0] == '"' or _hidden(value) else value


def _units(text: str) -> int:
    """How long Telegram says *text* is."""
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


_DIGEST = re.compile(r"[0-9a-f]{32}(?:[0-9a-f]{32})?")
#: What only the hub makes in a browser plan: what binds the approval, and the id of a page that is kept open.
_PLAN_BINDING = {"attachment": re.compile(r"bctl_[0-9a-f]{16}"),
                 **dict.fromkeys(("head", "nonce", "plan_sha256", "registration_epoch", "registration_key"), _DIGEST)}
_PLAN_ARGS = {"session_id": re.compile(r"[0-9a-f]{32}")}


def _plan_fields(card: dict) -> list[tuple[str, Any]] | None:
    """The arguments of a browser plan as ``(name, value)`` to show, or None when it is none. A digest
    looks like a key to the scanner, so a plan that holds no secret could not be approved in a chat: the
    hub's own digests and ids are named and left out. The code stands for them too."""
    args, binding = card["args"], card["args"].get("_binding")
    if (card.get("store") != "task" or card["tool"] != "browser_run" or "kind" in card.get("request", {})
            or type(binding) is not dict):
        return None
    unread: list[str] = []

    def rest(part: dict, made_here: dict) -> list[tuple[str, Any]]:
        left = [name for name, shape in made_here.items() if type(part.get(name)) is str and shape.fullmatch(part[name])]
        unread.extend(left)
        return [(name if _PLAIN_NAME.fullmatch(name) else _quoted(name), value)
                for name, value in ((str(name), value) for name, value in part.items() if name not in left)]

    shown = rest({name: value for name, value in args.items() if name != "_binding"}, _PLAN_ARGS)
    if bound := rest(binding, _PLAN_BINDING):
        shown.append(("_binding", dict(bound)))
    if unread:
        shown.append(("not shown, but covered by the code", ", ".join(unread)))
    return shown


_IMAGE = re.compile(r"([A-Za-z0-9][A-Za-z0-9./:_-]*)@sha256:[0-9A-Fa-f]{64}")
_CODE_CLASS = re.compile(r"code\.[0-9a-f]{56}")


def _code_card(card: dict) -> tuple[dict, list[str]]:
    """A card to run code (H305) without the two digests of the hub, which look like keys as well, and what
    those are. The code that approves the card stands for them too."""
    args, request = dict(card["args"]), dict(card.get("request", {}))
    if card.get("store") != "task" or card["tool"] != "execute_code_run" or "kind" in request:
        return card, []
    unread = []
    if type(args.get("image")) is str and (image := _IMAGE.fullmatch(args["image"])):
        args["image"] = image[1]
        unread.append("the digest of the image")
    if type(request.get("class")) is str and _CODE_CLASS.fullmatch(request["class"]):
        del request["class"]
        unread.append("the checksum of these lines")
    return {**card, "args": args, "request": request}, unread


def scope_lines(card: dict, *, value_limit: int = _MAX_VALUE, limit: int = _MAX_SCOPE) -> tuple[list[str], str | None]:
    """What the request asks for, one line each, and why that is not the whole request (or
    None when it is). A name is as much a part of it as a value: both are shown whole or the
    request is not. ``request.<name>`` is what the hub added; an argument with such a name
    is quoted. What looks secret is masked."""
    from ..child_terminal import folder_inside
    from .worker_card import fields

    inside = folder_inside(card.get("request"), card["args"].get("cwd"))
    if inside is not None:        # H402: the copy itself is named below, in ``request.child_tree``
        card = {**card, "args": {("folder_in_the_copy" if key == "cwd" else key): inside if key == "cwd" else value
                                 for key, value in card["args"].items()}}
    card, unread = _code_card(card)
    named = fields(card, _masked)
    if named is None:
        named = _plan_fields(card)
    if named is None:
        named = [(key if _PLAIN_NAME.fullmatch(key) else _quoted(key), value)
                 for key, value in ((str(key), value) for key, value in card["args"].items())]
    else:
        named = [(_quoted(name) if _hidden(name) else name, value) for name, value in named]
    named += [(f"request.{key if _PLAIN_NAME.fullmatch(key) else _quoted(key)}", value)
              for key, value in ((str(key), value) for key, value in card.get("request", {}).items())]
    if unread:
        named.append(("not shown, but covered by the approval code", ", ".join(unread)))
    lines, size = [], 0
    secret, long = (say("it holds something that looks secret", "conține ceva ce pare secret"),
                    say("it is too long to show here", "e prea lungă ca să fie arătată aici"))
    partial = None
    if any(one_line(card[part], 80) != card[part] for part in ("tool", "agent")):
        partial = say("the name of its tool or of what asked cannot be shown as it is",
                      "numele instrumentului sau al celui care cere nu poate fi arătat așa cum este")
    for name, value in named:
        if len(name) > limit:
            return lines, long
        raw = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
        cut = len(raw) > value_limit + _LOOKAHEAD
        if cut:
            raw, partial = raw[:value_limit + _LOOKAHEAD], long
        if isinstance(value, str):
            shown = _exact(raw)
        else:
            shown = raw = _quoted(raw) if _hidden(raw) else raw
        line = _masked(f"{name}: {shown}")
        if line != f"{name}: {shown}" or _masked(raw) != raw:
            partial = partial or secret
            if line == f"{name}: {shown}":      # only the unquoted value gave it away
                line = f"{name}: [REDACTED]"
        if cut or len(line) > len(name) + 2 + value_limit:
            line, partial = line[:len(name) + 2 + value_limit] + "…", long
        size += _units(line) + 3
        if size > limit:
            return lines, long
        lines.append(line)
    # What the message gate would still change once the lines stand together.
    whole = "\n".join(f"  {line}" for line in lines)
    if partial is None and _masked(whole) != whole:
        partial = secret
    return lines, partial


def approve_elsewhere(card: dict) -> str:
    """How the owner approves a request a chat cannot show whole."""
    if card["store"] == "card":
        return say("open it in the Decision Inbox, choose Show it whole and approve it there",
                   "deschide-o în Decision Inbox, alege „arat-o întreagă” și aprob-o acolo")
    args = card["args"]
    # The kinds the inbox draws on a card of their own, which has no Edit (gap.tsx).
    if (card["tool"] in ("image_generate", "settings.voice_command", "memory.forget", "session.purge")
            or (card["tool"] == "plugin.egress" and isinstance(args.get("image"), dict))
            or (card["tool"] == "tool.rpc" and args.get("tool") == "image_generate")):
        return say("read it on its card in the Decision Inbox and approve it there",
                   "citește-o pe cardul ei din Decision Inbox și aprob-o acolo")
    return say("read it in the Decision Inbox, with Edit for the whole request, and approve it there",
               "citește-o în Decision Inbox, cu „editează” pentru cererea întreagă, și aprob-o acolo")


def review_elsewhere(card: dict) -> str | None:
    """Where this card has to be approved, when a chat line cannot be its review."""
    from agents.core.hermes_runtime.policy import KIND

    if card["tool"] == KIND:
        return say("answer it on the Hermes runtime panel, which owns this request",
                   "răspunde-i în panoul Hermes runtime, care ține această cerere")
    if card.get("guardian_denied"):
        return say("the guardian denied it; only Allow once on the guardian's own card approves it",
                   "gardianul a refuzat-o; o aprobă doar Allow once de pe cardul gardianului")
    if card["tool"] == "mcp.elicitation" and card["args"].get("required"):
        return say("it asks for values: fill in its form on the MCP panel",
                   "cere valori: completează-i formularul din panoul MCP")
    for prefix, where in _REVIEW_ELSEWHERE.items():
        if card["tool"].startswith(prefix):
            return say(where, _REVIEW_ELSEWHERE_RO[prefix])
    return None


def shown_card(card: dict) -> dict:
    """A card as the owner's screens get it: the scope masked line by line, never the raw
    arguments or the principal key."""
    scope, partial = scope_lines(card, value_limit=20_000, limit=60_000)
    row = {key: card[key] for key in ("ref", "store", "source", "tool", "agent", "title", "tier",
                                      "reversible", "state", "created_at", "expires_at")}
    return {**row, "scope": scope, "scope_partial": partial, "review_elsewhere": review_elsewhere(card),
            "response": public_response(card["response"])}


async def inbox_rows(orch: Any) -> dict:
    """The tool cards that wait, which of them are one request asked several times, and the last
    answers, as :func:`shown_card` rows. Masking many or large requests takes a while, so it
    runs beside the event loop."""
    waiting, done = pending_cards(orch), answered(orch)
    alike = getattr(_cards(orch), "pending_groups", None)

    def rows() -> dict:
        return {"tool_cards": [shown_card(card) for card in waiting],
                "tool_card_groups": alike() if callable(alike) else [],
                "answered": [shown_card(card) for card in done]}

    return await asyncio.to_thread(rows)


def answered(orch: Any, limit: int = 10) -> list[dict]:
    """The last answers in either store, newest first, however old the request was."""
    tasks, cards = _tasks(orch), _cards(orch)
    recent = getattr(tasks, "recent_answers", None)
    rows = [_task_view(task, tasks) for task in (recent(limit) if callable(recent) else ())]
    rows += [_card_view(item) for item in (cards.list() if cards is not None else ())]
    rows = [row for row in rows if row["response"] is not None]
    return sorted(rows, key=lambda row: str(row["response"]["at"] or ""), reverse=True)[:limit]


def expiry_text(card: dict, *, now: float | None = None) -> str:
    """What happens to this card if nobody answers, in one sentence."""
    if card["state"] == DEFERRED:
        return say("You postponed it: it does not run until you answer.",
                   "Ai amânat-o: nu rulează până nu răspunzi.")
    deadline = card.get("expires_at")
    if not deadline:
        return say("No time limit: it does not run until you answer.",
                   "Fără limită de timp: nu rulează până nu răspunzi.")
    try:
        at = owner_clock.at(datetime.fromisoformat(str(deadline).replace("Z", "+00:00")))
    except ValueError:
        return say("Its time limit cannot be read, so it will not run.",
                   "Limita ei de timp nu poate fi citită, așa că nu va rula.")
    left = at.timestamp() - (time.time() if now is None else now)
    if left <= 0:
        return say(f"Expired {at:%Y-%m-%d %H:%M} without an answer: it did not run.",
                   f"A expirat pe {at:%d.%m.%Y la %H:%M} fără răspuns: nu a rulat.")
    return say(f"Expires {at:%Y-%m-%d %H:%M} ({span(left)} left). Unanswered, it does not run.",
               f"Expiră pe {at:%d.%m.%Y la %H:%M} (mai sunt {span(left, days='zile')}). Fără răspuns, nu rulează.")


def span(seconds: float, days: str = "d") -> str:
    minutes = max(1, round(seconds / 60))
    if minutes < 120:
        return f"{minutes} min"
    return f"{minutes // 60} h" if minutes < 48 * 60 else f"{minutes // 1440} {days}"


def describe_answer(card: dict) -> str:
    """How a card that no longer waits was answered, and by whom."""
    response = card.get("response")
    if response is None:
        return say(f"is {card['state']} and does not wait for an answer", "nu mai așteaptă un răspuns")
    answer = response["answer"]
    if answer == EXPIRED:
        if card.get("approved_too_long_ago"):
            return say("was approved, waited too long to start, expired and did not run",
                       "a fost aprobată, a așteptat prea mult să pornească, a expirat și nu a rulat")
        return say("expired without an answer and did not run", "a expirat fără răspuns și nu a rulat")
    if answer == WITHDRAWN:
        return say("was withdrawn before it was used and did not run", "a fost retrasă înainte de folosire și nu a rulat")
    where = f" from {response['surface']}" if response.get("surface") else ""
    who = "you" if response.get("principal") else str(response.get("by") or "someone")
    reason = f" (reason: {one_line(response['reason'])})" if response.get("reason") else ""
    english = f"was {answer} by {who}{where}{reason}"
    said = {APPROVED: "a fost aprobată", REJECTED: "a fost refuzată", DEFERRED: "a fost amânată"}.get(answer, "a primit răspuns")
    return say(english, said + (" de tine" if who == "you" else f" de {who}")
               + (f", din {response['surface']}" if response.get("surface") else "")
               + (f" (motiv: {one_line(response['reason'])})" if response.get("reason") else ""))


# ── how long a request waits ─────────────────────────────────────────────────

def expiry_minutes(orch: Any) -> int:
    """The owner's limit on new requests, in whole minutes; 0 when there is none. A stored
    value that is no number of minutes is no limit: the request waits, it never runs."""
    get_setting = getattr(orch, "get_setting", None)
    raw = get_setting(EXPIRY_SETTING, 0) if callable(get_setting) else 0
    if type(raw) not in (int, float) or not 0 < raw <= MAX_EXPIRY_MINUTES:
        return 0
    return max(1, int(raw))


def wire_denial_count(orch: Any) -> None:
    """H486: a tool card refused, or left unanswered, counts on the tally the tasks use."""
    cards, tasks = _cards(orch), _tasks(orch)
    if cards is not None:
        cards.on_chat_denial = getattr(tasks, "record_chat_card_denial", None)


def wire_time_limit(orch: Any) -> None:
    """Give both stores the owner's limit, read again for every new request."""
    def seconds() -> int:
        return expiry_minutes(orch) * 60

    worker, cards = getattr(orch, "autonomy", None), _cards(orch)
    if worker is not None:
        worker.approval_expiry = seconds
    if cards is not None:
        cards.default_expiry = seconds


def parse_expiry(word: object) -> int | None:
    """Minutes for ``30m``, ``2h``, ``1d``, ``45`` or ``off``; None when it is none of them."""
    text = word.strip().lower() if isinstance(word, str) else ""
    if text in ("off", "0", "never"):
        return 0
    found = re.fullmatch(r"([1-9][0-9]{0,4})(m|min|h|d)?", text)
    if found is None:
        return None
    minutes = int(found.group(1)) * {"h": 60, "d": 1440}.get(found.group(2) or "m", 1)
    return minutes if minutes <= MAX_EXPIRY_MINUTES else None


def set_expiry_minutes(orch: Any, minutes: int, *, actor: str, surface: str) -> dict:
    """Persist and audit the limit; the caller has established the owner. Blocking. Raises
    ``mode.ModeNotSaved`` (or ``ModeManaged``) with nothing changed."""
    from . import mode

    key = EXPIRY_SETTING.split(".", 1)[1]
    was = expiry_minutes(orch)
    change = f"settings.{EXPIRY_SETTING}: {was} → {minutes}"
    who = f"(via {mode._plain(surface, 24)}, by {mode._plain(actor, 64)})"
    mode._refuse_if_managed(orch, key, minutes, change, who)

    def write() -> list[str]:
        return mode._put_category("autonomy", {key: minutes})[1]

    try:
        skipped = mode.locked_settings_write(orch, write)
    except Exception as exc:
        mode._audit(orch, f"{change} NOT SAVED {who}", "settings_update_failed")
        raise mode.ModeNotSaved(f"the settings store refused {EXPIRY_SETTING}") from exc
    if key in (skipped or []):
        mode._audit(orch, f"{change} NOT SAVED {who}", "settings_update_failed")
        raise mode.ModeNotSaved(f"the settings store did not take {EXPIRY_SETTING}")
    audited = mode._audit(orch, f"{change} {who}", "settings_update")
    return {"was": was, "minutes": expiry_minutes(orch), "audited": audited}


_AUTO_ONLY_APPROVAL_KINDS = frozenset({
    "toolrpc.terminal_run",
    "toolrpc.browser_run",
    "checkpoint.restore",
    "checkpoint.maintenance",
    "hermes.runtime",
    "hub.update",
    "hub.restart",
})


def approval_mode_refusal(orch: Any, task: Any) -> tuple[str, str] | None:
    """When *task* uses an Action Kernel approval receipt that takes effect only in ``auto``
    mode and the effective mode is ``ask`` or ``off``, return ``(english, romanian)`` explaining
    before the decision is recorded that nothing would run and how to switch to ``auto``."""
    from ..kernel import kernel_enabled
    from . import mode as mode_module

    if task is None or not kernel_enabled():
        return None
    kind = str(getattr(task, "kind", "") or "")
    if kind not in _AUTO_ONLY_APPROVAL_KINDS:
        return None
    worker = getattr(orch, "autonomy", None)
    policy = getattr(worker, "policy", None)
    room_fn = getattr(worker, "_room_of", None)
    room = room_fn(task) if callable(room_fn) else None
    try:
        with mode_module.room_scope(room):
            effective = (
                policy.effective_mode(getattr(task, "agent", None))
                if policy is not None and callable(getattr(policy, "effective_mode", None))
                else mode_module.describe(orch, getattr(task, "agent", None))["effective"]
            )
    except Exception:
        effective = "ask"
    if effective not in ("ask", "off"):
        return None
    en = (
        f"Not approved: the approval mode is {effective}, and this kind of action runs only while "
        "the approval mode is auto. Switch the approval mode to auto (`/approvals auto` or "
        "`nerva approvals mode auto`), then approve this request — it is still waiting."
    )
    ro = (
        f"Nu a fost aprobată: modul de aprobare este {effective}, iar acest fel de acțiune rulează "
        "doar cât modul de aprobare este auto. Treci modul pe auto (`/approvals auto` sau "
        "`nerva approvals mode auto`), apoi aprobă cererea — ea a rămas în așteptare."
    )
    return en, ro


# ── answering ────────────────────────────────────────────────────────────────

async def respond(orch: Any, ref: object, approve: bool, *, responder: Responder, by: str,
                  reason: str | None = None, code: str | None = None) -> dict:
    """Answer one card. The caller has established the owner. ``{"ok", "card", "applied"}``
    where ``ok`` says this answer is the one that stands; raises :class:`ContractError`
    when nothing was decided and why.

    An approval must quote the card's :func:`scope_code`. The store makes the decision and
    writes the answer, so of two people answering at once one wins and the other reads it."""
    from .decision_reasons import normalize_reason
    from .queue import TaskQueueError, decision_refusal

    reason = normalize_reason(reason)
    card = view(orch, ref)
    if card is None:
        raise ContractError("unknown", say(f"There is no request {ref}.", f"Nu există cererea {ref}."))
    if not card["waiting"]:
        return {"ok": False, "card": card, "applied": None}
    if card["tool"] == _hermes_kind():
        raise ContractError("review_elsewhere",
                            f"{say('Not decided', 'Nu s-a hotărât nimic')}: {review_elsewhere(card)}.")
    if approve:
        elsewhere = review_elsewhere(card)
        if elsewhere:
            raise ContractError("review_elsewhere", f"{say('Not approved', 'Nu a fost aprobată')}: {elsewhere}.")
        partial = scope_lines(card)[1]
        if partial:
            raise ContractError("not_shown", say(
                f"Not approved: {partial}. To approve it, {approve_elsewhere(card)}.",
                f"Nu a fost aprobată: {partial}. Ca s-o aprobi, {approve_elsewhere(card)}."))
        current = scope_code(orch, ref)
        if current is None or not isinstance(code, str) or code.strip().lower() != current:
            raise ContractError("changed", say(
                "Not approved: that code is not this request as it stands now.",
                "Nu a fost aprobată: codul nu este al cererii așa cum arată ea acum."))
        if card["store"] == "task":
            tasks = _tasks(orch)
            waiting_task = tasks.get(int(card["ref"])) if tasks is not None else None
            if blocked_by_mode := approval_mode_refusal(orch, waiting_task):
                raise ContractError("approval_mode", say(*blocked_by_mode))
    applied = None
    with responder_scope(responder):
        if card["store"] == "task":
            try:
                await orch.autonomy.apply_decision(int(card["ref"]), "accept" if approve else "reject",
                                                   decided_by=by, reason=reason)
            except TaskQueueError as exc:
                after = view(orch, ref)
                if after is None or after["waiting"]:
                    told = decision_refusal(exc)
                    if told and approve:
                        raise ContractError("refused", say(
                            f"Not approved: {told['detail']}",
                            f"Nu a fost aprobată: {getattr(exc, 'romanian', '') or told['detail']}")) from exc
                    raise ContractError("refused", say(
                        "The queue refused this answer; nothing changed.",
                        "Coada a refuzat acest răspuns; nu s-a schimbat nimic.")) from exc
                return {"ok": False, "card": after, "applied": None}
        else:
            # The label stays "user" (what every tool card's owner answer carries); who and
            # where are in the answer itself.
            # On the loop, as the route does: the producer waits on an event of this loop.
            item = _cards(orch).decide(card["ref"], approve, by="user", reason=reason)
            if item is None:
                raise ContractError("unknown", say(f"There is no request {ref}.", f"Nu există cererea {ref}."))
            if item.get("status") == (APPROVED if approve else REJECTED):
                body, _status = await apply_decided_card(orch, card["ref"], item)
                action = body.get("action") if isinstance(body.get("action"), dict) else {}
                applied = action.get("applied")
    after = view(orch, ref) or card
    answer = (after.get("response") or {}).get("answer")
    return {"ok": answer == (APPROVED if approve else REJECTED), "card": after, "applied": applied}


def _hermes_kind() -> str:
    from agents.core.hermes_runtime.policy import KIND

    return KIND


async def apply_decided_card(orch: Any, action_id: str, item: dict) -> tuple[dict, int]:
    """What an answered tool card changes now, wherever it was answered: the reply body and
    its HTTP status. What the card itself says decides, never the caller; a card whose
    producer is waiting for it, or a client's own request, needs nothing here."""
    if item.get("tool") == "memory.write_proposal":
        # H443 — a held memory write lands, or is dropped, now. What the card itself
        # says in the queue decides (never this request's body), and only the card the
        # proposal queued: a card that merely names a proposal changes nothing.
        store = getattr(orch, "memory_proposals", None)
        proposal_id = str((item.get("args") or {}).get("proposal_id") or "")
        # The ledger's lock is held across its disk writes: read it off the event loop.
        rec = await asyncio.to_thread(store.get, proposal_id) if store is not None else None
        if rec is None or rec.get("card") != action_id:
            return {"ok": True, "action": {
                **item, "note": "this card is not a held memory write's own approval card: nothing was written"}}, 200
        outcome = await orch.settle_memory_proposals(proposal_id)
        if outcome.get("applied") and getattr(orch, "_core_rings_reread", None) is not None:
            orch._core_rings_reread = None
        return {"ok": True, "action": {**item, "applied": outcome}}, 200
    if str(item.get("tool", "")).startswith("skill.curator."):
        operations = getattr(orch, "curator_operations", None) if orch else None
        if operations is None:
            return {"ok": False, "action": item,
                    "applied": {"ok": False, "reason": "curator_unavailable"}}, 503
        from agents.core.skills.curator_authority import curator_authorize

        try:
            outcome = await asyncio.to_thread(
                operations.apply_decision, action_id, authorize=curator_authorize(orch)
            )
            if not isinstance(outcome, dict) or type(outcome.get("ok")) is not bool:
                raise ValueError("invalid curator outcome")
        except Exception:
            logger.warning("Curator application unavailable; exact approval remains recorded")
            return {"ok": False, "action": {**item, "applied": {
                "ok": False, "reason": "curator_apply_unavailable"}}}, 503
        return {"ok": bool(outcome.get("ok")), "action": {**item, "applied": outcome}}, 200
    if item.get("tool") == "skill.batch_proposal":
        # H665 — a decided batch lands now, whole or not at all; only its own card decides it.
        store = getattr(orch, "skill_batches", None)
        loader = getattr(orch, "skills", None)
        batch_id = str((item.get("args") or {}).get("batch_id") or "")
        if store is None or loader is None:
            return {"ok": True, "action": {**item, "note": "skill batches are not available"}}, 200
        from agents.core.paths import data_path

        # review-H665 #2 — the card's own status decides, not the request: an approve
        # posted after a rejection or an expiry never applies the batch.
        outcome = await asyncio.to_thread(store.decide, batch_id, action_id, _cards(orch), loader,
                                          backup_dir=data_path("skills", "batch-archive"))
        return {"ok": True, "action": {**item, "applied": outcome}}, 200
    if item.get("tool") == "skill.patch_proposal":
        # H318 review — a decided skill change lands now, not at the curator's next night
        # (which never comes while the learning loop is off, the default).
        store = getattr(orch, "skill_proposals", None)
        rec = store.get(str((item.get("args") or {}).get("proposal_id") or "")) if store is not None else None
        if rec is None or rec.get("card") != action_id:
            # Only the card a proposal queued decides it (review-H318b m-6): say so, rather
            # than answer as if this decision changed a skill.
            return {"ok": True, "action": {
                **item, "note": "this card is not a proposal's own approval card: no skill was changed"}}, 200
        curator = getattr(orch, "curator", None)
        if curator is not None and hasattr(curator, "apply_decisions"):
            try:
                operations = getattr(orch, "curator_operations", None) if orch else None
                apply = operations.apply_proposals if operations is not None else curator.apply_decisions
                item = {**item, "applied": await asyncio.to_thread(apply)}
            except Exception:
                logger.warning("skill proposal apply after decision failed", exc_info=True)
    return {"ok": True, "action": item}, 200
