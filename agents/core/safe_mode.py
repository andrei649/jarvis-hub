"""H275 — safe mode: boot the hub with every owner customization left out.

A persona overlay that breaks the model, a skill that crashes discovery, a scheduled
job that runs away, an MCP server that hangs the lifespan: when an install is broken
by something the owner added, the owner needs to start the hub without it, fix it and
start again. Hermes has ``--safe-mode``; Nerva has ``JARVIS_SAFE_MODE=1``, which
``python serve.py --safe-mode`` sets before anything loads.

Safe mode only takes things away. It leaves out, at boot and at every later reload:

- skills that did not ship (the data home's skills and any generated, imported or
  pending-review skill in the bundled tree): only the shipped skills are discovered;
- the persisted MCP servers: none is registered, and their saved configuration is not
  touched (the routes that would rewrite it refuse, since the manager holds none);
- acquired packages and extensions: the acquisition runtime reports itself disabled,
  so nothing promoted is re-registered and no extension can be activated;
- the owner's plugin grants (``JARVIS_PLUGIN_GRANTS``), which only ever widen access;
- the persona, behaviour-contract and heartbeat overlays (``*.local.md`` in the data
  home or the repository): the shipped templates are read, at construction and at the
  compaction boundary (H672), so a session cannot pick an overlay back up;
- the owner's scheduled jobs: none is put on the scheduler;
- (H490) the plugins: none is built, so no integration is reached and no plugin data
  enters a prompt, and the plugin toggle refuses;
- (H490) the outbound webhooks: the proactive sends to the owner's channels refuse, the
  inbound webhook receiver answers 503, and no lifecycle event goes to a registered
  webhook (H409; what waits is sent after a normal start);
- (H490) the memory a turn is given: the pre-turn recall, the core block and the
  ``memory`` tool, which reads as memory switched off (the conversation's own history
  stays);
- (H490) the settings that loosen an approval or widen a budget
  (:data:`FORCED_SETTINGS`): each reads the stricter of the owner's value and its
  shipped default, so an owner who tightened one keeps it. A setting whose default is
  already the loosest value keeps the owner's choice;
- (H594) the project's convention files (``AGENTS.md``, ``CLAUDE.md``, ``.cursorrules``,
  ``.cursor/rules``): none is read into a turn or a tool result.

- (H613) the voice programs: the Piper binary found on ``PATH`` and the owner's approved
  TTS/STT command providers (``voice.tts_command`` / ``voice.stt_command``) are not run,
  and the route that would ask to set one refuses.

- (H464c) company mode: with ``JARVIS_COMPANY_MODE`` set, no company runtime is built
  and no sweep is scheduled, and a sweep that finds safe mode on does nothing — no run
  takes a step, parks or is graded until the hub restarts without it.

- (H592) the personality overlays: no ``/personality`` preset enters a turn, neither an
  owner file (``<data home>/personalities/*.md``) nor a built-in chosen for a
  conversation or as the hub-wide default (``personality_overlays.json``); the choices
  are kept for the next normal boot, and ``/personality`` refuses to change them.

- (G17) owner hooks: no owner hook runs, on any event (the ``owner_hooks`` layer); a
  ``tool.before`` guard does not block either. The definitions are kept for the next
  normal boot.

Nothing is relaxed: the kernel, the approval floor, the plugin gate and the egress
policy do not read this flag. It is said on ``/healthz``, ``/readyz``, ``/status``,
``/api/status`` and ``/api/security/posture``, in the HUD as a banner, and in the boot log.
"""
from __future__ import annotations

import logging
import threading

from .env_config import env_flag

logger = logging.getLogger("jarvis.safe_mode")

