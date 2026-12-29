"""integration_keys.py — keys and choices the owner sets in the HUD's Integrations panel.

Before this, turning on a search backend or a model provider meant editing ``.env`` and
restarting. The Integrations panel (``routers/integrations_setup.py``) stores the same
values here instead:

* **Where.** In the hub's encrypted secret store (``agents.core.secrets.SecretStore``,
  ``<data>/security/secrets.enc``, Fernet with the store's own key or
  ``JARVIS_SECRET_KEY``), under the reserved prefix ``integration.``. The secret broker
  treats that prefix as internal: it never lists the names, never resolves a
  ``{{secret:…}}`` handle to one and never deletes one; it still redacts their values.
  Nothing is written to ``.env``, to the settings database or to the browser.
* **How it takes effect.** A stored value is placed in the hub's process environment
  under its own name (``EXA_API_KEY``, ``DEEPSEEK_API_KEY`` …), exactly where a ``.env``
  key lands when the hub loads it. Every reader already goes through
  ``env_config.env_str`` at call time (the search providers' ``configured()`` checks, the
  adopted profiles' ``auth_key``, the router's ``detect()``), so the value is in effect
  for the next read, without a restart. The names are all on ``code_env``'s managed list
  (or are native keys a skill cannot be granted either), so the sandbox child
  environment never receives them.
* **Choices.** Two non-secret choices are kept the same way: the search backend
  (``JARVIS_WEB_BACKEND``) and the video provider (``JARVIS_VIDEO_PROVIDER``, G19), each
  applied at start only with a value the panel offers.
* **Names that are never stored (H499).** :func:`set_key` and :func:`set_choice` refuse a
  name on ``code_env``'s denylist for persistent environment writes (loader, interpreter,
  shell, launched-program, proxy and package-source variables, and the hub's own
  configuration other than the two choices above) before anything is stored or placed;
  :func:`apply_stored` skips one already in the store. Taking a stored value out is never
  refused.
* **``.env`` wins.** A name the environment already sets (the process environment or a
  ``.env`` file, under either spelling for a ``JARVIS_``/``NERVA_`` name) belongs to it:
  the panel shows it as "set in .env" and refuses to overwrite or remove it there. At
  start, :func:`apply_stored` fills only names the environment left unset, after the
  ``.env`` files are loaded, so a key in ``.env`` keeps winning across restarts.

* **An external secret source wins over both (H254).** A name the owner bound to a
  password manager or vault (``nerva secrets``) is read from there alone: a stored copy
  is not placed, storing a new one is refused, and :func:`status` says ``external``.

* **Account tokens (H268).** :data:`OWNER_KEYS` are access tokens of a connected account
  (Google, Spotify) given by hand, which no panel row carries. They are kept the same way
  and set through the one owner edit path (``owner_config``); their readers take them once,
  at start.

Values never leave this module except into the process environment: :func:`status`
answers whether a name is set, by whom, and at most the value's last four characters.
"""

from __future__ import annotations

import hashlib
import logging
import os
import threading
from pathlib import Path

from agents.core.env_config import env_str, names_secret

logger = logging.getLogger("jarvis.integration_keys")

#: The secret-store namespace (the secret broker keeps it internal).
PREFIX = "integration."
KEY_PREFIX = PREFIX + "key."
CHOICE_PREFIX = PREFIX + "choice."
OWNER_PREFIX = PREFIX + "owner."
#: H382: the address the key of a local model server was given for (``llm.local_keys``).
ORIGIN_PREFIX = PREFIX + "origin."
#: The longest key the panel takes (a real key is far shorter).
MAX_VALUE = 4096
#: A value shorter than this shows no characters at all, only "set".
HINT_MIN_LENGTH = 20

#: H268 — a connected account's tokens: what each one is. Read once, at start
#: (``PluginManager.build``), right after :func:`apply_stored`. The owner's own app at that
#: account is the panel's (``integrations_catalog.ACCOUNT_APPS``).
OWNER_KEYS: dict[str, str] = {
    "GMAIL_ACCESS_TOKEN": "Gmail access token (else the one the Google sign-in stores)",  # nosec B105 - what it is, not a value
    "GOOGLE_CALENDAR_TOKEN": "Google Calendar access token (else the one the Google sign-in stores)",  # nosec B105 - what it is, not a value
    "SPOTIFY_ACCESS_TOKEN": "Spotify access token (else the one the Spotify sign-in stores)",  # nosec B105 - what it is, not a value
    "SPOTIFY_REFRESH_TOKEN": "Spotify refresh token (else the one the Spotify sign-in stores)",  # nosec B105 - what it is, not a value
}

