"""tool_profiles.py — least privilege at the moment of *offering* (Hermes absorption 3b).

Mediation happened only at the moment of execution: every agent on every surface was
*offered* the whole ToolRPC allowlist, ``desktop_run`` and ``terminal_run`` included — a
Telegram guest's turn, a heartbeat's turn and the owner's HUD turn saw the same list. A
gated tool could not run without approval, but a guest could still make the model propose
it, and every proposal is a card in the owner's inbox. Least privilege means the tool is
not even on the table.

A profile is resolved before the tools are offered, keyed by **agent × surface ×
principal**, and a call to a tool outside it is refused as ``tool_not_allowed`` before it
reaches the server — the same refusal an unregistered tool gets.

Surfaces (from the channel the turn's principal was bound with, else from the action
origin):

* ``operator`` — the owner's own doors: the web HUD and the local voice loop;
* ``inbound`` — any external channel (Telegram, WhatsApp, email, the widget, …), or a turn
  whose action origin is already ``inbound``;
* ``internal`` — no human in the turn: heartbeats, jobs, workflows, evaluations.

Principals: ``owner`` (the turn's principal is admin), ``guest`` (a channel principal that
is not the owner — a household member with a user token, an unknown Telegram sender the
pairing gate admitted, a group member), ``system`` (no principal bound at all).

Default postures — the *gated* tools (``register_tool(gated=True)``: external or mutating,
approval-bound) are the actuation class:

=================  ======================================================================
operator / owner   every registered tool
operator / guest   ungated tools only
inbound / owner    ungated tools; gated ones too when ``llm.inbound_actuation`` is on
inbound / guest    the names in ``llm.guest_tools`` (default ``echo``, ``time``, ``todo``), never
                   gated
internal / system  ungated tools; gated ones too when ``llm.internal_actuation`` is on
=================  ======================================================================

The **session-scoped** tools (:data:`SESSION_SCOPED_TOOLS`, today ``todo``, H315) keep
state per session. A turn that binds no session of its own runs on the shared default
session, the HUD's, so what they keep there is the owner's. On it, only an owner's turn
is offered them. A guest, a household member or a job there gets nothing (the resolver's
``shared_session``), and the tool refuses a call anyway. On a session of its own, a turn
is offered them by the rows above: ``todo`` is ungated, and it reaches an inbound guest
through the default ``llm.guest_tools``, so an owner who empties that list keeps guests
off the tool loop entirely. The rule for every tool the Hermes rows add (critic note 22):
a tool that acts on the owner's HUD, memory or skills (a canvas pointer, a memory write, a
skill body) stays off inbound/guest unless the owner names it in ``llm.guest_tools``;
``speak`` is gated and follows the gated rows of the table. The **owner-operator** tools
(:data:`OWNER_OPERATOR_TOOLS`: ``memory``, H314, and ``delegate_task``, H400) are stricter
still: they are offered to operator/owner only, whatever ``llm.guest_tools`` says.

A **third-party MCP tool** (a ``mcp__<server>__<tool>`` row the H557 bridge registers) is
ungated only on its server's own ``readOnlyHint``, which the MCP spec calls untrusted. So
off operator/owner it is never offered by default: an operator guest gets one only when
``llm.guest_tools`` names it (as an inbound guest already does), and a job only when
``llm.internal_actuation`` is on. Inbound/owner keeps the table's row: the owner is in the
turn.

A per-agent ``tools:`` list in ``agents.yaml`` (names or glob patterns; ``"*"`` = all)
narrows the posture further and never widens it. The resolved sets are snapshot-tested in
``tests/_snapshots/tool_profiles.json`` the way ``route_auth.json`` pins route guards, so a
tool quietly reaching a surface it should not is a failing test, not a surprise.

**Channels and toolsets (H301).** ``llm.channel_tools`` maps a channel (the one the turn's
principal was bound with: ``telegram``, ``whatsapp``, ``web``, …) to the tools a turn on it
may be offered. Like the agent's list, it narrows the posture and never widens it; a
channel with no list keeps the posture's offer. Both lists take names, glob patterns and
``@toolset`` references: a built-in group of ``job_toolsets.CATALOG`` or one of the
owner's ``llm.custom_toolsets`` (``{name: {"tools": [...], "includes": [...]}}``), whose
``includes`` are followed recursively. A toolset two others include is resolved once; an
include cycle is refused when the owner writes it, and a stored one is not used at all: a
reference that cannot be resolved offers nothing. The channel rides on the posture
(:attr:`ToolPosture.channel`), so the model's offer, the re-check at execution and an
``execute_code`` script's reach narrow alike. A room member's remote call (``room_peers``
checks it as a guest, with no channel) and an action that calls a tool directly (a HUD or
API route, a quick command, a capability action) do not read the table.

**Switched off (H204).** ``skills.toolsets_disabled`` withholds whole groups of
``job_toolsets.CATALOG`` from every agent (``"*"``) or from one. It is taken off what is left
after the rows above and never adds a tool. Switching a group off counts from the next call;
switching it on again waits for the owner's approval (``skills.switch_approval``). A list that
cannot be read withholds every tool of every group.

**An editor (H542).** A turn of a conversation that ``nerva acp`` opened (its id says so, wherever
the turn was typed) is offered the coding tools ``llm.editor_tools`` names and, of the MCP servers,
those the editor handed over for that conversation. It narrows the posture's offer like the lists
above and never widens it; the card of a tool asked for there is judged by it again before it runs.

**A room (H278).** The owner may speak in a group, and everyone there reads the answer
(``agents.core.principal``: :attr:`ToolPosture.audience`). Such a turn keeps the row of its
posture, less every tool that is not on :data:`ROOM_TOOLS` (none of those reads anything the
owner keeps) or in ``llm.guest_tools`` (what the owner lets the others there use themselves).
``session_search`` and ``text_to_speech`` (its file is only ever sent to a direct chat) are never
offered in a room.

Fails closed: an unreadable setting, an unknown surface or a resolver error offers nothing;
an unreadable or malformed channel table offers nothing on any channel.
"""

from __future__ import annotations

