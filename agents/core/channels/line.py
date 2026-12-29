"""line.py — a channel's line to its platform, as a check on the running bot sees it (H083, H092, H100).

Telegram's adapter keeps one :class:`Line`. In daily use it does one thing: it ends a poll that is
still open after its deadline, so a server that trickles bytes for ever is a loss like any other.

While :mod:`.live_trial` runs it does two more. It writes down when the hub asked, what came back, how
long it said it would wait, and what was heard and spoken (:class:`Watch`). And it can be cut: the poll that is open is dropped
with its connection, and every later request fails before it leaves this computer. A cut ends by
itself after ``MAX_CUT_S`` at most, when the trial ends and whenever the channel starts, so nothing
but a running trial can hold a channel down. No route, setting or message cuts a line by itself.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx

#: The longest a line can stay cut, whatever happens to the check that cut it.
MAX_CUT_S = 90.0


class LineCut(httpx.ConnectError):
    """The check cut this line: the request did not leave this computer."""


@dataclass(frozen=True)
class Loss:
    """One failed poll: when it was noticed, its kind, and the wait the channel announced."""

    at: float
    kind: str
    wait: float


@dataclass(frozen=True)
class Seen:
    """One update as it was taken from Telegram. It holds no text: the check does not read messages."""

    update_id: int
    sender: int | None
    chat: int | None
    topic: int | None
    #: The data of the button that was pressed, None for a message.
    button: str | None = None
    #: The message was a slash command.
    command: bool = False


def over_tls(resp: Any) -> bool:
    """Whether *resp* came over TLS (the client verifies that the other end is the platform's host)."""
    stream = resp.extensions.get("network_stream")
    return stream is not None and stream.get_extra_info("ssl_object") is not None


def _whole(value: Any) -> int | None:
    return value if type(value) is int else None


def seen(update: Any) -> Seen | None:
    if not isinstance(update, dict) or type(update.get("update_id")) is not int:
        return None
    press = update.get("callback_query")
    source = press if isinstance(press, dict) else update.get("message")
    if not isinstance(source, dict):
        return Seen(update["update_id"], None, None, None)
    message = source.get("message") if source is press else source
    message = message if isinstance(message, dict) else {}
    data = source.get("data") if source is press else None
    return Seen(update["update_id"], _whole((source.get("from") or {}).get("id")),
                _whole((message.get("chat") or {}).get("id")), _whole(message.get("message_thread_id")),
                data if isinstance(data, str) else None,
                source is not press and str(message.get("text") or "").startswith("/"))


@dataclass(frozen=True)
class Speech:
    """A voice note as it was heard (``heard``), an answer whose words arrived (``answered``), or that
    answer as it was said aloud (``spoken``). *facts* are sizes, lengths, digests and reasons: no words."""

    kind: str
    chat: int | None
    sender: int | None
    facts: dict[str, Any]
    #: How many messages, files and edits the channel had sent by then.
    after: int = 0


@dataclass
class Watch:
    """What happened on the line while a check looked at it."""

    #: When the hub began to ask Telegram for news, cut or not.
    tries: list[float] = field(default_factory=list)
    #: ``(when, over TLS)`` of each poll that was answered.
    polls: list[tuple[float, bool]] = field(default_factory=list)
    losses: list[Loss] = field(default_factory=list)
    updates: list[Seen] = field(default_factory=list)
    #: Every message, file and edit the channel sent, whoever asked for it (``telegram.WireCall``).
    calls: list[Any] = field(default_factory=list)
    speech: list[Speech] = field(default_factory=list)


class Line:
    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock = clock
        self.watch: Watch | None = None
        self._cut_until: float | None = None
        self._open_poll: asyncio.Timeout | None = None

    @property
    def is_cut(self) -> bool:
        if self._cut_until is not None and self.clock() >= self._cut_until:
            self._cut_until = None
        return self._cut_until is not None

    def cut(self, seconds: float) -> None:
        """Cut the line for *seconds*, ``MAX_CUT_S`` at most: the open poll ends now."""
        self._cut_until = self.clock() + max(0.0, min(float(seconds), MAX_CUT_S))
        if self._open_poll is not None and not self._open_poll.expired():
            self._open_poll.reschedule(asyncio.get_running_loop().time())

    def heal(self) -> None:
        self._cut_until = None

    async def gate(self, request: httpx.Request) -> None:
        """Request hook of the channel's client: nothing leaves over a line that is cut."""
        if self.is_cut:
            raise LineCut("the delivery check cut this line", request=request)

    @contextlib.asynccontextmanager
    async def poll(self, deadline: float):
        """One long poll. It ends after *deadline* seconds however slowly the answer comes in, and
        at once when the line is cut; ending it closes its connection."""
        if self.watch is not None:
            self.watch.tries.append(self.clock())
        limit = asyncio.timeout(deadline)
        try:
            async with limit:
                self._open_poll = limit
                try:
                    yield
                finally:
                    self._open_poll = None
        except TimeoutError as exc:
            if not limit.expired():
                raise
            if self.is_cut:
                raise LineCut("the delivery check cut this line") from exc
            raise httpx.ReadTimeout("the poll did not end in time") from exc

    def answered(self, resp: Any) -> None:
        if self.watch is not None:
            self.watch.polls.append((self.clock(), over_tls(resp)))

    def said(self, kind: str, chat: Any, sender: Any, facts: dict[str, Any]) -> None:
        if self.watch is not None:
            self.watch.speech.append(Speech(kind, _whole(chat), _whole(sender), facts, len(self.watch.calls)))

    def lost(self, kind: str, wait: float) -> None:
        if self.watch is not None:
            self.watch.losses.append(Loss(self.clock(), kind, float(wait)))

    def took(self, update: Any) -> None:
        if self.watch is not None and (found := seen(update)) is not None:
            self.watch.updates.append(found)


__all__ = ["Line", "LineCut", "Loss", "MAX_CUT_S", "Seen", "Watch", "over_tls", "seen"]
