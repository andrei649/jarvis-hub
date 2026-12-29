"""Quickbar routes — resolve one typed line into a plan, and nothing else.

`agents/core/quickbar.py` has shipped a complete, pure command service since 0.64
with no route and no consumer: a parser nobody could reach, which is code that
looks alive and is not. These are the two routes that make it reachable.

Both are **read-only**, and that is the whole design rather than an omission:

* **Resolving is not doing.** The route returns a plan; the HUD then takes the
  ordinary path for whatever the plan names. A quickbar that also *executed*
  would be a second, keyboard-shaped route to every action in the product —
  reached in one keystroke, bypassing the affordances that make the normal paths
  reviewable. The parser's own docstring promises it "never performs the action";
  a route that performed would make that promise false from outside the module.
* **A `summon` plan is not a summon.** It names an agent. Sending the message is
  the chat path, with the governance the chat path has.
* **No history on the server.** `CommandBar` keeps a bounded in-memory recall
  list, and this deliberately does not expose it: a server-side quickbar history
  is a keystroke log of everything the owner typed into a floating bar, and it
  would be the most sensitive store in the product for the least reason. Recall
  belongs in the browser, per viewer.

A slash line is judged as the chat would judge it for the same person (H231,
`agents/core/command_resolution.py`): that lookup reads the owner's stores and
skill folders, so it runs off the loop. It never enters a handler.
"""

from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from agents.core.app_state import get_orch
from agents.core.routers._deps import _web, user_guard
from agents.core.web_helpers import nocache_json

router = APIRouter(tags=["quickbar"])
logger = logging.getLogger("jarvis.quickbar")

# The parser caps input at 2000 chars itself. This cap is smaller and exists so a
# request body that large is refused at the edge rather than parsed and trimmed —
# the bar is one line, and anything longer is not a bar line.
MAX_INPUT = 2_000


class QuickbarBody(BaseModel):
    text: str = Field(default="", max_length=MAX_INPUT)
    # Whom the line would be sent to; a chat with nobody chosen is Jarvis's.
    agent: str = Field(default="jarvis", min_length=1, max_length=64)


def _plan(text: str, orch, principal, agent: str) -> dict:
    from agents.core.command_resolution import resolve
    from agents.core.commands import CommandRegistry
    from agents.core.quickbar import parse_command

    if isinstance(getattr(orch, "commands", None), CommandRegistry):
        try:
            return parse_command(text, lambda line: resolve(line, orch=orch, principal=principal, agent=agent))
        except Exception as exc:
            # The line is the owner's text: only that the lookup failed is written down.
            logger.warning("quickbar: the chat's commands could not be read: %s", type(exc).__name__)
    plan = parse_command(text)
    if plan["kind"] == "unresolved" and text.lstrip().startswith("/"):
        plan |= {"code": "commands_unavailable", "reason": f"{plan['reason']}: the chat's commands cannot be read right now"}
    return plan


@router.post("/api/quickbar/resolve", dependencies=[Depends(user_guard)])
async def quickbar_resolve(body: QuickbarBody, request: Request):
    """What one typed line means. Returns a plan; performs nothing.

    A POST rather than a GET because the line is user text that should not land
    in a URL, a proxy log or a browser history — not because anything changes.
    """
    principal = _web()._web_principal(request)
    plan = await asyncio.to_thread(_plan, body.text, get_orch(), principal, body.agent)
    return nocache_json({"ok": True, "plan": plan})


@router.get("/api/quickbar/help", dependencies=[Depends(user_guard)])
async def quickbar_help():
    """The command menu, grounded in the destinations that actually exist.

    Built from the same `_NAV` table the parser resolves against, so the menu
    cannot advertise a destination a plan could never point at.
    """
    from agents.core.quickbar import AGENTS, CENTER_TABS, HUD_MODES, help_commands

    return nocache_json(
        {
            "ok": True,
            "commands": help_commands(),
            "agents": list(AGENTS),
            "modes": list(HUD_MODES),
            "tabs": list(CENTER_TABS),
        }
    )
