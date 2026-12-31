"""H227 — "what can it do right now": one read-only answer for an agent and a principal.

Hermes shows it as a status line plus a session panel: the model and its state, the tools
the turn is offered, the skills the prompt names, the resolved system prompt and the MCP
servers. Nerva had the pieces apart — the raw ToolRPC registry, the MCP admin list,
``nerva prompt-size`` over files on disk — and nothing that answered *for this agent, on
this surface, for this principal*. :func:`build_inspector` does, from the code a turn runs:

- **status** — version, the backend and model the router serves, the local model's state
  (``project_llm_status``), the transcript budget ``llm.tool_loop_context_tokens``, whether
  the tool loop is on, safe mode;
- **tools** — the offer the tool runtime resolves for the agent under the view's principal
  (job toolset, posture, the agent's ``tools:`` list, the shared-session rule), not the
  registry; each row says whether it is gated and whether its output is fenced as
  untrusted. With the loop off the model is offered none of them: the rows are what the
  posture would offer once it is on, and ``loop_enabled`` says which is the case;
- **skills** — ``groups`` is the index the prompt carries, category by category, with a skill
  that has no command too; ``rows`` are the commands ``prompt_catalog`` names under that principal
  and that offer (a skill that needs a tool the turn lacks is not named);
- **mcp** — each server's transport, trust tier, transport-aware liveness, visible tools and
  the ones the model is offered (no endpoint, no command line: those can carry credentials);
- **system_prompt** — the agent's system prompt and the user part ``Agent.build_prompt``
  would send for an empty user turn: persona, agent context, the core-memory block, the
  runtime/language/grounding rails, the skills block. Per-turn material (history, plugin
  data, recall, a checkpoint) is not there, because there is no turn; ``tokens`` estimates
  what that fixed part costs every turn. Secrets are masked by the log redactor (nothing is
  shown if it cannot load) and the two texts together are capped at
  :data:`PROMPT_CAP_BYTES`.

**Views** name the five postures of ``tool_profiles``: the owner on the HUD (``owner``), a
guest on the HUD (``guest``), the owner and a stranger on an external channel
(``inbound-owner``, ``inbound`` — Telegram stands for every external channel, except one that
``llm.channel_tools`` gives a list of its own, H301), the owner in a group, where others read
the answer (``group-owner``, H278) and no human at all (``internal``: a job,
a heartbeat). **H030:** a human view may name the channel the look binds instead,
``<view>@<channel>`` (``inbound-owner@whatsapp``, ``inbound@email``, ``owner@voice``): the
offer is then that channel's, its own list in ``llm.channel_tools`` included. ``internal``
names no channel, and neither may a name no turn is bound with (``unknown``).

**Why a tool is withheld (H030).** The tools section gives each withheld tool the code of
the rule that kept it out (``tool_profiles.WITHHELD_REASONS``), recorded by the one
resolution that decides the offer (``AgentToolRuntime._resolve_offer`` with a ``reasons``
sink), so the two cannot disagree; ``setup`` says what an offered web, image, video or speech
tool still needs before it can answer, and ``setup_servers`` the same for the MCP servers the
turn could use (:mod:`agents.core.tool_setup`: no request, no server text). When that pass
cannot say why (its profile failed closed, or the recording failed), the offer stands as
resolved and ``reasons_error`` says so; no reason is made up.

**One conversation.** With a *session* every section is what the next message of that saved
conversation would find, resolved with the conversation bound as a turn binds it: its model,
personality and channel instructions, plan mode (``tools.plan_mode``, and ``refused`` on each
tool that would only be refused while it is on), the MCP servers an editor handed to it and none
of another's, the skills of the project it works in and the ones it has loaded (``skills.loaded``),
its project's convention files and its frozen core-memory block in the prompt, and how full its
context is (``status.context``, the context meter's own figures). Its history is counted there and
not printed. Without a view, a conversation is looked at through the door it belongs to
(:func:`session_view`); ``session`` in the payload names it.

**No side effects.** The tools section first runs the MCP sync every turn starts with, so a
server that came up or went down since the last turn is shown as the next turn will find it.
Nothing else is changed. The work runs in a task of its own, so the principal and origin it
binds — and the turn offer the runtime notes — end with it. The core-memory block is shown
without being frozen: it is rendered once per session and day and then kept for the prompt
cache, and a look must not be what fixes the day's snapshot.
"""
from __future__ import annotations