import fnmatch
import logging
import os
import re
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from agents.core.action_origin import (
    INBOUND_ACTION_ORIGIN,
    OPERATOR_TURN_CHANNELS,
    TRUSTED_TURN_CHANNELS,
    current_action_origin,
)
from agents.core.env_config import resolve_spellings
from agents.core.principal import PRIVATE, audience_of

logger = logging.getLogger("jarvis.tool_profiles")

SURFACE_OPERATOR = "operator"
SURFACE_INBOUND = "inbound"
SURFACE_INTERNAL = "internal"
PRINCIPAL_OWNER = "owner"
PRINCIPAL_GUEST = "guest"
PRINCIPAL_SYSTEM = "system"

GUEST_TOOLS_SETTING = "llm.guest_tools"
INBOUND_ACTUATION_SETTING = "llm.inbound_actuation"
INTERNAL_ACTUATION_SETTING = "llm.internal_actuation"
DEFAULT_GUEST_TOOLS: tuple[str, ...] = ("echo", "time", "todo")
#: H400 — the model's sub-agent tool and the switch it is offered under (read per offer).
DELEGATE_TOOL = "delegate_task"
DELEGATE_SETTING = "llm.delegate_task"
#: H672: a script tool switched off is off at the next call; its registration goes at the next start.
LOOP_SETTING = "llm.tool_loop_enabled"
SCRIPT_TOOL, SCRIPT_SETTING = "execute_code", "llm.execute_code"
#: The model-facing prefix of a bridged third-party MCP tool (H557).
MCP_TOOL_PREFIX = "mcp__"

# Every posture the resolver can produce, in snapshot order.
POSTURES: tuple[tuple[str, str], ...] = (
    (SURFACE_OPERATOR, PRINCIPAL_OWNER),
    (SURFACE_OPERATOR, PRINCIPAL_GUEST),
    (SURFACE_INBOUND, PRINCIPAL_OWNER),
    (SURFACE_INBOUND, PRINCIPAL_GUEST),
    (SURFACE_INTERNAL, PRINCIPAL_SYSTEM),
)

_UNBOUND_CHANNELS = frozenset({"", "unknown"})
#: Tools that keep state per session (H315). On the shared default session that state is
#: the owner's, so there they are offered to an owner's turn only (see the docstring).
SESSION_SCOPED_TOOLS: frozenset[str] = frozenset({"todo"})
#: Tools that write what the owner keeps (H314: ``memory``) or start further model runs on
#: the owner's hub (H400: ``delegate_task``). Offered to the owner at the operator surface
#: only: not to a guest, not to an inbound turn (a channel message is untrusted input), not
#: to a job, and not through ``llm.guest_tools`` either.
OWNER_OPERATOR_TOOLS: frozenset[str] = frozenset({"memory", "delegate_task", "propose_job"})
#: H278 — what the owner's turn may still be offered where others read the answer: tools that show
#: nothing the owner keeps (files, memory, conversations, skills, boards, accounts, programs). A new
#: tool is not on it until somebody has looked at what it returns.
ROOM_TOOLS: frozenset[str] = frozenset({
    "echo", "time", "todo", "clarify", "web_search", "web_extract", "execute_code", "canvas_point",
    "desktop_plan", "operator_plan", "skill_propose", "image_generate", "video_generate", "speak", "channel_send",
})
#: Tools that read or write the owner's own files, on any surface (H524: ``text_to_speech`` keeps
#: clips with the owner's generated media, and they are sent to a direct chat only). Never offered to a
#: guest or in a room, whatever ``llm.guest_tools`` says.
OWNER_FILES_TOOLS: frozenset[str] = frozenset({"session_search", "text_to_speech"})
MAX_AGENT_PATTERNS = 64
MAX_PATTERN_CHARS = 64

#: H301 — the owner's toolsets and what each channel may be offered (see the docstring).
CUSTOM_TOOLSETS_SETTING = "llm.custom_toolsets"
CHANNEL_TOOLS_SETTING = "llm.channel_tools"
#: H204 — the toolsets the owner switched off, by agent.
TOOLSETS_OFF_SETTING = "skills.toolsets_disabled"
#: An entry of a channel's or an agent's list that names a toolset rather than a tool.
TOOLSET_REF = "@"
#: H542 — what an editor's conversation is offered. The default is the hub's own coding groups
#: (``skills.visibility.CODING_POSTURE_TOOLSETS``), a question with choices, which an editor can
#: show, and looking at a picture of the project. No desktop, voice, messages, schedule, board,
#: picture making or other machine.
EDITOR_TOOLS_SETTING = "llm.editor_tools"
DEFAULT_EDITOR_TOOLS: tuple[str, ...] = (
    "@basic", "@files", "@terminal", "@code", "@web", "@recall", "@skills", "@notes", "@checklist",
    "clarify", "vision_analyze",
)
MAX_TOOLSETS = 32
MAX_CHANNELS = 32
#: What one toolset, or one expanded list, may stand for: more is refused, never cut.
MAX_TOOLSET_PATTERNS = 256
MAX_TOOLSET_DESCRIPTION_CHARS = 200
_TOOLSET_NAME = re.compile(r"[a-z][a-z0-9_-]{0,31}")
#: A channel is named as ``skills.channel_disabled`` names one.
_CHANNEL_NAME = re.compile(r"[a-z0-9][a-z0-9_.-]{0,31}")
#: H542 — a tool name or a glob pattern of one.
_TOOL_PATTERN = re.compile(r"[A-Za-z0-9_.*?\[\]!-]+")
_TOOLSET_KEYS = frozenset({"tools", "includes", "description"})

#: H295 — per-tool backend availability probe TTL and transient-failure grace window.
CHECK_FN_TTL_SECONDS = 30.0
LAST_KNOWN_GOOD_GRACE_SECONDS = 60.0


def no_cache_check_fn(fn: Callable[[], bool]) -> Callable[[], bool]:
    """Mark a per-tool ``check_fn`` as uncached so every offer re-evaluates it live."""
    fn._no_cache_check_fn = True  # type: ignore[attr-defined]
    return fn


def _check_scope_key(env: Mapping[str, str] | None = None) -> str:
    environ = env if env is not None else os.environ
    home = (
        resolve_spellings(environ, "JARVIS_HOME")[0]
        or environ.get("HERMES_HOME")
        or resolve_spellings(environ, "JARVIS_MEMORY_DIR")[0]
        or ""
    )
    profile = resolve_spellings(environ, "JARVIS_PROFILE")[0] or "default"
    return f"{home}::{profile}"


