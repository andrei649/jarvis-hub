"""H272 — ``{{secret:NAME}}``: a configuration value that names a stored secret.

The hub's encrypted store (the Secrets panel, ``POST /api/secrets/broker``) holds the value;
the configuration holds a reference to it. One grammar and one resolver for both places the
hub is configured from::

    OPENAI_API_KEY={{secret:openai}}            .env, the process or the managed environment
    plugins.tuya_secret = {{secret:tuya}}       a credential setting (settings_db)

An MCP server keeps its own form, a name in ``secret_env`` or ``${NAME}`` in
``secret_headers``, answered at each start from entries that belong to that server only.

The rules, the same in both places:

* **Resolved at use.** A reader asks for the value when it needs it (``env_config``'s getters,
  ``settings_db.get_value``); nothing copies it into ``os.environ``, the settings database, a
  view, an export or a log. A rotated value is what the next read gets, and a deleted one is
  gone from the next read. :class:`Configured` does the same for an object that keeps the key
  it was built with; the model router and the Telegram bot are rebuilt (``secret_sources.hub``).
* **Absent is unset, never the text.** A reference to a name the store does not hold, one that
  cannot be decrypted and one that is mistyped read as "not set", with one warning naming the
  variable. The text of a reference is never sent to a provider as if it were the key.
* **Only where a credential belongs.** A variable named like a credential
  (``env_provenance.masked``) and a declared credential setting. Anywhere else a reference is
  refused, because an address, a flag or a prompt is shown on screens a secret must not reach.
* **Two kinds of the hub's own keys.** One that opens or proves the hub's own files
  (:data:`KEPT_OUTSIDE`) may not be a reference: it is needed before, or without, the store that
  would hold it. One that lets a caller in (:data:`DOORS`) reads, when its secret is gone, as a
  random value nobody has: revoking the hub's admin secret must close the door, not remove it.
  The hub does not start while either kind names a secret it cannot use.

What a reference here is *not*: the approval path. ``SecretBroker.inject`` still needs an approval
(and a share, for a guest) before a value goes into an action an agent wrote. A reference in the
configuration was written by the owner, and the consumers it reaches keep their own gates
(``credential_scope``: ``provider:``, ``web_search:`` …), exactly as when ``.env`` held the
value itself.

A name the owner mapped to an external source (H254: ``nerva secrets``) has that one home here
too: it is answered by the source, with its stored token, and a copy in the store is not used.
A source is a program or a request that can take seconds, so a read on the event loop never
waits for one: it gets the last answer until that ends (:data:`EXTERNAL_LEASE_S`, or the end the
source or the owner set), while a thread asks again.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
import secrets as _random
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

from . import env_config
from .env_config import names_secret

logger = logging.getLogger("jarvis.config")

#: The grammar the secret broker resolves (``security.secret_broker`` uses this same object).
HANDLE = re.compile(r"\{\{\s*secret:([A-Za-z0-9_.\-]+)\s*\}\}")

#: How soon an external source is asked again, and how long its answer may be used meanwhile.
EXTERNAL_TTL_S = 60.0
EXTERNAL_ABSENT_TTL_S = 30.0
EXTERNAL_LEASE_S = 120.0

#: The hub's own keys that may not be a reference (``JARVIS_`` names).
KEPT_OUTSIDE = {
    "JARVIS_SECRET_KEY": "it opens the store the reference would be read from",  # nosec B105 - why, not a value
    "JARVIS_BACKUP_KEY": "it opens a backup when that store is lost",
    "JARVIS_AUDIT_KEY": "it proves the audit log was not rewritten, so it must not be kept beside it",
    "JARVIS_TOKEN_KEY": "without it the saved sign-ins would be encrypted with another key, silently",  # nosec B105 - why, not a value
}
#: The hub's own keys a caller or a file is checked against.
DOORS = frozenset({"JARVIS_ADMIN_TOKEN", "JARVIS_USER_TOKEN", "JARVIS_A2A_KEY", "JARVIS_SKILL_SIGNING_KEY",
                   "JARVIS_ROOM_FENCING_SECRET", "JARVIS_HERMES_BRIDGE_TOKEN"})
_NOBODY_HAS = _random.token_urlsafe(48)

NOT_CREDENTIAL = "a secret may be named only by a variable that holds a credential"
#: Why a store that is read as it is (a key pool, an MCP server's or a skill's own secrets) refuses one.
HOLDS_THE_VALUE = "this place keeps the value itself, encrypted: give it that, not the name of a stored secret"


@dataclass(frozen=True)
class _Answer:
    asked: str                 # what the source was asked for: it changes with the mapping
    value: str | None = field(repr=False)
    at: float                  # monotonic
    ends: float


_lock = threading.Lock()
_warned: set[tuple[str, str]] = set()
_brokers: dict[tuple[str, str], Any] = {}
#: (store path, name) -> the external source's last answer. Process memory only.
_external: dict[tuple[str, str], _Answer] = {}
_asking: set[tuple[str, str]] = set()
_look = threading.Lock()
_held: dict[str, str | None] = {}       # variable -> its value at the last look (moved)


def names(text: object) -> list[str]:
    """The secrets *text* names, each once, in order. Never a value."""
    return list(dict.fromkeys(HANDLE.findall(text))) if isinstance(text, str) else []


def is_reference(value: object) -> bool:
    """*value* is nothing but references: it says where a value is and holds none itself, so a
    view and an export may show it as written."""
    return isinstance(value, str) and HANDLE.search(value) is not None and not HANDLE.sub("", value).strip()


# ── the store ─────────────────────────────────────────────────────────────────

def _store_path():
    from .paths import data_path

    return data_path("security", "secrets.enc")


def _broker():
    """The running hub's secret broker when it reads this data root's store, else one of our
    own over that file (a start, the CLI, a script). None when there is no store: looking for
    a value must not create one."""
    from .app_state import get_orch

    path = _store_path()
    live = getattr(get_orch(), "secret_broker", None)
    store = getattr(live, "_store", None)
    if store is not None and str(getattr(store, "path", path)) == str(path):
        return live
    if not path.exists():
        return None
    # A passphrase is stretched for 0.1 s when a store is opened, so one per file and key.
    key = (str(path), hashlib.sha256(os.environ.get("JARVIS_SECRET_KEY", "").encode()).hexdigest())
    with _lock:
        held = _brokers.get(key)
    if held is None:
        from .secrets import SecretStore
        from .security.secret_broker import SecretBroker
        from .security.secret_sources import ExternalSecretSources

        store = SecretStore(path=path)
        held = SecretBroker(store, sources=ExternalSecretSources(store))
        with _lock:
            _brokers.clear()
            _brokers[key] = held
    return held


def _on_event_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


def _ask_external(sources, key: tuple[str, str], provider: str | None, asked: str) -> str | None:
    """Ask the source now. One that cannot be reached leaves the last answer until it ends;
    any other answer replaces it."""
    from .security.secret_sources.base import UNREACHABLE

    name, now, value, ends = key[1], time.monotonic(), None, EXTERNAL_LEASE_S
    try:
        if provider is None:                    # the bulk source, for a name nothing maps
            value = sources.resolve(name, background=True)
        elif (answer := sources.resolve_names({name}).get(name)) is not None:
            value = answer.value
            ends = min(ends, answer.expires_in if answer.expires_in is not None else ends)
            with _lock:
                old = _external.get(key)
            if value is None and old is not None and old.asked == asked and answer.error in UNREACHABLE:
                value, ends = old.value, old.ends - now
    except Exception as exc:  # noqa: BLE001 — an outside helper that fails has no value to give
        logger.warning("an external source could not be asked for a configured value (%s)", type(exc).__name__)
    now = time.monotonic()
    if ends <= 0:
        value = None
    with _lock:
        _external[key] = _Answer(asked, value, now, now + ends)
        _asking.discard(key)
    return value


def _external_value(sources, name: str, provider: str | None) -> str | None:
    """*name* from the source *provider* maps it to (None: the bulk one), without waiting for
    it on the event loop."""
    if provider is not None and sources.reference_state(provider, name)[0] is not None:
        return None                             # revoked or past its end date: known without asking
    asked = sources.claim_signature(provider or "bitwarden", name)
    key = (str(_store_path()), name)
    with _lock:
        seen = _external.get(key)
    if seen is not None and seen.asked != asked:
        seen = None
    now = time.monotonic()
    live = seen.value if seen is not None and now < seen.ends else None
    fresh = EXTERNAL_TTL_S if live is not None else EXTERNAL_ABSENT_TTL_S
    if seen is not None and now - seen.at < fresh and (live is not None or seen.value is None):
        return live
    if not _on_event_loop():
        return _ask_external(sources, key, provider, asked)
    with _lock:
        ask = key not in _asking
        _asking.add(key)
    if ask:
        threading.Thread(target=_ask_external, args=(sources, key, provider, asked), daemon=True,
                         name="config-external-value").start()
    return live


def _stored(broker, name: str) -> str | None:
    if broker.internal(name):
        return None
    sources = broker.sources
    if sources is not None and (provider := next(iter(sources.claimants(name)), None)) is not None:
        from .security.secret_sources.leases import LEASES

        claimed, value = LEASES.read(name)      # a provider key's lease, kept by the running hub
        return value if claimed else _external_value(sources, name, provider)
    value = broker.configured_value(name)
    if value is None and sources is not None and sources.configuration("bitwarden").get("enabled"):
        value = _external_value(sources, name, None)
    return value


def value_of(name: str) -> str | None:
    """The value of the stored secret *name* now, or None. For the hub's own configuration."""
    try:
        broker = _broker()
        return (_stored(broker, name) or None) if broker is not None else None
    except Exception as exc:  # noqa: BLE001 — an unreadable store holds nothing usable
        mark = ("", name + type(exc).__name__)
        if mark not in _warned:
            _warned.add(mark)
            logger.warning("a configured value could not be read from the hub's store (%s)", type(exc).__name__)
        return None


