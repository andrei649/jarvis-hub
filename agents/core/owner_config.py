"""H268 — the owner's one edit path for a configuration value.

A value the owner may change lives in one of five places, and each used to have its own way
in: the settings store (``nerva config set``, the Settings screen), the encrypted store
(provider keys, the Integrations panel), the Channels panel, the panel's two choices, and
the ``.env`` file (a text editor, with nothing checking the line). This module takes any of
those names — :func:`resolve` says which place a name belongs to — and puts the value there
through that place's own checks. ``nerva config set|unset NAME`` and
``PUT /api/admin/config/value`` both call it, so a name, a refusal and a restart notice mean
the same in the terminal and in the HUD.

* **Declared names only.** A name this build does not declare is refused with the closest
  one it does (:class:`Refused` ``undeclared``). A name that is declared but not editable
  here — the hub's own tokens, its security switches, what locates its files, what it reads
  before any file — is refused with the reason and where it is set instead
  (``not_editable``). The plain variables of the ``.env`` file are a closed list,
  :data:`ENV_KEYS`, each with the kind of value it takes.
* **Secrets go to the encrypted store by themselves.** A provider key, a connected account's
  credential or a bot token is never written to a file, whatever screen it was typed in.
* **The ``.env`` writer.** :func:`edit_text` replaces the one line and keeps every other byte
  of the file; the result is parsed again, as the hub's load parses it, and written only when
  every other name comes out as before. The write is all-or-nothing, under the lock the
  settings writers share across processes. A link, a named pipe, a file that is not text and
  a value with a line break, a control character or a ``${`` reference are refused.
* **Precedence stays as it is.** What the process environment, an administrator's pin or an
  external secret source (``nerva secrets``, H254) sets is refused here, because the write
  would not take effect.
* **Restart.** Every answer says whether the running hub needs a restart
  (:func:`setting_applies`, :attr:`EnvKey.applies`); :func:`pending_restart` lists what was
  changed in this process and still waits for one. :func:`reload` brings the running hub to
  what a file or the store holds now, for the names on this path only: a security switch
  edited in ``.env`` never moves in a running hub, it is named as waiting for the restart
  that judges it.

This is the owner's own act (an admin route from this origin, or the owner's shell), written
to the audit log by name. No agent tool reaches it, so there is no proposal to approve.
"""

from __future__ import annotations

import difflib
import io
import json
import logging
import os
import re
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .restart_waits import UNKNOWN, Waits

logger = logging.getLogger("jarvis.owner_config")

NOW, SOON, ACTION, TASK, RESTART = "now", "soon", "next_action", "next_task", "restart"
TOOLS = "next_message"
#: What each answer means, for the hub that is running.
APPLIES_TEXT = {
    NOW: "in effect now",
    SOON: "a running hub picks it up within 30 s",
    ACTION: "a running hub holds its next action to it",
    TOOLS: ("a chat has the new tools from its next message on; a tool taken away is refused from its next call on, "
            "in a running turn or script and in a request that waits for approval"),
    TASK: "next local task unless overridden. Check nerva config task-models",
    RESTART: "restart the hub to apply it",
}
#: What ``now`` means to a terminal beside the hub: that hub has not seen the write.
OFFLINE_NOW = "a running hub picks it up with `nerva config reload`, else at its next start"

#: Settings read once, at start (their readers, measured: the sandbox, the conversation
#: memory, the log file, whether the web and voice channels are on, the task executor and the tools that
#: are registered or left out when the hub composes its tool list; the speech model, the
#: sub-agents' budget, the ambient monitor's quiet hours and the MCP servers are each built
#: once from theirs). The H285 load set and
#: every ``plugins.*`` switch, id and credential but the outbound-call one are read at
#: start too (:func:`setting_applies`). What the model router reads is not here: a saved
#: change is in use at once, one from a terminal within 30 s (H208, ``settings_moved``).
RESTART_SETTINGS = frozenset({
    ("security", "sandbox_temp_dir"), ("security", "sandbox_timeout"), ("security", "sandbox_memory"),
    ("memory", "vector_backend"), ("memory", "max_turns"), ("memory", "persist"),
    ("general", "timezone"),
    ("channels", "rate_limit"), ("channels", "web_enabled"),
    ("channels", "telegram_enabled"), ("channels", "voice_enabled"),
    ("channels", "config"),
    ("system", "log_level"), ("system", "log_to_file"), ("system", "log_max_mb"), ("system", "log_backups"),
    ("system", "channel_connect_timeout_seconds"), ("system", "startup_warmup_timeout_seconds"),
    ("autonomy", "task_max_seconds"), ("autonomy", "max_subagent_spawns_per_boot"),
    ("voice", "stt_model_size"), ("mcp", "servers"),
    ("ambient", "quiet_hours_start"), ("ambient", "quiet_hours_end"),
    ("llm", "execute_code"), ("llm", "execute_code_sessions"), ("llm", "execute_code_image"),
    ("llm", "delegate_task"), ("llm", "execute_code_max_kernels"), ("llm", "execute_code_idle_ttl"),
    ("llm", "tool_result_retention_seconds"), ("llm", "tool_result_max_files"),
    ("security", "sandbox_max_tool_calls"), ("autonomy", "max_subagents"), ("autonomy", "max_subagent_depth"),
    ("autonomy", "company_tick_seconds"), ("autonomy", "presence_ttl"), ("autonomy", "learning_loop_interval_hours"),
    ("oracle", "watch_enabled"), ("mcp", "oauth_secret"),
})


#: H672 — what a model is offered and may call. Read at every message and before every call, from
#: the store itself, so a change made in the terminal counts as soon as one made in the HUD.
TOOL_SETTINGS = frozenset({
    ("llm", "tool_loop_enabled"), ("llm", "guest_tools"), ("llm", "channel_tools"), ("llm", "custom_toolsets"),
    ("llm", "editor_tools"),
    ("llm", "inbound_actuation"), ("llm", "internal_actuation"), ("llm", "kanban"),
    ("llm", "kanban_network_attachments"),
})
#: Tools whose switch registers them at a start; switched off, they are refused at once.
_SCRIPT_TOOLS = frozenset({("llm", "execute_code"), ("llm", "delegate_task")})


def setting_applies(category: str, key: str, kind: str = "", value: Any = None) -> str:
    """When a running hub takes a change of this setting (a key of :data:`APPLIES_TEXT`).
    *value*, when it is known, tells switching a tool off (at once) from switching it on."""
    if (category, key) in TOOL_SETTINGS or ((category, key) in _SCRIPT_TOOLS and value is False):
        return TOOLS
    if category == "plugins" and kind == "toggle" and value is False:
        return SOON                 # H672: a running hub closes its gate when it reads the switch
    if category == "llm" and key in ("auxiliary_models", "auxiliary_fallbacks"):
        return TASK
    if ((category, key) in RESTART_SETTINGS or category == "loadset"
            or (category == "plugins" and not key.startswith("twilio_"))):
        return RESTART
    if category == "autonomy" and key in ("mode", "agent_modes", "mode_floor", "room_modes"):   # H484: read per check
        return ACTION
    return SOON


# ── the plain variables of the .env file ─────────────────────────────────────────

MAX_TEXT = 512
_INT = re.compile(r"-?[0-9]{1,12}")


@dataclass(frozen=True)
class EnvKey:
    name: str                       # the name the code reads (JARVIS_ for a hub variable)
    kind: str                       # int | flag | choice | text | url | ids | chats
    applies: str = RESTART
    low: int = 0
    high: int = 0
    choices: tuple[str, ...] = ()


