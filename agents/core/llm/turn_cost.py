"""H286: the most that one answer may spend on cloud models (``llm.turn_cost_cap_usd``).

A turn is what one collector of ``turn_usage`` covers: the message, every agent that answers it, its
tools, and the sub-agents it waits for. ``cloud_ledger`` asks here for each request before it is sent.
As there, a request counts with the most it can cost until the provider's own count is in, and keeps
that when no count ever comes. This is a second limit beside the daily one: it can refuse a request
that the day has room for, and never let one through that the day refuses.
"""
from __future__ import annotations

import threading
import weakref

UNREADABLE = "Cannot verify the cloud limit for one answer. Check Settings before retrying."


class _Turn:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.amounts: dict[str, float] = {}


_turns: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()
#: A request whose cost nobody ever tells leaves with its turn.
_of_request: weakref.WeakValueDictionary = weakref.WeakValueDictionary()
_guard = threading.Lock()


def _current(*, make: bool) -> _Turn | None:
    from agents.core.turn_usage import current_turn_usage

    collector = current_turn_usage()
    if collector is None or collector._closed:
        return None
    with _guard:
        turn = _turns.get(collector)
        if turn is None and make:
            turn = _turns[collector] = _Turn()
    return turn


def spent_usd() -> float:
    """What the turn of this code has spent, the requests whose cost is not known yet at their most."""
    turn = _current(make=False)
    if turn is None:
        return 0.0
    with turn.lock:
        return sum(turn.amounts.values())


def hold(request_id: str, bound: float | None, cap: float | None, model: str) -> str:
    """Set *bound* aside for a request of this turn, or say why the request may not go.
    *cap* 0 is no limit, and None one that cannot be read."""
    if cap is None:
        return UNREADABLE
    turn = _current(make=True)
    if turn is None:
        return ""
    if cap and bound is None:
        return (f"{model} has no known price, so the cloud limit for one answer cannot be kept with it. Choose a model "
                "with a known price, or turn that limit off in Settings.")
    from .cloud_ledger import dollars

    with turn.lock:
        spent = sum(turn.amounts.values())
        if cap and spent + (bound or 0.0) > cap:
            return (f"This request could cost up to {dollars(bound or 0.0)}, and {dollars(max(0.0, cap - spent))} of the "
                    f"{dollars(cap)} that one answer may spend is left. Raise that limit in Settings, or use a local model.")
        turn.amounts[request_id] = bound or 0.0
    with _guard:
        _of_request[request_id] = turn
    return ""


def settle(request_id: str, cost: float | None) -> None:
    """What the request came to; None when nobody can say, and then its whole amount stays."""
    with _guard:
        turn = _of_request.get(request_id)
    if turn is not None and cost is not None:
        with turn.lock:
            turn.amounts[request_id] = cost


__all__ = ["UNREADABLE", "hold", "settle", "spent_usd"]
