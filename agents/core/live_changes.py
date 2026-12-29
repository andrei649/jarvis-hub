"""H672 — what a change to a running hub does to the conversations that are already going on.

Three questions, each with one answer here:

* **What was a waiting call allowed by?** (:func:`asking`, :func:`asked_under`) A tool that needs
  approval is asked for in one turn and runs later, outside it, when the owner accepts the card.
  The agent, the channel and the kind of caller that asked are kept beside the card
  (``task_tool_authority``), so that when it runs it is judged again by the settings of that moment,
  for whoever asked and never for whoever approved.
* **Which personas changed on disk, and when are they used?** (:func:`personas_at_turn_start`,
  :func:`personas_waiting`) With context compression off, a persona file edited while the hub runs is
  used from the next message on. With it on, the compaction of a conversation stays the boundary
  (``session_refresh``), and so is the first message of a new one, because the text a provider has
  cached is rebuilt there anyway. Personas are one set for the whole hub: every conversation gets the
  change at once, and the notice says so.
* **Which plugins did a settings write switch off?** (:func:`switch_plugins_off`) Off counts at once.
  On is a start's business: a plugin that was left out was never built. What else waits for a restart
  is remembered (:func:`note_restarts`) and named in ``/status``.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

logger = logging.getLogger("jarvis.live_changes")

#: A waiting or running call whose permission was taken away. Nothing of the call ran.
PERMISSION_REVOKED = "permission_revoked"

# ── what a tool call is allowed by ───────────────────────────────────────────────

_ASKING: ContextVar[dict[str, Any] | None] = ContextVar("jarvis_tool_call_authority", default=None)
_UNDER: ContextVar[dict[str, Any] | None] = ContextVar("jarvis_sub_agent_of", default=None)
_CARD_OF: ContextVar[str | None] = ContextVar("jarvis_tool_queues_its_card", default=None)


@contextmanager
def asking(authority: Mapping[str, Any] | None) -> Iterator[None]:
    """The tool call made inside is asked for under *authority* (:func:`authority_of`)."""
    token = _ASKING.set(dict(authority) if authority is not None else None)
    try:
        yield
    finally:
        _ASKING.reset(token)


@contextmanager
def card_of(tool: str) -> Iterator[None]:
    """The card queued inside is the approval of the call to *tool*, whatever its kind: a paid
    image or video is asked for as ``plugin.egress``, with nothing in it that names the tool."""
    token = _CARD_OF.set(str(tool))
    try:
        yield
    finally:
        _CARD_OF.reset(token)


def asked_now() -> dict[str, Any] | None:
    """The authority of the tool call that is running, or None outside one."""
    return _ASKING.get()


@contextmanager
def sub_agent_of(authority: Mapping[str, Any] | None) -> Iterator[None]:
    """What runs inside is a sub-agent started by a ``delegate_task`` call under *authority*: it
    keeps no tool its parent loses."""
    token = _UNDER.set(dict(authority) if authority is not None else None)
    try:
        yield
    finally:
        _UNDER.reset(token)


def authority_of(tool: str, agent: str, posture: Any, *, shared_session: bool, loop: bool) -> dict[str, Any]:
    """Who asks for *tool*, in the terms the tool profile decides by. *loop*: a model asked, so the
    tool loop's own switch counts too. A scheduled job's own tool sets are kept as well."""
    from .job_toolsets import job_terms

    out = {"tool": str(tool), "agent": str(agent), "surface": str(posture.surface),
           "principal": str(posture.principal), "channel": str(posture.channel),
           "shared_session": bool(shared_session), "loop": bool(loop)}
    if posture.editor:                      # H542: the editor's conversation the call was made in
        out["editor"] = str(posture.editor)
    under, job = _UNDER.get(), job_terms()
    return {**out, **({"under": under} if under is not None else {}), **({"job": job} if job is not None else {})}


def asked_under(kind: str, payload: Mapping[str, Any]) -> dict[str, Any] | None:
    """The authority to keep beside a card of *kind*, or None when no profiled tool call made it
    (the owner's own ``!command``, a job, a proposal). Only the card of the very tool that was asked
    for: a card another part of the hub queues meanwhile was not judged by this profile."""
    authority = _ASKING.get()
    if authority is None:
        return None
    tool = _CARD_OF.get()
    if tool is None and (kind.startswith("toolrpc.") or kind == "tool.rpc"):
        tool = payload.get("tool")
    return authority if tool == authority["tool"] else None


# ── personas ─────────────────────────────────────────────────────────────────────

NOTICE_CODE = "session_refreshed"
_MAX_NAMES = 6
_HELD = "_persona_news"


def _names(ids: list[str]) -> str:
    shown = ", ".join(ids[:_MAX_NAMES])
    return f"{shown} and {len(ids) - _MAX_NAMES} more" if len(ids) > _MAX_NAMES else shown


def _in_force(orch: Any) -> dict[str, tuple]:
    return {agent_id: ((getattr(agent, "soul", None) or {}).get("content", ""),
                       (getattr(agent, "identity", None) or {}).get("content", ""))
            for agent_id, agent in dict(getattr(orch, "agents", None) or {}).items()}


def personas_at_turn_start(orch: Any, *, compression: bool, first_message: bool) -> None:
    """Take up the persona files as they are on disk, when this message is a boundary."""
    if compression and not first_message:
        return
    from .orchestrator import _refresh_souls_at_boundary

    before = _in_force(orch)
    if not before:
        return
    _refresh_souls_at_boundary(orch, moment="a message")
    after = _in_force(orch)
    personas = [agent_id for agent_id, (soul, _) in before.items() if after[agent_id][0] != soul]
    shared = any(after[agent_id][1] != identity for agent_id, (_, identity) in before.items())
    if personas or shared:
        told, rules = orch.__dict__.get(_HELD) or ([], False)
        orch.__dict__[_HELD] = (list(dict.fromkeys([*told, *personas])), rules or shared)


def tell_owner(orch: Any, *, owner: bool) -> None:
    """Put a persona change the owner has not been told of beside this turn's reply. A guest's
    message can be the one that picks it up; it waits for the owner's."""
    from .turn_notices import record_turn_notice

    held = getattr(orch, "__dict__", {}).get(_HELD)
    if not owner or not held:
        return
    personas, shared = held
    changed = ([f"the persona of {_names(personas)}"] if personas else []) + (
        ["the rules every agent shares"] if shared else [])
    if record_turn_notice(NOTICE_CODE, f"Changed on disk and in use now, in every conversation: "
                                       f"{' and '.join(changed)}."):
        orch.__dict__.pop(_HELD, None)


def personas_waiting(orch: Any) -> list[str]:
    """The agents whose persona, or shared rules, on disk are not the ones in use."""
    waiting = []
    for agent_id, agent in dict(getattr(orch, "agents", None) or {}).items():
        moved = getattr(agent, "persona_waits", None)
        try:
            if callable(moved) and moved():
                waiting.append(agent_id)
        except Exception:  # noqa: BLE001 — a file that cannot be read is not a change that waits
            logger.debug("the persona of %s could not be compared", agent_id, exc_info=True)
    return waiting


def status_lines(orch: Any) -> list[str]:
    """What the owner changed and this hub does not use yet, for ``/status``."""
    from . import owner_config
    from .owner_language import say

    lines = []
    fresh = getattr(orch, "settings_as_stored", None)
    if callable(fresh):
        fresh()
    if names := personas_waiting(orch):
        compression = orch.get_setting("memory.context_compression", False) is True
        when = (say("when a conversation is compacted, in the first message of a new conversation, or at a restart",
                    "când o conversație se comprimă, în primul mesaj al unei conversații noi sau la repornire")
                if compression else say("from the next message on", "de la mesajul următor"))
        lines.append(say(f"persona changed on disk: {_names(names)} — used {when}",
                         f"personalitate schimbată pe disc: {_names(names)} — se folosește {when}"))
    if waiting := owner_config.pending_restart():
        lines.append(say(f"waiting for a restart: {_names(waiting)}", f"așteaptă o repornire: {_names(waiting)}"))
    from .plugin_permissions import waiting_for_owner

    if asking := waiting_for_owner(getattr(orch, "permission_gate", None)):      # H610
        lines.append(say(f"plugins that ask for more since an update: {_names(asking)}; review them under Build, Extensions",
                         f"pluginuri care cer mai mult după o actualizare: {_names(asking)}; verificați-le la Construire, Extensii"))
    return lines


# ── the stored settings ──────────────────────────────────────────────────────────

def settings_state() -> tuple | None:
    """Changes when a write reached the settings store or the administrator's pins did; None when
    that cannot be told. A few ``stat`` calls."""
    from . import managed_scope, settings_db

    store = settings_db.store_identity()
    return None if store is None else (store, managed_scope.config_signature())


def settings_digest(stored: Mapping[str, Any]) -> str:
    """Tells two states of the stored settings apart; no value can be read from it."""
    return hashlib.sha256(json.dumps(stored, sort_keys=True, default=str).encode("utf-8")).hexdigest()


# ── plugins ──────────────────────────────────────────────────────────────────────

def _plugin_lists(flat: Mapping[str, Any]) -> dict[str, list[str]]:
    from .load_set import parse_names

    off = [key.split(".", 1)[1] for key, value in flat.items() if key.startswith("plugins.") and value is False]
    return {"disabled": parse_names(flat.get("loadset.plugins_disabled")) + off,
            "only": parse_names(flat.get("loadset.plugins_only"))}


def switch_plugins_off(orch: Any, before: Mapping[str, Any], after: Mapping[str, Any]) -> list[str]:
    """Close the gate of every plugin the settings allowed *before* and do not allow *after*.
    Never opens one."""
    from .load_set import permits

    gate = getattr(orch, "permission_gate", None)
    manifests = getattr(gate, "plugins", None)
    if not before or not isinstance(manifests, dict):
        return []
    was, now = _plugin_lists(before), _plugin_lists(after)
    if was == now:
        return []
    gone = [name for name, manifest in list(manifests.items())
            if getattr(manifest, "enabled", False) and permits("plugins", name, lists=was)
            and not permits("plugins", name, lists=now)]
    for name in gone:
        gate.disable(name)
    return gone


def note_restarts(orch: Any, before: Mapping[str, Any], after: Mapping[str, Any]) -> None:
    """Remember which of the settings that moved wait for a restart, whoever wrote them: the
    terminal's write is named in ``/status`` as the HUD's is. Channels, MCP servers and the plugin
    lists are left to their own panels, which bring most of their changes into the running hub."""
    from . import owner_config

    waiting = []
    for name in after if before else ():
        category, _, key = name.partition(".")
        if after[name] == before.get(name) or category in ("channels", "mcp") or name.startswith("loadset.plugins_"):
            continue
        manifest = (getattr(getattr(orch, "permission_gate", None), "plugins", None) or {}).get(key)
        if category == "plugins" and manifest is not None and manifest.enabled == after[name]:
            owner_config.applied([name])         # the gate stands as the setting says
        elif (category, key) in owner_config._SCRIPT_TOOLS and after[name] is False:
            owner_config.switched_off(name, before.get(name))
        elif owner_config.setting_applies(category, key, value=after[name]) == owner_config.RESTART:
            waiting.append(name)
    owner_config.note_restart(waiting, was={name: before[name] for name in waiting if name in before}, now=after)


def plugin_is_off(orch: Any, name: str) -> bool:
    """Whether the running hub knows plugin *name* and keeps it off."""
    manifests = getattr(getattr(orch, "permission_gate", None), "plugins", None)
    return isinstance(manifests, dict) and name in manifests and manifests[name].enabled is False


__all__ = ["NOTICE_CODE", "PERMISSION_REVOKED", "asked_now", "asked_under", "asking", "authority_of", "card_of", "note_restarts", "personas_at_turn_start",
           "personas_waiting", "plugin_is_off", "settings_digest", "settings_state",
           "status_lines", "sub_agent_of", "switch_plugins_off",
           "tell_owner"]