#: Every plain variable this path writes to ``.env``. None is a credential, a location or a
#: switch of the hub's security policy (tests/test_h268_owner_config_path.py): those stay in
#: the owner's own editor. A hub variable added here also needs its place in
#: ``code_env.ENV_FILE_HUB_NAMES``, or the write refuses it (H499). The Telegram group lists only narrow who is heard: a sender still
#: has to be paired or on the owner allow-list (``channels/group_policy.py``).
ENV_KEYS: tuple[EnvKey, ...] = (
    EnvKey("JARVIS_PORT", "int", RESTART, 1, 65535),
    EnvKey("JARVIS_SHUTDOWN_TIMEOUT", "int", RESTART, 0, 600),
    EnvKey("JARVIS_LOG_LEVEL", "choice", RESTART,
           choices=("critical", "error", "warning", "info", "debug", "trace")),
    EnvKey("JARVIS_LOG_MAX_MB", "int", RESTART, 1, 10_000),
    EnvKey("JARVIS_LOG_BACKUPS", "int", RESTART, 0, 1000),
    EnvKey("JARVIS_DEVICE_LABEL", "text", RESTART),
    EnvKey("JARVIS_ANALYTICS_MAX_EVENTS", "int", RESTART, 0, 100_000_000),
    EnvKey("JARVIS_LLM_WARMUP", "flag", RESTART),
    EnvKey("JARVIS_VRAM_RESERVE_MB", "int", RESTART, 0, 1_048_576),
    EnvKey("JARVIS_VRAM_TOTAL_MB", "int", RESTART, 0, 1_048_576),
    EnvKey("JARVIS_STT_COMPUTE_TYPE", "choice", RESTART,
           choices=("int8", "int8_float16", "int8_float32", "int16", "float16", "float32")),
    EnvKey("JARVIS_STT_BEAM_SIZE", "int", RESTART, 1, 20),
    EnvKey("JARVIS_KEEP_AWAKE", "flag", NOW),
    EnvKey("JARVIS_LSP_IDLE_SECONDS", "int", NOW, 30, 86_400),
    EnvKey("JARVIS_LSP_TIMEOUT_SECONDS", "int", NOW, 1, 120),
    EnvKey("JARVIS_TERMINAL_TIMEOUT_S", "int", NOW, 1, 600),
    EnvKey("JARVIS_VOICE_COMMAND_TIMEOUT_S", "int", NOW, 1, 600),
    EnvKey("JARVIS_MEDIA_PRESENCE_ROOM", "text", RESTART),
    EnvKey("SEARXNG_URL", "url", RESTART),
    EnvKey("TELEGRAM_GROUP_REQUIRE_MENTION", "flag", RESTART),
    EnvKey("TELEGRAM_GROUP_OBSERVE", "flag", RESTART),
    EnvKey("TELEGRAM_ALLOWED_CHAT_IDS", "chats", RESTART),
    EnvKey("TELEGRAM_GROUP_ALLOWED_USER_IDS", "ids", RESTART),
)
_ENV_BY_NAME = {key.name: key for key in ENV_KEYS}


class Refused(Exception):
    """A write this path refuses. ``code`` is the machine word, the text says why and what
    to do instead and never holds a value; ``needs`` are the owner's words that would clear
    it (``acknowledge_training`` …)."""

    STATUS = {"undeclared": 404, "invalid_value": 422, "consent_not_recorded": 503}

    def __init__(self, code: str, text: str, **extra: Any) -> None:
        super().__init__(text)
        self.code = code
        self.extra = extra

    @property
    def needs(self) -> list[str]:
        return list(self.extra.get("needs") or [])

    @property
    def status(self) -> int:
        return self.STATUS.get(self.code, 409)

    def payload(self) -> dict:
        return {"error": self.code, "detail": str(self), **self.extra}


def _invalid(shown: str, why: str) -> Refused:
    return Refused("invalid_value", f"{shown}: {why}", name=shown)


def normalise(key: EnvKey, value: Any) -> str:
    """The text a ``.env`` line gets for *value*, or :class:`Refused` (which names the
    variable and what it takes, never the value)."""
    shown = shown_name(key.name)
    if isinstance(value, bool):
        value = "1" if value else "0"
    if not isinstance(value, (str, int)):
        raise _invalid(shown, "it takes one line of text")
    text = str(value).strip()
    if not text:
        raise _invalid(shown, f"an empty value is not one; `nerva config unset {shown}` takes the variable out")
    if len(text) > MAX_TEXT or not text.isprintable():
        raise _invalid(shown, f"it takes one line of at most {MAX_TEXT} printable characters")
    if "${" in text:
        raise _invalid(shown, "a .env file expands ${NAME}; write the value itself")
    if key.kind == "int":
        if not _INT.fullmatch(text) or not key.low <= int(text) <= key.high:
            raise _invalid(shown, f"it takes a whole number from {key.low} to {key.high}")
        return str(int(text))
    if key.kind == "flag":
        from .env_config import is_recognized_bool, truthy

        if not is_recognized_bool(text):
            raise _invalid(shown, "it takes on or off (true/false, 1/0)")
        return "1" if truthy(text) else "0"
    if key.kind == "choice":
        if text.lower() not in key.choices:
            raise _invalid(shown, "it takes one of " + ", ".join(key.choices))
        return text.lower()
    if key.kind == "url":
        try:
            parts = urlsplit(text)
            port_ok = parts.port is None or parts.port > 0
        except ValueError:
            parts, port_ok = None, False
        if (parts is None or parts.scheme not in ("http", "https") or not parts.hostname or not port_ok
                or "@" in parts.netloc or parts.fragment or any(ch.isspace() for ch in text)):
            raise _invalid(shown, "it takes an http:// or https:// address without a user name or a key in it")
        return text
    if key.kind in ("ids", "chats"):
        shape = r"-?[0-9]{1,20}" if key.kind == "ids" else r"-?[0-9]{1,20}(:[0-9]{1,20})?"
        items = [part.strip() for part in text.split(",") if part.strip()]
        if not items or len(items) > 64 or not all(re.fullmatch(shape, item) for item in items):
            raise _invalid(shown, "it takes numeric ids separated by commas")
        return ",".join(items)
    return text


def typed(value: str, kind: str) -> Any:
    """A setting's value as the owner types it, in the terminal or the HUD, by the setting's
    kind. ``ValueError`` when it does not read as one."""
    from .env_config import is_recognized_bool, truthy

    if kind == "toggle":
        if not is_recognized_bool(value):
            raise ValueError(f"a toggle takes on/off (true/false, 1/0), got {value!r}")
        return truthy(value)
    if kind in ("number", "slider"):
        try:
            return int(value)
        except ValueError:
            return float(value)
    if kind == "tags":
        return [part.strip() for part in value.split(",") if part.strip()]
    if kind == "json":
        return json.loads(value)
    return value


# ── which place a name belongs to ────────────────────────────────────────────────

SETTING, KEY, APP, ACCOUNT, CHANNEL, CHANNEL_KEY, CHOICE, ENV_FILE = (
    "setting", "provider_key", "account_app", "account_key", "channel", "channel_key", "choice", "env_file")
STORED_IN = {
    SETTING: "the settings store",
    KEY: "the encrypted key store",
    APP: "the encrypted key store",
    ACCOUNT: "the encrypted key store",
    CHANNEL_KEY: "the encrypted key store",
    CHOICE: "the encrypted key store",
    CHANNEL: "the settings store (channels.config)",
}


@dataclass(frozen=True)
class Target:
    name: str                       # the name the code reads
    lane: str
    applies: str
    secret: bool = False
    env: EnvKey | None = None
    channel: str = ""
    category: str = ""
    key: str = ""
    path: tuple = field(default=())

    @property
    def shown(self) -> str:
        return shown_name(self.name)


