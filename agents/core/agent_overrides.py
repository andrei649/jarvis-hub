"""H260 — the owner's settings for one agent: its model and whether it is on, everywhere or
on one surface.

``PUT /api/admin/agents/{id}`` used to answer "saved" for a change that lived in the
running hub's memory and that no model call ever read. The overrides are the setting
``llm.agent_overrides``: they survive a restart, travel with a settings export, can be
pinned by an administrator, and every write is checked by :func:`configuration_problem`
whichever door it came through (the route, Admin → Settings, an import, ``nerva config set``)::

    {"friday": {"provider": "ollama", "model": "qwen3:8b",
                "channels": {"telegram": {"enabled": false}}}}

``agents.yaml`` stays the shipped baseline these lie over. An override cannot widen it:

- ``approved_models`` and ``llm_policy`` are not fields here, and a model outside the
  agent's approved list is refused when it is saved. The list may shrink afterwards, so the
  router checks it again on every call and refuses the turn.
- An agent that works only on this machine takes no cloud model, one that works only in the
  cloud takes no local one, and ``howard`` keeps his own model.
- A cloud model also needs what one chosen in chat needs (``session_runtime.cloud_problem``).

**Who wins.** Model: the next-message choice, the conversation's, the chat's or topic's
(``llm.channel_overrides``), this agent on this surface, the channel's, this agent, the
hub-wide choice, Nerva's own routing. On/off: this agent on this surface, then this agent,
then on. ``jarvis`` is always on: a turn no other agent takes goes to him.

**Off means not run.** An agent that is off is not routed to and takes no handoff or
heartbeat. A message that names it, and a job, step or webhook set to it, is refused in words
and never given to another agent. ``HybridRouter`` refuses it a model as the last check, for
any path that forgot to ask. A message the hub would have routed to it by topic goes to the
other agents, or to ``jarvis``; where only agents that work on this machine would have taken
it, that turn stays on local models (:func:`narrow`).

A table the hub cannot read (only a store edited by hand holds one) turns every agent but
``jarvis`` off and holds turns to local models until it is fixed.
"""

from __future__ import annotations

import copy
import re
from typing import Any

CATEGORY, KEY = "llm", "agent_overrides"
SETTING = f"{CATEGORY}.{KEY}"

MAX_AGENTS = 128
ROLE_CHARS = 120
#: The HUD's tier codes, for the roster's display.
TIERS = ("CNS", "BIZ", "SEC", "FND")
ALWAYS_ON = "jarvis"

#: Where an agent can be reached, and what to call it. ``enabled`` applies on each; a model
#: applies on each but a heartbeat, which runs skills and asks no model.
SURFACES = {
    "web": "Chat (web, desktop, terminal)", "telegram": "Telegram", "voice": "Voice",
    "room": "Rooms", "webhook": "Webhooks", "workflow": "Workflows", "mcp": "MCP clients",
    "openai_api": "API keys of guests", "job": "Scheduled jobs", "subagent": "Sub-agents",
    "internal": "Board tasks", "arena": "Arena", "heartbeat": "Heartbeats",
}
#: Surfaces where no conversation's, channel's or hub-wide model choice applies.
UNATTENDED = frozenset({"job", "subagent", "internal", "heartbeat"})

_ID_RE = re.compile(r"[a-z0-9_-]{1,64}")
_PLACE_FIELDS = frozenset({"provider", "model", "enabled"})
_FIELDS = _PLACE_FIELDS | {"role", "tier", "channels"}

INVALID = (f"The setting {SETTING} is not valid, so only {ALWAYS_ON} answers, on local models, "
           "until it is corrected.")


class AgentOverrideError(ValueError):
    """An override that cannot be used; the message says why, for the owner."""

    def __init__(self, message: str, code: str = "invalid_override", **detail: Any) -> None:
        super().__init__(message)
        self.code, self.detail = code, detail


# ── the table ────────────────────────────────────────────────────────────────


