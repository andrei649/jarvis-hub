"""H632 — where every setting and secret lives, and which file the agent reads when.

Two views, both read-only:

* :func:`the_map` — the page a person reads (``nerva config map``, ``docs/CONFIGURATION.md``,
  Settings → Configuration in the HUD): the sources of a setting and of an environment variable in
  the order they win, what a change of each needs to reach a running hub, where each kind of
  value is kept and what sets it, and every instruction, persona and memory file with who
  writes it and when the agent reads it. :func:`markdown` renders it; the document in the
  repository is that text, checked by a test.
* :func:`effective` — one profile's own view: each setting that differs from its shipped
  default and each declared variable something sets, with the source that supplies it and
  the ones it outranks; and which persona file each agent gets.

A location is a name, never a path of this machine: ``<data root>`` holds what the hub writes
(``memory/`` in the data home by default), ``<data home>`` is the owner's folder,
``<install>`` the application. ``nerva config path`` and ``nerva config env-path`` say where
they are here. A secret is set or not set; no view reads its value.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from . import owner_config as oc

# ── the tables ───────────────────────────────────────────────────────────────────

MANAGED_SETTINGS = "your administrator's config.yaml"
MANAGED_ENV = "your administrator's .env"
STORE = "the settings store"
KEY_STORE = oc.STORED_IN[oc.KEY]
_EVERY_30S = "a running hub picks most of them up within 30 s; the ones only a start reads say so when they are set"
_START = "restart the hub"
_CHANNEL = "`nerva channels activate telegram`, connect now in Channels, or a restart of the hub"

#: The sources of a setting, strongest first.
SETTING_SOURCES: tuple[dict, ...] = (
    {"id": "managed", "label": MANAGED_SETTINGS, "where": "<managed folder>/config.yaml",
     "what": "settings pinned for this computer; every other write of them is refused, naming the file",
     "changed_by": "the administrator, in that file", "reload": "a running hub picks it up within 30 s"},
    {"id": "posture", "label": "the selected product posture", "where": "the setting product.posture",
     "what": "the settings the selected posture forces in the running hub while it is selected",
     "changed_by": "the posture choice in Settings", "reload": "a running hub picks it up within 30 s"},
    {"id": "store", "label": STORE, "where": "<data root>/settings.db",
     "what": "every value you saved. ${env:NAME} inside one is replaced by that variable each time it is read; "
             "a setting that is a secret is encrypted there",
     "changed_by": "the Settings screen, `nerva config set|unset|edit`", "reload": _EVERY_30S},
    {"id": "default", "label": "the declared default", "where": "<install>/agents/core/settings_db.py",
     "what": "the value the build ships", "changed_by": "an update of the application",
     "reload": _START},
)

#: The sources of an environment variable, strongest first. A line higher up wins whole.
VARIABLE_SOURCES: tuple[dict, ...] = (
    {"id": "managed", "label": MANAGED_ENV, "where": "<managed folder>/.env",
     "what": "variables pinned for this computer (a pinned setting that has a variable pins that too)",
     "changed_by": "the administrator, in that file", "reload": _START},
    {"id": "external", "label": "a source outside Nerva", "where": "1Password, a vault or a password manager; the "
     "reference to it is in <data root>/security/secrets.enc",
     "what": "a provider key or a bot token you mapped there. It is the only place such a name is read from: with no "
             "value there, the key is unset", "changed_by": "`nerva secrets vault set NAME …` "
     "(or onepassword, command)", "reload": "a running hub notices within a few seconds"},
    {"id": "process", "label": "the process environment", "where": "the shell, service or container that starts the hub",
     "what": "what the hub was started with. Only it can name the data root, the profile and the managed folder",
     "changed_by": "you, where the hub is started", "reload": _START},
    {"id": "repo_env", "label": "the repo .env", "where": "<install>/.env",
     "what": "one NAME=value a line, plain text. A profile does not read it",
     "changed_by": "`nerva config set NAME` when the name is already there or there is no data home, or your editor",
     "reload": "`nerva config reload` for the names `nerva config set` takes; restart the hub for the rest"},
    {"id": "home_env", "label": "the data-home .env", "where": "<data home>/.env",
     "what": "the same, in your own folder; for a profile, <data root>/.env is the only file read",
     "changed_by": "`nerva config set NAME`, Settings → Configuration, or your editor",
     "reload": "`nerva config reload` for the names `nerva config set` takes; restart the hub for the rest"},
    {"id": "stores", "label": KEY_STORE, "where": "<data root>/security/secrets.enc",
     "what": "provider keys, account credentials and bot tokens, encrypted. A channel's allow-list is in the "
             "settings store beside them",
     "changed_by": "`nerva config set NAME`, the Integrations and Channels panels, Settings → Configuration",
     "reload": "at once from the HUD; `nerva config reload` after the terminal; a channel or an account's token at "
               "the next start"},
    {"id": "project", "label": "a Bitwarden Secrets Manager project", "where": "the project; its id is in "
     "<data root>/security/secrets.enc",
     "what": "provider keys and bot tokens nothing above sets, and only after `nerva secrets bitwarden setup "
             "--hub-keys`", "changed_by": "you, in that project",
     "reload": "a running hub asks again within 5 minutes unless set otherwise"},
    {"id": "default", "label": "the default in the code", "where": "<install>/.env.example lists them",
     "what": "what the hub does with no value", "changed_by": "an update of the application", "reload": _START},
)

#: Which row of :data:`KINDS` a name ``nerva config set`` takes belongs to.
LANE_KIND = {oc.SETTING: "setting", oc.KEY: "provider_key", oc.APP: "app", oc.ACCOUNT: "account",
             oc.CHANNEL_KEY: "channel_token",
             oc.CHANNEL: "channel", oc.CHOICE: "choice", oc.ENV_FILE: "variable"}

#: Whether a value of that kind is a secret: the views say only that it is set.
_HIDDEN, _SHOWN = True, False
#: Every kind of value, one row each: where it is kept, what sets it, when a change counts.
KINDS: tuple[dict, ...] = (
    {"id": "setting", "what": "A setting (category.key)", "secret": _SHOWN, "where": "<data root>/settings.db",
     "set_with": "Settings, or `nerva config set category.key value`", "example": "llm.tool_loop_max_iterations",
     "reload": _EVERY_30S},
    {"id": "provider_key", "what": "A model, search or media provider's key", "secret": _HIDDEN,
     "where": "<data root>/security/secrets.enc", "example": "EXA_API_KEY",
     "set_with": "Integrations, or `nerva config set EXA_API_KEY` (asked without echo)",
     "reload": "at once from the HUD; `nerva config reload` after the terminal"},
    {"id": "key_pool", "what": "More keys for one model provider (its key pool)", "secret": _HIDDEN,
     "where": "<data root>/security/secrets.enc; or listed in one .env line (DEEPSEEK_API_KEYS)",
     "set_with": "`nerva auth add <provider>` or the HUD; the .env line in your editor",
     "reload": "at once; a changed .env line at the next start"},
    {"id": "guest_key", "what": "One guest's own key for a model provider, a cloud voice or web search", "secret": _HIDDEN,
     "where": "<data root>/security/secrets.enc", "set_with": "Trust → guests' own keys; only that guest's messages use it",
     "reload": "at once"},
    {"id": "app", "what": "Your own app at Google, Spotify or Nous (client id and secret)", "secret": _HIDDEN,
     "where": "<data root>/security/secrets.enc", "example": "GOOGLE_CLIENT_SECRET",
     "set_with": "Integrations, or `nerva config set GOOGLE_CLIENT_SECRET`",
     "reload": "at once from the HUD; `nerva config reload` after the terminal"},
    {"id": "account", "what": "An account's access token given by hand (Google, Spotify)", "secret": _HIDDEN,
     "where": "<data root>/security/secrets.enc", "example": "SPOTIFY_REFRESH_TOKEN",
     "set_with": "`nerva config set SPOTIFY_REFRESH_TOKEN`, or Settings → Configuration", "reload": _START},
    {"id": "outside", "what": "A key kept outside Nerva (1Password, a vault, a password manager)", "secret": _HIDDEN,
     "where": "there; its reference and the token that opens the source are in <data root>/security/secrets.enc",
     "set_with": "`nerva secrets` (docs/SECRET_SOURCES.md)", "reload": "within a few seconds"},
    {"id": "sign_in", "what": "The tokens a sign-in returns (Google, Spotify)", "secret": _HIDDEN,
     "where": "<data root>/tokens (encrypted)", "set_with": "Connect in Settings; the hub renews them",
     "reload": "at once"},
    {"id": "channel_token", "what": "A channel's bot token, or its proxy (TELEGRAM_PROXY)", "secret": _HIDDEN,
     "where": "<data root>/security/secrets.enc", "example": "TELEGRAM_BOT_TOKEN",
     "set_with": "`nerva channels setup telegram`, Channels, or `nerva config set TELEGRAM_BOT_TOKEN`",
     "reload": _CHANNEL},
    {"id": "channel", "what": "Who a channel answers", "secret": _SHOWN,
     "where": "<data root>/settings.db (channels.config)", "example": "TELEGRAM_ALLOWED_USER_IDS",
     "set_with": "Channels, or `nerva config set TELEGRAM_ALLOWED_USER_IDS`", "reload": _CHANNEL},
    {"id": "choice", "what": "Which search or video service is used", "secret": _SHOWN,
     "where": "<data root>/security/secrets.enc", "example": oc.shown_name("JARVIS_WEB_BACKEND"),
     "set_with": "Integrations, or `nerva config set NERVA_WEB_BACKEND exa`",
     "reload": "at once from the HUD; `nerva config reload` after the terminal"},
    {"id": "variable", "what": "A plain variable (port, log level, timeouts)", "secret": _SHOWN,
     "where": "<data home>/.env, or <install>/.env without a data home", "example": oc.shown_name("JARVIS_PORT"),
     "set_with": "`nerva config set NERVA_PORT 9000`, or Settings → Configuration",
     "reload": "the answer says it: at once, or at the next start"},
    {"id": "policy", "what": "The hub's security switches, limits and folders", "secret": _SHOWN,
     "where": "<data home>/.env or the process environment",
     "set_with": "your editor, on purpose: `nerva config set` and the HUD refuse them", "reload": _START},
    {"id": "hub_token", "what": "The hub's own sign-in tokens", "secret": _HIDDEN,
     "where": "<data root>/security/tokens.db (hashes only)",
     "set_with": "`python scripts/token_recover.py rotate admin` (or `issue user`)", "reload": "at once"},
    {"id": "skill", "what": "A value one skill asks for", "secret": _HIDDEN,
     "where": "<data root>/security/secrets.enc", "set_with": "the Skills screen; only that skill's own commands and scripts get it",
     "reload": "at once"},
    {"id": "mcp", "what": "An MCP server's credentials", "secret": _HIDDEN,
     "where": "<data root>/security/secrets.enc", "set_with": "MCP in Settings, or `nerva mcp`",
     "reload": "when that server is connected again"},
    {"id": "broker", "what": "A secret an approved action, a key in .env or a credential setting may name ({{secret:NAME}})", "secret": _HIDDEN,
     "where": "<data root>/security/secrets.enc",
     "set_with": "the secret broker; the model sees the handle, never the value", "reload": "at once, also where a key in .env or a setting names it"},
    {"id": "master_key", "what": "The key that opens the encrypted store", "secret": _HIDDEN,
     "where": "NERVA_SECRET_KEY in the environment, else a file beside <data root>/security/secrets.enc",
     "set_with": "made on first use; back it up with the store", "reload": _START},
)

#: Every instruction, persona and memory file: who writes it, when the agent reads it. Where
#: several places are named, the first one that exists is used.
FILES: tuple[dict, ...] = (
    {"id": "identity", "group": "instructions", "name": "Behaviour contract (IDENTITY.md)",
     "where": "<data home>/souls/IDENTITY.local.md, else <install>/agents/_identity/IDENTITY.local.md, else "
              "<install>/agents/_identity/IDENTITY.md",
     "holds": "how every agent answers: length, honesty, what not to do",
     "written_by": "you (the .local.md); the build ships the other",
     "read_when": "at start, at the top of every agent's system prompt; again when a long conversation is compacted"},
    {"id": "soul", "group": "instructions", "name": "Persona (SOUL.md)",
     "where": "<data home>/souls/<agent>/SOUL.local.md, else <install>/agents/<agent>/SOUL.local.md, else "
              "<install>/agents/<agent>/SOUL.md",
     "holds": "who one agent is, its rules and its skills",
     "written_by": "you, in the persona editor of the HUD (it keeps every version) or in the file",
     "read_when": "at start, under the contract; at once after a save in the editor; a hand edit when a long "
                  "conversation is compacted, or at the next start"},
    {"id": "heartbeat", "group": "instructions", "name": "Routine (HEARTBEAT.md)",
     "where": "<data home>/souls/<agent>/HEARTBEAT.local.md, else <install>/agents/<agent>/HEARTBEAT.local.md, "
              "else <install>/agents/<agent>/HEARTBEAT.md",
     "holds": "when an agent wakes by itself, and its checklist", "written_by": "you, in the file",
     "read_when": "at start; the checklist is given to the agent on each scheduled run"},
    {"id": "personality", "group": "instructions", "name": "Style presets",
     "where": "<data root>/personalities/<name>.md; the choices in <data root>/personality_overlays.json",
     "holds": "a short style (concise, teacher) laid over the persona for one conversation, a channel or all",
     "written_by": "you write a preset; /personality writes the choice", "read_when": "every turn, when one is chosen"},
    {"id": "project", "group": "instructions", "name": "A project's own files (AGENTS.md, CLAUDE.md, .cursorrules, "
                                                       ".cursor/rules/*.mdc)",
     "where": "the project folder, up to its git root, and the folders the agent's file tools touch",
     "holds": "how that project is built", "written_by": "whoever writes the project, so it is untrusted text",
     "read_when": "every turn that works in the project, fenced and marked as not your instructions; never for a "
                  "guest, and never with llm.project_context_files off"},
    {"id": "skill", "group": "instructions", "name": "Skills (SKILL.md)",
     "where": "<data home>/skills/<name>/SKILL.md, then <install>/skills/<name>/SKILL.md",
     "holds": "how to do one kind of task", "written_by": "you, an install you approved, or a draft you approved",
     "read_when": "names and descriptions are found at start and on a reload; the text when a skill is used"},
    {"id": "registry", "group": "instructions", "name": "Agent registry (agents.yaml)",
     "where": "<install>/agents/_system/agents.yaml under <data root>/agent_roster.json",
     "holds": "which agents exist, their model, tier and plugins; your own agents, renames and retirements",
     "written_by": "the build ships the first; the Agents screen writes the second",
     "read_when": "at start; a change made on the Agents screen at once"},
    {"id": "hooks", "group": "instructions", "name": "Hooks (hooks.json)", "where": "<data root>/hooks/hooks.json",
     "holds": "your commands and prompts that run on an event",
     "written_by": "the Hooks screen, each activated by a card you accept", "read_when": "on every event it names"},
    {"id": "agent_notes", "group": "memory", "name": "The agent's notes", "where": "<data root>/cognition/core_memory.json",
     "holds": "short facts the agent keeps about its work with you",
     "written_by": "the agent's memory tool, the review after a turn and the nightly reflection; you in Memory",
     "read_when": "once at the first turn of a conversation, and once a day in a long one; not in safe mode, nor "
                  "with memory.core_enabled off"},
    {"id": "user_profile", "group": "memory", "name": "Your profile", "where": "<data root>/cognition/user_core.json",
     "holds": "short facts about you", "written_by": "the same writers as the agent's notes",
     "read_when": "with the agent's notes"},
    {"id": "tiers", "group": "memory", "name": "Longer-term facts",
     "where": "<data root>/cognition/living_tiers.json, <data root>/entities.json, <data root>/bitemporal_kg.json, "
              "<data root>/vector_memory/vectors.db",
     "holds": "facts, people, places and how they relate; the search index over them",
     "written_by": "the hub, from your conversations", "read_when": "searched on a turn; only what matches is used"},
    {"id": "conversations", "group": "memory", "name": "Conversations",
     "where": "<data root>/<conversation>.json, searched through <data root>/session_index.db",
     "holds": "every message of a conversation", "written_by": "the hub, after each turn",
     "read_when": "the open conversation every turn; an older one when you or the agent search history"},
)

RULES = (
    "Two spellings, one variable: NERVA_X and JARVIS_X are the same name. Set under both with different values, "
    "a security switch or a credential stops the start, by name.",
    "A name on the higher line wins whole. Taking it out there brings the next one back.",
    "`nerva config set NAME` puts a secret in the encrypted store and a plain value in its file by itself, and "
    "refuses a name this build does not declare.",
    "Each profile has its own data root: its own settings, keys, .env, personas, skills and memory. Nothing is "
    "inherited from the default profile but the application, the process environment and what your administrator "
    "pins.",
    "In safe mode the .local.md files, style presets, owner skills, hooks and memory are left out.",
)


def the_map() -> dict[str, Any]:
    """The page as data. Holds no value and no path of this machine."""
    return {"setting_sources": [dict(row) for row in SETTING_SOURCES],
            "variable_sources": [dict(row) for row in VARIABLE_SOURCES],
            "kinds": [dict(row) for row in KINDS], "files": [dict(row) for row in FILES], "rules": list(RULES)}


_PLACE = re.compile(r"(?:<[a-z ]+>|\.local\.md\b|\{\{)(?:[\w./*{}:-]|<[a-z ]+>)*")


def _table(heads: tuple[str, ...], rows) -> list[str]:
    """A Markdown table; a location is set as code, so its angle brackets are text."""
    def cell(text: Any) -> str:
        spans = str(text).replace("|", "\\|").split("`")
        spans[::2] = [_PLACE.sub(lambda match: f"`{match.group()}`", span) for span in spans[::2]]
        return "`".join(spans)

    return ["| " + " | ".join(heads) + " |", "|" + "---|" * len(heads),
            *("| " + " | ".join(cell(value) for value in row) + " |" for row in rows)]


def markdown() -> str:
    """The page as Markdown (``docs/CONFIGURATION.md`` is this text)."""
    lines = [
        "# Where every setting and secret lives",
        "",
        "This page is printed by `nerva config map`; `nerva config effective` shows what is in force in one profile, "
        "and `nerva config get NAME --explain` one value with every source that has a say. `<data root>`, "
        "`<data home>` and `<install>` are folders: `nerva config path` and `nerva config env-path` name them on "
        "this computer. The managed folder exists only when an administrator made one.",
        "",
        "## Which file the agent reads when",
        "",
        "Where several places are named, the first one that exists is used.",
        "",
        *_table(("File", "Where", "What it holds", "Who writes it", "When the agent reads it"),
                [(r["name"], r["where"], r["holds"], r["written_by"], r["read_when"]) for r in FILES]),
        "",
        "## Where each kind of value lives",
        "",
        *_table(("Value", "Secret", "Where", "How to set it", "When a change counts"),
                [(r["what"], "yes" if r["secret"] else "no", r["where"], r["set_with"], r["reload"]) for r in KINDS]),
        "",
        "## Which source wins: a setting",
        "",
        "Strongest first. Four settings also have a variable (`llm.lm_studio_url`, `llm.ollama_url`, "
        "`autonomy.owner_chat_id`, `autonomy.task_max_seconds`): the variable wins while it is set.",
        "",
        *_table(("Source", "Where", "What", "Changed by", "When a change counts"),
                [(r["label"], r["where"], r["what"], r["changed_by"], r["reload"]) for r in SETTING_SOURCES]),
        "",
        "## Which source wins: a variable",
        "",
        "Strongest first.",
        "",
        *_table(("Source", "Where", "What", "Changed by", "When a change counts"),
                [(r["label"], r["where"], r["what"], r["changed_by"], r["reload"]) for r in VARIABLE_SOURCES]),
        "",
        "## Rules",
        "",
        *(f"- {rule}" for rule in RULES),
        "",
    ]
    return "\n".join(lines)


# ── one profile, as it is ────────────────────────────────────────────────────────

_SUPPLIED = {"managed": MANAGED_SETTINGS, "store": STORE, "default": "the declared default",
             "posture": "the selected product posture", "environment reference": f"{STORE}, through a variable"}


def _layer_label(layer: str, environ: Mapping[str, str]) -> str:
    from . import env_provenance as ep

    if layer == ep.PROCESS:
        return "the process environment"
    if layer == ep.USER_ENV and ep.profile_env_file(environ) is not None:
        return "the profile's .env"
    return f"the {ep.LABELS.get(layer, layer)}"


def _variables(environ: Mapping[str, str]) -> tuple[list[dict], list[str]]:
    """The declared variables something sets, and the names in the ``.env`` files this build
    does not declare."""
    from . import config_resolve, env_alias, env_registry, integration_keys, managed_scope
    from . import env_provenance as ep

    table, _names = config_resolve.env_surface(environ)
    pins, external = managed_scope.env_pins(environ, strict=False), oc.external_sources()
    editable = {row["name"]: row for row in oc.listing(environ)}
    backed = {env: f"{c}.{k}" for (c, k), env in managed_scope.ENV_BACKED.items()}
    rows = []
    for shown in sorted({*env_registry.entries(), *editable}):
        name = env_alias.canonical(shown)
        offered = editable.get(oc.shown_name(name))
        hit = table.get(name)
        outside = name in external and (external[name] != "bitwarden" or hit is None)
        if name in pins:
            source = MANAGED_ENV
        elif outside:
            source = oc.external_label(external[name])
        elif hit is not None:
            source = _layer_label(hit["layer"], environ)
        elif offered is not None and offered["set"]:
            source = offered["source"]
        else:
            continue
        also = [_layer_label(layer, environ) for layer in ([hit["layer"]] if hit and (name in pins or outside) else [])]
        also += [_layer_label(layer, environ) for layer in (hit or {}).get("shadowed") or []]
        if offered is not None and offered["secret"] and source != KEY_STORE and integration_keys.stored_copy(name):
            also.append(KEY_STORE)
        row = {"name": oc.shown_name(name), "supplied_by": source, "also_set_in": also,
               "applies": offered["applies"] if offered else oc.APPLIES_TEXT[oc.RESTART]}
        entry = env_registry.entries().get(shown, {})
        if offered is None and not env_registry.waits_for_the_hub(entry):
            row["applies"] = f"takes effect {entry['applies']['takes_effect']}"
        if offered is not None and not offered["secret"]:
            row["value"] = offered.get("value")
        if name in backed and name not in pins:
            row["wins_over"] = backed[name]
        note = ep.note_for(name, hit["layer"]) if hit is not None and name not in pins else ""
        if note:
            row["note"] = note
        rows.append(row)
    written: set[str] = set()
    for _layer, _label, path in ep.hub_env_files(environ):
        if ep.is_file_or_fifo(path) and not ep.is_fifo(path):
            written |= set(ep.env_file_keys(path))
    unread = sorted(oc._plain(name) for name in written
                    if not env_registry.is_known(name) and oc.shown_name(name) not in editable)
    return rows, unread


def _settings(environ: Mapping[str, str]) -> list[dict]:
    """Every setting whose value in effect is not its shipped default, or that something
    above the store decides."""
    from . import config_resolve, settings_db

    rows = []
    for category, entries in settings_db.get_all().items():
        for entry in entries:
            if (entry.get("source") == "default" and "managed" not in entry and not entry.get("overlay")
                    and not entry.get("env_refs")):
                continue
            view = config_resolve.explain_setting(category, entry["key"])
            if view is None:
                continue
            row = {"name": view["name"], "value": view["value"],
                   "supplied_by": _SUPPLIED.get(view["supplied_by"], view["supplied_by"]),
                   "applies": oc.APPLIES_TEXT[oc.setting_applies(category, entry["key"], str(entry.get("kind", "")))]}
            winner = oc.outranked_by(category, entry["key"], environ)
            if winner:
                row["outranked_by"] = winner
            rows.append(row)
    return rows


def _named_path(path: Path) -> str:
    """*path* under the folder it belongs to, by that folder's name; a path elsewhere is
    only its last part."""
    from .paths import app_root, user_souls_dir

    home = user_souls_dir()
    # a profile's own personas are in its data root, the default profile's in the data home
    places = [(home, "<data root>/souls/" if _profile() else "<data home>/souls/")] if home is not None else []
    for base, label in (*places, (app_root(), "")):
        try:
            return label + Path(path).relative_to(base).as_posix()
        except ValueError:
            continue
    return Path(path).name


def _profile() -> str | None:
    from .paths import profile_name

    return profile_name()


def _files() -> list[dict]:
    """Which contract and which persona file is in force for each agent of the registry."""
    from .agent import identity_path, soul_path_for
    from .config import JarvisConfig

    rows = [{"name": "the behaviour contract", "in_use": _named_path(identity_path())}]
    for agent_id in JarvisConfig().agents:
        path = soul_path_for(agent_id)
        rows.append({"name": f"persona of {agent_id}", "in_use": _named_path(path) if path.exists() else None})
    return rows


def effective(environ: Mapping[str, str]) -> dict[str, Any]:
    """What is in force in the profile this process works on. *environ* is what its hub is
    started with. Raises ``RuntimeError`` for a refused profile name."""
    from . import env_provenance as ep
    from . import managed_scope
    from .paths import profile_name

    variables, unread = _variables(environ)
    managed = managed_scope.describe(environ)
    return {"profile": profile_name(environ) or "default", "settings": _settings(environ), "variables": variables,
            "unread": unread, "unread_files": list(ep.unread_env_files(environ).values()), "files": _files(), "managed": {"active": managed["active"], "writes": managed["writes"]},
            "pending_restart": oc.pending_restart()}


__all__ = ["FILES", "KINDS", "LANE_KIND", "RULES", "SETTING_SOURCES", "VARIABLE_SOURCES", "effective", "markdown",
           "the_map"]