@dataclass
class _CheckCacheEntry:
    fn: Callable[[], bool]
    value: bool
    checked_at: float
    last_good_at: float | None = None


class CheckFnCache:
    """TTL + last-known-good cache for per-tool backend availability probes (H295).

    * Positive/negative probe verdicts are cached for ``ttl_seconds`` (~30 s) per
      ``(scope_key, tool_name)`` so per-turn tool resolution never hammers Docker/CLI
      subprocesses.
    * When a tool was previously observed healthy (``last_good_at``), a transient probe
      failure or exception after TTL expiry continues offering the tool during
      ``grace_seconds`` (~60 s from ``last_good_at``) so an in-flight multi-turn session
      does not lose its tool mid-task on a brief daemon hiccup.
    * Tools that have *never* probed healthy (e.g. ``execute_code`` on a host without
      Docker or WASM) immediately withhold on ``False``, disappearing from the turn's
      offer rather than failing at call time with ``sandbox_not_isolated``.
    * Callables decorated with :func:`no_cache_check_fn` or calls with ``bypass=True``
      evaluate live without reading or populating the TTL cache.
    """

    def __init__(
        self,
        *,
        ttl_seconds: float = CHECK_FN_TTL_SECONDS,
        grace_seconds: float = LAST_KNOWN_GOOD_GRACE_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        scope: Callable[[], str] = _check_scope_key,
    ) -> None:
        self.ttl_seconds = max(0.0, float(ttl_seconds))
        self.grace_seconds = max(0.0, float(grace_seconds))
        self._clock = clock
        self._scope = scope
        self._lock = threading.Lock()
        self._entries: dict[tuple[str, str], _CheckCacheEntry] = {}

    @staticmethod
    def _probe(fn: Callable[[], bool]) -> bool:
        try:
            return bool(fn())
        except Exception:
            return False

    def check(self, tool_name: str, fn: Callable[[], bool], *, bypass: bool = False) -> bool:
        if bypass or bool(getattr(fn, "_no_cache_check_fn", False)):
            return self._probe(fn)
        now = float(self._clock())
        key = (self._scope(), str(tool_name))
        with self._lock:
            entry = self._entries.get(key)
            if entry is not None and entry.fn != fn:
                # H294: another registration holds the name now; the old check's answer, and
                # its last-known-good grace, say nothing about this tool.
                entry = None
            if entry is not None and (now - entry.checked_at) < self.ttl_seconds:
                if entry.value:
                    return True
                return (
                    entry.last_good_at is not None
                    and (now - entry.last_good_at) < self.grace_seconds
                )

        # Probe outside the lock so a slow backend check never blocks other turns.
        ok = self._probe(fn)
        now_after = float(self._clock())
        with self._lock:
            prev = self._entries.get(key)
            if prev is not None and prev.fn != fn:
                prev = None
            if ok:
                self._entries[key] = _CheckCacheEntry(
                    fn=fn, value=True, checked_at=now_after, last_good_at=now_after
                )
                return True
            last_good = prev.last_good_at if prev is not None else None
            self._entries[key] = _CheckCacheEntry(
                fn=fn, value=False, checked_at=now_after, last_good_at=last_good
            )
            return bool(last_good is not None and (now_after - last_good) < self.grace_seconds)

    def invalidate(self, tool_name: str | None = None) -> None:
        with self._lock:
            if tool_name is None:
                self._entries.clear()
                return
            target = str(tool_name)
            self._entries = {k: v for k, v in self._entries.items() if k[1] != target}


DEFAULT_CHECK_FN_CACHE = CheckFnCache()


@dataclass(frozen=True)
class ToolPosture:
    surface: str
    principal: str
    #: H301 — the channel the turn's principal was bound with ("" for none), which
    #: ``llm.channel_tools`` narrows by. Not part of :attr:`key`.
    channel: str = ""
    #: H278 — who reads the answer: the speaker alone (``private``) or a ``room``. Not part of
    #: :attr:`key`: the speaker's authority is the same in both.
    audience: str = PRIVATE
    #: H542 — the editor's conversation the turn belongs to ("" for any other), which
    #: ``llm.editor_tools`` narrows. Not part of :attr:`key` either.
    editor: str = ""

    @property
    def key(self) -> str:
        return f"{self.surface}/{self.principal}"


@dataclass(frozen=True)
class ProfileDecision:
    """What a resolution offered and withheld, for the event feed and the audit trail."""

    surface: str
    principal: str
    offered: tuple[str, ...]
    withheld: tuple[str, ...]
    #: H030 — ``(name, code)`` for each withheld tool: the rule that kept it out.
    reasons: tuple[tuple[str, str], ...] = ()


def _editor_conversation() -> str:
    """The id of the conversation this turn runs in when an editor opened it, else ""."""
    from .acp.sessions import is_editor_conversation
    from .llm.request_context import current_session

    session = current_session()
    return str(session) if is_editor_conversation(session) else ""


def classify_turn(principal: Any, origin: str | None = None) -> ToolPosture:
    """The posture of the current turn from its principal and its action origin.

    A principal bound with an external channel — or any turn whose origin is already
    ``inbound`` — is on the inbound surface, owner or not. A principal bound with ``web`` or
    ``voice`` is on the operator surface. No principal (a heartbeat, a job, a workflow) is
    the internal surface with the system principal. Anything a surface cannot place is a
    guest on it, never more.
    """
    channel = str(getattr(principal, "channel", "") or "").strip().lower()
    admin = bool(getattr(principal, "admin", False))
    bound = channel not in _UNBOUND_CHANNELS
    origin_text = str(origin or "").strip().lower()
    if origin_text == INBOUND_ACTION_ORIGIN or (bound and channel not in TRUSTED_TURN_CHANNELS):
        surface = SURFACE_INBOUND
    elif bound and channel in OPERATOR_TURN_CHANNELS:
        surface = SURFACE_OPERATOR
    else:
        surface = SURFACE_INTERNAL
    if surface == SURFACE_INTERNAL:
        # A bound principal on an internal channel (a builder or workflow turn started by
        # the owner) is still a turn without a human at the keyboard for the tool loop's
        # purposes: same posture as the heartbeat.
        kind = PRINCIPAL_SYSTEM
    elif admin:
        kind = PRINCIPAL_OWNER
    else:
        kind = PRINCIPAL_GUEST
    return ToolPosture(surface, kind, channel if bound else "", audience_of(principal), _editor_conversation())


