"""H395 — Mid-turn user steering for the caller's or owner's own running turn.

Sub-agents already carry a per-spawn ``SteerChannel``; this module brings the same
runtime-owned steering inbox to live interactive conversation turns (``POST /chat``,
``POST /chat/stream``, Telegram/channel turns, and ``nerva chat -i``):

* **Credential isolation on HTTP** — ``POST /chat/steer`` derives ``actor`` from the
  authenticated HTTP request credentials (``http_actor``), never from a payload field,
  and steers only a live turn started by that exact credential matching ``session_id``
  or ``turn_id`` (``X-Nerva-Turn-Id``). Another credential's turn is reported as
  ``no_active_turn`` (404), never revealed or modified. The owner reaches every turn of
  their own, whichever window, terminal or chat started it (H236).
* **Redirect** (H236) — the same message, read at once: the model request in flight ends
  (:func:`agents.core.steering.redirect`) and the same turn goes on with it. What its tools
  did stays, and a tool that runs is left to finish.
* **Owner isolation on ``/steer``** — the ``/steer <instruction>`` slash command is
  ``ADMIN``-tier and steers only an active ``owner=True`` turn in the target session.
* **Governance invariant** — every message pushed here constructs a ``SteerMessage``
  with ``origin="user"``, which seals ``can_approve=False``. Mid-turn steering can
  adjust course or focus between tool-loop rounds, and NEVER approves a queued
  ``ActionKernel`` task, clears ``recall_taint``, or widens ``action_origin``.
"""

from __future__ import annotations

import itertools
import secrets
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

from .steering import redirect, steering_available, steering_scope
from .subagents import SteerChannel, SteerMessage
from .turn_interrupts import turn_id_from

MAX_STEER_CHARS = 4_000
MAX_STEER_PENDING = 32
_seq = itertools.count(1)
_lock = threading.Lock()


@dataclass(eq=False)
class LiveSteerTurn:
    actor: str | None
    session_id: str
    turn_id: str | None
    owner: bool
    channel: SteerChannel
    active: bool = True
    queue: str = field(default_factory=lambda: secrets.token_urlsafe(18))
    issued: int = 0

    def receipt(self) -> dict[str, str | int] | None:
        if not self.issued:
            return None
        return {"queue": self.queue, "consumed": len(self.channel.delivered)}


_live: set[LiveSteerTurn] = set()
_current: ContextVar[LiveSteerTurn | None] = ContextVar("nerva_live_steer_turn", default=None)


def _clean_message(raw: object) -> str | None:
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    if not cleaned or len(cleaned) > MAX_STEER_CHARS:
        return None
    return cleaned


@contextmanager
def track_turn_steer(
    *,
    session_id: str | None,
    actor: str | None = None,
    turn_id: str | None = None,
    owner: bool = False,
) -> Iterator[LiveSteerTurn | None]:
    """Bind a per-turn ``SteerChannel`` for an interactive conversation turn.

    Nested calls inside the same turn (e.g. ``web.py`` wrapping ``Orchestrator``)
    reuse the outer ``LiveSteerTurn`` and update its ``session_id`` once resolved.
    Sub-agent runs that already bound their own ``steering_scope`` are left untouched.
    """
    existing = _current.get()
    if existing is not None and existing.active:
        if session_id:
            with _lock:
                existing.session_id = str(session_id)
        yield existing
        return
    if steering_available(""):
        yield None
        return
    if not actor and not owner:
        yield None
        return
    chan = SteerChannel(f"turn_{next(_seq)}")
    entry = LiveSteerTurn(
        actor=actor or None,
        session_id=str(session_id or ""),
        turn_id=turn_id_from(turn_id),
        owner=bool(owner),
        channel=chan,
    )
    with _lock:
        _live.add(entry)
    token = _current.set(entry)
    try:
        with steering_scope(chan):
            yield entry
    finally:
        _current.reset(token)
        with _lock:
            entry.active = False
            _live.discard(entry)


def update_session_id(session_id: str | None) -> None:
    """Update the resolved session id on the current task's ``LiveSteerTurn``, if any."""
    entry = _current.get()
    if entry is not None and entry.active and session_id:
        with _lock:
            entry.session_id = str(session_id)


def _deliver(entry: LiveSteerTurn, message: str, *, now: bool = False) -> tuple[str, int, dict[str, str | int] | None]:
    pending_now = len(entry.channel._pending)
    if pending_now >= MAX_STEER_PENDING:
        return "queue_full", pending_now, None
    entry.channel.push(SteerMessage(entry.channel.spawn_id, message, origin="user"))
    entry.issued += 1
    cut = {"redirected": redirect(entry.channel)} if now else {}
    return "queued", len(entry.channel._pending), {"queue": entry.queue, "position": entry.issued, **cut}


def steer_http(
    actor: str | None,
    message: str,
    *,
    session_id: str | None = None,
    turn_id: str | None = None,
) -> tuple[str, int]:
    """Deliver mid-turn user guidance to *actor*'s own matching HTTP turn."""
    status, pending, _ = steer_http_receipt(
        actor, message, session_id=session_id, turn_id=turn_id)
    return status, pending


def steer_http_receipt(
    actor: str | None,
    message: str,
    *,
    session_id: str | None = None,
    turn_id: str | None = None,
    owner: bool = False,
    now: bool = False,
) -> tuple[str, int, dict[str, str | int] | None]:
    """Atomically deliver guidance and return its anonymous FIFO position. *owner*: the caller is
    the owner, who reaches their turns of any credential. *now*: a redirect, and the receipt says
    whether a model request was ended for it (``redirected``)."""
    cleaned = _clean_message(message)
    if cleaned is None:
        return "invalid", 0, None
    valid_turn = turn_id_from(turn_id) if turn_id is not None else None
    if turn_id is not None and valid_turn is None:
        return "invalid", 0, None
    if not actor or (session_id is None and valid_turn is None):
        return "no_active_turn", 0, None
    with _lock:
        candidates = [
            entry for entry in _live
            if entry.active
            and (entry.actor == actor or (owner and entry.owner))
            and (session_id is None or entry.session_id == session_id)
            and (valid_turn is None or entry.turn_id == valid_turn)
        ]
        if len(candidates) != 1:
            return "no_active_turn", 0, None
        return _deliver(candidates[0], cleaned, now=now)


def steer_owner_session(session_id: str | None, message: str) -> tuple[str, int]:
    """Deliver mid-turn owner guidance to the owner's active turn in *session_id*."""
    status, pending, _ = _owner_session(session_id, message, now=False)
    return status, pending


def redirect_owner_session(session_id: str | None, message: str) -> tuple[str, bool]:
    """H236: ``(status, whether a model request was ended for it)``."""
    status, _pending, receipt = _owner_session(session_id, message, now=True)
    return status, bool((receipt or {}).get("redirected"))


def _owner_session(session_id: str | None, message: str, *, now: bool) -> tuple[str, int, dict[str, str | int] | None]:
    cleaned = _clean_message(message)
    if cleaned is None:
        return "invalid", 0, None
    sid = str(session_id or "").strip()
    if not sid:
        return "no_active_turn", 0, None
    with _lock:
        candidates = [
            entry for entry in _live
            if entry.active and entry.owner and entry.session_id == sid
        ]
        if len(candidates) != 1:
            return "no_active_turn", 0, None
        return _deliver(candidates[0], cleaned, now=now)


def active_steer_turns() -> int:
    """Count of currently tracked steerable turns (diagnostics/tests)."""
    with _lock:
        return sum(1 for entry in _live if entry.active)
