"""H641 / H203 — the format of a profile bundle: what a profile may carry to another one.

A bundle is a ZIP with a ``manifest.json`` (the format, the suggested name, a SHA-256 for
every member and the list of what was left out), a ``profile.json`` (settings, choices kept
outside them, model committees, agents, jobs, projects, boards and denial rules), personas
under ``souls/`` and skills under ``skills/``. It holds no clock and no host name: an
unchanged profile gives the same bytes again, until a one-time job in it runs out.

Two rules decide what is in it, and both are applied again when a bundle is read, because
a bundle is an outside file whoever picked it:

- **No machine state.** Credentials, ids, paths, endpoints, memory, chats and history stay.
  A setting travels only when this module names it; one added later is left out and listed
  until somebody decides about it here. So is every file nobody read (``profile_bundle_files``).
- **A bundle can narrow, never widen.** A deny list, a lower cap or a switch turned off
  travels. A permission, a posture or a switch turned on is listed as something to consent
  to on the hub that imports it. A committee arrives, and the choice to use it does not.
"""
from __future__ import annotations

import hashlib
import io
import json
import re
import zipfile
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from agents.core.archive_safe import ArchiveLimits, ArchiveRejected, ZipMemberReader

FORMAT = "nerva-profile/1"
SUFFIX = ".nerva-profile.zip"
MAX_BUNDLE_BYTES = 16 * 1024 * 1024
LIMITS = ArchiveLimits(max_members=2000, max_bytes=48 * 1024 * 1024)
MAX_DOCUMENT_BYTES = 2 * 1024 * 1024
#: The most rows one list of ``profile.json`` holds.
MAX_ROWS = 500

NEEDS_CONSENT = "gives authority, so it is turned on by the owner of the hub it runs on"
MACHINE = "belongs to one computer or account"
NOT_REVIEWED = "not known to be portable"
HAS_PATH = "names a path"
HAS_ADDRESS = "names an address or an account"
HAS_KEY = "looks like it holds a key"


class BundleError(ValueError):
    """Why a bundle was refused: a short code for a program, one sentence for a person."""

    def __init__(self, code: str, detail: str, *, status: int = 422, problems: Iterable[str] = ()) -> None:
        super().__init__(detail)
        self.code, self.detail, self.status = code, detail, status
        self.problems = list(problems)


@dataclass
class Contents:
    """What one profile brings, without anything that ties it to its computer."""

    settings: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: Choices kept outside the settings store, by name (``profile_bundle_files``).
    preferences: dict[str, str] = field(default_factory=dict)
    committees: dict[str, dict[str, Any]] = field(default_factory=dict)
    agents: dict[str, dict[str, Any]] = field(default_factory=dict)
    personas: dict[str, str] = field(default_factory=dict)
    identity: str | None = None
    skills: dict[str, dict[str, bytes]] = field(default_factory=dict)
    jobs: list[dict[str, Any]] = field(default_factory=list)
    projects: list[dict[str, Any]] = field(default_factory=list)
    boards: list[dict[str, Any]] = field(default_factory=list)
    denials: dict[str, Any] = field(default_factory=dict)
    left_out: list[dict[str, Any]] = field(default_factory=list)

    def leave(self, item: str, reason: str, **extra: Any) -> None:
        self.left_out.append({"item": item, "reason": reason, **extra})

    def drop(self, kind: str, key: Any) -> None:
        """Take out the one thing an import named as ``(kind, key)`` (a job or a permission
        by its place in the list, everything else by its name)."""
        if kind == "setting":
            category, _, name = key.partition(".")
            del self.settings[category][name]
            if not self.settings[category]:
                del self.settings[category]
        elif kind == "contract":
            self.identity = None
        elif kind == "switch":
            del self.denials["switches"][key]
        elif kind == "permission":
            del self.denials["permissions"][key]
        elif kind in ("agent", "persona", "skill", "preference", "committee"):
            del getattr(self, f"{kind}s")[key]
        else:
            rows = getattr(self, f"{kind}s")
            if kind == "board":
                for project in self.projects:
                    if key is not None and project.get("board") == key:
                        del project["board"]
                        self.leave(f"board of project {project['slug']}", "the board stayed here")
            del rows[key if isinstance(key, int) else [row["slug"] for row in rows].index(key)]


