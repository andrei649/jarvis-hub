"""What Nerva put in a chat, copied to the inbox thread a person reads before answering.

Only the send knows what was delivered, and to which chat. The outermost send reports each
message once: :func:`reported` around an adapter's send, or :func:`note` from a caller that
judges the send itself and holds :func:`claimed` meanwhile.

While the gateway answers a message it keeps the answers of that turn with :func:`keeping`
(also of work the turn left running), so each is filed under the message it answers. Every
other message (a background or loop reply, a reminder, a message passed on to someone else)
goes to the thread of the direct chat it was sent to, when that chat has one.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import re
import weakref
from collections.abc import Awaitable, Callable
from contextlib import contextmanager

from . import delivery_ledger
from .ephemeral import EphemeralReply
from .media_delivery import extract_directives
from .outbound_safety import sanitize_outbound
from .send_result import SendResult, result_of

logger = logging.getLogger("jarvis.channels.turn_answers")

_FOLDERS = re.compile(r".*[\\/]")
Keep = Callable[[str, bool], object]
_KEEPER: contextvars.ContextVar[tuple[str, str, Keep] | None] = contextvars.ContextVar(
    "channel_turn_answers", default=None)
_CLAIMED: contextvars.ContextVar[bool] = contextvars.ContextVar("channel_send_claimed", default=False)
#: The inbox of the hub's gateway. Weak: a gateway that is gone keeps nothing.
_inbox: weakref.ref | None = None


def follow(inbox: object) -> None:
    """*inbox* holds the threads of the chats this process sends to."""
    global _inbox
    if callable(getattr(inbox, "record_to_chat", None)):
        _inbox = weakref.ref(inbox)


@contextmanager
def keeping(channel: str, target: object, keep: Keep | None):
    """Report what this context sends to *target* on *channel* as ``keep(text, confirmed)``."""
    token = _KEEPER.set(None if keep is None else (channel, str(target), keep))
    try:
        yield
    finally:
        _KEEPER.reset(token)


@contextmanager
def claimed():
    """The caller reports what is sent in here, so the sends inside it do not."""
    token = _CLAIMED.set(True)
    try:
        yield
    finally:
        _CLAIMED.reset(token)


def is_claimed() -> bool:
    return _CLAIMED.get()


async def reported(channel: str, target: object, message: object,
                   send: Callable[[], Awaitable]) -> SendResult:
    """``await send()`` as a ``SendResult``, and the message reported unless a caller claimed it."""
    with delivery_ledger.outcome_scope() as outcome:
        if _CLAIMED.get():
            return result_of(await send(), outcome)
        with claimed():
            try:
                sent = result_of(await send(), outcome)
            except asyncio.CancelledError:
                note(channel, target, message, confirmed=False)     # it may have left already
                raise
    if sent or outcome.partial or outcome.ambiguous:
        note(channel, target, message, confirmed=bool(sent))
    return sent


def note(channel: str, target: object, message: object, *, confirmed: bool) -> None:
    """One send of *message*: confirmed by the platform, or one that may have arrived.
    Never raises: the message is out, only its copy can be lost."""
    keeper = _KEEPER.get()
    try:
        if keeper is not None and keeper[:2] == (channel, str(target)):
            text = _as_answered(channel, message)
            if text.strip():
                keeper[2](text, confirmed)
            return
        inbox = _inbox() if _inbox is not None else None
        text = str(sanitize_outbound(str(message or "")))
        if inbox is not None and text.strip():
            inbox.record_to_chat(channel, str(target), text, unconfirmed=not confirmed)
    except Exception as exc:  # noqa: BLE001
        logger.warning("a message sent on %s was not added to its thread: %s", channel, type(exc).__name__)


def _as_answered(channel: str, message: object) -> str:
    """The words the transport puts in the chat: cleaned the same way, and a file the reply
    names by its path (``MEDIA:``) as the file's name. Only a turn's own reply attaches files;
    any other message keeps such a line, and so does its copy."""
    text = str(sanitize_outbound(str(message or "")))
    if channel != "telegram" or isinstance(message, EphemeralReply):
        return text
    words, paths = extract_directives(text)
    files = [f"[file to attach: {_FOLDERS.sub('', path)}]" for path in paths]
    return "\n".join([words, *files]).strip() if files else text