def _place(where: str, raw: object, allowed: frozenset[str]) -> dict[str, Any]:
    from .session_runtime import PROVIDER_ALIASES, _clean_model

    if not isinstance(raw, dict):
        raise AgentOverrideError(f"{where}: expected an object")
    unknown = sorted(str(key)[:32] for key in raw if key not in allowed)
    if unknown:
        raise AgentOverrideError(f"{where}: unknown field {unknown[0]!r}")
    entry: dict[str, Any] = {}
    if "model" in raw or "provider" in raw:
        provider = raw.get("provider")
        model = _clean_model({**raw, "provider": PROVIDER_ALIASES.get(str(provider).lower(), provider)})
        if model is None:
            raise AgentOverrideError(f"{where}: model and provider go together, each a plain identifier")
        entry["model"] = model
    if "enabled" in raw:
        if type(raw["enabled"]) is not bool:
            raise AgentOverrideError(f"{where}: enabled is true or false")
        entry["enabled"] = raw["enabled"]
    return entry


def parse(value: object) -> dict[str, dict[str, Any]]:
    """The whole table, or :class:`AgentOverrideError` naming the first thing wrong."""
    from .tool_profiles import valid_channel

    if value in (None, ""):
        return {}
    if not isinstance(value, dict):
        raise AgentOverrideError("expected an object keyed by agent id")
    if len(value) > MAX_AGENTS:
        raise AgentOverrideError(f"at most {MAX_AGENTS} agents")
    table: dict[str, dict[str, Any]] = {}
    for agent, raw in value.items():
        if not isinstance(agent, str) or not _ID_RE.fullmatch(agent):
            raise AgentOverrideError(f"{str(agent)[:80]!r} is not an agent id")
        entry = _place(agent, raw, _FIELDS)
        if "role" in raw:
            role = raw["role"]
            if not isinstance(role, str) or not role.strip() or len(role) > ROLE_CHARS or not role.isprintable():
                raise AgentOverrideError(f"{agent}: role is 1-{ROLE_CHARS} printable characters")
            entry["role"] = role.strip()
        if "tier" in raw:
            if raw["tier"] not in TIERS:
                raise AgentOverrideError(f"{agent}: tier is one of {', '.join(TIERS)}")
            entry["tier"] = raw["tier"]
        channels = raw.get("channels", {})
        if not isinstance(channels, dict) or len(channels) > 64:
            raise AgentOverrideError(f"{agent}: channels is an object keyed by channel name")
        entry["channels"] = {}
        for name, place in channels.items():
            if not valid_channel(name):
                raise AgentOverrideError(f"{agent}: {str(name)[:40]!r} is not a channel name")
            entry["channels"][name] = _place(f"{agent} on {name}", place, _PLACE_FIELDS)
        table[agent] = entry
    return table


def approved_models(agent: str) -> list[str]:
    from .llm.hybrid_router import registry_approved_models

    return registry_approved_models(agent)


def refusal(agent: str, place: dict[str, Any]) -> AgentOverrideError | None:
    """Why *agent* may not have this override, whatever this hub can reach right now."""
    from . import managed_agents
    from .llm.hybrid_router import CLOUD_ONLY_AGENTS, LOCAL_ONLY_AGENTS, registry_policy
    from .session_runtime import LOCAL_PROVIDERS, ollamas_cloud

    if place.get("enabled") is False and agent == ALWAYS_ON:
        return AgentOverrideError(f"{agent} cannot be turned off: every turn no other agent takes "
                                  "goes to him", "protected")
    choice = place.get("model")
    if choice is None:
        return None
    name = choice["model"]
    local = choice["provider"] in LOCAL_PROVIDERS
    if agent == "howard":
        return AgentOverrideError("howard always works with his own local model", "model_not_approved")
    away = not local or ollamas_cloud(None, choice["provider"], name)
    if away and (agent in LOCAL_ONLY_AGENTS or registry_policy(agent) == "local"):
        return AgentOverrideError(f"{agent} works only on this machine, so {choice['provider']}:{name} "
                                  "is not approved for this agent", "model_not_approved")
    if local and agent in CLOUD_ONLY_AGENTS:
        return AgentOverrideError(f"{agent} answers only through a cloud model, so {choice['provider']}:"
                                  f"{name} is not approved for this agent", "model_not_approved")
    approved = approved_models(agent)
    sent = name.removeprefix("google/") if choice["provider"] == "gemini" else name
    if approved and sent not in approved:
        pins, source = managed_agents.pins(agent)
        by = f"set by your administrator in {source}" if "approved_models" in pins else "agents.yaml"
        return AgentOverrideError(f"{sent} is not on the approved models of {agent} ({by}): "
                                  + ", ".join(approved), "model_not_approved", approved=approved)
    return None