import asyncio
import fnmatch
import json
import logging
import re
from collections.abc import Awaitable, Callable, Iterable
from contextlib import contextmanager
from dataclasses import replace
from typing import Any

from agents.core.action_origin import (
    DEFAULT_ACTION_ORIGIN,
    INBOUND_ACTION_ORIGIN,
    bind_action_origin,
)
from agents.core.commands import Principal

logger = logging.getLogger("jarvis.inspector")

#: view → (the principal bound for the look, the action origin), in tool_profiles' order.
VIEWS: dict[str, tuple[Principal, str]] = {
    "owner": (Principal(channel="web", admin=True), DEFAULT_ACTION_ORIGIN),
    "guest": (Principal(channel="web", admin=False), DEFAULT_ACTION_ORIGIN),
    "inbound-owner": (Principal(channel="telegram", admin=True), INBOUND_ACTION_ORIGIN),
    # H278: the owner who mentions the bot in a group, where the others read the answer.
    "group-owner": (Principal(channel="telegram", admin=True, scope="group"), INBOUND_ACTION_ORIGIN),
    "inbound": (Principal(channel="telegram", admin=False), INBOUND_ACTION_ORIGIN),
    "internal": (Principal(), DEFAULT_ACTION_ORIGIN),
}
SECTIONS = ("status", "tools", "skills", "mcp", "system_prompt")
#: H030 — the views a channel may be named with (``<view>@<channel>``): a human in the turn.
CHANNEL_VIEWS = ("owner", "guest", "inbound-owner", "group-owner", "inbound")
CHANNEL_SEPARATOR = "@"
#: H030 — what an offered web tool needs before it can answer (see :func:`_setup_notes`).
WEB_PLUGIN_NOTE = ("the websearch plugin is not loaded on this hub, so web_search and "
                   "web_extract answer that they are unavailable")
SEARCH_BACKEND_NOTE = ("no search backend of yours is set up: add a search key (`nerva config "
                       "env --credentials` lists them) or choose one with JARVIS_WEB_BACKEND")
PROMPT_CAP_BYTES = 64 * 1024
DESCRIPTION_CHARS = 160
MAX_MCP_TOOL_NAMES = 50

Inventory = Callable[[], Awaitable[dict]]

_REDACTOR: Any = None


def _redactor():
    """The log redactor, loaded once; None when it cannot load (then no prompt is shown)."""
    global _REDACTOR
    if _REDACTOR is None:
        try:
            from agents.core.security.log_redaction import SecretRedactionFilter

            _REDACTOR = SecretRedactionFilter()
        except Exception:
            logger.warning("the secret redactor could not be loaded; the inspector shows no prompt",
                           exc_info=True)
            return None
    return _REDACTOR


def _wanted(sections: Iterable[str] | None) -> tuple[str, ...]:
    if sections is None:
        return SECTIONS
    asked = list(sections)
    unknown = [s for s in asked if s not in SECTIONS]
    if unknown:
        raise ValueError(f"unknown section: {', '.join(map(str, unknown))}")
    return tuple(s for s in SECTIONS if s in asked)


