"""H477: which tool groups and skills this hub has, for a program that asks before it starts.

``GET /v1/toolsets`` and ``GET /v1/skills`` answer for one caller and one agent. The caller is who
the credential makes the speaker of a turn, so the answer is what the next turn of that caller is
offered: it is asked of the tool runtime and the skill catalog themselves
(``AgentToolRuntime._resolve_offer``, ``SkillLoader.indexed_skills``, the rows of the prompt's index).
There is no second rule to keep in step, and no list that is written down anywhere: every row comes
from what is registered at this moment.

- The owner sees every tool that the tool server has for an owner's turn, each in at least one
  group, with the reason when a turn is not offered it. One that is not set up on this hub (its
  registration says it is not ``visible``) is named by its group as missing.
- Anybody else sees only what their own turn is offered. That something else exists is the owner's
  to know, and so are the names and words of the owner's own groups and of a connected server.

Reading changes nothing: what the look binds ends with its task.
"""
from __future__ import annotations

import asyncio
import fnmatch
from dataclasses import dataclass
from typing import Any

from .commands import Principal

DESCRIPTION_CHARS = 200
MAX_SKILLS = 500
MAX_COMMANDS = 4 * MAX_SKILLS
_NO_LOOP = "switched_off:llm.tool_loop_enabled"


@dataclass(frozen=True)
class Caller:
    """Who a turn of this credential is spoken by, and where it comes from."""

    principal: Principal
    origin: str


def of_request(principal: Principal) -> Caller:
    """The caller of ``/chat`` with this hub sign-in."""
    from .action_origin import DEFAULT_ACTION_ORIGIN

    return Caller(principal, DEFAULT_ACTION_ORIGIN)


def of_key(key: Any) -> Caller:
    """The caller of the OpenAI-compatible API with *key* (``openai_api.turn``)."""
    from .action_origin import DEFAULT_ACTION_ORIGIN, INBOUND_ACTION_ORIGIN
    from .openai_api.turn import speaker_for

    speaker = speaker_for(key)
    return Caller(Principal(channel=speaker.channel, sender=speaker.sender, admin=speaker.admin),
                  INBOUND_ACTION_ORIGIN if speaker.inbound else DEFAULT_ACTION_ORIGIN)


@dataclass
class _Look:
    scope: dict
    owner: bool
    loop: bool
    registered: list[dict]
    offered: set[str]
    reasons: dict[str, str]


async def _look(orch: Any, caller: Caller, agent: str) -> _Look:
    """Bind the caller as a turn of theirs does, and ask the runtime what that turn is offered."""
    from .action_origin import bind_action_origin
    from .inspector import _sync_offer
    from .orchestrator import _session_is_shared, bind_turn_principal
    from .tool_profiles import PRINCIPAL_OWNER, classify_turn

    bind_turn_principal(caller.principal)
    bind_action_origin(caller.origin)
    _session_is_shared.set(False)           # a program speaks in a conversation of its own
    posture = classify_turn(caller.principal, caller.origin)
    await _sync_offer(orch)                 # a server that came or went since the last turn
    server, runtime = getattr(orch, "tool_rpc", None), getattr(orch, "agent_tool_runtime", None)
    # The static text: what a tool says live names the owner's rooms, speakers and machines.
    registered = server.tools(live=False) if server is not None else []
    loop = orch.get_setting("llm.tool_loop_enabled", False) is True
    reasons: dict[str, str] = {}
    offered = ({str(row.get("name") or "") for row in runtime._resolve_offer(agent, reasons=reasons)}
               if runtime is not None else set())
    if not loop:                            # then the model is given no tool at all
        reasons = {**dict.fromkeys(offered, _NO_LOOP), **reasons}
        offered = set()
    return _Look({"agent": agent, "surface": posture.surface, "principal": posture.principal,
                  "channel": posture.channel}, posture.principal == PRINCIPAL_OWNER, loop, registered, offered, reasons)


def _line(text: Any) -> str:
    return " ".join(str(text or "").split())[:DESCRIPTION_CHARS]