def shown_name(name: str) -> str:
    """The preferred spelling of a hub variable, the name itself for any other."""
    from . import env_alias

    return env_alias.preferred_name(name) or name


def _canonical(name: str) -> str:
    from . import env_alias

    return env_alias.canonical(name)


def is_variable(name: str) -> bool:
    """Whether *name* reads as an environment variable rather than ``category.key``."""
    return bool(re.fullmatch(r"[A-Z][A-Z0-9_]*", str(name)))


def app_of(name: str):
    """The owner's app at an account provider that *name* belongs to, or None."""
    from . import integrations_catalog as catalog

    return next((app for app in catalog.ACCOUNT_APPS if name in catalog.app_names(app)), None)


def _variable(name: str) -> Target | None:
    from . import channel_config, integration_keys
    from . import integrations_catalog as catalog

    if name in _ENV_BY_NAME:
        return Target(name, ENV_FILE, _ENV_BY_NAME[name].applies, env=_ENV_BY_NAME[name])
    if name in (catalog.WEB_BACKEND, catalog.VIDEO_CHOICE):
        return Target(name, CHOICE, NOW)
    if name in integration_keys.OWNER_KEYS:
        return Target(name, ACCOUNT, RESTART, secret=True)
    if app_of(name) is not None:
        return Target(name, APP, NOW, secret=True)
    for channel in channel_config.CHANNELS:
        item = channel.field(name)
        if item is not None:
            return Target(name, CHANNEL_KEY if item.secret else CHANNEL, NOW if item.now else RESTART,
                          secret=item.secret, channel=channel.id)
    if name in catalog.managed_keys():
        return Target(name, KEY, NOW, secret=True)
    return None


def variables() -> list[Target]:
    """Every environment name this path sets, by name."""
    from . import channel_config, integration_keys
    from . import integrations_catalog as catalog

    names = {*_ENV_BY_NAME, catalog.WEB_BACKEND, catalog.VIDEO_CHOICE, *integration_keys.OWNER_KEYS,
             *catalog.managed_keys(), *(f.name for c in channel_config.CHANNELS for f in c.fields)}
    return sorted(filter(None, map(_variable, names)), key=lambda target: target.shown)


def _plain(name: Any) -> str:
    text = "".join(ch if ch.isprintable() else "?" for ch in str(name))
    return text if len(text) <= 128 else text[:128] + "…"


def _undeclared(name: str) -> Refused:
    from . import env_registry, settings_db

    head = str(name)[:200]
    if is_variable(head):
        offered = {target.shown for target in variables()} | set(env_registry.entries())
        by_spelling = {**{n: n for n in offered},
                       **{a: n for n, e in env_registry.entries().items() for a in e.get("aliases", [])}}
        close = difflib.get_close_matches(head, sorted(by_spelling), n=1, cutoff=0.75)
        found = by_spelling[close[0]] if close else None
        text = f"{_plain(name)} is not a variable this build declares"
        see = "`nerva config env` lists them"
    else:
        close = difflib.get_close_matches(head, sorted(f"{c}.{k}" for c, k in settings_db._SPEC), n=1, cutoff=0.6)
        found = close[0] if close else None
        text, see = f"{_plain(name)} is not a declared setting", "`nerva config list` lists them"
    hint = f" — did you mean {found}?" if found else ""
    return Refused("undeclared", f"{text}{hint} ({see}); nothing was changed", name=_plain(name), did_you_mean=found)


def _not_editable(name: str) -> Refused:
    """The true reason a declared variable is not set here, and where it is set."""
    from . import env_provenance as ep
    from . import env_registry, managed_scope

    shown = shown_name(name)
    entry = env_registry.entries().get(env_registry.canonical(name) or "", {})
    setting = next((f"{c}.{k}" for (c, k), env in managed_scope.ENV_BACKED.items() if env == name), None)
    by_hand = ("Set it in your .env file yourself (`nerva config env-path` names the file), then restart the hub")
    if name in ep.FROM_PROCESS_ONLY or name in ep.READ_BEFORE_LOAD:
        why = ("the hub reads it before it opens any file, so only the process environment can set it (the "
               "shell, service or container that starts the hub). Set it there, then restart the hub")
    elif name in ("JARVIS_ADMIN_TOKEN", "JARVIS_USER_TOKEN"):
        why = "it is one of the hub's own sign-in tokens. `python scripts/token_recover.py rotate admin|user` issues one"
    elif setting:
        why = f"the setting {setting} holds the same value: `nerva config set {setting} …`"
    elif not str((entry.get("applies") or {}).get("set_in") or "a .env file").startswith("a .env file"):
        applies = entry["applies"]
        why = (f"it belongs to {applies['feature']}, which reads {applies['set_in']}. A change takes effect "
               f"{applies['takes_effect']}")
    elif ep.masked(name) or entry.get("type") == "credential":
        why = f"it is a credential of the hub itself or of a device, with no store of its own. {by_hand}"
    elif entry.get("namespace") == "hub" or name.startswith("NERVA_"):
        why = f"it is part of the hub's own policy, limits or locations, which no settings screen changes. {by_hand}"
    else:
        why = f"it decides where the hub's data goes or which engine it uses. {by_hand}"
    return Refused("not_editable", f"{shown} is not set here: {why}. Nothing was changed", name=shown,
                   **({"setting": setting} if setting else {}))


def _several_keys_of(name: str) -> str:
    """The provider whose several keys the variable *name* lists (H372), or ""."""
    from .llm.key_pools import pooled_profiles

    return next((profile.id for profile in pooled_profiles() if name == f"{profile.auth_env}S"), "")


def resolve(name: Any) -> Target:
    """The place *name* belongs to; :class:`Refused` for a name that is not declared or not
    the owner's to change here."""
    from . import env_registry, settings_db, settings_path

    text = str(name or "").strip()
    if "." in text:
        try:
            found = settings_path.resolve_setting(text, settings_db._SPEC.keys())
        except settings_path.PathError as exc:
            raise Refused("undeclared", str(exc), name=_plain(text), did_you_mean=None) from None
        spec = settings_db._SPEC.get(found[:2]) if found is not None else None
        if found is None or spec is None:
            raise _undeclared(text)
        category, key, path = found
        kind = str(spec.get("kind", ""))
        return Target(f"{category}.{key}", SETTING, setting_applies(category, key, kind),
                      secret=settings_db.secret_for_view(category, key, kind), category=category, key=key,
                      path=tuple(path))
    if not is_variable(text) or len(text) > 128:
        raise _undeclared(text)
    canonical = _canonical(text)
    target = _variable(canonical)
    if target is not None:
        return target
    if provider := _several_keys_of(canonical):
        raise Refused("not_editable", f"{canonical} lists several keys of one provider: add each to its key pool "
                      f"instead (`nerva auth add {provider}`), or edit the line in your .env file and restart the "
                      "hub. Nothing was changed", name=canonical)
    if env_registry.canonical(text) is not None:
        raise _not_editable(canonical)
    raise _undeclared(text)


# ── the .env file ────────────────────────────────────────────────────────────────

_ASSIGN = re.compile(r"(export[^\S\r\n]+)?((?:'[^']+')|[^=\#\s]+)[^\S\r\n]*=[^\S\r\n]*")
_BARE = re.compile(r"[A-Za-z0-9_./:@%+,\-]+")


def _spelled(name: str) -> tuple[str, ...]:
    from .env_config import other_spelling

    other = other_spelling(name)
    return (name,) if other is None else (name, other)


def _rendered(value: str) -> str:
    if _BARE.fullmatch(value):
        return value
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