def view_binding(view: str) -> tuple[Principal, str]:
    """The principal a look under *view* binds and the action origin, as a real turn from
    that door binds them. ``<view>@<channel>`` (H030) binds *channel* in place of the
    view's own; raises ``ValueError`` for a view or a channel it cannot place."""
    from agents.core.tool_profiles import valid_channel

    if not isinstance(view, str):
        raise ValueError("unknown view")
    if view in VIEWS:
        return VIEWS[view]
    base, separator, channel = view.partition(CHANNEL_SEPARATOR)
    if not separator or base not in CHANNEL_VIEWS or not valid_channel(channel):
        raise ValueError(f"unknown view: {view[:80]}")
    principal, origin = VIEWS[base]
    return replace(principal, channel=channel), origin


def known_view(view: str) -> bool:
    """H030 — whether :func:`build_inspector` can answer for *view*."""
    try:
        view_binding(view)
    except ValueError:
        return False
    return True


def _setting(orch, key: str, default: Any) -> Any:
    getter = getattr(orch, "get_setting", None)
    if not callable(getter):
        return default
    try:
        return getter(key, default)
    except Exception:
        return default


class SessionUnreadable(RuntimeError):
    """The conversation exists and its next message would be refused; the text says why."""


def session_view(orch, session: str) -> str:
    """The view a saved conversation is looked at through when none is named: its channel's
    owner for a chat of a channel, the owner on the HUD for any other."""
    base = session
    moved = getattr(orch, "__dict__", {}).get("_channel_sessions")
    if not session.startswith("ch_") and isinstance(moved, dict):
        base = next((key for key, current in moved.items() if current == session), session)
    found = re.match(r"ch_([a-z0-9]+)_(?:sender|thread|client)_[0-9a-f]{20}\Z", str(base))
    view = f"inbound-owner{CHANNEL_SEPARATOR}{found.group(1)}" if found else "owner"
    return view if known_view(view) else "owner"


async def build_inspector(orch, agent_id: str, *, view: str | None = None,
                          sections: Iterable[str] | None = None,
                          inventory: Inventory | None = None, session: str | None = None) -> dict:
    """The inspector payload for *agent_id* as *view* sees it, in *session* when one is named (its
    id; the caller has checked that it exists).

    Raises ``ValueError`` for an unknown view or section, ``LookupError`` for an agent
    the orchestrator does not have and :class:`SessionUnreadable` for a conversation no message
    can go on in. *inventory* is the local-model inventory reader; the
    status section says ``unknown`` without one.
    """
    if view is None:
        view = session_view(orch, session) if session else "owner"
    view_binding(view)                  # raises ValueError for a view it cannot place
    wanted = _wanted(sections)
    agents = getattr(orch, "agents", None) or {}
    if agent_id not in agents:
        raise LookupError(agent_id)
    # A task of its own: what the look binds, and what the runtime notes while resolving the
    # offer, stay in the task's copy of the context.
    return await asyncio.create_task(_inspect(
        orch, agent_id, agents[agent_id], view, wanted, inventory, session))


async def _bind_session(orch, session: str) -> None:
    """Bind *session* for the rest of this task as its next turn would, and change nothing of it."""
    from agents.core import project_context
    from agents.core.orchestrator import _begin_project_context
    from agents.core.session_continuation import EDITOR_SESSION_CLOSED, ContinuationRefused
    from agents.core.skills import project_skills

    orch._resolve_session(session)
    project_context.bind()
    project_skills.bind_turn()
    try:
        await _begin_project_context(orch, looking=True)
    except ContinuationRefused as exc:
        why = ("The editor it belongs to is not connected, so no message can go on in it."
               if exc.reason == EDITOR_SESSION_CLOSED else "No message can go on in this conversation now.")
        raise SessionUnreadable(why) from exc


