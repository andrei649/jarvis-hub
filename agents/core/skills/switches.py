"""H329 — switch a skill off without uninstalling it, everywhere or on one channel.

An owner who distrusted one skill could only uninstall it, which deletes its folder
and with it the usage history, the signature and the owner approval. Hermes keeps
``skills.disabled`` and ``skills.platform_disabled.<platform>``; Nerva keeps two
declared settings rows:

- ``skills.disabled``: the skills switched off everywhere (a list of names);
- ``skills.channel_disabled``: ``{channel: [names]}``, the skills switched off on one
  channel (``telegram``, ``voice``, ``web``, ...) only.

H204 adds two of the same kind, written by the same approvals:

- ``skills.agent_disabled``: ``{agent: [names]}``, the skills switched off for one agent only;
- ``skills.toolsets_disabled``: ``{agent or "*": [toolset ids]}``, the groups of
  ``job_toolsets.CATALOG`` that no agent, or one agent, is offered (``tool_profiles`` reads it).

An entry is a skill's name as the skills list shows it, ignoring case (the route and the
CLI also take a folder, and store the name it resolves to, so an entry never matches one
skill by name and another by folder). A switched-off
skill stays installed, signed, approved and counted; it is left out of the model's
skill catalog and of ``skills_list`` / ``skill_view`` (the shared
``SkillLoader.catalog_gate``), and a command that names it is refused with the reason
instead of running. The switch reads the rows at call time, so it applies at once,
without a restart. A store from before H204 has no agent switch and no toolset switch; it is
given the empty rows once (:func:`adopt_scope_rows`), and from then on a missing one is damage.

:data:`ESSENTIAL_SKILLS` cannot be switched off: the security monitor is how the owner
sees an open port or a new device on the network, and a switch that hid it would hide
exactly what the owner needs to see. Only the shipped copy is essential, never an
imported skill that takes its folder or name (review-H329 F2). A stored entry for one is
ignored.

Switching off narrows what the hub does and is immediate. Switching back on widens
it, so the admin route queues an exact, once-scoped human approval; the worker
changes the rows only after approval and writes attribution in the same transaction.
An optional intent-log projection does not carry that authority. Settings writes,
imports, resets and ``nerva config set`` cannot widen these rows
(``settings_db.ROUTE_ONLY``). No model-facing tool writes them.

This is not the H285 load set (``loadset.skills_*``), which keeps a skill from being
loaded at all at boot, for a skill that breaks the hub; a switched-off skill is loaded
and listed, only not used.
"""
from __future__ import annotations

import contextvars
import logging
import re
import sqlite3
import threading
from collections.abc import Iterable
from pathlib import Path
from typing import Any

logger = logging.getLogger("jarvis.skills.switches")

CATEGORY = "skills"
GLOBAL_KEY = "disabled"
CHANNEL_KEY = "channel_disabled"
AGENT_KEY = "agent_disabled"
TOOLSET_KEY = "toolsets_disabled"
#: In ``skills.toolsets_disabled``: off for every agent.
EVERY_AGENT = "*"
#: The rows H204 added. They are watched once this trigger exists (``switch_approval._SCHEMA``).
SCOPE_KEYS = (AGENT_KEY, TOOLSET_KEY)
SCOPE_TRIGGER = "skill_switch_scope_insert"
#: Shipped skills (folder names) that cannot be switched off.
ESSENTIAL_SKILLS: frozenset[str] = frozenset({"security_monitor"})
MAX_NAMES = 256
MAX_NAME_CHARS = 128
MAX_CHANNELS = 32
MAX_AGENTS = 256
CHANNEL_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,31}$")
AGENT_RE = re.compile(r"^[a-z0-9_-]{1,64}$")
_TOOLSET_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")

_WRITE_LOCK = threading.Lock()
#: The channel ``handle_input`` was given for the turn in progress (review-H329 F4: an
#: mcp, webhook or workflow turn binds no principal, so the catalog read "no channel"
#: while a command of the same turn was refused on its channel).
_TURN_CHANNEL: contextvars.ContextVar[str] = contextvars.ContextVar("nerva_skill_turn_channel", default="")
#: H204: the agent a skill's command is run for, where no tool call names one.
_TURN_AGENT: contextvars.ContextVar[str] = contextvars.ContextVar("nerva_skill_turn_agent", default="")


