"""plugin_gatherer.py — live-plugin data gathering extracted from the Orchestrator (CLN-2).

Owns the keyword-triggered fan-out to the real-time plugins (weather, news,
calendar, gmail, websearch), the small location heuristic,
the prompt block formatter, and the two routing helpers it depends on. Every
function takes the orchestrator as an explicit collaborator and reads its live state
(``plugins``, ``permission_gate``) at call time — the same delegation pattern as
SchedulerService / ChannelManager.

``gather_plugin_data`` stays reachable as a bound entrypoint on the orchestrator
(``Orchestrator._gather_plugin_data`` delegates here) because the request
lifecycle calls ``self._gather_plugin_data(...)`` and tests replace it as a bound
method. ``any_agent_can`` / ``first_target_agent`` are likewise re-exposed as thin
orchestrator wrappers (called directly in test_routing).
"""

from __future__ import annotations

import asyncio
import logging
import re
import unicodedata
from collections.abc import Callable

from .log import log_error
from .errors import E_PLUGIN_BLOCKED, E_PLUGIN_EXEC_FAIL

logger = logging.getLogger("jarvis.orchestrator")

# Live-plugin fan-out tuning. The eligibility checks (keyword match + permission
# gate) are cheap and synchronous; only the awaitable plugin calls run
# concurrently, so a query that triggers several plugins (weather + news +
# calendar …) no longer pays serial network round-trips, and one slow API can't
# stall the whole turn.
PLUGIN_TIMEOUT_S = 8.0
PLUGIN_CONCURRENCY = 6

# These are requests about retained text. Sending the whole question to a live
# plugin because it also mentions "search", weather or mail can disclose it.
_HISTORY_LOOKUP = re.compile(
    r"\bsession_search\b|\b(?:chat|conversation|session) history\b"
    r"|\b(?:my|our|past|previous|old|saved|imported|hermes) (?:chats?|conversations?|sessions?)\b"
    r"|\bistoric(?:ul)? (?:de |al )?(?:conversati|discuti|chat|mesaj)\w*"
    r"|\b(?:in|din) (?:conversati|discuti|chatul|chaturile)\w*"
)


def first_target_agent(orch, intent) -> str:
    return intent.target_agents[0] if intent.target_agents and len(intent.target_agents) > 0 else "jarvis"


def any_agent_can(orch, plugin: str, intent) -> bool:
    agents = intent.target_agents if intent.target_agents else ["jarvis"]
    return any(orch.permission_gate.check_call(plugin, a) for a in agents)


async def gather_plugin_data(orch, text: str, intent) -> dict:
    """Run every eligible live plugin concurrently and collect their data.

    Eligibility (keyword match + permission gate) is resolved synchronously by
    ``_eligible_plugins``; the awaitable calls then run together under a bounded
    semaphore with a per-plugin deadline. A plugin that times out or raises is
    logged and omitted — it never fails the turn or blocks the others. The
    result dict preserves the original plugin order so the prompt block is
    deterministic.
    """
    specs = _eligible_plugins(orch, text, intent)
    if not specs:
        return {}

    sem = asyncio.Semaphore(PLUGIN_CONCURRENCY)

    async def _run(make_coro: Callable[[], object]):
        async with sem:
            return await asyncio.wait_for(make_coro(), timeout=PLUGIN_TIMEOUT_S)

    results = await asyncio.gather(
        *(_run(make_coro) for _, make_coro in specs),
        return_exceptions=True,
    )

    data: dict = {}
    for (key, _), result in zip(specs, results):
        if isinstance(result, BaseException):
            log_error(logger, E_PLUGIN_EXEC_FAIL, name=key, detail=repr(result))
            continue
        data[key] = result
    return data