async def _inspect(orch, agent_id, agent, view, wanted, inventory, session) -> dict:
    """Runs as its own task (see build_inspector): the bindings end with it."""
    from agents.core.orchestrator import bind_turn_principal
    from agents.core.tool_profiles import classify_turn

    principal, origin = view_binding(view)
    bind_turn_principal(principal)
    bind_action_origin(origin)          # what a real turn from that door binds
    out: dict[str, Any] = {"agent": agent_id, "view": view, "posture": ""}
    from agents.core import session_runtime
    from agents.core.llm.request_context import session_scope

    if session:
        out["session"] = await asyncio.to_thread(_session_row, orch, session)
        await _bind_session(orch, session)
    # H076: the channel's own model and instructions, and the hub-wide choices. A look at no
    # conversation has none of one conversation's.
    with (session_scope(session),
          session_runtime.peek(orch, channel=principal.channel, session=session) as frame):
        posture = classify_turn(principal, origin)      # with the conversation bound, as its turn is
        out["posture"] = posture.key
        await _sections(orch, agent_id, agent, posture, wanted, inventory, frame, out, session)
    return out


def _session_row(orch, session: str) -> dict:
    read = getattr(getattr(orch, "checkpoints", None), "session_title", None)
    try:
        title = str((read(session) if callable(read) else {}).get("title") or "")
    except Exception:
        title = ""
    return {"id": session, "title": title[:200]}


async def _sections(orch, agent_id, agent, posture, wanted, inventory, frame, out,
                    session: str | None = None) -> None:
    for name in wanted:
        if name == "status":
            from agents.core.runtime_commands import effective

            out[name] = await _status(orch, inventory)
            out[name]["runtime"] = effective(orch, frame, session=session, agent=agent_id)
            if session:
                out[name]["context"] = await _context(orch, agent_id, session)
        elif name == "tools":
            await _sync_offer(orch)
            out[name] = _tools(orch, agent_id, posture)
            _plan_mode(orch, session, out[name])
        elif name == "skills":
            out[name] = _skills(orch, agent)
        elif name == "mcp":
            await _sync_offer(orch)
            out[name] = _mcp(orch, agent_id, session)
        else:
            with _as_its_turn(session, posture):
                out[name] = await _prompt(orch, agent_id, agent, session)


@contextmanager
def _as_its_turn(session: str | None, posture):
    """What a turn of a conversation binds besides the conversation, because its prompt speaks of
    it: that the owner can steer it, and that a reply on the HUD may carry files."""
    from agents.core.reply_attachments import offered
    from agents.core.steering import SteerChannel, steering_scope
    from agents.core.tool_profiles import PRINCIPAL_OWNER

    owner = bool(session) and posture.principal == PRINCIPAL_OWNER and bool(posture.channel)
    if not owner:
        yield
        return
    with steering_scope(SteerChannel("inspector")), offered(posture.channel == "web"):
        yield


async def _context(orch, agent_id: str, session: str) -> dict:
    """How full this conversation's context is, from the meter every other surface shows (H412)."""
    from agents.core.context_meter import MeterUnavailable, breakdown

    kept = getattr(getattr(orch, "memory", None), "conversation", None)
    if kept is not None and session not in kept.sessions and session not in getattr(kept, "evicted", ()):
        # Its messages are still in its file: a count now would say that there are none.
        return {"error": "nobody opened this conversation since the hub started; it is measured once it is open"}
    try:
        meter = await breakdown(orch, session, agent=agent_id)
    except MeterUnavailable as exc:
        return {"error": str(exc)}
    except Exception:
        logger.warning("the inspector could not measure a conversation", exc_info=True)
        return {"error": "unavailable"}
    turns = next((row.get("turns") for row in meter["categories"] if row["name"] == "history"), None)
    history = next((row["tokens"] for row in meter["categories"] if row["name"] == "history"), 0)
    return {"used": meter["used"], "window": meter["window"], "percent": meter["percent"],
            "history_tokens": history, "turns": turns, "estimated": True}


