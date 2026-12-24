"""send_result.py — the one answer every channel send gives (H090).

Whatever sent it (an adapter, ``ChannelManager``, a reply written in place), a send answers a
:class:`SendResult`: how it ended, and why in one closed vocabulary. It is true exactly when the
platform confirmed the whole message, so ``if await channel.send(...)`` reads as it always did.

``status``

* ``sent``     the platform confirmed every part (or there was nothing to say: the agent's silence);
* ``partial``  some parts arrived and the rest did not;
* ``unknown``  it may have arrived: nobody confirmed it. Never sent again by itself;
* ``failed``   it did not arrive.

``kind`` is one of :data:`KINDS`. ``reason`` is the delivery ledger's own, finer word for the same
thing ("chat_not_found" and "thread_not_found" are both ``not_found``), for a log or a receipt.
Neither ever holds text of the message or of the platform's answer.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

SENT = "sent"
PARTIAL = "partial"
UNKNOWN = "unknown"
FAILED = "failed"
STATUSES = (SENT, PARTIAL, UNKNOWN, FAILED)

#: Why a message is not (known to be) in the chat.
KINDS = (
    "too_long",        # the platform takes no message or file of this size
    "bad_format",      # it could not read the message as written
    "forbidden",       # it does not let Nerva write to this chat
    "not_found",       # the chat, topic or window does not exist
    "rate_limited",    # it asked to wait (``retry_after`` when it said how long)
    "unauthorized",    # it did not accept Nerva's own key
    "not_connected",   # it could not be reached: the message never left
    "unconfirmed",     # it was reached, and did not say that it took the message
    "refused",         # Nerva itself held the message back: it was never handed over
    "unknown",         # none of the above
)

#: The delivery ledger's words, as kinds. A word that is not here is ``unknown``.
_KIND_OF = {
    "http_413": "too_long", "http_400": "bad_format",
    "chat_not_found": "not_found", "thread_not_found": "not_found", "dead_target": "not_found",
    "no_client": "not_found",
    # The Bot API answers 404 to a token it does not know.
    "not_found": "unauthorized",
    "no_answer": "unconfirmed", "missing_ack": "unconfirmed", "server_error": "unconfirmed",
    **{kind: kind for kind in KINDS if kind != "not_found"},
}


@dataclass(frozen=True)
class SendResult:
    """How one send ended (see the module's text)."""

    status: str
    kind: str | None = None
    reason: str | None = None
    #: Seconds the platform asked to wait, when it said so.
    retry_after: float | None = None
    #: The platform's ids of the messages it confirmed, where the platform has such ids.
    message_ids: tuple[int, ...] = ()
    #: How often the message (or a part of it) was sent again before this answer.
    resends: int = 0

    def __post_init__(self) -> None:
        if self.status not in STATUSES:
            raise ValueError(f"unknown send status: {self.status!r}")
        if self.status == SENT:
            if self.kind is not None:
                raise ValueError("a message that was sent has no failure kind")
        elif self.kind not in KINDS:
            raise ValueError(f"unknown send failure kind: {self.kind!r}")

    def __bool__(self) -> bool:
        return self.status == SENT

    @classmethod
    def sent(cls, reason: str | None = None) -> SendResult:
        return cls(SENT, reason=reason)

    @classmethod
    def failed(cls, kind: str, reason: str | None = None, *, retry_after: float | None = None) -> SendResult:
        return cls(FAILED, kind, reason or kind, retry_after)

    @classmethod
    def refused(cls, reason: str) -> SendResult:
        """Nerva did not hand the message to a transport."""
        return cls(FAILED, "refused", reason)

    @classmethod
    def unconfirmed(cls, reason: str = "missing_ack") -> SendResult:
        return cls(UNKNOWN, "unconfirmed", reason)


def absorb(value: Any, outcome: Any) -> bool:
    """Add what an adapter answered (*value*: a :class:`SendResult`, or a plain yes or no) to the
    ledger's *outcome* of the same send. Whether the message was sent."""
    if not isinstance(value, SendResult):
        return bool(value)
    outcome.message_ids.extend(i for i in value.message_ids if i not in outcome.message_ids)
    if value or outcome.kind is not None:
        return bool(value)
    outcome.kind, outcome.family = value.reason or value.kind, value.kind
    outcome.retry_after = value.retry_after
    outcome.partial = outcome.partial or value.status == PARTIAL
    outcome.ambiguous = outcome.ambiguous or value.status == UNKNOWN
    return False


def result_of(value: Any, outcome: Any) -> SendResult:
    """The typed answer for *value* (as in :func:`absorb`) given what the adapter noted in *outcome*."""
    ok = absorb(value, outcome)
    ids, resends = tuple(outcome.message_ids), outcome.resends
    if ok:
        return SendResult(SENT, reason=getattr(value, "reason", None), message_ids=ids, resends=resends)
    status = (PARTIAL if outcome.partial else
              # "error": an exception nobody could place, so no proof that nothing arrived.
              UNKNOWN if outcome.ambiguous or outcome.kind == "error" else FAILED)
    return SendResult(status, kind_of(outcome), outcome.kind, outcome.retry_after, ids, resends)


def kind_of(outcome: Any) -> str:
    """The closed kind of a failed *outcome*."""
    if outcome.family in KINDS:
        return outcome.family
    return _KIND_OF.get(str(outcome.kind), "unconfirmed" if outcome.ambiguous else "unknown")


def confirmed(value: Any) -> bool:
    """Whether *value* is a transport's own yes: True or a sent :class:`SendResult`, and nothing
    else that merely counts as true."""
    return value is True or (type(value) is SendResult and bool(value))


def explain(name: str, value: Any) -> str:
    """Why a message is not known to be on *name*, as a sentence for the owner."""
    if not isinstance(value, SendResult):
        return f"{name} refused the message"
    if value.status == PARTIAL:
        return f"{name} took only a part of the message"
    if value.status == UNKNOWN:
        return f"{name} did not confirm the message: it may have arrived"
    if value.kind == "refused":
        why = {"already_tried": "an earlier try of the same delivery may have arrived, or it has failed three times",
               "not_recorded": "the delivery could not be recorded first"}.get(str(value.reason))
        return f"Nerva did not hand the message to {name}" + (f": {why}" if why else "")
    if value.kind == "not_connected":
        return f"{name} could not be reached"
    if value.kind == "rate_limited" and value.retry_after:
        return f"{name} refused the message: it asked to wait {math.ceil(value.retry_after)} seconds"
    why = {"rate_limited": "it asked to wait", "forbidden": "it does not let Nerva write to this chat",
           "not_found": "nobody was found at this address", "unauthorized": "it did not accept Nerva's key",
           "too_long": "it is too long", "bad_format": "it could not read it"}.get(value.kind)
    return f"{name} refused the message" + (f": {why}" if why else "")


__all__ = ["FAILED", "KINDS", "PARTIAL", "SENT", "STATUSES", "UNKNOWN", "SendResult", "absorb",
           "confirmed", "explain", "kind_of", "result_of"]
