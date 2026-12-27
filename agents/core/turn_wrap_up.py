"""How an answer ends when its rounds or its time run out (H416).

1. At four fifths of either, the model is told once what is left and asked to finish; its tools
   stay with it.
2. When the rounds are used up, or the time that is left is what the tools had to leave, it is
   told once that this is its last word, and asked one more time without tools.
3. If that gives no words, or the time ends first, :meth:`WrapUp.account` says which tools ran and
   how each ended. That text is made here from names and reason codes: what a tool returned may
   come from outside, and the reply is read again as Nerva's own words in the next message.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

from .iteration_budget import WRAP_UP_AT, TurnBudget
from .tool_loop_guardrails import classify_failure
from .tool_loop_result import ToolLoopExitReason

ITERATION_LIMIT, DEADLINE = ToolLoopExitReason.ITERATION_LIMIT, ToolLoopExitReason.DEADLINE

LAST_WORD = ("[Nerva: this answer has reached its limit, so there are no more tools. Write the answer now from what "
             "is above, and say what is missing or was not done.]")

_CODE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:\-]{0,63}\Z")
_MAX_TOOLS_NAMED = 12


def _seconds(value: float) -> str:
    whole = max(1, round(value))
    return "1 second" if whole == 1 else f"{whole} seconds"


def _rounds(count: int) -> str:
    return "1 more round" if count == 1 else f"{count} more rounds"


class WrapUp:
    """What one run of the tool loop did, and how far its end has come."""

    def __init__(self, budget: TurnBudget) -> None:
        self.budget = budget
        self.asked = False                                  #: step 1 was taken
        self.closing: ToolLoopExitReason | None = None      #: step 2 was taken, and why
        self.said = ""                                      #: the model's last word
        self.held: str | None = None                        #: a finished answer that waits for a check
        self._calls: dict[int, tuple[str, str]] = {}        # in the order they began
        self._next = 0

    # ── what the tools did ───────────────────────────────────────
    def began(self, tool: str) -> int:
        self._next += 1
        self._calls[self._next] = (tool, "")
        return self._next

    def ended(self, call: int, result: Mapping[str, Any]) -> None:
        tool, _ = self._calls[call]
        inner = result.get("result")
        reason = result.get("reason") or (inner.get("reason") if isinstance(inner, Mapping) else None)
        if not classify_failure(result):
            outcome = "done"
        elif reason == "tool_timeout":
            outcome = ""                    # as unknown as one that the end of the answer cut off
        else:
            outcome = reason if isinstance(reason, str) and _CODE.match(reason) else "failed"
        self._calls[call] = (tool, outcome)

    @property
    def acted(self) -> bool:
        return bool(self._calls)

    # ── the steps ────────────────────────────────────────────────
    def nudge(self) -> str | None:
        """Step 1, once: the note for the model, or None while there is enough left."""
        if self.asked or not self.acted or self.budget.fraction_spent() < WRAP_UP_AT:
            return None
        self.asked = True
        rounds = self.budget.steps.remaining if self.budget.steps is not None else 0
        return (f"[Nerva: this answer is near its limit: {_seconds(self.budget.remaining())} and {_rounds(rounds)} with "
                "tools are left. Finish now with what you have. Call a tool only if the answer cannot be given without it, "
                "and say what is missing.]")

    def time_is_up(self) -> bool:
        """Whether only the time that the tools had to leave is left. The model was asked to
        finish before that and called a tool instead."""
        return self.asked and self.budget.remaining() <= self.budget.reserve_seconds()

    def close(self, reason: ToolLoopExitReason) -> str:
        """Step 2: the note for the model's last word."""
        self.closing = reason
        return LAST_WORD

    # ── what the person reads ────────────────────────────────────
    def _limit(self, reason: ToolLoopExitReason) -> str:
        if reason is ITERATION_LIMIT and self.budget.steps is not None:
            return f"model turns ({self.budget.steps.max_total})"
        return f"time ({_seconds(self.budget.limit_seconds)})"

    def closed_note(self, reason: ToolLoopExitReason) -> str:
        return (f"(Nerva stopped here: this answer used up its {self._limit(reason)}. It may be incomplete; "
                "ask it to go on.)")

    def account(self) -> str:
        """Which tools ran and how each ended, or "" when none did."""
        if not self._calls:
            return ""
        by_tool: dict[str, dict[str, int]] = {}
        for tool, outcome in self._calls.values():
            name = tool if _CODE.match(tool) else "a tool"
            counts = by_tool.setdefault(name, {})
            counts[outcome] = counts.get(outcome, 0) + 1
        lines = [f"- {name}: {self._outcomes(counts)}" for name, counts in list(by_tool.items())[:_MAX_TOOLS_NAMED]]
        if len(by_tool) > _MAX_TOOLS_NAMED:
            lines.append(f"- and {len(by_tool) - _MAX_TOOLS_NAMED} more tools")
        return "No answer was written. This is what ran until then:\n" + "\n".join(lines)

    @staticmethod
    def _outcomes(counts: Mapping[str, int]) -> str:
        said: Iterable[str] = (
            f"{count} done" if outcome == "done"
            else f"{count} cut off, so check what it did before you ask again" if not outcome
            else f"{count} not done ({outcome.replace('_', ' ')})"
            for outcome, count in counts.items())
        return "; ".join(said)


__all__ = ["LAST_WORD", "WrapUp"]
