"""Admission against recorded UTC spend, including known costs in an open turn."""
from __future__ import annotations

import math


def effective_cap(router) -> float | None:
    """Honor a tighter saved limit immediately, even before the settings watcher runs."""
    from agents.core import settings_db

    if router is None:
        return None
    try:
        loaded = getattr(router, "_daily_cost_cap", 0)
        try:
            settings_db.DB_PATH.stat()
        except FileNotFoundError:
            saved = 0
        else:
            found, value = settings_db.read_setting("llm", "daily_cost_cap_usd", readonly=True)
            saved = value if found else 0
        limits = (loaded, saved)
        if any(type(n) not in (int, float) or not math.isfinite(n) or n < 0 for n in limits):
            return None
        return float(min((n for n in limits if n), default=0))
    except (OSError, OverflowError, TypeError, ValueError, settings_db.SettingsUnreadable):
        return None


def _reason(router) -> str:
    """A positive cap stops further cloud work when the meter cannot be trusted."""
    cap = effective_cap(router)
    if cap is None:
        return "Cannot verify the daily cloud limit. Check Provider Quota and Settings before retrying."
    if not cap:
        return ""
    from agents.core import cost_tracker
    from agents.core.turn_usage import current_turn_usage

    unavailable = "Cannot verify daily cloud spending. Check the local usage record before retrying."
    try:
        report = cost_tracker.daily_report()
        if report["today_unpriced_calls"]:
            return "A call today has no known price. The daily cloud limit holds further cloud requests until the next UTC day."
        spent = report["today_usd"]
        turn = current_turn_usage()
        if turn is not None:
            spent += turn.known_cost_usd()
    except Exception:
        return unavailable
    if not math.isfinite(spent) or spent < 0:
        return unavailable
    if spent >= cap:
        return "The daily cloud limit was reached. Check Provider Quota or wait for the next UTC day."
    return ""


def blocked(router) -> str:
    """Why the cap holds cloud requests, or empty; for a caller that reports it itself."""
    return _reason(router)


def refusal(router) -> str:
    from agents.core.turn_notices import record_turn_notice

    reason = _reason(router)
    if reason:
        record_turn_notice("daily_cloud_spend", reason)
    return reason
