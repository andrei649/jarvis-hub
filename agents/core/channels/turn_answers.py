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
_CLAIMED: contextvars.ContextVar[Files | None] = contextvars.ContextVar("channel_send_claimed", default=None)
#: The inbox of the hub's gateway. Weak: a gateway that is gone keeps nothing.
_inbox: weakref.ref | None = None


class Files:
    """What became of the files a reply names (``MEDIA:``), for its copy in the thread. True once
    the chat got one of them, or was told why not."""

    def __init__(self) -> None:
        #: One entry for each file, in order: its line, "" when nothing was said of it, or None
        #: while that is not known.
        self.lines: list[str | None] = []
        self._refusals = ""

    def __bool__(self) -> bool:
        return bool(self._refusals or any(self.lines))

    def arrived(self, index: int, name: str) -> None:
        self.lines[index - 1] = f"[file: {name}]"

    def refused(self, line: str, told: object) -> None:
        """*line* said of every file without a line of its own; *told*: the chat got it."""
        self.lines = [known or "" for known in self.lines]
        self._refusals = line if told else ""

    def shown(self, named: list[str]) -> list[str]:
        """The lines of the thread; *named* stands for the files nothing is known of."""
        rest = [line if known is None else known
                for known, line in zip(self.lines or [None] * len(named), named, strict=False)]
        return [line for line in (*rest, self._refusals) if line]


def files_of(count: int) -> Files:
    """Where the send under way says what became of the *count* files of its reply."""
    under_way = _CLAIMED.get()
    files = Files() if under_way is None else under_way
    files.lines, files._refusals = [None] * count, ""
    return files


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
    """The caller reports what is sent in here, so the sends inside it do not. It gets what
    became of the files of a reply, to pass to :func:`note`."""
    outer = _CLAIMED.get()
    files = Files() if outer is None else outer
    token = _CLAIMED.set(files)
    try:
        yield files
    finally:
        _CLAIMED.reset(token)


def is_claimed() -> bool:
    return _CLAIMED.get() is not None


async def reported(channel: str, target: object, message: object,
                   send: Callable[[], Awaitable]) -> SendResult:
    """``await send()`` as a ``SendResult``, and the message reported unless a caller claimed it."""
    with delivery_ledger.outcome_scope() as outcome:
        if is_claimed():
            return result_of(await send(), outcome)
        with claimed() as files:
            try:
                sent = result_of(await send(), outcome)
            except asyncio.CancelledError:
                note(channel, target, message, confirmed=False, files=files)     # it may have left already
                raise
    if sent or outcome.partial or outcome.ambiguous or files:
        note(channel, target, message, confirmed=bool(sent or files), files=files)
    return sent


def note(channel: str, target: object, message: object, *, confirmed: bool,
         files: Files | None = None) -> None:
    """One send of *message*: confirmed by the platform, or one that may have arrived. *files*
    says what became of the files it names.
    Never raises: the message is out, only its copy can be lost."""
    keeper = _KEEPER.get()
    try:
        if keeper is not None and keeper[:2] == (channel, str(target)):
            text = _as_answered(channel, message, files)
            if text.strip():
                keeper[2](text, confirmed)
            return
        inbox = _inbox() if _inbox is not None else None
        text = (_as_answered(channel, message, files) if files is not None and files.lines
                else str(sanitize_outbound(str(message or ""))))
        if inbox is not None and text.strip():
            inbox.record_to_chat(channel, str(target), text, unconfirmed=not confirmed)
    except Exception as exc:  # noqa: BLE001
        logger.warning("a message sent on %s was not added to its thread: %s", channel, type(exc).__name__)


def _as_answered(channel: str, message: object, sent: Files | None = None) -> str:
    """The words the transport puts in the chat: cleaned the same way, and for a file the reply
    names by its path (``MEDIA:``) what the chat got: the file, or why not. When that is not
    known, the file's name. Only a turn's own reply attaches files; any other message keeps
    such a line, and so does its copy."""
    text = str(sanitize_outbound(str(message or "")))
    if channel != "telegram" or isinstance(message, EphemeralReply):
        return text
    words, paths = extract_directives(text)
    if not paths:
        return text
    files = [f"[file to attach: {_FOLDERS.sub('', path)}]" for path in paths]
    if sent is not None:
        files = [str(sanitize_outbound(line)) for line in sent.shown(files)]
    return "\n".join([words, *files]).strip()