def _key(value: Any) -> str:
    return str(value or "").strip().casefold()


def clean_names(value: Any) -> list[str]:
    """A stored list as names: strings only, trimmed, de-duplicated (ignoring case),
    printable, bounded."""
    if not isinstance(value, list):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, str):
            continue
        name = item.strip()
        if not name or len(name) > MAX_NAME_CHARS or not name.isprintable() or _key(name) in seen:
            continue
        seen.add(_key(name))
        out.append(name)
        if len(out) >= MAX_NAMES:
            break
    return out


def clean_channel(value: Any) -> str:
    """A channel name, lower-cased, or ``""`` when it is not one."""
    channel = str(value or "").strip().lower()
    return channel if CHANNEL_RE.fullmatch(channel) else ""


def clean_channel_map(value: Any) -> dict[str, list[str]]:
    if not isinstance(value, dict):
        return {}
    out: dict[str, list[str]] = {}
    for raw, names in value.items():
        channel = clean_channel(raw)
        cleaned = clean_names(names)
        if channel and cleaned and channel not in out:
            out[channel] = cleaned
        if len(out) >= MAX_CHANNELS:
            break
    return out


def channel_map_problem(value: Any) -> str | None:
    """Why a ``skills.channel_disabled`` write is refused, or None."""
    if not isinstance(value, dict):
        return f"{CHANNEL_KEY}: expected an object {{channel: [skill names]}}"
    if len(value) > MAX_CHANNELS:
        return f"{CHANNEL_KEY}: at most {MAX_CHANNELS} channels"
    for channel, names in value.items():
        if not isinstance(channel, str) or not CHANNEL_RE.fullmatch(channel):
            return f"{CHANNEL_KEY}: {channel!r} is not a channel name (lower-case letters, digits, _ . -)"
        if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
            return f"{CHANNEL_KEY}: {channel}: expected a list of skill names"
    return None


def clean_agent(value: Any) -> str:
    """An agent id, or ``""`` when it is not one."""
    agent = str(value or "").strip()
    return agent if AGENT_RE.fullmatch(agent) else ""


def clean_agent_map(value: Any) -> dict[str, list[str]]:
    if not isinstance(value, dict):
        return {}
    kept = {agent: names for agent, raw in value.items()
            if isinstance(agent, str) and clean_agent(agent) == agent and (names := clean_names(raw))}
    return dict(list(kept.items())[:MAX_AGENTS])


def agent_map_problem(value: Any) -> str | None:
    """Why a ``skills.agent_disabled`` write is refused, or None."""
    if not isinstance(value, dict):
        return f"{AGENT_KEY}: expected an object {{agent: [skill names]}}"
    return None if clean_agent_map(value) == value else f"{AGENT_KEY}: expected plain skill names by agent id"


def toolset_map_problem(value: Any) -> str | None:
    """Why a ``skills.toolsets_disabled`` value is refused, or None. A toolset this version does
    not have is kept: the switch then names nothing, and names it again where it exists."""
    if not isinstance(value, dict) or len(value) > MAX_AGENTS + 1:
        return f"{TOOLSET_KEY}: expected an object {{agent or \"*\": [toolset ids]}}"
    for agent, ids in value.items():
        if (not isinstance(agent, str) or (agent != EVERY_AGENT and clean_agent(agent) != agent)
                or not isinstance(ids, list) or not ids or len(ids) > MAX_NAMES
                or not all(isinstance(i, str) and _TOOLSET_RE.fullmatch(i) for i in ids) or len(set(ids)) != len(ids)):
            return f"{TOOLSET_KEY}: {str(agent)[:64]!r}: expected an agent id or \"*\" with toolset ids"
    return None