def _flag(settings: Callable[[str, Any], Any], key: str) -> bool:
    try:
        return settings(key, False) is True
    except Exception:
        return False


def _switched_off(settings: Callable[[str, Any], Any], key: str) -> bool:
    try:
        return settings(key, None) is False
    except Exception:
        return True


def guest_tool_names(settings: Callable[[str, Any], Any]) -> tuple[str, ...]:
    """The bounded, string-only allowlist a guest may be offered (default ``echo``, ``time``,
    ``todo``)."""
    try:
        raw = settings(GUEST_TOOLS_SETTING, list(DEFAULT_GUEST_TOOLS))
    except Exception:
        return ()
    if not isinstance(raw, (list, tuple)):
        return ()
    names = tuple(
        item.strip() for item in raw
        if isinstance(item, str) and item.strip() and len(item) <= MAX_PATTERN_CHARS
    )
    return names[:MAX_AGENT_PATTERNS]


def _posture_refusal(
    posture: ToolPosture, tool: Mapping[str, Any], settings: Callable[[str, Any], Any],
    guest_names: tuple[str, ...],
) -> str | None:
    """None when the posture allows *tool*, else the code of the rule that refuses it
    (H030: :data:`WITHHELD_REASONS` says each in words)."""
    refused = _speaker_refusal(posture, tool, settings, guest_names)
    name = str(tool.get("name") or "")
    if refused is None and posture.audience != PRIVATE and (
            name in OWNER_FILES_TOOLS or (name not in ROOM_TOOLS and name not in guest_names)):
        return "read_by_a_room"          # H278: whoever speaks, others read what it finds
    return refused


def _speaker_refusal(
    posture: ToolPosture, tool: Mapping[str, Any], settings: Callable[[str, Any], Any],
    guest_names: tuple[str, ...],
) -> str | None:
    """The rows of the module's table: what the speaker on this surface may be offered."""
    gated = bool(tool.get("gated"))
    name = str(tool.get("name") or "")
    third_party = name.startswith(MCP_TOOL_PREFIX)
    if name in OWNER_FILES_TOOLS and posture.principal == PRINCIPAL_GUEST:
        return "not_for_guests"
    if posture.surface == SURFACE_OPERATOR:
        if posture.principal == PRINCIPAL_OWNER:
            return None
        if gated:
            return "gated"
        if third_party and name not in guest_names:
            # "Ungated" rests on the server's own readOnlyHint: a guest gets it only
            # when the owner names it.
            return "guest_list"
        return None
    if posture.surface == SURFACE_INBOUND:
        if posture.principal == PRINCIPAL_OWNER:
            if gated and not _flag(settings, INBOUND_ACTUATION_SETTING):
                return "needs_inbound_actuation"
            return None
        if gated:
            return "gated"
        return None if name in guest_names else "guest_list"
    if posture.surface == SURFACE_INTERNAL:
        if (third_party or gated) and not _flag(settings, INTERNAL_ACTUATION_SETTING):
            return "needs_internal_actuation"
        return None
    return "unknown_surface"


def _posture_allows(
    posture: ToolPosture, tool: Mapping[str, Any], settings: Callable[[str, Any], Any],
    guest_names: tuple[str, ...],
) -> bool:
    return _posture_refusal(posture, tool, settings, guest_names) is None


def switched_off_tools(settings: Callable[[str, Any], Any], agent_id: str = "") -> frozenset[str] | None:
    """H204 — the tools of the groups the owner switched off for *agent_id* (``""``: of those
    that are off for every agent), or None when that cannot be read."""
    from .job_toolsets import CATALOG
    from .skills.switches import toolsets_off

    try:
        off = toolsets_off(settings(TOOLSETS_OFF_SETTING, {}), str(agent_id or ""))
    except Exception:
        logger.warning("which toolsets are switched off could not be read; none is offered", exc_info=True)
        return None
    return frozenset(tool for group in off for tool in CATALOG.get(group, ()))


def _clean_patterns(patterns: Sequence[str] | None) -> tuple[str, ...] | None:
    """``None`` means unrestricted; anything malformed narrows to nothing (fail closed)."""
    if patterns is None:
        return None
    if not isinstance(patterns, (list, tuple)):
        return ()
    out = [
        item.strip() for item in patterns
        if isinstance(item, str) and item.strip() and len(item) <= MAX_PATTERN_CHARS
    ]
    return tuple(out[:MAX_AGENT_PATTERNS])


def valid_channel(channel: Any) -> bool:
    """H030 — *channel* is a name a turn can be bound with, spelled as ``llm.channel_tools``
    names one (lower case, at most 32 characters), and not one of the unbound names."""
    return (isinstance(channel, str) and channel not in _UNBOUND_CHANNELS
            and _CHANNEL_NAME.fullmatch(channel) is not None)


class ToolsetError(ValueError):
    """H301 — a toolset or a channel table that cannot be used; the message says why."""


def _names(raw: Any, where: str) -> tuple[str, ...]:
    """A bounded list of exact, non-empty strings, else :class:`ToolsetError`."""
    if (not isinstance(raw, (list, tuple)) or len(raw) > MAX_AGENT_PATTERNS
            or not all(isinstance(item, str) and item and item == item.strip()
                       and len(item) <= MAX_PATTERN_CHARS for item in raw)):
        raise ToolsetError(f"{where}: expected a list of at most {MAX_AGENT_PATTERNS} names "
                           f"of at most {MAX_PATTERN_CHARS} characters")
    return tuple(raw)


