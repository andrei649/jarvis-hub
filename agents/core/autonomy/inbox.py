"""
inbox.py — Decision Inbox helpers (H6.2).

Pure, network-free helpers for the Telegram decision inbox: build the inline
keyboard card for a blocked task, and parse the callback_data when the user
taps a button. The TelegramChannel uses these; keeping them pure makes the
decision UX testable without a live bot.

The card itself can show the whole request, refuse it or defer it. Approving happens under
the shown request (``card_prompts``), bound to exactly that request.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Optional, Tuple

from agents.core import owner_clock
from agents.core.owner_language import say

logger = logging.getLogger("jarvis.autonomy.inbox")

# callback_data prefix; Telegram limits callback_data to 64 bytes.
CALLBACK_PREFIX = "aut"

# Refusing and deferring need no more than the card says, so they are its buttons. ``accept``
# and ``edit`` (which never edited: it approved as it was) are only on cards sent before H065:
# a tap on one shows the request, see :func:`shown_first`. Their labels are in :data:`WORDS`.
DECISION_ACTIONS = ("accept", "edit", "reject", "defer")

#: The card in each language the owner can choose for the app (``appearance`` ``lang``).
WORDS = {
    "en": {
        "show": "🔎 Show the request", "reject": "❌ Refuse", "defer": "🕓 Later",
        "head": "Decision needed", "untitled": "(no title)", "agent": "Agent", "action": "Action", "risk": "Risk",
        "tiers": {0: "read only", 1: "reversible", 2: "external", 3: "irreversible or money"},
        "same": "{n} identical requests; an approval counts for this one only.",
        "why": "Why", "expected": "Expected result", "amount": "Amount", "expires": "Expires",
        "unknown": "unknown", "silence": "Without an answer it does not run.",
        "no_limit": "No time limit", "until": "it does not run until you answer.",
        "whole": "The whole request, before you approve", "how": "the button below or",
        "suspect": "Suspicious content", "suspect_tail": "{n} pattern(s) found. Check the source before you approve.",
        "outside": "Outside source (not trusted): its content is treated as data, not as instructions.",
        "copy": "Runs in the sub-agent's own copy", "branch": "branch {branch}. It can write nothing else on this computer and has no network.",
        "preview": "Preview", "to": "To", "message": "The whole message",
        "cut": "Only the start of the message; it has {n} characters. Read all of it in the app before you approve",
    },
    "ro": {
        "show": "🔎 Arată cererea", "reject": "❌ Resping", "defer": "🕓 Amân",
        "head": "Decizie necesară", "untitled": "(fără titlu)", "agent": "Agent", "action": "Acțiune", "risk": "Risc",
        "tiers": {0: "doar citire", 1: "reversibil", 2: "extern", 3: "ireversibil/bani"},
        "same": "{n} cereri identice; aprobarea se aplică doar acestei sarcini.",
        "why": "De ce", "expected": "Rezultat așteptat", "amount": "Sumă", "expires": "Expiră",
        "unknown": "necunoscut", "silence": "Fără răspuns, nu rulează.",
        "no_limit": "Fără limită de timp", "until": "nu rulează până nu răspunzi.",
        "whole": "Cererea întreagă, înainte de aprobare", "how": "butonul de mai jos sau",
        "suspect": "Conținut suspect", "suspect_tail": "{n} tipar(e) — verifică sursa înainte de aprobare.",
        "outside": "Sursă externă (neîncredere): conținut tratat ca date, nu instrucțiuni.",
        "copy": "Rulează în copia sub-agentului", "branch": "ramura {branch}. Nu poate scrie altceva pe acest calculator și nu are rețea.",
        "preview": "Preview", "to": "Către", "message": "Mesajul întreg",
        "cut": "Doar începutul mesajului; are {n} caractere. Citește-l întreg în aplicație înainte de a aproba",
    },
}


def chosen_language() -> str:
    """The language the owner chose for the app; English when it cannot be read."""
    from agents.core.appearance import read_appearance

    try:
        return read_appearance()["preferences"]["lang"]
    except Exception:  # noqa: BLE001 — a card in the wrong language is better than no card
        logger.warning("the chosen language could not be read; the card is in English", exc_info=True)
        return "en"


#: The actions that approve a task without naming the exact request that was read.
UNBOUND_APPROVALS = frozenset({"accept", "edit"})

_OWNER_ONCE_DATA = re.compile(r"\Aaut1:([0-9a-f]{32}):([ar])\Z")
_CONSENT_DATA = re.compile(r"\Aautc:([0-9a-f]{32}):([sad])\Z")


def parse_consent_callback_data(data: object) -> tuple[str, str] | None:
    """Parse only the reserved reusable-consent callback alphabet."""
    match = _CONSENT_DATA.fullmatch(data) if type(data) is str else None
    if match is None:
        return None
    return match.group(1), {"s": "session", "a": "always", "d": "deny"}[match.group(2)]


def build_consent_card(task, offer, nonce: str) -> dict:
    """Show one exact current offer; callback data contains no task authority."""
    from ..security.scanner import SecretScanner
    from .consent_types import ConsentOffer
    from .terminal_consent_categories import terminal_consent_descriptions

    if parse_consent_callback_data(f"autc:{nonce}:s") != (nonce, "session"):
        raise ValueError("invalid consent nonce")
    t = _as_dict(task)
    payload = t.get("payload") if type(t.get("payload")) is dict else {}
    args = payload.get("args") if type(payload.get("args")) is dict else {}
    if (type(offer) is not ConsentOffer or type(t.get("id")) is not int
            or t["id"] != offer.task_id or t.get("kind") != "toolrpc.terminal_run"
            or payload.get("tool") != "terminal_run"
            or not offer.member_ids or t["id"] not in offer.member_ids
            or not offer.categories):
        raise ValueError("consent card requires a current terminal offer")
    target, command = args.get("target"), args.get("command")
    if (type(target) is not str or not target or len(target) > 96
            or type(command) is not str or not command or len(command) > 4000):
        raise ValueError("consent terminal request is malformed or oversized")
    try:
        scanner = SecretScanner()
        redacted_target = scanner.redact(target)
        redacted_command = scanner.redact(command)
        from .terminal_risk import classify
        if (type(redacted_target) is not str or type(redacted_command) is not str
                or len(redacted_target) > 96 or len(redacted_command) > 24_000):
            raise ValueError("consent redaction exceeded delivery budget")
        descriptions = terminal_consent_descriptions()
        categories = tuple(descriptions.get(item.key, item.key) for item in offer.categories)
        text = "\n".join((
            say(f"⚠️ Reusable terminal consent for request #{t['id']}",
                f"⚠️ Permisiune de durată pentru terminal, la cererea #{t['id']}"),
            say("Choose a scope for the reviewed warning categories.",
                "Alege cât ține permisiunea pentru avertismentele de mai jos."),
            say("Session: this session and matching reviewed target. Always: matching future sessions where the category permits it.",
                "Conversația: conversația aceasta și aceeași țintă. Mereu: și conversațiile viitoare, unde avertismentul permite asta."),
            say("Session-only categories remain session-only. Deny runs nothing.",
                "Ce ține doar de conversație rămâne doar pentru ea. Refuzul nu rulează nimic."),
            say("Warnings: ", "Avertismente: ") + "; ".join(categories),
            say("Risk: ", "Risc: ") + classify(command)["summary"],
            say("Target: ", "Țintă: ") + redacted_target,
            say("Command: ", "Comandă: ") + redacted_command,
            say(f"Pending identical requests in this offer: {len(offer.member_ids)}",
                f"Cereri identice în așteptare: {len(offer.member_ids)}"),
        ))
        if len(text.encode("utf-16-le")) // 2 > 24_576:
            raise ValueError("consent card exceeds delivery budget")
    except (UnicodeError, KeyError, AttributeError) as exc:
        raise ValueError("consent card cannot be rendered") from exc
    return {"text": text, "reply_markup": {"inline_keyboard": [[
        {"text": say("✅ This session", "✅ Conversația aceasta"), "callback_data": f"autc:{nonce}:s"},
        {"text": say("✅ Always", "✅ Mereu"), "callback_data": f"autc:{nonce}:a"},
        {"text": say("❌ Deny", "❌ Refuză"), "callback_data": f"autc:{nonce}:d"},
    ]]}}


def parse_owner_once_callback_data(data: object) -> tuple[str, str] | None:
    """Parse only the reserved, one-use callback alphabet."""
    match = _OWNER_ONCE_DATA.fullmatch(data) if type(data) is str else None
    if match is None:
        return None
    return match.group(1), "once" if match.group(2) == "a" else "deny"


def build_owner_once_card(task, nonce: str) -> dict:
    """Display the full valid terminal request, redacted for owner delivery."""
    if parse_owner_once_callback_data(f"aut1:{nonce}:a") != (nonce, "once"):
        raise ValueError("invalid owner-once nonce")
    t = _as_dict(task)
    payload = t.get("payload") if isinstance(t.get("payload"), dict) else {}
    args = payload.get("args") if isinstance(payload.get("args"), dict) else {}
    if payload.get("tool") != "terminal_run" or type(t.get("id")) is not int:
        raise ValueError("owner-once card requires terminal task")
    if (type(args.get("target")) is not str or not args["target"]
            or len(args["target"]) > 96 or type(args.get("command")) is not str
            or not args["command"] or len(args["command"]) > 4000):
        raise ValueError("owner-once terminal request is malformed or oversized")

    from ..child_terminal import card_facts
    from ..security.scanner import SecretScanner
    from .terminal_risk import classify

    scanner = SecretScanner()

    def preview(value: object, limit: int) -> str:
        try:
            redacted = scanner.redact(value)
        except Exception:
            raise ValueError("owner-once redaction unavailable") from None
        if len(redacted) > limit:
            raise ValueError("owner-once redacted command does not fit")
        return redacted

    text = "\n".join((
        say(f"⚠️ Guardian denied terminal request #{t['id']}.", f"⚠️ Gardianul a refuzat cererea de terminal #{t['id']}."),
        say("Approve this exact request once, or keep it denied.",
            "Aprobă o singură dată exact această cerere sau las-o refuzată."),
        say("Tool: ", "Unealtă: ") + "terminal_run",
        say("Risk: ", "Risc: ") + classify(args["command"])["summary"],
        say("Target: ", "Țintă: ") + preview(args.get("target"), 96),
        *([say("Only in the sub-agent's own copy, branch: ", "Doar în copia sub-agentului, ramura: ") + preview(where[1], 240)]
          if (where := card_facts(payload)) else []),
        say("Command: ", "Comandă: ") + preview(args.get("command"), 24_000),
    ))
    try:
        if len(text.encode("utf-16-le")) // 2 > 24_576:
            raise ValueError("owner-once card exceeds bounded delivery budget")
    except UnicodeEncodeError:
        raise ValueError("owner-once card contains invalid Unicode") from None
    return {"text": text, "reply_markup": {"inline_keyboard": [[
        {"text": say("✅ Allow once", "✅ Permite o dată"), "callback_data": f"aut1:{nonce}:a"},
        {"text": say("❌ Deny", "❌ Refuză"), "callback_data": f"aut1:{nonce}:r"},
    ]]}}


@dataclass(frozen=True)
class OwnerTaskRegistrationContext:
    """Internal admin-route provenance, outside every task/receipt/execution byte."""

    request_json: str

    @classmethod
    def from_request(cls, request: dict) -> OwnerTaskRegistrationContext | None:
        # Share the conservative JSON/authority-claim rules with action registrations.
        from .approval_grouping import _valid_json

        try:
            if not isinstance(request, dict) or not _valid_json(request):
                return None
            authority_keys = {'kernel_mediation', 'mediation_receipt', 'mediation_scope',
                              'mediation_policy_revision', 'mediation_enqueue_id', 'mediation_execution_id',
                              'kernel_intake_id', 'kernel_intake_evidence', 'approval_context', 'authorization'}

            def contains_authority(value):
                if isinstance(value, dict):
                    return any(key in authority_keys or contains_authority(child) for key, child in value.items())
                if isinstance(value, list):
                    return any(contains_authority(child) for child in value)
                return False

            if contains_authority(request):
                return None
            encoded = json.dumps(request, sort_keys=True, ensure_ascii=False,
                                 separators=(',', ':'), allow_nan=False)
            return cls(encoded) if len(encoded.encode('utf-8')) <= 65_536 else None
        except (TypeError, ValueError, RecursionError, UnicodeError):
            return None


def is_decision_notification_leader(queue, task) -> bool:
    """Suppress a pending follower before any delivery/budget/push bookkeeping."""
    task_id = task.get('id') if isinstance(task, dict) else task.id
    group = queue.pending_group(task_id)
    return group is None or group['leader_id'] == task_id


def _deadline(value: object, unknown: str) -> str | None:
    if not value:
        return None
    try:
        return owner_clock.shown(datetime.fromisoformat(str(value).replace("Z", "+00:00")), "%d.%m.%Y %H:%M")
    except ValueError:
        return unknown


def build_decision_card(task, *, group: dict | None = None, lang: str = "en") -> dict:
    """Return a Telegram sendMessage body (text + inline keyboard) for a task, in *lang*
    (:func:`chosen_language`).

    `task` is a queue.Task (or any object/dict with id/title/agent/kind/
    risk_tier/payload).
    """
    t = _as_dict(task)
    payload = t.get("payload") or {}
    tier = int(t.get("risk_tier", 3))
    words = WORDS.get(lang) or WORDS["en"]
    lines = [
        f"🤖 *{words['head']}* — `#{t['id']}`",
        f"*{_md(t.get('title', words['untitled']))}*",
        f"{words['agent']}: `{_md(t.get('agent', '?'))}` · {words['action']}: `{_md(t.get('kind', '?'))}`",
        f"{words['risk']}: *{words['tiers'].get(tier, tier)}*",
    ]
    grouped_leader = (isinstance(group, dict) and group.get('leader_id') == t['id']
                      and type(group.get('count')) is int and group['count'] >= 2)
    if grouped_leader:
        lines.append(words["same"].format(n=group["count"]))
    if payload.get("rationale"):
        lines.append(f"_{words['why']}:_ {_md(str(payload['rationale']))}")
    if payload.get("expected"):
        lines.append(f"_{words['expected']}:_ {_md(str(payload['expected']))}")
    if payload.get("amount"):
        lines.append(f"_{words['amount']}:_ {payload['amount']}")
    # H065: what silence does, on the card itself. No time limit never means it will run.
    deadline = _deadline(t.get("approval_deadline_at"), words["unknown"])
    lines.append(f"_{words['expires']}:_ {deadline}. {words['silence']}" if deadline
                 else f"_{words['no_limit']}:_ {words['until']}")
    # H065: the card carries a summary, so it approves nothing: the button and the command
    # show the request argument by argument, and approve exactly what they showed.
    lines.append(f"_{words['whole']}:_ {words['how']} `/approve {t['id']}`")
    # Surface injection taint from untrusted-source tasks (e.g. transcripts) so the
    # human approving sees it — the gate stays human, but now it's informed.
    flags = payload.get("injection_flags") or []
    if flags:
        lines.append(f"⚠️ *{words['suspect']}* (injection): {words['suspect_tail'].format(n=len(flags))}")
    elif payload.get("untrusted_source"):
        lines.append(f"_{words['outside']}_")
    # H12.5: dry-run preview — show what the action would do before approval.
    try:
        from .dry_run import preview_task
        lines.append(f"_{words['preview']}:_ {_md(preview_task(t)['summary'])}")
    except Exception:  # noqa: BLE001 — the card still names the request and shows it on a tap
        logger.warning("a decision card goes out without its preview", exc_info=True)

    from ..child_terminal import card_facts

    if where := card_facts(payload):                          # H402
        lines.append(f"_{words['copy']}:_ {words['branch'].format(branch=_md(where[1]))}")

    lines.extend(_message_lines(t, "\n".join(lines), words))

    keyboard = [[{"text": words["show"], "callback_data": f"apc:{t['id']}:s"}] + [
        {"text": words[action], "callback_data": f"{CALLBACK_PREFIX}:{t['id']}:{action}"}
        for action in DECISION_ACTIONS if action not in UNBOUND_APPROVALS
    ]]
    return {
        "text": "\n".join(lines),
        "parse_mode": "Markdown",
        "reply_markup": {"inline_keyboard": keyboard},
    }


def shown_first(data: object) -> object:
    """What a tap means. A card says what kind of action waits, not all of it, and the
    request may have changed since: an Approve or Edit tap on an older card shows the
    request as it now stands, and only that message can approve it (H065)."""
    parsed = parse_callback_data(data) if type(data) is str else None
    return f"apc:{parsed[0]}:s" if parsed and parsed[1] in UNBOUND_APPROVALS else data


def parse_callback_data(data: str) -> Optional[Tuple[int, str]]:
    """Parse `aut:<task_id>:<action>` → (task_id, action), or None if invalid."""
    if not data or not data.startswith(CALLBACK_PREFIX + ":"):
        return None
    parts = data.split(":")
    if len(parts) != 3:
        return None
    _, raw_id, action = parts
    if action not in DECISION_ACTIONS:
        return None
    try:
        return int(raw_id), action
    except ValueError:
        return None


# ── helpers ───────────────────────────────────────────────────────
#: Telegram's bound on one message, in UTF-16 units after its Markdown is read.
_CARD_UNITS = 4096


def _units(text: str) -> int:
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def _message_lines(t: dict, card: str, words: dict) -> list[str]:
    """The message this task sends and where to (H062). It ends the card, so no line of the
    message can pass for a line of the card, and a message that does not fit says so."""
    from .dry_run import outgoing_message

    message = outgoing_message(t)
    if message is None:
        return []
    to, text = message
    head = f"_{words['to']}:_ {_md(to)}\n_{words['message']}:_"
    cut = f"_{words['to']}:_ {_md(to)}\n⚠️ _{words['cut'].format(n=len(text))}:_"
    room = _CARD_UNITS - _units(card) - 2
    if _units(text) <= room - _units(head):
        return [head, _md(text)]
    room -= _units(cut)
    shown = text.encode("utf-16-le", "surrogatepass")[:max(room, 0) * 2].decode("utf-16-le", "ignore")
    return [cut, _md(shown)]


def _as_dict(task) -> dict:
    if isinstance(task, dict):
        return task
    if hasattr(task, "to_dict"):
        return task.to_view() if hasattr(task, "to_view") else task.to_dict()
    return dict(getattr(task, "__dict__", {}))


def _md(text: str) -> str:
    """Escape the few Markdown chars that would break a Telegram message."""
    for ch in ("_", "*", "`", "["):
        text = text.replace(ch, "\\" + ch)
    return text
