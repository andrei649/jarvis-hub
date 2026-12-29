"""H385: where the owner's Nous Portal account is chosen, trying it, and taking it out again.

:mod:`agents.core.llm.nous_portal` says whether the account may be used. The places that name it are
the ones every model choice lives in: a conversation's own choice or its next message, a channel's
or a chat's (``llm.channel_overrides``), an agent's (``llm.agent_overrides``) and a row of the
fallback list (``llm.local_fallbacks``), and the parts of :mod:`agents.core.llm.nous_gateway` that the
owner turned on. Nothing here is a list of its own.
"""
from __future__ import annotations

import asyncio
import copy
import logging
import time
from datetime import UTC, datetime, timedelta
from typing import Any

from .llm import cloud_ledger, nous_gateway, nous_portal

logger = logging.getLogger("jarvis.portal_uses")

PROVIDER = nous_portal.PROVIDER
#: The account's requests: chats, and the pictures of the same sign-in.
COUNTED_AS = (PROVIDER, "nous")
TRY_PROMPT = "Reply with the single word: ready"
TRY_TASK = "try"


def _settings(key: str, empty: Any) -> Any:
    from . import settings_db

    return settings_db.get_value("llm", key, empty) or empty


def _names_it(row: Any) -> bool:
    from .session_runtime import PROVIDER_ALIASES

    return isinstance(row, dict) and PROVIDER_ALIASES.get(str(row.get("provider")).lower()) == PROVIDER


def _agent_places(table: Any) -> list[tuple[str, str]]:
    found = []
    for agent, entry in (table.items() if isinstance(table, dict) else ()):
        if _names_it(entry):
            found.append((str(agent), ""))
        channels = entry.get("channels") if isinstance(entry, dict) else None
        found += [(str(agent), str(name)) for name, row in (channels.items() if isinstance(channels, dict) else ())
                  if _names_it(row)]
    return found


def _pictures() -> bool:
    """Whether the operator's picture role uses this account (H277): its own setting, and the same sign-in."""
    from .env_config import env_str

    return (env_str("JARVIS_ROLE_VISION_PROVIDER", "").strip().lower() == "nous"
            and (env_str("JARVIS_ROLE_VISION_PROFILE", "").strip() or nous_portal.ACCOUNT) == nous_portal.ACCOUNT)


def places() -> dict[str, Any]:
    """Every place that names the account now, by its id."""
    from . import session_runtime

    chosen = session_runtime.default_store().naming(PROVIDER)
    channels = _settings("channel_overrides", {})
    return {
        "conversations": chosen["session"], "next_messages": chosen["once"],
        "channels": [str(name) for name, row in (channels.items() if isinstance(channels, dict) else ())
                     if _names_it(row)],
        "agents": [f"{agent} on {where}" if where else agent
                   for agent, where in _agent_places(_settings("agent_overrides", {}))],
        "fallback": any(_names_it(row) for row in _settings("local_fallbacks", [])),
        "pictures": _pictures(),
        **_parts(),
    }


def _parts() -> dict[str, Any]:
    on = nous_gateway.turned_on_parts()
    return {"tools": [tool.id for tool in nous_gateway.CATALOGUE if tool.id in on], "proxy": nous_gateway.PROXY in on}


def in_use() -> bool:
    return any(places().values())


async def keep_alive(_orch: Any = None) -> str:
    said = await nous_portal.keep_alive(in_use)
    if said in ("renewed", "failed", "ended"):
        logger.info("Nous Portal sign-in in the background: %s", said)
    return said


# ── the fallback list ─────────────────────────────────────────────────────────────

def _write(orch: Any, key: str, value: Any) -> str:
    """Store one ``llm`` setting and put it in use; why it stayed as it was, or ""."""
    from . import settings_db
    from .autonomy.mode import locked_settings_write
    from .managed_scope import ManagedRefused

    if problems := settings_db.validate_category("llm", {key: value}):
        return "; ".join(problems)
    try:
        written, left = locked_settings_write(orch, settings_db.put_category, "llm", {key: value})
    except ManagedRefused:
        return "an administrator set it"
    except Exception as exc:  # noqa: BLE001 - said to the owner; the account is refused there anyway
        logger.warning("llm.%s was not changed (type=%s)", key, type(exc).__name__)
        return "it could not be saved"
    return "" if written and not left else "an administrator set it"