def resolve(text: str) -> str | None:
    """*text* with every reference replaced by its value now. None when one of them has no value
    or is mistyped (``{{secret:my key}}``). One pass: what a secret holds is never read as a
    reference again."""
    if not names_secret(text):
        return text
    if names_secret(HANDLE.sub("", text)):
        return None
    found: dict[str, str] = {}
    for name in names(text):
        value = value_of(name)
        if value is None:
            return None
        found[name] = value
    return HANDLE.sub(lambda match: found[match.group(1)], text)


# ── environment variables ─────────────────────────────────────────────────────

def _canonical(name: str) -> str:
    from .env_alias import canonical

    return canonical(name)


def _held_somewhere(name: str) -> bool:
    """Whether the store holds *name* or an external source may answer it; asks no source."""
    try:
        broker = _broker()
        if broker is None:
            return False
        sources = broker.sources
        return broker.configured_value(name) is not None or (sources is not None and (
            sources.claims(name) or bool(sources.configuration("bitwarden").get("enabled"))))
    except Exception as exc:  # noqa: BLE001 — a store that cannot be read supplies nothing
        logger.debug("the hub's store cannot be read (%s)", type(exc).__name__)
        return False


def problem(name: str, value: object, *, ask: bool = True) -> str | None:
    """Why the reference in the variable *name* cannot be used, without saying any of its value;
    None when it can (or *value* names no secret). With *ask* False no external source is
    asked: one that may answer the name is enough (a write, on the event loop)."""
    if not names_secret(value):
        return None
    from .env_provenance import masked

    key = _canonical(name)
    if key in KEPT_OUTSIDE:
        return f"it may not name a stored secret: {KEPT_OUTSIDE[key]}"
    if not masked(key):
        return NOT_CREDENTIAL
    return problem_of(str(value), ask=ask)


