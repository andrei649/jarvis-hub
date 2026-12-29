"""cognition_trace.py — build + persist the per-turn cognition trace (CLN-2).

Extracted from orchestrator.py. `update_cognition(orch, ...)` assembles the
HUD-facing decision/scoring/trace dict (stamped on `orch.last_cognition`) and,
defensively, records the richer tracer row (H9.2) with live quality scoring
(H10.23/10.24/10.25) and the H21.1 anti-sycophancy axis. It reads orchestrator
subsystems off `orch` (tracer, agents, quality, cognition, review_queue) and
never raises — a tracer/quality failure must not break a request.

The orchestrator keeps a thin `_update_cognition` facade so the frozen surface
and call sites are unchanged.
"""

from __future__ import annotations

import logging

logger = logging.getLogger("jarvis.orchestrator")



# ── DRA-15 defect 4: the auto-file net's absence, reported once ──────────────────
#
# Module-level because the condition is a STATE (the component is missing), not a
# per-turn event: warning on every turn would bury it. It re-arms when the component
# comes back, so a second outage is reported too rather than being masked by the first.
_autofile_warned = False


def _autofile_ok() -> None:
    """Note that the review queue is present, so a later outage warns again."""
    global _autofile_warned
    _autofile_warned = False


def reset_autofile_warning() -> None:
    """Test seam: forget that the warning has been emitted."""
    _autofile_ok()


def _warn_autofile_unavailable(score, threshold) -> None:
    global _autofile_warned
    try:
        if score is None or threshold is None or score >= threshold:
            return          # the net would not have caught this turn; nothing was lost
    except TypeError:
        return
    if _autofile_warned:
        return
    _autofile_warned = True
    logger.warning(
        "review_queue is unavailable — a turn scoring %s (below threshold %s) was NOT "
        "flagged for human review, and neither will any other until it is back. The "
        "auto-file safety net is off; quality scores are still recorded.",
        score, threshold,
    )


def _turn_cost(orch, agent_id, text, synthesized) -> dict:
    """The turn's model, tokens and dollars: what the cost meter took for it, or, for a turn
    that reached no meter, an estimate from the text and the routed agent's configured model."""
    calls = getattr(orch, "_last_metered_calls", None)
    if calls:
        first = calls.get(agent_id) or next(iter(calls.values()))
        return {
            "model": first["model"], "locality": first["locality"],
            "tokens_in": sum(call["input_tokens"] for call in calls.values()),
            "tokens_out": sum(call["output_tokens"] for call in calls.values()),
            "cost": round(sum(call["cost_usd"] for call in calls.values()), 6),
            "unpriced_calls": sum(not call["priced"] for call in calls.values()),
        }
    from .llm.cost_estimator import estimate_cost
    from .llm.tokenizer import estimate_tokens

    agent = orch.agents.get(agent_id)
    model = agent.config.get("model", "") if agent else ""
    tokens_in, tokens_out = estimate_tokens(text or ""), estimate_tokens(synthesized or "")
    try:
        cost = estimate_cost(model, tokens_in, tokens_out).get("total", 0.0)
    except Exception:
        cost = 0.0
    return {"model": model, "locality": "", "tokens_in": tokens_in, "tokens_out": tokens_out,
            "cost": cost, "unpriced_calls": 0}


