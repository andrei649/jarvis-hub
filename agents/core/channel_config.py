"""channel_config.py — view and edit the messaging channels' settings from the HUD (G21 · H151/H160).

The Telegram channel reads its settings from the environment.
Before this, changing one meant editing ``.env``. The HUD's Channels panel now edits the
same names, in two kinds:

* **Secrets** (the bot token, and the address of a proxy, which can hold a password) go only through :mod:`agents.core.integration_keys`: the
  hub's encrypted secret store under the broker-internal ``integration.`` prefix, placed in the process
  environment for the next read and again at the next start (``apply_stored``). A secret
  never comes back out: the view says only whether it is set and where (``env`` / ``hub`` /
  ``managed``) — not even the last characters.
* **Plain settings** (allowlists, switches) go to the settings
  database as one json setting, ``channels.config`` (``{NAME: value}``), and are placed
  in the environment by :func:`apply_stored` at start, right after the integration keys.
  Every value is validated by its field's kind before anything is written.

The browser and voice channels read no variable: their cards edit rows of the settings
database (:class:`Setting`), the ones Settings shows too (H118).

Every channel has a switch, ``channels.<id>_enabled``, on as shipped (H151). Off, the next
start leaves the channel out, and ``POST /api/admin/channels/{id}/deactivate`` stops it now.
``activate`` turns it on again.

Both kinds of variables follow the Integrations panel's rules: a name the environment already sets
(``.env`` or the process, either spelling) belongs to it and is refused here (``.env``
wins, :class:`EnvOwned`); a name the administrator pinned in the managed layer, or any
write while managed mode is on or the managed files cannot be read, is refused
(``managed_scope.ManagedRefused`` → 409, the settings write is checked by
``settings_db.put_category`` and every name by ``managed_scope.check_env_write``).
A name on ``code_env``'s denylist for persistent environment writes is never stored or
placed (H499, ``code_env.EnvWriteRefused`` → 409 ``env_write_refused``); a secret is checked
by ``integration_keys`` the same way.

A running channel keeps the values it was started with, so a change waits (the view says
``restart_required``) until the next restart, or until the owner activates the channel
(H017: ``POST /api/admin/channels/{id}/activate``, ``nerva channels activate``), after which
:func:`mark_applied` clears the mark. Only the names listed in :data:`CHANNELS` can be set.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger("jarvis.channel_config")

SETTING_CATEGORY = "channels"
SETTING_KEY = "config"
MAX_TEXT = 512
MAX_LIST = 64

_LOCK = threading.Lock()
#: name -> sha256 of the plain value this module placed in os.environ (never the value).
_PLACED: dict[str, str] = {}
#: names whose value changed in this process after the channels were wired.
_CHANGED: set[str] = set()

class EnvOwned(Exception):
    """The environment (process or ``.env``) sets this name: it is edited there."""


class FrontDoorRefused(Exception):
    """H088: the write would leave an inbound channel answering any sender — the next start
    would refuse it (``boot_guards.front_door_problem``, the one predicate both ask)."""


def front_door_check(changes: dict[str, str | None], environ=None) -> None:
    """Refuse (:class:`FrontDoorRefused`) a write that opens an unguarded front door the
    boot guard would refuse: the boot's own predicate (``boot_guards.front_door_problems``)
    over the running process's environment, before and after *changes* (``None`` removes a
    name). A write is refused when it adds a door to that list — a first one, or a second
    one beside a door already refused; a write that adds none is not refused here. What
    this cannot see: a ``.env`` edited by hand since the hub started."""
    from agents.core.boot_guards import front_door_problems

    env = dict(os.environ if environ is None else environ)
    before = set(front_door_problems(env))
    after_env = dict(env)
    for name, value in changes.items():
        for spelling in _spellings(name):
            after_env.pop(spelling, None)
        if value is not None:
            after_env[name] = value
    added = [problem for problem in front_door_problems(after_env) if problem not in before]
    if added:
        raise FrontDoorRefused(added[0].replace("Refusing to start: ", "Not saved: the next start would refuse it — ", 1))


class InvalidValue(ValueError):
    """A value its field's kind does not accept; ``reason`` names the field, never the value."""