def toolsets_off(value: Any, agent: str) -> frozenset[str]:
    """The toolsets that are off for *agent* in a ``skills.toolsets_disabled`` value. Raises
    ``ValueError`` when the value is not one: which are off is then not known."""
    problem = toolset_map_problem(value)
    if problem:
        raise ValueError(problem)
    return frozenset([*value.get(EVERY_AGENT, []), *(value.get(agent, []) if agent else [])])


def state() -> dict:
    """The current complete switch state, or an unreadable-store refusal."""
    return strict_state()


def scopes_watched(conn) -> bool:
    """Whether this store already held the H204 rows, so that a missing one is damage."""
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='trigger' AND name=?",
                        (SCOPE_TRIGGER,)).fetchone() is not None


def adopt_scope_rows(conn) -> None:
    """Give a store from before H204 its two empty rows and their revision triggers, once."""
    from agents.core import settings_db

    from . import switch_approval

    if scopes_watched(conn):
        return
    for row in settings_db.DEFAULTS:
        if row["category"] == CATEGORY and row["key"] in SCOPE_KEYS:
            settings_db.insert_default(conn, row)
    conn.commit()
    conn.executescript(switch_approval._SCHEMA)


def strict_state() -> dict:
    """Read both rows consistently; malformed or missing rows never mean enabled."""
    from agents.core import settings_db

    preflight_persisted_rows()
    settings_db.ensure_initialized()
    conn = settings_db.get_conn()
    try:
        marker = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='skill_switch_revision'"
        ).fetchone()
        if marker is None:
            # The first H329 read marks this store. Later startup must
            # never treat a missing switch row as a fresh-install default.
            from . import switch_approval

            conn.executescript(switch_approval._SCHEMA_BASE)
        adopt_scope_rows(conn)
        return state_from_connection(conn)
    finally:
        conn.close()


def preflight_persisted_rows() -> None:
    """A post-H329 store missing a row is damage, not a new default to reseed."""
    from agents.core import settings_db

    path = settings_db.DB_PATH
    if not path.exists():
        return
    try:
        conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
        try:
            marker = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='skill_switch_revision'"
            ).fetchone()
            if marker is None:
                return  # fresh install or a legacy pre-bridge schema
            wanted = {GLOBAL_KEY, CHANNEL_KEY, *(SCOPE_KEYS if scopes_watched(conn) else ())}
            rows = conn.execute("SELECT key FROM settings WHERE category='skills'").fetchall()
            if not wanted <= {row[0] for row in rows}:
                raise settings_db.SettingsUnreadable("skill switch row missing from initialized store")
        finally:
            conn.close()
    except (sqlite3.Error, OSError) as exc:
        raise settings_db.SettingsUnreadable("skill switch store unavailable") from exc


def _row(conn, key: str) -> Any:
    """One switch row as its approval stored it, with an administrator's pin on top (G1)."""
    import json

    from agents.core.settings_db import SettingsUnreadable, _pinned

    try:
        row = conn.execute("SELECT value, opts FROM settings WHERE category=? AND key=?", (CATEGORY, key)).fetchone()
        if row is None:
            raise ValueError("missing switch row")
        json.loads(row["opts"])
        return _pinned(CATEGORY, key, json.loads(row["value"]))
    except (ValueError, TypeError, KeyError) as exc:
        raise SettingsUnreadable("skill switch state is unreadable") from exc


def toolsets_from_connection(conn) -> dict[str, list[str]]:
    """The strict ``skills.toolsets_disabled`` of a caller's transaction."""
    from agents.core.settings_db import SettingsUnreadable

    value = _row(conn, TOOLSET_KEY)
    if toolset_map_problem(value):
        raise SettingsUnreadable("the toolset switches are unreadable")
    return {agent: list(ids) for agent, ids in value.items()}


