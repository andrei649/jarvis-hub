"""H080: the owner's ``message.before`` hooks, asked before Nerva takes a message.

:meth:`agents.core.channels.gateway.Gateway.route` asks here once a message passed every inbound control:
it is no duplicate, its sender is paired, the owner's rules for the channel let it through, and the
channel is below its rate limit. So a hook never hears of a sender who is held, and nothing it
answers admits one. A hook may drop the message or replace its text.

**A replaced text is nobody's word.** It must be plain words: it can not begin a command, nor be one
of the owner's reset triggers. The gateway gives it to the turn as untrusted, it never answers a question
that waits (an approval among them), and the inbox keeps what the person wrote beside it.

A slash command is not a message here: ``command.before`` is asked about it, under its name.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from ..owner_language import say

logger = logging.getLogger("jarvis.channels.message_hooks")

#: The longest text that a hook may put in the place of a message.
MAX_TEXT_CHARS = 8_000


@dataclass(frozen=True)
class Taken:
    """What the hooks made of a message: *text* goes on, or nothing does (*dropped*). *failed* says that a
    hook could not do its work, and nobody chose to drop it. *waited*: asking took time."""

    text: str
    dropped: bool = False
    failed: bool = False
    by: str = ""
    waited: bool = False

    def note(self, original: str) -> dict | None:
        """The line that the inbox keeps with the message, or None when no hook changed anything."""
        if self.dropped:
            return {"did": "failed" if self.failed else "dropped", "by": self.by, "text": ""}
        return {"did": "rewritten", "by": self.by, "text": self.text} if self.text != original else None


def _refusal(new: str) -> str | None:
    """Why *new* cannot stand in for a message, or None."""
    from ..app_state import get_orch
    from .session_lifecycle import reset_triggered

    text = new.strip()
    if not text:
        return "to_nothing"
    if len(text) > MAX_TEXT_CHARS:
        return "too_long"
    if text.startswith("/"):
        return "to_a_command"
    try:
        return "to_a_reset_trigger" if reset_triggered(get_orch().get_setting, text) else None
    except Exception:  # noqa: BLE001 — a list that cannot be read may hold it
        logger.warning("the reset triggers could not be read; a replaced text was not taken", exc_info=True)
        return "to_a_reset_trigger"


async def ask(text: str, *, channel: str, sender: object, in_room: bool, observed: bool) -> Taken:
    """Ask the hooks about one admitted message."""
    from ..commands import CommandRegistry
    from ..hooks import runner, store

    if not isinstance(text, str) or (not observed and CommandRegistry.parse(text) is not None):
        return Taken(text)
    try:
        said = await runner.decide("message.before", {
            "channel": channel, "chat_kind": "room" if in_room else "direct",
            "sender": "" if sender is None else str(sender)[:200], "text": text, "chars": len(text),
            "observed": observed}, accept=_refusal)
    except Exception:  # noqa: BLE001 — what could not be asked is not handed on
        logger.warning("the message.before hooks could not be asked", exc_info=True)
        return Taken(text, dropped=True, failed=True, waited=True)
    if said["verb"] == store.BLOCK:
        return Taken(text, dropped=True, failed=said["failed"], by=said["name"] or "", waited=True)
    changed = said["changed_by"]
    return Taken(said["text"].strip() if changed else text, by=changed[-1] if changed else "", waited=said["asked"])


def not_passed_on() -> str:
    """What the person who wrote is told when a check that failed kept the message back."""
    return say("Your message was not passed on: a check that the owner set up for messages did not work. "
               "Please send it again later.",
               "Mesajul tău nu a fost transmis: o verificare pusă de proprietar pentru mesaje nu a funcționat. "
               "Te rog trimite-l din nou mai târziu.")


__all__ = ["MAX_TEXT_CHARS", "Taken", "ask", "not_passed_on"]