_LOCK = threading.Lock()
#: name -> sha256 of the value this module placed in os.environ (never the value).
_PLACED: dict[str, str] = {}
#: name -> the address the placed key of a local model server belongs to (H382).
_ORIGINS: dict[str, str] = {}


class EnvManaged(Exception):
    """The environment (process or ``.env``) sets this name: it is edited there."""


class InvalidKey(ValueError):
    """A value that cannot be a key. The text says why and never holds any of the value."""


class ExternalManaged(EnvManaged):
    """The name is bound to an external secret source (H254): a copy here would not be read."""


class UnknownName(KeyError):
    """A name the Integrations panel does not manage."""


def _refuse_managed(name: str) -> None:
    """G1 — raise ``managed_scope.ManagedRefused`` when the administrator pinned *name*
    (or no configuration write may happen now: managed mode, an unreadable managed file)."""
    from agents.core.managed_scope import check_env_write

    check_env_write(name)


def _refuse_denied(name: str) -> None:
    """H499 — raise ``code_env.EnvWriteRefused`` (a ``ValueError`` naming the variable, never
    the value) when *name* is on the shared denylist for persistent environment writes. A
    value stored here lands in the hub's own environment, so the caller's allowlist (built
    from provider profiles and catalog data) is not the last word on what may be stored."""
    from agents.core.code_env import check_persistent_write

    check_persistent_write(name)


def admin_managed(name: str) -> bool:
    """G1 — True when the administrator's managed ``.env`` pins *name* (either spelling)."""
    try:
        from agents.core.managed_scope import canonical_env, env_pins

        return canonical_env(name) in env_pins(strict=False)
    except Exception:  # noqa: BLE001 — a view: never fail on the managed layer
        return False


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _store_path() -> Path:
    from agents.core.paths import data_path

    return Path(data_path("security", "secrets.enc"))


def _store():
    from agents.core.secrets import SecretStore

    return SecretStore(path=_store_path())


def _spellings(name: str) -> tuple[str, ...]:
    from agents.core.env_config import other_spelling

    other = other_spelling(name)
    return (name,) if other is None else (name, other)


def placed_here(name: str) -> bool:
    """True when the value now in the environment under *name* is the one this module put there."""
    digest = _PLACED.get(name)
    value = os.environ.get(name)
    return digest is not None and value is not None and _digest(value) == digest


def env_owned(name: str) -> bool:
    """True when the environment sets *name* (either spelling) and this module did not."""
    for spelling in _spellings(name):
        value = os.environ.get(spelling)
        if value is not None and value.strip() and not placed_here(spelling):
            return True
    return False


def externally_bound(name: str) -> bool:
    """H254 — whether the running hub reads *name* from an external secret source only."""
    from agents.core.security.secret_sources.leases import LEASES

    return LEASES.bound(name)


def withdraw_bound() -> None:
    """Take the stored copies of externally bound names out of the environment. The copies
    stay in the store (the owner sees them as conflicts) and are not read."""
    with _LOCK:
        for name in [n for n in _PLACED if externally_bound(n)]:
            _unplace(name)


def _place(name: str, value: str) -> None:
    os.environ[name] = value
    _PLACED[name] = _digest(value)


def _unplace(name: str) -> None:
    if placed_here(name):
        os.environ.pop(name, None)
    _PLACED.pop(name, None)
    _ORIGINS.pop(name, None)


def given_for(name: str) -> str:
    """H382 — the address the stored key *name* was given for, "" when that is not known."""
    return _ORIGINS.get(name, "")


def _origin_now(name: str, value: str, *, from_env: bool = False, address: str = "") -> dict[str, str]:
    """The store entry that ties the key of a local model server to its address now ({} for any
    other key). :class:`InvalidKey` when a key may not be sent to that address."""
    from agents.core.llm import local_keys

    if not (server := local_keys.server_of(name)):
        return {}
    if " " in value:
        raise InvalidKey("the key of a local model server has no spaces in it")
    address = address or (local_keys.given_for(server) if from_env else local_keys.current_address(server))
    if why := local_keys.unsafe_reason(address):
        raise InvalidKey(f"the key cannot be used with {local_keys.LABELS[server]}: {why}")
    return {ORIGIN_PREFIX + name: local_keys.origin_of(address)}


def _check(name: str, allowed: frozenset[str] | None) -> None:
    if allowed is not None and name not in allowed:
        raise UnknownName(name)


