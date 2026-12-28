"""H419: the one budget that the advisors and the writer of a committee answer share.

A preset names up to three limits for one answer: seconds that its models work, tokens that they
write, and dollars that their cloud requests may cost. 0 is no such limit. The advisors together
get at most :data:`ADVISORS_SHARE` of each, so they cannot leave the writer with nothing; what they
do not use is the writer's.

Each limit holds before a request is sent. A model is told how much it may write, which is no more
than the money for it buys, and is stopped at its time. A cloud request goes only when the most it can
cost (``cloud_ledger``) fits beside what was spent and what is set aside for requests whose cost is not
known yet, so a model without a known price does not go. A count that no provider gave is taken at the
most it can be. Only a provider that writes more than it was allowed can pass a limit, and then the next
request does not go: a ChatGPT plan takes no such number, so only time stops it.

It is a limit of its own beside the daily one, the one of a sub-agent and the time of the answer:
each can refuse what another lets through.
"""
from __future__ import annotations

import math
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

ADVISORS_SHARE = 0.6
#: What a preset gets when it is saved without a budget.
DEFAULT_SECONDS, DEFAULT_OUTPUT_TOKENS = 600.0, 65_536
MIN_SECONDS, MAX_SECONDS = 5.0, 3600.0
MAX_OUTPUT_TOKENS, MAX_COST_USD = 1_000_000, 1000.0
#: Fewer tokens than this are not worth a request.
MIN_TOKENS = 32


class BudgetSpent(RuntimeError):
    """Nothing is left for another request. ``str()`` completes "... was not asked again: "."""


def problem(seconds: Any, output_tokens: Any, cost_usd: Any, advisors: int) -> str | None:
    """What is wrong with the three limits of a preset with *advisors* proposers, or None."""
    if (type(seconds) not in (int, float) or not math.isfinite(seconds)
            or not (seconds == 0 or MIN_SECONDS <= seconds <= MAX_SECONDS)):
        return f"max_seconds must be 0 (no limit) or between {MIN_SECONDS:g} and {MAX_SECONDS:g}"
    least = math.ceil(advisors * MIN_TOKENS / ADVISORS_SHARE)
    if type(output_tokens) is not int or not (output_tokens == 0 or least <= output_tokens <= MAX_OUTPUT_TOKENS):
        return (f"max_output_tokens must be 0 (no limit) or between {least} and {MAX_OUTPUT_TOKENS} "
                f"with {advisors} proposers")
    if (type(cost_usd) not in (int, float) or not math.isfinite(cost_usd)
            or not (cost_usd == 0 or 0.0001 <= cost_usd <= MAX_COST_USD)):
        return f"max_cost_usd must be 0 (no limit) or between 0.0001 and {MAX_COST_USD:g}"
    return None


def money(amount: float) -> str:
    return "$0" if not amount else f"${amount:.4f}".rstrip("0") if amount >= 0.0001 else "under $0.0001"


def limit_words(seconds: float, output_tokens: int, cost_usd: float) -> str:
    """The limits as one phrase, for a list of presets."""
    parts = [f"{seconds:g} s"] if seconds else []
    parts += [f"{output_tokens:,} output tokens"] if output_tokens else []
    parts += [money(cost_usd)] if cost_usd else []
    return f"one answer has {', '.join(parts)}" if parts else "one answer has no budget of its own"


