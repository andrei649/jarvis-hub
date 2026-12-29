"""H062 — a copy of what Nerva sent on its own, in the conversation that received it.

A scheduled reminder, the morning brief, a ``nerva send`` or an approved reply reaches a chat
without a turn, so the chat's conversation did not know about it and a reply such as "do the
second one" referred to nothing. After a confirmed delivery the same words are appended to
that conversation as Nerva's.

What holds for every copy:

* **The sender never waits.** The copy is a background task that queues for the conversation's
  turn lease like any turn, so a running turn, and one already queued behind it, go first. It
  runs in a context of its own: a send made inside a turn must not borrow that turn's lease.
* **A failure costs only the copy.** It is logged with its reason and never changes what the
  send reports.
* **Only the chat that got the message.** The copy goes to the session the next message from
  that chat will use, a due reset applied first.
* **Text from outside stays data.** Only words the owner or Nerva wrote are stored as Nerva's
  own. Anything else is quoted line by line inside the untrusted fence, and never enters the
  shared conversation the owner's HUD acts from, where a one-line note stands for it.
* **A strictly local agent's answer is not repeated**, because the conversation it would join
  may be answered by a cloud model later. Nor are bank figures, unless the owner agreed to that.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import sqlite3
from typing import Any

from .session import SessionSource, shares_conversation

logger = logging.getLogger("jarvis.channels.session_mirror")

#: Who wrote the words: the owner (a reminder), Nerva (an answer it composed), or anyone else.
OWNER_TEXT, NERVA_TEXT, OUTSIDE_TEXT = "owner", "nerva", "outside"

MAX_CHARS = 2_000
#: Copies waiting at once on this hub. A chat stuck behind a hung turn drops the rest.
MAX_WAITING = 64
#: Each try waits as long as a turn would for its lease (``_turn_lease_max_wait``).
_TRIES = 3
_RETRY_SECONDS = 1.0
CLOSE_SECONDS = 3.0
_MAX_WEB_CLIENTS = 16
_NOT_REPEATED = "Its text is not repeated here; scheduled output is kept under Jobs."


class Copies:
    """The copies one hub has still to store."""

    def __init__(self) -> None:
        self._tasks: set[asyncio.Task] = set()
        self._closed = False

    def __len__(self) -> int:
        return len(self._tasks)

    def add(self, work) -> bool:
        """Start *work* in the background; False when the hub is stopping or too many wait."""
        if self._closed or len(self._tasks) >= MAX_WAITING:
            work.close()
            return False
        task = asyncio.get_running_loop().create_task(work, context=contextvars.Context())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return True

    async def drain(self) -> None:
        while self._tasks:
            await asyncio.wait(set(self._tasks))

    async def close(self, timeout: float = CLOSE_SECONDS) -> None:
        """Store what can be stored within *timeout*, then drop the rest."""
        self._closed = True
        if not self._tasks:
            return
        _done, waiting = await asyncio.wait(set(self._tasks), timeout=timeout)
        for task in waiting:
            task.cancel()
        if waiting:
            logger.warning("%d sent messages were not added to their conversation: the hub is stopping",
                           len(waiting))
            await asyncio.wait(waiting, timeout=1)
        self._tasks.clear()


def _sources(orch: Any, channel: str, kwargs: dict) -> list[SessionSource]:
    """The conversations a delivery to *channel* with these send kwargs landed in."""
    if channel == "telegram":
        chat, topic = kwargs.get("chat_id"), kwargs.get("message_thread_id")
        if chat in (None, ""):
            return []
        group = str(chat).startswith("-")
        return [SessionSource("telegram", thread_id=f"{chat}:topic:{topic}" if topic else str(chat),
                              chat_type="thread" if topic else "group" if group else "private", room=group)]
    if channel == "web":
        client = kwargs.get("client_id")
        clients = [client] if client else list(
            getattr((getattr(orch, "channels", None) or {}).get("web"), "clients", None) or ())
        return [SessionSource("web", client_id=str(item)) for item in clients[:_MAX_WEB_CLIENTS]]
    return [SessionSource("voice")] if channel == "voice" else []


def _is_shared(orch: Any, source: SessionSource) -> bool:
    return shares_conversation(orch.get_setting, source) or not (
        source.thread_id or source.sender or source.client_id)


def _without_bank_figures(orch: Any, text: str) -> str:
    """*text* with its balance alerts taken out, unless the owner lets a cloud model read them."""
    from ..autonomy.watchers import BANK_ALERT
    from ..llm.local_turn import CLOUD_OK_SETTING

    if not BANK_ALERT.search(str(text)):
        return text
    get_setting = getattr(orch, "get_setting", None)
    if callable(get_setting) and get_setting(CLOUD_OK_SETTING, False) is True:
        return text
    return "\n".join("(A bank alert. Its figures are not repeated here.)" if BANK_ALERT.search(line) else line
                     for line in str(text).splitlines())


def _withheld(author: str, *, shared: bool, private: bool) -> bool:
    """Whether the conversation keeps a fixed note instead of the words."""
    return private or (shared and author == OUTSIDE_TEXT)


def render(text: str, *, source: str, author: str, shared: bool, private: bool = False) -> str:
    """The words the conversation keeps for one delivered message."""
    from ..review_command import neutralise
    from ..security.quarantine import fence_source, fence_text
    from .outbound_safety import redact_secrets

    note = f"(Nerva sent a message here outside this conversation: {fence_source(source)}."
    if _withheld(author, shared=shared, private=private):
        return f"{note} {_NOT_REPEATED})"
    body = redact_secrets(str(text)).strip()
    if len(body) > MAX_CHARS:
        body = body[:MAX_CHARS] + "\n[... the rest of this message is cut here]"
    if author != OUTSIDE_TEXT:
        return body
    # History is read back as "[speaker]: text" lines: quoting each one keeps a line of the
    # message from posing as the owner's.
    quoted = "\n".join(f"| {line}" for line in neutralise(body).splitlines())
    return f"{note})\n{fence_text(quoted, source=source)}"


async def _store(orch: Any, source: SessionSource, text: str, *, shared: bool, origin: str,
                 channel: str | None) -> None:
    """Append one copy. Runs as its own task; every failure ends here, in the log."""
    from ..action_origin import bind_action_origin
    from .session_lifecycle import lifecycle
    from .session_reset import SessionResetError

    bind_action_origin(origin)   # this task's own context; nothing to restore
    failure = "its conversation stayed busy"
    try:
        for attempt in range(_TRIES):
            if attempt:
                await asyncio.sleep(_RETRY_SECONDS)
            if await lifecycle(orch).append(source, text, shared=shared, channel=channel):
                return
    except SessionResetError as exc:
        failure = str(exc)       # fixed texts: which part of the route was unavailable
    except (OSError, sqlite3.Error):
        failure = "the conversation could not be read or written"
    except Exception as exc:  # noqa: BLE001 — a copy must never surface in the sender
        failure = type(exc).__name__
    logger.warning("a message sent to %s was not added to its conversation: %s", source.channel, failure)


def mirror_delivery(orch: Any, channel: str, kwargs: dict, text: str, *, source: str,
                    author: str = OUTSIDE_TEXT, private: bool = False) -> None:
    """Queue the copies of one confirmed delivery. Never waits and never raises.

    *author* defaults to :data:`OUTSIDE_TEXT`: a caller states it when the words are the
    owner's or Nerva's. *private* keeps the words out of every conversation.
    """
    try:
        if not callable(getattr(getattr(orch, "memory", None), "add_turn", None)) \
                or not callable(getattr(orch, "turn_lease", None)):
            return
        from ..action_origin import DEFAULT_ACTION_ORIGIN, INBOUND_ACTION_ORIGIN, origin_for_channel
        from .session_lifecycle import lifecycle

        text = _without_bank_figures(orch, text)
        copies = lifecycle(orch).copies
        for route in _sources(orch, channel, kwargs):
            shared = _is_shared(orch, route)
            line = render(text, source=source, author=author, shared=shared, private=private)
            # H443, the conversation's standing. What Nerva composed may rest on something it
            # read, so it counts as a turn that read it. A note holds none of the message:
            # it changes nothing, whatever channel the message went out on.
            note = _withheld(author, shared=shared, private=private)
            origin = (DEFAULT_ACTION_ORIGIN if note else origin_for_channel(channel)
                      if author == OWNER_TEXT else INBOUND_ACTION_ORIGIN)
            if not copies.add(_store(orch, route, line, shared=shared, origin=origin,
                                     channel=None if note else route.channel)):
                logger.warning("a message sent to %s was not added to its conversation: "
                               "too many are waiting, or the hub is stopping",
                               channel)
    except Exception as exc:  # noqa: BLE001 — the message is delivered; only its copy is lost
        logger.warning("a sent message was not added to its conversation: %s", type(exc).__name__)


__all__ = ["Copies", "MAX_CHARS", "NERVA_TEXT", "OUTSIDE_TEXT", "OWNER_TEXT", "mirror_delivery", "render"]