def resolve_toolset(name: str, custom: Mapping[str, Any] | None = None) -> tuple[str, ...]:
    """H301 — the tool names and glob patterns toolset *name* stands for, its ``includes``
    followed recursively: a built-in group of ``job_toolsets.CATALOG`` or one of the
    owner's toolsets (*custom*, shaped as ``llm.custom_toolsets``). A toolset two others
    include is resolved once and is not a cycle. An include that names no toolset, an
    include cycle, a malformed definition or more than :data:`MAX_TOOLSET_PATTERNS` names
    raise :class:`ToolsetError`; every caller then offers nothing for that reference."""
    from .job_toolsets import CATALOG

    defined = custom if isinstance(custom, Mapping) else {}
    done: dict[str, tuple[str, ...]] = {}

    def visit(current: str, path: tuple[str, ...]) -> tuple[str, ...]:
        if current in path:
            loop = (*path[path.index(current):], current)
            raise ToolsetError("include cycle: " + " -> ".join(loop))
        if current in done:
            return done[current]
        if current in CATALOG:
            members = tuple(CATALOG[current])
        elif current in defined:
            spec = defined[current]
            if not isinstance(spec, Mapping):
                raise ToolsetError(f'{current}: expected {{"tools": [...], "includes": [...]}}')
            gathered = list(_names(spec.get("tools", []), f"{current}: tools"))
            for child in _names(spec.get("includes", []), f"{current}: includes"):
                gathered.extend(visit(child, (*path, current)))
            members = tuple(dict.fromkeys(gathered))
        else:
            where = f" (included by {path[-1]})" if path else ""
            raise ToolsetError(f"no toolset named {current!r}{where}")
        if len(members) > MAX_TOOLSET_PATTERNS:
            raise ToolsetError(f"{current}: resolves to more than {MAX_TOOLSET_PATTERNS} tools")
        done[current] = members
        return members

    return visit(str(name), ())


def validate_toolsets(value: Any) -> dict[str, dict[str, Any]]:
    """H301 — check an ``llm.custom_toolsets`` value, ``{name: {"tools": [...],
    "includes": [...], "description": "..."}}``, and return it normalized. Raises
    :class:`ToolsetError` naming the first problem: the shape, a bound, a name that is a
    built-in group's, an include that names no toolset, or an include cycle. The same
    check runs when the owner writes the value and before a stored one is used."""
    from .job_toolsets import CATALOG

    if not isinstance(value, dict):
        raise ToolsetError('expected an object {name: {"tools": [...], "includes": [...]}}')
    if len(value) > MAX_TOOLSETS:
        raise ToolsetError(f"at most {MAX_TOOLSETS} toolsets")
    out: dict[str, dict[str, Any]] = {}
    for name, spec in value.items():
        if not isinstance(name, str) or not _TOOLSET_NAME.fullmatch(name):
            raise ToolsetError(f"{name!r} is not a toolset name (a lower-case letter, then up "
                               "to 31 lower-case letters, digits, _ or -)")
        if name in CATALOG:
            raise ToolsetError(f"{name}: a built-in toolset of that name exists; choose another")
        if not isinstance(spec, dict) or not set(spec) <= _TOOLSET_KEYS:
            raise ToolsetError(f'{name}: expected {{"tools": [...], "includes": [...]}} '
                               'and an optional "description"')
        tools = _names(spec.get("tools", []), f"{name}: tools")
        if any(item.startswith(TOOLSET_REF) for item in tools):
            raise ToolsetError(f"{name}: name a toolset in includes, without {TOOLSET_REF}")
        includes = _names(spec.get("includes", []), f"{name}: includes")
        description = spec.get("description", "")
        if not isinstance(description, str) or len(description) > MAX_TOOLSET_DESCRIPTION_CHARS:
            raise ToolsetError(f"{name}: description must be text of at most "
                               f"{MAX_TOOLSET_DESCRIPTION_CHARS} characters")
        out[name] = {"tools": tools, "includes": includes, "description": description}
    for name in out:
        resolve_toolset(name, out)
    return out


def validate_channel_tools(value: Any) -> dict[str, tuple[str, ...]]:
    """H301 — check an ``llm.channel_tools`` value, ``{channel: [tool names, glob
    patterns or @toolset]}``, and return it normalized, or raise :class:`ToolsetError`.
    Whether a named toolset exists is decided when the list is used: an unknown one
    offers nothing."""
    if not isinstance(value, dict):
        raise ToolsetError("expected an object {channel: [tool names, patterns or @toolset]}")
    if len(value) > MAX_CHANNELS:
        raise ToolsetError(f"at most {MAX_CHANNELS} channels")
    out: dict[str, tuple[str, ...]] = {}
    for channel, entries in value.items():
        if not isinstance(channel, str) or not _CHANNEL_NAME.fullmatch(channel):
            raise ToolsetError(f"{channel!r} is not a channel name "
                               "(lower-case letters, digits, _ . -)")
        if channel in _UNBOUND_CHANNELS:
            # A list here would never apply: such a turn carries no channel.
            raise ToolsetError(f"{channel!r} is no channel a turn is bound with; turns "
                               "without one (heartbeats, jobs) keep their posture's offer")
        names = _names(entries, channel)
        for item in names:
            if item.startswith(TOOLSET_REF) and not _TOOLSET_NAME.fullmatch(item[len(TOOLSET_REF):]):
                raise ToolsetError(f"{channel}: {item!r} does not name a toolset")
        out[channel] = names
    return out


def validate_editor_tools(value: Any) -> tuple[str, ...]:
    """H542 — check an ``llm.editor_tools`` value, ``[tool names, glob patterns or @toolset]``."""
    names = _names(value, "the list")
    for item in names:
        if item.startswith(TOOLSET_REF) and not _TOOLSET_NAME.fullmatch(item[len(TOOLSET_REF):]):
            raise ToolsetError(f"{item!r} does not name a toolset")
        if not item.startswith(TOOLSET_REF) and not _TOOL_PATTERN.fullmatch(item):
            # A JSON list typed where names with commas are taken ends up here, as '["file_read"'.
            raise ToolsetError(f"{item!r} is no tool name or pattern")
    return names


def settings_problem(key: str, value: Any) -> str | None:
    """Why a write of ``llm.custom_toolsets``, ``llm.channel_tools`` or ``llm.editor_tools`` is
    refused, or None."""
    check = {"custom_toolsets": validate_toolsets, "editor_tools": validate_editor_tools}.get(
        key, validate_channel_tools)
    try:
        check(value)
    except ToolsetError as exc:
        return f"{key}: {exc}"
    return None


