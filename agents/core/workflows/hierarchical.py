"""
hierarchical.py — H10.11 Hierarchical Workflow Manager.

A `hierarchical` workflow mode where a **manager** agent coordinates a crew:
it runs each crew member toward the goal, validates the result, and
**redistributes** (retries — optionally to a fallback agent, with feedback) when
a step fails. Finally the manager synthesizes the crew's outputs into one answer.

Complements the flat-DAG WorkflowEngine; here control is centralized in the
manager rather than encoded as edges.
"""

from __future__ import annotations

import logging
import re

from ..llm import local_turn
from ..llm_control import written_by_a_person
from ..memory import local_hold
from ..turn_runtime import TURN_CAPACITY_REPLY, not_answered

logger = logging.getLogger("jarvis.workflows.hierarchical")

# WFL-062 — upper bound on the retry budget. Mirrors the repo's existing
# `_bounded_int(self.max_retries, "retry budget", minimum=0, maximum=10)`
# (execution_provider_contract.py). The router refuses an out-of-range value
# with a 400; this clamp is the belt behind it for direct library callers.
MAX_RETRIES_CAP = 10


#: H061 — the output of a member the hub had no place for: its agent was never asked.
_HUB_FULL = f"[error:{TURN_CAPACITY_REPLY}]"


def _render(template: str, ctx: dict) -> str:
    # Possessive `[^}]++` keeps the match linear (no O(n²) backtracking on input
    # with unmatched `{`) — same capture/behavior. CodeQL #302.
    return re.sub(r"\{([^}]++)\}", lambda m: str(ctx.get(m.group(1), "")), template)


def _ok(text: str) -> bool:
    return bool((text or "").strip()) and not (text or "").startswith("[error:")


class HierarchicalManager:
    def __init__(self, orchestrator, manager_agent: str = "jarvis", max_retries: int = 1) -> None:
        self._orch = orchestrator
        self.manager_agent = manager_agent
        self.max_retries = max(0, min(MAX_RETRIES_CAP, int(max_retries)))

    async def _run(self, agent: str, prompt: str, *, written: str = "") -> str:
        from ..agent_overrides import refusal_here

        if off := refusal_here(self._orch, agent, "workflow"):   # H260
            return f"[error:{off}]"
        try:
            with local_hold.run_step(), written_by_a_person(written):
                reply = await self._orch.handle_input(prompt, channel="workflow", agent_override=agent)
            return f"[error:{reply}]" if not_answered(reply) else reply
        except Exception:
            logger.exception("hierarchical workflow agent execution failed")
            return "[error:agent execution failed]"

    async def _run_member(self, member: dict, goal: str, ctx: dict) -> dict:
        agent = member.get("agent", self.manager_agent)
        fallback = member.get("fallback")
        prompt_tmpl = member.get("prompt", "{_goal}")
        used_agent, feedback, attempts, out = agent, "", 0, ""
        while attempts <= self.max_retries:
            attempts += 1
            prompt = _render(prompt_tmpl, {**ctx, "_goal": goal})
            if feedback:
                prompt = f"{prompt}\n\n[Manager feedback]: {feedback}"
            out = await self._run(used_agent, prompt, written=prompt_tmpl)
            if _ok(out) or out == _HUB_FULL:        # full: another try would only wait again
                break
            # redistribute: prefer a fallback agent, carry corrective feedback
            feedback = "Previous attempt failed validation; correct and retry."
            if fallback and used_agent != fallback:
                used_agent = fallback
        return {
            "id": member.get("id", agent),
            "agent": used_agent,
            "output": out,
            "attempts": attempts,
            "redistributed": used_agent != agent,
            "ok": _ok(out),
        }

    async def _synthesize(self, goal: str, results: list[dict]) -> str:
        parts = "\n".join(f"- {r['id']}: {r['output']}" for r in results)
        prompt = (f"Goal: {goal}\n\nCrew results:\n{parts}\n\n"
                  f"Synthesize these into a single final answer for the goal.")
        return await self._run(self.manager_agent, prompt)

    @local_turn.scoped                  # a member that read bank figures holds the ones after it
    async def run(self, goal: str, crew: list[dict]) -> dict:
        """Coordinate *crew* toward *goal*: run → validate → redistribute → synthesize."""
        with local_hold.hub_run():
            return await self._run_crew(goal, crew)

    async def _run_crew(self, goal: str, crew: list[dict]) -> dict:
        ctx: dict = {"_goal": goal}
        results: list[dict] = []
        for member in crew or []:
            r = await self._run_member(member, goal, ctx)
            ctx[r["id"]] = r["output"]
            results.append(r)
            if r["output"] == _HUB_FULL:
                break                       # nor is a refusal something to synthesize from
        if results and results[-1]["output"] == _HUB_FULL:
            final = _HUB_FULL
        else:
            final = await self._synthesize(goal, results) if results else ""
        return {
            "goal": goal,
            "manager": self.manager_agent,
            "members": results,
            "final": final,
            "ok": all(r["ok"] for r in results) and not (final or "").startswith("[error:"),
            "redistributed": [r["id"] for r in results if r["redistributed"]],
        }