def update_cognition(orch, text, intent, plugin_data, synthesized,
                     t_classify, t_route, t_plugin, t_synthesize):
    """Stamp ``orch.last_cognition`` and record the turn's trace; the trace with its id, or None
    when none was kept."""
    kept = None
    from core.router import INTENT_RULES
    scoring = []
    for kw in intent.context.get("keywords_found", []):
        if kw in INTENT_RULES:
            agents, surfaces, weight = INTENT_RULES[kw]
            scoring.append({
                "keyword": kw,
                "weight": weight,
                "agents": agents,
                "category": kw
            })

    if not scoring:
        scoring = []

    alternatives = []
    for a, s in intent.context.get("scores", {}).items():
        if a not in (intent.target_agents or ["jarvis"]):
            alternatives.append({"agent": a, "score": s})

    alternatives = sorted(alternatives, key=lambda x: -x["score"])

    decision = {
        "source": intent.context.get("source", "keyword_match"),
        "confidence": intent.confidence,
        "agents_selected": intent.target_agents or ["jarvis"],
        "alternatives": alternatives,
        "timing": {
            "classify": t_classify,
            "route": t_route,
            "total": t_classify + t_route
        }
    }

    trace = [
        {"step": "classify", "duration_ms": t_classify, "result": intent.context.get("source", "keyword_match")},
        {"step": "route", "duration_ms": t_route, "agents": intent.target_agents or ["jarvis"]}
    ]
    if plugin_data:
        trace.append({"step": "plugin_data", "duration_ms": t_plugin, "plugins": list(plugin_data.keys())})
    if synthesized:
        trace.append({"step": "synthesize", "duration_ms": t_synthesize, "tokens": len(synthesized) // 4})

    orch.last_cognition = {
        "scoring": scoring,
        "decision": decision,
        "trace": trace
    }

    # H9.2: persist to tracer ring buffer (defensive — never breaks a request)
    try:
        if orch.tracer is not None:
            from .security.log_redaction import scrub_credentials

            agents_selected = decision.get("agents_selected", [])
            trace_dict = {
                # H10.24: model, locality, tokens, cost and the calls no price is known for.
                **_turn_cost(orch, agents_selected[0] if agents_selected else "", text, synthesized),
                "channel": getattr(orch, "_last_channel", "unknown"),
                # Masked before it is cut: half a key matches no rule (H418).
                "text_preview": scrub_credentials(text or "")[:120],
                # O26-P0.4 (F4): the assistant reply, so response-quality axes
                # (honesty/sycophancy, non-empty, no-error) score the OUTPUT.
                "output_preview": scrub_credentials(synthesized or "")[:240],
                "intent": decision.get("source", ""),
                "route": agents_selected[0] if agents_selected else "",
                "agents": agents_selected,
                "timings": {
                    "classify": t_classify,
                    "route": t_route,
                    "plugin": t_plugin,
                    "synthesize": t_synthesize,
                    "total_ms": t_classify + t_route + t_plugin + t_synthesize,
                },
                "ok": True,
                "scoring": scoring,
                "full_trace": trace,
            }
            try:
                first_agent = agents_selected[0] if agents_selected else ""
                agent_obj = orch.agents.get(first_agent) if first_agent else None
                soul_entry = None
                if first_agent:
                    try:
                        from .soul_edit import version_in_force
                        soul_entry = version_in_force(orch, first_agent)
                    except Exception:
                        soul_entry = None
                soul_text = ""
                if soul_entry:
                    soul_text = soul_entry.get("content", "") or ""
                    trace_dict["soul_version"] = soul_entry.get("version")
                    trace_dict["soul_hash"] = soul_entry.get("hash")
                elif agent_obj is not None:
                    soul_text = (getattr(agent_obj, "soul", {}) or {}).get("content", "")
                    trace_dict["soul_version"] = "file"
                if soul_text:
                    from .observability.quality import persona_profile_from_soul
                    trace_dict["persona_profile"] = persona_profile_from_soul(
                        soul_text,
                        version=trace_dict.get("soul_version"),
                    )
            except Exception:
                logger.debug("persona profile extraction skipped", exc_info=True)
            # H10.23: score the request live and attach it to the trace.
            if getattr(orch, "quality", None) is not None:
                try:
                    trace_id = orch.tracer.record(trace_dict)
                    trace_dict["id"] = trace_id
                    kept = trace_dict
                    q = orch.quality.record(trace_dict)
                    trace_dict["quality"] = q
                    # H21.1: anti-sycophancy axis (gated; master OFF = no-op).
                    cog = getattr(orch, "cognition", None)
                    if cog is not None and cog.sub_enabled("honesty_enabled"):
                        hm = cog.module("honesty")
                        if hm is not None:
                            # O26-P0.4 (F4): sycophancy is a property of the REPLY,
                            # not the user's message — score output, pass input as
                            # context. (Was scoring text_preview = the user's text.)
                            _reply = trace_dict.get("output_preview") or ""
                            trace_dict["honesty"] = hm.score_response(
                                _reply,
                                user_msg=trace_dict.get("text_preview", ""),
                                trace_id=trace_dict.get("id", ""),
                            )
                    # H10.25: auto-flag low-scoring traces for human review.
                    _rq = getattr(orch, "review_queue", None)
                    if _rq is not None:
                        _rq.auto_flag(trace_dict, q.get("score"), orch.quality.threshold)
                        _autofile_ok()
                    else:
                        # DRA-15 defect 4: this branch used to be empty. A low-scoring turn
                        # was scored into the quality ring and then dropped — no review row,
                        # no log, nothing to notice. The safety net for bad output was the
                        # one component whose absence was unobservable. Say it once, naming
                        # the score that went unflagged, and only for a turn the net would
                        # actually have caught.
                        _warn_autofile_unavailable(q.get("score"), getattr(orch.quality, "threshold", None))
                except Exception:
                    logger.debug("quality scoring skipped", exc_info=True)
            else:
                trace_dict["id"] = orch.tracer.record(trace_dict)
                kept = trace_dict
    except Exception as _te:
        logger.debug(f"tracer.record skipped: {_te}")
    return kept
