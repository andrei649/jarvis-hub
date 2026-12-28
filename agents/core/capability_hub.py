"""capability_hub.py — what each installed skill and tool group may do, and for whom (H204).

The Console's Skills page switches a skill or a tool group on and off, and shows beside the
switch what it reaches: the tools it is made of or needs, the provider that serves them, and
for each agent whether a turn is offered it and, if not, why.

Nothing here decides anything. The switches are ``skills.switches`` (off at once, on by an
approval, ``skills.switch_approval``). Who is offered what is asked of the code a turn runs, as
the Inspector does (H227): the tool runtime's own resolution and the skill catalog's own gate,
under the principal and the origin of the chosen view. A page that disagreed with the next
turn would be worse than none, so there is no second rule to keep in step.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from . import job_toolsets, toolset_config
from .skills import switches

logger = logging.getLogger("jarvis.capability_hub")

UNUSED_DAYS = 30
_NO_LOOP = "switched_off:llm.tool_loop_enabled"
#: Why the skill catalog leaves a skill out for an agent (``SkillLoader.catalog_gate``).
_GATES = {
    "sandboxed": "it waits for your review, or its code runs only in the sandbox",
    "untrusted": "its signature does not match its files",
    "environment": "it is for another kind of host",
    "channel": "it says that it is not for this channel",
}


# ── what a row is made of ────────────────────────────────────────────────────


def _group_of(tool: str) -> str:
    return next((group for group, names in job_toolsets.CATALOG.items() if tool in names), "")


def needed_tools(skill: Any) -> list[list[str]]:
    """The tools a skill asks for in its header. One of each list is enough."""
    from .skills import visibility

    wanted = [[tool] for tool in visibility._names(skill, "requires_tools")]
    wanted += [list(visibility.TOOLSETS.get(name, ())) or [name]
               for name in visibility._names(skill, "requires_toolsets")]
    return [list(group) for group in dict.fromkeys(tuple(group) for group in wanted)]


def _toolset_scopes(off: dict | None, group: str) -> dict:
    if off is None:
        return {"enabled": None, "off_everywhere": None, "off_for": []}
    everywhere = group in off.get(switches.EVERY_AGENT, [])
    return {"enabled": not everywhere, "off_everywhere": everywhere,
            "off_for": sorted(agent for agent, ids in off.items() if agent != switches.EVERY_AGENT and group in ids)}


def toolset_switches() -> dict | None:
    """The stored toolset switches, or None when they cannot be read (never "all on")."""
    from .settings_db import get_value

    try:
        switches.strict_state()                # the store is whole: no switch row is missing
        value = get_value(switches.CATEGORY, switches.TOOLSET_KEY, None)
        return value if switches.toolset_map_problem(value) is None else None
    except Exception:
        logger.warning("the toolset switches could not be read", exc_info=True)
        return None


def toolset_rows(server: Any) -> dict:
    """The toolsets grid with, for each, where it is switched off."""
    off = toolset_switches()
    return {"toolsets": [{**row, **_toolset_scopes(off, row["id"])} for row in toolset_config.grid(server)],
            "switches_readable": off is not None}


# ── skills nobody uses ───────────────────────────────────────────────────────


def _on_somewhere(skill: Any, off: set[str]) -> bool:
    return not switches.is_essential(skill) and skill.name.casefold() not in off


def unused_skills(orch: Any, days: int = UNUSED_DAYS, *, now: datetime | None = None) -> set[str] | None:
    """The skills that are on, are not pinned and were neither run nor opened in *days* days;
    None when that cannot be told. An essential skill is never among them, and neither is one
    that came to this hub within that time: it had no chance yet."""
    from .skills.usage import _parse_iso, latest_activity_at

    usage = getattr(orch, "skill_usage", None)
    loaded = getattr(getattr(orch, "skills", None), "skills", None)
    if not callable(getattr(usage, "get", None)) or not isinstance(loaded, dict):
        return None
    since = (now or datetime.now(UTC)) - timedelta(days=days)
    try:
        off = {name.casefold() for name in switches.state()[switches.GLOBAL_KEY]}
        out = set()
        for skill in list(loaded.values()):
            record = usage.get(skill.name)
            if not isinstance(record, dict) or record.get("pinned") or not _on_somewhere(skill, off):
                continue                       # with no record nothing is known of its use
            seen = max(filter(None, (latest_activity_at(record), _parse_iso(record.get("created_at")))), default=None)
            if seen is not None and seen < since:
                out.add(skill.name)
        return out
    except Exception:
        logger.warning("which skills are unused could not be read", exc_info=True)
        return None


def overview(orch: Any, days: int = UNUSED_DAYS) -> dict:
    """What the page needs besides the two lists: what waits for a yes, and what nobody uses."""
    from .skills import switch_approval

    try:
        waiting = switch_approval.waiting(orch)
    except Exception:
        logger.warning("the switches that wait for approval could not be read", exc_info=True)
        waiting = None
    unused = unused_skills(orch, days)
    agents = getattr(orch, "agents", None) or {}
    return {"waiting": waiting, "unused_days": days, "unused": None if unused is None else sorted(unused, key=str.casefold),
            "tool_loop": _setting(orch, "llm.tool_loop_enabled", False) is True,
            "skills_in_prompt": bool(_setting(orch, "llm.skills_in_prompt", True)),
            "profile": _profile(), "agents": [_agent(orch, agent_id) for agent_id in agents]}


def _profile() -> str:
    from .paths import profile_name

    return profile_name() or "default"


def _setting(orch: Any, key: str, default: Any) -> Any:
    getter = getattr(orch, "get_setting", None)
    return getter(key, default) if callable(getter) else default


def _agent(orch: Any, agent_id: str) -> dict:
    from .llm.hybrid_router import LOCAL_ONLY_AGENTS

    config = (getattr(getattr(orch, "config", None), "agents", None) or {}).get(agent_id)
    return {"id": agent_id, "name": str(getattr(config, "name", "") or agent_id),
            "local_only": agent_id in LOCAL_ONLY_AGENTS}


# ── the provider behind it ───────────────────────────────────────────────────


def _providers(kind: str) -> list[dict]:
    """The services that can serve a group, from the Integrations list; no key and no request."""
    from . import integrations_catalog

    if not kind:
        return []
    listing = integrations_catalog.listing()
    rows = [{"id": row["id"], "name": row["display_name"], "host": row["facts"]["host"],
             "set_up": bool(row["key"]["set"]), "in_use": row["status"] == "active", "problem": row["problem"]}
            for row in listing["integrations"] if row["kind"] == kind]
    answers = listing["search"]["answers"] if kind == integrations_catalog.KIND_SEARCH else ""
    if answers and not any(row["in_use"] for row in rows):     # one that takes no key has no card there
        rows.insert(0, {"id": None, "name": answers, "host": "", "set_up": True, "in_use": True, "problem": ""})
    return rows


def _served(orch: Any, groups: list[str], tools: set[str]) -> dict:
    """Who does the work behind *groups*, and what is still to be set up for *tools*."""
    from . import inspector, tool_setup

    rows = []
    for group in groups:
        about = toolset_config.about(group)
        rows.append({"toolset": group, "label": about.label or group, "served_by": about.served_by,
                     "providers": _providers(about.providers)})
    needs = {**inspector._setup_notes(orch, tools), **tool_setup.provider_notes(orch, tools)}
    return {"provider": rows, "needs": [{"tool": tool, "text": text} for tool, text in sorted(needs.items())]}


# ── who is offered it ────────────────────────────────────────────────────────


async def scope(orch: Any, kind: str, name: str, view: str) -> dict:
    """The scope of one row under *view* (the Inspector's views). ``LookupError`` for a row
    this hub does not have, ``ValueError`` for a view it does not know."""
    from .inspector import view_binding

    view_binding(view)
    # A task of its own, as the Inspector's: what the look binds ends with it.
    return await asyncio.create_task(_scope(orch, kind, name, view))


async def _scope(orch: Any, kind: str, name: str, view: str) -> dict:
    from .action_origin import bind_action_origin
    from .inspector import _sync_offer, view_binding
    from .orchestrator import bind_turn_principal

    principal, origin = view_binding(view)
    bind_turn_principal(principal)
    bind_action_origin(origin)
    await _sync_offer(orch)
    look = _toolset_scope if kind == "toolset" else _skill_scope
    # The offer is resolved where a turn resolves it, on the event loop; the rest reads files.
    offers = await _offers(orch)
    return {"kind": kind, "view": view, **await asyncio.to_thread(look, orch, name, offers)}


async def _offers(orch: Any) -> list[tuple[dict, set[str], dict[str, str] | None]]:
    """For each agent: the tools its next turn is offered, and why each other one is not (None:
    that could not be told). With the tool loop off the model is offered none."""
    runtime = getattr(orch, "agent_tool_runtime", None)
    loop = _setting(orch, "llm.tool_loop_enabled", False) is True
    out = []
    for agent_id in list(getattr(orch, "agents", None) or {}):
        reasons: dict[str, str] | None = {}
        offered: set[str] = set()
        if runtime is not None:
            try:
                offered = {str(row.get("name") or "") for row in runtime._resolve_offer(agent_id, reasons=reasons)}
            except Exception:
                logger.warning("the offer of one agent could not be resolved", exc_info=True)
                reasons = None
        if not loop:
            reasons = {**dict.fromkeys(offered, _NO_LOOP), **(reasons or {})}
            offered = set()
        out.append((_agent(orch, agent_id), offered, reasons))
        await asyncio.sleep(0)
    return out


def _why(tool: str, registered: set[str], reasons: dict[str, str] | None) -> str:
    from .tool_profiles import withheld_feedback

    if tool not in registered:
        return withheld_feedback("not_registered")
    return withheld_feedback((reasons or {}).get(tool, "unavailable"))


def _registered(orch: Any) -> dict[str, bool]:
    server = getattr(orch, "tool_rpc", None)
    return {str(row["name"]): bool(row.get("gated")) for row in server.tools()} if server is not None else {}


def _toolset_scope(orch: Any, group: str, offers: list) -> dict:
    if group not in job_toolsets.CATALOG:
        raise LookupError(group)
    registered = _registered(orch)
    names = job_toolsets.CATALOG[group]
    rows = []
    for agent, offered, reasons in offers:
        missing = [name for name in names if name not in offered]
        rows.append({**agent, "offered": "all" if not missing else "none" if len(missing) == len(names) else "some",
                     "reasons": _grouped([(name, _why(name, set(registered), reasons)) for name in missing])})
    return {"name": group, **_toolset_scopes(toolset_switches(), group),
            "tools": [{"name": name, "available": name in registered, "approval": registered.get(name, False)}
                      for name in names],
            **_served(orch, [group], set(names) & set(registered)), "agents": rows}


def _grouped(pairs: list[tuple[str, str]]) -> list[dict]:
    """``{why, tools}`` once for each reason, in the order the tools have."""
    by_reason: dict[str, list[str]] = {}
    for tool, why in pairs:
        by_reason.setdefault(why, []).append(tool)
    return [{"why": why, "tools": tools} for why, tools in by_reason.items()]


def _skill_scope(orch: Any, name: str, offers: list) -> dict:
    from .skills import project_skills, visibility
    from .skills.loader import _skill_category

    loader = project_skills.turn_view(getattr(orch, "skills", None))
    skill = (getattr(loader, "skills", None) or {}).get(name)
    if skill is None:
        raise LookupError(name)
    registered = _registered(orch)
    wanted = needed_tools(skill)
    tools = list(dict.fromkeys(tool for group in wanted for tool in group))
    switched = switches.state()
    rows = []
    for agent, offered, reasons in offers:
        token = visibility.bind_offer(offered)
        try:
            gate = loader.catalog_gate(skill, agent["id"], switches=switched)
            untold = "" if gate or "skills_list" in offered else _untold(orch, loader, skill, agent["id"])
        finally:
            visibility.reset_offer(token)
        said: list[dict] = []
        if gate == "tools":
            lacking = [group for group in wanted if not set(group) & offered]
            said = _grouped([(tool, _why(tool, set(registered), reasons)) for group in lacking for tool in group])
            said = said or [{"why": "it stands in for a tool that this agent has", "tools": []}]
        elif gate:
            said = [{"why": _gate_words(skill, gate, agent["id"], switched), "tools": []}]
        elif untold:
            said = [{"why": untold, "tools": []}]
        rows.append({**agent, "offered": "none" if gate or untold else "all", "reasons": said})
    key = skill.name.casefold()
    essential = switches.is_essential(skill)
    off = not essential and key in {n.casefold() for n in switched[switches.GLOBAL_KEY]}

    def scoped(row: str) -> list[str]:
        return [] if essential else sorted(who for who, names in switched.get(row, {}).items()
                                           if key in {n.casefold() for n in names})

    groups = list(dict.fromkeys(filter(None, map(_group_of, tools))))
    return {"name": skill.name, "category": _skill_category(skill), "essential": essential,
            "enabled": not off, "off_everywhere": off,
            "off_for": scoped(switches.AGENT_KEY), "off_on": scoped(switches.CHANNEL_KEY),
            "tools": [{"name": tool, "available": tool in registered, "approval": registered.get(tool, False)}
                      for tool in tools],
            **_served(orch, groups, set(tools) & set(registered)), "agents": rows}


def _untold(orch: Any, loader: Any, skill: Any, agent_id: str) -> str:
    """Why an agent that cannot look skills up with a tool is not told of one that no gate holds
    back, or "" when its prompt names it (``PromptBuilder.skills_prompt_context``)."""
    from .skills.loader import INDEX_NAMES_ONLY

    if not _setting(orch, "llm.skills_in_prompt", True):
        return ("the prompt names no skill (llm.skills_in_prompt is off) and this agent has no tool that lists them; "
                "a command you write still reaches it")
    if any(row["skill"] == skill.name for row in loader.prompt_catalog(agent_id)):
        return ""
    label = loader._index_label(skill)
    for line in loader.prompt_index(agent_id).split("\n"):
        head, names_only, names = line.partition(INDEX_NAMES_ONLY)
        rest = head.removeprefix(f"    - {label}")
        if label in names.split(", ") if names_only else rest != head and (not rest or rest.startswith((": ", " (commands: "))):
            return ""
    return "the prompt leaves it out: it names only so many skills, and none whose text reads like an order to the model"


def _gate_words(skill: Any, gate: str, agent_id: str, switched: dict) -> str:
    from .skills.visibility import readiness

    if gate == "disabled":
        where = switches.off_reason(skill, current=switched, agent=agent_id)
        return f"switched off {where}" if where != "switches unavailable" else "the switches could not be read"
    if gate == "agent":
        return f"its header names other agents: {', '.join(str(a)[:64] for a in skill.agents[:8])}"
    if gate == "unsupported":
        return readiness(skill)[1]
    return _GATES.get(gate, f"withheld ({gate})")


__all__ = ["UNUSED_DAYS", "needed_tools", "overview", "scope", "toolset_rows", "toolset_switches", "unused_skills"]
