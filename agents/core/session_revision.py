"""H194: ask a question of a saved conversation again, as it was or put another way.

The conversation the question is in is never edited. What came before the question is copied,
exactly, into a new session (``session_copy``), the owner goes on there, and the page sends the
text as an ordinary message, so it passes every check a typed one does. This is ``/retry``
(``session_commands``) for any question, and its rules are the same: only words the owner sent
are sent again as the owner's, and a question that came with a file or a picture is not asked
without it. What the first turn did is not undone.
"""

from __future__ import annotations

import asyncio
import logging

from . import held_input, own_messages, session_commands
from .session_commands import ChangeRefused, Prepared, SessionChange

logger = logging.getLogger("jarvis.session_revision")


class RevisionRefused(ValueError):
    """Nothing was made. *reason* is for the page, the message for its reader."""

    def __init__(self, reason: str, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.reason, self.status = reason, status


def prepare(orch, source: str, turns: list[dict], users: list[int], change: SessionChange, *,
            complete: bool = True) -> Prepared:
    """What the copy holds and the text to send in it: ``change.exchange`` names the question,
    ``change.text`` its new words ("" for the stored ones)."""
    from .context_refs import MARKER, has_references

    cut = next((at for at in users if turns[at].get("exchange") == change.exchange), None)
    if cut is None:
        raise ChangeRefused("That message is not a question in this conversation any more. Nothing changed.",
                            "message_not_found")
    stored, after = str(turns[cut]["content"]), turns[cut:]
    if not change.text and not own_messages.holds(getattr(orch, "checkpoints", None), source, stored):
        raise ChangeRefused("That message is not one you sent from your own account to this conversation, or it is "
                            "too old to tell. Edit it and send it as your own. Nothing changed.", "not_yours")
    if (MARKER in stored or session_commands._MACHINE_READ in stored
            or any(turn.get("media") for turn in after if turn.get("exchange") == change.exchange or turn is after[0])
            or any(turns[cut].get(name) for name in ("history_source", "board_sources", "workshop_source"))
            or (not change.text and has_references(stored))):
        raise ChangeRefused("That message came with an image, a file, a page or a saved source that is not kept with "
                            f"it. Use /branch{f' --through {users.index(cut)}' if users.index(cut) else ''}, or start "
                            "a new conversation, and send it there with the attachment. Nothing changed.", "attachment")
    notes = getattr(orch, "notes", None)
    typed = (change.text or stored).removeprefix(notes.context_for(source) if notes is not None else "")
    return Prepared([*turns[:cut], *session_commands._sent_since(turns, cut)],
                    "Went back to an earlier message.", retry=typed.strip(), exact=True, complete=complete,
                    branch_from={"session_id": source, "source": "native", "through_turn": cut - 1} if cut else None)


async def revise(orch, source: str, exchange: str, text: str | None, *, principal,
                 expected_instance: str | None = None) -> dict:
    """Make the copy and answer ``session_id``, ``session_instance`` and the ``text`` to send."""
    from .after_turn import settled
    from .orchestrator import TURN_BUSY_REPLY, Orchestrator
    from .session_continuation import current_instance, prepare_session

    if text is not None and session_commands._words(text) is not None:
        raise RevisionRefused("command", "A command is typed in the message box, not put in place of a message.")
    instance = current_instance(orch.checkpoints, source)
    if instance is None:
        raise RevisionRefused("session_not_found", "That conversation is not here any more.", 404)
    if expected_instance is not None and expected_instance != instance:
        raise RevisionRefused("session_replaced", "That conversation was replaced. Open it again.")
    selected = orch.session_id
    try:
        async with orch.turn_lease(source) as acquired:
            if not acquired:
                raise RevisionRefused("source_busy", TURN_BUSY_REPLY)
            await settled(orch, source)
            await prepare_session(orch, source)
            made = await Orchestrator._replace_direct_session(
                orch, source, SessionChange("revise", text=text or "", exchange=exchange))
            # As for /retry: this message is asked for by name, so a chat paused by Stop goes on (H060).
            held_input.went_on(orch, made.session_id, held_input.scope_for(principal))
    except ChangeRefused as exc:
        orch.session_id = selected
        raise RevisionRefused(exc.outcome, exc.reply) from exc
    except RevisionRefused:
        orch.session_id = selected
        raise
    except asyncio.CancelledError:
        orch.session_id = selected
        raise
    except Exception as exc:
        logger.warning("a conversation could not go back to an earlier message", exc_info=True)
        orch.session_id = selected
        raise RevisionRefused("revision_unavailable",
                              "The copy could not be made. The conversation is as it was.", 503) from exc
    return {"session_id": made.session_id, "text": made.text,
            "session_instance": current_instance(orch.checkpoints, made.session_id)}