def custom_toolsets(settings: Callable[[str, Any], Any]) -> dict[str, dict[str, Any]]:
    """The owner's ``llm.custom_toolsets``, checked. A value that cannot be read or does
    not pass :func:`validate_toolsets` is not used at all: a reference to one of its
    toolsets offers nothing, while the built-in groups still resolve."""
    try:
        return validate_toolsets(settings(CUSTOM_TOOLSETS_SETTING, {}))
    except Exception:
        return {}


def _expand(patterns: tuple[str, ...], custom: Mapping[str, Any]) -> tuple[str, ...]:
    """Each ``@toolset`` entry replaced by what it resolves to. One that cannot be resolved
    adds nothing; a list that expands past :data:`MAX_TOOLSET_PATTERNS` offers nothing."""
    out: list[str] = []
    for item in patterns:
        if not item.startswith(TOOLSET_REF):
            out.append(item)
            continue
        try:
            out.extend(resolve_toolset(item[len(TOOLSET_REF):], custom))
        except ToolsetError:
            continue
    expanded = tuple(dict.fromkeys(out))
    return expanded if len(expanded) <= MAX_TOOLSET_PATTERNS else ()


def channel_tool_patterns(
    channel: str, settings: Callable[[str, Any], Any],
) -> tuple[str, ...] | None:
    """H301 — what ``llm.channel_tools`` lets a turn on *channel* be offered, toolsets
    expanded; None when the turn is bound to no channel or the owner named no list for
    it. A table that cannot be read or does not pass :func:`validate_channel_tools`
    narrows every channel to nothing."""
    if not channel:
        return None
    try:
        table = validate_channel_tools(settings(CHANNEL_TOOLS_SETTING, {}))
    except Exception:
        return ()
    entries = table.get(channel)
    if entries is None:
        return None
    if not any(item.startswith(TOOLSET_REF) for item in entries):
        return entries
    return _expand(entries, custom_toolsets(settings))


def editor_tool_patterns(
    editor: str, settings: Callable[[str, Any], Any],
) -> tuple[str, ...] | None:
    """H542 — what a turn of the editor's conversation *editor* may be offered; None for any other
    turn. The tools of the MCP servers the editor handed over for this very conversation belong to
    it (the owner accepted each in the editor). A list that cannot be read offers nothing."""
    if not editor:
        return None
    from .acp.sessions import server_name

    try:
        entries = validate_editor_tools(settings(EDITOR_TOOLS_SETTING, list(DEFAULT_EDITOR_TOOLS)))
    except Exception:
        return ()
    if any(item.startswith(TOOLSET_REF) for item in entries):
        entries = _expand(entries, custom_toolsets(settings))
    return (*entries, f"{MCP_TOOL_PREFIX}{server_name(editor, '')}*")


def agent_tool_patterns(
    patterns: Sequence[str] | None, settings: Callable[[str, Any], Any],
) -> tuple[str, ...] | None:
    """An agent's ``tools:`` list as :func:`resolve_tools` reads it: cleaned, toolsets
    expanded; None when the agent is not narrowed."""
    cleaned = _clean_patterns(patterns)
    if cleaned and any(item.startswith(TOOLSET_REF) for item in cleaned):
        return _expand(cleaned, custom_toolsets(settings))
    return cleaned


def third_party_patterns(
    posture: ToolPosture, settings: Callable[[str, Any], Any],
) -> tuple[str, ...] | None:
    """H030 — which MCP tools :func:`_posture_refusal` could let this posture have, before
    any is known: None for every one, or the names it is held to (a guest's list)."""
    everyone = None if posture.audience == PRIVATE else guest_tool_names(settings)      # H278
    if posture.surface in (SURFACE_OPERATOR, SURFACE_INBOUND):
        return everyone if posture.principal == PRINCIPAL_OWNER else guest_tool_names(settings)
    if posture.surface == SURFACE_INTERNAL and _flag(settings, INTERNAL_ACTUATION_SETTING):
        return everyone
    return ()