def _comment(rest: str) -> str:
    """The comment that follows a value on its own line, with the space before it."""
    from . import env_provenance as ep

    for quoted in (ep._SINGLE_QUOTED_VALUE, ep._DOUBLE_QUOTED_VALUE):
        match = quoted.match(rest)
        if match is not None:
            rest = rest[match.end():]
            break
    match = re.search(r"[^\S\r\n]+#[^\r\n]*", rest)
    return match.group() if match is not None else ""


def edit_text(text: str, name: str, value: str | None) -> str:
    """A ``.env`` text with *name* (either spelling) set to *value*, or taken out for None.
    The last line that sets it is rewritten where it stands, keeping its spelling,
    ``export`` and comment; earlier duplicates go; every other byte stays. A new line is
    added at the end under the preferred spelling."""
    from dotenv.parser import parse_stream

    if text.startswith("\ufeff"):        # the mark some Windows editors write; the hub reads past it, so it stays
        return "\ufeff" + edit_text(text[1:], name, value)
    spellings = _spelled(name)
    bindings = list(parse_stream(io.StringIO(text)))
    if "".join(binding.original.string for binding in bindings) != text:
        raise ValueError("the file could not be read line by line")
    mine = [index for index, binding in enumerate(bindings) if binding.key in spellings]
    if (value is not None and len(mine) == 1 and bindings[mine[0]].value == value) or (value is None and not mine):
        return text
    out = []
    for index, binding in enumerate(bindings):
        original = binding.original.string
        if index not in mine:
            out.append(original)
            continue
        lead = re.match(r"\s*", original).group()
        if value is None or index != mine[-1]:
            out.append(lead[:lead.rfind("\n") + 1])
            continue
        body = original[len(lead):]
        head = _ASSIGN.match(body)
        ending = re.search(r"(?:\r\n|\n|\r)?\Z", body).group()
        out.append(lead + ((head.group(1) or "") if head else "") + str(binding.key) + "=" + _rendered(value)
                   + (_comment(body[head.end():]) if head else "") + ending)
    if value is not None and not mine:
        eol = "\r\n" if "\r\n" in text else "\n"
        if text and not text.endswith(("\n", "\r")):
            out.append(eol)
        out.append(f"{shown_name(name)}={_rendered(value)}{eol}")
    new = "".join(out)
    # The hub's own reading of the result: this name as asked, every other one as before.
    from .env_provenance import _bindings

    def others(source: str) -> list:
        return [pair for pair in _bindings(source) if pair[0] not in spellings]

    if (others(new) != others(text)
            or [val for key, val in _bindings(new) if key in spellings] != ([] if value is None else [value])):
        raise ValueError("the new line would change how the rest of the file reads")
    return new


def _file_refusal(shown: str, label: str, why: str) -> Refused:
    return Refused("env_file", f"{shown}: not changed — {label} {why}", name=shown)


def _read_env(shown: str, label: str, path: Path) -> str | None:
    """The file's text; None when there is none. Refused for anything a rewrite would
    damage or could not reproduce."""
    from . import env_provenance as ep

    if os.path.islink(path):
        raise _file_refusal(shown, label, "is a link to another file; edit that file yourself")
    if ep.is_fifo(path):
        raise _file_refusal(shown, label, "is a named pipe another program fills; change it there")
    if not os.path.lexists(path):
        return None
    try:
        text = ep._bounded_text(str(path))
    except UnicodeDecodeError:
        raise _file_refusal(shown, label, "is not UTF-8 text; fix it in an editor first") from None
    except OSError as exc:
        raise _file_refusal(shown, label, f"cannot be read ({exc.strerror or type(exc).__name__})") from None
    if text is None:
        raise _file_refusal(shown, label, "is not a regular file of at most 1 MB")
    return text


def _write_env(shown: str, label: str, path: Path, text: str) -> None:
    from .archive_safe import atomic_write

    try:
        before = os.stat(path)
    except FileNotFoundError:
        before = None
    except OSError as exc:
        raise _file_refusal(shown, label, f"cannot be read ({exc.strerror or type(exc).__name__})") from None
    mode = before.st_mode & 0o777 if before is not None else 0o600
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with atomic_write(path, mode=mode) as handle:
            handle.write(text.encode("utf-8"))
    except OSError as exc:
        raise _file_refusal(shown, label, f"could not be written ({exc.strerror or type(exc).__name__})") from None
    if before is not None and os.name != "nt":
        # the file keeps its owner and permissions when root or a narrower umask rewrote it
        try:
            after = os.stat(path)
            if (after.st_uid, after.st_gid) != (before.st_uid, before.st_gid):
                os.chown(path, before.st_uid, before.st_gid)
            if after.st_mode & 0o777 != mode:
                os.chmod(path, mode)
        except OSError:
            logger.warning("%s was rewritten, but its owner or permissions could not be put back", label)


def _edit_file(shown: str, name: str, value: str | None, label: str, path: Path) -> bool:
    """Set (or take out) *name* in one file; True when the file changed. Every write asks the
    shared denylist (H499), whatever :data:`ENV_KEYS` declares; taking a line out never does."""
    if value is not None:
        from .code_env import check_env_file_write

        check_env_file_write(name)
    try:
        import dotenv.parser  # noqa: F401
    except ImportError:
        raise _file_refusal(shown, label, "needs python-dotenv, which is not installed here") from None
    text = _read_env(shown, label, path)
    try:
        new = edit_text(text or "", name, value)
    except ValueError as exc:
        raise _file_refusal(shown, label, f"was left alone: {exc}; edit it yourself") from None
    if new == (text or ""):
        return False
    _write_env(shown, label, path, new)
    return True


# ── where a value comes from now ─────────────────────────────────────────────────

def live_environ() -> dict[str, str]:
    """The environment this running hub was started with, without what its own load, the
    panels and this path put in it since (``env_provenance.successor_environ``)."""
    from .env_provenance import successor_environ

    return successor_environ(os.environ)


def _layer(name: str, environ: Mapping[str, str]) -> tuple[str, str] | None:
    """``(layer, what to call it)`` of the environment layer that supplies *name* to a hub
    with *environ*, read from the files as they are now; None when none does."""
    from . import env_alias
    from . import env_provenance as ep

    merged = env_alias.normalized(environ)
    if name in merged:
        return ep.PROCESS, "the process environment"
    for layer, label, path in ep.hub_env_files(environ):
        merged = ep.after_repo_layer(path, merged)
        if name in merged:
            return layer, label
        # a pair the load refuses, or a line without python-dotenv, still names the file
        if not ep.dotenv_disabled(merged) and set(_spelled(name)) & set(ep.env_file_keys(path)):
            return layer, label
    return None


def _supplier(name: str, environ: Mapping[str, str]) -> tuple[str, str] | None:
    """:func:`_layer` for a name that a store can hold too. There an empty line supplies nothing: the
    store's value is what the hub uses then (``integration_keys.env_owned``,
    ``channel_config.plain_env_owned``), and ``.env`` as it is first copied is full of such lines."""
    from .env_provenance import values_after_files

    found = _layer(name, environ)
    if found is None:
        return None
    value = values_after_files(environ).get(name)
    return None if value is not None and not value.strip() else found


EXTERNAL = {"onepassword": "1Password", "vault": "your vault", "command": "your password manager",
            "bitwarden": "Bitwarden Secrets Manager"}