def _refuse_undeclared(name: str, *, choice: bool = False) -> None:
    """H270 — the writer's own allowlist: raise ``UnknownName`` unless *name* is one the start
    would apply (:func:`_allowed_names`: the Integrations panel's key names and the Channels
    panel's secrets, or the panel's two choices). A caller's allowlist only narrows it, so no
    caller can store, and place in the hub's environment, a name nothing declares."""
    keys, choices = _allowed_names()
    if name not in (choices if choice else keys):
        raise UnknownName(name)


# ── keys ─────────────────────────────────────────────────────────────────────────

#
# Each stored key records which panel entries it was typed for (``integration.owner.<NAME>``,
# a comma list of entry ids, not secret). A key name several providers read
# (``DASHSCOPE_API_KEY`` …) is one value; the owners list says who vouched for it, so a
# sibling never shows it as its own and removing it for one entry leaves the others' key.

def _owners_name(name: str) -> str:
    return OWNER_PREFIX + name


def owners(name: str) -> list[str]:
    """The panel entries the stored key *name* was set for (``[]`` when none / no store)."""
    if not _store_path().exists():
        return []
    try:
        raw = _store().get(_owners_name(name)) or ""
    except Exception:  # noqa: BLE001
        return []
    return [part for part in raw.split(",") if part]


def stored_copy(name: str) -> bool:
    """True when the store holds a key for *name* (whoever is in effect)."""
    if not _store_path().exists():
        return False
    try:
        return (KEY_PREFIX + name) in _store()
    except Exception:  # noqa: BLE001
        return False


def clean_key(value: str) -> str:
    """*value* as it would be stored, or :class:`InvalidKey` (its text holds no part of it)."""
    value = str(value or "").strip()
    if not value or len(value) > MAX_VALUE or any(ch in value for ch in "\r\n\x00"):
        raise InvalidKey("a key is one line of at most 4096 characters")
    if not all(32 <= ord(ch) <= 126 for ch in value):
        # A pasted ellipsis or curly quote: no request header can carry it (H008).
        raise InvalidKey("the key contains a character that no key has; copy it again, whole and without quotes")
    return value


def set_key(name: str, value: str, *, allowed: frozenset[str] | None = None, owner: str = "",
            keep_owners: bool = False, address: str = "") -> dict:
    """Store *value* for key *name* (encrypted) and put it in effect now. *owner* is the
    panel entry it was typed for; *keep_owners* keeps the entries that already vouched for
    the same key (the owner confirmed it is the same key), else they are replaced. *address*
    is the one a local model server's key is for (H382), when it is not the one this process
    reads."""
    _refuse_denied(name)                # H499: first, whatever the caller's allowlist says
    _check(name, allowed)
    _refuse_undeclared(name)            # H270: and only a declared name, whoever calls
    _refuse_managed(name)
    value = clean_key(value)
    if names_secret(value):             # H272: a reference that would read as unset is not stored
        from agents.core.secret_refs import problem

        if why := problem(name, value, ask=False):
            raise InvalidKey(why)
    with _LOCK:
        if externally_bound(name):
            raise ExternalManaged(name)
        if env_owned(name):
            raise EnvManaged(name)
        before = owners(name) if keep_owners else []
        origin = _origin_now(name, value, address=address)
        store = _store()
        store.update({KEY_PREFIX + name: value, **origin}, ())      # one write: never a key without its address
        if owner:
            store.set(_owners_name(name), ",".join(dict.fromkeys([*before, owner])))
        _place(name, value)
        if origin:
            _ORIGINS[name] = origin[ORIGIN_PREFIX + name]
    return status(name)


def keep_copy(name: str, value: str, vouched: list[str]) -> None:
    """H187 — store the *value* that ``.env`` supplies for key *name* as well, for the entries *vouched*, and read
    it back from the file. Nothing is put in effect here: the caller takes the line out of ``.env`` next."""
    _refuse_denied(name)
    _refuse_undeclared(name)
    _refuse_managed(name)
    value = clean_key(value)
    with _LOCK:
        if externally_bound(name):
            raise ExternalManaged(name)
        _store().update({KEY_PREFIX + name: value, _owners_name(name): ",".join(vouched),
                         **_origin_now(name, value, from_env=True)}, ())
        if _store().get(KEY_PREFIX + name) != value:
            raise OSError("the stored key does not read back as it was given")