ENV_NAME = "JARVIS_SAFE_MODE"
#: What safe mode leaves out, in the order the boot meets them.
LAYERS = (
    "owner_skills",
    "mcp_servers",
    "acquired_packages",
    "plugin_grants",
    "persona_overlays",
    "heartbeat_overlays",
    "owner_jobs",
    # H490 — the rest of Hermes' reduced posture.
    "plugins",
    "outbound_webhooks",
    "memory_injection",
    "settings_overrides",
    # H594 — a project's convention files (AGENTS.md, CLAUDE.md, .cursorrules).
    "project_context",
    # H613 — voice engines the hub runs as programs: the Piper binary found on PATH and the
    # owner's approved TTS/STT command providers (the in-process Piper package stays on).
    "voice_piper_binary",
    "voice_commands",
    # H464c — the company-mode night shift: no sweep is scheduled, none runs.
    "company_mode",
    # H592 — the /personality style overlays (owner files and persisted choices).
    "personality_overlays",
    # G17 — owner event hooks (H163/H021/H514/H408): none runs in safe mode.
    "owner_hooks",
)
#: H490 — settings an owner can set looser than the shipped default (an approval that
#: stops being asked, a wider tool offer, a bigger budget), each with how to take the
#: stricter of the owner's value and the shipped default. In safe mode a setting reads
#: that stricter value, never a looser one: an owner who tightened a setting keeps it.
#: Settings whose default is already the loosest value (autonomy.mode,
#: security.guardrails_mode, autonomy.night_shift, the control switches) are not here.
_ON_LOOSENS, _OFF_LOOSENS, _MORE_LOOSENS = "on-loosens", "off-loosens", "more-loosens"
#: More loosens, and a value under 1 (which ``int()`` reads as 0) is no cap at all.
_UNCAPPED_UNDER_1 = "more-loosens, under 1 uncapped"
#: More loosens, and 0 (or less) is no line at all; a small positive value is a strict one.
_UNCAPPED_AT_0 = "more-loosens, 0 uncapped"
FORCED_SETTINGS: dict[str, object] = {
    "llm.inbound_actuation": _ON_LOOSENS,
    "llm.internal_actuation": _ON_LOOSENS,
    "llm.chat_cloud_models": _ON_LOOSENS,
    "llm.tool_loop_enabled": _ON_LOOSENS,
    "llm.kanban": _ON_LOOSENS,
    "llm.kanban_dispatch": _ON_LOOSENS,
    "llm.kanban_network_attachments": _ON_LOOSENS,
    "llm.kanban_max_workers": _MORE_LOOSENS,
    "llm.kanban_max_workers_per_agent": _MORE_LOOSENS,
    "llm.kanban_failure_limit": _MORE_LOOSENS,
    "llm.kanban_planning_daily": _MORE_LOOSENS,
    "llm.kanban_auto_decompose_per_tick": _MORE_LOOSENS,
    "autonomy.earned_autonomy_enabled": _ON_LOOSENS,
    "ambient.enabled": _ON_LOOSENS,
    "acquisition.enabled": _ON_LOOSENS,
    "security.scan_input": _OFF_LOOSENS,
    "security.scan_output": _OFF_LOOSENS,
    "security.code_guidance": _OFF_LOOSENS,
    "llm.model_pull_max_gb": _MORE_LOOSENS,
    "autonomy.cap_per_action": _MORE_LOOSENS,
    "autonomy.daily_ceiling": _MORE_LOOSENS,
    "autonomy.interrupt_budget": _MORE_LOOSENS,
    "security.sandbox_timeout": _MORE_LOOSENS,
    "security.sandbox_memory": _UNCAPPED_UNDER_1,              # Docker reads --memory 0m as none
    "autonomy.max_subagent_spawns_per_boot": _UNCAPPED_UNDER_1,
    "autonomy.subagent_timeout_seconds": _MORE_LOOSENS,
    "llm.delegate_task": _ON_LOOSENS,
    "autonomy.worktree_auto_reclaim": _ON_LOOSENS,          # G18: removes worktrees on the tick
    "channels.rate_limit": _MORE_LOOSENS,
    "channels.max_inbound_media_bytes": _MORE_LOOSENS,
    "channels.max_inbound_voice_seconds": _MORE_LOOSENS,
    "learning.review_daily_budget": _MORE_LOOSENS,
    "learning.auto_promote": _ON_LOOSENS,
    "security.sandbox_max_tool_calls": _MORE_LOOSENS,
    "autonomy.max_subagents": _MORE_LOOSENS,
    "autonomy.max_subagent_depth": _MORE_LOOSENS,
    "oracle.watch_enabled": _ON_LOOSENS,                   # requests nobody asked for
    "plugins.stark_ga4_enabled": _ON_LOOSENS,
    "observability.trace_export_enabled": _ON_LOOSENS,      # H282: traces sent to a collector
    "llm.model_catalog_refresh": _ON_LOOSENS,               # H369: a request nobody asked for
    # H378: a higher line, or 0 (never ask), asks before fewer expensive models.
    "llm.cost_confirm_usd_per_mtok": _UNCAPPED_AT_0,
    # A list: only the shipped names the owner also kept, in the owner's order.
    "llm.guest_tools": "subset",
    # An order, strictest first.
    "llm.cloud_fallback": ("never", "on-demand", "always"),
    "product.posture": ("off", "companion_wave1", "design_partner"),
}
#: Loosening settings with no shipped row: in safe mode they are absent, so the code's
#: own default applies.
UNSEEDED_SETTINGS: tuple[str, ...] = ()
#: H484 — the per-agent approval overrides (``autonomy.agent_modes``): a map whose entries
#: can ask less than the global mode (``auto``) or more (``ask``, ``off``). Safe mode
#: relaxes no gate and an owner who tightened one keeps it: it serves only the entries
#: that ask more, each normalised (an unknown value reads as ``ask``), and drops ``auto``.
ABSENT_SETTINGS: tuple[str, ...] = ("autonomy.agent_modes",)


def stricter_overrides(value) -> dict:
    """The per-agent overrides safe mode serves from a stored *value*: the entries whose
    normalised mode is ``ask`` or ``off``. Anything that is not a map serves none."""
    from .autonomy.mode import is_unset, normalize_mode

    if not isinstance(value, dict):
        return {}
    kept = {}
    for agent, raw in value.items():
        if is_unset(raw):
            continue
        mode = normalize_mode(raw)[0]
        if mode != "auto":
            kept[str(agent)] = mode
    return kept