def external_sources() -> dict[str, str]:
    """``{name: provider}`` for each provider or bot key that is read from a source outside
    Nerva (``nerva secrets``, H254): what the owner mapped, from the store itself, so a
    terminal beside the hub sees it too; and what this running hub leases (the only place
    that knows what a Bitwarden project filled in). No source is asked."""
    from . import integration_keys
    from .security.secret_sources import leases

    found = {name: provider for name in leases.leasable_names()
             if (provider := leases.LEASES.provider(name)) is not None}
    if integration_keys._store_path().exists():
        from .security.secret_sources.registry import ExternalSecretSources

        try:
            sources = ExternalSecretSources(integration_keys._store())
            for name in sources.mapped_names() & leases.leasable_names():
                found[name] = next(iter(sources.claimants(name)), found.get(name, ""))
        except Exception as exc:  # noqa: BLE001 — unreadable: the hub's own leases are what is known
            logger.warning("the external key sources could not be read (type=%s)", type(exc).__name__)
    return {name: provider for name, provider in found.items() if provider}


def external_label(provider: str) -> str:
    return f"{EXTERNAL.get(provider, 'a source')} (outside Nerva)"


def _refuse_external(target: Target) -> None:
    """Refuse to store a copy of a name that is read from an external source only. A name a
    Bitwarden project fills is free: that source gives way to what is set here."""
    provider = external_sources().get(target.name)
    if provider and provider != "bitwarden":
        raise Refused("external_source", f"{target.shown} comes from {external_label(provider)}, which wins over "
                      f"a copy here. Take it off that source first (`nerva secrets {provider} "
                      f"remove {target.name}`), then set it again. Nothing was changed", name=target.shown)


def _refuse_owned(target: Target, environ: Mapping[str, str], *, files: bool) -> None:
    """Refuse a write that would not take effect: the process environment sets the name, or
    (*files*, for what is stored elsewhere) a ``.env`` file or an external source does."""
    from .env_provenance import PROCESS

    if files:
        _refuse_external(target)
    found = (_supplier if files else _layer)(target.name, environ)
    if found is None:
        return
    if found[0] == PROCESS:
        raise Refused("process_env", f"{target.shown} is set in the process environment that starts the hub, "
                      "which wins over every file and store; change it there. Nothing was changed",
                      name=target.shown)
    if files:
        raise Refused("env_managed", f"{target.shown} is set in {found[1]}, which wins over the store. Take it "
                      f"out of the file first (`nerva config unset {target.shown}`), then set it again. "
                      "Nothing was changed", name=target.shown, file=found[1])


def _start_environ(environ: Mapping[str, str]) -> dict[str, str]:
    """What the hub's next start will have, for the channel front-door check: the files, the
    stored channel values and pins included. A stored credential is only named, never read."""
    from . import channel_config, integration_keys, managed_scope
    from .env_provenance import values_after_files

    merged = values_after_files(environ)
    found = dict(channel_config.stored_plain())
    external = external_sources()
    found.update((name, "stored") for name in channel_config.secret_names()
                 if name in external or integration_keys.stored_copy(name))
    for name, value in found.items():
        if not (merged.get(name) or "").strip():        # an empty line is no value for these
            merged[name] = value
    merged.update(managed_scope.env_pins(environ, strict=False))
    return merged


def outranked_by(category: str, key: str, environ: Mapping[str, str]) -> str | None:
    """The variable that is set and that this setting's readers take first (four settings
    have one, ``managed_scope.ENV_BACKED``), so a save of the setting changes nothing until
    it is taken out; None when there is none. An administrator's pin sets both alike."""
    from . import managed_scope

    name = managed_scope.ENV_BACKED.get((category, key))
    if name is None or name in managed_scope.env_pins(environ, strict=False) or _layer(name, environ) is None:
        return None
    return shown_name(name)


# ── the write ────────────────────────────────────────────────────────────────────

_PENDING = Waits()
_PENDING_LOCK = threading.Lock()


def note_restart(names, *, was: Mapping[str, Any] | None = None, now: Mapping[str, Any] | None = None) -> None:
    """Remember that a change of *names* waits for this process to be restarted. *was* and *now*
    hold the values that are known: one put back to what this process uses waits no longer."""
    with _PENDING_LOCK:
        for name in names:
            _PENDING.change(name, (was or {}).get(name, UNKNOWN), (now or {}).get(name, UNKNOWN))


def switched_off(name: str, was: Any) -> None:
    """A tool of :data:`_SCRIPT_TOOLS` was switched off: refused at once, and offered again at once
    when the start registered it."""
    with _PENDING_LOCK:
        _PENDING.at_once(name, was)


def applied(names) -> None:
    """H017: *names* are in use now without a restart (a channel was activated)."""
    with _PENDING_LOCK:
        _PENDING.applied(names)


def pending_restart() -> list[str]:
    """What this running hub does not use yet: the changes made through it, and the pins the
    administrator added, changed or deleted since it started (H266)."""
    from .env_provenance import waiting_pins

    pins = {shown_name(name) for name in waiting_pins()}
    with _PENDING_LOCK:
        return sorted(_PENDING | pins)


def _record(audit: Any, preview: str, action: str) -> None:
    from . import settings_audit

    settings_audit.record(audit, preview, action)


def _consent(audit: Any, guards: list[dict], given: Mapping[str, bool], what: str) -> None:
    """The acknowledgements a provider asks for, required and written to the audit log first."""
    missing = sorted({guard["needs"] for guard in guards if not given.get(guard["needs"])})
    if missing:
        raise Refused("selection_guard", "; ".join(guard["message"] for guard in guards), needs=missing,
                      guards=guards)
    if not guards:
        return
    from .security.types import SecurityEvent, SecurityEventType

    try:
        if audit is None:
            raise RuntimeError("no audit log")
        audit.log(SecurityEvent(event_type=SecurityEventType.SETTINGS_CHANGE, timestamp=time.time(),
                                content_preview=f"consent (config): {what}, knowing "
                                                + "; ".join(guard["message"] for guard in guards),
                                action_taken="model_training_consent"))
    except Exception:  # noqa: BLE001 — no record, no consent
        raise Refused("consent_not_recorded", "the acknowledgement could not be written to the audit log; "
                      "nothing was changed") from None


def _has_key(entry, environ: Mapping[str, str]) -> bool:
    from . import integration_keys

    external = external_sources()
    return any(_supplier(name, environ) is not None or integration_keys.status(name)["set"] or name in external
               or integration_keys.stored_copy(name) for name in entry.keys)


def _set_key(target: Target, value: Any, *, same_key: bool, given: Mapping[str, bool], audit: Any,
             environ: Mapping[str, str]) -> None:
    from . import env_provenance as ep
    from . import integration_keys
    from . import integrations_catalog as catalog
    from .llm import key_pools, local_keys

    try:
        clean = integration_keys.clean_key(value if isinstance(value, str) else "")
    except integration_keys.InvalidKey as exc:
        raise _invalid(target.shown, str(exc)) from None
    if target.lane in (ACCOUNT, APP):
        app = app_of(target.name)
        integration_keys.set_key(target.name, clean, owner=f"app.{app.id}" if app else "account")
        return
    if server := local_keys.server_of(target.name):         # H382: it belongs to the address in effect
        try:
            integration_keys.set_key(target.name, clean, owner=f"local.{server}",
                                     address=(ep.hub_value(local_keys.ADDRESSES[server][0], environ) or "").strip())
        except integration_keys.InvalidKey as exc:
            raise _invalid(target.shown, str(exc)) from None
        return
    readers = [entry for entry in catalog.entries() if target.name in entry.keys]
    primary = next((entry for entry in readers if entry.keys[0] == target.name), readers[0])
    if primary.id == catalog.CODEX_IMAGE:
        from .media_backends import codex_image

        if wrong := codex_image.problem(clean):
            raise _invalid(target.shown, wrong)
    shared = [entry for entry in readers if entry.id != primary.id]
    if shared and not same_key:
        names = ", ".join(entry.display_name for entry in readers)
        raise Refused("shared_key", f"{target.shown} is read by {names}. Setting it here gives them all this key "
                      "(each still needs its own consent to be used): say that it is the same key for all of them",
                      name=target.shown, needs=["same_key"], shared_with=[entry.id for entry in shared])
    _consent(audit, [guard for guard in map(catalog.key_consent, readers) if guard], given,
             f"{target.shown} set for {primary.display_name}")
    integration_keys.set_key(target.name, clean, allowed=catalog.managed_keys(), owner=primary.id,
                             keep_owners=same_key)
    # H372: setting a key again takes it back into the key pools it was removed from.
    key_pools.readmit([target.name], clean)
    for entry in readers:
        catalog.LAST_TEST.pop(entry.id, None)