def release_key(name: str, owner: str, *, allowed: frozenset[str] | None = None) -> dict:
    """Take entry *owner*'s claim off key *name*. The stored key goes only when no other
    entry vouched for it; it leaves the environment only if this module put it there (a
    ``.env`` value stays). ``{"removed", "kept_for", "env"}``."""
    _check(name, allowed)
    _refuse_managed(name)
    with _LOCK:
        others = [o for o in owners(name) if o != owner]
        if others:
            _store().set(_owners_name(name), ",".join(others))
            return {"removed": False, "kept_for": others, "env": env_owned(name)}
        if _store_path().exists():
            store = _store()
            store.delete(KEY_PREFIX + name)
            store.delete(_owners_name(name))
            store.delete(ORIGIN_PREFIX + name)
        env = env_owned(name)
        if not env:
            _unplace(name)
        return {"removed": True, "kept_for": [], "env": env}


def clear_key(name: str, *, allowed: frozenset[str] | None = None) -> dict:
    """Remove the stored key *name* entirely and take it out of effect now."""
    _check(name, allowed)
    _refuse_managed(name)
    with _LOCK:
        if env_owned(name):
            raise EnvManaged(name)
        if _store_path().exists():
            store = _store()
            store.delete(KEY_PREFIX + name)
            store.delete(_owners_name(name))
            store.delete(ORIGIN_PREFIX + name)
        _unplace(name)
    return status(name)


def status(name: str) -> dict:
    """``{"set", "source", "hint"}`` for *name*: source ``env`` (.env or the process),
    ``hub`` (stored here), or None; ``hint`` is ``…`` and the last four characters of a
    value at least :data:`HINT_MIN_LENGTH` long, else None. Never the value. A key an
    external secret source supplies (H254) is source ``external``, with no characters."""
    from agents.core.security.secret_sources.leases import LEASES

    claimed, external = LEASES.read(name)
    if claimed and not admin_managed(name):
        return {"set": bool(external), "source": "external", "hint": None}
    for spelling in _spellings(name):
        value = os.environ.get(spelling)
        if value is None or not value.strip():
            continue
        source = ("managed" if admin_managed(spelling)          # G1: pinned by the administrator
                  else "hub" if placed_here(spelling) else "env")
        value = value.strip()
        if names_secret(value):                                 # H272: set when the store has it
            from agents.core.secret_refs import is_reference

            return {"set": bool(env_str(spelling).strip()), "source": source,
                    "hint": value if is_reference(value) else None}     # a plain part is not shown
        hint = f"…{value[-4:]}" if len(value) >= HINT_MIN_LENGTH else None
        return {"set": True, "source": source, "hint": hint}
    return {"set": False, "source": None, "hint": None}


# ── non-secret choices (a search backend) ────────────────────────────────────────

def set_choice(name: str, value: str) -> None:
    """Store a non-secret choice (``JARVIS_WEB_BACKEND``) and put it in effect; an empty
    value removes it (back to the default). H499: only a name the shared denylist lets
    through can be stored (of the hub's own variables, the panel's two choices); taking a
    stored choice out is never refused by it. H270: and only one of the panel's two choices
    (``UnknownName`` otherwise); taking one out is never refused either."""
    value = str(value or "").strip()
    if value:
        _refuse_denied(name)
        _refuse_undeclared(name, choice=True)
    _refuse_managed(name)
    with _LOCK:
        if env_owned(name):
            raise EnvManaged(name)
        if value:
            _store().set(CHOICE_PREFIX + name, value)
            _place(name, value)
        else:
            if _store_path().exists():
                _store().delete(CHOICE_PREFIX + name)
            _unplace(name)


# ── start ────────────────────────────────────────────────────────────────────────

def _allowed_names() -> tuple[frozenset[str], dict[str, frozenset[str]]]:
    """What a stored entry may put in the environment: only the key names the panel
    manages, and only the search choice with one of the panel's backend names. Anything
    else in the store (written by hand or by another tool) is never applied."""
    from agents.core import integrations_catalog

    try:
        keys = integrations_catalog.managed_keys()
    except Exception:  # noqa: BLE001 — the static search rows still apply
        keys = frozenset(n for row in integrations_catalog.SEARCH_ROWS for n in row.keys)
    try:            # G21: the channels' secrets, set in the HUD's Channels panel
        from agents.core.channel_config import secret_names

        keys = keys | secret_names()
    except Exception:  # noqa: BLE001 — no channel secret is applied then
        logger.warning("channel secret names unavailable; none applied")
    keys = keys | frozenset(OWNER_KEYS)         # H268: a connected account's tokens
    from agents.core.plugins.web_providers import PORTAL_PROVIDER  # H041

    backends = frozenset({PORTAL_PROVIDER.name, *(row.name for row in integrations_catalog.SEARCH_ROWS)})
    try:
        from agents.core.creative.video_providers import PROVIDERS

        videos = frozenset(PROVIDERS)
    except Exception:  # noqa: BLE001 — no video choice is applied then
        videos = frozenset()
    from agents.core.media_backend_catalog import registry  # H517: a backend of the owner's own

    own = registry()
    backends = backends | {row.name for row in own.list("web")}
    videos = videos | {row.name for row in own.list("video")}
    return keys, {integrations_catalog.WEB_BACKEND: backends, integrations_catalog.VIDEO_CHOICE: videos}