def _all_places(table: dict[str, dict[str, Any]]):
    for agent, entry in table.items():
        yield agent, entry
        for name, place in entry["channels"].items():
            if name == "heartbeat" and "model" in place:
                raise AgentOverrideError(f"{agent}: a heartbeat runs skills, so it takes no model")
            yield agent, place


def configuration_problem(value: object) -> str | None:
    """Every settings write's check of ``llm.agent_overrides``."""
    try:
        for agent, place in _all_places(parse(value)):
            if problem := refusal(agent, place):
                raise problem
    except AgentOverrideError as exc:
        return f"{KEY}: {exc}"
    return None


# ── what is in force ─────────────────────────────────────────────────────────


def _raw(owner: Any) -> object:
    """The table as *owner* (the hub, or its model router) holds it now; {} before any
    settings are loaded."""
    from .llm.hybrid_router import HybridRouter

    if isinstance(owner, HybridRouter):
        return getattr(owner, "agent_overrides", None)
    if not isinstance(getattr(owner, "_runtime_settings", None), dict):
        return {}
    return owner.get_setting(SETTING, {})


def table_of(owner: Any) -> dict[str, dict[str, Any]] | None:
    """The parsed table; None when it cannot be read."""
    try:
        return parse(_raw(owner))
    except AgentOverrideError:
        return None


def switch(owner: Any, agent: str, surface: str = "") -> tuple[bool, str]:
    """``(is *agent* on at *surface*, who says so)``: ``agent_channel``, ``agent``,
    ``default``, or ``invalid`` for a table that cannot be read."""
    if agent == ALWAYS_ON:
        return True, "default"
    table = table_of(owner)
    if table is None:
        return False, "invalid"
    entry = table.get(agent) or {"channels": {}}
    place = entry["channels"].get(surface, {})
    if "enabled" in place:
        return place["enabled"], "agent_channel"
    if "enabled" in entry:
        return entry["enabled"], "agent"
    return True, "default"


def is_on(owner: Any, agent: str, surface: str = "") -> bool:
    return switch(owner, agent, surface)[0]


def model_of(owner: Any, agent: str, surface: str = "") -> tuple[dict[str, str] | None, str]:
    """``(the {provider, model} this agent is set to, its source)``."""
    entry = (table_of(owner) or {}).get(agent)
    if not entry:
        return None, ""
    if choice := entry["channels"].get(surface, {}).get("model"):
        return choice, "agent_channel"
    return (entry["model"], "agent") if "model" in entry else (None, "")


def off_reply(agent: str, surface: str, source: str) -> str:
    """What a turn that names an agent that is off is answered with (``BACKEND_FAILURE_PREFIXES``:
    a caller that asks whether the turn ran is told it did not)."""
    if source == "invalid":
        return f"⚠️ Nothing was sent: {INVALID}"
    where = f" on {surface}" if source == "agent_channel" else ""
    flag = f" --surface {surface}" if source == "agent_channel" else ""
    return (f"⚠️ Nothing was sent: {agent} is turned off{where}. Turn it on in Agents → {agent} → "
            f"Settings, or with `nerva agents config {agent}{flag} --enable`.")


def refusal_here(owner: Any, agent: str, surface: str) -> str | None:
    """The reply to a turn that names *agent* where it is off, or None when it is on."""
    on, source = switch(owner, agent, surface)
    return None if on else off_reply(agent, surface, source)


def narrow(orch: Any, intent: Any, surface: str) -> tuple[Any, str | None]:
    """``(intent, refusal)``: the routed *intent* without the agents that are off here."""
    from . import session_runtime
    from .llm.hybrid_router import LOCAL_ONLY_AGENTS, registry_policy
    from .router import Intent

    wanted = list(intent.target_agents or [])
    on = [agent for agent in wanted if is_on(orch, agent, surface)]
    if len(on) == len(wanted):
        return intent, None
    if intent.context.get("source") == "wake_word":
        return intent, refusal_here(orch, wanted[0], surface)
    if on:
        return Intent(on, is_general=intent.is_general, context=intent.context,
                      confidence=intent.confidence), None
    private = [agent for agent in wanted
               if agent in LOCAL_ONLY_AGENTS or registry_policy(agent) == "local"]
    if private:
        session_runtime.hold_local(
            f"this message is for {private[0]} by its topic, who works only on this machine and is "
            "turned off here, so no cloud model may answer it. Turn the agent on in Agents → "
            f"{private[0]} → Settings, or load a local model")
    return Intent([ALWAYS_ON], is_general=True, context={"source": "general"}, confidence=0.0), None