def key_pool(name: str, environ: Mapping[str, str]) -> str:
    """The set variable whose several keys chats use instead of *name*, or ""."""
    several = f"{name}S"
    return several if _several_keys_of(several) and _supplier(several, environ) is not None else ""


def _set_choice(target: Target, value: Any, environ: Mapping[str, str], *, given: Mapping[str, bool],
                audit: Any) -> str:
    from . import integration_keys
    from . import integrations_catalog as catalog

    search = target.name == catalog.WEB_BACKEND
    offered = {entry.name: entry for entry in (catalog.search_entries() if search else catalog.video_entries())}
    choice = str(value).strip().lower()
    entry = offered.get(choice)
    if entry is None:
        raise _invalid(target.shown, "it takes one of " + ", ".join(sorted(offered)))
    if entry.keys and not _has_key(entry, environ):
        raise Refused("no_key", f"{target.shown}: set a key for {entry.display_name} first "
                      f"(`nerva config set {entry.keys[0]}`)", name=target.shown)
    _consent(audit, catalog.search_guards(entry) if search else catalog.video_guards(entry), given,
             f"{target.shown} → {entry.name}")
    integration_keys.set_choice(target.name, entry.name)
    return entry.name


def _locked():
    from .autonomy.mode import _write_lock

    return _write_lock


def _unless_unread(environ: Mapping[str, str], live: bool) -> str:
    """What a terminal adds to its answer when a ``.env`` file could still set the name: one
    the hub's start reads and no view looks into."""
    from .env_provenance import unread_env_files

    labels = " and ".join(unread_env_files(environ).values())
    return "" if live or not labels else (f"; {labels} is not looked into (a link, a pipe or unreadable): a line for "
                                          "this name there wins")


def _mapped(call, target: Target):
    """Run *call*, turning every refusal of the stores it uses into :class:`Refused`. An
    administrator's pin (``ManagedRefused``) passes through: both callers already show it."""
    from . import channel_config, integration_keys
    from .code_env import EnvWriteRefused
    from .settings_lock import SettingsLockBusy

    try:
        with _locked():
            return call()
    except SettingsLockBusy as exc:
        raise Refused("busy", f"{target.shown}: not changed — {exc}", name=target.shown) from None
    except integration_keys.ExternalManaged:
        raise Refused("external_source", f"{target.shown} comes from a source outside Nerva, which wins over a "
                      "copy here (`nerva secrets list`). Nothing was changed", name=target.shown) from None
    except (integration_keys.EnvManaged, channel_config.EnvOwned):
        raise Refused("process_env", f"{target.shown} is set in the hub's environment, which wins; change it "
                      "there. Nothing was changed", name=target.shown) from None
    except channel_config.FrontDoorRefused as exc:
        raise Refused("front_door", str(exc), name=target.shown) from None
    except EnvWriteRefused as exc:
        raise Refused("not_editable", str(exc), name=target.shown) from None
    except integration_keys.InvalidKey as exc:                  # a proxy address no channel could use (H101)
        raise _invalid(target.shown, str(exc)) from None
    except channel_config.InvalidValue:
        raise _invalid(target.shown, "it takes numeric ids separated by commas") from None


def _held(target: Target) -> str:
    """What this process holds for the name, blank for nothing."""
    from .env_config import env_str

    return env_str(target.name)


def _result(target: Target, *, changed: bool, stored_in: str, live: bool, was: str, path: Path | None = None,
            value: Any = None) -> dict:
    """*was*: :func:`_held` before the write."""
    restart = target.applies == RESTART
    now = _held(target)
    if restart and live and (changed or was != now):
        known = was != now                  # else the value is one this process does not hold
        note_restart([target.shown], was={target.shown: was} if known else None,
                     now={target.shown: now} if known else None)
    out = {"name": target.shown, "lane": target.lane, "changed": changed, "stored_in": stored_in,
           "secret": target.secret, "restart_required": restart,
           "applies": OFFLINE_NOW if target.applies == NOW and not live else APPLIES_TEXT[target.applies]}
    if path is not None:
        out["path"] = str(path)
    if value is not None and not target.secret:
        out["value"] = value
    return out


def _judge(target: Target) -> None:
    from .managed_scope import check_env_write

    if target.lane == SETTING:
        raise ValueError("a setting is written through the settings store's own guarded write")
    check_env_write(target.name)


def set_value(target: Target, value: Any, *, environ: Mapping[str, str], audit: Any = None, live: bool = False,
              surface: str = "", acknowledge_training: bool = False, confirm_expensive: bool = False,
              same_key: bool = False) -> dict:
    """Put *value* where *target* lives (any lane but a setting). *environ* is what the hub is
    started with (:func:`live_environ` in the hub, the terminal's own environment there);
    *live* is this process being that hub. Raises :class:`Refused` or the managed layer's
    ``ManagedRefused``; on either, nothing was changed."""
    from . import channel_config, secret_refs
    from . import env_provenance as ep

    _judge(target)
    if why := secret_refs.problem(target.name, value, ask=False):      # H272
        raise _invalid(target.shown, why)
    given = {"acknowledge_training": acknowledge_training is True, "confirm_expensive": confirm_expensive is True}
    if target.lane == ENV_FILE:
        text = normalise(target.env, value)

        def write():
            _refuse_owned(target, environ, files=False)
            files = ep.hub_env_files(environ)
            if ep.dotenv_disabled(ep.values_after_files(environ)):
                raise Refused("env_file", f"{target.shown}: not changed — PYTHON_DOTENV_DISABLED is set, so the hub "
                              "reads no .env file; set it in the process environment instead", name=target.shown)
            holder, was = _layer(target.name, environ), _held(target)
            _layer_id, label, path = next((row for row in files if holder and row[0] == holder[0]), files[-1])
            changed = _edit_file(target.shown, target.name, text, label, path)
            if live:
                ep.refresh_names([target.name])
            return _result(target, changed=changed, stored_in=label, live=live, was=was, path=path, value=text)

        out = _mapped(write, target)
    else:
        def write():
            _refuse_owned(target, environ, files=True)
            shown, was = None, _held(target)
            if target.lane == CHANNEL:
                if not isinstance(value, (str, int)) or not str(value).strip():
                    raise _invalid(target.shown, "it takes numeric ids separated by commas")
                channel_config.set_plain(target.channel, {target.name: value}, environ=_start_environ(environ))
                shown = channel_config.stored_plain().get(target.name)
            elif target.lane == CHANNEL_KEY:
                from .integration_keys import InvalidKey, clean_key

                try:
                    clean = clean_key(value if isinstance(value, str) else "")
                except InvalidKey as exc:
                    raise _invalid(target.shown, str(exc)) from None
                channel_config.set_secret(target.channel, target.name, clean, environ=_start_environ(environ))
            elif target.lane == CHOICE:
                shown = _set_choice(target, value, environ, given=given, audit=audit)
            else:
                _set_key(target, value, same_key=same_key, given=given, audit=audit, environ=environ)
            return _result(target, changed=True, stored_in=STORED_IN[target.lane], live=live, was=was, value=shown)

        out = _mapped(write, target)
        if target.lane == KEY and (pool := key_pool(target.name, environ)):
            out["applies"] = f"stored, but not used: chats use the keys in {pool} instead"
        out["applies"] += _unless_unread(environ, live)
    if out["changed"]:
        _record(audit, f"config: {target.shown} set in {out['stored_in']}" + (f" (via {surface})" if surface else ""),
                "config_value_set")
    return out