def _plan_mode(orch, session: str | None, tools: dict) -> None:
    """H668 — while a conversation is in plan mode the tools stay offered and most are refused at the
    door. Each such row says so, by the rule of that door."""
    if not session:
        return
    from agents.core.kernel.plan_mode import tool_denial

    declared = getattr(getattr(orch, "tool_rpc", None), "declared_effect", None)
    refused = 0
    for row in tools.get("offered") or []:
        try:
            effect = declared(row["name"]) if callable(declared) else None
            held = tool_denial(row["name"], gated=row["gated"], risk=effect[0] if effect else None,
                               session_id=session) is not None
        except Exception:
            held = True                             # the door refuses too when it cannot tell
        if held:
            row["refused"] = "plan_mode"
            refused += 1
    tools["plan_mode"] = refused > 0


# ── the sections ─────────────────────────────────────────────────────────────


async def _status(orch, inventory: Inventory | None) -> dict:
    from agents import __version__
    from agents.core import safe_mode
    from agents.core.llm.local_model_inventory import project_llm_status

    router = getattr(orch, "llm_router", None)
    state: dict[str, Any] = {"model_state": "unknown", "loaded_model": None}
    if inventory is not None:
        try:
            projected = project_llm_status(await inventory())
            state = {"model_state": projected.get("model_state") or "unknown",
                     "loaded_model": projected.get("loaded_model"), "loaded_on": projected.get("loaded_on")}
        except Exception:
            logger.debug("local model inventory unavailable for the inspector", exc_info=True)
    try:
        context_tokens = max(0, int(_setting(orch, "llm.tool_loop_context_tokens", 0) or 0))
    except (TypeError, ValueError):
        context_tokens = 0
    return {
        "version": __version__,
        "backend": getattr(router, "name", None) or "none",
        "model": getattr(router, "active_model", None),
        **state,
        "context_tokens": context_tokens,
        "tool_loop": _setting(orch, "llm.tool_loop_enabled", False) is True,
        "safe_mode": bool(safe_mode.enabled()),
    }


def _tool_row(tool: dict) -> dict:
    from agents.core.tool_search import estimate_rows_tokens

    description = " ".join(str(tool.get("description") or "").split())
    return {
        "name": str(tool.get("name") or ""),
        "gated": bool(tool.get("gated")),
        "untrusted_output": tool.get("untrusted_output") is True,
        "description": description[:DESCRIPTION_CHARS],
        "tokens": estimate_rows_tokens([tool]),     # H664: about what its definition costs a request
    }


def _channel_list(orch, channel: str) -> tuple[list[str] | None, str | None]:
    """H030 — the channel's own entries in ``llm.channel_tools`` (None: it has none), and
    ``"unreadable"`` when the table cannot be read (the resolver then offers nothing)."""
    from agents.core.tool_profiles import CHANNEL_TOOLS_SETTING, validate_channel_tools

    if not channel:
        return None, None
    try:
        getter = getattr(orch, "get_setting", None)
        table = validate_channel_tools(getter(CHANNEL_TOOLS_SETTING, {}) if callable(getter) else {})
    except Exception:
        return None, "unreadable"
    entries = table.get(channel)
    return (list(entries) if entries is not None else None), None


def _unmatched(orch, entries: list[str], registry: list[str]) -> list[str]:
    """H030 — the entries of a channel's list that reach no tool registered on this hub:
    a name the hub does not register (a switch or a backend is missing) or a toolset that
    cannot be resolved. They offer nothing, so the owner should hear about them."""
    from agents.core.tool_profiles import (
        TOOLSET_REF,
        ToolsetError,
        custom_toolsets,
        resolve_toolset,
    )

    getter = getattr(orch, "get_setting", None)
    custom = custom_toolsets(getter) if callable(getter) else {}
    out: list[str] = []
    for entry in entries:
        if entry.startswith(TOOLSET_REF):
            try:
                patterns: tuple[str, ...] = resolve_toolset(entry[len(TOOLSET_REF):], custom)
            except ToolsetError:
                out.append(entry)
                continue
        else:
            patterns = (entry,)
        if not any(fnmatch.fnmatchcase(name, pattern) for name in registry for pattern in patterns):
            out.append(entry)
    return out