def check_on(owner: Any, agent: str, surface: str) -> None:
    """The last check before a model is given to *agent*."""
    if refused := refusal_here(owner, agent, surface):
        from .llm.hybrid_router import RuntimeChoiceRefused

        raise RuntimeChoiceRefused(refused)


# ── a change ─────────────────────────────────────────────────────────────────


def changed(raw: object, agent: str, surface: str, changes: dict[str, Any]) -> dict[str, Any]:
    """*raw* with *changes* made for *agent* (on *surface*, or everywhere for ``""``). A None
    value removes the override, so the wider value is inherited again."""
    try:
        parse(raw)
    except AgentOverrideError as exc:            # never build on a table that cannot be read
        raise AgentOverrideError(f"{SETTING} is not valid ({exc}). Correct it in Admin → Settings, or clear "
                                 f"it with `nerva config unset {SETTING}`.", "settings_damaged") from exc
    table = copy.deepcopy(raw) if isinstance(raw, dict) else {}
    entry = table.setdefault(agent, {})
    place = entry.setdefault("channels", {}).setdefault(surface, {}) if surface else entry
    for name, value in changes.items():
        if name == "model":
            place.pop("model", None)
            place.pop("provider", None)
            if value is not None:
                place.update(value)
        elif value is None:
            place.pop(name, None)
        else:
            place[name] = value
    channels = {name: row for name, row in entry.pop("channels", {}).items() if row}
    if channels:
        entry["channels"] = channels
    if not entry:
        del table[agent]
    if problem := configuration_problem(table):
        _raise(table, problem)
    return table


def _raise(table: dict[str, Any], problem: str) -> None:
    for agent, place in _all_places(parse(table)):
        if exc := refusal(agent, place):
            raise exc
    raise AgentOverrideError(problem)


def save(agent: str, surface: str, changes: dict[str, Any]) -> dict[str, Any]:
    """Read the stored table, make the change and write it back. The caller holds the
    settings-write lock (``autonomy.mode.locked_settings_write``), so two changes at once
    both land."""
    from . import settings_db

    table = changed(settings_db.get_value(CATEGORY, KEY, {}), agent, surface, changes)
    settings_db.put_category(CATEGORY, {KEY: table})
    return table


# ── the view: every surface, and where each value comes from ─────────────────


def surfaces(orch: Any) -> dict[str, str]:
    """Every surface with a name to show: the known ones, the channels this hub runs, and
    any the owner's settings name."""
    from .session_runtime import CHANNEL_SETTING, _setting

    named = dict(SURFACES)
    extra = set(getattr(orch, "channels", None) or {})
    choices = _setting(orch, CHANNEL_SETTING, {})
    extra |= {str(key).partition(":")[0] for key in choices} if isinstance(choices, dict) else set()
    for entry in (table_of(orch) or {}).values():
        extra |= set(entry["channels"])
    return {**named, **{name: name for name in sorted(extra) if name not in named}}


def _model_row(orch: Any, agent: str, surface: str) -> dict[str, Any]:
    """The model a new conversation with *agent* here would run on. Nothing is sent."""
    from contextlib import nullcontext

    from . import session_runtime as runtime
    from .llm.hybrid_router import LocalBackendUnavailableError

    row: dict[str, Any] = {"model": None, "chosen": None, "model_source": None, "route": None,
                           "leaves_machine": None, "problem": None}
    if surface == "heartbeat":
        return row
    router = getattr(orch, "llm_router", None)
    look = (nullcontext() if surface in UNATTENDED or not surface
            else runtime.peek(orch, channel=surface, session=None))
    with runtime.surface_scope(surface), look:
        choice = runtime.choice_for(router, agent)
        row.update(chosen=choice.label if choice else None,
                   model_source=choice.model_source if choice else "policy")
        if not is_on(orch, agent, surface):
            return row
        try:
            _backend, model, route = router.preview_backend(agent, "")
            row.update(model=model, route=route, leaves_machine=not route.startswith(("local", "ollama")))
        except LocalBackendUnavailableError as exc:
            row["problem"] = exc.public_reply
        except PermissionError:
            row["problem"] = "The model this agent would use is not on its approved list."
        except Exception:  # noqa: BLE001 — a router with nothing set up; the view still lists the rest
            row["problem"] = "No model is available for this agent."
    return row