def apply_stored() -> list[str]:
    """Put every stored key and choice in effect whose name the environment left unset.

    Called once the ``.env`` files are loaded (the lifespan, ``PluginManager.build``), so
    ``.env`` keeps winning. Returns the names applied. A missing store is not created; an
    unreadable entry is skipped with a warning naming it (never its value)."""
    if not _store_path().exists():
        return []
    try:
        store = _store()
        names = store.names()
    except Exception as exc:  # noqa: BLE001 — a broken store must not stop the hub
        logger.warning("integration keys not applied (type=%s)", type(exc).__name__)
        return []
    keys, choices = _allowed_names()
    from agents.core.code_env import persistent_write_refusal  # H499: the shared denylist
    from agents.core.media_backend_catalog import may_be_own

    try:            # G1 — a name the administrator pinned is never overwritten by a stored copy
        from agents.core.managed_scope import env_pins

        pinned = frozenset(env_pins(strict=False))
    except Exception:  # noqa: BLE001 — the hub's load already refused an unreadable managed file
        pinned = frozenset()
    applied = []
    with _LOCK:
        for stored in names:
            if stored.startswith(KEY_PREFIX):
                name = stored[len(KEY_PREFIX):]
                allowed_here = name in keys
            elif stored.startswith(CHOICE_PREFIX):
                name = stored[len(CHOICE_PREFIX):]
                allowed_here = name in choices
            else:
                continue
            if (not name or not allowed_here or env_owned(name) or placed_here(name)
                    or externally_bound(name)):
                continue
            if persistent_write_refusal(name) is not None:
                # H499: stored by an older build, by hand or by another tool, and named by
                # the catalog all the same: it never reaches the environment.
                logger.warning("the stored integration value for %s is not applied: the name is on "
                               "the environment-write denylist", name)
                continue
            from agents.core.managed_scope import canonical_env

            if canonical_env(name) in pinned:
                continue
            try:
                value = store.get(stored)
            except Exception:  # noqa: BLE001
                logger.warning("integration value %s could not be read; skipped", name)
                continue
            if stored.startswith(CHOICE_PREFIX) and value not in choices[name] and not may_be_own(value):
                logger.warning("the stored choice for %s is not a known value; skipped", name)
                continue
            if value:
                _place(name, value)
                if ORIGIN_PREFIX + name in names:
                    try:
                        _ORIGINS[name] = store.get(ORIGIN_PREFIX + name) or ""
                    except Exception:  # noqa: BLE001 — without its address the key is sent nowhere
                        logger.warning("the address of integration value %s could not be read", name)
                applied.append(name)
    return applied


def sync_stored() -> None:
    """H268 — bring a running hub to what the store holds now: a value another process
    changed is placed again, one it removed is taken out of the environment, and a new one
    is applied. A name the environment or a ``.env`` file sets stays theirs. A store that
    cannot be read changes nothing."""
    if _store_path().exists():
        try:
            store = _store()
            names = set(store.names())
            held = {name: store.get(prefix + name) for name in list(_PLACED)
                    for prefix in (KEY_PREFIX, CHOICE_PREFIX) if prefix + name in names}
            origins = {name: store.get(ORIGIN_PREFIX + name) or "" for name in list(_ORIGINS)
                       if ORIGIN_PREFIX + name in names}
        except Exception as exc:  # noqa: BLE001 — an unreadable store must not unset a working key
            logger.warning("stored integration values not re-read (type=%s)", type(exc).__name__)
            return
    else:
        held = origins = {}
    with _LOCK:
        for name in list(_ORIGINS):             # the same key given again, for another address
            _ORIGINS[name] = origins.get(name, "")
        for name in list(_PLACED):
            value = held.get(name)
            if not value or (placed_here(name) and _digest(value) != _PLACED[name]):
                _unplace(name)                  # apply_stored places what the store still holds
    apply_stored()


def reset_for_tests() -> None:
    with _LOCK:
        for name in list(_PLACED):
            _unplace(name)


__all__ = ["CHOICE_PREFIX", "EnvManaged", "KEY_PREFIX", "OWNER_KEYS", "PREFIX", "UnknownName", "apply_stored",
           "clean_key", "clear_key", "env_owned", "placed_here", "set_choice", "set_key", "status", "sync_stored"]
