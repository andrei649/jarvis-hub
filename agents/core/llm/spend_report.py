"""H370: one UTC day of cloud spending as a page and the terminal show it, and the comparison of
today's total with what the provider says it charged.

OpenRouter tells a key what it was charged today; the other providers tell it only to an
administrator's key, so their bill is compared by hand on the Provider Quota page.
"""
from __future__ import annotations

import asyncio
import json
import math
from typing import Any

import httpx

TIMEOUT_SECONDS = 15.0
MAX_ANSWER_BYTES = 64_000
MAX_KEYS = 16
#: OpenRouter's own totals and the sum of its charges are rounded apart.
SAME_USD = 0.0001


def spend_day(day: str | None = None) -> dict:
    """The cost meter's day, the requests of that day by provider, and what counts toward today's limit."""
    from agents.core import cost_tracker

    from . import cloud_ledger

    report = cost_tracker.daily_report(day)
    provider, now = cloud_ledger.day_report(report["day"]), cloud_ledger.standing()
    return {**report, "days": sorted({*report["days"], *cloud_ledger.days()}, reverse=True),
            "recorded": report["recorded"] or bool(provider["rows"]), "provider": provider,
            "today_usd": round(now["counted_usd"], 6), "today_unpriced_calls": now["unpriced"],
            "today_set_aside_usd": round(now["set_aside_usd"], 6),
            "today_unconfirmed_requests": now["unconfirmed_requests"]}


def _problem(reason: str, message: str) -> dict:
    return {"ok": False, "reason": reason, "message": message}


async def _charged_today(client: httpx.AsyncClient, key: str) -> float | None:
    """What OpenRouter booked on *key* since midnight UTC, the vendor's part of an own key included.
    https://openrouter.ai/docs/api-reference/limits"""
    async with client.stream("GET", "key", headers={"Authorization": f"Bearer {key}"}) as response:
        response.raise_for_status()
        body = bytearray()
        async for chunk in response.aiter_bytes():
            body += chunk
            if len(body) > MAX_ANSWER_BYTES:
                return None
    answer = json.loads(body)
    data: Any = answer.get("data") if isinstance(answer, dict) else None
    if not isinstance(data, dict):
        return None

    def amount(name: str) -> float | None:
        value = data.get(name)
        return float(value) if type(value) in (int, float) and math.isfinite(value) and value >= 0 else None

    charged = amount("usage_daily")
    return None if charged is None else charged + (amount("byok_usage_daily") or 0.0)


def _keys(backend) -> list[str]:
    pool = getattr(backend, "auth_pool", None)
    held = [str(profile.api_key) for profile in getattr(pool, "_profiles", ())] if pool is not None else []
    return list(dict.fromkeys(key for key in held or [str(getattr(backend, "api_key", "") or "")] if key))


async def check_openrouter(router) -> dict:
    """Ask for the charge of each key of the OpenRouter route, then read this hub's own total."""
    from agents.core import cost_tracker
    from agents.core.env_config import env_flag

    from .egress import llm_async_client
    from .host_protocol import HostProtocolRefused
    from .provider_routing import at_openrouter
    from .quota import ProviderRateLimited

    if env_flag("JARVIS_STRICT_LOCAL", False):
        return _problem("strict_local", "This hub is strictly local (JARVIS_STRICT_LOCAL), so no provider is asked.")
    backend = getattr(router, "_compatible_backend", None)
    base = str(getattr(backend, "base_url", "") or "")
    profile = str(getattr(getattr(backend, "profile", None), "id", ""))
    if not profile or profile.startswith("custom:") or not at_openrouter(base):
        return _problem("not_available", "Only OpenRouter tells a key what it was charged, and OpenRouter is not the "
                                         "compatible provider in use. Compare the bill by hand instead.")
    keys = _keys(backend)
    if not keys:
        return _problem("no_key", "No OpenRouter key is set.")
    if len(keys) > MAX_KEYS:
        return _problem("too_many_keys", f"The route has {len(keys)} keys; at most {MAX_KEYS} are asked. Compare by hand.")
    day, charged = cost_tracker._today(), 0.0
    try:
        async with asyncio.timeout(TIMEOUT_SECONDS), llm_async_client(
                "openrouter", base_url=base.rstrip("/") + "/", timeout=TIMEOUT_SECONDS,
                follow_redirects=False) as client:
            for key in keys:
                amount = await _charged_today(client, key)
                if amount is None:
                    return _problem("unreadable", "OpenRouter's answer did not hold today's charge.")
                charged += amount
    except httpx.HTTPStatusError as exc:
        return _problem("refused", f"OpenRouter answered with status {exc.response.status_code}.")
    except (ProviderRateLimited, HostProtocolRefused, httpx.HTTPError, TimeoutError):
        return _problem("unreachable", "OpenRouter could not be reached.")
    except ValueError:
        return _problem("unreadable", "OpenRouter's answer did not hold today's charge.")
    from . import cloud_ledger

    rows = [row for row in (await asyncio.to_thread(cloud_ledger.day_report, day))["rows"]
            if row["provider"] == "openrouter"]
    if cost_tracker._today() != day:
        return _problem("day_changed", "The UTC day ended during the check. Try again.")
    return {"ok": True, "provider": "openrouter", "day": day, "keys": len(keys),
            **compared(charged, sum(row["cost_usd"] for row in rows), sum(row["unconfirmed_usd"] for row in rows),
                       sum(row["unconfirmed_requests"] for row in rows), sum(row["unpriced_requests"] for row in rows))}


def compared(charged: float, confirmed: float, unconfirmed: float, waiting: int, unpriced: int) -> dict:
    """``verdict`` and a sentence: does the provider's total agree with the hub's?"""
    gap = charged - confirmed
    figures = {"provider_usd": round(charged, 8), "confirmed_usd": round(confirmed, 8),
               "unconfirmed_usd": round(unconfirmed, 8), "unconfirmed_requests": waiting,
               "difference_usd": round(gap, 8)}
    said = f"OpenRouter charged ${charged:.4f} today and Nerva counted ${confirmed:.4f}"
    if abs(gap) <= SAME_USD:
        return {**figures, "verdict": "match", "message": f"{said}: they agree."}
    if gap < 0:
        return {**figures, "verdict": "nerva_higher", "message": (
            f"{said}, ${-gap:.4f} more. OpenRouter can book a request a little later, and requests sent with another "
            "key are not in its figure.")}
    if gap <= unconfirmed + SAME_USD:
        return {**figures, "verdict": "within_unconfirmed", "message": (
            f"{said}. The missing ${gap:.4f} fits in the ${unconfirmed:.4f} set aside for {waiting} "
            f"request{'' if waiting == 1 else 's'} whose cost was not confirmed.")}
    unknown = f" {unpriced} of Nerva's requests had no known price." if unpriced else ""
    return {**figures, "verdict": "provider_higher", "message": (
        f"{said}, ${gap:.4f} less.{unknown} Another program or profile may use the same key, or requests were sent "
        "before Nerva began to count them one by one.")}
