"""
settings_db.py — SQLite-backed settings store for the admin panel.
Seeds defaults from agents.yaml on first init.
"""

import hashlib
import json
import logging
import math
import os
import re
import sqlite3
import sys
import threading
import time
from collections.abc import Callable, Iterable
from contextlib import contextmanager, nullcontext, suppress
from typing import Any, NamedTuple

from agents.core import secret_refs
from agents.core import settings_interpolation as _interp
from agents.core.config_read_errors import report_unreadable
from agents.core.env_config import names_secret
from agents.core.llm import provider_routing as _routing
from agents.core.llm.job_selection import pinnable_providers
from agents.core.llm.model_config import (
    DEFAULT_CLAUDE_MODEL,
    DEFAULT_GEMINI_FLASH_MODEL,
    DEFAULT_GEMINI_PRO_MODEL,
    DEFAULT_LOCAL_MODEL_SETTING,
    HOWARD_OLLAMA_MODEL,
    RETIRED_CLAUDE_DEFAULT,
)
from agents.core.llm.providers import compatible_choices
from agents.core.llm.reasoning_effort import LADDER as REASONING_EFFORT_LADDER
from agents.core.paths import data_path

logger = logging.getLogger("jarvis.settings")
@contextmanager
def defer_model_epoch_invalidation():
    """Keep local-adoption callers compatible; row writes never reset epochs."""
    yield


def _logsafe(value: object) -> str:
    """Neutralize newlines so untrusted values can't forge log records (CWE-117).

    The admin settings category + keys come straight from the request; a value
    containing CR/LF could otherwise inject fake log lines. Stripping the line
    breaks is the standard log-injection remediation.
    """
    return str(value).replace("\r", " ").replace("\n", " ")

DB_PATH = data_path("settings.db")
DEFAULT_REVIEW_MAX_TOKENS = 1024

# ── secret-field encryption at rest (AUD-1 / F2) ──────────────────
# Credential-bearing settings must never sit in settings.db as plaintext. These
# keys are envelope-encrypted at the write boundary (put_category) and decrypted
# transparently on read (get_value / get_category / get_all), reusing the single
# key-managed cipher in agents.core.secrets (Fernet, or its pure-Python fallback
# when 'cryptography' is unavailable). The key lives outside settings.db.
SECRET_KEYS: frozenset[str] = frozenset({
    "twilio_auth_token",
    "notion_integration_token",
    "tuya_secret",
    "gecko_ing_client_secret",
    "gecko_libra_token",
    "stark_ga4_service_account",
})

_ENC_PREFIX = "enc::v1::"  # marks an encrypted settings value (always a JSON string)

_field_cipher = None
_field_cipher_lock = threading.Lock()


def _get_field_cipher():
    """Lazily build the shared at-rest cipher.

    Constructed only when a secret value is actually read or written, so the
    common case (no secrets set) never touches the secret store or its keyfile.
    """
    global _field_cipher
    if _field_cipher is None:
        with _field_cipher_lock:
            if _field_cipher is None:
                from agents.core.secrets import SecretStore
                # Re-resolve data_path at call time so $JARVIS_HOME is honored.
                _field_cipher = SecretStore(path=data_path("security", "secrets.enc"))
    return _field_cipher


def _encrypt_if_secret(key: str, value: Any) -> Any:
    """Encrypt secret-keyed, non-empty string values; pass everything else through.

    Idempotent: an already-encrypted token is returned unchanged. Fails closed —
    if encryption raises we refuse to fall back to storing plaintext.
    """
    if key in SECRET_KEYS and isinstance(value, str) and value:
        if value.startswith(_ENC_PREFIX):
            return value
        return _ENC_PREFIX + _get_field_cipher().encrypt_value(value)
    return value


def _decrypt_if_secret(value: Any) -> Any:
    """Decrypt an encrypted settings token; pass non-encrypted values through.

    On decrypt failure (e.g. a rotated/lost key) returns "" rather than leaking
    ciphertext or crashing the admin panel — the field then reads as unset.
    """
    if isinstance(value, str) and value.startswith(_ENC_PREFIX):
        try:
            return _get_field_cipher().decrypt_value(value[len(_ENC_PREFIX):])
        except Exception:
            logger.warning("Could not decrypt a secret setting (wrong/lost key); returning empty")
            return ""
    return value

