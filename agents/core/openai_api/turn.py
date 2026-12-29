"""G12 — one Nerva turn started by an OpenAI-compatible client.

The turn is an ordinary orchestrator turn (``Orchestrator.handle_input`` /
``handle_input_stream``): the same memory, tools, kernel, approval queue, turn lease and usage
accounting as a HUD message. What the API decides is only *who is speaking*:

- an **owner key** speaks as the owner at the HUD (``Principal(channel="web", admin=True)``,
  the operator surface): its turns are trusted like the owner's own typing;
- any **other key** speaks on the ``openai_api`` channel as a guest
  (``Principal(channel="openai_api", sender="apikey:<id>", admin=False)``). That channel is not
  a trusted turn channel (``agents/core/action_origin.py``), so the turn's action origin is
  ``inbound`` — bound here at the boundary *and* by the orchestrator's own chokepoint, which
  never downgrades it — and the kernel escalates every mutating action it proposes to the
  owner's approval queue. The guest tool posture (``agents/core/tool_profiles.py``) applies.

Nothing a client sends (system prompt, model name, metadata) changes that classification.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

from agents.core.channels.outbound_stream import final_text

from .store import ApiKey

logger = logging.getLogger("nerva.openai_api")

#: The channel a non-owner key's turns arrive on (an inbound, untrusted channel).
CHANNEL = "openai_api"


class TurnBusy(Exception):
    """Another turn holds this conversation's lease."""


class HubBusy(TurnBusy):
    """The hub already runs as many turns as it may (H061)."""


class TurnIncomplete(Exception):
    """The turn ended without an answer (an error, a refusal, an empty reply).

    ``approvals`` names what the turn queued before it failed: those cards are still waiting."""

    def __init__(self, reason: str = "turn_failed") -> None:
        super().__init__(reason)
        self.reason = reason
        self.approvals: list[int] = []


class NoModel(Exception):
    """No model could answer: none is loaded, its call failed (H277), or (H260) the hub refused the
    one set for the turn or the agent it names, and the exception carries the hub's reason."""


@dataclass(frozen=True)
class Speaker:
    """Who the key makes the speaker of this turn."""

    channel: str
    admin: bool
    sender: str | None

    @property
    def inbound(self) -> bool:
        from agents.core.action_origin import INBOUND_ACTION_ORIGIN, origin_for_channel

        return origin_for_channel(self.channel) == INBOUND_ACTION_ORIGIN


def speaker_for(key: ApiKey) -> Speaker:
    if key.owner:
        return Speaker(channel="web", admin=True, sender=None)
    return Speaker(channel=CHANNEL, admin=False, sender=f"apikey:{key.key_id}")


@dataclass
class TurnOutcome:
    text: str
    approvals: list[int] = field(default_factory=list)
    usage: dict[str, Any] | None = None


@asynccontextmanager
async def _lease(orch, session_id: str):
    lease = getattr(orch, "turn_lease", None)
    if lease is None:
        yield True
        return
    from agents.core.turn_runtime import TurnStopped

    try:
        async with lease(session_id) as acquired:
            yield acquired
    except TurnStopped as exc:
        raise TurnIncomplete("turn_stalled") from exc


async def _load_session(orch, session_id: str) -> None:
    """Bring a conversation this API already spoke in back into memory, as a chat channel does
    for its own route (``memory.resume_session``: a no-op while it is loaded, a read of its
    snapshot after a restart). Its history identity, rewind and foreign-history fences are the
    memory layer's own; a session it cannot vouch for ends the turn instead of starting over."""
    resume = getattr(getattr(orch, "memory", None), "resume_session", None)
    if not callable(resume):
        return                                   # a stand-in hub without session memory
    try:
        await resume(session_id)
    except Exception as exc:  # noqa: BLE001 — e.g. an unverified rewind: refuse, never guess
        raise TurnIncomplete("session_unavailable") from exc


