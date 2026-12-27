"""Whether today's UTC spend leaves room for cloud work: asked when a route is chosen and again for
each request. What one request may cost is set aside by ``cloud_ledger``."""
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


UNREADABLE_LIMIT = "Cannot verify the daily cloud limit. Check Provider Quota and Settings before retrying."
UNREADABLE_SPEND = "Cannot verify daily cloud spending. Check the local usage record before retrying."


def saved_cap() -> float | None:
    """The saved limit alone, for a request that no router chose (the approval judge, a video)."""
    return effective_cap(_NoRouter)


def turn_cap() -> float | None:
    """H286: the most one answer may spend (``llm.turn_cost_cap_usd``), 0 without such a limit,
    None when it cannot be read: then no paid request is sent."""
    from agents.core import settings_db

    try:
        settings_db.DB_PATH.stat()
    except FileNotFoundError:
        return 0.0
    except OSError:
        return None
    try:
        found, value = settings_db.read_setting("llm", "turn_cost_cap_usd", readonly=True)
    except (OSError, ValueError, settings_db.SettingsUnreadable):
        return None
    if not found:
        return 0.0
    return float(value) if type(value) in (int, float) and math.isfinite(value) and value >= 0 else None


class _NoRouter:
    _daily_cost_cap = 0


def _reason(router) -> str:
    """A positive cap stops further cloud work once it is reached, or when the meter cannot be
    trusted. What one request may still cost is for ``cloud_ledger.admit``, which knows it."""
    cap = effective_cap(router)
    if cap is None:
        return UNREADABLE_LIMIT
    if not cap:
        return ""
    from . import cloud_ledger

    if cloud_ledger.in_flight():
        return ""
    try:
        return cloud_ledger.does_not_fit(cloud_ledger.standing(), cap, 0.0)
    except Exception:
        return UNREADABLE_SPEND


def _too_little(router) -> str:
    """No route is chosen while less is free than the smallest request that did not fit today: the
    turn would only be refused, where a local model can answer it."""
    from . import cloud_ledger

    cap = effective_cap(router)
    if not cap or cloud_ledger.in_flight():
        return ""
    try:
        now = cloud_ledger.standing()
    except Exception:
        return UNREADABLE_SPEND
    short = now["short_usd"] or 0.0
    if now["counted_usd"] + short <= cap:
        return ""
    return (f"{cloud_ledger.dollars(max(0.0, cap - now['counted_usd']))} of the daily cloud limit is free, less than the "
            f"smallest request that did not fit today ({cloud_ledger.dollars(short)}). Check Provider Quota or raise the "
            "limit in Settings.")


def blocked(router) -> str:
    """Why no cloud route is chosen now, or empty; for a caller that reports it itself."""
    return _reason(router) or _too_little(router)


def refusal(router) -> str:
    return _noted(blocked(router))


def request_refusal(router) -> str:
    """:func:`refusal` for one request, or a model the owner chose by name: only a limit that is reached."""
    return _noted(_reason(router))


def _noted(reason: str) -> str:
    from agents.core.turn_notices import record_turn_notice

    if reason:
        record_turn_notice("daily_cloud_spend", reason)
    return reason