def view(orch: Any, agent: str) -> dict[str, Any]:
    """What *agent* runs with on every surface: each value, who set it (``*_source``; the
    words are ``session_runtime.SOURCES``) and whether it is the row's own or inherited."""
    from . import managed_agents
    from .session_runtime import SOURCES

    pinned, pinned_in = managed_agents.pins(agent)
    table = table_of(orch)
    entry = (table or {}).get(agent) or {"channels": {}}
    everywhere = {name: value for name, value in entry.items() if name != "channels"}

    def label(place: dict[str, Any]) -> str | None:
        choice = place.get("model")
        return f"{choice['provider']}:{choice['model']}" if choice else None

    rows = []
    for name, title in surfaces(orch).items():
        place = entry["channels"].get(name, {})
        on, source = switch(orch, agent, name)
        model = _model_row(orch, agent, name)
        rows.append({"surface": name, "title": title, "enabled": on, "enabled_source": source,
                     "enabled_inherited": source != "agent_channel",
                     "own": {"model": label(place), "enabled": place.get("enabled")},
                     **model, "model_inherited": model["model_source"] != "agent_channel",
                     "takes_model": name != "heartbeat"})
    return {"agent": agent, "setting": SETTING, "always_on": agent == ALWAYS_ON,
            "problem": INVALID if table is None else None,
            "own": {"model": label(everywhere), "enabled": everywhere.get("enabled"),
                    "role": everywhere.get("role"), "tier": everywhere.get("tier")},
            "approved_models": approved_models(agent), "surfaces": rows,
            "managed": {"fields": pinned, "source": pinned_in} if pinned else None,
            "sources": {**SOURCES, "default": "on unless turned off", "invalid": "the setting is damaged"}}


def display(orch: Any, surface: str) -> dict[str, dict[str, Any]]:
    """Each loaded agent's saved settings on *surface*, for a list of agents: ``role`` and
    ``tier``, ``enabled`` and ``model``; only what is set."""
    rows: dict[str, dict[str, Any]] = {}
    table = table_of(orch)
    if table == {}:
        return rows
    for agent in getattr(orch, "agents", None) or {}:
        row = {name: value for name, value in ((table or {}).get(agent) or {}).items() if name in ("role", "tier")}
        on, source = switch(orch, agent, surface)
        if source != "default":
            row["enabled"] = on
        choice, _source = model_of(orch, agent, surface)
        if choice:
            row["model"] = f"{choice['provider']}:{choice['model']}"
        if row:
            rows[agent] = row
    return rows


def summary(orch: Any, surface: str) -> list[str]:
    """One line for each agent whose settings differ from the default here (``/model``)."""
    table = table_of(orch)
    if table is None:
        return [INVALID]
    lines = []
    for agent in sorted(table):
        if agent not in (getattr(orch, "agents", None) or {}):
            continue
        parts = []
        choice, source = model_of(orch, agent, surface)
        if choice:
            parts.append(f"{choice['provider']}:{choice['model']}"
                         + (f" on {surface} only" if source == "agent_channel" else ""))
        on, source = switch(orch, agent, surface)
        if not on:
            parts.append("off" + (f" on {surface}" if source == "agent_channel" else ""))
        if parts:
            lines.append(f"{agent}: {', '.join(parts)}")
    return lines


__all__ = ["ALWAYS_ON", "AgentOverrideError", "CATEGORY", "INVALID", "KEY", "SETTING", "SURFACES", "TIERS",
           "approved_models", "changed", "check_on", "configuration_problem", "display", "is_on", "model_of",
           "narrow", "off_reply", "parse", "refusal", "refusal_here", "save", "summary", "surfaces", "switch", "table_of", "view"]