#: The refusal a write that would need a skipped layer answers with.
REASON = "safe_mode"

_lock = threading.Lock()
_skipped: set[str] = set()


def enabled() -> bool:
    """Whether the hub runs in safe mode (``JARVIS_SAFE_MODE``), read at call time."""
    return env_flag(ENV_NAME)


def note(layer: str) -> None:
    """Record that something of *layer* was left out (the status rows name it); the
    first time, say so in the log."""
    if layer not in LAYERS:
        raise ValueError(f"unknown safe-mode layer: {layer!r}")
    with _lock:
        first = layer not in _skipped
        _skipped.add(layer)
    if first:
        logger.warning("Safe mode: %s left out", layer.replace("_", " "))


def present(path) -> bool:
    """Whether an overlay safe mode passes over is there, for the status rows. One that
    cannot even be probed (an unreadable souls folder) counts as there: it is left out,
    never a reason for the safe boot to fail (review-H275 F2)."""
    try:
        return path.exists()
    except OSError:
        return True


def shipped_default(key: str):
    """The shipped default of a settings key (``category.key``), or KeyError."""
    from .settings_db import DEFAULTS

    category, _, name = key.partition(".")
    for row in DEFAULTS:
        if row["category"] == category and row["key"] == name:
            return row["value"]
    raise KeyError(key)


def stricter(key: str, owner, shipped):
    """The stricter of the owner's value and the shipped default for a forced key. A
    switch is read by truthiness, as the runtime reads it; a number, list or choice that
    is not of the setting's kind counts as the shipped default."""
    rule = FORCED_SETTINGS[key]
    if rule == _ON_LOOSENS:
        return bool(shipped) and bool(owner)
    if rule == _OFF_LOOSENS:
        return bool(shipped) or bool(owner)
    if rule in (_MORE_LOOSENS, _UNCAPPED_UNDER_1, _UNCAPPED_AT_0):
        if isinstance(owner, bool) or not isinstance(owner, (int, float)):
            return shipped
        if (rule == _UNCAPPED_UNDER_1 and owner < 1) or (rule == _UNCAPPED_AT_0 and owner <= 0):
            return shipped
        return min(owner, shipped)
    if rule == "subset":
        kept = owner if isinstance(owner, list) else shipped
        return [name for name in kept if name in shipped]
    order = list(rule)
    owner_rank = order.index(owner) if owner in order else len(order)
    return order[min(owner_rank, order.index(shipped))]


def served(key: str, value) -> tuple[bool, object]:
    """Whether a hub in safe mode has the setting *key* at all when its value is *value*,
    and the value it has: what :func:`override_settings` does to one setting, whether or not
    safe mode is on here (a view of a normal hub names it)."""
    if key in FORCED_SETTINGS:
        return True, stricter(key, value, shipped_default(key))
    if key in UNSEEDED_SETTINGS:
        return False, None
    if key in ABSENT_SETTINGS:
        kept = stricter_overrides(value)
        return bool(kept), kept or None
    return True, value


def override_settings(flat: dict) -> dict:
    """H490 — the runtime settings as safe mode serves them: every loosening key at the
    stricter of its value and its shipped default, every unseeded one absent. A copy;
    ``flat`` is not changed."""
    if not enabled():
        return flat
    out = dict(flat)
    moved = False
    for key in FORCED_SETTINGS:
        shipped = shipped_default(key)
        value = stricter(key, out.get(key, shipped), shipped)
        if key in out and out[key] != value:
            moved = True
        out[key] = value
    for key in UNSEEDED_SETTINGS:
        moved = out.pop(key, None) is not None or moved
    for key in ABSENT_SETTINGS:
        if key in out:
            kept = stricter_overrides(out[key])
            moved = moved or kept != out[key]
            if kept:
                out[key] = kept
            else:
                del out[key]
    if moved:
        note("settings_overrides")
    return out


def get_value(category: str, key: str, default=None):
    """``settings_db.get_value`` for a boot read, with safe mode's shipped default for a
    forced key the stricter of the stored value and the shipped default (the
    orchestrator's sandbox and autonomy caps are read this way)."""
    from .settings_db import get_value as stored

    full = f"{category}.{key}"
    value = stored(category, key, default)
    if full in ABSENT_SETTINGS and enabled():
        kept = stricter_overrides(value)
        if kept != value:
            note("settings_overrides")
        return kept if isinstance(value, dict) else default
    if enabled() and full in FORCED_SETTINGS:
        safe = stricter(full, value, shipped_default(full))
        if safe != value:
            note("settings_overrides")
        return safe
    return value


def reset() -> None:
    """Forget what was recorded (tests; a hub that reloads its layers)."""
    with _lock:
        _skipped.clear()


def status() -> dict:
    """``{"enabled", "skipped"}``: the flag, and the layers something was left out of."""
    if not enabled():
        return {"enabled": False, "skipped": []}
    with _lock:
        skipped = [layer for layer in LAYERS if layer in _skipped]
    return {"enabled": True, "skipped": skipped}