def _stored(target: Target) -> bool:
    from . import channel_config, integration_keys

    if target.lane == CHANNEL:
        return target.name in channel_config.stored_plain()
    if target.lane == CHOICE:
        return (integration_keys._store_path().exists()
                and integration_keys.CHOICE_PREFIX + target.name in integration_keys._store())
    return target.lane != ENV_FILE and integration_keys.stored_copy(target.name)


def unset_value(target: Target, *, environ: Mapping[str, str], audit: Any = None, live: bool = False,
                surface: str = "") -> dict:
    """Take *target* back out of every place this path writes: its store, and any ``.env``
    file of this hub that sets it. ``changed`` is False when nothing did."""
    from . import channel_config, integration_keys
    from . import env_provenance as ep

    _judge(target)

    def write():
        _refuse_owned(target, environ, files=False)
        if target.lane in (CHANNEL, CHANNEL_KEY):       # before anything is taken out
            channel_config.front_door_check({target.name: None}, _start_environ(environ))
        held, was = _stored(target), _held(target)
        places, path = [], None
        unread = {} if held else ep.unread_env_files(environ)
        files = [(label, file) for layer, label, file in ep.hub_env_files(environ)
                 if layer in unread or set(_spelled(target.name)) & set(ep.env_file_keys(file))]
        for label, file in files:                       # all of them can be edited, or none is
            _read_env(target.shown, label, file)
        for label, file in files:
            if _edit_file(target.shown, target.name, None, label, file):
                places.append(label)
                path = file
        if live:
            ep.refresh_names([target.name])
        if held:
            places.append(STORED_IN[target.lane])
        if held or integration_keys.placed_here(target.name) or channel_config.placed_here(target.name):
            if target.lane == CHANNEL:
                channel_config.set_plain(target.channel, {target.name: None}, environ=_start_environ(environ))
            elif target.lane == CHANNEL_KEY:
                channel_config.clear_secret(target.channel, target.name, environ=_start_environ(environ))
            elif target.lane == CHOICE:
                integration_keys.set_choice(target.name, "")
            elif target.lane != ENV_FILE:
                integration_keys.clear_key(target.name)
        return _result(target, changed=bool(places), stored_in=" and ".join(places), live=live, was=was, path=path)

    out = _mapped(write, target)
    if provider := external_sources().get(target.name):
        out["applies"] = f"{target.shown} still comes from {external_label(provider)}"
    out["applies"] += _unless_unread(environ, live)
    if out["changed"]:
        _record(audit, f"config: {target.shown} taken out of {out['stored_in']}"
                + (f" (via {surface})" if surface else ""), "config_value_unset")
    return out


# ── out of the .env file, into the encrypted store (H187) ────────────────────────

def in_plain_text(environ: Mapping[str, str]) -> list[str]:
    """The keys a ``.env`` file of this hub supplies in plain text and the encrypted store can keep instead."""
    from . import env_provenance as ep
    from . import managed_scope
    from .env_config import names_secret

    pins, external, values = managed_scope.env_pins(environ, strict=False), external_sources(), ep.values_after_files(environ)
    found = []
    for target in variables():
        value = values.get(target.name) or ""
        if not target.secret or target.name in pins or not value.strip() or names_secret(value):
            continue
        layer = _layer(target.name, environ)
        if layer is not None and layer[0] != ep.PROCESS and external.get(target.name, "bitwarden") == "bitwarden":
            found.append(target.shown)
    return found


def _refers_to(name: str, files: list[tuple[str, Path]]) -> str:
    """The first other line of *files* whose value is made with ``${name}``, or ""."""
    from . import env_provenance as ep

    refers = re.compile(r"\$\{(?:" + "|".join(map(re.escape, _spelled(name))) + r")(?::-[^}]*)?\}")
    for label, file in files:
        for key, value in ep._bindings(_env_text(file) or ""):
            if key not in _spelled(name) and refers.search(value or ""):
                return f"{shown_name(key)} in {label}"
    return ""


def _env_text(path: Path) -> str | None:
    """The text of an ``.env`` file, or None when it is not there or cannot be looked into."""
    from . import env_provenance as ep

    try:
        return None if ep.is_fifo(path) else ep._bounded_text(str(path))
    except (OSError, UnicodeDecodeError):
        return None


def _another_key(name: str, value: str, used: str, files: list[tuple[str, Path]]) -> str:
    """The first of *files* that sets *name* to a key that is not *value* and not in use (*used* names the file that
    is), or "". That key may be the only copy of it."""
    from . import env_provenance as ep

    for label, file in files:
        held = {key: text for key, text in ep._bindings(_env_text(file) or "") if key in _spelled(name)}
        if label != used and any((other or "").strip() not in ("", value.strip()) and "${" not in other for other in held.values()):
            return label
    return ""


#: A shorter key can be a word of a sentence (``ollama``), so a comment with it is named and not rewritten.
_KEY_NOT_A_WORD = 16


def _clear_copies(target: Target, value: str, label: str, path: Path) -> list[dict]:
    """Take *value* out of the comments of one ``.env`` file, and say what else in it still holds the value: a
    line that sets another name is in use, so it stays for the owner to decide. So does a comment with a short key."""
    from dotenv.parser import parse_stream

    def left(name: str, does: str = "still holds the same key in plain text") -> dict:
        return {"name": name, "file": label, "text": f"{name or 'a line'} in {label} {does}"}

    text = _env_text(path)
    if text is None:
        return [{"name": "", "file": label, "text": f"{label} could not be read, so it may still hold the key"}] if os.path.lexists(path) else []
    long = len(value) >= _KEY_NOT_A_WORD
    holds = re.compile(re.escape(value) if long else rf"(?<![\w-]){re.escape(value)}(?![\w-])").search
    out, still, comments = [], [], False
    for binding in parse_stream(io.StringIO(text)):
        line = binding.original.string
        if holds(line) and binding.key is None and not binding.error:
            if long:
                line, comments = line.replace(value, "(moved)"), True
            else:
                still.append(left("a comment"))
        elif (holds(line) or holds(binding.value or "")) and binding.key not in _spelled(target.name):
            still.append(left(shown_name(binding.key) if binding.key else ""))
        out.append(line)
    if comments:
        try:
            _read_env(target.shown, label, path)             # a link is not written through
            _write_env(target.shown, label, path, "".join(out))
        except Refused:
            still.append(left("a comment"))
    return still


