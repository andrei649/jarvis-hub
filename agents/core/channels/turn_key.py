"""The key each outbound message gets by itself, so that every try of it is the same delivery (H081).

A message Nerva sends while it answers a chat belongs to that turn. Its key is a digest of what
was answered (the channel, the bot, the chat, its topic and the platform's own id of the inbound
update) and the message's place in the turn::

    turn:<digest>:reply        the answer
    turn:<digest>:note-1       the first other message of the turn

The same update handled twice therefore gives the same keys, and the ledger holds the second
answer back. A turn the platform gave no id (one the hub started, a web or voice turn) gets a
random one. A message outside every turn, or to another chat than the turn's, is a delivery of
its own: ``send:<random>``. Nothing here is derived from the text.

Only a message of a turn is a *reply*: ``ChannelManager`` keeps its text until it is delivered
and sends it again after a restart. A caller that is told whether its message went out (the
send route, a webhook, an approved task, a background task) decides about a retry itself, and uses :func:`outside`.
"""

from __future__ import annotations

import contextvars
import hashlib
import json
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

_TURN: contextvars.ContextVar[Turn | None] = contextvars.ContextVar("channel_turn", default=None)
_PART: contextvars.ContextVar[str] = contextvars.ContextVar("channel_turn_part", default="note")
REPLY = "reply"


@dataclass(slots=True)
class Turn:
    """One turn of one chat, and how many messages of each part it has sent."""

    channel: str
    chat: str
    sender: str | None
    digest: str
    topic: int | None = None
    #: The conversation the turn was saved in, once that is known: deleting it deletes a kept reply.
    session: str | None = None
    taken: dict[str, int] = field(default_factory=dict)

    def take(self, part: str) -> str:
        number = self.taken[part] = self.taken.get(part, 0) + 1
        # "reply" is one message; a turn that answers twice (it should not) still sends both.
        return f"turn:{self.digest}:{part}" + ("" if part == REPLY and number == 1 else f"-{number}")

    def give_back(self, part: str) -> None:
        """The message that took the last key of *part* never left: the next one is that message."""
        self.taken[part] = max(0, self.taken.get(part, 0) - 1)


def current() -> Turn | None:
    return _TURN.get()


def of_chat(channel: str, chat: Any) -> Turn | None:
    """The running turn, when a message to *chat* on *channel* belongs to it."""
    turn = _TURN.get()
    return turn if turn is not None and (turn.channel, turn.chat) == (channel, str(chat)) else None


@contextmanager
def turn(channel: str, chat: Any, *, sender: Any = None, topic: int | None = None,
         inbound: Any = None, scope: str = "", session: str | None = None):
    """What is sent in here to *chat* answers one message of it. *inbound* is the platform's id of
    that message, with whatever makes it unique (the bot, the topic); None when it has none.
    *scope* keeps two stages of one message apart (reading it, answering it)."""
    ident = uuid.uuid4().hex if inbound is None else inbound
    digest = hashlib.sha256(json.dumps([channel, str(chat), ident, scope], default=str).encode()).hexdigest()[:32]
    token = _TURN.set(Turn(channel, str(chat), None if sender is None else str(sender), digest, topic, session))
    try:
        yield
    finally:
        _TURN.reset(token)


@contextmanager
def ensure(channel: str, chat: Any, *, sender: Any = None, topic: int | None = None):
    """The turn its adapter opened, or a new one with an id of its own."""
    if of_chat(channel, chat) is not None:
        yield
        return
    with turn(channel, chat, sender=sender, topic=topic):
        yield


@contextmanager
def outside():
    """What is sent in here is not a reply of the running turn: its caller learns the outcome."""
    token = _TURN.set(None)
    try:
        yield
    finally:
        _TURN.reset(token)


@contextmanager
def replying():
    """The next message is the turn's answer."""
    token = _PART.set(REPLY)
    try:
        yield
    finally:
        _PART.reset(token)


def next_key(channel: str, chat: Any) -> str:
    """The key of the message about to go to *chat* on *channel*."""
    running = of_chat(channel, chat)
    return running.take(_PART.get()) if running is not None else f"send:{uuid.uuid4().hex}"


__all__ = ["REPLY", "Turn", "current", "ensure", "next_key", "of_chat", "outside", "replying", "turn"]