def state_from_connection(conn) -> dict:
    """Strict switch snapshot for a caller's SQLite transaction. The skills that are off for one
    agent are under :data:`AGENT_KEY`, which is left out while there is none."""
    import json

    from agents.core.settings_db import SettingsUnreadable

    try:
        rows = conn.execute(
            "SELECT key, value, opts FROM settings WHERE category=? AND key IN (?, ?)",
            (CATEGORY, GLOBAL_KEY, CHANNEL_KEY),
        ).fetchall()
        raw = {row["key"]: json.loads(row["value"]) for row in rows}
        for row in rows:
            json.loads(row["opts"])
        if set(raw) != {GLOBAL_KEY, CHANNEL_KEY}:
            raise ValueError("missing skill switch row")
        from agents.core.settings_db import _pinned  # G1: an administrator's pin applies last

        names, channels = _pinned(CATEGORY, GLOBAL_KEY, raw[GLOBAL_KEY]), _pinned(CATEGORY, CHANNEL_KEY, raw[CHANNEL_KEY])
        if (not isinstance(names, list) or len(names) > MAX_NAMES
                or clean_names(names) != names or not isinstance(channels, dict)
                or len(channels) > MAX_CHANNELS or clean_channel_map(channels) != channels):
            raise ValueError("invalid skill switch state")
        agents = _row(conn, AGENT_KEY)
        if agent_map_problem(agents):
            raise ValueError("invalid skill switch state")
        return {GLOBAL_KEY: names, CHANNEL_KEY: channels, **({AGENT_KEY: agents} if agents else {})}
    except (ValueError, TypeError, KeyError) as exc:
        raise SettingsUnreadable("skill switch state is unreadable") from exc


def identities(skill: Any) -> set[str]:
    """The names an owner may use for ``skill`` at the route or the CLI: its name and its
    folder (a stored entry is always the name)."""
    keys = {_key(getattr(skill, "name", ""))}
    path = getattr(skill, "path", None)
    folder = getattr(path, "name", "") if path is not None else ""
    keys.add(_key(folder))
    keys.discard("")
    return keys


def find(loaded: Iterable[Any], name: Any) -> Any | None:
    """The installed skill *name* names at the route or the CLI: its manifest name or its
    folder, ignoring case; a manifest name wins over another skill's folder of the same
    spelling. None when nothing installed answers to it."""
    wanted = _key(name)
    if not wanted:
        return None
    hits = sorted((s for s in loaded if wanted in identities(s)), key=lambda s: _entry(s) != wanted)
    return hits[0] if hits else None


def _entry(skill: Any) -> str:
    """The key a stored entry must have to name ``skill``: its name, ignoring case."""
    return _key(getattr(skill, "name", ""))


def is_essential(skill: Any) -> bool:
    """Whether ``skill`` is the shipped copy of an essential skill: loaded as the
    product's own (not external) from its place in the shipped tree. A name or a folder
    an imported skill can also carry is not enough (review-H329 F2)."""
    path = getattr(skill, "path", None)
    if path is None or getattr(skill, "external", True) or Path(path).name not in ESSENTIAL_SKILLS:
        return False
    from .loader import _shipped_location

    return _shipped_location(Path(path))


def bind_turn_channel(channel: Any) -> contextvars.Token:
    """Bind the channel of the turn ``handle_input`` runs (``""`` when it is not one)."""
    return _TURN_CHANNEL.set(clean_channel(channel))


def reset_turn_channel(token: contextvars.Token) -> None:
    _TURN_CHANNEL.reset(token)


def current_channel() -> str:
    """The channel of the turn in progress: the one ``handle_input`` was given, else the
    bound principal's, or ``""`` outside a turn."""
    channel = _TURN_CHANNEL.get()
    if not channel:
        try:
            from agents.core.orchestrator import current_principal

            channel = clean_channel(getattr(current_principal(), "channel", ""))
        except Exception:
            return ""
    # A turn nobody bound says "unknown": that is no channel, not one named "unknown".
    return "" if channel == "unknown" else channel


def bind_turn_agent(agent: Any) -> contextvars.Token:
    """Bind the agent a skill's command is run for (``""`` when it is not one)."""
    return _TURN_AGENT.set(clean_agent(agent))


def reset_turn_agent(token: contextvars.Token) -> None:
    _TURN_AGENT.reset(token)


