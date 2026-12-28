"""H286: what one answer may spend, as it is enforced now: time, model turns, money, tries and sub-agents.

Each value is asked of the code that enforces it, not worked out again here, so a setting that is out
of range is shown as what it is held to. ``source`` says where a value comes from: ``setting`` (you
changed it), ``default`` (its setting as shipped), ``profile`` (the active system profile holds it
lower) or ``fixed`` (no setting). What cannot be read is ``unknown``, with no value; it is never shown
as "no limit".
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

logger = logging.getLogger("jarvis.turn_limits")

ANSWER, SUB_AGENT, DAY = "answer", "sub_agent", "day"
SCOPES = (ANSWER, SUB_AGENT, DAY)


def _shipped(setting: str) -> Any:
    from .settings_db import DEFAULTS

    return next((row["value"] for row in DEFAULTS if f"{row['category']}.{row['key']}" == setting), None)


class _Rows:
    def __init__(self, orch: Any) -> None:
        self.orch, self.rows = orch, []

    def add(self, name: str, scope: str, label: str, unit: str, read: Callable[[], Any], *, setting: str | None = None,
            zero: str = "", then: str = "") -> None:
        """One limit. *zero* is what 0 means where it means none; *then* is what happens at the limit."""
        row = {"id": name, "scope": scope, "label": label, "unit": unit, "value": None, "source": "fixed",
               "setting": setting, "set_to": None, "none": "", "then": then}
        try:
            value = read()
            if type(value) not in (int, float):
                raise TypeError(type(value).__name__)
            if setting is not None:
                asked = self.orch.get_setting(setting, _shipped(setting))
                row["source"] = "default" if asked == _shipped(setting) else "setting"
                if type(asked) in (int, float) and asked != value and not (asked == 0 and not zero):
                    row["set_to"] = asked
            row["value"] = int(value) if float(value).is_integer() else float(value)
            row["none"] = zero if value == 0 else ""
        except Exception:
            logger.warning("the limit %s could not be read", name, exc_info=True)
            row["source"] = "unknown"
        self.rows.append(row)


def _daily(orch: Any) -> Any:
    from .llm.cloud_spend import effective_cap

    return effective_cap(getattr(orch, "llm_router", None))


def _sub_agent_money(manager: Any) -> float:
    """What each sub-agent may spend (H608); 0 is no limit of its own. The manager holds one that it
    cannot read to nothing at all, which is not a value to show."""
    most = manager._limits_for({})["max_cost_usd"]
    if most == 0:
        raise ValueError("the cost limit of a sub-agent could not be read")
    return most or 0


def effective_limits(orch: Any) -> list[dict]:
    """Every limit of one answer, its sub-agents and the day. Reads settings; may block."""
    from .iteration_budget import RESERVE_MAX_SECONDS, RESERVE_SHARE, WRAP_UP_AT
    from .llm import cloud_spend, empty_replies, turn_retry
    from .llm.fallback_settings import local_fallbacks
    from .orchestrator import REASONING_ROUTE
    from .system_profiles import active_posture

    rows = _Rows(orch)
    runtime, manager = getattr(orch, "agent_tool_runtime", None), getattr(orch, "subagents", None)

    # ── one answer of one agent ──────────────────────────────────
    ends = ("The answer ends. An answer that used tools keeps the last part of its time for a last word, or says which "
            "tools ran. A streamed answer that uses no tools is not cut while the model is writing it.")
    rows.add("time", ANSWER, "Time for one answer", "seconds", lambda: orch._agent_call_timeout()[0],
             setting="agents.agent_timeout_seconds", then=ends)
    rows.add("time_thinking", ANSWER, "Time for one answer of a thinking model", "seconds",
             lambda: orch._agent_call_timeout(route_name=REASONING_ROUTE)[0],
             setting="agents.reasoning_timeout_seconds", then=ends)
    rows.add("model_turns", ANSWER, "Times the model may be asked in one answer with tools", "model turns",
             lambda: runtime._iteration_limit(), setting="llm.tool_loop_max_iterations",
             then="The model is asked once more, without tools, for its last word.")
    rows.add("wrap_up", ANSWER, "Share of the time or the model turns after which the model is asked to finish", "percent",
             lambda: round(100 * WRAP_UP_AT), then="It is told once what is left.")
    rows.add("last_word", ANSWER, "Time that tools leave for the last word", "seconds",
             lambda: round(min(RESERVE_SHARE * orch._agent_call_timeout()[0], RESERVE_MAX_SECONDS), 1),
             then="A tool call that would need more is stopped sooner.")
    rows.add("tool_call", ANSWER, "Time for one tool call", "seconds", lambda: runtime._tool_timeout_seconds,
             then="The call is stopped and the model is told. A wait for your approval does not count. "
                  "Starting sub-agents and handing in a goal card have longer limits of their own.")
    rows.add("tool_calls", ANSWER, "Calls of one tool in one answer", "calls", lambda: runtime._per_tool_cap(),
             setting="llm.tool_loop_per_tool_cap", zero="no limit", then="The answer ends there.")
    rows.add("web_searches", ANSWER, "Web searches in one answer", "calls", lambda: runtime._turn_ceiling("web_search"),
             setting="llm.tool_loop_web_search_cap", zero="no limit", then="The answer ends there.")
    rows.add("cost", ANSWER, "Money for one answer on cloud models", "USD", cloud_spend.turn_cap,
             setting="llm.turn_cost_cap_usd", zero="only the daily limit",
             then="A request that does not fit is not sent; the answer says so and which tools ran.")
    rows.add("retries", ANSWER, "Times a failed cloud request is sent again", "tries",
             lambda: max(turn_retry.RETRIES.values()), then="The answer ends with the provider's error.")
    rows.add("retry_wait", ANSWER, "Waiting between those tries, all together", "seconds",
             lambda: turn_retry.MAX_TOTAL_SECONDS, then="The answer ends with the provider's error.")
    rows.add("empty_replies", ANSWER, "Times a model that said nothing is asked again", "tries",
             lambda: empty_replies.EMPTY_RETRIES, then="The answer says that the model gave none.")
    rows.add("fallback_models", ANSWER, "Other models asked when the chosen one fails", "models",
             lambda: len(local_fallbacks()), setting=None, zero="none are listed",
             then="They are the list under Settings, in that order.")

    # ── its sub-agents ───────────────────────────────────────────
    rows.add("sub_agent_time", SUB_AGENT, "Time for one sub-agent", "seconds", lambda: manager.child_timeout(),
             setting="autonomy.subagent_timeout_seconds",
             then="It is stopped, and the answer that waits for it is told why. It never has more than that answer has left.")
    rows.add("sub_agent_stall", SUB_AGENT, "Silence after which a sub-agent is marked as stalled", "seconds",
             lambda: manager.stall_seconds(), setting="autonomy.subagent_stall_seconds",
             then=("It is marked, and stopped after as long a silence again."
                   if manager is not None and manager.stall_action() == "stop"
                   else "It is marked; its time limit stops it, and the reason names the silence."))
    rows.add("sub_agent_cost", SUB_AGENT, "Money for one sub-agent on cloud models", "USD",
             lambda: _sub_agent_money(manager), setting="autonomy.subagent_max_cost_usd", zero="no limit of its own",
             then="A request that does not fit is not sent, and the sub-agent ends as failed.")
    rows.add("sub_agents_at_once", SUB_AGENT, "Sub-agents at the same time", "sub-agents", lambda: manager.max_concurrent,
             setting="autonomy.max_subagents", then="No other is started until one ends.")
    rows.add("sub_agent_depth", SUB_AGENT, "Levels of sub-agents under each other", "levels", lambda: manager.max_depth,
             setting="autonomy.max_subagent_depth", then="A deeper one is not started.")
    rows.add("sub_agents_per_answer", SUB_AGENT, "Sub-agents one answer may start", "sub-agents", lambda: manager.turn_cap(),
             setting="llm.tool_loop_subagent_spawn_cap", zero="no limit", then="No other is started.")
    rows.add("sub_agents_per_start", SUB_AGENT, "Sub-agents until the hub starts again", "sub-agents",
             lambda: manager.budget.max_total if manager.budget is not None else 0,
             setting="autonomy.max_subagent_spawns_per_boot", zero="no limit", then="No other is started.")

    rows.add("cost_today", DAY, "Money for cloud models in one UTC day", "USD", lambda: _daily(orch),
             setting="llm.daily_cost_cap_usd", zero="no limit", then="A request that does not fit is not sent.")

    held = next(row for row in rows.rows if row["id"] == "sub_agents_at_once")
    try:
        hint = active_posture().get("max_parallel_agents")
    except Exception:
        hint = None
    if held["set_to"] is not None and hint == held["value"]:
        held["source"] = "profile"
    return rows.rows


__all__ = ["ANSWER", "DAY", "SCOPES", "SUB_AGENT", "effective_limits"]