def set_fallback(orch: Any, on: bool) -> None:
    """The account as the last row of the fallback list, or not in it."""
    from .llm.fallback_settings import cloud_row

    row = nous_portal.chosen()
    rows = [item for item in _settings("local_fallbacks", []) if not _names_it(item)]
    if on:
        if row is None:
            raise nous_portal.PortalError("no_model", "choose a model first")
        if problem := nous_portal.problem(row["id"]):
            raise nous_portal.PortalError("not_ready", problem)
        if len(rows) >= 4:
            raise nous_portal.PortalError("list_full", "the fallback list already has four rows; remove one first")
        rows.append(cloud_row(PROVIDER, row["id"]))
    if why := _write(orch, "local_fallbacks", rows):
        raise nous_portal.PortalError("not_saved", f"the fallback list was not changed: {why}")


def follow_model(orch: Any) -> str:
    """A new model was chosen: the row of the fallback list names it from now on."""
    if not any(_names_it(row) for row in _settings("local_fallbacks", [])):
        return ""
    try:
        set_fallback(orch, True)
    except nous_portal.PortalError as exc:
        return str(exc)
    return ""


# ── one small request ─────────────────────────────────────────────────────────────

async def try_model(orch: Any) -> dict[str, Any]:
    """One fixed sentence over the same guarded road as a chat, and what it came to."""
    from .failure_surface import error_surface, failure_line
    from .llm.base import is_backend_failure_reply
    from .llm.data_handling import DataHandlingRefused, auxiliary_request_scope
    from .llm.nous_portal_backend import backend_for
    from .llm.provider_errors import provider_failure_scope
    from .llm.request_context import session_scope
    from .turn_usage import model_usage_scope, turn_usage_scope

    router = getattr(orch, "llm_router", None)
    row = nous_portal.chosen()
    if router is None or row is None:
        raise nous_portal.PortalError("no_model", "choose a model first")
    backend = backend_for(router, row["id"])
    began = time.time()
    try:
        with (turn_usage_scope(), session_scope(None), provider_failure_scope() as failed,
              auxiliary_request_scope(router, backend, row["id"], role=TRY_TASK),
              model_usage_scope(model=row["id"], route="cloud-compatible", primary=False)):
            said = await backend.generate(row["id"], TRY_PROMPT, "", 64, 0.0)
    except DataHandlingRefused as exc:
        raise nous_portal.PortalError("refused", str(exc).rstrip(".")) from None
    if is_backend_failure_reply(said):
        raise nous_portal.PortalError("no_answer", failure_line(error_surface(failed[-1])) if failed
                                      else "Nous Portal did not answer the test", 502)
    report = await asyncio.to_thread(cloud_ledger.account_report, (PROVIDER,), since_day=_day(0), limit=20)
    spent = next((one for one in report["requests"] if one["purpose"] == TRY_TASK and one["at"] >= began), None)
    result = {"answer": said.strip()[:200], **{key: spent[key] for key in (
        "input_tokens", "output_tokens", "cache_read_tokens", "cost_usd")}} if spent else {"answer": said.strip()[:200]}
    await asyncio.to_thread(nous_portal.note_try, row["id"], backend.generation, result)
    return result


# ── what used it ──────────────────────────────────────────────────────────────────

def _day(ago: int) -> str:
    return (datetime.now(UTC) - timedelta(days=ago)).date().isoformat()


def usage(orch: Any, *, days: int = 30, limit: int = 100, before: str = "") -> dict[str, Any]:
    """What asked the account during *days*, for what, and what each request came to: the newest
    *limit*, or the *limit* that are older than the request *before*."""
    report = cloud_ledger.account_report(COUNTED_AS, since_day=_day(days - 1), limit=limit, before=before)
    titles = _titles(orch, {row["session"] for row in report["requests"]})
    for row in report["requests"]:
        row["title"] = titles.get(row["session"], "")
    return {**report, "days": days, "tool_requests": _tool_requests(), "cost_usd": round(sum(row["cost_usd"] for row in report["sums"]), 8)}


def _tool_requests() -> dict[str, int]:
    """How many requests each web tool sent since it was turned on; the portal alone knows their cost."""
    return {name: int(row.get("calls") or 0) for name, row in nous_gateway.turned_on_parts().items()
            if name != nous_gateway.PROXY}


def _titles(orch: Any, sessions: set[str]) -> dict[str, str]:
    store = getattr(orch, "checkpoints", None)
    found = {}
    for session in sessions - {""}:
        try:
            found[session] = str(store.session_title(session)["title"] or "")
        except Exception:  # noqa: BLE001 - its id is shown instead
            logger.debug("no title for a conversation", exc_info=True)
    return found