@dataclass(frozen=True)
class Field:
    name: str
    label: str
    kind: str = "text"          # text | bool | int_list | proxy (a secret: an http(s) proxy address)
    secret: bool = False
    now: bool = False           # read on every use (applies without a restart)

    def view(self) -> dict:
        return {"name": self.name, "label": self.label, "kind": "secret" if self.secret else self.kind,
                "secret": self.secret, "applies": "now" if self.now else "restart"}


@dataclass(frozen=True)
class Setting:
    """A channel's setting that is a row of the settings database, not an environment variable."""
    category: str
    key: str
    label: str
    kind: str                   # list | bool | int | id
    now: bool = False           # read on every use (applies without a restart)
    choices: tuple[str, ...] = ()
    low: int = 0
    high: int = 0
    env: str = ""              # the variable that wins over the row while it is set

    @property
    def name(self) -> str:
        return f"{self.category}.{self.key}"

    def shipped(self) -> Any:
        from agents.core import settings_db

        return next(row["value"] for row in settings_db.DEFAULTS
                    if (row["category"], row["key"]) == (self.category, self.key))

    def value(self) -> Any:
        from agents.core import settings_db

        return settings_db.get_value(self.category, self.key, self.shipped())

    def parse(self, value: Any) -> Any:
        """The value to store for what the panel sent, or :class:`InvalidValue`."""
        if self.kind == "bool":
            return normalise(Field(self.name, "", "bool"), value) == "1"
        if isinstance(value, bool) or not isinstance(value, (str, int)):
            raise InvalidValue(self.name)
        text = _plain_text(str(value).strip())
        if self.kind == "id":
            if text and not re.fullmatch(r"[1-9][0-9]{0,19}", text):
                raise InvalidValue(self.name)
            return text
        if self.kind == "int":
            if not re.fullmatch(r"[0-9]{1,9}", text) or not self.low <= int(text) <= self.high:
                raise InvalidValue(self.name)
            return int(text)
        items = list(dict.fromkeys(part.strip().lower() for part in text.split(",") if part.strip()))
        if len(items) > MAX_LIST or (self.choices and not set(items) <= set(self.choices)):
            raise InvalidValue(self.name)
        if not items and not self.choices:      # an empty list of wake words is no wake word at all
            raise InvalidValue(self.name)
        return items

    def supplied(self) -> str:
        from agents.core.env_config import env_str

        return env_str(self.env).strip() if self.env else ""

    def pinned(self) -> bool:
        try:
            from agents.core.managed_scope import setting_pin

            return setting_pin(self.category, self.key) is not None
        except Exception:  # noqa: BLE001 — a view never fails on the managed layer
            return False

    def view(self) -> dict:
        value = self.supplied() or self.value()
        fixed = "env" if self.supplied() else "managed" if self.pinned() else None
        text = (", ".join(str(item) for item in value) if isinstance(value, list)
                else ("1" if value else "0") if self.kind == "bool" else str(value))
        return {"name": self.name, "label": self.label, "kind": self.kind, "secret": False,  # nosec B105 - a flag
                "applies": "now" if self.now else "restart", "set": bool(text),
                "source": fixed or (None if value == self.shipped() else "hub"), "value": text,
                "editable": fixed is None, "choices": list(self.choices)}


@dataclass(frozen=True)
class Channel:
    id: str
    label: str
    fields: tuple[Field, ...] = ()
    note: str = ""
    settings: tuple[Setting, ...] = ()
    setup: tuple[str, ...] = ()     # the steps from nothing to a channel that answers

    def field(self, name: str) -> Field | None:
        return next((f for f in self.fields if f.name == name), None)

    @property
    def switch(self) -> str:
        """The key of the channel's on/off row, in :data:`SETTING_CATEGORY`."""
        return f"{self.id}_enabled"