class CommitteeBudget:
    """What one answer of a committee may use, and what it has used."""

    def __init__(self, seconds: float, output_tokens: int, cost_usd: float, *, advisors: int) -> None:
        self.max_seconds, self.max_output_tokens, self.max_cost_usd = seconds, output_tokens, cost_usd
        self._advisors = max(1, advisors)
        self.seconds = 0.0
        self.output_tokens = 0
        self.at_most = self.at_least = False      # a count nobody gave: its most, or left out without one
        self._rows: list[Any] = []
        self._lock = threading.Lock()

    # ── what a request may have ──────────────────────────────────────────────

    def advisor_seconds(self, own: float) -> float:
        return min(own, self.max_seconds * ADVISORS_SHARE) if self.max_seconds else own

    def advisor_tokens(self, asked: int) -> int:
        """*asked* of 0 or less is "as much as the model will", as in the adapters."""
        if not self.max_output_tokens:
            return asked
        share = int(self.max_output_tokens * ADVISORS_SHARE) // self._advisors
        return min(asked, share) if asked and asked > 0 else share

    def writer_seconds(self, own: float, running: float = 0.0) -> float:
        """*running*: seconds of the round in progress, which :attr:`seconds` does not have yet."""
        if not self.max_seconds:
            return own
        left = self.max_seconds - self.seconds - running
        if left <= 0:
            raise BudgetSpent(f"the {self.max_seconds:g} s that the preset has for one answer are used up")
        return min(own, left)

    def writer_tokens(self, asked: int) -> int:
        if not self.max_output_tokens:
            return asked
        left = self.max_output_tokens - self.output_tokens
        if left < MIN_TOKENS:
            raise BudgetSpent(f"the {self.max_output_tokens:,} output tokens that the preset has for one answer are used up")
        return min(asked, left) if asked and asked > 0 else left

    def affordable(self, tokens: int, price: dict, sent: int, *, advisor: bool, payers: int) -> int:
        """*tokens*, or how many of them the money left for this request buys. *price* is per million
        tokens, *sent* the bytes of the prompt and *payers* how many advisors are paid. When not even
        the prompt fits, *tokens* stay as they are and :meth:`hold` refuses the request."""
        from .cloud_ledger import DENSE_BYTES

        with self._lock:
            held = sum(row.counted_usd for row in self._rows)
        room = self.max_cost_usd * ADVISORS_SHARE / max(1, payers) if advisor else max(0.0, self.max_cost_usd - held)
        # As the ledger counts a prompt, and a little for what the adapter puts around it.
        prompt = (sent * 1.05 + 2000) / DENSE_BYTES * max(price["input"], price.get("cache_write") or 0.0)
        if not price["output"]:
            return tokens
        buys = int((room * 1_000_000 - prompt) / price["output"])
        return min(tokens, buys) if buys >= MIN_TOKENS else tokens

    # ── what it used ─────────────────────────────────────────────────────────

    def wrote(self, part: Any, allowed: int, *, finished: bool, cut: bool) -> int:
        """Count what one model wrote. *part* is its own collector (``part_usage_scope``); *finished*:
        it answered; *cut*: it was stopped while it was still writing. Returns the tokens that the provider reported."""
        known, seen = part.known_totals(), part.snapshot()
        # Only the tokens decide: a model without a known price reported them as well as any other.
        whole = bool(seen["api_calls"]) and seen["output_tokens"] is not None
        # A request that the provider answered with an error wrote nothing, also when it was then sent again:
        # one that nobody counted and one that was counted come to what one request may write.
        missing = 0 if whole or not (finished or cut) else max(0, allowed - known["output_tokens"])
        with self._lock:
            self.output_tokens += known["output_tokens"] + missing
            self.at_most = self.at_most or bool(missing)
            self.at_least = self.at_least or not (missing or whole) and (finished or cut)
        return known["output_tokens"]

    def cost_usd(self) -> float:
        """Spent, and set aside at its most for a request whose cost is not known."""
        with self._lock:
            return sum(row.counted_usd for row in self._rows)

    def hold(self, row: Any, *, free: bool, model: str, advisor: bool) -> str | None:
        """Set aside what a request can cost, or say why it may not go."""
        if free:
            return None
        cap, bound = self.max_cost_usd, getattr(row, "bound_usd", None)
        if not cap:
            if row is not None:
                with self._lock:
                    self._rows.append(row)
            return None
        if bound is None:
            return (f"{model} has no known price, so the {money(cap)} that the preset has for one answer cannot be "
                    "kept with it")
        room = cap * ADVISORS_SHARE if advisor else cap
        with self._lock:
            left = max(0.0, room - sum(held.counted_usd for held in self._rows))
            if bound > left:
                return (f"its request could cost up to {money(bound)}, and {money(left)} is left of the {money(room)} that "
                        + (f"the advisors may use of the preset's {money(cap)}" if advisor else "the preset has for one answer"))
            self._rows.append(row)
        return None

    def used(self) -> dict[str, Any]:
        return {"max_seconds": self.max_seconds, "max_output_tokens": self.max_output_tokens,
                "max_cost_usd": self.max_cost_usd, "seconds": round(self.seconds, 2),
                "output_tokens": self.output_tokens,
                "output_basis": ("about" if self.at_least else "up to") if self.at_most else "at least" if self.at_least else "",
                "cost_usd": round(self.cost_usd(), 8)}


def used_words(used: dict[str, Any]) -> str:
    """``budget: 12.3 s of 600 s, 36 of 32,768 output tokens``."""
    def part(amount: str, limit: str) -> str:
        return f"{amount} of {limit}" if limit else amount

    basis = f"{used['output_basis']} " if used["output_basis"] else ""
    parts = [part(f"{used['seconds']:.1f} s", f"{used['max_seconds']:g} s" if used["max_seconds"] else ""),
             part(f"{basis}{used['output_tokens']:,}", f"{used['max_output_tokens']:,}" if used["max_output_tokens"] else "")
             + " output tokens"]
    if used["max_cost_usd"]:
        parts.append(part(f"up to {money(used['cost_usd'])}" if used["cost_usd"] else "$0", money(used["max_cost_usd"])))
    limited = used["max_seconds"] or used["max_output_tokens"] or used["max_cost_usd"]
    return ("budget: " if limited else "no budget of its own, used ") + ", ".join(parts)


# ── the request about to leave ───────────────────────────────────────────────


class _Asking:
    """One member's requests: what refused one of them, if anything did."""

    def __init__(self, budget: CommitteeBudget, advisor: bool) -> None:
        self.budget, self.advisor, self.refused = budget, advisor, ""


_ASKING: ContextVar[_Asking | None] = ContextVar("nerva_committee_asking", default=None)


@contextmanager
def asking(budget: CommitteeBudget, *, advisor: bool) -> Iterator[_Asking]:
    """The requests of the block are one member's, and spend *budget*."""
    member = _Asking(budget, advisor)
    token = _ASKING.set(member)
    try:
        yield member
    finally:
        _ASKING.reset(token)


def admit(request: Any, backend: str) -> str | None:
    """Before a model request leaves: why it does not fit in the committee's budget, or None.
    Costs nothing outside a committee."""
    member = _ASKING.get()
    if member is None:
        return None
    from . import cloud_ledger

    if not cloud_ledger.is_billable(request):
        return None
    row = cloud_ledger.row_of(request)
    free = row is None and (cloud_ledger.guest_pays() or cloud_ledger.costs_nothing(request, backend))
    why = member.budget.hold(row, free=free, model=getattr(row, "model", None) or "this model", advisor=member.advisor)
    if why is not None:
        member.refused = why
    return why


__all__ = ["ADVISORS_SHARE", "BudgetSpent", "CommitteeBudget", "DEFAULT_OUTPUT_TOKENS", "DEFAULT_SECONDS", "MIN_TOKENS",
           "admit", "asking", "limit_words", "money", "problem", "used_words"]
