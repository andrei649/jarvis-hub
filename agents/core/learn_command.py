"""``/learn``: draft a skill in any chat, for the owner to edit and approve (H417, H073).

Hermes's ``/learn`` lets the model write the skill in place. Here the local model drafts it
from this conversation and what was typed after the command, and the draft goes where every
taught procedure goes: into Pending Skills, unused until the owner approves the text there.
The reply shows all of it, and says where to change a line first.
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets

from pydantic import ValidationError

logger = logging.getLogger("jarvis.learn_command")

LEARN_USAGE = "[for <agent>:] [<what to learn>]"


def _asked(orch, args: str) -> tuple[str, str]:
    """``(agent, topic)``. ``for pepper: …`` names who learns it; any other text is the topic."""
    head, colon, rest = args.partition(":")
    words = head.split()
    if colon and len(words) == 2 and words[0].lower() == "for":
        name = words[1].lower()
        if name in (getattr(getattr(orch, "config", None), "agents", None) or {}):
            return name, rest.strip()
    return "jarvis", args.strip()


async def learn_command(ctx) -> str:
    from .commands import note_outside_words
    from .routers.skills import ProcedureBody, _submit_procedure
    from .skills.authoring import DraftRefused, draft

    orch = ctx.orch
    loader = getattr(orch, "skills", None)
    if loader is None:
        return "Skills are not available on this hub."
    agent, topic = _asked(orch, ctx.args or "")
    try:
        found = await draft(orch, agent=agent, topic=topic, session_id=getattr(orch, "session_id", None))
    except DraftRefused as exc:
        return f"No skill was drafted. {exc}"
    if not found["own_words"]:
        note_outside_words()
    shown = [f"When: {found['description']}", *(f"{n}. {step}" for n, step in enumerate(found["steps"], 1))]
    notes = [f"- {line}" for line in found["advice"]]
    if not found["own_words"]:
        notes.append("- This conversation also holds text that is not yours, or was not watched from its start. "
                     "Read the draft with that in mind.")
    if found["left_out"]:
        notes.append(f"- {found['left_out']} message(s) were left out: an agent that never leaves this machine "
                     "took part, or it is not known who did.")
    notes = ["", "Before you approve it:", *notes] if notes else []
    try:
        body = ProcedureBody(agent=agent, description=found["description"], steps=found["steps"],
                             request_id=secrets.token_hex(16))
    except ValidationError:
        return "\n".join(["This draft is too long to save, so nothing was saved. Ask for a smaller part of it.", "",
                          *shown, *notes])
    try:
        reply = await asyncio.to_thread(_submit_procedure, orch, loader, body)
        saved = json.loads(reply.body)
    except Exception:
        logger.warning("/learn: the draft could not be saved", exc_info=True)
        saved = {"error": "the hub could not write it"}
    if not saved.get("ok"):
        return "\n".join([f"The draft was not saved: {saved.get('error') or 'refused'}.", "", *shown, *notes])
    return "\n".join([
        f"Draft skill for {agent}: {saved['skill']}. Nothing uses it until you approve it.", "", *shown, *notes, "",
        "Change it or approve it: Console → Pending skills → Review, or nerva skills learn --edit "
        f"\"{saved['skill']}\" in a terminal."])


__all__ = ["LEARN_USAGE", "learn_command"]