def _setup_notes(orch, offered: Iterable[str]) -> dict[str, str]:
    """H030 — an offered web tool whose backend cannot answer, and what to set up."""
    names = set(offered) & {"web_search", "web_extract"}
    if not names:
        return {}
    plugin = (getattr(orch, "plugins", None) or {}).get("websearch")
    if plugin is None:
        return dict.fromkeys(sorted(names), WEB_PLUGIN_NOTE)
    notes: dict[str, str] = {}
    if "web_extract" in names and not (callable(getattr(plugin, "read_page", None))
                                       or callable(getattr(plugin, "fetch_page", None))):
        notes["web_extract"] = WEB_PLUGIN_NOTE
    if "web_search" in names:
        try:
            ready = callable(getattr(plugin, "available", None)) and plugin.available() is True
        except Exception:
            ready = False
        if not ready:
            notes["web_search"] = SEARCH_BACKEND_NOTE
    return notes


async def _sync_offer(orch) -> None:
    """H030 — the registry as the next turn finds it: the MCP sync a turn starts with, which
    is idempotent, bounded and never raises."""
    sync = getattr(getattr(orch, "agent_tool_runtime", None), "_sync_tools", None)
    if callable(sync):
        await sync()


def _setup(orch, agent_id: str, posture, offered: set[str], registry: list[str]) -> dict:
    """H030 — what the offered tools and the MCP servers this turn could use still need."""
    from agents.core import tool_profiles as profiles
    from agents.core import tool_setup

    getter = getattr(orch, "get_setting", None)
    settings = getter if callable(getter) else (lambda key, default: default)
    listed = profiles.channel_tool_patterns(posture.channel, settings)
    agents = getattr(getattr(orch, "config", None), "agents", None) or {}
    own = profiles.agent_tool_patterns(getattr(agents.get(agent_id), "tools", None), settings)
    layers = [profiles.third_party_patterns(posture, settings), own, listed]
    setup = {**_setup_notes(orch, offered),
             **tool_setup.provider_notes(orch, offered, agent_id=agent_id)}
    if posture.principal == profiles.PRINCIPAL_OWNER:
        setup.update(tool_setup.switch_notes(listed, registry))
    return {"setup": setup,
            "setup_servers": tool_setup.server_notes(orch, layers, registry, listed=listed)}


def _tools(orch, agent_id: str, posture) -> dict:
    channel = posture.channel
    enabled = _setting(orch, "llm.tool_loop_enabled", False) is True
    server = getattr(orch, "tool_rpc", None)
    runtime = getattr(orch, "agent_tool_runtime", None)
    if server is None or runtime is None:
        return {"loop_enabled": enabled, "wired": False, "offered": [], "withheld": [], "registry": 0}
    registry = [str(t.get("name") or "") for t in server.tools()]
    out: dict[str, Any] = {"loop_enabled": enabled, "wired": True}
    recorded: dict[str, str] = {}
    try:
        # The runtime's own resolution: registry (or the capability registry's view of it),
        # job toolset, then the profile under the bound principal. Fails closed. H030: the
        # same pass records why it left out each other registered tool.
        offered = [_tool_row(t) for t in runtime._resolve_offer(agent_id, reasons=recorded)]
    except Exception:
        logger.warning("the inspector could not resolve the tool offer", exc_info=True)
        offered = []
        out["error"] = "unavailable"
    names = {row["name"] for row in offered}
    withheld = [n for n in registry if n not in names]
    out.update(offered=offered, withheld=withheld, registry=len(registry),
               offer_tokens=sum(row["tokens"] for row in offered))
    # H030 — the channel the look binds, its own list, why each withheld tool is withheld
    # and what an offered tool still needs. The offer above stands whatever happens here.
    out["channel"] = channel or None
    out["channel_list"], problem = _channel_list(orch, channel)
    if problem:
        out["channel_list_error"] = problem
    if isinstance(out["channel_list"], list):
        out["channel_unmatched"] = _unmatched(orch, out["channel_list"], registry)
    if "error" in out:
        reasons = dict.fromkeys(withheld, "unavailable")
    elif all(name in recorded for name in withheld):
        reasons = {name: recorded[name] for name in withheld}
    else:
        # The pass could not say why (its profile failed closed, or the recording failed):
        # no reason is made up, and the offer above stands.
        reasons = {}
        out["reasons_error"] = "unavailable"
    out["reasons"] = reasons
    try:
        out.update(_setup(orch, agent_id, posture, names, registry))
    except Exception:
        logger.warning("what the offered tools need could not be checked", exc_info=True)
        out.update(setup={}, setup_servers={}, setup_error="unavailable")
    return out