def malformed(text: str) -> str | None:
    """Why the reference in *text* can never be read, or None. Asks no store."""
    from .security.secret_broker import SecretBroker

    if names_secret(HANDLE.sub("", text)):
        return "a stored secret is written as {{secret:NAME}} (letters, digits, '_', '-' and '.')"
    own = [name for name in names(text) if SecretBroker.internal(name)]
    if own:
        return f"{', '.join(own)} is one of the hub's own entries, which nothing else may name"
    return None


def problem_of(text: str, *, ask: bool = True) -> str | None:
    """:func:`malformed`, or which secret *text* names has no value now."""
    if why := malformed(text):
        return why
    absent = [name for name in names(text) if not (value_of(name) if ask else _held_somewhere(name))]
    return f"the hub's secret store has no readable value for {', '.join(absent)}" if absent else None


def resolve_env(name: str, value: str) -> str | None:
    """What the variable *name*, whose raw value names a secret, is in use (``env_config``)."""
    from .env_provenance import masked

    key = _canonical(name)
    found = None
    if key not in KEPT_OUTSIDE and masked(key):
        found = resolve(value)
    mark = (key, value)
    if found is not None:
        _warned.discard(mark)
        return found
    if mark not in _warned:
        _warned.add(mark)
        logger.warning("%s is read as not set: %s", key, problem(name, value) or "it could not be read")
    return _NOBODY_HAS if key in DOORS else None