def move_into_store(target: Target, *, environ: Mapping[str, str], audit: Any = None, live: bool = False,
                    surface: str = "") -> dict:
    """Take the key *target* out of this hub's ``.env`` files and keep it in the encrypted store. It is stored
    and read back first, so a stop in between leaves the file's copy in use; the value stays the same. Copies in
    the comments of those files go too. ``still_in``: the other lines that hold the same key."""
    from . import env_provenance as ep
    from . import integration_keys
    from . import integrations_catalog as catalog
    from .env_config import names_secret

    _judge(target)
    if not target.secret:
        raise Refused("not_a_key", f"{target.shown} is not a key, so it stays where it is", name=target.shown)

    def write():
        _refuse_owned(target, environ, files=False)
        _refuse_external(target)
        every = [(label, file) for _layer_id, label, file in ep.hub_env_files(environ)]
        files = [(label, file) for label, file in every if set(_spelled(target.name)) & set(ep.env_file_keys(file))]
        for label, file in files:                       # all of them can be edited, or nothing is stored
            _read_env(target.shown, label, file)
        value = ep.values_after_files(environ).get(target.name) or ""
        if not files or not value.strip():
            raise Refused("not_in_env", f"no .env file of this hub sets {target.shown}. Nothing was changed", name=target.shown)
        if names_secret(value):
            raise Refused("names_secret", f"{target.shown} names a stored secret already. Nothing was changed", name=target.shown)
        if other := _another_key(target.name, value, (_layer(target.name, environ) or ("", ""))[1], files):
            raise Refused("two_keys", f"{target.shown} stays: {other} has another key under this name, which is not in use. "
                          "Keep it elsewhere or take that line out first. Nothing was changed", name=target.shown)
        if user := _refers_to(target.name, every):
            raise Refused("referred_to", f"{target.shown} stays: the value of {user} is made with it and would be empty. "
                          "Change that line first. Nothing was changed", name=target.shown)
        app = app_of(target.name)
        vouched = ([f"channel.{target.channel}"] if target.lane == CHANNEL_KEY else [f"app.{app.id}"] if app is not None
                   else ["account"] if target.lane == ACCOUNT
                   else [entry.id for entry in catalog.entries() if target.name in entry.keys])
        try:
            integration_keys.keep_copy(target.name, value, vouched)
        except integration_keys.InvalidKey as exc:
            raise _invalid(target.shown, str(exc)) from None
        still = [line for label, file in every for line in _clear_copies(target, value.strip(), label, file)]
        for label, file in files:
            _edit_file(target.shown, target.name, None, label, file)
        if live:
            ep.refresh_names([target.name])
            integration_keys.sync_stored()
        return {"name": target.shown, "changed": True, "stored_in": STORED_IN[target.lane],
                "taken_out_of": [label for label, _file in files], "still_in": still}

    out = _mapped(write, target)
    _record(audit, f"config: {target.shown} moved out of {' and '.join(out['taken_out_of'])} into {out['stored_in']}"
            + (f" (via {surface})" if surface else ""), "config_value_moved")
    return out


# ── the running hub ──────────────────────────────────────────────────────────────

def reload() -> dict:
    """Bring this running hub to what the ``.env`` files and the stores hold now, for the
    names on this path: ``changed`` and ``removed`` (names), their ``count``, and
    ``needs_restart``: everything that waits for one, with every other variable a ``.env``
    file now sets differently, which only a start applies. ``unread`` names the files that
    could not be looked into; what the start took from them stays as it is."""
    from . import channel_config, env_registry, integration_keys, managed_scope
    from . import env_provenance as ep

    targets = {target.name: target for target in variables()}
    with _locked():
        before = dict(os.environ)
        ep.refresh_names(list(targets))
        integration_keys.sync_stored()
        channel_config.sync_stored()
        after = dict(os.environ)
    changed = [name for name in targets if name in after and after[name] != before.get(name)]
    removed = [name for name in targets if name in before and name not in after]
    moved = {targets[name].shown: name for name in (*changed, *removed) if targets[name].applies == RESTART}
    waiting = set()
    environ = live_environ()
    start, pins = ep.values_after_files(environ), managed_scope.env_pins(strict=False)
    unread, supplied = ep.unread_env_files(environ), ep.provenance()
    for shown, entry in env_registry.entries().items():
        name = _canonical(shown)
        if (name in targets or not env_registry.waits_for_the_hub(entry)
                or name in pins or name in ep.READ_BEFORE_LOAD or name in ep.FROM_PROCESS_ONLY
                or supplied.get(name, {}).get("layer") in unread):
            continue
        if (start.get(name) or "") != (after.get(name) or ""):
            waiting.add(shown)
    offered = {target.shown for target in targets.values()}
    with _PENDING_LOCK:     # a line put back as it was no longer waits
        _PENDING.difference_update({n for n in _PENDING if is_variable(n) and n not in offered})
        _PENDING.update(waiting)
    note_restart(moved, was={shown: before.get(name) or "" for shown, name in moved.items()},
                 now={shown: after.get(name) or "" for shown, name in moved.items()})
    return {"changed": sorted(targets[name].shown for name in changed),
            "removed": sorted(targets[name].shown for name in removed),
            "count": len(changed) + len(removed), "needs_restart": pending_restart(),
            "unread": list(unread.values())}


def reread(names: list[str]) -> None:
    """H017 — :func:`reload` for what one channel is about to be started with: *names* from the
    ``.env`` files, and the stores the terminal can have written meanwhile."""
    from . import channel_config, integration_keys
    from . import env_provenance as ep

    with _locked():
        ep.refresh_names(names)
        integration_keys.sync_stored()
        channel_config.sync_stored()


def listing(environ: Mapping[str, str]) -> list[dict]:
    """Every variable this path sets: what it takes, whether it is set and where, when a
    change applies. A plain one shows its value; a secret only that it is set."""
    from . import channel_config, env_registry, integration_keys, managed_scope, settings_db
    from . import env_provenance as ep
    from . import integrations_catalog as catalog

    start = ep.values_after_files(environ)
    pins = managed_scope.env_pins(strict=False)
    stored_plain, external = channel_config.stored_plain(), external_sources()
    choices = {catalog.WEB_BACKEND: [entry.name for entry in catalog.search_entries()],
               catalog.VIDEO_CHOICE: [entry.name for entry in catalog.video_entries()]}
    rows = []
    for target in variables():
        found = (_layer if target.lane == ENV_FILE else _supplier)(target.name, environ)
        value = start.get(target.name)
        if target.name in pins:
            source, value = "your administrator", pins[target.name]
        elif target.name in external and (external[target.name] != "bitwarden" or found is None):
            source, value = external_label(external[target.name]), None
        elif found is not None:
            source = found[1]
        elif _stored(target):
            source = STORED_IN[target.lane]
            value = (stored_plain.get(target.name) if target.lane == CHANNEL
                     else integration_keys._store().get(integration_keys.CHOICE_PREFIX + target.name)
                     if target.lane == CHOICE else None)
        else:
            source, value = None, None
        entry = env_registry.entries().get(env_registry.canonical(target.name) or "", {})
        row = {"name": target.shown, "lane": target.lane, "secret": target.secret, "set": source is not None,
               "source": source, "restart_required": target.applies == RESTART,
               "applies": APPLIES_TEXT[target.applies],
               "purpose": entry.get("purpose") or integration_keys.OWNER_KEYS.get(target.name) or "",
               "choices": list(target.env.choices) if target.env else choices.get(target.name, [])}
        if not target.secret:
            row["value"] = settings_db.masked_leaves(value)     # an address may hold a password
        rows.append(row)
    return rows


def reset_for_tests() -> None:
    with _PENDING_LOCK:
        _PENDING.clear()


__all__ = ["APPLIES_TEXT", "ENV_KEYS", "EnvKey", "RESTART", "RESTART_SETTINGS", "Refused", "STORED_IN", "Target",
           "app_of", "edit_text", "external_label", "external_sources", "is_variable", "listing", "live_environ", "normalise", "note_restart",
           "outranked_by", "pending_restart",
           "reload", "resolve", "set_value", "setting_applies", "shown_name", "typed", "unset_value", "variables"]
