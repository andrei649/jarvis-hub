"""live_check.py — what the steps of the check on the running bot share (:mod:`.live_trial`)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from . import outbound
from .line import Watch
from .telegram import WireCall, WireLog

#: How often a step looks whether what it waits for has happened.
TICK_S = 0.05


class HubStops(RuntimeError):
    """The hub stops, or the channel was replaced, while a step waits."""


@dataclass(frozen=True)
class Check:
    """One thing a step claims, whether it held, and the facts it was judged by."""

    ok: bool
    says: str
    facts: dict[str, Any]


@dataclass
class Trial:
    """One run of the check: the hub, the bot, and what went over its line."""

    orch: Any
    adapter: Any
    run: str
    log: WireLog
    watch: Watch
    #: The group with topics the owner named, and one of its topics (none: the check opens one).
    topic_chat: int | None = None
    topic_id: int | None = None

    def now(self) -> float:
        return self.adapter.line.clock()

    async def until(self, done: Callable[[], Any], seconds: float) -> Any:
        """What *done* answers once it is something, or None after *seconds*."""
        end = self.now() + seconds
        manager = self.orch.channel_manager
        while True:
            if found := done():
                return found
            if manager._platform_stopping or manager.get("telegram") is not self.adapter:
                raise HubStops
            if self.now() >= end:
                return None
            await asyncio.sleep(TICK_S)


def confirmed(calls: list[WireCall]) -> list[WireCall]:
    return [call for call in calls if call.message_id]


def unsure(calls: list[WireCall]) -> list[WireCall]:
    """Requests that may have arrived although nobody confirmed them."""
    return [call for call in calls if not call.message_id and not call.never_left
            and (call.status is None or call.status < 400 or call.status >= 500)]


def owner(orch: Any) -> Any:
    """The owner as the speaker of their own private chat, or the sentence that says why not."""
    chat = outbound._owner_chat_id(orch)
    if not chat.isdigit():
        return ("This goes only to the owner's private chat, and autonomy.owner_chat_id does not name one."
                if chat else f"No owner chat is configured ({outbound.OWNER_CHAT_SETTING}).")
    principal = orch._channel_principal("telegram", chat, int(chat))
    return principal if principal.admin is True else "The configured owner chat is not one of the owner's user ids."


__all__ = ["Check", "HubStops", "TICK_S", "Trial", "confirmed", "owner", "unsure"]