def resolve_tools(
    tools: Sequence[Mapping[str, Any]],
    *,
    posture: ToolPosture,
    agent_patterns: Sequence[str] | None = None,
    settings: Callable[[str, Any], Any] = lambda key, default: default,
    shared_session: bool = False,
    check_fns: Mapping[str, Callable[[], bool]] | None = None,
    check_cache: CheckFnCache | None = None,
    bypass_check_cache: bool = False,
    reasons: dict[str, str] | None = None,
    in_scope: bool = True,
    agent_id: str = "",
) -> tuple[list[Mapping[str, Any]], list[str]]:
    """Split *tools* (ToolRPC metadata rows) into the ones this posture offers and the
    names it withholds. The agent's own patterns can only narrow the posture, and so can
    the list ``llm.channel_tools`` names for the posture's channel (H301) and, in an editor's
    conversation, ``llm.editor_tools`` (H542); each may name ``@toolset`` references. ``shared_session`` says the turn runs on the shared default
    session: there the session-scoped tools are the owner's, so a turn that is not the
    owner's is not offered them. ``check_fns`` (H295) probes per-tool backend availability
    with ~30 s TTL caching and a ~60 s last-known-good grace window. ``reasons`` (H030),
    when given, receives the code of the first rule that withheld each tool, recorded by
    this same pass so it cannot disagree with the offer; it changes nothing else.
    ``in_scope=False`` (H672) leaves out the job or sub-agent scope this code happens to run in:
    the caller asked about is another one. ``agent_id`` (H204) is whose turn it is: a toolset may
    be switched off for that agent alone, and one that is off for every agent needs no name."""
    from .job_toolsets import CATALOG, allows
    guest_names = guest_tool_names(settings)
    patterns = agent_tool_patterns(agent_patterns, settings)
    channel_patterns = channel_tool_patterns(posture.channel, settings)
    editor_patterns = editor_tool_patterns(posture.editor, settings)
    off = switched_off_tools(settings, agent_id)
    grouped = frozenset(name for names in CATALOG.values() for name in names) if off is None else frozenset()
    owners_only = shared_session and posture.principal != PRINCIPAL_OWNER
    cache = check_cache if check_cache is not None else DEFAULT_CHECK_FN_CACHE
    offered: list[Mapping[str, Any]] = []
    withheld: list[str] = []
    for tool in tools:
        name = str(tool.get("name") or "")
        # Each rule runs only while every rule before it allowed the tool (a backend is
        # never probed for a tool the posture already refused); the first refusal stands.
        refusal = "job_toolset" if in_scope and not allows(name) else _posture_refusal(
            posture, tool, settings, guest_names)
        if refusal is None and name == DELEGATE_TOOL and not _flag(settings, DELEGATE_SETTING):
            # H400 (M1): the owner's switch is read at every offer, not only at boot.
            refusal = f"switched_off:{DELEGATE_SETTING}"
        if refusal is None and name == SCRIPT_TOOL and _switched_off(settings, SCRIPT_SETTING):
            refusal = f"switched_off:{SCRIPT_SETTING}"
        if refusal is None and name.startswith("kanban_"):
            from .kanban.runtime import offer_allowed
            if not offer_allowed(
                name, posture.key, _flag(settings, "llm.kanban"),
                network_enabled=_flag(settings, "llm.kanban_network_attachments"),
            ):
                refusal = "kanban"
        if refusal is None and owners_only and name in SESSION_SCOPED_TOOLS:
            refusal = "shared_session"
        if (refusal is None and name in OWNER_OPERATOR_TOOLS
                and posture.key != f"{SURFACE_OPERATOR}/{PRINCIPAL_OWNER}"):
            refusal = "owner_at_the_hud_only"
        if refusal is None and patterns is not None and not any(
                fnmatch.fnmatchcase(name, pattern) for pattern in patterns):
            refusal = "agent_list"
        if refusal is None and channel_patterns is not None and not any(
                fnmatch.fnmatchcase(name, pattern) for pattern in channel_patterns):
            refusal = "channel_list"
        if refusal is None and editor_patterns is not None and not any(
                fnmatch.fnmatchcase(name, pattern) for pattern in editor_patterns):
            refusal = "editor_list"
        if refusal is None and off is None and name in grouped:
            refusal = "toolsets_unreadable"
        if refusal is None and off and name in off:
            refusal = "toolset_off"
        if refusal is None and check_fns is not None and name in check_fns:
            probe_fn = check_fns[name]
            if not callable(probe_fn) or not cache.check(name, probe_fn, bypass=bypass_check_cache):
                refusal = "backend_unavailable"
        if refusal is None:
            offered.append(tool)
        else:
            withheld.append(name)
            if reasons is not None:
                reasons[name] = refusal
    return offered, withheld


#: H030 — what each withheld-tool code means, and what the owner can set up to change it.
#: ``switched_off:<setting>`` names the switch itself (see :func:`withheld_feedback`).
WITHHELD_REASONS: dict[str, str] = {
    "job_toolset": "this run's job toolset leaves it out",
    "local_only": "only an agent that runs on a local model is offered it",
    "capability_registry": "the capability registry does not list it",
    "not_for_guests": "never offered to a guest",
    "read_by_a_room": ("everyone in the group reads the answer, so only what shows nothing of the "
                       "owner's is offered there: ask in a direct chat, or name the tool in "
                       "llm.guest_tools (session_search and text_to_speech stay out of a group either way)"),
    "gated": "approval-bound, so never offered to a guest",
    "guest_list": "a guest is offered only what llm.guest_tools names",
    "needs_inbound_actuation": ("approval-bound: on an external channel the owner is offered it "
                                "only with llm.inbound_actuation on"),
    "needs_internal_actuation": ("approval-bound or third-party: a turn without a human is "
                                 "offered it only with llm.internal_actuation on"),
    "unknown_surface": "no tool is offered on a surface the resolver does not know",
    "kanban": ("the board's tools reach only the owner at the HUD, with llm.kanban on "
               "(kanban_attach_url also needs llm.kanban_network_attachments)"),
    "shared_session": ("it keeps state per session, and on the shared session that state is "
                       "the owner's"),
    "owner_at_the_hud_only": "offered only to the owner at the HUD",
    "agent_list": "the agent's tools: list in agents.yaml leaves it out",
    "channel_list": "this channel's list in llm.channel_tools leaves it out",
    "editor_list": "an editor's conversation is offered only what llm.editor_tools names",
    "toolset_off": "its tool group is switched off: switch it on again under Console → Skills → Tools",
    "toolsets_unreadable": "which tool groups are switched off could not be read, so none is offered",
    "backend_unavailable": ("its backend is not available on this hub right now "
                            "(execute_code needs a Docker or WASM sandbox, a2a_* a configured peer)"),
    "not_registered": "it is no longer installed or connected on this hub",
    "profile": "the turn's tool profile leaves it out",
    "unavailable": "the offer could not be resolved, so nothing is offered",
}


def withheld_feedback(code: str) -> str:
    """H030 — one line of plain feedback for a withheld-tool code; a code this build does
    not know is still shown, never dropped."""
    code = str(code)
    if code.startswith("switched_off:"):
        setting = code.split(":", 1)[1]
        return f"switched off: turn it on with `nerva config set {setting} true`"
    return WITHHELD_REASONS.get(code, f"withheld ({code})")