def resolve_setting(setting: str, text: str, expand) -> str:
    """The text of the credential setting *setting* in use: each reference replaced by its
    value now, and *expand* (``${NAME}``, H255) applied to what stands between them, so
    neither reads the other's result as a reference. Blank, with one warning, when a secret
    has no value or a reference is mistyped."""
    parts = HANDLE.split(text)                  # text, name, text, name, … text
    values = [value_of(name) for name in parts[1::2]]
    mark = (setting, text)
    if None in values or any(names_secret(part) for part in parts[::2]):
        if mark not in _warned:
            _warned.add(mark)
            logger.warning("setting %s is read as not set: %s", setting, problem_of(text) or "it could not be read")
        return ""
    _warned.discard(mark)
    return "".join(values[at // 2] if at % 2 else expand(part) for at, part in enumerate(parts))


def reference_in_env(name: str) -> str | None:
    """The reference(s) the variable *name* holds, as written, or None when it holds a value."""
    raw = env_config._read_raw(name)
    return raw if names_secret(raw) else None


def environment_names() -> dict[str, list[str]]:
    """``{variable: [secrets it names]}`` for the environment in effect. Names only."""
    out = {}
    for name in list(os.environ):
        raw = env_config._read_raw(name)
        if names_secret(raw):
            out[_canonical(name)] = names(raw)
    return out


def moved() -> dict[str, tuple[str | None, str | None]]:
    """``{variable: (the value it had, the value it has)}`` for each variable that named a
    secret at the last look, or names one now, and reads differently: the secret was stored,
    rotated, revoked or ended, by this process or another. For ``secret_sources.hub``, which
    brings what was built with the old value to the new one. Never log the result."""
    with _look:
        now = {name: env_config.env_str(name).strip() or None
               for name in {*environment_names(), *_held}}
        changed = {name: (_held.get(name), value) for name, value in now.items() if _held.get(name) != value}
        named = environment_names()
        _held.clear()
        _held.update({name: value for name, value in now.items() if name in named})
    return changed


def hub_problems() -> dict[str, str]:
    """``{variable: why}`` for each key in :data:`DOORS` and :data:`KEPT_OUTSIDE` whose reference
    cannot be used. The hub does not start on one: it would be open, or write files under
    another key. A provider's key that is missing only leaves that provider off."""
    if _on_event_loop():                        # a start inside the loop still waits for a source
        with ThreadPoolExecutor(1) as pool:
            return pool.submit(hub_problems).result()
    out = {}
    for name in environment_names():
        if (name in DOORS or name in KEPT_OUTSIDE) and (why := problem(name, env_config._read_raw(name))):
            out[name] = why
    return out


# ── an object built with a key ────────────────────────────────────────────────

_FOLLOWS = object()


class Configured:
    """A class attribute for a key the object is given when it is built::

        class N8NPlugin:
            api_key = Configured(env="N8N_API_KEY")

    Assigned the value its configuration's reference stands for, it keeps no copy and reads the
    configuration on every use, so a rotated or deleted secret counts from the next request.
    Assigned nothing (the secret had no value yet) it follows the configuration too. Assigned
    anything else (a plain key, a refreshed OAuth token), it is an ordinary attribute."""

    def __init__(self, *, env: str = "", setting: str = "") -> None:
        self._env, self._setting = env, setting
        self._name = ""

    def __set_name__(self, owner, name: str) -> None:
        self._name = name

    def _refers(self) -> bool:
        if self._env:
            return reference_in_env(self._env) is not None
        from .settings_db import names_reference

        return names_reference(*self._setting.split(".", 1))

    def _now(self) -> str:
        if self._env:
            return env_config.env_str(self._env).strip()
        from .settings_db import get_value

        return str(get_value(*self._setting.split(".", 1), "") or "").strip()

    def __set__(self, obj, value) -> None:
        given = str(value or "").strip()
        if self._refers() and (not given or given == self._now()):
            value = _FOLLOWS
        obj.__dict__[self._name] = value

    def __get__(self, obj, owner=None):
        if obj is None:
            return self
        try:
            value = obj.__dict__[self._name]
        except KeyError:
            raise AttributeError(self._name) from None
        return self._now() if value is _FOLLOWS else value


def reset() -> None:
    """Forget the warnings given, the stores opened and the outside answers (tests)."""
    with _lock:
        _warned.clear()
        _brokers.clear()
        _external.clear()
        _asking.clear()
        _held.clear()


__all__ = ["Configured", "DOORS", "HANDLE", "HOLDS_THE_VALUE", "KEPT_OUTSIDE", "environment_names", "hub_problems",
           "is_reference", "malformed", "moved", "names", "problem", "problem_of", "reference_in_env", "reset",
           "resolve", "resolve_env", "resolve_setting", "value_of"]
