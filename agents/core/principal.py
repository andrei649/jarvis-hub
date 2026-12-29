"""H278 — who is speaking in a turn, and who reads the answer: one definition for every surface.

A turn has two separate facts. **Who speaks** (:attr:`Principal.admin`: the owner or not, decided
by the surface's own proof) says what the turn may do. **Who reads the answer**
(:attr:`Principal.audience`) says what of the owner's may be put in it: in a direct chat only the
speaker reads it, in a room everyone there does. So the owner who mentions the bot in a group keeps
the owner's authority, and the turn is still given none of the owner's private things
(:func:`private_context_allowed`): a mention can never bring into a room what a direct chat would
show. Nothing here reads the text; the mention is gone from it by then.

==================  =====================================  ==================================
surface (channel)   the owner is                           who reads the answer
==================  =====================================  ==================================
``web``             the hub's admin credential             the speaker
``voice``           nobody (a microphone names no one)     the speaker
``openai_api``      an owner key, bound as ``web``         the speaker
``telegram``        the owner's Telegram user id           the speaker in a private chat, the
                                                           room in a group, a channel, a forum
                                                           topic of a group or a chat of a kind
                                                           this hub does not know
``room_peer``       nobody (another hub's member)          the room
``mcp``, ``a2a``,   nobody                                 the speaker
``widget``,
``webhook``
``satellite``       nobody (whoever is in the room)        the room: the answer is said aloud there
any other channel   nobody                                 the speaker in a chat it reports as
                                                           direct, else the room
==================  =====================================  ==================================

A room of the desktop that another hub may keep a copy of is read there too: its turns run inside
:func:`read_by_a_room`, whoever wrote the message.

:meth:`Principal.for_surface` is how a door that receives chats builds one: a chat whose kind is
missing or unknown is a room, so a door that forgets to say it narrows, never widens.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from .action_origin import TRUSTED_TURN_CHANNELS

PRIVATE = "private"
ROOM = "room"

#: What a surface calls a chat only the speaker reads (Hermes ``_DM_CHAT_TYPES``).
DIRECT_CHAT_TYPES = frozenset({"dm", "direct", "private", "im"})
#: Doors with one caller and no chat of their own, so a missing kind of chat means nothing there.
ONE_CALLER = TRUSTED_TURN_CHANNELS | {"", "unknown", "hud", "cli", "loop", "openai_api", "mcp", "a2a", "widget",
                                      "webhook"}


def is_room(channel: Any, chat_type: Any, chat: Any = None) -> bool:
    """Whether a chat of this kind is read by others than the speaker. A kind nobody knows is.
    Telegram's adapter leaves the kind out for a private chat, and gives every group a negative id."""
    kind = str(chat_type or "").strip().lower()
    if kind:
        return kind not in DIRECT_CHAT_TYPES
    channel = str(channel or "").strip().lower()
    return str(chat or "").startswith("-") if channel == "telegram" else channel not in ONE_CALLER


@dataclass(frozen=True)
class Principal:
    """Who is speaking in this turn, as far as the channel could establish."""

    channel: str = "unknown"
    sender: str | None = None
    admin: bool = False
    #: The conversation the turn came from (a Telegram chat id), when the channel
    #: has one. Per-chat commands such as ``/voice`` act on it; a channel with no
    #: conversation identity leaves it None and those commands say so.
    chat: str | None = None
    #: H058: ``dm`` or ``group`` — which list of ``commands.user_allowed_commands`` a
    #: non-owner's commands are judged against (a channel with no chat type is a DM).
    scope: str = "dm"
    #: H062: the topic of *chat* the turn came from, when that chat has topics. Not part of
    #: who the principal is, so it takes no part in comparisons.
    thread: str | None = field(default=None, compare=False)
    #: H203: the surface showed which profile this turn changes, and it is the running one.
    profile_shown: bool = False
    #: H278: others may read this chat although its ``scope`` says dm (the channel did not say
    #: what kind of chat it is).
    overheard: bool = field(default=False, compare=False)

    @property
    def audience(self) -> str:
        """:data:`PRIVATE` when only the speaker reads the answer, else :data:`ROOM`."""
        return PRIVATE if self.scope == "dm" and not self.overheard else ROOM

    @classmethod
    def for_surface(cls, channel: str, *, sender: Any = None, admin: bool = False, chat: Any = None,
                    chat_type: Any = None, thread: Any = None) -> Principal:
        """The speaker of a message that came through *channel*, from the kind of chat it reports."""
        from .slash_access import scope_for_chat_type

        room = is_room(channel, chat_type, chat)
        scope = "group" if room and channel == "telegram" else scope_for_chat_type(chat_type)
        return cls(channel=channel, sender=None if sender is None else str(sender), admin=admin is True,
                   chat=None if chat is None else str(chat), scope=scope,
                   thread=None if thread is None else str(thread), overheard=room and scope == "dm")


_read_by_a_room: ContextVar[bool] = ContextVar("nerva_read_by_a_room", default=False)


@contextmanager
def read_by_a_room(others: bool = True) -> Iterator[None]:
    """The turns started in here are answered where *others* read too, whoever is bound as their
    speaker. An inner ``False`` never takes an outer room back."""
    token = _read_by_a_room.set(others or _read_by_a_room.get())
    try:
        yield
    finally:
        _read_by_a_room.reset(token)


def audience_of(principal: Any) -> str:
    """Who reads the answer of a turn of *principal* (None: the hub's own turn)."""
    if _read_by_a_room.get():
        return ROOM
    return getattr(principal, "audience", PRIVATE)


def private_context_allowed(principal: Any, origin: str | None = None) -> bool:
    """Whether the turn may be given the owner's private things: the speaker is no guest, and
    nobody but the speaker reads the answer. Authority is a separate question (``classify_turn``)."""
    from .tool_profiles import PRINCIPAL_GUEST, classify_turn

    posture = classify_turn(principal, origin)
    return posture.principal != PRINCIPAL_GUEST and posture.audience == PRIVATE


__all__ = ["PRIVATE", "ROOM", "Principal", "audience_of", "is_room", "private_context_allowed", "read_by_a_room"]
