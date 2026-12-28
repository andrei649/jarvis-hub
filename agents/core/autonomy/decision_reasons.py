"""Normalize optional human decision text; it is metadata, never authority.

Also names the person and the surface an approval was answered from (:class:`Responder`):
the route, command or button that established the owner opens :func:`responder_scope`, and
both approval stores write that identity into the durable answer. It is attribution only;
nothing here grants or checks authority.
"""
from __future__ import annotations

import json
import unicodedata
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from ..security.store_scrub import scrub_stored_text

MAX_REASON_CHARS = 280


def normalize_reason(reason: str | None) -> str | None:
    """Strict bounded input; control/format characters become spaces, empty is None."""
    if reason is None:
        return None
    if not isinstance(reason, str) or len(reason) > MAX_REASON_CHARS:
        raise ValueError("reason must be a string of at most 280 characters")
    cleaned = "".join(" " if unicodedata.category(ch) in {"Cc", "Cf"} else ch for ch in reason)
    # H495: the reason is kept in the task's row and shown with it.
    return scrub_stored_text(cleaned.strip())[:MAX_REASON_CHARS] or None


@dataclass(frozen=True)
class Responder:
    """Who answered (the verified principal, in the ``principal_key`` form the consent and
    chat-outcome records use) and on which surface (``web``, ``terminal``, ``editor``,
    ``telegram``, ``chat``)."""

    principal_key: str
    surface: str

    @classmethod
    def owner_web(cls, surface: str | None = None) -> Responder:
        """The owner behind an HTTP route, on the client that sent the request
        (:func:`note_client`), or *surface* when that names none."""
        surface = _CLIENT.get() or surface or "web"
        return cls(json.dumps(["web-owner"], separators=(",", ":")), surface)

    @classmethod
    def telegram(cls, sender: object, chat: object, surface: str = "telegram") -> Responder:
        return cls(json.dumps(["telegram", str(sender), str(chat)], separators=(",", ":")), surface)


#: H226: what a client may call itself (``X-Nerva-Client``). It says where an answer was given,
#: next to the credential that gave it, and grants nothing; anything else counts as a page.
CLIENTS = frozenset({"terminal", "editor"})
_CLIENT: ContextVar[str | None] = ContextVar("approval_client", default=None)


def note_client(name: object) -> None:
    """Remember which client sent the request in flight. The route guards call it."""
    _CLIENT.set(name if name in CLIENTS else None)


def current_client() -> str:
    return _CLIENT.get() or "web"


_RESPONDER: ContextVar[Responder | None] = ContextVar("approval_responder", default=None)


@contextmanager
def responder_scope(responder: Responder | None):
    token = _RESPONDER.set(responder)
    try:
        yield responder
    finally:
        _RESPONDER.reset(token)


@dataclass(frozen=True)
class AnswerRequest:
    """The client's own id for one answer to one card (H559); *fingerprint* names what it said."""

    task_id: int
    request_id: str
    fingerprint: str


_ANSWER_REQUEST: ContextVar[AnswerRequest | None] = ContextVar("approval_answer_request", default=None)


@contextmanager
def answer_request_scope(task_id: int, request_id: str | None, fingerprint: str):
    """The queue keeps *request_id* with the decision it makes on *task_id* in here, and
    makes no second one for it."""
    token = _ANSWER_REQUEST.set(AnswerRequest(task_id, request_id, fingerprint) if request_id else None)
    try:
        yield
    finally:
        _ANSWER_REQUEST.reset(token)


def answer_request_for(task_id: int) -> AnswerRequest | None:
    request = _ANSWER_REQUEST.get()
    return request if request is not None and request.task_id == task_id else None


def responder_fields() -> dict:
    """What the current responder adds to a durable decision record ({} when unknown)."""
    responder = _RESPONDER.get()
    if not isinstance(responder, Responder):
        return {}
    return {"principal_key": responder.principal_key[:512], "surface": responder.surface[:32]}
