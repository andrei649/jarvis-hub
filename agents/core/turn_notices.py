"""Per-turn collector for notices the owner should see beside a reply (H674).

Some things happen inside a turn that change what the reply could be built from —
the conversation summary was still being written, say — and are the owner's to
know, but are not the reply. The turn records them here and whoever started it
(``/chat``, the stream) hands them back beside the reply, where the HUD shows them.

Same shape as :mod:`turn_approvals`, for the same reason: the ContextVar holds a
**mutable list**, so a turn that runs part of its work under a copied context
(``asyncio.create_task(..., context=...)``) still reaches the caller's list.
One notice per code per turn: a multi-agent turn that builds its history twice
still says it once.
"""

from __future__ import annotations

import errno
import sqlite3
from contextlib import contextmanager
from contextvars import ContextVar

#: ``None`` — nobody is collecting — is distinct from ``[]``, a turn that had
#: nothing to say.
_turn_notices: ContextVar[list[dict] | None] = ContextVar("jarvis_turn_notices", default=None)
_saved_reply: ContextVar[dict[str, str] | None] = ContextVar("saved_reply", default=None)


@contextmanager
def watch_saved_reply(session_id: str):
    """Only a successful snapshot can confirm a background reply for this chat."""
    saved = {session_id: ""}
    token = _saved_reply.set(saved)
    try:
        yield saved
    finally:
        _saved_reply.reset(token)


def record_saved_reply(session_id: str, content: str) -> None:
    saved = _saved_reply.get()
    if saved is not None and session_id in saved:
        saved[session_id] = content


def open_turn_notices() -> tuple[list[dict], object]:
    """Start a fresh collector; the caller keeps the list and resets its own bind."""
    sink: list[dict] = []
    return sink, _turn_notices.set(sink)


def reset_turn_notices(token) -> None:
    if token is not None:
        _turn_notices.reset(token)


def record_turn_notice(code: str, text: str) -> bool:
    """Note one notice for the turn in flight; a no-op outside one, and once per code.
    Whether it was taken: ``False`` outside a turn, so a producer with something to say
    later (H403: a background review's summary) keeps it for a reply that can show it."""
    sink = _turn_notices.get()
    if sink is None:
        return False
    if not any(item.get("code") == code for item in sink):
        sink.append({"code": str(code), "text": str(text)})
    return True


def has_turn_notice(code: str) -> bool:
    return any(item.get("code") == code for item in _turn_notices.get() or ())


def drop_turn_notice(code: str) -> None:
    """Take back a notice that this turn made untrue (H394: a limit the turn waited out)."""
    sink = _turn_notices.get()
    if sink is not None:
        sink[:] = [item for item in sink if item.get("code") != code]


def is_disk_full(exc: BaseException | None) -> bool:
    """Whether *exc*, or what caused it, is a full disk or a used-up quota. By type and code,
    never by its words: a message can quote anything."""
    seen = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        if isinstance(exc, OSError) and (
            exc.errno in (errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC))
            or getattr(exc, "winerror", None) in (39, 112)
        ):
            return True
        if isinstance(exc, sqlite3.Error) and getattr(exc, "sqlite_errorcode", 0) == sqlite3.SQLITE_FULL:
            return True
        exc = exc.__cause__ or (None if exc.__suppress_context__ else exc.__context__)
    return False


def record_history_save_failure(exc: BaseException | None) -> bool:
    """Keep storage advice ahead of the display limit. Never send exception details."""
    sink = _turn_notices.get()
    if sink is None:
        return False
    full = is_disk_full(exc)
    if any(n["code"] == "history_disk_full" for n in sink):
        return True
    code = "history_disk_full" if full else "history_save_unconfirmed"
    reason = "The hub ran out of storage space." if full else "A chat history save could not be confirmed."
    text = reason + " Copy this exchange before leaving. Check saved history and any actions before retrying."
    sink[:] = [{"code": code, "text": text}, *(n for n in sink if n["code"] != "history_save_unconfirmed")]
    return True


def record_history_save_pending() -> bool:
    """H426: the turn ended before the disk took it. The save goes on; a save that has already
    failed is the stronger line."""
    sink = _turn_notices.get()
    if sink is None or any(n["code"] in ("history_disk_full", "history_save_unconfirmed") for n in sink):
        return False
    return record_turn_notice(
        "history_save_pending", "The disk is slow: this exchange is shown before it is saved. Nerva is still saving it.")


class FootedReply(str):
    """A channel reply with the turn's system lines under it (H674 ``ℹ`` notices, H430
    ``🧠`` recall lines), kept apart from the reply they sit under.

    The ``str`` is the whole message a person reads: the reply, a blank line, one line
    per notice. :attr:`spoken` is the reply alone. The footer is status for reading,
    never part of the answer, so whatever turns a reply into speech (a Telegram chat in
    voice mode) takes :func:`spoken_text` and the voice note says only what was answered.
    """

    spoken: str

    def __new__(cls, reply: str, lines):
        if type(reply) is not str or not reply.strip():
            raise ValueError("A footer sits under a reply")
        footer = [str(line) for line in lines if str(line).strip()]
        if not footer:
            raise ValueError("A footed reply has at least one footer line")
        instance = super().__new__(cls, reply.rstrip() + "\n\n" + "\n".join(footer))
        instance.spoken = reply
        return instance


def spoken_text(message: object) -> str:
    """What a voice note of *message* may say: a :class:`FootedReply`'s reply alone, any
    other message whole."""
    if isinstance(message, FootedReply):
        return message.spoken
    return str(message or "")


__all__ = ["FootedReply", "drop_turn_notice", "has_turn_notice", "is_disk_full", "open_turn_notices",
           "record_history_save_failure", "record_history_save_pending", "record_turn_notice",
           "reset_turn_notices", "spoken_text", "watch_saved_reply", "record_saved_reply"]