def current_agent() -> str:
    """The agent that asks: the one whose tool call is in flight, else the bound one, or ``""``."""
    try:
        from agents.core.tool_rpc import current_tool_actor

        actor = clean_agent(current_tool_actor())
    except Exception:
        actor = ""
    return actor or _TURN_AGENT.get()


def off_reason(skill: Any, channel: str | None = None, *, current: dict | None = None,
               agent: str | None = None) -> str:
    """Why ``skill`` is switched off for a turn of ``agent`` on ``channel`` (``"everywhere"``,
    ``"on <channel>"`` or ``"for <agent>"``), or ``""`` when it is on. No ``channel`` (or not one)
    means the current turn's, no ``agent`` the one that asks; ``current`` is a :func:`state`
    already read (a catalog reads it once)."""
    if is_essential(skill):
        return ""
    try:
        now = state() if current is None else current
    except Exception:
        logger.warning("skill switches unreadable; nonessential skills stay off", exc_info=True)
        return "switches unavailable"
    if now.get("__unavailable__"):
        return "switches unavailable"
    name = _entry(skill)
    if name in {_key(n) for n in now.get(GLOBAL_KEY, [])}:
        return "everywhere"
    where = clean_channel(channel) or current_channel()
    if where and name in {_key(n) for n in now.get(CHANNEL_KEY, {}).get(where, [])}:
        return f"on {where}"
    who = clean_agent(agent) or current_agent()
    if who and name in {_key(n) for n in now.get(AGENT_KEY, {}).get(who, [])}:
        return f"for {who}"
    return ""


def refusal(skill: Any, reason: str) -> str:
    """The reply a command of a switched-off skill gets instead of running."""
    if reason == "switches unavailable":
        return f"[skill:{getattr(skill, 'name', '?')}] switches unavailable until the store is repaired"
    page = "Console → Skills" if reason.startswith("for ") else "Console → Trust → Skill Switches"
    return (f"[skill:{getattr(skill, 'name', '?')}] is switched off {reason}; "
            f"the owner can switch it back on in {page}")


def _without(names: Iterable[str], drop: set[str]) -> list[str]:
    return [n for n in names if _key(n) not in drop]


def plan_toolsets(ids: list[str], *, enabled: bool, agent: str, now: dict[str, list[str]]) -> dict:
    """:func:`plan` for toolsets: *agent* is an id, or ``""`` for every agent. Switching one on for
    every agent clears each entry that names it; one that is on for an agent and stays off for
    every agent is named under ``off_everywhere``."""
    after = {who: list(names) for who, names in now.items()}
    changed: list[str] = []
    unchanged: list[str] = []
    off_everywhere: list[str] = []
    unstorable: list[str] = []
    for name in ids:
        still_off = bool(agent) and name in after.get(EVERY_AGENT, [])
        if not enabled:
            target = after.get(agent or EVERY_AGENT, [])
            if name in target:
                unchanged.append(name)
            elif not target and len(after) >= MAX_AGENTS:
                unstorable.append(name)
            else:
                after[agent or EVERY_AGENT] = [*target, name]
                changed.append(name)
            continue
        scopes = [agent] if agent else list(after)
        named = [who for who in scopes if name in after.get(who, [])]
        for who in named:
            after[who] = [other for other in after[who] if other != name]
        if named:
            changed.append(name)
        elif not still_off:
            unchanged.append(name)
        if still_off:
            off_everywhere.append(name)
    return {"changed": changed, "unchanged": unchanged, "essential": [], "off_everywhere": off_everywhere,
            "unstorable": unstorable, "state": {who: names for who, names in after.items() if names}, "before": now}