class ToolProfileResolver:
    """The hook the tool runtime calls with ``(agent_id, tools)`` before offering tools.

    ``principal`` and ``origin`` are read per call so the posture is the *current* turn's;
    ``agent_patterns`` maps an agent id to its ``tools:`` list (``None`` = unrestricted);
    ``shared_session`` says whether the turn runs on the shared default session (read per
    call; a getter that fails counts as yes, and so does a resolver built without one);
    ``session`` names the turn's own session, also before its model is asked (H542): what the
    prompt says about tools is then the offer the model gets.
    """

    def __init__(
        self,
        *,
        settings: Callable[[str, Any], Any],
        agent_patterns: Callable[[str], Sequence[str] | None] = lambda agent_id: None,
        principal: Callable[[], Any] = lambda: None,
        origin: Callable[[], str] = current_action_origin,
        shared_session: Callable[[], bool] = lambda: True,
        session: Callable[[], str | None] = lambda: None,
        check_fns: (Mapping[str, Callable[[], bool]]
                    | Callable[[], Mapping[str, Callable[[], bool]]] | None) = None,
        check_cache: CheckFnCache | None = None,
        bypass_check_cache: Callable[[], bool] | None = None,
        as_stored: Callable[[], None] | None = None,
    ) -> None:
        #: H672 — brings *settings* up to what the store holds now, before each decision.
        self._as_stored = as_stored
        self._settings = settings
        self._agent_patterns = agent_patterns
        self._principal = principal
        self._origin = origin
        self._shared_session = shared_session
        self._session = session
        # A callable is read per offer: the checks the registered tools declare (H294).
        self._check_fns = check_fns if callable(check_fns) or check_fns is None else dict(check_fns)
        self._check_cache = check_cache if check_cache is not None else CheckFnCache()
        self._bypass_check_cache = bypass_check_cache

    @property
    def check_cache(self) -> CheckFnCache:
        return self._check_cache

    def posture(self) -> ToolPosture:
        try:
            principal = self._principal()
        except Exception:
            principal = None
        try:
            origin = self._origin()
        except Exception:
            origin = INBOUND_ACTION_ORIGIN
        posture = classify_turn(principal, origin)
        if not posture.editor:
            from .acp.sessions import is_editor_conversation

            session = self._session()
            if is_editor_conversation(session):
                posture = replace(posture, editor=str(session))
        return posture

    def _freshen(self) -> None:
        if self._as_stored is not None:
            try:
                self._as_stored()
            except Exception:
                logger.warning("the stored settings could not be compared; the last ones hold", exc_info=True)

    def authority(self, agent_id: str, tool: str) -> dict[str, Any]:
        """H672 — who asks for *tool* in this turn, to be kept beside a card it queues."""
        from .live_changes import authority_of

        try:
            shared = bool(self._shared_session())
        except Exception:
            shared = True
        return authority_of(tool, agent_id, self.posture(), shared_session=shared, loop=True)

    def refusal_for(self, authority: Mapping[str, Any], row: Mapping[str, Any]) -> str | None:
        """H672 — the rule that keeps *row*'s tool from the caller *authority* describes as the
        settings are NOW (a :data:`WITHHELD_REASONS` code), or None while it is still theirs.
        Whether the tool's backend answers is not a permission and is not asked here."""
        self._freshen()
        if authority.get("loop") and not _flag(self._settings, LOOP_SETTING):
            return f"switched_off:{LOOP_SETTING}"
        under = authority.get("under")
        if under:                           # a sub-agent: its parent's call, then its parent's tool
            rule = (self.refusal_for(under, {"name": under["tool"], "gated": False})
                    or self.refusal_for({**under, "tool": row["name"]}, row))
            if rule is not None:
                return rule
        if authority.get("job") is not None:    # a scheduled job: the tool sets it may use now
            from .job_toolsets import job_withholds

            if job_withholds(authority["job"], str(row["name"])):
                return "job_toolset"
        try:
            patterns = self._agent_patterns(str(authority["agent"]))
        except Exception:
            patterns = ()
        reasons: dict[str, str] = {}
        offered, _withheld = resolve_tools(
            [row], posture=ToolPosture(str(authority["surface"]), str(authority["principal"]),
                                       str(authority["channel"]), editor=str(authority.get("editor") or "")),
            agent_patterns=patterns, settings=self._settings,
            shared_session=authority["shared_session"] is not False, reasons=reasons, in_scope=False,
            agent_id=str(authority["agent"]))
        return None if offered else next(iter(reasons.values()), "unavailable")

    def __call__(
        self, agent_id: str, tools: Sequence[Mapping[str, Any]],
    ) -> tuple[list[Mapping[str, Any]], ProfileDecision]:
        self._freshen()
        posture = self.posture()
        try:
            patterns = self._agent_patterns(agent_id)
        except Exception:
            patterns = ()
        try:
            shared = bool(self._shared_session())
        except Exception:
            shared = True
        bypass = False
        if self._bypass_check_cache is not None:
            try:
                bypass = bool(self._bypass_check_cache())
            except Exception:
                bypass = False
        reasons: dict[str, str] = {}
        checks = self._check_fns() if callable(self._check_fns) else self._check_fns
        offered, withheld = resolve_tools(
            tools, posture=posture, agent_patterns=patterns, settings=self._settings,
            shared_session=shared, check_fns=checks,
            check_cache=self._check_cache, bypass_check_cache=bypass, reasons=reasons,
            agent_id=str(agent_id or ""),
        )
        return offered, ProfileDecision(
            surface=posture.surface,
            principal=posture.principal,
            offered=tuple(str(tool.get("name") or "") for tool in offered),
            withheld=tuple(withheld),
            reasons=tuple(reasons.items()),
        )


__all__ = [
    "CHANNEL_TOOLS_SETTING", "CHECK_FN_TTL_SECONDS", "CUSTOM_TOOLSETS_SETTING", "CheckFnCache",
    "DEFAULT_CHECK_FN_CACHE",
    "DEFAULT_EDITOR_TOOLS", "DEFAULT_GUEST_TOOLS", "EDITOR_TOOLS_SETTING", "GUEST_TOOLS_SETTING", "INBOUND_ACTUATION_SETTING",
    "INTERNAL_ACTUATION_SETTING", "LAST_KNOWN_GOOD_GRACE_SECONDS",
    "POSTURES", "PRINCIPAL_GUEST", "PRINCIPAL_OWNER",
    "OWNER_OPERATOR_TOOLS", "PRINCIPAL_SYSTEM", "ProfileDecision", "SESSION_SCOPED_TOOLS", "SURFACE_INBOUND",
    "SURFACE_INTERNAL", "SURFACE_OPERATOR", "TOOLSET_REF", "ToolPosture", "ToolProfileResolver",
    "ToolsetError", "WITHHELD_REASONS", "agent_tool_patterns", "channel_tool_patterns",
    "classify_turn", "custom_toolsets", "editor_tool_patterns",
    "guest_tool_names", "no_cache_check_fn", "resolve_tools", "resolve_toolset",
    "settings_problem", "switched_off_tools", "third_party_patterns", "valid_channel", "validate_channel_tools",
    "validate_editor_tools", "validate_toolsets",
    "withheld_feedback",
]
