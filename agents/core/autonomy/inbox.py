"""
inbox.py — Decision Inbox helpers (H6.2).

Pure, network-free helpers for the Telegram decision inbox: build the inline
keyboard card for a blocked task, and parse the callback_data when the user
taps a button. The TelegramChannel uses these; keeping them pure makes the
decision UX testable without a live bot.

The card itself can show the whole request, refuse it or defer it (Arată cererea /
Resping / Amân). Approving happens under the shown request (``card_prompts``), bound to
exactly that request.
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

# action → label. Refusing and deferring need no more than the card says, so they are its
# buttons. ``accept`` and ``edit`` (which never edited: it approved as it was) are only on
# cards sent before H065: a tap on one shows the request, see :func:`shown_first`.
DECISION_ACTIONS = {
    "accept": "✅ Aprob",
    "edit": "✏️ Editez",
    "reject": "❌ Resping",
    "defer": "🕓 Amân",
}

#: The actions that approve a task without naming the exact request that was read.
UNBOUND_APPROVALS = frozenset({"accept", "edit"})

_TIER_LABELS = {0: "read-only", 1: "reversibil", 2: "extern", 3: "ireversibil/bani"}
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


def _deadline(value: object) -> str | None:
    if not value:
        return None
    try:
        return owner_clock.shown(datetime.fromisoformat(str(value).replace("Z", "+00:00")), "%d.%m.%Y %H:%M")
    except ValueError:
        return "necunoscut"


def build_decision_card(task, *, group: dict | None = None) -> dict:
    """Return a Telegram sendMessage body (text + inline keyboard) for a task.

    `task` is a queue.Task (or any object/dict with id/title/agent/kind/
    risk_tier/payload).
    """
    t = _as_dict(task)
    payload = t.get("payload") or {}
    tier = int(t.get("risk_tier", 3))
    lines = [
        f"🤖 *Decizie necesară* — `#{t['id']}`",
        f"*{_md(t.get('title', '(fără titlu)'))}*",
        f"Agent: `{_md(t.get('agent', '?'))}` · Acțiune: `{_md(t.get('kind', '?'))}`",
        f"Risc: *{_TIER_LABELS.get(tier, tier)}*",
    ]
    grouped_leader = (isinstance(group, dict) and group.get('leader_id') == t['id']
                      and type(group.get('count')) is int and group['count'] >= 2)
    if grouped_leader:
        lines.append(f"{group['count']} cereri identice; aprobarea se aplică doar acestei sarcini.")
    if payload.get("rationale"):
        lines.append(f"_De ce:_ {_md(str(payload['rationale']))}")
    if payload.get("expected"):
        lines.append(f"_Rezultat așteptat:_ {_md(str(payload['expected']))}")
    if payload.get("amount"):
        lines.append(f"_Sumă:_ {payload['amount']}")
    # H065: what silence does, on the card itself. No time limit never means it will run.
    deadline = _deadline(t.get("approval_deadline_at"))
    lines.append(f"_Expiră:_ {deadline}. Fără răspuns, nu rulează." if deadline
                 else "_Fără limită de timp:_ nu rulează până nu răspunzi.")
    # H065: the card carries a summary, so it approves nothing: the button and the command
    # show the request argument by argument, and approve exactly what they showed.
    lines.append(f"_Cererea întreagă, înainte de aprobare:_ butonul de mai jos sau `/approve {t['id']}`")
    # Surface injection taint from untrusted-source tasks (e.g. transcripts) so the
    # human approving sees it — the gate stays human, but now it's informed.
    flags = payload.get("injection_flags") or []
    if flags:
        lines.append(f"⚠️ *Conținut suspect* (injection): {len(flags)} tipar(e) — verifică sursa înainte de aprobare.")
    elif payload.get("untrusted_source"):
        lines.append("_Sursă externă (neîncredere): conținut tratat ca date, nu instrucțiuni._")
    # H12.5: dry-run preview — show what the action would do before approval.
    try:
        from .dry_run import preview_task
        lines.append(f"_Preview:_ {_md(preview_task(t)['summary'])}")
    except Exception:
        logger.debug("no preview for a request card", exc_info=True)

    lines.extend(_message_lines(t, "\n".join(lines)))

    keyboard = [[{"text": "🔎 Arată cererea", "callback_data": f"apc:{t['id']}:s"}] + [
        {"text": label, "callback_data": f"{CALLBACK_PREFIX}:{t['id']}:{action}"}
        for action, label in DECISION_ACTIONS.items() if action not in UNBOUND_APPROVALS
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


def _message_lines(t: dict, card: str) -> list[str]:
    """The message this task sends and where to (H062). It ends the card, so no line of the
    message can pass for a line of the card, and a message that does not fit says so."""
    from .dry_run import outgoing_message

    message = outgoing_message(t)
    if message is None:
        return []
    to, text = message
    head = f"_Către:_ {_md(to)}\n_Mesajul întreg:_"
    cut = (f"_Către:_ {_md(to)}\n⚠️ _Doar începutul mesajului; are {len(text)} caractere. "
           "Citește-l întreg în HUD înainte de a aproba:_")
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