# ── schema ────────────────────────────────────────────────────────

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    category TEXT NOT NULL,
    key      TEXT NOT NULL,
    value    TEXT NOT NULL DEFAULT '""',
    label    TEXT NOT NULL DEFAULT '',
    kind     TEXT NOT NULL DEFAULT 'text',
    opts     TEXT NOT NULL DEFAULT '[]',
    PRIMARY KEY (category, key)
);
CREATE TABLE IF NOT EXISTS settings_migrations (
    name       TEXT PRIMARY KEY,
    applied_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS settings_resets (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    at        REAL NOT NULL,
    scope     TEXT NOT NULL,
    before    TEXT NOT NULL,
    after     TEXT NOT NULL,
    undone_at REAL
);
CREATE TABLE IF NOT EXISTS signed_provider_selection (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
    revision INTEGER NOT NULL CHECK(revision>=0),
    record_json TEXT,
    record_hash TEXT
);
INSERT OR IGNORE INTO signed_provider_selection (singleton, revision) VALUES (1, 0);
CREATE TABLE IF NOT EXISTS provider_choice_epoch (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
    epoch INTEGER NOT NULL CHECK(epoch>=0)
);
INSERT OR IGNORE INTO provider_choice_epoch (singleton, epoch) VALUES (1, 0);
CREATE TABLE IF NOT EXISTS custom_endpoints (
    key TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    base_url TEXT NOT NULL,
    model TEXT NOT NULL,
    auth_type TEXT NOT NULL,
    data_policy TEXT NOT NULL,
    revision INTEGER NOT NULL CHECK(revision>0),
    config_revision INTEGER NOT NULL CHECK(config_revision>0),
    admission_proof TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS custom_endpoint_aliases (
    alias_key TEXT PRIMARY KEY,
    alias TEXT NOT NULL,
    endpoint_key TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS custom_endpoint_options (
    endpoint_key TEXT PRIMARY KEY,
    options_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS custom_endpoint_choice (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
    revision INTEGER NOT NULL CHECK(revision>=0),
    active_key TEXT,
    config_revision INTEGER,
    credential_generation INTEGER,
    consent_proof TEXT,
    unknown_price_ack INTEGER NOT NULL DEFAULT 0 CHECK(unknown_price_ack IN (0,1)),
    data_policy_ack INTEGER NOT NULL DEFAULT 0 CHECK(data_policy_ack IN (0,1))
);
INSERT OR IGNORE INTO custom_endpoint_choice (singleton,revision) VALUES (1,0);
DROP TRIGGER IF EXISTS signed_selection_pair_insert;
DROP TRIGGER IF EXISTS signed_selection_pair_update;
DROP TRIGGER IF EXISTS signed_selection_pair_delete;
CREATE TRIGGER IF NOT EXISTS signed_selection_pair_insert
AFTER INSERT ON settings
WHEN NEW.category='llm' AND NEW.key IN ('compatible_provider','compatible_model')
BEGIN
    UPDATE signed_provider_selection SET revision=revision+1, record_json=NULL, record_hash=NULL
    WHERE singleton=1;
    UPDATE custom_endpoint_choice SET revision=revision+1,active_key=NULL,
        config_revision=NULL,credential_generation=NULL,consent_proof=NULL,
        unknown_price_ack=0,data_policy_ack=0 WHERE singleton=1;
    UPDATE provider_choice_epoch SET epoch=epoch+1 WHERE singleton=1;
END;
CREATE TRIGGER IF NOT EXISTS signed_selection_pair_update
AFTER UPDATE OF value ON settings
WHEN NEW.category='llm' AND NEW.key IN ('compatible_provider','compatible_model')
    AND NOT (NEW.key='compatible_provider' AND NEW.value IN
        ('"custom"', '"custom:' || (SELECT active_key FROM custom_endpoint_choice WHERE singleton=1) || '"')
        AND (SELECT active_key FROM custom_endpoint_choice WHERE singleton=1) IS NOT NULL)
BEGIN
    UPDATE signed_provider_selection SET revision=revision+1, record_json=NULL, record_hash=NULL
    WHERE singleton=1;
    UPDATE custom_endpoint_choice SET revision=revision+1,active_key=NULL,
        config_revision=NULL,credential_generation=NULL,consent_proof=NULL,
        unknown_price_ack=0,data_policy_ack=0 WHERE singleton=1;
    UPDATE provider_choice_epoch SET epoch=epoch+1 WHERE singleton=1;
END;
CREATE TRIGGER IF NOT EXISTS signed_selection_pair_delete
AFTER DELETE ON settings
WHEN OLD.category='llm' AND OLD.key IN ('compatible_provider','compatible_model')
BEGIN
    UPDATE signed_provider_selection SET revision=revision+1, record_json=NULL, record_hash=NULL
    WHERE singleton=1;
    UPDATE custom_endpoint_choice SET revision=revision+1,active_key=NULL,
        config_revision=NULL,credential_generation=NULL,consent_proof=NULL,
        unknown_price_ack=0,data_policy_ack=0 WHERE singleton=1;
    UPDATE provider_choice_epoch SET epoch=epoch+1 WHERE singleton=1;
END;
"""

#: Shipped defaults a later build changed: (name, category, key, the old shipped value,
#: the new one). A store still holding the old value gets the new one the first time a
#: build that knows the change starts on it, once: ``settings_migrations`` records it,
#: so an owner who chooses the old value afterwards keeps it. A store holding anything
#: else is the owner's choice and is left alone.
_CHANGED_DEFAULTS: tuple[tuple[str, str, str, Any, Any], ...] = (
    # H315 review: the guest allowlist gained todo (a guest's own plan on its own chat).
    ("llm.guest_tools+todo", "llm", "guest_tools", ["echo", "time"], ["echo", "time", "todo"]),
    # H316: a question from Nerva is part of a turn, not a preview.
    ("channels.pending_inputs_enabled+on", "channels", "pending_inputs_enabled", False, True),
    # T-0.24: the desktop app takes the first one from every program (Quick Entry, desktop/src-tauri/src/hotkey.rs).
    ("voice.talk_key+free", "voice", "talk_key", "mod+shift+space", "mod+shift+m"),
)

#: A setting a later build split off another one: {new: the one it was part of}. A store that
#: already holds the old one seeds the new one with that value, so the split changes nothing there.
SPLIT_FROM: dict[tuple[str, str], tuple[str, str]] = {
    ("channels", "confirm_conversation_changes"): ("channels", "pending_inputs_enabled"),
}

# ── default settings — seed values ────────────────────────────────
_STATUS_FIELDS = (
    "model", "context_detail", "context_pct", "cache_hit", "latency", "tps",
    "compressions", "bg_tasks", "bg_processes", "bg_subagents", "goal",
    "duration", "prompt_elapsed", "idle_since", "focus", "yolo", "stash",
    "battery", "title", "total_tokens",
)

DEFAULTS: list[dict[str, Any]] = [
    # H135: only explicit owner choices; empty preserves device motion defaults.
    dict(category="appearance", key="preferences", value={}, label="Appearance preferences", kind="json"),
    dict(category="display", key="status_bar_fields", value=["latency", "context_detail", "context_pct"],
         label="Visible chat status fields", kind="tags",
         opts=list(_STATUS_FIELDS)),
    # general
    dict(category="general", key="timezone",         value="Europe/Bucharest",    label="Time zone of the owner, an IANA name such as Europe/Bucharest: dates, reminders and the night follow it (scheduled jobs after a restart)", kind="text"),
    dict(category="general", key="wake_words",       value=["nerva","jarvis","hub"], label="Wake words",      kind="tags"),
    dict(category="general", key="dashboard_weather", value=False, label="Automatic dashboard weather from wttr.in (sees your public IP and can infer approximate location)", kind="toggle"),
    dict(category="commands", key="quick_commands", value={}, label="Owner quick commands — JSON aliases or fixed shell commands (execution always needs approval)", kind="json"),
    # H058 — which user-tier slash commands a non-owner may run, per channel ("*" = any)
    # and per scope. Fails closed: {} (and any channel/scope left out) leaves /help and /whoami.
    dict(category="commands", key="user_allowed_commands", value={}, label="Slash commands non-owners may run — JSON {\"telegram\": {\"dm\": [\"status\"], \"group\": []}, \"*\": {...}}; /help and /whoami always, owner commands never", kind="json"),
    # H063 — durable channel route generations. The reset policy is off by default;
    # explicit owner /new and /reset remain available regardless of this mode.
    dict(category="sessions", key="reset_mode", value="none", label="Conversation reset mode", kind="select", opts=["none", "idle", "daily", "both"]),
    dict(category="sessions", key="idle_minutes", value=1440, label="Idle minutes before a new conversation", kind="number"),
    dict(category="sessions", key="daily_hour", value=4, label="Daily conversation reset hour", kind="number"),
    dict(category="sessions", key="reset_by_type", value={}, label="Conversation reset overrides by chat type", kind="json"),
    dict(category="sessions", key="reset_by_channel", value={}, label="Conversation reset overrides by channel", kind="json"),
    dict(category="sessions", key="reset_triggers", value=["/new", "/reset"], label="Owner commands that start a new conversation", kind="tags"),
    dict(category="sessions", key="stall_seconds", value=300, label="No-progress notice after seconds", kind="number"),
    dict(category="sessions", key="stall_channel", value="telegram", label="No-progress notice channel", kind="select", opts=["telegram", "web"]),
    dict(category="sessions", key="store_max_age_days", value=90, label="Retire idle route indexes after days (0 disables)", kind="number"),
    # product — owner-consented posture, default OFF. O26-P2.4 wave 1 wakes the
    # "knows you" stack only after the onboarding/product setting selects it.
    dict(category="product", key="posture", value="off", label="Product posture", kind="select", opts=["off", "companion_wave1", "design_partner"]),
    # llm
    dict(category="llm",     key="backend_type",     value="auto",                label="Backend type",       kind="select",  opts=["auto","lm-studio","ollama"]),
    dict(category="llm",     key="lm_studio_url",    value="http://localhost:1234",  label="LM Studio URL",    kind="text"),
    dict(category="llm",     key="ollama_url",       value="http://localhost:11434", label="Ollama URL",       kind="text"),
    dict(category="llm",     key="default_model",    value=DEFAULT_LOCAL_MODEL_SETTING,  label="Default local model", kind="model-select"),
    dict(category="llm",     key="howard_model",     value=HOWARD_OLLAMA_MODEL,   label="Howard's Ollama model (this machine only; when it is not installed another local model answers and says so)", kind="text"),
    dict(category="llm", key="auxiliary_models", value={}, label="Local auxiliary task models", kind="json"),
    # H379 - {task: {provider, model}}: the cloud a background task may use. Empty = every
    # one stays on this machine. Only PUT /api/model/auxiliary writes it (ROUTE_ONLY).
    dict(category="llm", key="auxiliary_routes", value={}, label="Background tasks allowed a cloud provider (empty = all local)", kind="json"),
    dict(category="llm", key="local_fallbacks", value=[], label="Ordered fallback models, local or cloud (opt-in; at most 4)", kind="json"),
    # H635 - {task: rows}: the ordered fallback models of a background task, apart from the
    # conversation's list. Written where the owner accepts what each row may receive (ROUTE_ONLY).
    dict(category="llm", key="auxiliary_fallbacks", value={}, label="Ordered fallback models per background task (opt-in; at most 4 each)", kind="json"),
    dict(category="llm",     key="temperature",      value=0.7,                   label="Temperature",        kind="slider"),
    dict(category="llm",     key="max_tokens",       value=0,                     label="Max tokens (0 = auto: use the model's loaded context)", kind="number"),
    dict(category="llm",     key="deep_max_tokens",  value=0,                     label="Deep-slot max tokens (0 = auto)", kind="number"),
    dict(category="llm",     key="cloud_fallback",   value="on-demand",           label="Cloud LLM fallback (never: the agents made for a provider, as shipped Vision, Steve and Athena, still use theirs when it has a key; only NERVA_STRICT_LOCAL=1 stops those too)", kind="select",  opts=["never","on-demand","always"]),
    dict(category="llm",     key="gemini_model",     value=DEFAULT_GEMINI_FLASH_MODEL, label="Gemini model",   kind="select",  opts=[DEFAULT_GEMINI_FLASH_MODEL,DEFAULT_GEMINI_PRO_MODEL,"gemini-3.1-pro"]),
    dict(category="llm",     key="claude_model",     value=DEFAULT_CLAUDE_MODEL,      label="Claude model",   kind="text"),
    # H364 — one ladder rung for cloud reasoning, clamped per model at send time.
    # "" (the default) asks for nothing, which is what every install did before.
    dict(category="llm",     key="reasoning_effort", value="",                    label="Reasoning effort for cloud models and LM Studio (empty = ask for nothing; clamped to what each model accepts)", kind="select", opts=["", *REASONING_EFFORT_LADDER]),
    dict(category="llm", key="platform_toolsets", value={}, label="Scheduled model toolset defaults by platform", kind="json"),
    dict(category="llm", key="ollama_num_ctx", value=0, label="Ollama context tokens (0 = probe model parameters)", kind="number"),
    # H634: a local model whose window is smaller is refused when it is chosen (llm/local_fitness.py).
    dict(category="llm", key="min_context_tokens", value=16_384, label="Smallest context a local model may be chosen with (tokens, 2048 or more)", kind="number"),
    dict(category="llm", key="gemini_effort_declarations", value="", label='Gemini effort vocabularies: JSON {"exact-model": ["low", "high"]}', kind="text"),
    dict(category="llm", key="compatible_provider", value="", label="Compatible cloud provider (empty = Gemini)", kind="select", opts=["", *compatible_choices()]),
    # H583 — which upstream provider may serve an OpenRouter request (sent as its
    # `provider` object, to OpenRouter only). data_collection is a privacy control:
    # seeded "deny" so a cloud turn never lands on a provider that stores or trains
    # on prompts unless the owner opts in. Slug lists are validated on write.
    dict(category="llm", key="openrouter_sort", value="", label="OpenRouter: rank upstream providers by (empty = OpenRouter's own balance)", kind="select", opts=["", *_routing.SORTS]),
    dict(category="llm", key="openrouter_only", value=[], label="OpenRouter: only these upstream providers (slugs; empty = any)", kind="tags"),
    dict(category="llm", key="openrouter_ignore", value=[], label="OpenRouter: never these upstream providers (slugs)", kind="tags"),
    dict(category="llm", key="openrouter_order", value=[], label="OpenRouter: try these upstream providers first, the rest as fallbacks (slugs)", kind="tags"),
    # Off: a turn that reads bank figures is answered by a local model or not at all (llm/local_turn.py).
    dict(category="llm", key="bank_figures_cloud_ok", value=False, label="Let a cloud model read bank balances and spending (off = local model only)", kind="toggle"),
    dict(category="llm", key="openrouter_require_parameters", value=False, label="OpenRouter: refuse upstream providers that would drop a request parameter (tools, temperature)", kind="toggle"),
    dict(category="llm", key="openrouter_data_collection", value=_routing.DEFAULT_DATA_COLLECTION, label="OpenRouter: upstream providers that store or train on prompts (deny = never used)", kind="select", opts=list(_routing.DATA_COLLECTION)),
    dict(category="llm", key="responses_cache_retention", value="in_memory", label="OpenAI Responses GPT-4.1 cache retention", kind="select", opts=["in_memory", "24h"]),
    dict(category="llm", key="compatible_model", value="", label="Compatible provider model ID", kind="text"),
    dict(category="llm", key="compatible_prompt_cache_key", value=False, label="Compatible endpoint explicitly supports prompt_cache_key", kind="toggle"),
    dict(category="llm", key="compatible_reasoning_enabled", value=False, label="Compatible endpoint explicitly supports reasoning effort", kind="toggle"),
    dict(category="llm", key="compatible_effort_declarations", value="", label='Compatible effort vocabularies: JSON {"exact-model": ["low", "high"]}', kind="text"),
    dict(category="llm", key="vision_model_capabilities", value=[], label="Selected image model capability declarations: JSON rows with backend, base_url, model and supports_vision", kind="json"),
    # H522 - read by routers/composer_vision.py. auto is what the hub did before the setting. described: a second
    # model gets the text of the picture, so it is a choice.
    dict(category="llm", key="image_input_mode", value="auto", label="Images attached in the app (auto = the agent's own model when it runs in Ollama or the vision role is auto, and it reads images, else the vision model answers; native = only the agent's own model; described = a vision model writes a description and the agent answers from it)", kind="select", opts=["auto", "native", "described"]),
    dict(category="llm",     key="reasoning_effort_overrides", value="",          label="Reasoning-effort overrides — JSON {\"model-prefix\": [\"low\",\"high\"]}; an empty list silences the parameter for that model", kind="text"),
    dict(category="llm",     key="control_enabled",  value=True,                  label="LM Studio control (start/load/unload)", kind="toggle"),
    dict(category="llm",     key="chat_control",     value=True,                  label="LM Studio control via chat",            kind="toggle"),
    dict(category="llm",     key="hybrid_local_max", value=131072,                 label="Local routing threshold — prompts up to N input tokens stay local (0 = unlimited)", kind="number"),
    dict(category="llm",     key="daily_cost_cap_usd", value=0,                 label="Daily cloud spend cap (USD, 0 = no cap) — over it, routing degrades to local", kind="number"),
    # H286 — a second limit beside the daily one: it only refuses more (agents/core/llm/turn_cost.py).
    dict(category="llm",     key="turn_cost_cap_usd", value=0,                  label="Most one answer may spend on cloud models (USD, 0 = only the daily cap); its agents, tools and sub-agents count together", kind="number"),
    # H378 — choosing a model whose output costs at least this much asks for an explicit
    # confirmation, on every surface that picks a model (agents/core/llm/selection_guards.py).
    dict(category="llm",     key="cost_confirm_usd_per_mtok", value=40,          label="Ask before choosing a model whose output costs at least this many USD per million tokens (0 = never ask)", kind="number"),
    # H369 — off as shipped: it is a request to the internet that nobody asked for at that moment.
    dict(category="llm",     key="model_catalog_refresh", value=False,           label="Read the public model list (names, limits, list prices) from models.dev once a day. Off: only when you ask. The request holds nothing of yours", kind="toggle"),
    dict(category="llm",     key="hybrid_flash_max", value=1000000,                label="Cloud Flash routing threshold — above N input tokens escalates to Pro (0 = unlimited)", kind="number"),
    dict(category="llm",     key="tool_loop_enabled", value=False,                  label="Agent tool loop (experimental)", kind="toggle"),
    dict(category="llm", key="kanban", value=False, label="Owner Kanban board tools; worker dispatch has a separate opt-in setting", kind="toggle"),
    dict(category="llm", key="kanban_dispatch", value=False, label="Governed Kanban worker dispatch (also requires board tools and agent tool loop)", kind="toggle"),
    dict(category="llm", key="kanban_network_attachments", value=False, label="Kanban URL attachments (requires separate approval for each URL and redirect)", kind="toggle"),
    dict(category="llm", key="kanban_auto_subscribe", value=False, label="Tell the chat in which a Kanban card is made how the card goes on (a line, never a turn)", kind="toggle"),
    dict(category="llm", key="kanban_max_workers", value=2, label="Maximum concurrent Kanban workers across all agents", kind="number"),
    dict(category="llm", key="kanban_max_workers_per_agent", value=1, label="Maximum concurrent Kanban workers per agent", kind="number"),
    # H467: a card may carry its own limit (max retries), which wins over this one.
    dict(category="llm", key="kanban_failure_limit", value=2, label="Stop a Kanban card after this many failed attempts in a row, until you unblock it (1-20)", kind="number"),
    # H469: what the local model may be asked for the board: Estimate, Specify, Split and the hub's own pass over Triage.
    dict(category="llm", key="kanban_planning_daily", value=40, label="Ask the local model to plan Kanban cards at most this many times a day (0 = never, up to 1000)", kind="number"),
    dict(category="llm", key="kanban_auto_decompose_per_tick", value=1, label="With automatic planning on for the board: Kanban cards in Triage planned per pass (1-10)", kind="number"),
    # H471: when a card is shown as stuck. They only change what is said, never what runs.
    dict(category="llm", key="kanban_diag_blocked_hours", value=24, label="Say that a blocked Kanban card waits for you after this many hours without a comment (1-8760)", kind="number"),
    dict(category="llm", key="kanban_diag_ready_minutes", value=30, label="Say that a ready Kanban card is not started after this many minutes (1-10080)", kind="number"),
    dict(category="llm", key="kanban_diag_block_cycles", value=3, label="Say that a Kanban card goes round in circles after it was blocked again this many times in a day (2-100)", kind="number"),
    dict(category="llm", key="operating_guidance", value={"enabled": True, "flags": {}, "platform_overrides": {}, "agents": {}},
         label="Model operating guidance: enabled, independent flags, per-agent overrides and channel presentation", kind="json"),
    # Native execute_code remains owner opt-in. Sessions follow that switch by default;
    # the image is needed only for persistent Docker kernels, not one-shot execution.
    dict(category="llm", key="execute_code", value=False, label="Offer native code execution to the owner (on: restart to apply; off: at once)", kind="toggle"),
    # H400: off = delegate_task is not registered (read at composition: restart to apply).
    dict(category="llm", key="delegate_task", value=False, label="Offer delegate_task to the owner's operator turns: the model starts isolated sub-agents (on: restart to apply; off: at once; refused while the Action Kernel is on)", kind="toggle"),
    dict(category="llm", key="execute_code_sessions", value=True, label="Keep native code variables across cells when enabled", kind="toggle"),
    dict(category="llm", key="execute_code_image", value="", label="Digest-pinned Docker image for persistent code sessions", kind="text"),
    # H540: read at each call. Each new session there waits for the owner's yes (code_requests.py).
    dict(category="llm", key="execute_code_target", value="", label="Run code sessions in Docker on this declared SSH machine, by its name (empty = on this computer)", kind="text"),
    dict(category="llm", key="execute_code_mode", value="project", label="Native code context mode", kind="select", opts=["project", "strict"]),
    dict(category="llm", key="execute_code_project_root", value="", label="Absolute project folder available to owner code execution (empty = no project copy)", kind="text"),
    dict(category="llm", key="execute_code_env_passthrough", value=[], label="Host environment variable names allowed for declared code skills (names only)", kind="tags"),
    dict(category="llm", key="execute_code_max_kernels", value=4, label="Code sessions kept running at once; the one unused longest ends first (1-32, restart to apply)", kind="number"),
    dict(category="llm", key="execute_code_idle_ttl", value=900, label="End a code session that was not used for this many seconds (30-86400, restart to apply)", kind="number"),
    dict(category="llm",     key="tool_loop_max_iterations", value=8,               label="Agent tool-loop model-turn cap", kind="number"),
    dict(category="llm",     key="tool_loop_context_tokens", value=0,               label="Agent tool-loop context budget (tokens; 0 = 75% of the model window)", kind="number"),
    dict(category="llm",     key="tool_loop_per_tool_cap", value=0,                 label="Agent tool-loop calls per tool per turn (0 = no cap; todo is not capped)", kind="number"),
    # H486 — Hermes' two named per-turn ceilings ship on at 50 (0 = this ceiling off).
    dict(category="llm",     key="tool_loop_web_search_cap", value=50,              label="Web searches per turn (0 = no ceiling)", kind="number"),
    dict(category="llm",     key="tool_loop_subagent_spawn_cap", value=50,          label="Sub-agents one tool-loop turn may start through delegate_task (0 = no ceiling; HTTP spawns are not in a turn)", kind="number"),
    # G8 (H585): progressive tool disclosure — a large offer's MCP tools go behind tool_search.
    dict(category="llm",     key="tool_search", value="auto",                       label="Tool search: put tools behind tool_search (auto = MCP tools over the budget, and Nerva's own when the model has no room; off = send every tool)", kind="select", opts=["auto", "on", "off"]),
    dict(category="llm",     key="tool_search_threshold_pct", value=5,              label="Tool search budget (% of the model's context window)", kind="number"),
    dict(category="llm",     key="tool_search_max_tokens", value=4000,              label="Tool search budget ceiling (tokens)", kind="number"),
    # H298: what of a tool's answer reaches the model, and how long the rest stays readable.
    dict(category="llm",     key="tool_result_thresholds", value={},                label="Most bytes of a tool's answer that go into the conversation, by tool - JSON {\"web_extract\": 20000}; the rest is kept in a file the model can read", kind="json"),
    dict(category="llm",     key="tool_result_context_window", value=0,            label="Model window that the size of tool answers is measured against (tokens; 0 = the window of the model that answers)", kind="number"),
    dict(category="llm",     key="tool_result_retention_seconds", value=86400,     label="Keep the file of a long tool answer for (seconds, 60-31536000, restart to apply)", kind="number"),
    dict(category="llm",     key="tool_result_max_files", value=512,               label="Files of long tool answers to keep (1-100000, restart to apply)", kind="number"),
    dict(category="llm",     key="registry_planning_enabled", value=False,         label="Name a capability that was asked for and is not there, from the list of what this hub can do, before the model plans around it", kind="toggle"),
    dict(category="llm",     key="tool_loop_stall_halt_enabled", value=False,        label="Stop stalled tool loops at failure/no-progress thresholds (off = guidance only)", kind="toggle"),
    dict(category="llm",     key="skills_in_prompt", value=True,                    label="List skill commands in the model prompt", kind="toggle"),
    # H594: read the project's AGENTS.md / CLAUDE.md / .cursorrules into the turn (scanned, bounded, tainting).
    # H218: the project folder whose convention files H594 reads (inside the file roots; empty = the first root).
    # Only that: file tools and the terminal still resolve relative paths from the first root.
    dict(category="llm",     key="project_dir",      value="",                      label="Project folder whose convention files are read (inside the file roots; file tools still start at the first root)", kind="text"),
    dict(category="llm",     key="project_context_files", value=True,               label="Read the project's convention files (AGENTS.md, CLAUDE.md, .cursorrules)", kind="toggle"),
    dict(category="llm",     key="guest_tools", value=["echo", "time", "todo"],      label="Tools offered to a guest on an inbound channel (never a gated one)", kind="tags"),
    dict(category="llm",     key="inbound_actuation", value=False,                  label="Offer gated (approval-bound) tools to the owner on inbound channels", kind="toggle"),
    dict(category="llm",     key="internal_actuation", value=False,                 label="Offer gated (approval-bound) tools to unattended turns (heartbeats, jobs)", kind="toggle"),
    # H301 — the owner's toolsets (includes followed recursively, a cycle refused) and the
    # tools a turn on each channel may be offered: a channel's list narrows, never widens.
    dict(category="llm",     key="custom_toolsets", value={},                       label='Custom toolsets: JSON {"name": {"tools": [...], "includes": [...]}}', kind="json"),
    dict(category="llm",     key="channel_tools", value={},                         label='Tools each channel may be offered: JSON {"telegram": ["web_*", "@toolset"]} (narrows, never widens)', kind="json"),
    # H542 — what a conversation an editor opened (nerva acp) may be offered: the coding tools.
    dict(category="llm",     key="editor_tools", value=["@basic", "@files", "@terminal", "@code", "@web", "@recall", "@skills", "@notes", "@checklist", "clarify", "vision_analyze"], label="Tools offered to a chat in your code editor: tool names, patterns or @toolset (narrows, never widens)", kind="tags"),
    # H076 — the model, effort, personality, instructions and example messages of a channel or
    # one chat ("telegram:42"). A cloud model here needs llm.chat_cloud_models as well.
    dict(category="llm",     key="channel_overrides", value={},                     label='Model, reasoning, personality, skills, verbosity and instructions per channel: JSON {"telegram": {"provider": "ollama", "model": "...", "system_prompt": "..."}}', kind="json"),
    # H260 — one agent's own model and on/off switch, everywhere or on one surface; it lies
    # over agents.yaml and cannot widen the agent's approved models.
    dict(category="llm",     key="agent_overrides", value={},                       label='Model and on/off switch of one agent: JSON {"friday": {"provider": "ollama", "model": "...", "channels": {"telegram": {"enabled": false}}}} (Agents → an agent → Settings)', kind="json"),
    dict(category="llm",     key="chat_cloud_models", value=False,                  label="Let /model and channel choices pick a cloud model (messages then leave this machine)", kind="toggle"),
    dict(category="llm",     key="gpu_handoff", value=True,                         label="Unload the chat model for a picture made on this computer, and load it again after it (off = both share the graphics card)", kind="toggle"),
    dict(category="llm",     key="model_pull_max_gb", value=20,                    label="Local model pull size cap (GB) — a governed Ollama pull whose layers exceed it is refused", kind="number"),
    # agents — per-agent model-call ceilings (Hermes absorption 5c). The flat ceiling
    # was read by the orchestrator but never seeded, so the HUD could not see it; the
    # reasoning ceiling is the floor a thinking model gets on the local deep route.
    # Both stay finite: the orchestrator clamps them to 1..3600 s (containment).
    dict(category="agents",  key="agent_timeout_seconds",     value=120, label="Per-agent model-call ceiling (s)", kind="number"),
    dict(category="agents",  key="reasoning_timeout_seconds", value=600, label="Ceiling for the local deep / thinking route (s); 0 = default 600", kind="number"),
    dict(category="agents",  key="clarify_timeout_seconds", value=3600, label="How long an agent waits for your answer to its question in a chat (seconds, 30-86400)", kind="number"),
    dict(category="agents", key="disabled_toolsets", value=[], label="Toolset groups unavailable to scheduled models", kind="tags"),
    # voice
    dict(category="voice",   key="stt_model_size",   value="medium",              label="STT model size",     kind="select",  opts=["tiny","base","small","medium","large"]),
    dict(category="voice",   key="stt_language",     value="ro",                  label="STT language",       kind="text"),
    dict(category="voice",   key="tts_voice",        value="auto",                label="TTS voice (auto: the first voice this computer has for the language, Piper then Kokoro, else Edge, a Microsoft cloud service)", kind="text"),
    # H524 — one server that speaks the OpenAI API (voice "openai"): agents/core/voice/openai_speech.py.
    dict(category="voice",   key="speech_server_url", value="",                  label="Speech server with the OpenAI API, for the voice openai: http://127.0.0.1:8880/v1, one on your home network, or https://api.openai.com/v1 (the text then goes to OpenAI)", kind="text"),
    dict(category="voice",   key="speech_server_model", value="",                label="Model the speech server is asked for (empty: tts-1; at OpenAI gpt-4o-mini-tts)", kind="text"),
    dict(category="voice",   key="speech_server_voice", value="",                label="Voice the speech server is asked for by the voice openai (empty: at OpenAI alloy; any other server needs a name)", kind="text"),
    dict(category="voice",   key="persona_voice_consent", value=False,           label="Allow cloned, persona and unclassified voices (each also needs your consent: Admin, Support Voice)", kind="toggle"),
    # H247 — which surfaces may open a microphone (agents/core/voice/mic.py). "host" is the
    # hub's own always-on wake-word listener: off until the owner adds it here.
    dict(category="voice",   key="mic_surfaces",     value=["hud", "mobile"],    label="Surfaces allowed to open a microphone (hud, mobile; add host for the hub's always-on wake word)", kind="tags", opts=["host", "hud", "mobile"]),
    # H222 — the hub's own window that says so (agents/core/voice/cue.py).
    dict(category="voice",   key="mic_cue",          value=True,                 label="Show a small sign on this computer's screen, in front of every window, while a microphone is open", kind="toggle"),
    # H611 — the hub's own microphone and loudspeaker. A page has its own switch (Voice settings, BARGE-IN).
    dict(category="voice",   key="talk_over",        value="stop",               label="What talking over an answer does on the hub's own loudspeaker (stop: ends the answer; quiet: only the voice stops and the answer is written to its end; off: nothing)", kind="select", opts=["stop", "quiet", "off"]),
    # H532 — how every voice client is steered (agents/core/voice/client_config.py).
    dict(category="voice",   key="stop_phrases",     value=["stop", "gata", "oprește-te", "stop listening"], label="Phrases that end a voice conversation when you say nothing else (empty: none does)", kind="tags"),
    dict(category="voice",   key="cues",             value=True,                 label="Play short tones in a voice conversation: speak now, heard, still working, over", kind="toggle"),
    dict(category="voice",   key="talk_key",         value="mod+shift+m",        label="Key to talk on every page: hold it and speak (mod is Ctrl, on a Mac also Cmd; empty: none)", kind="text"),
    dict(category="voice",   key="silence_ms",       value=0,                    label="Pause that ends what you say, in milliseconds (500 to 5000; 0: 1100 on a page, 1500 at the hub's own microphone)", kind="number"),
    dict(category="voice",   key="sentence_streaming", value=False,               label="Sentence-level TTS streaming (H5.16) — speak the reply sentence-by-sentence so audio starts sooner", kind="toggle"),
    dict(category="voice",   key="dictation_cleanup", value=False,                label="Dictation cleanup (0.24) — strip fillers/stutters + spoken punctuation from STT transcripts", kind="toggle"),
    dict(category="voice",   key="stt_echo_transcripts", value=False,             label="Echo voice-note transcripts on chat channels (H071) — say back what was heard before answering it", kind="toggle"),
    # H528 — how much of a reply is spoken on a chat channel (agents/core/channels/spoken_reply.py).
    dict(category="voice",   key="spoken_reply_max_chars", value=6000,           label="How much of a reply a voice note reads aloud, in characters (200 to 20000; 6000 is about seven minutes). With a cloud voice this text goes to that service", kind="number"),
    # H613 — local voices. Piper models live in piper_model_dir (a directory of data files a fixed
    # program loads; empty = <data>/voice/piper). local_only keeps speech on this machine (Piper, Kokoro,
    # XTTS or a speech server on this computer; never edge, ElevenLabs, Fish or the TTS command, whose
    # locality the hub cannot check). The command providers make the hub run a program, so
    # only their own route writes them (ROUTE_ONLY) and a set waits for a human's approval.
    dict(category="voice",   key="local_only",       value=False,                 label="Keep speech on this machine: only Piper, Kokoro, XTTS or a speech server on this computer speak; never a cloud voice, and never the TTS command (the hub cannot check where a command sends the text) (H613)", kind="toggle"),
    dict(category="voice",   key="piper_model_dir",  value="",                    label="Piper voice models directory (absolute path holding <name>.onnx + <name>.onnx.json; empty = <data>/voice/piper)", kind="text"),
    dict(category="voice",   key="stt_command_provider", value="", label="Named STT command provider (empty selects the legacy command)", kind="text"),
    dict(category="voice",   key="stt_engine",       value="auto",                label="Speech-to-text engine (auto: faster-whisper, else the approved STT command; server: your own transcription server and nothing else)", kind="select", opts=["auto", "whisper", "command", "server"]),
    # H529 — the engine "server": agents/core/voice/transcribe_server.py.
    dict(category="voice",   key="stt_server_url",   value="",                    label="Transcription server with the OpenAI API, for the engine server: http://127.0.0.1:8000/v1 or one on your home network. What you say goes to it; no service of the internet is accepted", kind="text"),
    dict(category="voice",   key="stt_server_model", value="",                    label="Model the transcription server is asked for (empty: whisper-1)", kind="text"),
    dict(category="voice",   key="tts_command",      value={},                    label="TTS command provider (an approved program; Console → Admin → Settings → Voice → Command providers)", kind="json"),
    dict(category="voice",   key="stt_command",      value={},                    label="STT command provider (an approved program; Console → Admin → Settings → Voice → Command providers)", kind="json"),
    # H534: with this on and a satellite paired, the hub opens this port for it (voice/room_voice.py).
    dict(category="voice",   key="wyoming_enabled",  value=False,                 label="Listen for the room satellites you have paired (Support Voice, Room satellites)", kind="toggle"),
    dict(category="voice",   key="wyoming_host",     value="127.0.0.1",           label="Address of this computer that room satellites connect to, such as 192.168.1.20 (127.0.0.1: only programs on this computer)", kind="text"),
    dict(category="voice",   key="wyoming_port",     value=10700,                 label="Port that room satellites connect to", kind="number"),
    # security
    dict(category="security",key="data_training_ack", value={}, label="Audited unattended provider acknowledgments", kind="json"),
    dict(category="security",key="data_training_role_ack", value={}, label="Audited model role acknowledgments", kind="json"),
    dict(category="security",key="website_blocklist", value={"enabled": False, "domains": [], "shared_files": []},
         label="Owner website blocklist: JSON enabled, domains and shared_files; URL-taking tools refuse matches", kind="json"),
    # H676: agents/core/kernel/unattended.py names the doors; nothing here can approve.
    dict(category="security",key="unattended_policy", value={}, label="What becomes of a request that needs approval when nobody is there to answer it: JSON {\"webhook\": \"deny\"}. queue = a card waits for you (default), deny = refused at once. Doors: webhook, widget, api-guest, mcp-guest, room-peer, a2a, satellite, job-task, job-script, job-url-monitor; and your own work: api-owner, mcp-owner, job-turn, heartbeat, loop, board, discussion", kind="json"),
    # H645: the same restrictions for programs the hub starts (agents/core/security/child_network.py).
    dict(category="security",key="child_network_hosts", value=[],               label="The only hosts these programs may reach: commands on this machine, scripts, hooks, local MCP servers, pulled tests (host names or *.example.com; empty = every host your website blocklist leaves)", kind="tags"),
    dict(category="security",key="child_network_open", value=[],                label="Programs that start with this machine's own network although you restrict where Nerva may connect (as the refusal names them: terminal:local-host, terminal:NAME for an SSH machine, mcp:NAME, hooks, code, lsp, oracle, second-brain, drive-sync, hermes; neither list applies to them; empty = none)", kind="tags"),
    dict(category="security",key="guardrails_mode",  value="WARN",                label="Guardrails mode",    kind="select",  opts=["WARN","REDACT","BLOCK"]),
    dict(category="security",key="scan_input",       value=True,                  label="Scan user input",    kind="toggle"),
    dict(category="security",key="scan_output",      value=True,                  label="Scan LLM output",    kind="toggle"),
    # H507: warn-only; code the agent writes is checked for known-dangerous patterns.
    dict(category="security",key="code_guidance",    value=True,                  label="Warn when code the agent writes has a known-dangerous pattern", kind="toggle"),
    # H508: pre-command content scanner availability policy (default True = fail-open; False = fail-closed with synthesized HIGH finding).
    dict(category="security",key="command_scanner_fail_open", value=True,         label="Fail open when the pre-command content scanner hits an internal error (off = fail closed with a synthesized HIGH finding)", kind="toggle"),
    dict(category="security",key="sandbox_timeout",  value=30,                    label="Sandbox timeout (s)",kind="number"),
    dict(category="security",key="sandbox_memory",   value=256,                   label="Sandbox max memory (MB)",kind="number"),
    dict(category="security",key="sandbox_max_tool_calls", value=50,            label="Most tool calls one run of model-written code may make (1-10000, restart to apply)", kind="number"),
    # H035/H493: which service each key belongs to (agents/core/security/credential_boundary.py).
    dict(category="security",key="credential_bindings", value=[],                label="Keys a script or a local MCP server may use without holding them: NAME https://host, then optional header=, methods=GET+POST, base_env= (needed for an MCP server) (separate entries with a comma; the child gets a token, the hub puts the key in only for that host; a method listed here runs without asking you each time; empty = none)", kind="tags"),
    dict(category="security",key="refuse_raw_child_keys", value=True,            label="Refuse to start a local MCP server that would hold a real key in its environment or command (off = start every one and list it in the network monitor)", kind="toggle"),
    dict(category="security",key="raw_key_servers", value=[],                    label="Local MCP servers that may hold their real keys themselves (server names, acp:NAME for one an editor brings; they are listed in the network monitor; empty = none)", kind="tags"),
    dict(category="security",key="sandbox_temp_dir", value="",                    label="Sandbox work directory root (absolute path; JARVIS_EXEC_TEMP_DIR overrides this field; empty = TMPDIR, TMP, TEMP, then the managed cache under the data root; only the managed cache is pruned after the age below; a directory chosen here or through the environment is yours and never pruned; to keep a pruned cache on a bigger disk, move the data root (JARVIS_HOME) or bind-mount cache/exec, since a linked cache is not pruned; restart to apply)", kind="text"),
    dict(category="security",key="sandbox_temp_max_age_hours", value=72,          label="Prune the managed sandbox cache's idle run directories after (hours, 1-8760)", kind="number"),
    # memory
    dict(category="memory",  key="max_turns",        value=100,                   label="Max turns per session",kind="number"),
    # H413: name a session from its first message (then once by the local model, or the cloud chosen for titles).
    dict(category="memory",  key="session_titles",   value=True,                  label="Title sessions from their first message", kind="toggle"),
    # H218: archive chats idle for this many days (0 = never); H262: by the lifecycle sweep.
    dict(category="memory",  key="auto_archive_days", value=0,                    label="Archive chats idle for this many days (0 = never; pinned chats are never archived)", kind="number"),
    # H435: who may read a conversation kept on a hub that has both an owner and a user credential.
    dict(category="memory",  key="guest_conversations", value="own",             label="People signed in with the user token (own = they keep to conversations of their own; shared = they also see and continue the owner's)", kind="select", opts=["own","shared"]),
    dict(category="memory",  key="context_window",   value=6,                     label="Context window (turns)",kind="number"),
    dict(category="memory",  key="message_timestamps", value=False,                label="Show the model when each message was sent", kind="toggle"),
    dict(category="memory",  key="context_compression", value=False,              label="Compress long context (hot path)", kind="toggle"),
    dict(category="memory",  key="compression_max_tokens", value=2000,            label="Context compression budget (tokens)", kind="number"),
    # H434: read for each request, so the next message uses a new choice (agents/core/context_engines.py).
    dict(category="memory",  key="context_engine", value="summary", label="When a long conversation is compressed, older messages: become one summary (summary), are left out (recent), or stay word for word where they share words with your message (matching)", kind="select", opts=["summary", "recent", "matching"]),
    dict(category="memory",  key="compaction_notices", value=True, label="Say beside a reply when the conversation summary was late", kind="toggle"),
    dict(category="memory",  key="compression_max_attempts", value=3,             label="Maximum compaction attempts before provider evidence (1-10)", kind="number"),
    dict(category="memory",  key="compression_preflight_timeout_seconds", value=120, label="Maximum seconds for one context compaction pass", kind="number"),
    dict(category="memory",  key="compression_idle_after_seconds", value=0,        label="Compact on session resume after idle seconds (0 = off)", kind="number"),
    dict(category="memory",  key="compression_micro_compact", value=False,         label="Roll older replies into a durable prompt summary after a turn (your own messages stay word for word, up to half the compression budget)", kind="toggle"),
    dict(category="memory",  key="compression_micro_every_n_turns", value=1,       label="Post-turn micro-compaction cadence", kind="number"),
    dict(category="memory",  key="compression_micro_defrag_threshold_tokens", value=2000, label="Rolling summary defragmentation threshold (tokens)", kind="number"),
    # H427: fail closed when the pre-compression checkpoint did not land (Hermes compression.checkpoint_required).
    dict(category="memory",  key="compression_checkpoint_required", value=False, label="Keep the transcript uncompressed unless its evicted turns were archived", kind="toggle"),
    dict(category="memory",  key="compression_extract_facts", value=False,       label="Before older messages are compressed, have the local model read them for lasting facts (each waits for approval; needs living memory). With the setting above on, nothing is compressed until that is done", kind="toggle"),
    dict(category="memory",  key="compression_summarizer", value=False,           label="Model-written summaries of older turns (local model, or the cloud chosen in the Model Panel)", kind="toggle"),
    dict(category="memory",  key="compression_keep_first", value=0,               label="Protect first N turns from compression", kind="number"),
    # Two-tier compaction. Fractions of the MODEL's own window rather than a
    # token count, because 32k and 200k are different products and one number
    # would be wrong for both. Only consulted on the compaction path
    # (ContextCompressor.compact); the older token-budget path is unchanged.
    dict(category="memory",  key="compaction_soft",  value=0.6,                   label="Compaction: drop images above this fraction of the model window", kind="slider"),
    dict(category="memory",  key="compaction_hard",  value=0.85,                  label="Compaction: summarize older turns above this fraction", kind="slider"),
    # 4 is the value the hot path has always used (ContextCompressor.keep_recent).
    # Named here rather than borrowed from memory.context_window, which answers a
    # different question — how many turns to FETCH, not how many to protect.
    dict(category="memory",  key="compaction_protect_last", value=4,               label="Compaction: protect the last N turns from summarization", kind="number"),
    # H12.15 — one local backup a night, pruned to a week. ON by default, unlike
    # every other scheduled capability, because the failure directions differ:
    # retention DELETES (a wrong default loses data) while a backup PRESERVES (a
    # wrong default costs disk, and the prune bounds that).
    dict(category="memory",  key="backup_auto_enabled", value=True,                label="Nightly local backup", kind="toggle"),
    dict(category="memory",  key="backup_keep",     value=7,                     label="Backups to keep", kind="number"),
    dict(category="memory",  key="compression_summary_max_tokens", value=256,     label="Compression summary budget (tokens)", kind="number"),
    # H674 — a compaction summary never holds a turn past this; the summarizer is cut after this long quiet.
    dict(category="memory",  key="compression_max_turn_hold_seconds", value=10,   label="Wait at most this many seconds for a conversation summary before answering (0 = never wait)", kind="number"),
    dict(category="memory",  key="compression_summary_idle_seconds", value=60,    label="Stop a conversation summary that sends nothing for this many seconds", kind="number"),
    # Howard's import: which senders of a chat export are the owner (ingestion/owner_names.py).
    dict(category="memory",  key="export_owner_names", value="", label="Your names in chat exports, exactly as WhatsApp and Facebook show them (separated by commas, or by semicolons if a name has a comma)", kind="text"),
    dict(category="memory",  key="persist",          value=True,                  label="Persist to disk",    kind="toggle"),
    dict(category="memory",  key="checkpoint_every", value=5,                     label="Save the state of the conversations after this many answers (1-1000)", kind="number"),
    dict(category="memory",  key="cross_channel_sessions", value=False,           label="One conversation for the app and your own direct chats elsewhere, such as Telegram (never with a group, a visitor or a webhook)", kind="toggle"),
    dict(category="memory", key="vector_backend", value="environment",
         label="Search memory (environment: VECTOR_BACKEND, else sqlite; sqlite: indexed text in a file on this computer; memory: empty after a restart; qdrant: indexed text sent to the service at QDRANT_URL; restart to apply; a change here is no migration: nerva memory move or the Remember page takes the texts along)",
         kind="select", opts=["environment", "memory", "sqlite", "qdrant", "off"]),
    # H600: the one address outside this computer the owner agreed to send search memory to.
    dict(category="memory", key="provider_consent", value="",
         label="Memory service on another computer you agreed to (name:port, as in QDRANT_URL)", kind="text"),
    # O26-P0.3 (F2): long-term recall was read via get_setting but never seeded,
    # so it could not be enabled from the admin UI at all (put_category refuses
    # unknown keys). Default stays OFF — the Product Posture / onboarding
    # consent step (O26-P2.4) is what flips it deliberately.
    dict(category="memory",  key="recall_enabled",   value=False,                 label="Long-term recall in prompts", kind="toggle"),
    dict(category="memory",  key="recall_top_k",     value=5,                     label="Recall hits per prompt", kind="number"),
    dict(category="memory",  key="decay_candidate_threshold", value=0,            label="Count a memory as fading below this activation in the nightly report (nothing is deleted by it)", kind="number"),
    # H428 — the hard bound on the pre-turn recall (embedding + fused search), as
    # Hermes bounds a memory prefetch at 8 s. Validated in Orchestrator._recall_timeout_s.
    dict(category="memory",  key="recall_timeout_s", value=8,                     label="Recall time limit (seconds)", kind="number"),
    # H433 — rewrite the message into one grounded retrieval question with the
    # strict-local model before recall. Off by default: it costs a model call.
    dict(category="memory",  key="recall_query_rewrite", value=False,              label="Reword the memory search with a model (local, or the cloud chosen in the Model Panel)", kind="toggle"),
    # H447 — the strict-local model reads the owner's message for lasting facts; each one
    # waits for the owner in Memory. Off by default: it costs a model call per message.
    dict(category="memory",  key="fact_extraction",  value=False,                 label="Look for facts in my messages with the local model (each waits for approval)", kind="toggle"),
    # H422 — the owner's switch for the curated memory (the agent notes and the user profile):
    # off, no prompt carries the core block and the memory tool refuses; the rings stay on
    # disk. Its own row, so no product posture overrides it (the wave-1 postures force
    # cognition.memory_enabled on); only POST /api/memory/switch writes it (ROUTE_ONLY).
    dict(category="memory",  key="core_enabled",     value=True,                  label="Curated memory in prompts: the agent notes and the user profile (nerva memory off|on)", kind="toggle"),
    dict(category="memory", key="write_approval", value=False,
         label="Review writes from post-turn learning, /refine, the memory tool and /api/memory/remember (including MCP) before saving", kind="toggle"),
    # O26-P0.3 (F2): the H21 cognition subsystem read cognition.* flags that were
    # never seeded — un-toggleable from the product. Master OFF (default-off
    # discipline); sub-flags ON so flipping the single master wakes the layer
    # (sub_enabled = master AND sub, agents/core/cognition/facade.py).
    dict(category="cognition", key="enabled",             value=False, label="Cognition master switch (H21)", kind="toggle"),
    dict(category="cognition", key="honesty_enabled",     value=True,  label="Honesty / anti-sycophancy axis", kind="toggle"),
    dict(category="cognition", key="affect_enabled",      value=True,  label="Persona mood (affect)",          kind="toggle"),
    dict(category="cognition", key="memory_enabled",      value=True,  label="Living memory",                  kind="toggle"),
    dict(category="cognition", key="learning_enabled",    value=True,  label="Cognition learning loop",        kind="toggle"),
    dict(category="cognition", key="personality_enabled", value=True,  label="Personality ensemble",           kind="toggle"),
    # review_enabled (H20 learning loop) was read via cog.sub_enabled("review_enabled")
    # everywhere but had no DEFAULTS row, so it was invisible/unsettable from the admin
    # settings API. Adding it here is additive only: get_setting already defaulted
    # missing keys to False, so this row changes nothing at runtime — it just makes
    # the existing gate visible and toggleable.
    dict(category="cognition", key="review_enabled",      value=False, label="Per-turn background review (H20 learning loop)", kind="toggle"),
    # Learning budgets are seeded only for missing rows, preserving each profile's choices.
    dict(category="learning", key="review_max_tokens", value=DEFAULT_REVIEW_MAX_TOKENS, label="Review answer budget in tokens (1–32768; a cut-off review names this)", kind="number"),
    dict(category="learning", key="review_daily_budget", value=20, label="Reviews a day, per-turn and /refine together (0 = none)", kind="number"),
    dict(category="learning", key="review_cadence", value="every_turn", label="Per-turn review cadence", kind="select", opts=["every_turn", "every_n_turns", "idle_gap"]),
    dict(category="learning", key="review_every_n", value=3, label="Review every N turns (cadence every_n_turns)", kind="number"),
    dict(category="learning", key="review_idle_gap_s", value=90, label="Seconds between reviews (cadence idle_gap)", kind="number"),
    dict(category="learning", key="review_max_facts", value=3, label="Facts a review may keep, per ring (0 = none; corrections are capped apart)", kind="number"),
    dict(category="learning", key="review_tools", value=["memory", "skill_propose"], label="Tools a review may use, of the ones its turn was offered: memory, skill_propose (never adds one; empty = no reviews)", kind="tags"),
    dict(category="learning", key="curator_stale_days", value=30, label="Mark eligible curator skills stale after idle days (1-36500)", kind="number"),
    dict(category="learning", key="curator_archive_days", value=90, label="Archive eligible curator skills after idle days (1-36500; moves recoverable bytes)", kind="number"),
    dict(category="learning", key="curator_purge_days", value=0, label="Minimum archive age for explicit owner-approved curator purge (days, 0 = disabled; never automatic)", kind="number"),
    dict(category="learning", key="auto_promote", value=False, label="Put an agent of the bench to work by itself when its results suggest it", kind="toggle"),
    # Owner-authored media reminders: one deadline for the complete delivery.
    dict(category="jobs", key="media_send_timeout_seconds", value=300, label="Scheduled media total delivery deadline (1–300 seconds)", kind="number"),
    # H459: who starts the hub when a job is due and it is not running.
    dict(category="jobs", key="name_in_messages", value=False, label="End each message of a scheduled job with a line that names the job and its run (everyone in the chat reads it)", kind="toggle"),
    dict(category="jobs", key="wake", value="off", label="Start the hub for its next scheduled job when it is not running: off, computer (the operating system's own timer) or file (another scheduler reads jobs/wake.json)", kind="select", opts=["off", "computer", "file"]),
    # H288 (Hermes HERMES_CRON_TIMEOUT): one wall clock for a whole plain cron run.
    dict(category="jobs", key="run_timeout_seconds", value=900, label="Scheduled job run deadline, delivery included (0 = unbounded, 1–86400 seconds)", kind="number"),
    # channels
    dict(category="channels",key="rate_limit",       value=10,                    label="Gateway rate limit (msg/min)", kind="number"),
    dict(category="channels", key="max_inbound_media_bytes", value=8 * 1024 * 1024, label="Maximum incoming attachment bytes (1–20971520)", kind="number"),
    dict(category="channels", key="max_inbound_voice_seconds", value=1800, label="Longest incoming voice note, in seconds (1–14400)", kind="number"),
    dict(category="channels", key="unknown_dm", value="pair", label="Telegram direct message from an unknown sender: pair holds it, says so once and asks you; ignore says and files nothing", kind="select", opts=["pair", "ignore"]),
    dict(category="channels",key="web_enabled",      value=True,                  label="Web channel",        kind="toggle"),
    dict(category="channels", key="telegram_enabled", value=True, label="Telegram bot, when it has a token (Channels turns it on and off without a restart)", kind="toggle"),
    dict(category="channels", key="voice_enabled", value=True, label="Voice channel of the hub's own computer (Channels turns it on and off without a restart)", kind="toggle"),
    dict(category="channels",key="streaming_replies", value=True,                 label="Write chat replies in place as they are produced (channels that can edit a message)", kind="toggle"),
    dict(category="channels", key="tool_progress", value="quiet", label="While a long Telegram turn runs: quiet says that it still works, tools also names its tools to you, log writes them to channel_tools.jsonl (/verbose sets it for one chat)", kind="select", opts=["quiet", "tools", "log"]),
    dict(category="channels", key="turn_reactions", value="private", label="Mark a Telegram message that takes a while (working, then done, waiting for you, or not done) with a reaction: off, in private chats, or everywhere the bot answers", kind="select", opts=["off", "private", "everywhere"]),
    dict(category="channels", key="web_detached_seconds", value=1800, label="Web chat: keep a reply going after its page disconnects (seconds, 0–3600; 0 stops it at once)", kind="number"),
    dict(category="channels", key="hold_after_stop", value=True, label="After Stop, keep new messages in that chat waiting until you send them or resume it", kind="toggle"),
    dict(category="channels", key="keep_interrupted_replies", value=True, label="Keep on this hub the words of a chat reply that was cut off, for you to read when you open the chat again", kind="toggle"),
    dict(category="channels", key="keep_model_thinking", value=True, label="Keep on this hub what a model said it was thinking, beside its reply in the chat, for you alone to read", kind="toggle"),
    dict(category="channels",key="pending_inputs_enabled", value=True, label="Let an agent ask you a question in the chat and wait for your answer", kind="toggle"),
    dict(category="channels",key="confirm_conversation_changes", value=False, label="Ask for a yes before /new, /reset or /undo changes a Telegram chat or a terminal chat (needs the questions above)", kind="toggle"),
    dict(category="channels", key="directory", value={}, label="Named channels: the owner's names for Telegram chats and topics, and \"home\" for Nerva's own messages (/sethome, /channels)", kind="json"),
    dict(category="channels", key="inbound_rules", value={}, label="Who is answered on a channel, in one chat or in one forum topic, and at what hours (Channels edits it; shape: docs/FLAGS.md)", kind="json"),
    dict(category="channels", key="config", value={}, label="Channel settings set in the HUD Channels panel (no secrets; .env wins; restart to apply)", kind="json"),
    # G12 (H560/H614) — the OpenAI-compatible API (/v1/chat/completions, /v1/responses,
    # /v1/models). Off by default; an administrator can pin it (managed config.yaml).
    # Keys are issued with `python -m agents.core.openai_api keys issue`.
    dict(category="openai_api", key="enabled", value=False, label="OpenAI-compatible API for other chat apps (/v1/chat/completions; needs an API key)", kind="toggle"),
    dict(category="openai_api", key="rate_limit_per_min", value=20, label="OpenAI-compatible API: requests per minute per key (1-600)", kind="number"),
    dict(category="openai_api", key="max_concurrent", value=2, label="OpenAI-compatible API: turns one key may run at once (1-16)", kind="number"),
    dict(category="openai_api", key="max_request_kb", value=256, label="OpenAI-compatible API: largest request body in KB (4-4096)", kind="number"),
    dict(category="openai_api", key="max_input_chars", value=16000, label="OpenAI-compatible API: largest text one turn may send (256-200000 characters)", kind="number"),
    dict(category="display", key="ephemeral_system_ttl", value=0, label="Seconds before temporary system notices are removed (0 keeps them)", kind="number"),
    # H443 (Hermes display.memory_notifications, default on): only the line beside a
    # reply. Off does not stop the review or its writes; memory.write_approval holds those.
    # H443 (Hermes display.platforms.<platform>.memory_notifications): a platform's own
    # mode, e.g. {"telegram": "off"}; a platform not named uses the line above.
    dict(category="display", key="platform_memory_notifications", value={}, label="Review notification line per platform: {\"telegram\": \"off\"} (off, on or verbose; unnamed platforms use the setting above)", kind="json"),
    dict(category="display", key="memory_notifications", value="on", label="Line beside a reply when the post-turn review wrote or proposed something (off: no line, the review still runs and writes; verbose: with a preview of each fact)", kind="select", opts=["off", "on", "verbose"]),
    # H063: reset routing context without deleting stored conversations.
    dict(category="sessions", key="reset_mode", value="none", label="Automatic conversation reset policy", kind="select", opts=["none", "idle", "daily", "both"]),
    dict(category="sessions", key="idle_minutes", value=1440, label="Idle minutes before a fresh conversation (idle/both)", kind="number"),
    dict(category="sessions", key="daily_hour", value=4, label="Daily reset hour in the configured timezone (0–23)", kind="number"),
    dict(category="sessions", key="reset_by_type", value={}, label="Reset overrides by dm/group/thread", kind="json"),
    dict(category="sessions", key="reset_by_channel", value={}, label="Reset overrides by channel, with optional nested types", kind="json"),
    dict(category="sessions", key="reset_triggers", value=["/new", "/reset"], label="Exact texts that start a new conversation", kind="json"),
    dict(category="sessions", key="store_max_age_days", value=90, label="Retire idle routing-index entries after days (0 = off; transcripts remain saved)", kind="number"),
    dict(category="sessions", key="stall_seconds", value=300, label="Notify when a pending conversation has no processing progress for seconds (0 = off)", kind="number"),
    dict(category="sessions", key="max_concurrent_sessions", value=12, label="Conversations answered at the same time (1–256); further messages wait for a place", kind="number"),
    dict(category="sessions", key="stale_turn_seconds", value=1800, label="End a turn that made no progress for seconds and free its conversation (0 = off)", kind="number"),
    dict(category="sessions", key="stall_channel", value="telegram", label="Owner-configured destination for session stall notices", kind="select", opts=["telegram", "web"]),
    # webhooks — H153: the platform-level receiver switch. Off, every inbound delivery
    # is refused with 503 before its body is read; hooks keep their credentials.
    dict(category="webhooks", key="receiver_enabled", value=True, label="Inbound webhook receiver (off: every delivery is refused; hooks keep their credentials)", kind="toggle"),
    # plugins (one per plugin, enabled toggle)
    dict(category="plugins", key="weather",          value=True,                  label="Weather",            kind="toggle"),
    dict(category="plugins", key="news",             value=True,                  label="News",               kind="toggle"),
    dict(category="plugins", key="stock-quotes",     value=True,                  label="Stock Quotes (Stooq)", kind="toggle"),
    dict(category="plugins", key="reply-pace",       value=True,                  label="Reply pace (how quickly each model answers)", kind="toggle"),
    dict(category="plugins", key="cloud-llm",        value=True,                  label="Cloud LLM",          kind="toggle"),
    dict(category="plugins", key="telegram",         value=True,                  label="Telegram",           kind="toggle"),
    dict(category="plugins", key="gmail",            value=True,                  label="Gmail",              kind="toggle"),
    dict(category="plugins", key="google-calendar",  value=True,                  label="Google Calendar",    kind="toggle"),
    dict(category="plugins", key="spotify",          value=True,                  label="Spotify",            kind="toggle"),
    dict(category="plugins", key="apple-health",     value=True,                  label="Apple Health",       kind="toggle"),
    dict(category="plugins", key="homebridge",       value=True,                  label="Homebridge",         kind="toggle"),
    dict(category="plugins", key="crm-sync",         value=True,                  label="Notion CRM Sync", kind="toggle"),
    dict(category="plugins", key="iot-control",       value=True,                  label="Tuya SmartHome IoT", kind="toggle"),
    dict(category="plugins", key="revenuecat",       value=True,                  label="RevenueCat Revenue", kind="toggle"),
    dict(category="plugins", key="meta-ads",         value=True,                  label="Meta Ads Insights",  kind="toggle"),
    dict(category="plugins", key="postiz",           value=True,                  label="Postiz Social Scheduler", kind="toggle"),
    # twilio — rows of the sms-alerts plugin (removed 2026-11-25); nothing reads them now
    dict(category="plugins", key="twilio_account_sid",  value="",    label="Twilio Account SID",                kind="text"),
    dict(category="plugins", key="twilio_auth_token",   value="",    label="Twilio Auth Token",                 kind="text"),
    dict(category="plugins", key="twilio_from_number",  value="",    label="Twilio From Number",                kind="text"),
    # notion — crm sync
    dict(category="plugins", key="notion_integration_token", value="", label="Notion Integration Token",          kind="text"),
    dict(category="plugins", key="notion_database_id",       value="", label="Notion CRM Database ID",          kind="text"),
    # tuya — iot control
    dict(category="plugins", key="tuya_client_id",      value="",    label="Tuya Client ID",                    kind="text"),
    dict(category="plugins", key="tuya_secret",         value="",    label="Tuya Client Secret",                kind="text"),
    dict(category="plugins", key="tuya_device_id",      value="",    label="Tuya Target Device ID",             kind="text"),
    # gecko — balance reader
    dict(category="plugins", key="gecko_ing_client_id",    value="",    label="Gecko – ING Client ID",            kind="text"),
    dict(category="plugins", key="gecko_ing_client_secret", value="",   label="Gecko – ING Client Secret",        kind="text"),
    dict(category="plugins", key="gecko_libra_token",       value="",   label="Gecko – Libra API Token",          kind="text"),
    dict(category="plugins", key="gecko_csv_path",          value="",   label="Gecko – CSV export path",          kind="text"),
    dict(category="plugins", key="gecko_tx_csv_path",       value="",   label="Gecko – transactions CSV (burn-rate)", kind="text"),
    # stark — analytics
    dict(category="plugins", key="stark_ga4_service_account", value="", label="Stark – GA4 Service Account JSON", kind="text"),
    dict(category="plugins", key="stark_ga4_" "enabled", value=False, label="Stark - also ask Google Analytics 4 (sends requests to Google; needs the account and the property)", kind="toggle"),
    dict(category="plugins", key="stark_ga4_" "property_id",     value="", label="Stark – GA4 Property ID",          kind="text"),
    # skills
    dict(category="skills",  key="auto_generate",    value=True,                  label="Let Nerva draft skills by itself, from its answers and its reviews (each waits for your approval)", kind="toggle"),
    dict(category="skills",  key="sandbox_enabled",  value=True,                  label="Sandbox execution",  kind="toggle"),
    dict(category="skills",  key="max_skills",       value=50,                    label="Most skills Nerva keeps of those it drafted by itself (0 = no limit)", kind="number"),
    dict(category="skills",  key="import_source",    value="hermes",              label="Import source",      kind="select", opts=["hermes","openclaw","none"]),
    # H340 — literal text a skill body may name as ${key} (skill_view renders it); never a
    # secret or an environment variable: a value holding "$", "env:" or "secret:" is ignored.
    dict(category="skills",  key="template_vars",    value={},                    label="Skill template variables — JSON {\"name\": \"literal text\"}, used as ${name} in a skill body", kind="json"),
    # H329: switched off, not uninstalled (skills/switches.py); only the skill switch route
    # writes them (ROUTE_ONLY).
    dict(category="skills",  key="disabled",         value=[],                    label="Skills switched off everywhere (kept installed)", kind="tags"),
    dict(category="skills",  key="channel_disabled", value={},                    label="Skills switched off on one channel — JSON {\"telegram\": [\"Spotify\"]}", kind="json"),
    # H204: the same for one agent, and the tool groups no agent (*), or one, is offered.
    dict(category="skills",  key="agent_disabled",   value={},                    label="Skills switched off for one agent — JSON {\"frigga\": [\"Spotify\"]}", kind="json"),
    dict(category="skills",  key="toolsets_disabled", value={},                   label="Tool groups switched off — JSON {\"*\": [\"desktop\"], \"frigga\": [\"web\"]}", kind="json"),
    # H32 governed acquisition — an independent owner switch. Product Posture
    # intentionally does not enable this capability.
    dict(category="acquisition", key="enabled", value=False, label="Governed capability acquisition", kind="toggle"),
    # The folders of Memory, Local documents, and of the knowledge packs in them.
    dict(category="local_docs", key="folders", value={}, label="Folders of documents that Nerva may read into its search - JSON {\"papers\": \"/full/path\"}; nothing is read before you press index", kind="json"),
    # H282 - the traces of finished turns, sent to a collector (observability/trace_export.py). Off, and without
    # a word of the conversation until the owner chooses both. The address and the key's name are checked on write.
    dict(category="observability", key="trace_export_enabled", value=False, label="Send traces of finished turns to a collector you name (OpenTelemetry): times, agents, models, tokens and cost", kind="toggle"),
    dict(category="observability", key="trace_export_endpoint", value="", label="Address of the trace collector (https, or http on this computer), such as http://127.0.0.1:4318", kind="text"),
    dict(category="observability", key="trace_export_sample_rate", value=0.1, label="Share of the turns that is sent (0 = none, 1 = every turn; at most 60 a minute)", kind="number"),
    dict(category="observability", key="trace_export_content", value="none", label="Words in a sent trace (none = none; text = your question and the answer, with keys and personal numbers masked)", kind="select", opts=["none", "text"]),
    dict(category="observability", key="trace_export_max_chars", value=500, label="Most characters of a question and of an answer in a sent trace (0-4000)", kind="number"),
    dict(category="observability", key="trace_export_environment", value="", label="Name of this installation in sent traces, such as home (empty = none)", kind="text"),
    dict(category="observability", key="trace_export_key_name", value="", label="Name of the stored secret that the trace collector asks for (empty = none)", kind="text"),
    # system
    dict(category="system",  key="log_level",        value="INFO",                label="Log level",          kind="select", opts=["DEBUG","INFO","WARNING","ERROR"]),
    dict(category="system",  key="poll_interval",    value=10,                    label="Poll interval (s)",  kind="number"),
    # H23.11 — operability: opt-in rotating file log (default off; stderr only, so a
    # supervisor like systemd/journald rotates). $JARVIS_LOG_FILE / *_MAX_MB / *_BACKUPS override.
    # NB: root-logger records at the active level may include request-derived content
    # (e.g. a voice transcript preview); the file persists it on disk, bounded only by
    # log_max_mb × log_backups. Prefer WARNING level for privacy-sensitive deployments.
    dict(category="system",  key="log_to_file",      value=False,                 label="Log to rotating file (may persist content)", kind="toggle"),
    dict(category="system",  key="log_max_mb",       value=10,                    label="Log file size cap (MB)", kind="number"),
    dict(category="system",  key="log_backups",      value=5,                     label="Rotated log backups", kind="number"),
    # H182: on battery below this percent, the heavy background jobs skip their run (0 = never, 100 = always).
    dict(category="system",  key="battery_defer_percent", value=50,               label="On battery below this %, defer heavy background jobs (0 = never)", kind="number"),
    dict(category="system",  key="channel_connect_timeout_seconds", value=15, label="Telegram opening timeout in seconds (1–25; applies on next hub start)", kind="number"),
    dict(category="system",  key="startup_warmup_timeout_seconds", value=20,      label="At start, wait up to this many seconds for the local model to warm up before accepting messages (0 = don't wait)", kind="number"),
    # H448 — Hermes `context.memory_trim`: after a turn and on the minute housekeeping tick
    # (the scheduler's memory-trim job), at most every cooldown_seconds, collect reference
    # cycles (gc.collect) and return freed heap pages to the OS with glibc's malloc_trim(0);
    # a no-op off Linux/glibc. Process RAM,
    # not the memory store — hence `context`, as in Hermes. Read per attempt from the
    # runtime snapshot, without a copy (agents/core/mem_trim.py); the value must stay
    # mem_trim.DEFAULT_SETTINGS, and its shape is checked by mem_trim.settings_problem.
    dict(category="context", key="memory_trim",
         value={"enabled": True, "cooldown_seconds": 60.0, "log_every_n": 1, "info_log_min_delta_mb": 0.0},
         label="Process heap trim after turns and every minute (Linux/glibc; process RAM, not memory): enabled, cooldown_seconds, log_every_n, info_log_min_delta_mb", kind="json"),
    # mcp
    dict(category="mcp",     key="servers",          value=[],                    label="MCP servers",        kind="json"),
    # H651 — programs that ask this hub's agents over MCP (docs/MCP_GUIDE.md). Off as shipped, and
    # with a token per program until the owner says otherwise.
    dict(category="mcp",     key="server_enabled",   value=False,                 label="Let other programs ask Nerva's agents over MCP", kind="toggle"),
    dict(category="mcp",     key="oauth_required",   value=True,                  label="A program that asks over MCP needs a token made for it (off: the hub's own user token is enough, and nothing is asked on this computer while that is not set)", kind="toggle"),
    dict(category="mcp",     key="authorization_servers", value=[], label="Sign-in servers named to programs that ask over MCP - https addresses (empty = this hub)", kind="tags"),
    dict(category="mcp",     key="oauth_secret",     value="",                    label="Key that signs the tokens of programs that ask over MCP (32 characters or more; empty = one the hub made and keeps; restart to apply)", kind="text"),
    dict(category="mcp",     key="exposed_agents",   value=None,                  label="Agents other programs may ask over MCP — JSON list of agent ids (null: every agent except frigga, ultron and howard, which stay on this machine)", kind="json"),
    # H550 — nothing is published by the hub: the owner puts what `nerva mcp identity` prints at this address.
    dict(category="mcp",     key="client_metadata_url", value="",                 label="Address of the document that says who this hub is to MCP servers that take one (https; empty = register with each server)", kind="text"),
    # H285 — the owner's load set: comma lists of names read at boot (agents/core/load_set.py).
    # A "disabled" name does not load; a non-empty "only" list loads only what it names.
    # They only narrow: a name that is not installed is reported, never installed.
    dict(category="loadset", key="skills_disabled",  value="", label="Skills that do not load (comma list; applies at the next start)", kind="text"),
    dict(category="loadset", key="skills_only",      value="", label="Load only these skills (comma list; empty = all; applies at the next start)", kind="text"),
    dict(category="loadset", key="plugins_disabled", value="", label="Plugins switched off (comma list, besides the Plugins switches; applies at the next start)", kind="text"),
    dict(category="loadset", key="plugins_only",     value="", label="Enable only these plugins (comma list; empty = all; applies at the next start)", kind="text"),
    dict(category="loadset", key="mcp_disabled",     value="", label="Saved MCP servers that do not load (comma list; their config is kept; applies at the next start)", kind="text"),
    dict(category="loadset", key="mcp_only",         value="", label="Load only these saved MCP servers (comma list; empty = all; applies at the next start)", kind="text"),
    # autonomy — Proactive Cortex (ORIZONT 6)
    dict(category="autonomy", key="mode",            value="auto", label="Autonomy mode (AUTO/ASK/OFF)", kind="select", opts=["auto","ask","off"]),
    # H484: the per-agent overrides of the mode above. Undeclared before, so the store
    # silently dropped every write and an override lasted one coordinator tick. A global
    # "off" is a floor no override loosens; an unknown value reads as "ask".
    dict(category="autonomy", key="agent_modes",     value={},     label="Per-agent autonomy mode overrides — JSON {\"agent\": \"auto|ask|off\"}; none applies while the mode is off", kind="json"),
    dict(category="autonomy", key="mode_floor",      value="auto", label="Least this hub may ask (floor) — the approval mode, an agent's override and a room can only ask more", kind="select", opts=["auto","ask","off"]),
    dict(category="autonomy", key="room_modes",      value={},     label="Per-room approval floors — JSON {\"room id\": \"ask|off\"}; what is asked in that room asks at least this", kind="json"),
    dict(category="autonomy", key="allow_agent_scheduling", value=False, label="Permit scheduled models to see the cronjob tool (loop prevention only)", kind="toggle"),
    dict(category="autonomy", key="earned_autonomy_enabled", value=False, label="Earn autonomy from proven outcomes", kind="toggle"),
    dict(category="autonomy", key="owner_chat_id",   value="",     label="Owner Telegram chat ID", kind="text"),
    dict(category="autonomy", key="owner_user_ids", value=None, label="Telegram owners (JSON user ID list; null uses the allowed sender list)", kind="json"),
    dict(category="autonomy", key="cap_per_action",  value=50,     label="Money cap per action", kind="number"),
    dict(category="autonomy", key="daily_ceiling",   value=200,    label="Money daily ceiling",  kind="number"),
    dict(category="autonomy", key="interrupt_budget",value=4,      label="Urgent pushes per day", kind="number"),
    # H065: how long a new request waits for the owner before it expires unanswered (it then
    # never runs). 0 = it waits until answered; /approvals expire <30m|off> sets it in chat.
    dict(category="autonomy", key="approval_expiry_minutes", value=0, label="Approval requests expire unanswered after (minutes, 0 = never)", kind="number"),
    dict(category="autonomy", key="escalation_channels", value=[], label="Channels that may get a request for your decision while you are away, such as telegram (empty = every connected one)", kind="tags"),
    dict(category="autonomy", key="brief_channels", value=["telegram"], label="Where the morning brief and the evening retro go: telegram (your home channel, else your own chat), web, voice, or a chat you named, such as #family, where everyone in it reads them (empty = nowhere)", kind="tags"),
    dict(category="autonomy", key="heartbeat_channels", value=[], label="Where what a heartbeat found goes, when its file says silent_by_default: false: telegram, web, voice, or a chat you named, such as #family, where everyone in it reads your agenda and mail subjects (empty = nowhere; the page Heartbeats shows it when you run one)", kind="tags"),
    dict(category="autonomy", key="heartbeat_weather_news", value=False, label="Let heartbeats ask wttr.in for the weather and a news site for headlines at their hours (they see your public IP and can infer your approximate location)", kind="toggle"),
    dict(category="autonomy", key="presence_ttl", value=900, label="Take you for gone or here for this long after the last report of your desk (seconds, 60-86400, restart to apply)", kind="number"),
    dict(category="autonomy", key="learning_loop_interval_hours", value=168, label="Look for agents and prompts that did better every (hours, 0-720, 0 = never, restart to apply); each finding waits for your yes", kind="number"),
    # H487: requests that wait outside the task queue (an MCP server's question, an older
    # browser step) are also announced in the owner's Telegram chat. Off: it sends the
    # requester's and the tool's names to Telegram, never the arguments.
    dict(category="autonomy", key="telegram_tool_cards", value=False, label="Announce tool-card requests in the owner's Telegram chat", kind="toggle"),
    dict(category="autonomy", key="running_ttl_seconds", value=3600, label="Stuck-running reaper TTL (s)", kind="number"),
    # H288: a queued in-process task's wall-clock budget (JARVIS_TASK_MAX_SECONDS overrides).
    dict(category="autonomy", key="task_max_seconds", value=1800, label="Queued task wall-clock budget (1–86400 s, restart to apply)", kind="number"),
    dict(category="autonomy", key="night_shift",     value=False,  label="Night shift enabled",  kind="toggle"),
    dict(category="autonomy", key="night_start",     value=23,     label="Night window start (h)", kind="number"),
    dict(category="autonomy", key="night_end",       value=6,      label="Night window end (h)", kind="number"),
    dict(category="autonomy", key="max_subagent_spawns_per_boot", value=50, label="Max sub-agent spawns per boot (0 = unbounded)", kind="number"),
    dict(category="autonomy", key="max_subagents", value=3, label="Sub-agents that may run at once (1-16, restart to apply)", kind="number"),
    dict(category="autonomy", key="max_subagent_depth", value=8, label="How deep sub-agents may start sub-agents (1-16, restart to apply)", kind="number"),
    dict(category="autonomy", key="company_tick_seconds", value=300, label="Look at the goals that are running every (seconds, 60-86400, restart to apply)", kind="number"),
    # H400: one sub-agent's wall clock; past it the child is cancelled and its spawn fails.
    dict(category="autonomy", key="subagent_timeout_seconds", value=300, label="Sub-agent time limit (5–3600 s)", kind="number"),
    # G18: a running sub-agent with no activity this long is marked stalled (H401); each
    # delegated child gets its own git worktree of the project (H402); the tick reclaims
    # clean, pushed worktrees older than the age below (H474).
    dict(category="autonomy", key="subagent_stall_seconds", value=120, label="Sub-agent stall warning after (10–3600 s)", kind="number"),
    # H608: what follows when it stays that way as long again, and the most one child may spend.
    dict(category="autonomy", key="subagent_stall_action", value="warn", label="When a stalled sub-agent stays that way (warn, or stop it)", kind="select", opts=["warn", "stop"]),
    dict(category="autonomy", key="subagent_max_cost_usd", value=0, label="Most one sub-agent may spend on cloud models (USD, 0 = only the daily limit)", kind="number"),
    dict(category="autonomy", key="subagent_worktrees", value=False, label="Give each sub-agent its own git worktree of the project", kind="toggle"),
    dict(category="autonomy", key="worktree_auto_reclaim", value=False, label="Reclaim clean, pushed git worktrees automatically", kind="toggle"),
    dict(category="autonomy", key="worktree_reclaim_max_age_hours", value=72, label="Reclaim worktrees older than (1–8760 h)", kind="number"),
    # H681: the model a delegated sub-agent runs on when its spawn names none (empty =
    # the agent's own route), and the provider that serves it (empty = the routed one).
    dict(category="autonomy", key="subagent_model", value="", label="Sub-agent model (empty = the agent's own)", kind="text"),
    dict(category="autonomy", key="subagent_provider", value="", label="Sub-agent provider (empty = the routed one)", kind="select",
         opts=["", *pinnable_providers()]),
    dict(category="autonomy", key="priority_senders", value=[], label="Priority email senders", kind="tags"),
    dict(category="autonomy", key="finance_min_ron",  value=2000.0,   label="Minimum balance threshold (RON)", kind="number"),
    dict(category="autonomy", key="finance_min_eur",  value=400.0,    label="Minimum balance threshold (EUR)", kind="number"),
    dict(category="autonomy", key="health_min_sleep", value=5.0,     label="Minimum sleep hours", kind="number"),
    dict(category="autonomy", key="health_min_hrv",   value=30.0,    label="Minimum HRV threshold (ms)", kind="number"),
    dict(category="autonomy", key="calendar_lead_time", value=30,     label="Calendar event lead time (min)", kind="number"),
    # Proactive Technology Scout — default-off, read-only awareness scan (websearch
    # only; no fetch/exec). Findings land as RiskTier.READ_ONLY autonomy tasks
    # ("observations inform, decisions interrupt" — same posture as the observer).
    dict(category="autonomy", key="tech_scout_enabled", value=False, label="Proactive Technology Scout", kind="toggle"),
    dict(category="autonomy", key="tech_scout_interval_hours", value=168, label="Tech scout scan interval (hours)", kind="number"),
    dict(category="autonomy", key="tech_scout_queries", value=[
        "new open-source local LLM inference engine release",
        "new personal AI agent framework or assistant launch",
        "on-device speech recognition or wake-word breakthrough",
        "self-hosted AI operating system competitor",
    ], label="Tech scout search queries", kind="tags"),
    dict(category="system",  key="autonomy_tick",    value=60,     label="Autonomy tick (s)",    kind="number"),
    dict(category="system",  key="observer_enabled", value=True,   label="Resource Observer enabled", kind="toggle"),
    dict(category="system",  key="watchers_enabled", value=True,   label="Event Watchers enabled", kind="toggle"),
    # H33 ambient intelligence is a separate explicit owner opt-in. Product
    # Posture never enables it implicitly; generation revokes queued work.
    dict(category="ambient", key="enabled", value=False, label="Ambient intelligence", kind="toggle"),
    dict(category="ambient", key="generation", value=1, label="Ambient consent generation", kind="number"),
    dict(category="ambient", key="quiet_hours_start", value=22, label="Ambient quiet-hours start", kind="number"),
    dict(category="ambient", key="quiet_hours_end", value=7, label="Ambient quiet-hours end", kind="number"),
    dict(category="system",  key="error_backlog_sync_enabled", value=True, label="Error backlog sync enabled", kind="toggle"),
    dict(category="system",  key="reflection_enabled", value=True, label="Nightly reflection on the day's conversations", kind="toggle"),
    dict(category="system",  key="ingestion_watcher_enabled", value=True, label="Read new files that appear in the ingestion folders", kind="toggle"),
    dict(category="system",  key="log_scan_enabled", value=True, label="Look through the hub's own log for new faults, every 15 minutes and at night", kind="toggle"),
    dict(category="oracle",  key="watch_enabled", value=False, label="Look at the hub's GitHub repository every 30 seconds (a feature for its developers; restart to apply)", kind="toggle"),
    # retention — data lifecycle (H23.10). The lifecycle sweep (H262: hourly, run at most
    # every min_interval_hours) prunes data older than the TTL. OFF by default so nothing
    # is ever surprise-deleted; a TTL of 0 means keep forever even when enabled. A chat is
    # deleted only once it is archived (memory.auto_archive_days, or by hand) and unpinned.
    dict(category="retention", key="artifact_ttl_days", value=0, label="Delete unpinned binary attachments older than (days; 0 = keep forever)", kind="number"),
    dict(category="retention", key="enabled",               value=False, label="Enable data-retention sweeps", kind="toggle"),
    dict(category="retention", key="conversation_ttl_days", value=90,    label="Delete archived, unpinned chats idle longer than (days; 0 = keep forever; needs chat archiving on; a chat stays archived at least 7 days first)", kind="number"),
    dict(category="retention", key="audit_ttl_days",        value=365,   label="Prune audit-log rows older than (days; 0 = keep forever)", kind="number"),
    dict(category="retention", key="ingestion_ttl_days",   value=0,     label="Delete stale Howard imports/archive after (days; 0 = keep forever)", kind="number"),
    dict(category="retention", key="min_interval_hours",   value=24,    label="Run the data lifecycle sweep at most every (hours, 1-720)", kind="number"),
    dict(category="retention", key="vacuum_after_prune",   value=True,  label="Compact a database (VACUUM) after a prune deleted rows from it", kind="toggle"),
    dict(category="retention", key="min_vacuum_interval_days", value=30, label="Compact the databases at most every (days, 0-365; 0 = after every deleting sweep)", kind="number"),
    # H219: where terminal commands run. Written by its own route alone; the hub's flags stay the outer switch.
    dict(category="terminal", key="default_target", value="", label="Execution target of a terminal command that names none (empty = this computer)", kind="text"),
    dict(category="terminal", key="targets", value={}, label="What you set for each execution target, by its name", kind="json"),
    # T-0.25 — the program each allowlisted app key opens on Windows (agents/core/desktop_launchers.py).
    dict(category="desktop", key="app_launchers", value={}, label="Program each app key opens on Windows — JSON {\"editor\": [\"C:\\\\full\\\\path\\\\program.exe\", \"fixed argument\"]}; every launch still needs approval", kind="json"),
    # pets — H214 / H238 / H590 companion mascot, Hatch-a-Pet generator, and desktop/HUD overlay.
    dict(category="pets", key="enabled", value=True, label="Enable Nerva Petdex companion", kind="toggle"),
    dict(category="pets", key="active_id", value="spark-owl", label="Active companion species ID", kind="text"),
    dict(category="pets", key="scale", value=1.0, label="Companion sprite scale (0.5–3.0)", kind="number"),
    dict(category="pets", key="roam", value=False, label="Allow floating companion to roam across the viewport", kind="toggle"),
    dict(category="pets", key="overlay_enabled", value=False, label="Show always-on-top floating companion overlay", kind="toggle"),
    dict(category="pets", key="image_backend", value="procedural-pixel", label="Hatch-a-Pet drawing set (all three are the same built-in drawing; none asks a picture model)", kind="select",
         opts=["procedural-pixel", "svg-synth", "local-vlm"]),
]

# ── lazy init — called on first use, not at import time ───────────

_initialized = False
_initialized_for_path: str | None = None
_init_lock = threading.Lock()
_wal_set = False
_wal_path: str | None = None
_last_good_values: dict[str, dict[tuple[str, str], Any]] = {}
#: The last whole-store check that passed: which store, its files' identity, and when.
#: Every value is still read from the store each time. What is not repeated while the files
#: are the ones that were checked is the integrity check and the decoding of every row: one
#: chat turn reads dozens of settings, and each of them used to pay for the whole table.
_verified_store: tuple[str, tuple, float] | None = None
_VERIFIED_FOR_SECONDS = 2.0
#: A write in the same clock tick as a check can leave the same file times behind, so files
#: changed this recently are checked again (the margin covers a coarse file-system clock).
_SETTLED_AFTER_NS = 50_000_000


class SettingsUnreadable(RuntimeError):
    """The persisted settings store could not be read safely."""


#: The last ``DB_PATH`` and where it leads: every read asks several times, and following the path is
#: half of what a read costs.
_path_key: tuple[str, str] | None = None


def _db_path_key() -> str:
    global _path_key
    path = str(DB_PATH)
    known = _path_key
    if known is None or known[0] != path or not os.path.isabs(path):
        known = _path_key = (path, str(DB_PATH.resolve()))
    return known[1]


def _read_persisted_values() -> dict[tuple[str, str], Any] | None:
    """Validate an existing store before any schema migration or setting write. A database without a single
    table is one that a first start made and could not write to (a full disk): it holds as much as no file."""
    if not DB_PATH.exists():
        return None
    try:
        conn = sqlite3.connect(DB_PATH.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
        try:
            if conn.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise sqlite3.DatabaseError("integrity check failed")
            if conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone() is None:
                return None
            rows = conn.execute("SELECT category, key, value, opts FROM settings").fetchall()
            values = {}
            for category, key, value, opts in rows:
                json.loads(opts)
                values[(category, key)] = json.loads(value)
            return values
        finally:
            conn.close()
    except (OSError, sqlite3.Error, ValueError, TypeError) as exc:
        report_unreadable(DB_PATH, exc)
        raise SettingsUnreadable(f"Settings store {DB_PATH} is unreadable") from exc


def _store_identity() -> tuple | None:
    """What tells one state of the store's files from another; None when it cannot be told.

    An empty write-ahead log counts as none: SQLite creates and removes it around a read."""
    parts = []
    for path in (DB_PATH, DB_PATH.with_name(DB_PATH.name + "-wal")):
        try:
            st = path.stat()
        except FileNotFoundError:
            parts.append(None)
            continue
        except OSError:
            return None
        parts.append((st.st_dev, st.st_ino, st.st_mode, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
                     if st.st_size else None)
    return tuple(parts) if parts[0] else None


def store_identity() -> tuple | None:
    """H672 — changes when a write reached the store, from this process or another one; None
    when that cannot be told."""
    return _store_identity()


def _require_readable_store() -> None:
    """Raise :class:`SettingsUnreadable` unless the whole store reads and decodes."""
    global _verified_store
    key, identity, now = _db_path_key(), _store_identity(), time.monotonic()
    last = _verified_store
    if (last is not None and identity is not None and last[:2] == (key, identity)
            and 0 <= now - last[2] < _VERIFIED_FOR_SECONDS):
        return
    _verified_store = None
    values = _read_persisted_values()
    if values is None:
        return
    _last_good_values[key] = values
    if identity is not None and identity == _store_identity():
        newest = max(part[4] for part in identity if part)
        if time.time_ns() - newest > _SETTLED_AFTER_NS:
            _verified_store = (key, identity, now)


def _recover_value(category: str, key: str, exc: Exception):
    if not isinstance(exc, SettingsUnreadable):
        report_unreadable(DB_PATH, exc)
    values = _last_good_values.get(_db_path_key())
    if values is not None and (category, key) in values:
        return _interpolated(category, key, _decrypt_if_secret(values[(category, key)]))
    raise SettingsUnreadable(f"Settings store {DB_PATH} is unreadable") from exc

def _ensure_init():
    global _initialized, _initialized_for_path
    path_key = _db_path_key()
    if _initialized and _initialized_for_path == path_key:
        if not DB_PATH.exists():
            exc = FileNotFoundError(f"Previously initialized settings store disappeared: {DB_PATH}")
            report_unreadable(DB_PATH, exc)
            raise SettingsUnreadable(str(exc)) from exc
        return
    with _init_lock:
        if not _initialized or _initialized_for_path != path_key:
            from agents.core.llm.providers.selection_gates import SelectionBusy

            try:
                init_db()
            except SelectionBusy:
                # Another process holds the selection lease across a signed or custom
                # stream. init_db only creates, seeds and migrates; an existing store is
                # read as it is and init runs again on the next access, so a process that
                # starts mid-stream reads its settings instead of failing (review of #1321).
                if not DB_PATH.exists():
                    raise
                return
            _initialized = True
            _initialized_for_path = path_key


def ensure_initialized() -> None:
    """Create and seed the settings schema on first use, safely across threads."""
    _ensure_init()
    _require_readable_store()

# ── helpers ───────────────────────────────────────────────────────

def get_conn() -> sqlite3.Connection:
    global _wal_set, _wal_path
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    # check_same_thread=False: settings reads/writes may be dispatched via
    # asyncio.to_thread from the async hot path; a threading.Lock (_init_lock)
    # serialises schema init. Individual callers close the connection promptly.
    conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
    try:
        conn.row_factory = sqlite3.Row
        # WAL is a persistent database property — setting it once per process
        # is enough; re-issuing the PRAGMA on every connection is wasted work.
        if not _wal_set or _wal_path != _db_path_key():
            conn.execute("PRAGMA journal_mode=WAL")
            _wal_set = True
            _wal_path = _db_path_key()
    except BaseException:
        conn.close()
        raise
    return conn

def _migrate_retired_claude_default(conn: sqlite3.Connection) -> bool:
    """Replace only the shipped retired Claude default, preserving owner pins."""

    cursor = conn.execute(
        """
        UPDATE settings
           SET value = ?
         WHERE category = 'llm'
           AND key = 'claude_model'
           AND value = ?
        """,
        (
            json.dumps(DEFAULT_CLAUDE_MODEL),
            json.dumps(RETIRED_CLAUDE_DEFAULT),
        ),
    )
    return cursor.rowcount > 0


def init_db(force: bool = False):
    from agents.core.llm.providers.selection_gates import exclusive

    with exclusive(DB_PATH):
        return _init_db_fenced(force)


def insert_default(conn, row: dict) -> bool:
    """Store one declared default where the store has no row of that name; whether it did."""
    return conn.execute(
        "INSERT OR IGNORE INTO settings (category, key, value, label, kind, opts) VALUES (?,?,?,?,?,?)",
        (row["category"], row["key"], json.dumps(row["value"]), row["label"], row["kind"], json.dumps(row.get("opts", []))),
    ).rowcount > 0


def _init_db_fenced(force: bool = False):
    _require_readable_store()
    fresh = force or not DB_PATH.exists()
    conn = get_conn()
    try:
        # Replacing the old pair triggers and creating the shared choice epoch is a
        # single schema migration. A crash must never expose a store without the
        # invalidation triggers that fence later generic writes.
        conn.executescript("BEGIN IMMEDIATE;\n" + SCHEMA + "\nCOMMIT;")
        if force:
            conn.execute("DELETE FROM settings")
        # Once H329 has observed a store, missing switch rows are damage. An
        # unrelated settings read during boot must not silently re-enable skills
        # before the strict switch reader can report that damage. Explicit resets
        # and legacy stores still receive the declared defaults.
        preserve_skill_switches = not force and conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='skill_switch_revision'"
        ).fetchone() is not None
        from .skills.switches import SCOPE_KEYS, scopes_watched

        # H204: its two rows are seeded into such a store once; from then on they are kept too.
        kept_switches = {"disabled", "channel_disabled", *(SCOPE_KEYS if scopes_watched(conn) else ())}

        # Run INSERT OR IGNORE for all default settings to guarantee new updates are seeded dynamically
        inserted = 0
        seeded: list[str] = []
        for (category, key), (was_category, was_key) in SPLIT_FROM.items():
            spec = _SPEC[(category, key)]
            conn.execute(
                "INSERT OR IGNORE INTO settings (category, key, value, label, kind, opts) "
                "SELECT ?,?,value,?,?,? FROM settings WHERE category=? AND key=?",
                (category, key, spec["label"], spec["kind"], json.dumps(spec.get("opts", [])),
                 was_category, was_key))
        for row in DEFAULTS:
            if (preserve_skill_switches and row["category"] == "skills"
                    and row["key"] in kept_switches):
                continue
            if insert_default(conn, row):
                inserted += 1
                seeded.append(f"{row['category']}.{row['key']}")
            
        if inserted > 0:
            logger.info(f"Seeded {inserted} new default settings (total {len(DEFAULTS)})")

        # H258 — the version stamp, the rename/reshape/retire ladder and the post-migration
        # report (new settings, new environment variables), in the same transaction. Review
        # M5: the verdict comes first — a store the ladder refuses (too old, or stamped by a
        # newer build) gets no value migration at all, only the declared rows it lacks.
        from agents.core import settings_ladder

        if settings_ladder.store_verdict(conn)[1] is None:
            _migrate_retired_claude_default(conn)
            _migrate_changed_defaults(conn)

        settings_ladder.run(conn, spec=_SPEC, validate=_ladder_validate, seeded=seeded, fresh=fresh)
        _refresh_labels(conn)
        conn.commit()
    except BaseException:
        # H258 — a migration that fails before its commit is rolled back and its
        # connection closed, so the store is left exactly as it was and is not held
        # write-locked until the failed frame is collected: the next start runs it again.
        with suppress(sqlite3.Error):
            conn.rollback()
        raise
    finally:
        conn.close()
    _require_readable_store()
    if force:
        _changed(None, None)


def _ladder_validate(cat: str, data: dict[str, Any]) -> list[str]:
    """H258 — a ladder step's carried value judged as a write of it would be (no
    environment references expanded: the value is the owner's as stored)."""
    return validate_category(cat, data, references=False)


def _refresh_labels(conn: sqlite3.Connection) -> int:
    """A label, and what a select offers, are the build's own, never the owner's (every write
    takes the declaration's): a declared row keeps its value and takes this build's, so a
    reworded label or a newly declared provider reaches an install seeded by an earlier
    build. Returns how many labels moved."""
    moved = 0
    for row in DEFAULTS:
        cursor = conn.execute(
            "UPDATE settings SET label=? WHERE category=? AND key=? AND label<>?",
            (row["label"], row["category"], row["key"], row["label"]),
        )
        moved += cursor.rowcount
        if row["kind"] == "select":
            opts = json.dumps(row.get("opts", []))
            conn.execute("UPDATE settings SET opts=? WHERE category=? AND key=? AND opts<>?",
                         (opts, row["category"], row["key"], opts))
    return moved


def _migrate_changed_defaults(conn: sqlite3.Connection) -> list[str]:
    """Apply each :data:`_CHANGED_DEFAULTS` entry once per store; the names it changed."""
    changed: list[str] = []
    for name, category, key, old, new in _CHANGED_DEFAULTS:
        if conn.execute("SELECT 1 FROM settings_migrations WHERE name=?", (name,)).fetchone():
            continue
        cursor = conn.execute(
            "UPDATE settings SET value=? WHERE category=? AND key=? AND value=?",
            (json.dumps(new), category, key, json.dumps(old)),
        )
        conn.execute("INSERT INTO settings_migrations (name, applied_at) VALUES (?, ?)", (name, time.time()))
        if cursor.rowcount > 0:
            changed.append(name)
            logger.info("settings: %s.%s had the old shipped default and now has the new one", category, key)
    return changed

def value_source(category: str, key: str, value, raw=None) -> str:
    """H273 — where a stored value stands against its declaration: ``default`` when
    it equals the declared default, ``set`` when it differs (an owner write or a
    migration), ``undeclared`` for a stored key with no declaration, and
    ``unreadable`` for an encrypted secret whose key is lost (it reads as empty, which
    must not pass for the default). ``raw`` is the stored value before decryption."""
    spec = _SPEC.get((category, key))
    if spec is None:
        return "undeclared"
    if isinstance(raw, str) and raw.startswith(_ENC_PREFIX) and value == "":
        return "unreadable"
    return "default" if value == spec.get("value") else "set"


_NO_OVERLAY = object()


# ── G1 (H249/H267/H629): operator-pinned (managed) settings ──────────────
# An administrator's ``<managed dir>/config.yaml`` pins settings leaf by leaf
# (agents/core/managed_scope.py). Every reader here sees the pinned value, applied last
# (over the stored row and the product posture); every writer refuses to change one
# (``put_category``) or leaves it out of a bulk write and says so (import, reset, undo).


def _managed():
    from agents.core import managed_scope

    return managed_scope


class _Pin(NamedTuple):
    """One setting's pin: the value a reader gets (references expanded), the file that pins
    it, whether it was written as a reference, and whether it comes from the hub's record
    (:func:`record_pins_in_force`) because the file cannot be read here."""

    value: Any
    source: str
    referenced: bool = False
    recorded: bool = False


def _pin_for(category: str, key: str, current=None) -> _Pin | None:
    """One setting's :class:`_Pin`, or None when nothing pins it. Never raises: a reader
    must not fail on the managed layer."""
    try:
        managed = _managed()
        current = managed.scope() if current is None else current
        found = managed.setting_pin(category, key, current)
        pin = None
        if found is not None:
            raw = (getattr(current, "settings", None) or {}).get(category, {}).get(key)
            pin = _Pin(found[0], found[1], managed._has_reference(raw))
        unread = _unread_pin_files(current)
        if unread and (pin is None or pin.source not in unread):
            # the hub keeps the last version of the file it could read; a process that never
            # read one takes what the hub recorded from it
            kept = _recorded_pins().get(f"{category}.{key}")
            if kept is not None and kept.source in unread:
                return kept
        return pin
    except Exception:  # noqa: BLE001
        logger.warning("managed settings: could not read the pin for %s.%s", _logsafe(category), _logsafe(key),
                       exc_info=True)
        return None


def _unread_pin_files(current) -> frozenset[str]:
    """The managed settings files that are there and could not be read now."""
    return frozenset(row["path"] for row in getattr(current, "files", ())
                     if row.get("kind") == _managed().CONFIG_FILE and row.get("state") in ("unreadable", "untrusted"))


#: G1 — the last pin of each setting its declaration accepted, in this process.
_LAST_VALID_PIN: dict[tuple[str, str], Any] = {}
#: Whether each of them was written as a reference: a view does not show what one expands to.
_REFERENCED_PINS: dict[tuple[str, str], bool] = {}

# H248 — the hub keeps the last valid pin while the administrator's file is mistyped or
# cannot be read. Another process of the same profile (``nerva``) never read that pin, so the
# hub leaves a record of the pins in force in the settings store (``settings_meta``). A
# reader looks at it only when the file itself gives no valid pin, and only for the file the
# record names. The owner can write the store: the record is what the hub said, not the
# administrator's word, and a hub never prefers it to a pin it read itself.
_PIN_RECORD = "pins_in_force"
_pin_record_written: tuple | None = None


def _pin_record() -> dict[str, Any] | None:
    """The record as the store holds it; None when there is none that can be read."""
    try:
        if not DB_PATH.exists():
            return None
        conn = sqlite3.connect(DB_PATH.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)
        try:
            row = conn.execute("SELECT value FROM settings_meta WHERE key=?", (_PIN_RECORD,)).fetchone()
        finally:
            conn.close()
        entries = json.loads(row[0]) if row is not None else None
    except (OSError, sqlite3.Error, ValueError, TypeError):
        return None                                     # an older store, or nothing readable
    return entries if isinstance(entries, dict) else None


def _recorded_pins() -> dict[str, _Pin]:
    """The pins this profile's hub recorded, as ``{"category.key": pin}``; {} without a record."""
    out: dict[str, _Pin] = {}
    for name, entry in (_pin_record() or {}).items():
        if not isinstance(entry, dict) or not isinstance(entry.get("source"), str):
            continue
        try:
            value = (json.loads(_get_field_cipher().decrypt_value(entry["sealed"])) if "sealed" in entry
                     else entry["value"])
        except Exception:  # noqa: BLE001  # nosec B112 — a lost key or a damaged entry records nothing
            continue
        out[name] = _Pin(value, entry["source"], bool(entry.get("referenced")), True)
    return out


def _pin_entry(name: str, pin: _Pin) -> dict[str, Any]:
    """*pin* as the record keeps it: encrypted when a view would mask it, or when it was
    written as a reference (the administrator's environment supplied it)."""
    category, key = name.split(".", 1)
    kind = str(_SPEC.get((category, key), {}).get("kind", ""))
    entry: dict[str, Any] = {"source": pin.source}
    if pin.referenced or secret_for_view(category, key, kind) or masked_leaves(pin.value) != pin.value:
        entry["sealed"] = _get_field_cipher().encrypt_value(json.dumps(pin.value))
    else:
        entry["value"] = pin.value
    if pin.referenced:
        entry["referenced"] = True
    return entry


def _write_pin_record(pins: dict[str, _Pin]) -> None:
    entries = {}
    for name, pin in sorted(pins.items()):
        try:
            entries[name] = _pin_entry(name, pin)
        except Exception:  # noqa: BLE001 — what cannot be encrypted is not recorded
            logger.warning("managed settings: the pin of %s could not be recorded", _logsafe(name))
    conn = get_conn()
    try:
        with conn:
            conn.execute("INSERT OR REPLACE INTO settings_meta (key, value) VALUES (?, ?)",
                         (_PIN_RECORD, json.dumps(entries)))
    finally:
        conn.close()


def record_pins_in_force() -> None:
    """The hub's own step on each load of its runtime settings: forget the pins the
    administrator took away, and record the ones in force for the other processes of the
    profile. Writes only when the record changes; never raises."""
    global _pin_record_written
    from . import managed_agents

    current = _managed_scope_now()
    if current is None:
        return
    try:
        names = [(category, key) for category, values in current.settings.items() for key in values
                 if (category, key) in _SPEC]
        unread = _unread_pin_files(current)
        for gone in [name for name in list(_LAST_VALID_PIN) if name not in names and not unread]:
            _LAST_VALID_PIN.pop(gone, None)
            _REFERENCED_PINS.pop(gone, None)
        recorded = _recorded_pins()
        pins = {name: pin for name, pin in recorded.items() if pin.source in unread}
        for category, key in names:
            pin, name = _pin_for(category, key, current), f"{category}.{key}"
            if pin is None:
                continue
            _pinned_value(category, key, _SPEC[(category, key)].get("value"), pin)
            if (category, key) in _LAST_VALID_PIN:
                pins[name] = _Pin(_LAST_VALID_PIN[(category, key)], pin.source, _REFERENCED_PINS.get((category, key), False), True)
            elif name in recorded and recorded[name].source == pin.source:
                pins[name] = recorded[name]
        pins.update(managed_agents.in_force(current))       # an agent's pinned fields (H498)
        # Compared as a digest: this process writes a given record once into a given file, so
        # two hubs that kept different pins do not write over each other on every load. A
        # store put back from a copy is another file, and one without a record gets it again.
        at = DB_PATH.stat()
        mark = (_db_path_key(), at.st_dev, at.st_ino, hashlib.sha256(repr(sorted(pins.items())).encode()).hexdigest())
        if pins != recorded and (_pin_record_written != mark or _pin_record() is None):
            _write_pin_record(pins)
            _pin_record_written = mark
    except Exception:  # noqa: BLE001 — a record that cannot be written changes nothing in the hub
        logger.warning("managed settings: the pins in force could not be recorded", exc_info=True)


def _kept_pin(category: str, key: str, source: str) -> _Pin | None:
    """The last valid pin of a setting whose pin is refused now: the one this process read,
    else the one the profile's hub recorded from the same file."""
    if (category, key) in _LAST_VALID_PIN:
        return _Pin(_LAST_VALID_PIN[(category, key)], source, _REFERENCED_PINS.get((category, key), False))
    kept = _recorded_pins().get(f"{category}.{key}")
    return kept if kept is not None and kept.source == source else None


def pin_in_force(category: str, key: str, found: tuple[Any, str] | None) -> tuple[Any, str] | None:
    """*found* (``managed_scope.setting_pin``) for a reader that applies the pin by itself: the
    last valid pin stands in for an invalid one, or for a file that cannot be read here, as it
    does in :func:`get_value`. Without one *found* comes back, and the reader judges it."""
    pin = _pin_for(category, key)
    if pin is None:
        return found
    if (category, key) in _SPEC and validate_category(category, {key: pin.value}, references=False):
        pin = _kept_pin(category, key, pin.source) or pin
    return pin.value, pin.source


def _pinned_value(category: str, key: str, value: Any, pin) -> tuple[Any, list[str]]:
    """*value* with *pin* applied, and why the pin is not applied. A pinned value its
    declaration refuses is never handed to the hub; the last pin it accepted stays in force
    (an administrator's typo while the hub runs must not hand the setting back to the
    owner), and only with none the stored value is used. Either way the managed scope
    lists the problem and refuses every write."""
    def judged(candidate: Any) -> tuple[Any, list[str]]:
        merged = _managed().overlay(value, candidate)
        return merged, (validate_category(category, {key: merged}, references=False)
                        if (category, key) in _SPEC else [])

    merged, errors = judged(pin.value)
    if not errors:
        if not pin.recorded:
            _LAST_VALID_PIN[(category, key)] = pin.value
            _REFERENCED_PINS[(category, key)] = pin.referenced
        return merged, []
    last = _kept_pin(category, key, pin.source)
    if last is None:
        return value, errors
    kept, problems = judged(last.value)
    return (value if last.recorded and problems else kept), errors


def _pinned(category: str, key: str, value: Any) -> Any:
    """*value* as a reader sees it: the administrator's pin, if any, applied over it."""
    pin = _pin_for(category, key)
    if pin is None:
        return value
    return _pinned_value(category, key, value, pin)[0]


def _all_masked(pinned: Any) -> Any:
    return {k: _all_masked(v) for k, v in pinned.items()} if isinstance(pinned, dict) and pinned else MASK


def _mark_managed(category: str, row: dict, current) -> dict:
    """A view's row of a pinned setting: the value in effect and ``managed`` (the file
    that pins it, the pinned leaves below the key, and ``invalid`` when its declaration
    refuses the pinned value, which is then not applied)."""
    pin = _pin_for(category, row["key"], current)
    if pin is None:
        return row
    key = row["key"]
    value, errors = _pinned_value(category, key, row["value"], pin)
    kept = _kept_pin(category, key, pin.source) if errors else pin if pin.recorded else None
    raw = (getattr(current, "settings", None) or {}).get(category, {}).get(key)
    if raw is not None and pin.referenced and not errors and not pin.recorded:
        # a view shows a pinned ${NAME} as written, never its value from the administrator's
        # environment (as a stored ${env:...} is shown, H255); readers get the expansion
        value = _managed().overlay(row["value"], raw)
    elif kept is not None and kept.referenced:         # how it was written is no longer known
        value = _managed().overlay(row["value"], _all_masked(kept.value))
    row["value"] = value
    row["managed"] = {"source": pin.source,
                      "leaves": [".".join(str(p) for p in path) for path in _managed().leaves(pin.value) if path]}
    if errors:
        row["managed"]["invalid"] = errors
    if kept is not None:                                # H248: which last valid pin is in force
        row["managed"]["kept"] = "record" if kept.recorded else "memory"
    return row


def _managed_scope_now():
    try:
        return _managed().scope()
    except Exception:  # noqa: BLE001
        logger.warning("managed settings: the managed scope could not be read", exc_info=True)
        return None


def managed_setting_names(cat: str | None = None) -> list[str]:
    """The pinned settings, as ``category.key`` (every category when *cat* is None)."""
    current = _managed_scope_now()
    if current is None:
        return []
    return [name for name in _managed().pinned_setting_names(current)
            if cat is None or name.split(".", 1)[0] == cat]


def _posture_overlay(stored, current=None) -> tuple[str, dict]:
    """The selected product posture and the settings it forces while selected.
    ``stored`` is the raw ``product.posture`` row value (or None), read by the caller in
    the connection it already has open; an administrator's pin of it counts, safe mode turns
    it off and an unknown name is normalised to off, as the runtime settings do
    (product_posture.apply_to_runtime_settings)."""
    from agents.core import product_posture, safe_mode

    try:
        raw = product_posture.OFF if stored is None else json.loads(stored)
    except (TypeError, ValueError):
        raw = product_posture.OFF
    if (pin := _pin_for("product", "posture", current)) is not None:
        raw = _pinned_value("product", "posture", raw, pin)[0]
    name = product_posture.OFF if safe_mode.enabled() else product_posture.normalize(raw)
    return name, dict(product_posture.POSTURES[name].get("applies", {}))


def _posture_names() -> frozenset[str]:
    from agents.core import product_posture

    return product_posture.FORCED_NAMES


def _decided(category: str, key: str, value: Any, read_posture: Callable[[], Any]) -> Any:
    """*value* (the owner's, or the default) as a reader gets it: under the administrator's
    pin, else under the selected posture. ``read_posture`` gives the raw ``product.posture``
    row, and is asked only for the few settings a posture can force."""
    pin = _pin_for(category, key)
    if pin is not None:
        return _pinned_value(category, key, value, pin)[0]
    name = f"{category}.{key}"
    return _posture_overlay(read_posture())[1].get(name, value) if name in _posture_names() else value


def _posture_row(*, readonly: bool = False) -> str | None:
    """The raw ``product.posture`` row. Raises :class:`SettingsUnreadable`."""
    found, value = read_raw_setting("product", "posture", readonly=readonly)
    return json.dumps(value) if found else None


def _last_posture_row() -> str | None:
    """:func:`_posture_row` for a reader that keeps the last good value on a failed read."""
    try:
        return _posture_row()
    except SettingsUnreadable:
        held = _last_good_values.get(_db_path_key()) or {}
        return json.dumps(held["product", "posture"]) if ("product", "posture") in held else None


def _mark_overlay(category: str, row: dict, posture: tuple[str, dict]) -> dict:
    """H273 review — the stored row says ``default``, but a selected posture may put
    another value in effect: name it, so ``source`` is never the whole story.
    H259 — a declared setting that is not a secret also carries its ``default``, so
    the HUD can mark a changed one and put it back. A row only its own route writes
    names it (``written_by``), so the HUD shows it without an edit box."""
    spec = _SPEC.get((category, row["key"]))
    if spec is not None and not is_secret_setting(category, row["key"]):
        row["default"] = spec["value"]
    if (category, row["key"]) in ROUTE_ONLY:
        row["written_by"] = ROUTE_ONLY[(category, row["key"])]
    name, applies = posture
    forced = applies.get(f"{category}.{row['key']}", _NO_OVERLAY)
    if forced is not _NO_OVERLAY and "managed" not in row:      # G1: a pin beats the posture
        row["in_effect"] = forced
        row["overlay"] = f"product.posture:{name}"
    return row


def _with_env_refs(category: str, row: dict) -> dict:
    """H255 — a view shows a value as stored, ``${env:…}`` and all; a row that names
    variables carries ``env_refs`` (each name and whether it is set, never its value)."""
    refs = _env_refs(category, row["key"], row["value"])
    if refs:
        row["env_refs"] = refs
    if names_secret(row["value"]) and _credential_setting(category, row["key"]):
        # H272: the stored secrets it names, and whether the store has each now
        row["secret_refs"] = [{"name": name, "set": secret_refs.value_of(name) is not None}
                              for name in secret_refs.names(row["value"])]
    return row


def _offered(cat: str, key: str, opts: list) -> list:
    """The choices of a setting: the declared ones, and for ``jobs.wake`` those a plugin registered (H459)."""
    if (cat, key) != ("jobs", "wake"):
        return opts
    from .autonomy.jobs_wake import choices

    return [*opts, *(name for name in choices() if name not in opts)]


def get_all() -> dict[str, list[dict]]:
    """Every stored row as the admin panel and ``nerva config`` show it: the value as
    stored (an ``${env:…}`` reference as written, H255), its label, kind and source.
    ``interpolated(get_all())`` is the same rows as they are used."""
    _ensure_init()
    _require_readable_store()
    conn = get_conn()
    rows = conn.execute("SELECT category, key, value, label, kind, opts FROM settings ORDER BY category, key").fetchall()
    conn.close()
    groups: dict[str, list[dict]] = {}
    current = _managed_scope_now()
    posture = _posture_overlay(next((r["value"] for r in rows
                                     if r["category"] == "product" and r["key"] == "posture"), None), current)
    for r in rows:
        cat = r["category"]
        if cat not in groups:
            groups[cat] = []
        raw = json.loads(r["value"])
        value = _decrypt_if_secret(raw)
        groups[cat].append(_mark_overlay(cat, _mark_managed(cat, _with_env_refs(cat, {
            "key": r["key"],
            "value": value,
            "label": r["label"],
            "kind": r["kind"],
            "opts": _offered(cat, r["key"], json.loads(r["opts"])),
            "source": value_source(cat, r["key"], value, raw),
        }), current), posture))
    return groups

def get_value(category: str, key: str, default=None):
    """Return a healthy-store value or missing-key default; retain last good on failure."""
    try:
        _ensure_init()
        _require_readable_store()
        conn = get_conn()
        try:
            row = conn.execute(
                "SELECT value FROM settings WHERE category=? AND key=?",
                (category, key),
            ).fetchone()
        finally:
            conn.close()
        if row is None:
            return _decided(category, key, default, _last_posture_row)
        raw = json.loads(row["value"])
        _last_good_values.setdefault(_db_path_key(), {})[(category, key)] = raw
        # H255 — a value is read for use: its ${env:…} references expanded, the row unchanged.
        # G1, H248 — then the administrator's pin, or what the selected posture forces.
        return _decided(category, key, _interpolated(category, key, _decrypt_if_secret(raw)), _last_posture_row)
    except SettingsUnreadable as exc:
        return _decided(category, key, _recover_value(category, key, exc), _last_posture_row)
    except (OSError, sqlite3.Error, ValueError, TypeError) as exc:
        return _decided(category, key, _recover_value(category, key, exc), _last_posture_row)


def stored_text(category: str, key: str) -> str:
    """The text the store holds for a setting, still encrypted where it is; "" for none."""
    conn = get_conn()
    try:
        row = conn.execute("SELECT value FROM settings WHERE category=? AND key=?", (category, key)).fetchone()
    finally:
        conn.close()
    held = json.loads(row["value"]) if row is not None else ""
    return held if isinstance(held, str) else ""


def read_raw_setting(category: str, key: str, *, readonly: bool = False) -> tuple[bool, Any]:
    """Read one decoded store value without environment expansion or managed pins.

    ``readonly`` skips database creation, schema initialization and migration.
    SQLite may still need WAL sidecars when reading an existing store.
    """
    try:
        if readonly:
            conn = sqlite3.connect(DB_PATH.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.25)
            conn.row_factory = sqlite3.Row
        else:
            _ensure_init()
            conn = get_conn()
        try:
            row = conn.execute(
                "SELECT value FROM settings WHERE category=? AND key=?",
                (category, key),
            ).fetchone()
        finally:
            conn.close()
    except Exception as exc:
        report_unreadable(DB_PATH, exc)
        raise SettingsUnreadable(f"{type(exc).__name__}: {exc}") from exc
    if row is None:
        return False, None
    try:
        value = _decrypt_if_secret(json.loads(row["value"]))
    except Exception as exc:
        report_unreadable(DB_PATH, exc)
        raise SettingsUnreadable(f"{type(exc).__name__}: {exc}") from exc
    return True, value


def read_setting(category: str, key: str, *, readonly: bool = False) -> tuple[bool, Any]:
    """``(found, value)`` for one setting, raising :class:`SettingsUnreadable` when the
    store cannot be read. For a guard that must fail closed: ``get_value`` turns every
    error into the default, which for an "on by default" switch means on.
    """
    found, value = read_raw_setting(category, key, readonly=readonly)
    if not found:
        pin = _pin_for(category, key)                    # G1: a pinned setting is found
        return (False, None) if pin is None else (True, _pinned(category, key, None))
    # H255: read for use, references expanded; then the administrator's pin (G1) or what the
    # selected posture forces (H248)
    return True, _decided(category, key, _interpolated(category, key, value),
                          lambda: _posture_row(readonly=readonly))


def read_settings(category: str, keys: Iterable[str], *, scope=None) -> dict[str, Any]:
    """Several settings of one category as :func:`read_setting` reads each, from one snapshot
    of the store; a key that is neither stored nor pinned is left out. Raises
    :class:`SettingsUnreadable`. *scope* is a managed scope the caller already read."""
    keys = tuple(keys)
    try:
        _ensure_init()
        conn = get_conn()
        try:
            rows = conn.execute(
                f"SELECT key, value FROM settings WHERE category=? AND key IN ({','.join('?' * len(keys))})",  # nosec B608
                (category, *keys)).fetchall()
        finally:
            conn.close()
        held = {row["key"]: _decrypt_if_secret(json.loads(row["value"])) for row in rows}
    except Exception as exc:
        report_unreadable(DB_PATH, exc)
        raise SettingsUnreadable(f"{type(exc).__name__}: {exc}") from exc
    out = {}
    for key in keys:
        pin = _pin_for(category, key, scope)
        if key in held or pin is not None:
            value = _interpolated(category, key, held[key]) if key in held else None
            out[key] = value if pin is None else _pinned_value(category, key, value, pin)[0]
            if pin is None and f"{category}.{key}" in _posture_names():
                out[key] = _posture_overlay(_posture_row(), scope)[1].get(f"{category}.{key}", value)
    return out


def read_job_tool_policy() -> dict[str, Any]:
    """Read three scheduled-tool settings in one read-only SQLite snapshot.

    Missing rows in a readable legacy store use their shipped defaults. A missing
    store or malformed saved value is never a reason to restore a wider policy.
    """
    defaults = {"platform_toolsets": {}, "disabled_toolsets": [],
                "allow_agent_scheduling": False}
    try:
        path = DB_PATH.resolve()
        conn = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0)
        try:
            conn.execute("BEGIN")
            rows = conn.execute("""SELECT category,key,value FROM settings WHERE
                (category='llm' AND key='platform_toolsets') OR
                (category='agents' AND key='disabled_toolsets') OR
                (category='autonomy' AND key='allow_agent_scheduling')""").fetchall()
            values = dict(defaults)
            for _category, key, raw in rows:
                values[key] = json.loads(raw)
            for category, key in (("llm", "platform_toolsets"), ("agents", "disabled_toolsets"),
                                  ("autonomy", "allow_agent_scheduling")):
                values[key] = _pinned(category, key, values[key])       # G1
            from .job_toolsets import validate_policy_setting

            validate_policy_setting('platform_toolsets', values['platform_toolsets'])
            validate_policy_setting('disabled_toolsets', values['disabled_toolsets'])
            if type(values['allow_agent_scheduling']) is not bool:
                raise ValueError('allow_agent_scheduling must be true or false')
            conn.commit()
            return values
        finally:
            conn.close()
    except (OSError, sqlite3.Error, ValueError, TypeError) as exc:
        report_unreadable(DB_PATH, exc)
        raise SettingsUnreadable("scheduled tool policy store is unreadable") from exc


def read_telegram_owner_binding() -> dict[str, Any]:
    """One read-only authority snapshot; a busy/missing store raises immediately.

    This hot-path guard must neither seed a database nor wait for its writer.
    Owner IDs and destination are not secret or product-posture overlay settings.
    """
    try:
        conn = sqlite3.connect(DB_PATH.resolve().as_uri() + "?mode=ro", uri=True, timeout=0)
        try:
            rows = conn.execute(
                "SELECT key, value FROM settings WHERE category=? AND key IN (?, ?)",
                ("autonomy", "owner_chat_id", "owner_user_ids"),
            ).fetchall()
        finally:
            conn.close()
        binding = {f"autonomy.{key}": json.loads(value) for key, value in rows}
    except Exception as exc:
        report_unreadable(DB_PATH, exc)
        raise SettingsUnreadable(f"{type(exc).__name__}: {exc}") from exc
    for key in ("owner_chat_id", "owner_user_ids"):                       # G1
        if _pin_for("autonomy", key) is not None:
            binding[f"autonomy.{key}"] = _pinned("autonomy", key, binding.get(f"autonomy.{key}"))
    return binding


_change_listeners: list = []


def on_change(listener) -> None:
    """Call ``listener(category, values)`` after a write in this process: a category
    write passes what it wrote, a reseed passes ``(None, None)``. A listener that raises
    is logged and skipped; it never fails the write."""
    if listener not in _change_listeners:
        _change_listeners.append(listener)


def _changed(category, values) -> None:
    for listener in list(_change_listeners):
        try:
            listener(category, values)
        except Exception:
            logger.warning("a settings change listener failed", exc_info=True)


def _changed_as_used(category: str, values: dict[str, Any]) -> None:
    """Tell the listeners what a write stored, each value as it is used: a ``${env:…}``
    reference reaches them expanded (H255), whichever writer stored it (a category write,
    an import, a reset, an undo)."""
    if category == "security" and "website_blocklist" in values:
        from .security.website_policy import invalidate_cache
        invalidate_cache()
    _changed(category, {key: _decided(category, key, _interpolated(category, key, value), _last_posture_row)
                        for key, value in values.items()})


def get_category(cat: str) -> list[dict]:
    _ensure_init()
    conn = get_conn()
    rows = conn.execute(
        "SELECT key, value, label, kind, opts FROM settings WHERE category=? ORDER BY key",
        (cat,),
    ).fetchall()
    stored = conn.execute("SELECT value FROM settings WHERE category='product' AND key='posture'").fetchone()
    conn.close()
    out = []
    current = _managed_scope_now()
    posture = _posture_overlay(stored["value"] if stored is not None else None, current)
    for r in rows:
        raw = json.loads(r["value"])
        value = _decrypt_if_secret(raw)
        out.append(_mark_overlay(cat, _mark_managed(cat, _with_env_refs(cat, {
            "key": r["key"],
            "value": value,
            "label": r["label"],
            "kind": r["kind"],
            "opts": _offered(cat, r["key"], json.loads(r["opts"])),
            "source": value_source(cat, r["key"], value, raw),
        }), current), posture))
    return out


# ── settings integrity (AUD-8 / F10) ──────────────────────────────
# Validate an admin settings write against each key's declared schema (its
# DEFAULTS entry) before it is persisted, so a malformed value (wrong type, or
# off the select allow-list) is rejected with 422 instead of corrupting a setting
# that the rest of the system then reads back and trusts. Unknown keys are not an
# error here — put_category already ignores them.
_SPEC: dict[tuple[str, str], dict[str, Any]] = {(d["category"], d["key"]): d for d in DEFAULTS}


def selected_status_fields(raw: Any) -> frozenset[str] | None:
    """Validate a stored display selection, including rows predating write bounds."""
    if (not isinstance(raw, list) or len(raw) > 20
            or any(type(item) is not str or item not in _STATUS_FIELDS for item in raw)
            or len(set(raw)) != len(raw)):
        return None
    return frozenset(raw)


# H583 — the OpenRouter provider-slug lists refuse anything that is not a slug.
_ROUTING_SLUG_KEYS = frozenset(_routing.SETTINGS_KEYS[name] for name in _routing.SLUG_LISTS)


#: The learning loop's integer knobs and their bounds (review-H465c m-2): a
#: review_max_tokens of 0 would mean "until the context is full" to a local backend.
_LEARNING_INT_BOUNDS = {
    "review_max_tokens": (1, 32768), "review_daily_budget": (0, 1000), "review_every_n": (1, 100),
    "review_idle_gap_s": (0, 86400), "review_max_facts": (0, 20),
}


#: H486 — the per-turn ceilings: a whole number of calls, 0 = that ceiling off.
_TURN_CEILING_KEYS = frozenset({"tool_loop_web_search_cap", "tool_loop_subagent_spawn_cap"})


#: H262 — the data lifecycle's whole-number knobs (and H467's) and their bounds, per (category, key):
#: a day count or an interval, never a fraction, a bool or a negative.
_LIFECYCLE_INT_BOUNDS: dict[tuple[str, str], tuple[int, int]] = {
    ("learning", "curator_stale_days"): (1, 36500),
    ("learning", "curator_archive_days"): (1, 36500),
    ("learning", "curator_purge_days"): (0, 36500),
    ("retention", "conversation_ttl_days"): (0, 36500), ("retention", "audit_ttl_days"): (0, 36500),
    ("retention", "ingestion_ttl_days"): (0, 36500), ("retention", "min_interval_hours"): (1, 720),
    ("retention", "min_vacuum_interval_days"): (0, 365), ("memory", "auto_archive_days"): (0, 3650),
    ("llm", "kanban_failure_limit"): (1, 20), ("llm", "kanban_diag_blocked_hours"): (1, 8760),
    ("llm", "kanban_diag_ready_minutes"): (1, 10080), ("llm", "kanban_diag_block_cycles"): (2, 100),
    ("llm", "kanban_planning_daily"): (0, 1000), ("llm", "kanban_auto_decompose_per_tick"): (1, 10),
    ("llm", "execute_code_max_kernels"): (1, 32), ("llm", "execute_code_idle_ttl"): (30, 86_400),
    ("llm", "tool_result_context_window"): (0, 10_000_000), ("llm", "tool_result_retention_seconds"): (60, 31_536_000),
    ("llm", "tool_result_max_files"): (1, 100_000), ("security", "sandbox_max_tool_calls"): (1, 10_000),
    ("memory", "checkpoint_every"): (1, 1000), ("memory", "backup_keep"): (1, 3650),
    ("autonomy", "max_subagents"): (1, 16), ("autonomy", "max_subagent_depth"): (1, 16),
    ("agents", "clarify_timeout_seconds"): (30, 86_400), ("voice", "wyoming_port"): (1, 65_535),
    ("autonomy", "company_tick_seconds"): (60, 86_400), ("autonomy", "presence_ttl"): (60, 86_400),
    ("autonomy", "learning_loop_interval_hours"): (0, 720),
}


def bounded_learning_int(key: str, raw: Any, default: int) -> int:
    """A learning knob as its readers use it: an integer within its declared bounds, else
    ``default``. The bounds are enforced on write; this holds them for a row written
    before them, restored from a backup or edited by hand (review-H465d nit 4)."""
    low, high = _LEARNING_INT_BOUNDS[key]
    if isinstance(raw, bool):
        return default
    try:
        value = int(float(raw))
    except (TypeError, ValueError, OverflowError):
        return default
    return value if low <= value <= high else default


def _validate_value(key: str, value: Any, kind: str, opts: list) -> str | None:
    """Return an error string if *value* violates the *kind*'s schema, else None."""
    if key in {"platform_toolsets", "disabled_toolsets"}:
        from .job_toolsets import validate_policy_setting

        try:
            validate_policy_setting(key, value)
        except ValueError as exc:
            return str(exc)
    if key == "execute_code_project_root" and (
            not isinstance(value, str) or len(value) > 2048 or "\x00" in value
            or (value != "" and (value != value.strip() or not os.path.isabs(value)))):
        return f"{key}: expected an absolute project folder path or empty"
    if key == "platform_memory_notifications" and (
            not isinstance(value, dict) or len(value) > 32
            or any(not isinstance(name, str) or re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", name) is None
                   or mode not in ("off", "on", "verbose") for name, mode in value.items())):
        return f"{key}: expected up to 32 platform names, each mapped to off, on or verbose"
    if key == "status_bar_fields" and selected_status_fields(value) is None:
        return f"{key}: expected up to twenty distinct declared status fields"
    if key == "execute_code_env_passthrough":
        from .code_env import _passable_name

        if (not isinstance(value, list) or len(value) > 64
                or not all(_passable_name(name) for name in value)
                or len(set(value)) != len(value)):
            return f"{key}: expected up to 64 distinct safe environment variable names"
    if key == "execute_code_image" and (
            not isinstance(value, str) or (value != "" and re.fullmatch(
                r"[a-zA-Z0-9][a-zA-Z0-9./:_-]*@sha256:[0-9a-fA-F]{64}", value) is None)):
        return f"{key}: expected a Docker image pinned by sha256 digest or empty"
    if key == "execute_code_target" and (
            not isinstance(value, str) or (value != "" and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", value) is None)):
        return f"{key}: expected the name of an SSH machine from the execution targets, or empty"
    if key == "stt_command_provider":
        from .voice.provider_store import valid_provider_id
        if value != "" and not valid_provider_id(value):
            return f"{key}: expected an approved provider name or empty for the legacy command"
    if key == "timezone":
        from .autonomy.schedule_timezone import zone_problem

        problem = zone_problem(value)
        if problem:
            return f"{key}: {problem}"
    if key == "client_metadata_url" and value != "":
        from .mcp.oauth_client import document_problem

        if problem := document_problem(value):
            return f"{key}: {problem}"
    if key == "media_send_timeout_seconds" and (type(value) is not int or not 1 <= value <= 300):
        return f"{key}: expected an integer between 1 and 300 seconds"
    if key == "web_detached_seconds" and (type(value) is not int or not 0 <= value <= 3600):
        return f"{key}: expected an integer from 0 to 3600 seconds"
    if key == "run_timeout_seconds" and (type(value) is not int or not 0 <= value <= 86_400):
        return f"{key}: expected an integer between 0 (unbounded) and 86400 seconds"
    if key == "subagent_timeout_seconds" and (type(value) is not int or not 5 <= value <= 3600):
        return f"{key}: expected an integer between 5 and 3600 seconds"
    if key == "subagent_stall_seconds" and (type(value) is not int or not 10 <= value <= 3600):
        return f"{key}: expected an integer between 10 and 3600 seconds"
    if key == "subagent_max_cost_usd" and (type(value) not in (int, float) or not 0 <= value <= 1000):
        return f"{key}: expected a number of dollars from 0 (no limit of its own) to 1000"
    if key == "worktree_reclaim_max_age_hours" and (type(value) is not int or not 1 <= value <= 8760):
        return f"{key}: expected an integer between 1 and 8760 hours"
    if key == "log_max_mb" and (type(value) is not int or not 1 <= value <= 10_000):
        return f"{key}: expected a whole number of megabytes from 1 to 10000"
    if key == "log_backups" and (type(value) is not int or not 0 <= value <= 1000):
        return f"{key}: expected a whole number from 0 to 1000"
    if key == "task_max_seconds" and (type(value) is not int or not 1 <= value <= 86_400):
        return f"{key}: expected an integer between 1 and 86400 seconds"
    if key == "credential_bindings":
        from .security.credential_boundary import setting_problem

        problem = setting_problem(value)
        if problem:
            return f"{key}: {problem}"
    if key in ("child_network_hosts", "child_network_open"):
        from .security.child_network import setting_problem as network_problem

        problem = network_problem(key, value)
        if problem:
            return f"{key}: {problem}"
    if key == "sandbox_temp_dir":
        from .exec_cache import choice_problem

        problem = choice_problem(value)
        if problem:
            return f"{key}: {problem}"
    if key == "piper_model_dir" and isinstance(value, str) and value.strip() and (
            not os.path.isabs(value.strip()) or not os.path.isdir(value.strip())):
        return f"{key}: an absolute path to an existing directory, or empty for <data>/voice/piper"
    if key == "sandbox_temp_max_age_hours" and (
            isinstance(value, bool) or not isinstance(value, (int, float))
            or not (isinstance(value, int) or math.isfinite(value)) or not 1 <= value <= 8760):
        return f"{key}: expected a number of hours between 1 and 8760"
    if key == "howard_model" and isinstance(value, str):
        from .llm.howard_model import setting_problem as howard_problem

        problem = howard_problem(value)
        if problem:
            return f"{key}: {problem}"
    if key == "subagent_model" and isinstance(value, str) and value:
        from .llm.job_selection import validate_pins

        try:
            validate_pins({"model": value})
        except ValueError as exc:
            return f"{key}: {exc}"
    if key == "artifact_ttl_days" and (type(value) is not int or not 0 <= value <= 36500):
        return f"{key}: expected an integer between 0 and 36500 days"
    if key in _LEARNING_INT_BOUNDS:
        low, high = _LEARNING_INT_BOUNDS[key]
        if type(value) is not int or not low <= value <= high:
            return f"{key}: expected an integer between {low} and {high}"
    if key == "review_tools":
        from .learning.review_policy import review_tools_problem

        problem = review_tools_problem(value)
        if problem:
            return f"{key}: {problem}"
    if key in _TURN_CEILING_KEYS and (type(value) is not int or not 0 <= value <= 10_000):
        return f"{key}: expected an integer between 0 (no ceiling) and 10000 calls per turn"
    if kind == "toggle":
        if not isinstance(value, bool):
            return f"{key}: expected a boolean (toggle)"
    elif kind in ("number", "slider"):
        # bool is an int subclass — exclude it so a toggle value can't pass as a number.
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return f"{key}: expected a number"
        # NaN and the infinities are JSON-storable but no setting means them (H428:
        # a NaN recall timeout silently switched recall off).
        if isinstance(value, float) and not math.isfinite(value):
            return f"{key}: expected a finite number"
        if key in ("daily_cost_cap_usd", "turn_cost_cap_usd") and (value < 0 or value > sys.float_info.max):
            return f"{key}: expected a non-negative USD amount"
    elif kind == "select":
        if value not in opts:
            return f"{key}: {value!r} is not one of {opts}"
    elif kind in ("text", "model-select"):
        if not isinstance(value, str):
            return f"{key}: expected a string"
    elif kind == "tags":
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            return f"{key}: expected a list of strings (tags)"
        if key in _ROUTING_SLUG_KEYS:
            problem = _routing.slug_list_problem(key, value)
            if problem:
                return problem
    # 'json' and any unknown kind accept any JSON-serializable value.
    return None


def _session_setting_problem(key: str, value: Any) -> str | None:
    """Apply the same bounds the route lifecycle reads, before an owner write."""
    from .channels.session_reset import ResetPolicy, SessionResetError, resolve_policy
    from .turn_runtime import MAX_CAP, MAX_STALE_SECONDS, MIN_STALE_SECONDS

    try:
        if key in {"reset_mode", "idle_minutes", "daily_hour"}:
            field = "mode" if key == "reset_mode" else key
            ResetPolicy(**{field: value})
        elif key in {"reset_by_type", "reset_by_channel"}:
            resolve_policy(lambda name, default: value if name == f"sessions.{key}" else default,
                           "telegram", "private")
        elif key == "reset_triggers":
            if not isinstance(value, list) or len(value) > 32 or any(
                not isinstance(item, str) or not item.strip() or len(item) > 120 for item in value
            ):
                return f"{key}: expected up to 32 non-empty commands of at most 120 characters"
            from .slash_access import floor_command

            # H058: the floor always wins — /help and /whoami answer every sender.
            for item in value:
                floor = floor_command(item)
                if floor is not None:
                    return (f"{key}: {item!r} is /{floor} — /help and /whoami answer every sender "
                            "and no setting takes them away, so neither can be a reset trigger")
        elif key == "stall_seconds":
            if type(value) not in (int, float) or not math.isfinite(value) or not 1 <= value <= 86400:
                return f"{key}: expected a number between 1 and 86400 seconds"
        elif key == "max_concurrent_sessions":
            if type(value) is not int or not 1 <= value <= MAX_CAP:
                return f"{key}: expected a whole number between 1 and {MAX_CAP}"
        elif key == "stale_turn_seconds":
            if type(value) not in (int, float) or not (
                    value == 0 or MIN_STALE_SECONDS <= value <= MAX_STALE_SECONDS):
                return f"{key}: expected 0 (off) or {MIN_STALE_SECONDS} to {MAX_STALE_SECONDS} seconds"
        elif key == "store_max_age_days":
            if type(value) is not int or not 0 <= value <= 36500:
                return f"{key}: expected an integer between 0 and 36500 days"
    except SessionResetError as exc:
        return f"{key}: {exc}"
    return None


#: Declared settings one route writes, never a generic settings write (review-H329 F1):
#: switching a skill back on widens what the hub does, so it goes through the skill switch
#: route, which records it in the intent log and refuses when it cannot. A settings write,
#: an import and ``nerva config set`` refuse them; an export and a reset leave them out.
ROUTE_ONLY: dict[tuple[str, str], str] = {
    ("security", "data_training_ack"): "Console → Trust → Data handling (POST /api/security/data-handling/ack)",
    ("security", "data_training_role_ack"): "Console → Trust → Data handling (POST /api/security/data-handling/ack)",
    ("skills", "disabled"): "Console → Trust → Skill Switches (POST /api/skills/switch)",
    ("skills", "channel_disabled"): "Console → Trust → Skill Switches (POST /api/skills/switch)",
    ("skills", "agent_disabled"): "Console → Skills (POST /api/skills/switch)",
    ("skills", "toolsets_disabled"): "Console → Skills → Tools (POST /api/capabilities/toolsets/switch)",
    # H613 — a command provider makes the hub run a program: set only through its route, which
    # sends the request to the approval queue's irreversible tier (voice/command_settings.py).
    ("voice", "tts_command"): "Console → Admin → Settings → Voice → Command providers (POST /api/admin/voice/commands)",
    ("voice", "stt_command"): "Console → Admin → Settings → Voice → Command providers (POST /api/admin/voice/commands)",
    # H422 — the curated memory's owner switch: its route records it in the intent log and
    # applies it to the running hub at once, and reports whether memory is then on.
    ("memory", "core_enabled"): "Console → Memory → Long-Term Memory, or nerva memory off|on (POST /api/memory/switch)",
    # H443 — switching the gate off lets the review write memory on its own again: its
    # route records that in the intent log first, and refuses when it cannot.
    ("memory", "write_approval"): "Console → Memory → Long-Term Memory (POST /api/memory/approval)",
    # H379 — a background route sends conversation text to a cloud: its route says what
    # leaves, asks for that acknowledgement and records it before anything is stored.
    ("llm", "auxiliary_routes"): "Console → Admin → Model Panel (PUT /api/model/auxiliary)",
    # H219 — where approved commands run: its routes ask the kernel and the audit log first.
    ("terminal", "default_target"): "Console → Execution targets (PUT /api/environments/chosen)",
    ("terminal", "targets"): "Console → Execution targets (PUT /api/environments/targets/{name})",
    # H635 — a cloud row of these lists sends the same text, so it asks for the same consent.
    ("llm", "auxiliary_fallbacks"): ("Console → Model Setup → Task models (PUT /api/admin/local-fallbacks), "
                                     "or nerva config fallbacks --task TASK"),
}


def route_only_problems(cat: str, keys) -> list[str]:
    """Why a generic write of ``keys`` of ``cat`` is refused: one line per route-only key."""
    return [f"{key}: changed only in {ROUTE_ONLY[(cat, key)]}" for key in keys if (cat, key) in ROUTE_ONLY]


_MODEL_CHOICE = ("a model choice: the selection guards (H378) or the provider route judged the "
                 "model written, so an environment variable must not change it after them")
_OWNER_BINDING = "who the owner is: it moves only by a settings write, never by an environment variable"

#: H255 — settings read exactly as stored: a ``${…}`` in them is never expanded
#: (``settings_interpolation``), each for the reason given. Every route-only row is literal
#: too: its own route judged the exact value, and for some of them an approval did.
LITERAL: dict[tuple[str, str], str] = {
    ("skills", "template_vars"): "literal text a skill body names as ${name} (H340); never an environment variable",
    ("commands", "quick_commands"): ("shell commands: a ${VAR} in one is the shell's, and the approval "
                                     "shows the command as it is stored"),
    ("desktop", "app_launchers"): "the exact program and arguments a launch starts",
    ("mcp", "servers"): ("an MCP server's environment is the stdio allow-list's (JARVIS_MCP_STDIO_ALLOWED_ENV); "
                         "a reference in its command would put a variable the list withholds on the child's argv"),
    ("autonomy", "owner_chat_id"): _OWNER_BINDING,
    ("autonomy", "owner_user_ids"): _OWNER_BINDING,
    ("memory", "export_owner_names"): _OWNER_BINDING,
    ("memory", "provider_consent"): "where the owner's texts may be sent: it moves only by a settings write",
    ("channels", "directory"): "where Nerva's own messages go: it moves only by a settings write",
    ("llm", "default_model"): _MODEL_CHOICE,
    ("llm", "howard_model"): _MODEL_CHOICE,
    ("llm", "auxiliary_models"): _MODEL_CHOICE,
    ("llm", "auxiliary_routes"): _MODEL_CHOICE,
    ("llm", "auxiliary_fallbacks"): _MODEL_CHOICE,
    ("llm", "local_fallbacks"): _MODEL_CHOICE,
    ("llm", "claude_model"): _MODEL_CHOICE,
    ("llm", "gemini_model"): _MODEL_CHOICE,
    ("llm", "compatible_provider"): _MODEL_CHOICE,
    ("llm", "compatible_model"): _MODEL_CHOICE,
    ("llm", "openrouter_data_collection"): _MODEL_CHOICE,
    ("autonomy", "subagent_model"): _MODEL_CHOICE,
    ("autonomy", "subagent_provider"): _MODEL_CHOICE,
}


def is_literal(cat: str, key: str) -> bool:
    """H255 — whether a ``${…}`` in this setting stays as written (never expanded)."""
    return (cat, key) in LITERAL or (cat, key) in ROUTE_ONLY


def _credential_setting(cat: str, key: str) -> bool:
    """H255 review — a declared setting that holds a credential (encrypted at rest, or named
    like one: ``is_secret_setting``). Its consumer sends it to its own vendor, and every
    view, export and support bundle treats it as a secret."""
    return (cat, key) in _SPEC and is_secret_setting(cat, key)


def _refuser(cat: str, key: str) -> _interp.Refuse:
    """H255 review — which variables this setting may not expand, and why (see
    ``settings_interpolation``): an expansion must never show a value that
    ``/api/admin/env`` masks to a route, a host or a prompt the setting reaches. The
    hub's own credentials, never; another credential, only in a credential setting; and
    outside one, no variable whose value looks like a credential."""
    credential = _credential_setting(cat, key)

    def refuse(name: str, value: str | None) -> str | None:
        reason = _interp.refusal(name, credential_setting=credential)
        if reason is None and value is not None and not credential and _looks_like_credential(value):
            reason = _interp.CREDENTIAL_VALUE
        return reason

    return refuse


def _interpolated(cat: str, key: str, value: Any) -> Any:
    """H255 — *value* (decrypted) as it is used: its ``${NAME}`` / ``${env:NAME}``
    references expanded against the environment now, except a variable this setting may
    not name (:func:`_refuser`). The expanded value must pass the same checks a write of
    it would; one that does not stays as written (a reference must not carry a value past
    the check its setting has), and outside a credential setting it must not look like a
    credential the stored text did not already hold (``http://${U}:${P}@host``).

    H272 — a credential setting may also name a stored secret, ``{{secret:NAME}}``: it reads
    as that secret's value now, and as blank when it has none, never as the text."""
    if is_literal(cat, key):
        return value
    stored_secret = names_secret(value) and _credential_setting(cat, key)
    if not stored_secret and not _interp.has_refs(value):
        return value
    refuse = _refuser(cat, key)
    if stored_secret:
        expanded = secret_refs.resolve_setting(
            f"{cat}.{key}", value, lambda text: _interp.expand(text, setting=f"{cat}.{key}", refuse=refuse))
        if not expanded:
            return ""
    else:
        expanded = _interp.expand(value, setting=f"{cat}.{key}", refuse=refuse)
    if expanded == value:
        return value
    if (not _credential_setting(cat, key) and _looks_like_credential(expanded)
            and not _looks_like_credential(_interp.without_refs(value))):
        logger.warning("setting %s.%s: what its environment references expand to looks like a "
                       "credential, which only a credential setting may hold; kept as written",
                       _logsafe(cat), _logsafe(key))
        return value
    try:
        # The references still in it are ones this expansion refused (or left unset): they
        # stay as text on purpose, so only the setting's own checks judge it here.
        problems = validate_category(cat, {key: expanded}, references=False) if (cat, key) in _SPEC else []
    except Exception:  # noqa: BLE001 — a check that cannot run does not let the value through
        problems = ["unchecked"]
    if problems:
        # The problem text may quote the value; only the name is logged.
        logger.warning("setting %s.%s: what its environment reference expands to is not a value "
                       "it accepts; %s", _logsafe(cat), _logsafe(key),
                       "read as not set" if stored_secret else "kept as written")
        return "" if stored_secret else value
    return expanded


def _env_refs(cat: str, key: str, value: Any) -> list[dict[str, Any]]:
    """H255 — the variables a stored value names (``{"name", "set"}``, plus ``refused``
    with the reason for one this setting may not name), for a view; [] for a literal
    setting. Names only: a view never carries what a variable holds."""
    return [] if is_literal(cat, key) else _interp.references(value, refuse=_refuser(cat, key))


def names_reference(cat: str, key: str) -> bool:
    """H272 — whether the setting is stored as a reference (``${NAME}``, ``{{secret:NAME}}``),
    so that what it stands for may change without a write. Never raises."""
    try:
        found, value = read_raw_setting(cat, key)
    except SettingsUnreadable:
        return False
    return found and (names_secret(value) or _interp.has_refs(value))


def _stored_secret_problem(cat: str, key: str, value: Any) -> str | None:
    """H272 — why a value being written may not name a stored secret as it does."""
    if not any(names_secret(text) for text in _strings(value)):
        return None
    if (cat, key) == ("mcp", "servers"):
        return (f"{key}: a server does not read {{{{secret:NAME}}}}: give it the key in its own form on the MCP "
                "screen, which stores it for that server only")
    if is_literal(cat, key):
        return None                             # its own rule judges the text
    if not _credential_setting(cat, key):
        return f"{key}: names a stored secret, which only a credential setting may name"
    why = secret_refs.malformed(value)
    return f"{key}: {why}" if why else None


def _reference_problem(cat: str, key: str, value: Any) -> str | None:
    """H255 review — a write may not name a variable this setting must never expand: the
    write is refused, naming the variable and why (never its value)."""
    if why := _stored_secret_problem(cat, key, value):
        return why
    if is_literal(cat, key) or not _interp.has_refs(value):
        return None
    for ref in _env_refs(cat, key, value):
        if ref.get("refused"):
            return f"{key}: names the environment variable {ref['name']}, {ref['refused']}"
    return None


def interpolated(groups: dict[str, list[dict]]) -> dict[str, list[dict]]:
    """H255 — rows as :func:`get_all` returns them, each value as it is used (references
    expanded; a row without one is the same object). The orchestrator's runtime settings
    load this way; a view never does."""
    def used(cat: str, row: dict) -> dict:
        value = _interpolated(cat, str(row.get("key", "")), row.get("value"))
        if "managed" in row:
            # G1 — for use, the pin again (expanded from the process environment only): a
            # reference the owner's .env supplies never reaches a pinned leaf
            value = _pinned(cat, str(row.get("key", "")), value)
        return row if value is row.get("value") else {**row, "value": value}

    return {cat: [used(cat, row) for row in rows] for cat, rows in groups.items()}


def env_ref_names(groups: dict[str, list[dict]]) -> list[str]:
    """H255 — every variable the rows of *groups* name (their ``env_refs``), each once."""
    names: list[str] = []
    for rows in groups.values():
        for row in rows:
            for ref in row.get("env_refs") or ():
                if not ref.get("refused") and ref.get("name") not in names:
                    names.append(ref["name"])   # a refused name never expands: nothing to reload
            # H272: the runtime settings hold what a stored secret was, so they load again
            for ref in row.get("secret_refs") or ():
                if (mark := "{{secret:" + ref["name"] + "}}") not in names:
                    names.append(mark)
    return names


def _keep_reference(cat: str, key: str, value: Any, stored_json: Any) -> Any:
    """H255 — what a write of *value* stores over the row now holding *stored_json*: the
    stored ``${…}`` reference wherever *value* is what it expands to, so a save never
    writes the expanded secret (Hermes ``_preserve_env_ref_templates``)."""
    if cat == "llm" and key in ("auxiliary_models", "auxiliary_routes", "auxiliary_fallbacks"):
        # A form can echo the effective map. Keep each managed task's underlying
        # profile choice so removing the pin restores it, even on a sibling edit.
        pin = _managed().setting_pin(cat, key)
        if pin and isinstance(pin[0], dict) and isinstance(value, dict):
            old = json.loads(stored_json) if stored_json is not None else {}
            return {**{k: v for k, v in value.items() if k not in pin[0]},
                    **{k: v for k, v in old.items() if k in pin[0]}}
    if is_literal(cat, key) or stored_json is None:
        return value
    try:
        old = _decrypt_if_secret(json.loads(stored_json))
    except (TypeError, ValueError):
        return value
    kept = _interp.preserve(value, old, setting=f"{cat}.{key}", refuse=_refuser(cat, key))
    if names_secret(old) and value and isinstance(value, str) and value == _interpolated(cat, key, old):
        kept = old                              # H272: the reference, never what it stands for
    if kept != value:
        logger.info("setting %s.%s: kept its environment reference; the value written is what it "
                    "expands to", _logsafe(cat), _logsafe(key))
    return kept


def _project_folder_problem(value: Any) -> str | None:
    """H218 — a default project folder that could not be used is refused when it is set. The
    stored one passes (a form sends every field back, and its disk may only be unplugged), and
    so does one that names a variable, which is read later."""
    from .project_context import folder_problem

    if not isinstance(value, str) or "${" in value or value == get_value("llm", "project_dir", ""):
        return None
    problem = folder_problem(value)
    return f"project_dir: {problem}" if problem else None


def validate_category(cat: str, data: dict[str, Any], *, references: bool = True) -> list[str]:
    """Validate a settings write; return a list of human-readable errors (empty = ok).

    Only keys known in DEFAULTS for *cat* are checked (unknown keys are ignored on
    write). Values must be JSON-serializable so they can be stored. A ``${…}`` reference
    to a variable the setting may not name is refused (H255 review); *references* False
    leaves that out, for a value that is already an expansion. Such a value is already
    saved or pinned (a managed file, a pin, a ladder step), so it also skips the display
    rule that only a new task or fallback model choice must pass.
    """
    errors: list[str] = []
    for key, value in data.items():
        spec = _SPEC.get((cat, key))
        if spec is None:
            if cat == "llm" and (problem := _routing.unsupported_setting_problem(str(key))):
                errors.append(problem)          # H583: never accepted and then not applied
            continue
        try:
            json.dumps(value)
        except (TypeError, ValueError):
            errors.append(f"{key}: value is not JSON-serializable")
            continue
        err = _validate_value(key, value, spec.get("kind", "text"), _offered(cat, key, spec.get("opts", []) or []))
        if err and (cat, key) == ("jobs", "wake"):
            err += ". A trigger that a plugin added is known to the running hub alone: choose it on the Settings page"
        if err is None and cat == "sessions":
            err = _session_setting_problem(key, value)
        if err is None and cat == "voice" and str(key).startswith("speech_server_"):
            from .voice.openai_speech import setting_problem

            err = setting_problem(key, value)
        if err is None and cat == "voice" and str(key).startswith("stt_server_"):
            from .voice.transcribe_server import setting_problem as server_problem

            err = server_problem(key, value)
        if err is None and cat == "voice":
            from .voice.client_config import setting_problem as steering_problem

            err = steering_problem(key, value)
        if err is None and (cat, key) == ("voice", "spoken_reply_max_chars"):
            from .channels.spoken_reply import limit_problem

            err = limit_problem(value)
        if err is None and (cat, key) == ("channels", "max_inbound_media_bytes"):
            from .channels.media_limits import configuration_problem

            err = configuration_problem(value)
        if err is None and (cat, key) == ("channels", "max_inbound_voice_seconds"):
            from .channels.media_limits import voice_configuration_problem

            err = voice_configuration_problem(value)
        if err is None and (cat, key) == ("channels", "directory"):
            from .channels.directory import configuration_problem

            err = configuration_problem(value)     # H062: name → chat, bounded
        if err is None and (cat, key) == ("autonomy", "agent_modes"):
            from .autonomy.mode import overrides_problem

            err = overrides_problem(value)     # H484: agent id → auto|ask|off, bounded
        if err is None and (cat, key) == ("autonomy", "room_modes"):
            from .autonomy.mode import room_modes_problem

            err = room_modes_problem(value)    # H484: room id → auto|ask|off, bounded
        if err is None and cat == "terminal":
            from .environments.target_config import problem as target_problem

            err = target_problem(key, value)
        if err is None and (cat, key) == ("commands", "quick_commands"):
            from .quick_commands import configuration_problem

            err = configuration_problem(value)
        if err is None and cat == "observability":
            from .observability.trace_export import setting_problem as trace_export_problem

            err = trace_export_problem(key, value)
        if err is None and (cat, key) == ("local_docs", "folders"):
            from .local_docs import folders_problem

            err = folders_problem(value)
        if err is None and (cat, key) == ("llm", "tool_result_thresholds"):
            err = _tool_result_sizes_problem(value)
        if err is None and (cat, key) == ("mcp", "authorization_servers"):
            odd = [address for address in value if not re.fullmatch(r"https://[^\s/?#]+(?:/[^\s?#]*)?", address)]
            err = f"authorization_servers: expected up to 8 https addresses, not {odd[:3]}" if odd or len(value) > 8 else None
        if err is None and (cat, key) == ("autonomy", "escalation_channels") and (
                len(value) > 20 or not all(re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", name) for name in value)):
            err = "escalation_channels: expected up to 20 names of channels, such as telegram"
        if err is None and cat == "autonomy" and key in ("brief_channels", "heartbeat_channels"):
            from .channels.outbound import places_problem

            err = places_problem(value, key)   # H115: channel ids and the owner's #names
        if err is None and (cat, key) == ("mcp", "oauth_secret") and value and len(value) < 32 and not _references_only(value):
            err = "oauth_secret: expected 32 characters or more, or empty for the key the hub made"
        if err is None and (cat, key) == ("desktop", "app_launchers"):
            from .desktop_launchers import configuration_problem as _launchers_problem

            err = _launchers_problem(value)
        if err is None and references and (cat, key) == ("llm", "project_dir"):
            err = _project_folder_problem(value)
        if err is None and (cat, key) == ("commands", "user_allowed_commands"):
            from .slash_access import configuration_problem as access_problem

            err = access_problem(value)
        if err is None and (cat, key) == ("skills", "template_vars"):
            err = _template_vars_problem(value)
        if err is None and (cat, key) == ("skills", "channel_disabled"):
            from .skills.switches import channel_map_problem
            err = channel_map_problem(value)
        if err is None and (cat, key) == ("skills", "agent_disabled"):
            from .skills.switches import agent_map_problem
            err = agent_map_problem(value)
        if err is None and (cat, key) == ("skills", "toolsets_disabled"):
            from .skills.switches import toolset_map_problem
            err = toolset_map_problem(value)
        if err is None and (cat, key) == ("security", "website_blocklist"):
            from .security.website_policy import configuration_problem
            err = configuration_problem(value)
        if err is None and (cat, key) == ("security", "unattended_policy"):
            from .kernel.unattended import policy_problem as unattended_problem
            err = unattended_problem(value)
        if err is None and (cat, key) == ("mcp", "servers"):
            err = _mcp_servers_problem(value)
        if err is None and (cat, key) == ("mcp", "exposed_agents"):
            err = _exposed_agents_problem(value)
        if err is None and (cat, key) == ("context", "memory_trim"):
            from .mem_trim import settings_problem as _memory_trim_problem
            err = _memory_trim_problem(value)
        if err is None and (cat, key) == ("llm", "vision_model_capabilities"):
            from .llm.vision_capability import vision_capability_declarations_problem
            err = vision_capability_declarations_problem(value)
        if err is None and (cat, key) == ("llm", "auxiliary_models"):
            from .llm.auxiliary_text import auxiliary_models_problem
            err = auxiliary_models_problem(value, stored=not references)
        if err is None and (cat, key) == ("llm", "auxiliary_routes"):
            from .llm.auxiliary_routes import routes_problem
            err = routes_problem(value)
        if err is None and (cat, key) == ("llm", "local_fallbacks"):
            from .llm.fallback_settings import fallback_problem
            err = fallback_problem(value, stored=not references)
        if err is None and (cat, key) == ("llm", "auxiliary_fallbacks"):
            from .llm.fallback_settings import auxiliary_fallbacks_problem
            err = auxiliary_fallbacks_problem(value, stored=not references)
        if err is None and (cat, key) in (("llm", "custom_toolsets"), ("llm", "channel_tools"), ("llm", "editor_tools")):
            from .tool_profiles import settings_problem as _toolset_problem
            err = _toolset_problem(key, value)          # H301: shape, bounds, include cycles
        # A write alone: an old value must not stop an administrator's pin of another part of it.
        if err is None and references and (cat, key) == ("llm", "operating_guidance"):
            from .operating_guidance import configuration_problem as _guidance_problem
            err = _guidance_problem(value)
        if err is None and (cat, key) == ("llm", "channel_overrides"):
            from .session_runtime import configuration_problem as _channel_choice_problem
            err = _channel_choice_problem(value)
        if err is None and (cat, key) == ("channels", "inbound_rules"):
            from .channels.inbound_policy import configuration_problem as _inbound_rules_problem
            err = _inbound_rules_problem(value)
        if err is None and (cat, key) == ("llm", "agent_overrides"):
            from .agent_overrides import configuration_problem as _agent_override_problem
            err = _agent_override_problem(value)
        if err is None and (cat, key) in _LIFECYCLE_INT_BOUNDS:
            low, high = _LIFECYCLE_INT_BOUNDS[(cat, key)]
            if type(value) is not int or not low <= value <= high:
                err = f"{key}: expected a whole number between {low} and {high}"
        if err is None and (cat, key) == ("llm", "min_context_tokens"):
            from .llm.local_fitness import MAX_FLOOR, TASK_FLOOR
            if type(value) is not int or not TASK_FLOOR <= value <= MAX_FLOOR:
                err = f"min_context_tokens: expected a whole number between {TASK_FLOOR} and {MAX_FLOOR}"
        if err is None and (cat, key) == ("llm", "cost_confirm_usd_per_mtok") and value < 0:
            err = "cost_confirm_usd_per_mtok: a price in USD per million tokens, 0 or more"
        if err is None and (cat, key) in (("voice", "tts_command"), ("voice", "stt_command")):
            err = _voice_command_shape_problem(key, value)
        if err is None and (cat, key) == ("voice", "wyoming_host"):
            from .voice.room_voice import host_problem
            err = host_problem(value)
        if err is None and (cat, key) == ("voice", "mic_surfaces"):
            odd = [v for v in value if v not in spec.get("opts", [])]
            if odd:
                err = f"mic_surfaces: {odd} are not surfaces that arm a microphone ({spec.get('opts', [])})"
        if err is None and references:
            err = (_reference_problem(cat, key, value)   # H255 review: which variables it may name
                   or _env_names_problem(cat, key, value))
        if err:
            errors.append(err)
    return errors


def _tool_result_sizes_problem(value: Any) -> str | None:
    if (not isinstance(value, dict) or len(value) > 200
            or any(re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", str(name)) is None or type(size) is not int or not 1 <= size <= 50_000_000
                   for name, size in value.items())):
        return "tool_result_thresholds: expected up to 200 tool names, each with a number of bytes from 1 to 50000000"
    return None


def _env_names_problem(cat: str, key: str, value: Any) -> str | None:
    """H270 — why the environment variables a setting being written names are refused. Only a
    write is judged here: a value stored earlier, or pinned by the administrator outside the
    hub, keeps its place, and its reader leaves the refused names out."""
    from .code_env import grantable

    if (cat, key) == ("llm", "execute_code_env_passthrough"):
        bad = sorted(name for name in value if not grantable(name))
        where = f"{key}: "
    elif (cat, key) == ("channels", "config"):
        from .channel_config import plain_names

        if not isinstance(value, dict):
            return f"{key}: expected the Channels panel's settings by name"
        unknown = sorted(name if re.fullmatch(r"[A-Z_][A-Z0-9_]{0,63}", name) else "an unreadable name"
                         for name in set(value) - set(plain_names()))
        return (f"{key}: {', '.join(unknown[:8])}: not a setting of the Channels panel; remove it"
                if unknown else None)
    elif (cat, key) == ("mcp", "servers"):
        from .mcp.catalog import refused_env_names

        bad, where = [], f"{key}: "
        for server in value:
            bad = refused_env_names(server)
            if bad:
                where = f"{key}: server {server['name'][:64]!r}: "
                break
    else:
        return None
    if not bad:
        return None
    return (f"{where}{', '.join(bad[:8])} may not be set from the hub: a name that decides what programs load, "
            "launch or trust, where their traffic goes, or that is the hub's own")


def _voice_command_shape_problem(key: str, value: Any) -> str | None:
    """H613 — the stored shape of an approved command provider (``{}`` = none). Defence in
    depth: its only writer is ``voice/command_settings.py``, and every spawn re-validates."""
    if value == {}:
        return None
    if not isinstance(value, dict) or not isinstance(value.get("argv"), list) \
            or not all(isinstance(v, str) for v in value["argv"]):
        return f"{key}: expected {{}} or {{\"argv\": [strings], \"exe\": {{...}}, \"fingerprint\": ...}}"
    def _id_int_ok(v: Any, *, allow_u64_str: bool = False) -> bool:
        if type(v) is int:
            return True
        return bool(
            allow_u64_str
            and isinstance(v, str)
            and v.isascii()
            and v.isdigit()
            and (1 << 63) <= int(v) < (1 << 64)
        )

    def identity_ok(ident: Any) -> bool:
        return (
            isinstance(ident, dict)
            and isinstance(ident.get("path"), str)
            and isinstance(ident.get("sha256"), str)
            and all(_id_int_ok(ident.get(k), allow_u64_str=True) for k in ("dev", "ino"))
            and all(_id_int_ok(ident.get(k)) for k in ("size", "mtime_ns"))
        )

    if not identity_ok(value.get("exe")):
        return f"{key}: the approved program's identity (exe) is missing or malformed"
    bound = value.get("bound")
    if not isinstance(bound, list) or not 1 <= len(bound) <= 2 or not all(identity_ok(b) for b in bound):
        return f"{key}: the approved files' identities (bound: the program, then an interpreter's script) are missing"
    if not isinstance(value.get("fingerprint"), str):
        return f"{key}: the approved argv fingerprint is missing"
    return None


def _mcp_servers_problem(value: Any) -> str | None:
    """``mcp.servers`` is a list of server objects, each with a non-empty string name:
    an entry the loader cannot read would stop it at start (review-H157 m2)."""
    if not isinstance(value, list):
        return "servers: expected a list of server objects"
    for n, server in enumerate(value):
        if not isinstance(server, dict) or not isinstance(server.get("name"), str) \
                or not server["name"].strip():
            return f"servers: entry {n + 1} needs an object with a non-empty name"
    return None


def _exposed_agents_problem(value: Any) -> str | None:
    """H651 — ``mcp.exposed_agents`` is null or a list of agent ids. A list that reads as
    something else would offer no agent, and the owner would not know why."""
    if value is None or (isinstance(value, list) and len(value) <= 64
                         and all(isinstance(item, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", item) for item in value)):
        return None
    return "exposed_agents: null, or a list of agent ids such as [\"jarvis\"]"


def _template_vars_problem(value: Any) -> str | None:
    """H340 review: ``skills.template_vars`` is refused on write unless every entry is one
    ``skill_view`` would render, so an owner never saves a variable that silently does
    nothing (a string, an env pointer, a too-long value)."""
    from .skills.template_vars import MAX_VALUE, MAX_VARS, clean_template_vars

    if not isinstance(value, dict) or clean_template_vars(value) != value:
        return (f"template_vars: a JSON map of names to plain text — a name is an identifier, a value "
                f"one line of at most {MAX_VALUE} characters with no '$', env: or secret:, at most "
                f"{MAX_VARS} entries, and no fixed name (NERVA_/HERMES_SKILL_DIR, _SESSION_ID)")
    return None


def _touches_selection(changes: dict[str, dict[str, Any]]) -> bool:
    return bool({'compatible_provider', 'compatible_model'} & set(changes.get('llm', {})))


def _selection_write_gate(changes: dict[str, dict[str, Any]]):
    from agents.core.llm.providers.selection_gates import exclusive

    return exclusive(DB_PATH) if _touches_selection(changes) else nullcontext()


def _check_pair_revision(conn: sqlite3.Connection, expected: int | None) -> None:
    if expected is None:
        return
    from agents.core.llm.provider_selection import SelectionConflict

    row = conn.execute('SELECT revision FROM signed_provider_selection WHERE singleton=1').fetchone()
    if row is None or row[0] != expected:
        raise SelectionConflict('compatible provider/model changed since guard')


def compatible_pair_state() -> tuple[int, str, str]:
    """One revisioned provider/model snapshot for H378's other-half guard."""
    from agents.core.llm.providers.selection_gates import shared_builtin

    _ensure_init()
    with shared_builtin(DB_PATH):
        conn = get_conn()
        try:
            with conn:
                revision = conn.execute(
                    'SELECT revision FROM signed_provider_selection WHERE singleton=1').fetchone()
                rows = conn.execute(
                    "SELECT key,value FROM settings WHERE category='llm' "
                    "AND key IN ('compatible_provider','compatible_model')").fetchall()
            if revision is None or type(revision[0]) is not int:
                raise SettingsUnreadable('compatible pair revision unavailable')
            values = {row['key']: json.loads(row['value']) for row in rows}
            return revision[0], values.get('compatible_provider', ''), values.get('compatible_model', '')
        finally:
            conn.close()


def put_category(cat: str, data: dict[str, Any], *,
                 expected_pair_revision: int | None = None) -> tuple[int, list[str]]:
    """Write *data* into *cat*: ``(how many rows were written, the keys left out)``.

    G1 — a key an administrator pinned is refused (``managed_scope.ManagedRefused``,
    nothing written) when the value would change a pinned leaf, and left out (named in
    the second list) when it keeps them; every key is refused while the managed
    configuration cannot be read or the managed-mode marker is present."""
    data, managed = _managed().split_setting_write(cat, data)
    with _selection_write_gate({cat: data}):
        updated, skipped = _put_category_fenced(cat, data, expected_pair_revision=expected_pair_revision)
    return updated, [*skipped, *managed]


def unknown_keys(cat: str, keys: Any) -> list[str]:
    """Those of *keys* that name no setting of *cat*: neither declared nor stored. A write leaves
    them out (:func:`put_category`), so the settings route refuses them first."""
    undeclared = [key for key in keys if (cat, key) not in _SPEC]
    if not undeclared:
        return []
    _ensure_init()
    conn = get_conn()
    try:
        stored = {row["key"] for row in conn.execute("SELECT key FROM settings WHERE category=?", (cat,))}
    finally:
        conn.close()
    return [key for key in undeclared if key not in stored]


def _put_category_fenced(cat: str, data: dict[str, Any], *,
                         expected_pair_revision: int | None = None) -> tuple[int, list[str]]:
    _ensure_init()
    _require_readable_store()
    conn = get_conn()
    try:
        _check_pair_revision(conn, expected_pair_revision)
    except BaseException:
        conn.close()
        raise
    updated = 0
    skipped = []
    kept: dict[str, Any] = {}
    for key, value in data.items():
        cur = conn.execute("SELECT value FROM settings WHERE category=? AND key=?", (cat, key))
        previous = cur.fetchone()
        if previous:
            # H255 — a value that is what the stored ${env:…} reference expands to is
            # written as the reference: the expanded secret never reaches the store.
            value = kept[key] = _keep_reference(cat, key, value, previous["value"])
            stored = _encrypt_if_secret(key, value)
            conn.execute("UPDATE settings SET value=? WHERE category=? AND key=?", (json.dumps(stored), cat, key))
            updated += 1
            continue
        # O26-P0.3 (F2): a key that is part of the shipped DEFAULTS spec but has
        # no row yet (e.g. a DB created before the key existed and not re-inited)
        # is UPSERTED with the spec's kind/label — never lost. Keys outside the
        # spec stay rejected (no arbitrary-row injection through the admin API).
        spec = next((r for r in DEFAULTS if r["category"] == cat and r["key"] == key), None)
        if spec is not None:
            value = _keep_reference(cat, key, value, None)
            stored = _encrypt_if_secret(key, value)
            conn.execute(
                "INSERT INTO settings (category, key, value, label, kind, opts) VALUES (?,?,?,?,?,?)",
                (cat, key, json.dumps(stored), spec["label"], spec["kind"],
                 json.dumps(spec.get("opts", []))),
            )
            updated += 1
        else:
            skipped.append(key)
    conn.commit()
    conn.close()
    _require_readable_store()
    if skipped:
        logger.warning("put_category(%s): ignored unknown keys: %s",
                       _logsafe(cat), _logsafe(skipped))
    written = {key: kept.get(key, value) for key, value in data.items() if key not in skipped}
    if written:
        _changed_as_used(cat, written)
    return updated, skipped

# ── init on first use (via _ensure_init) — NOT at import ─────────


# ── H157: export, import, per-category reset ──────────────────────

EXPORT_FORMAT = "nerva-settings/1"
MAX_IMPORT_KEYS = 1000
#: Declared settings an export never carries: they hold credentials by design (an MCP
#: server's headers and env), even when the value scan finds nothing it recognises.
EXPORT_EXCLUDED = frozenset({("mcp", "servers")})
#: Kinds whose value is a pick (a switch, a list choice, a number): never a credential.
_CHOICE_KINDS = frozenset({"toggle", "select", "number", "slider"})
_CREDENTIAL_NAME = re.compile(r"(token|secret|password|passwd|client_id|api_key|apikey)$")


#: The view rule for a secret (``nerva config`` and ``--explain`` agree): its kind, the
#: encrypted keys, a credential-like name unless the kind is a plain choice.
_VIEW_SECRET_KINDS = frozenset({"secret", "password"})
_VIEW_SECRET_HINTS = ("token", "secret", "password", "api_key", "apikey", "private")
_VIEW_PLAIN_KINDS = frozenset({"number", "toggle", "select", "slider"})


def secret_for_view(category: str, key: str, kind: str = "") -> bool:
    """Whether a view masks this setting whole."""
    low = str(key).lower()
    if kind in _VIEW_SECRET_KINDS or key in SECRET_KEYS:
        return True
    return kind not in _VIEW_PLAIN_KINDS and (
        any(hint in low for hint in _VIEW_SECRET_HINTS) or is_secret_setting(category, key))


def is_secret_setting(category: str, key: str) -> bool:
    """A setting whose value is a credential: encrypted at rest, or named like one."""
    return key in SECRET_KEYS or bool(_CREDENTIAL_NAME.search(key))


def _strings(value: Any):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield str(k)
            yield from _strings(v)
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from _strings(v)


def _url_password(value: Any) -> bool:
    """Whether any string in the value is a URL carrying a password (``http://u:pw@h``),
    which the secret scanner recognises only for database URLs (review-H157 M2)."""
    from urllib.parse import urlsplit

    for text in _strings(value):
        if "@" not in text or "://" not in text:
            continue
        try:
            if urlsplit(text.strip()).password:
                return True
        except ValueError:
            return True                          # unparseable, with an @: leave it out
    return False


def _looks_like_credential(value: Any) -> bool:
    """Whether the value holds a credential: a URL with a password, or anything the
    secret scanner masks (a token in a template variable, a key pasted into free text)."""
    if value in (None, "", [], {}) or isinstance(value, (bool, int, float)):
        return False
    if _url_password(value):
        return True
    try:
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        from .security.log_redaction import SecretRedactionFilter

        return SecretRedactionFilter().redact_text(text) != text
    except Exception:  # noqa: BLE001 (no scanner: leave it out rather than risk it)
        return True


#: What a view shows instead of a credential.
MASK = "••••••"
#: A key inside a json value whose value is a credential (``headers.Authorization``,
#: ``env.GITHUB_TOKEN``, ``api_key``) — and the containers whose every value is treated as
#: one (an MCP server's ``headers`` and ``env``).
_CREDENTIAL_LEAF_NAME = re.compile(
    r"(token|secret|password|passwd|api_?key|authorization|cookie|credential|private_?key|bearer)", re.I)
_CREDENTIAL_CONTAINERS = frozenset({"headers", "env", "environment"})


def masked_leaves(value: Any) -> Any:
    """H257 review M2 — *value* (a copy) with every credential-shaped leaf replaced by
    :data:`MASK`: a leaf under a credential-named key or inside ``headers``/``env``, and
    any string the export's credential scan (``_looks_like_credential``) recognises. For
    a view: ``config set``'s echo, ``config get``/``list`` and ``--explain``."""
    def walk(node: Any, hot: bool) -> Any:
        if isinstance(node, dict):
            return {k: walk(v, hot or str(k).lower() in _CREDENTIAL_CONTAINERS
                            or bool(_CREDENTIAL_LEAF_NAME.search(str(k))))
                    for k, v in node.items()}
        if isinstance(node, (list, tuple)):
            return [walk(v, hot) for v in node]
        if node is None or node == "" or isinstance(node, bool):
            return node
        if hot:
            return MASK
        if isinstance(node, str) and _looks_like_credential(node):
            return MASK
        return node

    return walk(value, False)


def _references_only(value: Any) -> bool:
    """A text that is nothing but ``${…}`` (H255) and ``{{secret:…}}`` (H272) references: it
    says where a credential is and holds none, so a view and an export carry it as written."""
    if not isinstance(value, str) or not (_interp.has_refs(value) or secret_refs.is_reference(value)):
        return False
    return not secret_refs.HANDLE.sub("", _interp.without_refs(value)).strip()


def view_value(category: str, key: str, kind: str, value: Any) -> Any:
    """H253 — *value* as the admin settings views show it: a credential setting (the view
    rule, :func:`secret_for_view`, that ``nerva config`` masks by) reads :data:`MASK` when
    it is set, never its value. An unset one reads as unset, and one holding only
    ``${…}`` references reads as written. Any other setting is unchanged."""
    if (not secret_for_view(category, key, kind) or value in (None, "", [], {})
            or _references_only(value)):
        return value
    return MASK


def view_rows(category: str, rows: list[dict]) -> list[dict]:
    """``get_category``'s rows as the admin settings views show them (copies): a credential
    setting's ``value`` and ``in_effect`` through :func:`view_value`. The readers that use a
    setting (``get_value``, ``get_category``, ``get_all``) still get the value itself."""
    shown = []
    for row in rows:
        row = dict(row)
        for field in ("value", "in_effect"):
            if field in row:
                row[field] = view_value(category, str(row.get("key", "")), str(row.get("kind") or ""), row[field])
        shown.append(row)
    return shown


def view_groups(groups: dict[str, list[dict]]) -> dict[str, list[dict]]:
    """``get_all()`` as the admin settings views show it (:func:`view_rows` per category)."""
    return {category: view_rows(category, rows) for category, rows in groups.items()}


def masked_echo(category: str, values: dict[str, Any]) -> list[str]:
    """H253 — the keys of a settings write that send a credential setting's :data:`MASK`
    back: the views show a set credential as the mask, so a save that returns it means
    "unchanged". Those keys are left out of the write; storing the mask would replace the
    credential with it."""
    return [key for key, value in values.items()
            if value == MASK and (category, key) in _SPEC
            and secret_for_view(category, key, str(_SPEC[(category, key)].get("kind") or ""))]


def import_masked_echo(doc: Any) -> list[str]:
    """H253 review — the ``category.key`` names of an import document that carry a
    credential setting's :data:`MASK` (:func:`masked_echo`, per category). A document built
    from what the views show carries the mask, so :func:`plan_import` leaves these out and
    the stored credential stays as it is, as it does for a single write."""
    settings = doc.get("settings") if isinstance(doc, dict) else None
    if not isinstance(settings, dict):
        return []
    return sorted(f"{cat}.{key}" for cat, values in settings.items() if isinstance(values, dict)
                  for key in masked_echo(cat, values))


def _stored_values(conn: sqlite3.Connection) -> dict[tuple[str, str], Any]:
    rows = conn.execute("SELECT category, key, value FROM settings").fetchall()
    return {(r["category"], r["key"]): _decrypt_if_secret(json.loads(r["value"])) for r in rows}


def export_settings() -> dict:
    """The declared settings as a document another box can import: ``settings`` by
    category, and ``excluded`` naming what was left out and why (a secret, a value that
    looks like a credential, a setting that holds credentials by design)."""
    _ensure_init()
    conn = get_conn()
    try:
        stored = _stored_values(conn)
    finally:
        conn.close()
    settings: dict[str, dict[str, Any]] = {}
    excluded: list[dict[str, str]] = []
    for spec in DEFAULTS:
        cat, key = spec["category"], spec["key"]
        value = stored.get((cat, key), spec["value"])
        reason = None
        if (cat, key) in EXPORT_EXCLUDED:
            reason = "holds credentials by design"
        elif (cat, key) in ROUTE_ONLY:
            reason = f"changed only in {ROUTE_ONLY[(cat, key)]}"
        elif is_secret_setting(cat, key):
            reason = None if _references_only(value) else "a secret"
        elif spec.get("kind") not in _CHOICE_KINDS and _looks_like_credential(value):
            reason = "the value looks like it holds a credential"
        if reason:
            excluded.append({"setting": f"{cat}.{key}", "reason": reason})
            continue
        settings.setdefault(cat, {})[key] = value
    return {"format": EXPORT_FORMAT, "exported_at": int(time.time()), "settings": settings,
            "excluded": excluded}


def plan_import(doc: Any) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """``(changes, errors)`` for an import document: every key declared and validated
    exactly as a single write would be, and only the keys whose value differs. Any error
    means nothing may be written. H253 review: a credential setting sent as :data:`MASK`
    is left out, never written (:func:`import_masked_echo` names them)."""
    errors: list[str] = []
    if not isinstance(doc, dict):
        return {}, ["the document: expected an object with a 'settings' object"]
    if "format" in doc and doc["format"] != EXPORT_FORMAT:
        errors.append(f"format: expected {EXPORT_FORMAT!r}")
    settings = doc.get("settings")
    if not isinstance(settings, dict):
        return {}, errors + ["settings: expected an object of categories"]
    total = sum(len(v) for v in settings.values() if isinstance(v, dict))
    if total > MAX_IMPORT_KEYS:
        return {}, errors + [f"too many settings ({total}; at most {MAX_IMPORT_KEYS})"]
    wanted: dict[str, dict[str, Any]] = {}
    for cat, values in settings.items():
        if not isinstance(values, dict):
            errors.append(f"{cat}: expected an object of settings")
            continue
        echoed = set(masked_echo(cat, values))   # the views' mask: the credential stays as stored
        for key, value in values.items():
            if (cat, key) not in _SPEC:
                errors.append(f"{cat}.{key}: unknown setting")
                continue
            if key in echoed:
                continue
            try:                                 # NaN, Infinity or a nesting too deep to store
                json.dumps(value, allow_nan=False)
            except (ValueError, TypeError, RecursionError):
                errors.append(f"{cat}.{key}: not a finite JSON value (NaN, Infinity or nested too deep)")
                continue
            wanted.setdefault(cat, {})[key] = value
        errors.extend(f"{cat}.{err}" for err in validate_category(cat, wanted.get(cat, {})))
    if errors:
        return {}, errors
    _ensure_init()
    conn = get_conn()
    try:
        stored = _stored_values(conn)
    finally:
        conn.close()
    changes: dict[str, dict[str, Any]] = {}
    for cat, values in wanted.items():
        for key, value in values.items():
            current = stored.get((cat, key), _SPEC[(cat, key)]["value"])
            if not _same_value(value, current):
                changes.setdefault(cat, {})[key] = value
    # An unchanged route-only row (an older export) passes; a change is refused (review-H329 F1).
    refused = [f"{cat}.{err}" for cat in sorted(changes) for err in route_only_problems(cat, sorted(changes[cat]))]
    if refused:
        return {}, refused
    return changes, []


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _same_value(a: Any, b: Any) -> bool:
    """Equal as a setting: 2000 and 2000.0 are the same number (a browser writes one for
    the other, review-H157 m4), but a bool is never a number."""
    if _is_number(a) and _is_number(b):
        return a == b
    return a == b and type(a) is type(b)


def describe_changes(changes: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """``[{setting, from, to}]`` for a preview; a secret's values are never shown."""
    _ensure_init()
    conn = get_conn()
    try:
        stored = _stored_values(conn)
    finally:
        conn.close()
    out = []
    for cat in sorted(changes):
        for key in sorted(changes[cat]):
            if is_secret_setting(cat, key):
                out.append({"setting": f"{cat}.{key}", "from": "(secret)", "to": "(secret)"})
                continue
            free = _SPEC[(cat, key)].get("kind") not in _CHOICE_KINDS

            def shown(value, free=free):
                # the export's rule: a value that holds a credential is never echoed
                return "(hidden)" if free and _looks_like_credential(value) else value

            out.append({"setting": f"{cat}.{key}",
                        "from": shown(stored.get((cat, key), _SPEC[(cat, key)]["value"])),
                        "to": shown(changes[cat][key])})
    return out


def apply_import(changes: dict[str, dict[str, Any]], *,
                 expected_pair_revision: int | None = None) -> int:
    # G1 — a bulk write leaves every pinned setting out (``strip_managed`` names them first)
    changes, _managed_left = _managed().strip_settings(changes)
    with _selection_write_gate(changes):
        return _apply_import_fenced(changes, expected_pair_revision=expected_pair_revision)


def _apply_import_fenced(changes: dict[str, dict[str, Any]], *,
                         expected_pair_revision: int | None = None) -> int:
    """Write *changes* (already planned) in one transaction: all of it or none of it.
    Returns how many settings were written."""
    _ensure_init()
    _require_readable_store()
    conn = get_conn()
    try:
        with conn:
            _check_pair_revision(conn, expected_pair_revision)
            # H255 — as a single write: a stored ${env:…} reference is kept wherever the
            # imported value is what it expands to.
            changes = {cat: {key: _keep_reference(cat, key, value, _stored_json(conn, cat, key))
                             for key, value in values.items()}
                       for cat, values in changes.items()}
            written = _write_values(conn, changes)
    finally:
        conn.close()
    _require_readable_store()
    for cat, values in changes.items():
        if values:
            _changed_as_used(cat, values)
    return written


def _stored_json(conn: sqlite3.Connection, cat: str, key: str) -> str | None:
    row = conn.execute("SELECT value FROM settings WHERE category=? AND key=?", (cat, key)).fetchone()
    return row["value"] if row is not None else None


def reset_kept(cat: str) -> list[str]:
    """The settings of *cat* a reset leaves alone: its secrets (stored credentials an
    export never carries could not be got back, review-H157 m5) and the rows only their
    own route writes (ROUTE_ONLY, the skill switches)."""
    return sorted(spec["key"] for spec in DEFAULTS
                  if spec["category"] == cat
                  and (is_secret_setting(cat, spec["key"]) or (cat, spec["key"]) in ROUTE_ONLY))


def posture_overridden(cat: str) -> list[str]:
    """The settings of *cat* the selected product posture forces while it is selected:
    a reset puts the stored value back, but this one stays in effect (review-H157 n5)."""
    try:
        from agents.core import product_posture

        name = product_posture.normalize(get_value("product", "posture", product_posture.OFF))
        applies = product_posture.POSTURES[name].get("applies", {})
    except Exception:  # noqa: BLE001
        return []
    return sorted(k.split(".", 1)[1] for k in applies if k.startswith(cat + "."))


def _reset_specs(cat: str | None, extra_kept: frozenset[str] = frozenset()) -> list[dict[str, Any]] | None:
    """The declared settings a reset of *cat* (every category when None) may move: all
    but the secrets, the rows only their own route writes (review-H329 F1) and the
    ``category.key`` names in *extra_kept* (H262: a retention setting whose default would
    delete deeper than approved). None for a category nothing declares."""
    if cat is not None and not any(spec["category"] == cat for spec in DEFAULTS):
        return None
    pinned = frozenset(managed_setting_names(cat))      # G1: a reset leaves a pin alone
    return [spec for spec in DEFAULTS
            if (cat is None or spec["category"] == cat)
            and not is_secret_setting(spec["category"], spec["key"])
            and (spec["category"], spec["key"]) not in ROUTE_ONLY
            and f"{spec['category']}.{spec['key']}" not in extra_kept
            and f"{spec['category']}.{spec['key']}" not in pinned]


def plan_reset(cat: str | None, extra_kept: frozenset[str] = frozenset()) -> dict[str, dict[str, Any]] | None:
    """H259 — what a reset of *cat* (every category when None) would write: each declared
    setting but a secret whose stored value is not its default, as ``{category: {key:
    default}}``. None for a category nothing declares."""
    specs = _reset_specs(cat, extra_kept)
    if specs is None:
        return None
    _ensure_init()
    _require_readable_store()
    conn = get_conn()
    try:
        stored = _stored_values(conn)
    finally:
        conn.close()
    plan: dict[str, dict[str, Any]] = {}
    for spec in specs:
        where = (spec["category"], spec["key"])
        if where not in stored or not _same_value(stored[where], spec["value"]):
            plan.setdefault(spec["category"], {})[spec["key"]] = spec["value"]
    return plan


#: How many resets are kept to undo; the oldest goes first.
RESETS_KEPT = 20


def _write_values(conn: sqlite3.Connection, changes: dict[str, dict[str, Any]]) -> int:
    written = 0
    for cat, values in changes.items():
        for key, value in values.items():
            spec = _SPEC[(cat, key)]
            stored = json.dumps(_encrypt_if_secret(key, value))
            cur = conn.execute("UPDATE settings SET value=? WHERE category=? AND key=?", (stored, cat, key))
            if cur.rowcount == 0:
                conn.execute("INSERT INTO settings (category, key, value, label, kind, opts) VALUES (?,?,?,?,?,?)",
                             (cat, key, stored, spec["label"], spec["kind"], json.dumps(spec.get("opts", []))))
            written += 1
    return written


def reset_settings(cat: str | None,
                   extra_kept: frozenset[str] = frozenset()) -> tuple[dict[str, dict[str, Any]], int | None] | None:
    from agents.core.llm.providers.selection_gates import exclusive

    with exclusive(DB_PATH) if cat in (None, 'llm') else nullcontext():
        return _reset_settings_fenced(cat, extra_kept)


def _reset_settings_fenced(cat: str | None,
                           extra_kept: frozenset[str] = frozenset()) -> tuple[dict[str, dict[str, Any]], int | None] | None:
    """H259 — reset *cat* (every category when None) to its declared values, secrets
    (and *extra_kept*) kept. The values it replaces are recorded in the same transaction,
    so :func:`undo_last_reset` can put them back. Returns ``(what moved, the record's id)``
    — ``({}, None)`` when nothing moved — or None for a category nothing declares."""
    plan = plan_reset(cat, extra_kept)
    if plan is None:
        return None
    plan = _managed().strip_settings(plan)[0]       # G1: refuses while the managed layer is unreadable
    if not plan:
        return {}, None
    _require_readable_store()
    conn = get_conn()
    try:
        with conn:
            stored = _stored_values(conn)
            before = {c: {k: stored.get((c, k), _SPEC[(c, k)]["value"]) for k in keys} for c, keys in plan.items()}
            _write_values(conn, plan)
            cur = conn.execute("INSERT INTO settings_resets (at, scope, before, after) VALUES (?,?,?,?)",
                               (time.time(), cat or "all", json.dumps(before), json.dumps(plan)))
            snap = cur.lastrowid
            conn.execute("DELETE FROM settings_resets WHERE id NOT IN "
                         "(SELECT id FROM settings_resets ORDER BY id DESC LIMIT ?)", (RESETS_KEPT,))
    finally:
        conn.close()
    _require_readable_store()
    for c, values in plan.items():
        _changed_as_used(c, values)
    return plan, snap


def reset_category(cat: str) -> list[str] | None:
    """Put every declared setting of *cat* but its secrets back to its declared value;
    the keys that moved (``[]`` when none did), or None for a category nothing declares."""
    done = reset_settings(cat)
    if done is None:
        return None
    return sorted(done[0].get(cat, {}))


def _names(changes: dict[str, dict[str, Any]]) -> list[str]:
    return [f"{c}.{k}" for c in sorted(changes) for k in sorted(changes[c])]


def list_resets() -> list[dict[str, Any]]:
    """The recorded resets, newest first: when, what scope, which settings (never their
    values), and whether it was undone."""
    _ensure_init()
    conn = get_conn()
    try:
        rows = conn.execute("SELECT id, at, scope, after, undone_at FROM settings_resets ORDER BY id DESC").fetchall()
    finally:
        conn.close()
    return [{"id": r["id"], "at": r["at"], "scope": r["scope"], "settings": _names(json.loads(r["after"])),
             "undone": r["undone_at"] is not None} for r in rows]


def undo_last_reset(gate: Callable[[dict[str, dict[str, Any]]], list[str]] | None = None) -> dict[str, Any] | None:
    from agents.core.llm.providers.selection_gates import exclusive

    with exclusive(DB_PATH):
        return _undo_last_reset_fenced(gate)


def _undo_last_reset_fenced(gate: Callable[[dict[str, dict[str, Any]]], list[str]] | None = None) -> dict[str, Any] | None:
    """H259 — put back what the latest reset not yet undone replaced. A setting changed
    since that reset is left as it is, and so is a value its declaration no longer
    accepts; both are named in ``skipped``. None when there is nothing to undo.

    H262 — *gate* sees what would be restored; a non-empty answer (the retention settings
    that would delete deeper than approved) restores nothing and returns ``{"refused":
    those names}``, the reset still undoable."""
    _ensure_init()
    _require_readable_store()
    managed = _managed()
    current = managed.check_writable()               # G1: fail closed, or managed mode
    pinned = {name: current.setting_sources.get(tuple(name.split(".", 1)), "")
              for name in managed.pinned_setting_names(current)}
    conn = get_conn()
    try:
        with conn:
            row = conn.execute("SELECT id, scope, before, after FROM settings_resets "
                               "WHERE undone_at IS NULL ORDER BY id DESC LIMIT 1").fetchone()
            if row is None:
                return None
            before, after = json.loads(row["before"]), json.loads(row["after"])
            stored = _stored_values(conn)
            restore: dict[str, dict[str, Any]] = {}
            skipped: list[dict[str, str]] = []
            for cat in sorted(before):
                for key in sorted(before[cat]):
                    name = f"{cat}.{key}"
                    if (cat, key) not in _SPEC:
                        skipped.append({"setting": name, "reason": "no longer declared"})
                    elif name in pinned:
                        skipped.append({"setting": name,
                                        "reason": f"{managed.ADMINISTRATOR} ({pinned[name]})"})
                    elif (cat, key) in ROUTE_ONLY:        # only its own route writes it (H613)
                        skipped.append({"setting": name, "reason": f"changed only in {ROUTE_ONLY[(cat, key)]}"})
                    elif not _same_value(stored.get((cat, key)), after.get(cat, {}).get(key)):
                        skipped.append({"setting": name, "reason": "changed since the reset"})
                    elif errors := validate_category(cat, {key: before[cat][key]}):
                        skipped.append({"setting": name, "reason": "no longer valid: " + "; ".join(errors)})
                    else:
                        restore.setdefault(cat, {})[key] = before[cat][key]
            refused = gate(restore) if gate is not None and restore else []
            if refused:
                return {"refused": refused}
            _write_values(conn, restore)
            conn.execute("UPDATE settings_resets SET undone_at=? WHERE id=?", (time.time(), row["id"]))
    finally:
        conn.close()
    _require_readable_store()
    for cat, values in restore.items():
        _changed_as_used(cat, values)
    return {"id": row["id"], "scope": row["scope"], "restored": _names(restore), "skipped": skipped}


def reset_kept_all() -> list[str]:
    """Every secret setting and route-only row, as ``category.key``: what a reset of every
    category leaves."""
    return sorted(f"{spec['category']}.{spec['key']}" for spec in DEFAULTS
                  if is_secret_setting(spec["category"], spec["key"])
                  or (spec["category"], spec["key"]) in ROUTE_ONLY)


def posture_overridden_all() -> list[str]:
    """Every setting the selected product posture forces while it is selected."""
    try:
        from agents.core import product_posture

        name = product_posture.normalize(get_value("product", "posture", product_posture.OFF))
        return sorted(product_posture.POSTURES[name].get("applies", {}))
    except Exception:  # noqa: BLE001
        return []