def _eligible_plugins(orch, text: str, intent) -> list[tuple[str, Callable[[], object]]]:
    """Keyword + permission gating (cheap, synchronous).

    Returns ordered ``(result_key, coroutine_factory)`` specs for every plugin
    that should run this turn. Each factory, when called, returns the plugin's
    coroutine — deferred so ``gather_plugin_data`` can await them concurrently.
    Permission-blocked plugins are logged here, exactly as before.
    """
    text_lower = text.lower()
    folded = "".join(c for c in unicodedata.normalize("NFD", text_lower) if not unicodedata.combining(c))
    if _HISTORY_LOOKUP.search(folded):
        return []
    keywords = intent.context.get("keywords_found", [])
    specs: list[tuple[str, Callable[[], object]]] = []

    if "weather" in keywords or any(w in text_lower for w in ["weather", "vremea", "temperature", "ploaie", "temperatura"]):
        if any_agent_can(orch, "weather", intent):
            wp = orch.plugins.get("weather")
            if wp:
                location = extract_location(text)
                specs.append(("weather", lambda wp=wp, loc=location: wp.get_weather(loc)))
        else:
            log_error(logger, E_PLUGIN_BLOCKED, name="weather")

    if "news" in keywords or any(w in text_lower for w in ["news", "stiri", "headlines", "noutati"]):
        if any_agent_can(orch, "news", intent):
            np = orch.plugins.get("news")
            if np:
                category = "general"
                if any(w in text_lower for w in ["tech", "technology", "tehnologie"]):
                    category = "technology"
                elif any(w in text_lower for w in ["business", "afaceri"]):
                    category = "business"
                specs.append(("news", lambda np=np, cat=category: np.summarize(cat)))
        else:
            log_error(logger, E_PLUGIN_BLOCKED, name="news")

    if ("stock" in keywords or "$" in text or any(w in text_lower for w in [
            "stock", "ticker", "shares", "share price", "acțiuni", "actiuni",
            "bursa", "bursă", "cotați", "cotati", "nasdaq", "s&p"])):
        if any_agent_can(orch, "stock-quotes", intent):
            sp = orch.plugins.get("stock-quotes")
            if sp:
                from .plugins.stock_quotes import extract_symbols
                syms = extract_symbols(text)
                if syms:  # only fetch when a real ticker is present
                    specs.append(("stock_quotes", lambda sp=sp, s=syms: sp.get_summary(s)))
        else:
            log_error(logger, E_PLUGIN_BLOCKED, name="stock-quotes")

    if "calendar" in keywords or any(w in text_lower for w in ["calendar", "agenda", "program", "sedin", "meeting", "eveniment"]):
        if any_agent_can(orch, "google-calendar", intent):
            gp = orch.plugins.get("google-calendar")
            if gp and gp.access_token:
                specs.append(("calendar", lambda gp=gp: gp.get_today_events()))

    if "email" in keywords or any(w in text_lower for w in ["email", "mail", "inbox", "mesaj", "hangup", "prim"]):
        if any_agent_can(orch, "gmail", intent):
            gp = orch.plugins.get("gmail")
            if gp and gp.access_token:
                specs.append(("email", lambda gp=gp: gp.list_messages(max_results=5)))

    if "research" in keywords or "search" in keywords or any(w in text_lower for w in ["research", "caut", "search", "find", "gaseste", "investigheaza"]):
        if any_agent_can(orch, "websearch", intent):
            wp = orch.plugins.get("websearch")
            if wp:
                specs.append(("websearch", lambda wp=wp: wp.search(text, max_results=5)))

    if any(w in text_lower for w in ["revenue", "mrr", "subscription", "subscriptions",
                                     "venituri", "abonament", "abonamente", "revenuecat"]):
        if any_agent_can(orch, "revenuecat", intent):
            rc = orch.plugins.get("revenuecat")
            if rc and rc.available():
                specs.append(("revenue", lambda rc=rc: rc.overview_text()))
        else:
            log_error(logger, E_PLUGIN_BLOCKED, name="revenuecat")

    if any(w in text_lower for w in ["ad spend", "meta ads", "facebook ads", "advertising",
                                     "campaign", "campaigns", "campanii", "reclame"]):
        if any_agent_can(orch, "meta-ads", intent):
            ma = orch.plugins.get("meta-ads")
            if ma and ma.available():
                specs.append(("ads", lambda ma=ma: ma.insights_text()))
        else:
            log_error(logger, E_PLUGIN_BLOCKED, name="meta-ads")

    if any(w in text_lower for w in ["scheduled posts", "social queue", "content calendar",
                                     "postari programate", "calendar de continut", "postiz"]):
        if any_agent_can(orch, "postiz", intent):
            pz = orch.plugins.get("postiz")
            if pz and pz.available():
                specs.append(("social-schedule", lambda pz=pz: pz.queue_text()))
        else:
            log_error(logger, E_PLUGIN_BLOCKED, name="postiz")

    return specs


def extract_location(text: str) -> str:
    text_lower = text.lower()
    for kw in ["in ", "la ", "pentru ", "din "]:
        if kw in text_lower:
            idx = text_lower.index(kw) + len(kw)
            rest = text[idx:].strip().rstrip("?.!")
            if rest and not rest.startswith(("the", "a", "an", "my")):
                return rest
    return ""


def format_plugin_data(data: dict) -> str:
    if not data:
        return ""
    blocks = []
    for key, value in data.items():
        if value:
            blocks.append(f"[REAL-TIME DATA — {key.upper()}]:\n{value}")
    return "\n\n".join(blocks) + "\n\n" if blocks else ""