CHANNELS: tuple[Channel, ...] = (
    Channel("telegram", "Telegram", (
        Field("TELEGRAM_BOT_TOKEN", "Bot token (from @BotFather)", secret=True),
        Field("TELEGRAM_ALLOWED_USER_IDS", "Owner Telegram user ids", "int_list"),
        Field("TELEGRAM_PROXY", "Proxy for Telegram only (http://host:port)", "proxy", secret=True),
    ), "The bot answers the owner ids. With none set, it answers the people you approve below.", settings=(
        Setting("autonomy", "owner_chat_id", "Your own chat id: approvals and Nerva's own messages go there", "id",
                env="AUTONOMY_OWNER_CHAT_ID"),
    ), setup=(
        "In Telegram, open @BotFather, send /newbot and answer its two questions. It replies with a token.",
        "Paste the token under Bot token and save it. Press test: Nerva asks Telegram who the bot is.",
        "Press connect now. The bot starts without a restart of Nerva.",
        "Press pair a phone and open the link in Telegram, or write to the bot and approve yourself below.",
        "Your number is now in the list below. Save it as your own chat id and press connect now again: approvals "
        "then go there. Press delivery check to receive test messages.",
    )),
    Channel("web", "Browser", note="Messages that Nerva sends on its own to open browser windows. "
            "The chat in this page works without it.", settings=(
        Setting("channels", "web_detached_seconds", "Keep a reply going after its page closes, in seconds (0 to 3600)",
                "int", now=True, high=3600),
    ), setup=(
        "Turn the channel on.",
        "Press test: a message goes through the channel and back.",
    )),
    Channel("voice", "Voice", note="The microphone and the speaker of the computer Nerva runs on. "
            "A browser and a phone use their own.", settings=(
        Setting("voice", "mic_surfaces", "Who may open a microphone (host, hud, mobile). host is this computer, always "
                "listening for the wake word", "list", choices=("host", "hud", "mobile"), now=True),
        Setting("general", "wake_words", "Wake words", "list", now=True),
        Setting("voice", "local_only", "Speak only with voices on this computer", "bool", now=True),
    ), setup=(
        "Press test: Nerva says which speech programs it found, and what to install when one is missing.",
        "To talk to this computer directly, add host to who may open a microphone and save.",
        "Say the wake word. Hey Jarvis works at once; for any other word set up its model in Settings, Voice support.",
    )),
)
_BY_ID = {c.id: c for c in CHANNELS}


def channel(channel_id: str) -> Channel | None:
    return _BY_ID.get(channel_id)


def secret_names() -> frozenset[str]:
    """Every secret name a channel field may store (the integration store's allowlist)."""
    return frozenset(f.name for c in CHANNELS for f in c.fields if f.secret)


def plain_names() -> frozenset[str]:
    return frozenset(f.name for c in CHANNELS for f in c.fields if not f.secret)


# ── validation ─────────────────────────────────────────────────────────────────

def _plain_text(value: str) -> str:
    if len(value) > MAX_TEXT or any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise InvalidValue("text")
    return value


def normalise(field: Field, value: Any) -> str:
    """The environment string for *value*, or :class:`InvalidValue`."""
    if field.kind == "bool":
        if isinstance(value, bool):
            return "1" if value else "0"
        from agents.core.env_config import is_recognized_bool, truthy

        text = str(value).strip()
        if not text:
            return "0"
        if not is_recognized_bool(text):
            raise InvalidValue(field.name)
        return "1" if truthy(text) else "0"
    if not isinstance(value, (str, int)) or isinstance(value, bool):
        raise InvalidValue(field.name)
    text = _plain_text(str(value).strip())
    if field.kind == "text":
        return text
    if field.kind == "int_list":
        items = [p.strip() for p in text.split(",") if p.strip()]
        if len(items) > MAX_LIST:
            raise InvalidValue(field.name)
        if not all(re.fullmatch(r"-?[0-9]{1,20}", p) for p in items):
            raise InvalidValue(field.name)
        return ",".join(items)
    raise InvalidValue(field.name)  # pragma: no cover — every kind is handled above


# ── where a value comes from ───────────────────────────────────────────────────

def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _spellings(name: str) -> tuple[str, ...]:
    from agents.core.env_config import other_spelling

    other = other_spelling(name)
    return (name,) if other is None else (name, other)


def _raw(name: str) -> str | None:
    """One spelling's value exactly as the process holds it. This module places and
    withdraws channel values itself, so it must see each spelling on its own (not
    env_config's merged, pin-aware read) to know which ones it put there."""
    return os.environ.get(name)