# ── what a string may say ────────────────────────────────────────────────────

_PATH = re.compile(r"^\s*(?:~[\\/]|\.{1,2}[\\/]|/[^/\s]+/|[A-Za-z]:[\\/]|\\\\)")
_ADDRESS = re.compile(r"[a-z][a-z0-9+.-]*://|[^\s@]+@[^\s@]+\.[a-z]{2,}", re.I)


def _strings(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for key, inner in value.items():
            yield str(key)
            yield from _strings(inner)
    elif isinstance(value, (list, tuple)):
        for inner in value:
            yield from _strings(inner)


def unportable_text(value: Any, *, prose: bool = False) -> str | None:
    """Why *value* must stay on its computer, or None. *prose* (a persona, a prompt, a
    skill) may name a web address; a stored value may not."""
    from agents.core.security.store_seal import unopened
    from agents.core.settings_db import _looks_like_credential

    if _looks_like_credential(value) or unopened(value):       # H495: read from the file, so still sealed
        return HAS_KEY
    if prose:
        return None
    for text in _strings(value):
        if _PATH.match(text):
            return HAS_PATH
        if "${" in text or _ADDRESS.search(text):
            return HAS_ADDRESS
    return None


# ── which settings travel ────────────────────────────────────────────────────

def _names(category: str, keys: str) -> set[str]:
    return {f"{category}.{key}" for key in keys.split()}


#: Preferences: how this profile looks, speaks, paces and remembers. None gives authority.
_PREFERENCES = frozenset().union(
    _names("appearance", "preferences"),
    _names("display", "status_bar_fields ephemeral_system_ttl platform_memory_notifications memory_notifications"),
    _names("general", "timezone wake_words"),
    _names("sessions", "reset_mode idle_minutes daily_hour reset_by_type reset_by_channel reset_triggers "
                       "stall_seconds store_max_age_days"),
    _names("llm", "temperature max_tokens deep_max_tokens reasoning_effort openrouter_sort openrouter_only "
                  "openrouter_ignore openrouter_order openrouter_require_parameters responses_cache_retention "
                  "operating_guidance tool_loop_max_iterations tool_loop_context_tokens tool_loop_per_tool_cap "
                  "tool_search tool_search_threshold_pct tool_search_max_tokens tool_loop_stall_halt_enabled "
                  "skills_in_prompt channel_tools tool_result_thresholds tool_result_retention_seconds "
                  "tool_result_max_files registry_planning_enabled execute_code_idle_ttl gpu_handoff"),
    _names("agents", "agent_timeout_seconds reasoning_timeout_seconds clarify_timeout_seconds disabled_toolsets"),
    _names("voice", "stt_model_size stt_language tts_voice talk_over stop_phrases cues talk_key silence_ms sentence_streaming dictation_cleanup "
                    "stt_echo_transcripts stt_engine spoken_reply_max_chars"),
    _names("security", "sandbox_temp_max_age_hours"),
    _names("memory", "max_turns session_titles auto_archive_days context_window context_compression "
                     "compression_max_tokens compression_max_attempts compression_preflight_timeout_seconds "
                     "compression_idle_after_seconds compression_micro_compact compression_micro_every_n_turns "
                     "compression_micro_defrag_threshold_tokens compression_checkpoint_required "
                     "compression_extract_facts "
                     "compression_summarizer compression_keep_first compaction_soft compaction_hard "
                     "compaction_protect_last backup_keep checkpoint_every decay_candidate_threshold compression_summary_max_tokens "
                     "compression_max_turn_hold_seconds compression_summary_idle_seconds recall_top_k "
                     "recall_timeout_s recall_query_rewrite"),
    _names("learning", "review_max_tokens review_cadence review_every_n review_idle_gap_s review_max_facts "
                       "curator_stale_days curator_archive_days"),
    _names("jobs", "media_send_timeout_seconds run_timeout_seconds"),
    _names("channels", "streaming_replies tool_progress turn_reactions"),
    _names("skills", "max_skills template_vars"),
    _names("system", "log_level poll_interval log_max_mb log_backups battery_defer_percent "
                     "channel_connect_timeout_seconds startup_warmup_timeout_seconds autonomy_tick"),
    _names("context", "memory_trim"),
    # The load set only ever takes away (agents/core/load_set.py).
    _names("loadset", "skills_disabled skills_only plugins_disabled plugins_only mcp_disabled mcp_only"),
    _names("autonomy", "running_ttl_seconds task_max_seconds night_start night_end subagent_timeout_seconds "
                       "subagent_stall_seconds worktree_reclaim_max_age_hours calendar_lead_time "
                       "tech_scout_interval_hours tech_scout_queries presence_ttl learning_loop_interval_hours"),
    _names("ambient", "quiet_hours_start quiet_hours_end"),
    _names("pets", "enabled scale roam overlay_enabled"),
)

#: Switches that travel in one position only: the one that takes something away.
_RESTRICTIVE: dict[str, bool] = {
    **dict.fromkeys(
        _names("llm", "control_enabled chat_control project_context_files execute_code_sessions")
        | _names("security", "command_scanner_fail_open")
        | _names("memory", "persist")
        | _names("cognition", "honesty_enabled affect_enabled memory_enabled learning_enabled personality_enabled")
        | _names("channels", "web_enabled telegram_enabled voice_enabled")
        | _names("webhooks", "receiver_enabled")
        | _names("mcp", "server_enabled")
        | _names("plugins", "weather news stock-quotes reply-pace cloud-llm telegram gmail google-calendar spotify "
                            "apple-health homebridge crm-sync iot-control revenuecat meta-ads postiz")
        | _names("skills", "auto_generate")
        | _names("system", "observer_enabled watchers_enabled error_backlog_sync_enabled reflection_enabled "
                           "ingestion_watcher_enabled log_scan_enabled"), False),
    **dict.fromkeys(
        _names("voice", "local_only") | _names("security", "scan_input scan_output code_guidance")
        | _names("mcp", "oauth_required") | _names("skills", "sandbox_enabled") | _names("memory", "backup_auto_enabled"), True),
}

#: Numbers that travel only when they are at or below the shipped limit. Zero is no limit
#: in most of them, so a zero stays behind.
_CAPPED = frozenset().union(
    _names("llm", "cost_confirm_usd_per_mtok kanban_max_workers kanban_max_workers_per_agent "
                  "kanban_failure_limit kanban_planning_daily kanban_auto_decompose_per_tick "
                  "tool_loop_web_search_cap tool_loop_subagent_spawn_cap model_pull_max_gb execute_code_max_kernels"),
    _names("security", "sandbox_timeout sandbox_memory sandbox_max_tool_calls"),
    _names("learning", "review_daily_budget"),
    _names("channels", "rate_limit max_inbound_media_bytes max_inbound_voice_seconds"),
    _names("autonomy", "cap_per_action daily_ceiling interrupt_budget max_subagent_spawns_per_boot max_subagents "
                       "max_subagent_depth"),
)
_ZERO_IS_LEAST = frozenset({"learning.review_daily_budget", "llm.kanban_planning_daily", "autonomy.cap_per_action",
                            "autonomy.daily_ceiling", "autonomy.interrupt_budget"})

#: Choices from the most open to the most closed; one travels only at or past the shipped one.
_ORDERED: dict[str, tuple[str, ...]] = {
    "autonomy.mode": ("auto", "ask", "off"),
    "autonomy.mode_floor": ("auto", "ask", "off"),
    "llm.cloud_fallback": ("always", "on-demand", "never"),
    "llm.openrouter_data_collection": ("allow", "deny"),
    "security.guardrails_mode": ("WARN", "REDACT", "BLOCK"),
}

#: Lists of what is allowed: only the entries the shipped list already has travel.
_SUBSET = frozenset({"llm.guest_tools", "llm.editor_tools", "voice.mic_surfaces", "learning.review_tools"})

_CONSENT = frozenset().union(
    _names("general", "dashboard_weather"),
    _names("commands", "quick_commands user_allowed_commands"),
    _names("product", "posture"),
    _names("llm", "hybrid_local_max hybrid_flash_max tool_loop_enabled kanban kanban_dispatch "
                  "kanban_network_attachments execute_code delegate_task inbound_actuation internal_actuation "
                  "custom_toolsets platform_toolsets"),
    _names("voice", "persona_voice_consent"),
    _names("memory", "recall_enabled cross_channel_sessions"),
    _names("cognition", "enabled review_enabled"),
    _names("learning", "curator_purge_days auto_promote"), _names("oracle", "watch_enabled"),
    _names("plugins", "stark_ga4_enabled"),
    _names("channels", "pending_inputs_enabled confirm_conversation_changes"),
    _names("openai_api", "enabled rate_limit_per_min max_concurrent max_request_kb max_input_chars"),
    _names("acquisition", "enabled"), _names("ambient", "enabled"), _names("system", "log_to_file"),
    _names("autonomy", "allow_agent_scheduling earned_autonomy_enabled night_shift subagent_worktrees "
                       "worktree_auto_reclaim tech_scout_enabled company_tick_seconds heartbeat_weather_news"),
    _names("observability", "trace_export_enabled trace_export_sample_rate trace_export_content trace_export_max_chars"),
    _names("jobs", "name_in_messages"),
    _names("retention", "artifact_ttl_days enabled conversation_ttl_days audit_ttl_days ingestion_ttl_days "
                        "min_interval_hours vacuum_after_prune min_vacuum_interval_days"),
    _names("pets", "image_backend"),
)

_MACHINE = frozenset().union(
    _names("sessions", "stall_channel"),
    _names("llm", "backend_type lm_studio_url ollama_url default_model howard_model auxiliary_models local_fallbacks "
                  "auxiliary_fallbacks gemini_model claude_model ollama_num_ctx min_context_tokens gemini_effort_declarations compatible_provider "
                  "compatible_model compatible_prompt_cache_key compatible_reasoning_enabled "
                  "compatible_effort_declarations vision_model_capabilities reasoning_effort_overrides "
                  "execute_code_image execute_code_target execute_code_mode execute_code_project_root execute_code_env_passthrough "
                  "project_dir tool_result_context_window"),
    _names("local_docs", "folders"),
    _names("observability", "trace_export_endpoint trace_export_environment trace_export_key_name"),
    _names("voice", "piper_model_dir stt_command_provider wyoming_enabled wyoming_host wyoming_port"),
    _names("security", "sandbox_temp_dir"),
    _names("memory", "vector_backend provider_consent"),
    _names("channels", "config inbound_rules"),
    _names("desktop", "app_launchers"),
    _names("plugins", "twilio_account_sid twilio_from_number notion_database_id tuya_device_id gecko_csv_path "
                      "gecko_tx_csv_path stark_ga4_property_id"),
    _names("skills", "import_source"),
    _names("mcp", "servers exposed_agents client_metadata_url authorization_servers"),
    _names("autonomy", "owner_chat_id owner_user_ids subagent_model subagent_provider priority_senders "
                       "finance_min_ron finance_min_eur health_min_sleep health_min_hrv room_modes escalation_channels brief_channels "
                       "heartbeat_channels"),
    _names("ambient", "generation"),
    _names("pets", "active_id"),
)

_REFUSED = object()


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _narrowed(name: str, value: Any, default: Any) -> Any:
    """The part of *value* that only takes authority away, or ``_REFUSED``."""
    if name in _RESTRICTIVE:
        return value if value is _RESTRICTIVE[name] else _REFUSED
    if name in _CAPPED:
        if not _number(value) or value < 0 or (value == 0 and name not in _ZERO_IS_LEAST):
            return _REFUSED
        return value if value <= default else _REFUSED
    if name in ("llm.daily_cost_cap_usd", "llm.turn_cost_cap_usd"):     # shipped as 0, no cap: any cap is lower
        return value if _number(value) and value > 0 else _REFUSED
    if name in _ORDERED:
        order = _ORDERED[name]
        if value not in order:
            return value                            # not a choice: the settings check names it
        return value if order.index(value) >= order.index(default) else _REFUSED
    if name in _SUBSET:
        return [item for item in value if item in default] if isinstance(value, list) else value
    if name == "autonomy.agent_modes":
        if not isinstance(value, dict):
            return value
        closed = {agent: mode for agent, mode in value.items() if mode != "auto"}
        return closed if closed or not value else _REFUSED
    if name == "security.website_blocklist":        # the shared files are paths
        if not isinstance(value, dict):
            return value
        return {"enabled": value.get("enabled"), "domains": value.get("domains", []), "shared_files": []}
    return _REFUSED


_NARROWING = frozenset(_RESTRICTIVE) | _CAPPED | frozenset(_ORDERED) | _SUBSET | {
    "llm.daily_cost_cap_usd", "llm.turn_cost_cap_usd", "autonomy.agent_modes", "security.website_blocklist"}


def portable_setting(name: str, value: Any, default: Any) -> tuple[bool, Any, str]:
    """``(travels, the value that travels, why it or a part of it does not)``."""
    if name in _PREFERENCES:
        kept = value
    elif name in _NARROWING:
        kept = _narrowed(name, value, default)
        if kept is _REFUSED:
            return False, None, NEEDS_CONSENT
    elif name in _CONSENT:
        return False, None, NEEDS_CONSENT
    else:
        return False, None, MACHINE if name in _MACHINE else NOT_REVIEWED
    blocked = unportable_text(kept)
    if blocked:
        return False, None, blocked
    reason = ""
    if kept != value:
        reason = HAS_PATH if name == "security.website_blocklist" else NEEDS_CONSENT
    return True, kept, reason


def screen_settings(settings: Any) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """*settings* reduced to what a bundle may carry, and what was taken out. A category or
    a key Nerva does not declare is kept: the settings check refuses it by name."""
    from agents.core.settings_db import _SPEC, is_secret_setting

    kept: dict[str, dict[str, Any]] = {}
    dropped: list[dict[str, Any]] = []
    if not isinstance(settings, Mapping):
        raise BundleError("invalid_bundle", "settings must be an object of categories")
    for category, values in settings.items():
        if not isinstance(values, Mapping):
            raise BundleError("invalid_bundle", f"settings.{str(category)[:64]} must be an object")
        for key, value in values.items():
            name = f"{category}.{key}"
            spec = _SPEC.get((category, key))
            if spec is None:
                kept.setdefault(str(category), {})[str(key)] = value
                continue
            if is_secret_setting(category, key):
                dropped.append({"item": name, "reason": HAS_KEY})
                continue
            travels, part, reason = portable_setting(name, value, spec["value"])
            if travels:
                kept.setdefault(category, {})[key] = part
            if reason and value != spec["value"]:
                row = {"item": name, "reason": reason}
                if reason == NEEDS_CONSENT and (isinstance(value, bool) or _number(value)
                                                or (spec["kind"] == "select" and isinstance(value, str))):
                    row["value"] = value
                dropped.append(row)
    return kept, dropped


# ── denial rules ─────────────────────────────────────────────────────────────

#: The surfaces whose owner denials mean the same thing on another computer. A file root, a
#: terminal target and a command digest do not.
DENIAL_SURFACES = ("app", "site")


def _skill_names_problem(value: Any) -> str | None:
    from agents.core.skills.switches import clean_names

    ok = isinstance(value, list) and all(isinstance(n, str) for n in value) and clean_names(value) == value
    return None if ok else "expected a list of skill names"


def _skill_channels_problem(value: Any) -> str | None:
    from agents.core.skills.switches import channel_map_problem, clean_channel_map

    if not isinstance(value, dict):
        return "expected skill names by channel"
    return channel_map_problem(value) or (None if clean_channel_map(value) == value else "expected plain names")


def _skill_agents_problem(value: Any) -> str | None:
    from agents.core.skills.switches import agent_map_problem

    return agent_map_problem(value)


def _toolsets_problem(value: Any) -> str | None:
    from agents.core.skills.switches import toolset_map_problem

    return toolset_map_problem(value)


#: Switches only their own route writes. A bundle carries each in the one position that
#: takes something away; the function answers why a value is not that position.
SWITCHES: dict[str, Any] = {
    "skills.disabled": _skill_names_problem,
    "skills.channel_disabled": _skill_channels_problem,
    "skills.agent_disabled": _skill_agents_problem,
    "skills.toolsets_disabled": _toolsets_problem,
    "memory.core_enabled": lambda value: None if value is False else "a bundle can only switch this off",
    "memory.write_approval": lambda value: None if value is True else "a bundle can only switch this on",
}


def summary(contents: Contents) -> dict[str, Any]:
    """What a bundle holds, by name."""
    from agents.core.profile_bundle_files import committee_rows, preference_rows

    switches = contents.denials.get("switches")
    permissions = contents.denials.get("permissions")
    return {
        "settings": sorted(f"{c}.{k}" for c, values in contents.settings.items() for k in values),
        "preferences": preference_rows(contents.preferences), "committees": committee_rows(contents.committees),
        "agents": sorted(contents.agents), "personas": sorted(contents.personas),
        "shared_contract": contents.identity is not None, "skills": sorted(contents.skills),
        "jobs": [str(row.get("name", ""))[:200] for row in contents.jobs],
        "projects": [str(row.get("slug", ""))[:64] for row in contents.projects],
        "boards": [str(row.get("slug", ""))[:64] for row in contents.boards],
        "denials": [f"{row.get('surface')} {row.get('key')}"[:200] for row in permissions or []
                    if isinstance(row, dict)] + sorted(switches or {}),
    }


# ── the file ─────────────────────────────────────────────────────────────────

SLUG = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_SOUL_MEMBER = re.compile(r"^souls/([a-z0-9][a-z0-9_-]{0,63})/SOUL\.md$")
_SKILL_MEMBER = re.compile(r"^skills/([a-z0-9][a-z0-9_-]{0,63})/(.+)$")
_IDENTITY_MEMBER = "souls/IDENTITY.md"
_LISTS = ("jobs", "projects", "boards")
_DOCUMENT = {"settings", "preferences", "committees", "agents", "denials", *_LISTS}
_EPOCH = (1980, 1, 1, 0, 0, 0)
#: Files a hub keeps about a skill. They are its own records, never part of the skill.
SKILL_RECORDS = frozenset({"SKILL.sig", "PENDING_REVIEW", "OWNER_APPROVED_IN_PROCESS", "EXTERNAL_SOURCE",
                           "manifest.json", "PROCEDURE_REQUEST", "ACQUIRED_SANDBOX_ONLY"})


#: What Windows reads as something else than the name says: a device, a stream, a drive, a
#: short name that may stand for another file.
_WINDOWS_NAME = re.compile(r"^(?:con|prn|aux|nul|conin\$|conout\$|com[0-9¹²³]|lpt[0-9¹²³])\s*(?:\.|$)|[<>:\"|?*\\]|~[0-9]", re.I)


def unsafe_name(relative: str) -> bool:
    """Whether a part of *relative* is not the same plain file name on every computer. Windows
    drops a dot or a space at the end and takes ``name::$DATA`` for the file itself, so such
    a name could write a hub's own record under a spelling that :func:`skill_record` misses."""
    return any(not part or part[-1] in ". " or not part.isprintable() or bool(_WINDOWS_NAME.search(part))
               for part in relative.split("/"))


#: For a folder that would carry such a name: an agent's, a skill's or a board's.
ODD_NAME = "its name is not a plain file name on every computer"


def skill_record(relative: str) -> bool:
    """Whether *relative* (inside a skill folder) is a hub's record or a byte-code cache."""
    parts = relative.split("/")
    return parts[0].casefold() in {name.casefold() for name in SKILL_RECORDS} or "__pycache__" in parts


def _json(value: Any) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=1, allow_nan=False) + "\n").encode()


def digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def digest_mark(value: str) -> str:
    """The start of a digest, for the audit log: its scrub takes a whole one for a key."""
    return value[:len("sha256:") + 16]


def bounded(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """*rows* as an import reads them: at most ``MAX_ROWS``, the last one saying what is cut."""
    if len(rows) <= MAX_ROWS:
        return rows
    kept = rows[:MAX_ROWS - 1]
    return [*kept, {"item": f"{len(rows) - len(kept)} more things", "reason": "stayed too; the list is full"}]


def pack(name: str, contents: Contents) -> bytes:
    members: dict[str, bytes] = {"profile.json": _json({
        "settings": contents.settings, "preferences": contents.preferences, "committees": contents.committees,
        "agents": contents.agents, "jobs": contents.jobs,
        "projects": contents.projects, "boards": contents.boards, "denials": contents.denials})}
    for agent_id, text in contents.personas.items():
        members[f"souls/{agent_id}/SOUL.md"] = text.encode("utf-8")
    if contents.identity is not None:
        members[_IDENTITY_MEMBER] = contents.identity.encode("utf-8")
    for slug, files in contents.skills.items():
        for relative, data in files.items():
            members[f"skills/{slug}/{relative}"] = data
    members["manifest.json"] = _json({
        "format": FORMAT, "name": name, "left_out": bounded(contents.left_out),
        "files": {member: hashlib.sha256(data).hexdigest() for member, data in members.items()}})
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for member in sorted(members):
            info = zipfile.ZipInfo(member, date_time=_EPOCH)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 3                    # the same bytes on Windows and on POSIX
            info.external_attr = 0o600 << 16
            archive.writestr(info, members[member])
    data = out.getvalue()
    if len(data) > MAX_BUNDLE_BYTES:
        raise BundleError("too_large", f"the profile is larger than {MAX_BUNDLE_BYTES // 1024 // 1024} MB", status=413)
    # A profile over a limit of the format fails here, not on the computer that imports it.
    # What an import refuses one by one is found by the export's trial build.
    unpack(data)
    return data


def _reject_constant(name: str) -> None:
    raise ValueError(f"{name} is not JSON")


def _document(reader: ZipMemberReader, member: str) -> dict[str, Any]:
    try:
        value = json.loads(reader.read(member, limit=MAX_DOCUMENT_BYTES).decode("utf-8"),
                           parse_constant=_reject_constant)
    except (ValueError, RecursionError) as exc:
        if isinstance(exc, ArchiveRejected):
            raise
        raise BundleError("invalid_bundle", f"{member} is not a JSON document") from exc
    if not isinstance(value, dict):
        raise BundleError("invalid_bundle", f"{member} must hold an object")
    return value


def _rows(document: Mapping[str, Any], key: str) -> list[dict[str, Any]]:
    rows = document.get(key, [])
    if not isinstance(rows, list) or len(rows) > MAX_ROWS or not all(isinstance(row, dict) for row in rows):
        raise BundleError("invalid_bundle", f"{key} must be a list of at most {MAX_ROWS} objects")
    return rows


def unpack(data: bytes) -> tuple[str, Contents, list[dict[str, Any]]]:
    """``(suggested name, contents, what this hub took out of it)``. Every member must be
    listed in the manifest with its digest, and every listed member must be there."""
    if len(data) > MAX_BUNDLE_BYTES:
        raise BundleError("too_large", f"a bundle is at most {MAX_BUNDLE_BYTES // 1024 // 1024} MB", status=413)
    try:
        with ZipMemberReader(io.BytesIO(data), limits=LIMITS) as reader:
            return _unpack(reader)
    except ArchiveRejected as exc:
        raise BundleError("invalid_bundle", str(exc)) from exc


def _unpack(reader: ZipMemberReader) -> tuple[str, Contents, list[dict[str, Any]]]:
    if not reader.has("manifest.json"):
        raise BundleError("invalid_bundle", "this file is not a Nerva profile bundle")
    manifest = _document(reader, "manifest.json")
    if manifest.get("format") != FORMAT:
        raise BundleError("unknown_format", f"expected a {FORMAT} bundle")
    listed = manifest.get("files")
    names = [name for name in reader.names() if name != "manifest.json"]
    if len(names) != len({name.casefold() for name in names}):
        raise BundleError("invalid_bundle", "two members have the same name")
    for name in names:
        if unsafe_name(name):
            raise BundleError("invalid_bundle", f"{name[:120]!r} is not a plain file name on every computer")
    if not isinstance(listed, dict) or set(listed) != set(names) or "profile.json" not in listed:
        raise BundleError("invalid_bundle", "the manifest does not list exactly what the bundle holds")
    contents = Contents()
    members: dict[str, bytes] = {}
    for name in names:
        raw = reader.read(name)
        if hashlib.sha256(raw).hexdigest() != listed[name]:
            raise BundleError("damaged_bundle", f"{name} is not the file the bundle was made with")
        members[name] = raw
    document = _document(reader, "profile.json")
    contents.settings, taken = screen_settings(document.get("settings", {}))
    agents, denials = document.get("agents", {}), document.get("denials", {})
    if not isinstance(agents, dict) or len(agents) > MAX_ROWS or not isinstance(denials, dict):
        raise BundleError("invalid_bundle", "agents and denials must be objects")
    if (not isinstance(denials.get("switches", {}), dict) or not isinstance(denials.get("permissions", []), list)
            or len(denials.get("permissions", [])) > MAX_ROWS):
        raise BundleError("invalid_bundle", "denials must hold a permissions list and a switches object")
    contents.agents, contents.denials = agents, denials
    preferences, committees = document.get("preferences", {}), document.get("committees", {})
    if (not isinstance(preferences, dict) or len(preferences) > MAX_ROWS
            or not all(isinstance(value, str) for value in preferences.values())):
        raise BundleError("invalid_bundle", "preferences must be an object of words")
    if (not isinstance(committees, dict) or len(committees) > MAX_ROWS
            or not all(isinstance(row, dict) for row in committees.values())):
        raise BundleError("invalid_bundle", "committees must be an object of objects")
    contents.preferences, contents.committees = preferences, committees
    taken += [{"item": f"{str(key)[:80]} (in the bundle)", "reason": "this version of Nerva does not know it"}
              for key in sorted(set(document) - _DOCUMENT)[:MAX_ROWS]]
    for key in _LISTS:
        setattr(contents, key, _rows(document, key))
    for name, raw in members.items():
        if name == "profile.json":
            continue
        soul, skill = _SOUL_MEMBER.match(name), _SKILL_MEMBER.match(name)
        if name == _IDENTITY_MEMBER or soul:
            text = _persona_text(name, raw)
            if soul:
                contents.personas[soul[1]] = text
            else:
                contents.identity = text
        elif skill and not skill_record(skill[2]):
            contents.skills.setdefault(skill[1], {})[skill[2]] = raw
        else:
            raise BundleError("invalid_bundle", f"a bundle does not hold {name[:120]!r}")
    left_out = manifest.get("left_out", [])
    if isinstance(left_out, list):
        contents.left_out = [
            {"item": str(row.get("item"))[:200], "reason": str(row.get("reason"))[:200],
             **({"value": row["value"]} if isinstance(row.get("value"), (bool, int, float)) else
                {"value": row["value"][:200]} if isinstance(row.get("value"), str) else {})}
            for row in left_out[:MAX_ROWS] if isinstance(row, dict)]
    return str(manifest.get("name") or "")[:64], contents, taken


def _persona_text(name: str, raw: bytes) -> str:
    from agents.core.soul_edit import MAX_SOUL_BYTES

    if len(raw) > MAX_SOUL_BYTES:
        raise BundleError("invalid_bundle", f"{name} is over {MAX_SOUL_BYTES} bytes")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise BundleError("invalid_bundle", f"{name} is not UTF-8 text") from exc