# ── withdrawal ────────────────────────────────────────────────────────────────────

def _without(row: dict[str, Any]) -> dict[str, Any]:
    return {name: value for name, value in row.items() if name not in ("provider", "model")}


def _take_out(orch: Any, searched: str = "") -> dict[str, Any]:
    """Take the account out of every place that names it; *searched* is who searched the web before it.
    Returns what named it, and what still does."""
    from . import session_runtime

    was, left = places(), []
    if why := nous_gateway.give_back_search(searched):
        left.append(f"web search: {why}")
    try:
        session_runtime.default_store().forget_provider(PROVIDER)
    except (OSError, session_runtime.RuntimeChoiceError) as exc:
        left.append(f"the conversations' own choices: {exc or 'the file could not be saved'}")
    if was["channels"]:
        table = {name: _without(row) if _names_it(row) else row
                 for name, row in _settings("channel_overrides", {}).items()}
        if why := _write(orch, "channel_overrides", {name: row for name, row in table.items() if row}):
            left.append(f"llm.channel_overrides: {why}")
    if was["agents"]:
        table = copy.deepcopy(_settings("agent_overrides", {}))
        for agent, where in _agent_places(table):
            holder = table[agent]["channels"] if where else table
            holder[where or agent] = _without(holder[where or agent])
        for entry in table.values():
            if isinstance(entry.get("channels"), dict):
                entry["channels"] = {name: row for name, row in entry["channels"].items() if row}
                if not entry["channels"]:
                    del entry["channels"]
        if why := _write(orch, "agent_overrides", {name: row for name, row in table.items() if row}):
            left.append(f"llm.agent_overrides: {why}")
    if was["fallback"]:
        rows = [row for row in _settings("local_fallbacks", []) if not _names_it(row)]
        if why := _write(orch, "local_fallbacks", rows):
            left.append(f"llm.local_fallbacks: {why}")
    if was["pictures"]:
        left.append("JARVIS_ROLE_VISION_PROVIDER=nous in the hub's environment: pictures are refused until you sign in "
                    "again or change it")
    return {"was": was, "left": left}


def _answers_now(orch: Any, session: str) -> str:
    """Who answers the next message of *session*, in words."""
    from . import session_runtime

    with session_runtime.peek(orch, channel="web", session=session):
        choice = session_runtime.choice_for(getattr(orch, "llm_router", None), "jarvis")
        return (f"{choice.label} ({session_runtime.SOURCES[choice.model_source]})" if choice
                else session_runtime.SOURCES["policy"])


async def withdraw(orch: Any) -> dict[str, Any]:
    """End it in one step. The permission and the sign-in go first, so a request that has not left
    yet is refused, also of a turn that is already running; then the places; then the portal is told."""
    parts, searched = await asyncio.to_thread(lambda: (_parts(), nous_gateway.search_before()))
    told = await asyncio.to_thread(nous_portal.forget)
    outcome = await asyncio.to_thread(_take_out, orch, searched)
    was = outcome["was"]
    sessions = list(dict.fromkeys([*was["conversations"], *was["next_messages"]]))
    titles = await asyncio.to_thread(_titles, orch, set(sessions))
    conversations = []
    for session in sessions:
        try:
            now = _answers_now(orch, session)
        except Exception:  # noqa: BLE001 - the withdrawal stands
            logger.warning("who answers a conversation now could not be read", exc_info=True)
            now = "Nerva's own routing"
        conversations.append({"session": session, "title": titles.get(session, ""), "now": now})
    ended, words = await nous_portal.end_at_portal(told)
    await asyncio.to_thread(
        nous_portal.audit, f"Nous Portal withdrawn: {len(sessions)} conversation(s), {len(was['channels'])} channel(s), "
        f"{len(was['agents'])} agent(s), fallback list: {was['fallback']}, tools: {', '.join(parts['tools']) or 'none'}, "
        f"proxy: {parts['proxy']}; ended at the portal: {ended}",
        "nous_portal_withdrawn")
    return {"withdrawn": True, "ended_at_portal": ended, "portal": words, "conversations": conversations,
            "channels": was["channels"], "agents": was["agents"], "fallback": was["fallback"], **parts,
            "still_named": outcome["left"]}


__all__ = ["follow_model", "in_use", "keep_alive", "places", "set_fallback", "try_model", "usage", "withdraw"]