def _placed_here(name: str) -> bool:
    digest = _PLACED.get(name)
    value = _raw(name)
    return digest is not None and value is not None and _digest(value) == digest


def plain_env_owned(name: str) -> bool:
    """True when the environment sets *name* (either spelling) and this module did not."""
    for spelling in _spellings(name):
        value = _raw(spelling)
        if value is not None and value.strip() and not _placed_here(spelling):
            return True
    return False


def _managed_pinned(name: str) -> bool:
    try:
        from agents.core.managed_scope import canonical_env, env_pins

        return canonical_env(name) in env_pins(strict=False)
    except Exception:  # noqa: BLE001 — a view never fails on the managed layer
        return False


def stored_plain() -> dict[str, str]:
    """The plain values the HUD stored (``channels.config``), only names this module knows."""
    from agents.core import settings_db

    try:
        raw = settings_db.get_value(SETTING_CATEGORY, SETTING_KEY, {})
    except Exception:  # noqa: BLE001 — an unreadable store shows nothing stored
        logger.warning("channels.config could not be read")
        return {}
    if not isinstance(raw, dict):
        return {}
    names = plain_names()
    return {k: str(v) for k, v in raw.items() if k in names and isinstance(v, (str, int, bool))}


def _plain_state(field: Field, stored: dict[str, str]) -> dict:
    out = field.view()
    for spelling in _spellings(field.name):
        value = _raw(spelling)
        if value is not None and value.strip():
            source = ("managed" if _managed_pinned(spelling)
                      else "hub" if _placed_here(spelling) else "env")
            return {**out, "set": True, "source": source, "value": value.strip(),
                    "editable": source == "hub"}
    if field.name in stored:      # stored, not yet in effect (the environment set it, then unset)
        return {**out, "set": True, "source": "hub", "value": stored[field.name], "editable": True}
    return {**out, "set": False, "source": None, "value": None, "editable": True}


def switched_on(channel_id: str) -> bool:
    """H151 — whether the owner lets the channel run. A new install has every channel on."""
    from agents.core import settings_db

    return bool(settings_db.get_value(SETTING_CATEGORY, _BY_ID[channel_id].switch, True))


def set_switch(channel_id: str, on: bool) -> None:
    """Keep the owner's choice for the next start. ``ManagedRefused`` when it is pinned."""
    from agents.core import owner_config, settings_db

    key = _BY_ID[channel_id].switch
    if switched_on(channel_id) is not on:
        settings_db.put_category(SETTING_CATEGORY, {key: on})
    owner_config.applied([f"{SETTING_CATEGORY}.{key}"])     # the caller starts or stops it now


def bot_token(channel_id: str) -> str:
    """What may speak for the bot now: nothing while the owner has the channel off."""
    from agents.core.env_config import env_str

    return env_str(_BY_ID[channel_id].fields[0].name).strip() if switched_on(channel_id) else ""


def _secret_state(field: Field) -> dict:
    from agents.core import integration_keys

    status = integration_keys.status(field.name)
    source = status.get("source")
    return {**field.view(), "set": bool(status.get("set")), "source": source,
            "editable": source in (None, "hub")}


def listing(running: set[str] | frozenset[str] = frozenset()) -> dict:
    """Every channel with its fields' state — never a secret's value."""
    stored = stored_plain()
    out = []
    for ch in CHANNELS:
        fields = [(_secret_state(f) if f.secret else _plain_state(f, stored)) for f in ch.fields]
        fields += [s.view() for s in ch.settings]
        changed = sorted(f.name for f in (*ch.fields, *ch.settings) if f.name in _CHANGED and not f.now)
        switch = switched_on(ch.id)
        if ch.id in running and not switch:         # turned off in Settings, which the next start reads
            changed.append(f"{SETTING_CATEGORY}.{ch.switch}")
        out.append({"id": ch.id, "label": ch.label, "note": ch.note, "setup": list(ch.setup),
                    "running": ch.id in running, "switch": switch,
                    # A channel that needs a token is not on before it has one.
                    "enabled": switch and all(f["set"] for f in fields[:1] if f["secret"]),
                    "fields": fields, "restart_required": bool(changed), "changed": changed})
    return {"channels": out, "precedence": "env", "setting": f"{SETTING_CATEGORY}.{SETTING_KEY}"}


