"""
email_triage/main.py — Pepper's email triage skill (H2.2).

Loader-pattern skill that reads recent unread Gmail messages, prioritizes
them by VIP sender / urgency keywords / recency, and returns a formatted
Romanian-language summary with action suggestions.

Commands (see get_commands):
  triage [query]   — returns prioritized inbox summary
"""

import logging
import re
from datetime import UTC, datetime, timedelta

logger = logging.getLogger("jarvis.skills.email_triage")

_gmail = None

VIP_SENDERS = [
    "family", "mama", "tata", "sora", "frate",
    "boss", "director", "ceo", "manager",
]
URGENT_KEYWORDS = [
    "urgent", "deadline", "asap", "critical", "important",
    "today", "azi", "mâine", "maine",
    "action required", "needs attention",
]


def _get_gmail():
    global _gmail
    if _gmail is None:
        try:
            from agents.core.plugins.gmail_plugin import GmailPlugin
        except ImportError:
            try:
                from core.plugins.gmail_plugin import GmailPlugin
            except ImportError:
                logger.warning("Gmail plugin not available")
                return None
        _gmail = GmailPlugin()
    return _gmail


def get_commands() -> list[str]:
    return ["triage"]


def takes(command: str, args: str) -> bool:
    """Whether the words after "triage" are what to look for in the mail (see the skill loader).
    They are sent to Gmail, so "triage these bug reports for me" is left to an agent."""
    words = re.findall(r"\w+", args.lower())
    mail = {"email", "emails", "mail", "mails", "inbox", "unread", "messages", "mesaje", "mesajele", "emailuri", "emailurile"}
    others = {"this", "that", "these", "those", "the", "my", "our", "a", "an", "bug", "bugs", "issue", "issues", "ticket",
              "tickets", "patient", "patients", "is", "was", "should", "means"}
    return bool(mail & set(words)) or (len(words) <= 4 and not others & set(words))


def _priority_score(msg: dict) -> int:
    """Compute priority score for a message. Higher = more important."""
    score = 0
    sender = (msg.get("from", "") or "").lower()
    subject = (msg.get("subject", "") or "").lower()
    snippet = (msg.get("snippet", "") or "").lower()
    combined = f"{subject} {snippet}"

    for vip in VIP_SENDERS:
        if vip in sender or vip in combined:
            score += 30
            break

    for kw in URGENT_KEYWORDS:
        if kw in combined:
            score += 20
            break

    date_str = msg.get("date", "") or ""
    try:
        for fmt in (
            "%a, %d %b %Y %H:%M:%S %z",
            "%a, %d %b %Y %H:%M:%S %Z",
            "%d %b %Y %H:%M:%S %z",
            "%Y-%m-%dT%H:%M:%S%z",
        ):
            try:
                msg_date = datetime.strptime(date_str, fmt)
                break
            except ValueError:
                continue
        else:
            msg_date = None
        if msg_date:
            age = datetime.now(UTC) - msg_date
            if age < timedelta(hours=1):
                score += 15
            elif age < timedelta(hours=6):
                score += 10
            elif age < timedelta(hours=24):
                score += 5
    except Exception:
        pass

    return score


class _NoAnswer(str):
    """Why the service gave nothing: a scheduled round does not count it as a check that was done."""

    no_answer = True


async def triage(args: str = "", context: dict = None) -> str:
    """Return prioritized inbox summary. Degrades gracefully if Gmail unavailable."""
    args = (args or "").strip()
    gmail = _get_gmail()

    if gmail is None:
        return _NoAnswer("📧 Triage email — Gmail indisponibil.\n"
                         "Verifică token-ul OAuth sau conexiunea la internet.")

    try:
        query = f"is:unread {args}".strip()
        messages = await gmail.list_messages(max_results=20, query=query)
    except Exception as e:
        logger.warning(f"Triage Gmail error: {e}")
        return _NoAnswer("📧 Triage email — eroare la interogarea Gmail.\n"
                         f"Detalii: {e}")

    if not messages:
        return "📧 Triage email — inbox-ul este gol. Nimic de prioritizat."

    if len(messages) == 1 and messages[0].get("failure"):
        try:
            from agents.core.connector_failures import in_romanian
        except ImportError:
            from core.connector_failures import in_romanian
        return _NoAnswer(f"📧 Triage email — {in_romanian(messages[0]['failure'])}")

    if len(messages) == 1 and "error" in messages[0]:
        return _NoAnswer(f"📧 Triage email — eroare Gmail: {messages[0]['error']}")

    scored = []
    for msg in messages:
        score = _priority_score(msg)
        scored.append((score, msg))
    scored.sort(key=lambda x: x[0], reverse=True)

    lines = ["📧 Triage email — inbox priorizat:"]
    lines.append("")

    for _i, (score, msg) in enumerate(scored):
        sender = msg.get("from", "necunoscut")
        subject = msg.get("subject", "(fără subiect)")
        snippet = (msg.get("snippet", "") or "")[:100]

        if score >= 50:
            prefix = "🔴"
            action = "necesită atenție imediată"
        elif score >= 30:
            prefix = "🟡"
            action = "de revăzut azi"
        elif score >= 15:
            prefix = "🟢"
            action = "poate aștepta"
        else:
            prefix = "⚪"
            action = "prioritate scăzută"

        lines.append(f"{prefix} [{score}] {subject}")
        lines.append(f"   De la: {sender}")
        if snippet:
            lines.append(f"   Preview: {snippet}")
        lines.append(f"   Acțiune: {action}")
        lines.append("")

    lines.append(f"Total: {len(scored)} mesaje necitite.")
    return "\n".join(lines)


async def handle(cmd: str, args: str, context: dict = None) -> str:
    if cmd == "triage":
        return await triage(args, context)
    return f"[email_triage] comandă necunoscută: {cmd}"