def plan(skills: list, *, enabled: bool, channel: str, now: dict, agent: str = "") -> dict:
    """Compute a switch change without writing it.

    Essential skills are never switched off (they are returned under ``essential``).
    Switching on removes the entries that name the skill (ignoring case): every entry
    when no channel is given, that channel's otherwise; a skill switched on for one
    channel that stays off everywhere is also named under ``off_everywhere`` (review-H329
    F3). A switch-off the rows cannot hold (a name the read drops, or past MAX_NAMES /
    MAX_CHANNELS) is not written and is named under ``unstorable`` (F6). The base is read
    strictly: an unreadable store raises and nothing is written (F7).
    ``agent`` (H204) names one agent instead of a channel and works the same way.
    Returns ``{"changed", "unchanged", "essential", "off_everywhere", "unstorable",
    "state", "before"}``, ``state`` being the proposed result."""
    changed: list[str] = []
    unchanged: list[str] = []
    essential: list[str] = []
    off_everywhere: list[str] = []
    unstorable: list[str] = []
    before = {GLOBAL_KEY: list(now[GLOBAL_KEY]), CHANNEL_KEY: {k: list(v) for k, v in now[CHANNEL_KEY].items()}}
    glob = list(now[GLOBAL_KEY])
    chans = {k: list(v) for k, v in now[CHANNEL_KEY].items()}
    agents = {k: list(v) for k, v in now.get(AGENT_KEY, {}).items()}
    scoped, most = (agents, MAX_AGENTS) if agent else (chans, MAX_CHANNELS)
    where = agent or channel
    if now.get(AGENT_KEY):
        before[AGENT_KEY] = {k: list(v) for k, v in now[AGENT_KEY].items()}
    for skill in skills:
            name = getattr(skill, "name", "")
            ids = {_entry(skill)}
            target = scoped.setdefault(where, []) if where else glob
            if not enabled:
                present = bool(ids & {_key(n) for n in target})
                if is_essential(skill):
                    essential.append(name)
                    continue
                if present:
                    unchanged.append(name)
                    continue
                # What the read would drop must not be reported (and recorded) as off.
                full = bool(where) and not target and sum(1 for names in scoped.values() if names) >= most
                if full or len(clean_names([*target, name])) != len(target) + 1:
                    unstorable.append(name)
                    continue
                target.append(name)
                changed.append(name)
                continue
            # On everywhere clears every entry; on for one channel or agent clears that one's.
            lists = [target] if where else [glob, *chans.values(), *agents.values()]
            still_off = bool(where) and bool(ids & {_key(n) for n in glob})
            if not any(ids & {_key(n) for n in names} for names in lists):
                (off_everywhere if still_off else unchanged).append(name)
                continue
            for names in lists:
                names[:] = _without(names, ids)
            changed.append(name)
            if still_off:
                off_everywhere.append(name)
    chans = {k: v for k, v in chans.items() if v}
    agents = clean_agent_map(agents)
    return {"changed": changed, "unchanged": unchanged, "essential": essential,
            "off_everywhere": off_everywhere, "unstorable": unstorable,
            "state": {GLOBAL_KEY: clean_names(glob), CHANNEL_KEY: clean_channel_map(chans),
                      **({AGENT_KEY: agents} if agents else {})}, "before": before}


def apply(skills: list, *, enabled: bool, channel: str = "") -> dict:
    """Compatibility entry for narrowing; widening requires an approved task."""
    if enabled:
        raise PermissionError("switch-on requires a human-approved permission.grant task")
    from . import switch_approval

    return switch_approval.disable(skills, channel=channel, actor="owner")


def restore(before: dict, expected: dict) -> bool:
    """Legacy API: restoration could widen access without approval and is refused."""
    raise PermissionError("restoring skill switches requires an approved task")


__all__ = [
    "AGENT_KEY", "CATEGORY", "CHANNEL_KEY", "ESSENTIAL_SKILLS", "EVERY_AGENT", "GLOBAL_KEY", "TOOLSET_KEY",
    "agent_map_problem", "apply", "bind_turn_agent", "bind_turn_channel",
    "channel_map_problem", "clean_agent", "clean_agent_map", "clean_channel", "clean_channel_map", "clean_names",
    "current_agent", "current_channel",
    "find", "identities", "is_essential", "off_reason", "refusal", "reset_turn_agent", "reset_turn_channel",
    "restore", "state", "strict_state", "toolset_map_problem", "toolsets_from_connection", "toolsets_off",
]