# ── writes ─────────────────────────────────────────────────────────────────────

def _check_managed(name: str) -> None:
    from agents.core.managed_scope import check_env_write

    check_env_write(name)


def set_plain(channel_id: str, values: dict[str, Any], *, environ=None) -> dict:
    """Store plain *values* (``None`` removes one) for *channel_id* and place them in the
    environment. Validates everything first; writes nothing on any refusal. *environ*: what
    the front-door check judges instead of this process's environment (H268: the terminal
    passes what the hub's next start will have)."""
    from agents.core import settings_db

    ch = channel(channel_id)
    if ch is None:
        raise KeyError(channel_id)
    if not values:
        raise InvalidValue("values")
    rows = {s.name: s for s in ch.settings}
    planned: dict[str, str | None] = {}
    chosen: dict[str, dict[str, Any]] = {}          # category -> rows of the settings database
    for name, value in values.items():
        if name in rows:
            row = rows[name]
            if row.supplied():
                raise EnvOwned(row.env)
            chosen.setdefault(row.category, {})[row.key] = row.shipped() if value is None else row.parse(value)
            continue
        field = ch.field(name)
        if field is None or field.secret:
            raise KeyError(name)
        planned[name] = None if value is None else normalise(field, value)
    from agents.core.code_env import check_persistent_write

    for name, value in planned.items():
        if value is not None:
            check_persistent_write(name)    # H499: the shared denylist; removal is never refused
        _check_managed(name)
        if plain_env_owned(name):
            raise EnvOwned(name)
    if planned:
        front_door_check(planned, environ)
    _check_rows(chosen)
    for category, data in chosen.items():
        settings_db.put_category(category, data)
    with _LOCK:
        _CHANGED.update(name for name in values if name in rows and not rows[name].now)
        if not planned:
            return {"written": sorted(values)}
        stored = stored_plain()
        merged = dict(stored)
        for name, value in planned.items():
            if value is None:
                merged.pop(name, None)
            else:
                merged[name] = value
        settings_db.put_category(SETTING_CATEGORY, {SETTING_KEY: merged})
        for name, value in planned.items():
            field = ch.field(name)
            if value is None:
                if _placed_here(name):
                    os.environ.pop(name, None)
                _PLACED.pop(name, None)
            else:
                os.environ[name] = value
                _PLACED[name] = _digest(value)
            if field is not None and not field.now:
                _CHANGED.add(name)
    return {"written": sorted(values)}


def _check_rows(chosen: dict[str, dict[str, Any]]) -> None:
    """Refuse the whole write before any of it is stored: a value the settings database would
    not take, or a row the administrator pinned."""
    from agents.core import managed_scope, settings_db

    for category, data in chosen.items():
        for key, value in data.items():
            if settings_db.validate_category(category, {key: value}):
                raise InvalidValue(f"{category}.{key}")
        managed_scope.split_setting_write(category, data)


def _check_proxy(value: str) -> None:
    """H101 — refuse an address the channel could not use before it is stored. A reference to
    a stored secret is checked where it is read (``channels/transport.py``)."""
    from agents.core.channels.transport import InvalidProxy, check_proxy
    from agents.core.env_config import names_secret
    from agents.core.integration_keys import InvalidKey

    if names_secret(str(value or "")):
        return
    try:
        check_proxy(value)
    except InvalidProxy as exc:
        raise InvalidKey(str(exc)) from None


def set_secret(channel_id: str, name: str, value: str, *, environ=None) -> dict:
    """Store a channel secret through the integration-key store (encrypted, never echoed)."""
    from agents.core import integration_keys

    ch = channel(channel_id)
    field = ch.field(name) if ch is not None else None
    if field is None or not field.secret:
        raise KeyError(name)
    if field.kind == "proxy":
        _check_proxy(value)
    front_door_check({name: str(value)} if isinstance(value, str) and value.strip() else {name: None}, environ)
    try:
        integration_keys.set_key(name, value, allowed=secret_names(), owner=f"channel.{channel_id}")
    except integration_keys.EnvManaged:
        raise EnvOwned(name) from None
    if not field.now:
        _CHANGED.add(name)
    state = integration_keys.status(name)
    return {"name": name, "set": bool(state.get("set")), "source": state.get("source")}