def _skills(orch, agent) -> dict:
    if not _setting(orch, "llm.skills_in_prompt", True):
        return {"in_prompt": False, "count": 0, "rows": []}
    context = getattr(orch, "_prompt_context", None)
    from .skills.tools import bind_carry_preview, reset_carry_turn

    carry_token = bind_carry_preview()                # H326: a look counts no turn of the loaded skills
    try:
        carried = context(agent, {}) if callable(context) else {}
    finally:
        reset_carry_turn(carry_token)
    rows = list(carried.get("skills") or [])
    groups = _skill_groups(carried.get("skills_index"))
    rows = [{"skill": str(r.get("skill") or ""), "command": str(r.get("command") or ""),
             "description": str(r.get("description") or "")} for r in rows]
    return {"in_prompt": True, "rows": rows, "groups": groups, "loaded": _loaded_skills(carried),
            "count": sum(len(group["skills"]) for group in groups) or len(rows)}


def _skill_groups(index: Any) -> list[dict]:
    """The index of the prompt as it stands there, category by category. A line of it is
    ``name: description (commands: …)``, or in a ``names_only`` category the name alone."""
    from .skills.loader import INDEX_NAMES_ONLY

    groups: list[dict] = []
    for line in (index if isinstance(index, str) else "").split("\n")[1:]:
        if line.startswith("    - "):
            if groups:
                text = line[len("    - "):]
                groups[-1]["skills"].append({"skill": re.split(r": | \(commands: ", text, maxsplit=1)[0], "text": text})
        elif line.startswith("  "):
            category, names_only, names = line[2:].partition(INDEX_NAMES_ONLY)
            groups.append({"category": category if names_only else category.rstrip(":"), "names_only": bool(names_only),
                           "skills": [{"skill": name, "text": name} for name in names.split(", ")] if names_only else []})
    return groups


def _loaded_skills(carried: dict) -> list[str]:
    """The skills whose whole text this prompt carries: the ones the conversation loaded before."""
    names = []
    for found in re.findall(r'^<loaded-skill digest="[^"]*" name=(".*")>$', str(carried.get("skills_loaded") or ""), re.MULTILINE):
        try:
            names.append(str(json.loads(found)))
        except ValueError:
            continue
    return names


def _offered_by_server(orch, agent_id: str) -> dict[str, list[str]] | None:
    """The MCP tools the model is offered, by server; None when the offer cannot be resolved."""
    runtime = getattr(orch, "agent_tool_runtime", None)
    targets = getattr(getattr(orch, "tool_rpc", None), "_mcp_targets", None)
    if runtime is None or not isinstance(targets, dict):
        return None
    try:
        names = [str(tool.get("name") or "") for tool in runtime._resolve_offer(agent_id)]
    except Exception:
        return None
    out: dict[str, list[str]] = {}
    for name in names:
        if name in targets:
            server, tool = targets[name]
            out.setdefault(server, []).append(tool)
    return out