async def run_turn(orch, key: ApiKey, text: str, *, session_id: str, agent_override: str | None,
                   known_session: bool,
                   on_token: Callable[[str], Awaitable[None]] | None = None,
                   on_tool: Callable[[dict], None] | None = None,
                   model: str = "") -> TurnOutcome:
    """Run the turn as the key's speaker; raise :class:`TurnBusy`, :class:`NoModel` or
    :class:`TurnIncomplete` instead of returning a failure as if it were the answer.

    *on_tool* hears this turn's own tool events, cut to the trail's live fields (H560). *model* is
    the name the client sent: ``moa:<preset>`` of an owner key answers this turn (H375); no other
    name changes which model does."""
    from contextlib import nullcontext

    from agents.core.action_origin import (
        INBOUND_ACTION_ORIGIN,
        bind_action_origin,
        reset_action_origin,
    )
    from agents.core.channels.outbound_safety import EMPTY_TURN_REPLY
    from agents.core.commands import Principal
    from agents.core.kernel.unattended import through_door
    from agents.core.llm.base import is_backend_failure_reply
    from agents.core.observability.tool_events import turn_listener
    from agents.core.orchestrator import (
        NO_MODEL_REPLY,
        TURN_BUSY_REPLY,
        bind_turn_principal,
        reset_turn_principal,
    )
    from agents.core.session_access import through
    from agents.core.session_runtime import message_model_scope, read_as_scope
    from agents.core.turn_approvals import open_turn_approvals, reset_turn_approvals
    from agents.core.turn_runtime import (
        TURN_CAPACITY_REPLY,
        not_answered,
        nothing_sent,
        refusal_reply,
    )
    from agents.core.turn_usage import turn_usage_scope

    choice = None
    if key.owner and model.startswith("moa:"):
        from agents.core.runtime_commands import choose_for_message
        from agents.core.session_runtime import RuntimeChoiceError

        try:
            choice = await choose_for_message(orch, model, None, agent_override or "jarvis")
        except RuntimeChoiceError as exc:
            raise NoModel(str(exc)) from None
        # The answer goes out under the preset's name, so no agent with a model of its own writes it.
        agent_override = agent_override or "jarvis"
    speaker = speaker_for(key)
    principal_token = bind_turn_principal(Principal(channel=speaker.channel, sender=speaker.sender,
                                                    admin=speaker.admin))
    # Taint at the boundary: a guest key's turn is inbound before the orchestrator sees it.
    origin_token = bind_action_origin(INBOUND_ACTION_ORIGIN) if speaker.inbound else None
    sink, approvals_token = open_turn_approvals()
    usage = None
    try:
        listening = turn_listener(on_tool) if on_tool is not None else nullcontext()
        # H435: an owner key's turn runs under the ``web`` channel's rules; the conversation
        # still says which door it came through.
        # H388: and a program reads the reply, so nothing is said of how a page draws it.
        # H676: a program holds the key, so nobody is there to answer an approval card.
        door = through_door("api-guest" if speaker.inbound else "api-owner")
        with (turn_usage_scope() as collector, listening, through("openai_api"), read_as_scope("openai_api"), door,
              message_model_scope(choice)):
            async with _lease(orch, session_id) as acquired:
                if not acquired:
                    raise HubBusy() if refusal_reply(TURN_BUSY_REPLY) == TURN_CAPACITY_REPLY else TurnBusy()
                if known_session:
                    await _load_session(orch, session_id)
                kwargs = {"channel": speaker.channel, "agent_override": agent_override, "session_id": session_id}
                try:
                    if on_token is not None:
                        reply = await orch.handle_input_stream(text, on_token=on_token, **kwargs)
                    else:
                        reply = await orch.handle_input(text, **kwargs)
                except (asyncio.CancelledError, TurnBusy, TurnIncomplete):
                    raise
                except Exception as exc:
                    logger.exception("openai_api: turn failed")
                    raise TurnIncomplete("turn_failed") from exc
            usage = collector.snapshot()
    except TurnIncomplete as exc:
        exc.approvals = list(sink)
        raise
    finally:
        approvals = list(sink)
        reset_turn_approvals(approvals_token)
        if origin_token is not None:
            reset_action_origin(origin_token)
        reset_turn_principal(principal_token)
    if reply == TURN_BUSY_REPLY:
        raise TurnBusy()
    if reply == NO_MODEL_REPLY:
        raise NoModel()
    if nothing_sent(reply):
        raise NoModel(reply)
    failed: Exception | None = None
    if not isinstance(reply, str) or not reply.strip() or reply == EMPTY_TURN_REPLY:
        failed = TurnIncomplete("empty_reply")
    elif is_backend_failure_reply(reply):
        failed = NoModel(final_text(reply))
    elif not_answered(reply):
        failed = TurnIncomplete("turn_failed")
    if failed is not None:
        failed.approvals = approvals      # what the turn queued before its model failed still waits
        raise failed
    # This is the authoritative model answer for every OpenAI protocol shape and
    # every stored response. Keep client inputs and protocol metadata untouched.
    return TurnOutcome(text=final_text(reply), approvals=approvals, usage=usage)


__all__ = ["CHANNEL", "HubBusy", "NoModel", "Speaker", "TurnBusy", "TurnIncomplete", "TurnOutcome", "run_turn",
           "speaker_for"]