def clear_secret(channel_id: str, name: str, *, environ=None) -> dict:
    from agents.core import integration_keys

    ch = channel(channel_id)
    field = ch.field(name) if ch is not None else None
    if field is None or not field.secret:
        raise KeyError(name)
    front_door_check({name: None}, environ)
    try:
        integration_keys.clear_key(name, allowed=secret_names())
    except integration_keys.EnvManaged:
        raise EnvOwned(name) from None
    if not field.now:
        _CHANGED.add(name)
    state = integration_keys.status(name)
    return {"name": name, "set": bool(state.get("set")), "source": state.get("source")}


# ── a channel started without a restart (H017) ─────────────────────────────────

def in_effect(channel_id: str) -> dict[str, str]:
    """What each of the channel's variables holds now, as digests, to compare later."""
    from agents.core.env_config import env_str

    ch = channel(channel_id)
    if ch is None:
        return {}
    return {**{f.name: _digest(env_str(f.name)) for f in ch.fields},
            **{s.name: _digest(json.dumps(s.supplied() or s.value())) for s in ch.settings}}


def mark_applied(channel_id: str, started_with: dict[str, str]) -> None:
    """The channel was started with *started_with* (:func:`in_effect` read before the start):
    what still holds that value waits for nothing. One written meanwhile keeps waiting."""
    from agents.core import owner_config

    now = in_effect(channel_id)
    used = [name for name, value in started_with.items() if now.get(name) == value]
    with _LOCK:
        _CHANGED.difference_update(used)
    owner_config.applied(used)


# ── start ──────────────────────────────────────────────────────────────────────

def apply_stored() -> list[str]:
    """Place every stored plain value whose name the environment left unset (``.env`` and
    the administrator's pins win). Called at start right after the integration keys, before
    the channels are wired. Returns the names applied."""
    from agents.core.code_env import persistent_write_refusal

    stored = stored_plain()
    applied = []
    with _LOCK:
        for name, value in stored.items():
            field = next((f for c in CHANNELS for f in c.fields if f.name == name), None)
            if field is None or field.secret or plain_env_owned(name) or _managed_pinned(name):
                continue
            if persistent_write_refusal(name) is not None:
                # H499: a value stored all the same (an older build, a hand-edited database)
                logger.warning("the stored channel setting %s is not applied: the name is on the "
                               "environment-write denylist", name)
                continue
            try:
                value = normalise(field, value)
            except InvalidValue:
                logger.warning("the stored channel setting %s is not valid; skipped", name)
                continue
            os.environ[name] = value
            _PLACED[name] = _digest(value)
            applied.append(name)
    return applied


def sync_stored() -> None:
    """H268 — bring the environment to the plain values stored now (another process may have
    written them): a removed or changed one is taken out, then :func:`apply_stored` places
    what is stored. The channels themselves are wired at start, so a change still waits for
    a restart (``_CHANGED``)."""
    before = {name: _raw(name) for name in plain_names()}
    stored = stored_plain()
    with _LOCK:
        for name in list(_PLACED):
            if _placed_here(name) and _digest(stored.get(name, "")) != _PLACED[name]:
                os.environ.pop(name, None)
                _PLACED.pop(name, None)
    apply_stored()
    for channel_row in CHANNELS:
        for item in channel_row.fields:
            if not item.secret and not item.now and _raw(item.name) != before[item.name]:
                _CHANGED.add(item.name)


def placed_here(name: str) -> bool:
    """True when the value now in the environment under *name* is one this module put there."""
    return _placed_here(name)


def reset_for_tests() -> None:
    with _LOCK:
        for name in list(_PLACED):
            if _placed_here(name):
                os.environ.pop(name, None)
        _PLACED.clear()
        _CHANGED.clear()


__all__ = ["CHANNELS", "EnvOwned", "InvalidValue", "apply_stored", "bot_token", "channel", "clear_secret",
           "in_effect", "listing", "mark_applied", "normalise", "placed_here", "plain_names", "secret_names", "set_plain", "set_secret", "set_switch",
           "stored_plain", "switched_on", "sync_stored"]