def _groups(orch: Any, server: Any, names: list[str], *, owner: bool) -> list[dict]:
    """``{id, source, description, wanted, members}``: *wanted* is what the group is defined as,
    *members* which of *names* it holds. Together the groups hold all of *names*. The groups
    that the owner made are the *owner*'s to read."""
    from .job_toolsets import CATALOG
    from .tool_profiles import (
        MCP_TOOL_PREFIX,
        ToolsetError,
        custom_toolsets,
        resolve_toolset,
    )
    from .toolset_config import about

    have, out = set(names), []
    for ident, members in CATALOG.items():
        out.append({"id": ident, "source": "builtin", "description": about(ident).about, "wanted": list(members),
                    "members": [name for name in members if name in have]})
    custom = custom_toolsets(orch.get_setting) if owner else {}
    for ident, spec in custom.items():
        try:
            patterns = resolve_toolset(ident, custom)
        except ToolsetError:
            continue
        exact = [item for item in patterns if not set("*?[") & set(item)]
        out.append({"id": ident, "source": "custom", "description": _line(spec["description"]), "wanted": exact,
                    "members": [name for name in names if any(fnmatch.fnmatchcase(name, item) for item in patterns)]})
    servers: dict[str, list[str]] = {}
    for name in names:
        if name.startswith(MCP_TOOL_PREFIX):
            target = server.mcp_target(name)
            servers.setdefault(target[0] if target else name[len(MCP_TOOL_PREFIX):].partition("__")[0], []).append(name)
    for ident, members in sorted(servers.items()):
        out.append({"id": f"mcp:{ident}", "source": "mcp", "description": f"Tools of the connected server {ident}.",
                    "wanted": members, "members": members})
    placed = {name for group in out for name in group["members"]}
    if rest := [name for name in names if name not in placed]:
        out.append({"id": "other", "source": "builtin", "description": "Registered tools that are in no group.",
                    "wanted": rest, "members": rest})
    return out


async def toolsets(orch: Any, caller: Caller, agent: str) -> dict:
    """The body of ``GET /v1/toolsets`` for one caller and agent."""
    return await asyncio.create_task(_toolsets(orch, caller, agent))


async def _toolsets(orch: Any, caller: Caller, agent: str) -> dict:
    from .tool_profiles import MCP_TOOL_PREFIX, withheld_feedback

    look = await _look(orch, caller, agent)
    rows = {str(row["name"]): row for row in look.registered}

    def tool(name: str) -> dict:
        row, offered = rows[name], name in look.offered
        # What a server says of its own tools is somebody else's text; only the owner reads it here.
        theirs = name.startswith(MCP_TOOL_PREFIX)
        out = {"name": name, "description": "" if theirs and not look.owner else _line(row.get("description")),
               "gated": bool(row.get("gated"))}
        if look.owner:
            out["offered"] = offered
            if not offered:
                code = look.reasons.get(name, "unavailable")
                out |= {"withheld": code, "why": withheld_feedback(code)}
            if theirs:
                out["untrusted_description"] = True
        return out

    data = []
    names = sorted(rows) if look.owner else sorted(look.offered & rows.keys())
    for group in _groups(orch, getattr(orch, "tool_rpc", None), names, owner=look.owner):
        members = group["members"]
        if not members and not look.owner:
            continue
        row = {"id": group["id"], "object": "toolset", "source": group["source"], "description": group["description"],
               "enabled": any(name in look.offered for name in members), "tools": [tool(name) for name in members]}
        if look.owner:
            missing = [name for name in group["wanted"] if name not in rows]
            row |= {"available": bool(members) and not missing, "missing": missing}
        data.append(row)
    return {"object": "list", "schema": 1, "scope": look.scope, "tools_enabled": look.loop, "data": data}


async def skills(orch: Any, caller: Caller, agent: str) -> dict:
    """The body of ``GET /v1/skills``: the skills open to a turn of this caller, those with no
    command included. The prompt itself names the first 40."""
    return await asyncio.create_task(_skills(orch, caller, agent))


async def _skills(orch: Any, caller: Caller, agent: str) -> dict:
    from .skills import project_skills, visibility

    look = await _look(orch, caller, agent)
    loader = project_skills.turn_view(getattr(orch, "skills", None))
    shown: list[dict] = []
    commands: dict[str, list[dict]] = {}
    if callable(getattr(loader, "indexed_skills", None)):
        token = visibility.bind_offer(look.offered)
        try:
            shown = await asyncio.to_thread(loader.indexed_skills, agent, limit=MAX_SKILLS + 1,
                                            description_chars=DESCRIPTION_CHARS)
            for row in await asyncio.to_thread(loader.prompt_catalog, agent, limit=MAX_COMMANDS,
                                               description_chars=DESCRIPTION_CHARS):
                commands.setdefault(row["skill"], []).append(
                    {"command": row["command"], "description": row["description"]})
        finally:
            visibility.reset_offer(token)
    data = [{"id": row["skill"], "object": "skill", "description": row["description"],
             "commands": commands.get(row["skill"], [])} for row in shown[:MAX_SKILLS]]
    return {"object": "list", "schema": 1, "scope": look.scope,
            "in_prompt": bool(orch.get_setting("llm.skills_in_prompt", True)),
            "truncated": len(shown) > MAX_SKILLS, "data": data}