def _mcp(orch, agent_id: str, session: str | None = None) -> dict:
    manager = getattr(orch, "mcp", None)
    servers = getattr(manager, "servers", None) or {}
    offered = _offered_by_server(orch, agent_id)
    rows = []
    for name, srv in sorted(servers.items()):
        scope = getattr(srv, "session_scope", None)
        if session and scope and scope != session:
            continue                                  # another conversation's own (H545)
        try:
            connected = srv.is_connected() is True
        except Exception:
            connected = False
        tools = list(getattr(srv, "tools", None) or [])
        rows.append({
            "name": str(name),
            "transport": str(getattr(srv, "transport", "") or ""),
            "trust": str(getattr(srv, "trust", "") or ""),
            "connected": connected,
            "tools": len(tools),
            "tool_names": [str(getattr(t, "name", "") or "") for t in tools[:MAX_MCP_TOOL_NAMES]],
            "offered": None if offered is None else len(offered.get(str(name), [])),
            "offered_names": [] if offered is None else sorted(offered.get(str(name), []))[:MAX_MCP_TOOL_NAMES],
            **({"one_conversation": True} if scope else {}),
        })
    return {"servers": rows, "connected": sum(1 for r in rows if r["connected"])}


def _cap(text: str, budget: int) -> str:
    raw = text.encode("utf-8")
    if len(raw) <= budget:
        return text
    return raw[:max(0, budget)].decode("utf-8", "ignore")


async def _prompt(orch, agent_id: str, agent, session: str | None = None) -> dict:
    from agents.core.llm.tokenizer import estimate_tokens
    from agents.core.orchestrator import _system_prompt_of

    redactor = _redactor()
    if redactor is None:
        return {"system": "", "turn": "", "bytes": 0, "tokens": 0, "cap": PROMPT_CAP_BYTES,
                "truncated": False, "withheld": True}
    system = _system_prompt_of(agent) or ""
    rails = orch._runtime_state_block() + orch._language_block() + orch._data_grounding_block({})
    text = await orch._build_agent_turn_text(agent_id, "", runtime_block=rails, freeze_core=False)
    # H326: a preview, not a turn — the session's loaded-skills carry renders what the ledger
    # holds now, but no turn is counted, no load aged and nothing marked carried.
    from .skills.tools import bind_carry_preview, reset_carry_turn

    carry_token = bind_carry_preview()
    try:
        turn = orch._build_agent_prompt(agent, text, {})
    finally:
        reset_carry_turn(carry_token)
    route_info: dict[str, Any] = {"resolved": False}
    preview = getattr(getattr(orch, "llm_router", None), "preview_backend", None)
    if callable(preview):
        try:
            backend, model, route = preview(agent_id, turn)
            prepare = getattr(agent, "model_system_prompt", None)
            if callable(prepare):
                from .operating_prompt import guidance_preview_scope

                with guidance_preview_scope():
                    system = prepare(backend, model, system)
            route_info.update(resolved=True, model=model, route=route)
        except Exception:
            route_info["route_error"] = "unavailable"
    clock = getattr(getattr(orch, "checkpoints", None), "clock_snapshot", None) if session else None
    if callable(clock):
        from .operating_prompt import clocked_prompt

        system = clocked_prompt(system, await asyncio.to_thread(clock, session, seed=False))
    # What every turn pays before history, the user's words and the tool schemas.
    tokens = estimate_tokens(system) + estimate_tokens(turn)
    system, turn = redactor.redact_text(system), redactor.redact_text(turn)
    total = len(system.encode("utf-8")) + len(turn.encode("utf-8"))
    shown_system = _cap(system, PROMPT_CAP_BYTES)
    shown_turn = _cap(turn, PROMPT_CAP_BYTES - len(shown_system.encode("utf-8")))
    return {"system": shown_system, "turn": shown_turn, "bytes": total, "tokens": tokens,
            "cap": PROMPT_CAP_BYTES, "truncated": total > PROMPT_CAP_BYTES, "withheld": False, **route_info}


__all__ = ["CHANNEL_VIEWS", "DESCRIPTION_CHARS", "PROMPT_CAP_BYTES", "SECTIONS", "VIEWS",
           "build_inspector", "known_view", "view_binding"]
