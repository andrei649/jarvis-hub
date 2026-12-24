"""H033 / H372 — every cloud provider's API keys as one pool the owner can manage.

``auth_rotation`` decides which key a request takes and which key rests. This module decides
which keys there *are*, for any provider of the shared table that takes an API key:

- **Seeded by the environment.** ``<VAR>S`` (several, comma or space separated), else the
  first key name of the provider that is set: ``.env``, the process, the administrator's
  managed file, or a key saved in the HUD's Integrations (which is placed there).
- **Added by the owner.** :func:`add` keeps a key in the encrypted secret store
  (``integration.pool.key.<provider>.<key_id>``), so it needs no ``.env`` line and no restart.
- **Less the ones the owner removed.** :func:`remove` deletes the owner's own copy and records
  a digest of the key. From then on the key is left out whichever place still names it, after
  a re-detect and after a restart, and :func:`refuse_removed_key` stops a request that would
  still carry it to this provider. Only adding (or, in Integrations, saving) the same key
  again brings it back.

An adapter with a pool reports each refusal to it and moves on to the next key by itself.
Whatever sends a provider's key without one (images and video, the approval judge, the
cloud-LLM plugin) takes :func:`ready_key`, and :func:`note_outcome` puts a refusal of that key
into the same pool, so that the next request of any feature leaves it alone. Such a request
is bound to one key while it runs (:func:`keep_key`) and, where the owner approves or reviews
it before, to every account of the pool (:func:`every_account`): which key is ready may change
at any moment and decides nothing about where the owner's data goes.

A 403 says that something is not allowed, not always that the key is not: :func:`refused` tells
a refused key from a refused message and from a model one account may not use. It also knows the
400 with which Gemini and xAI answer a wrong or revoked key from the 400 of a bad request.

What is written about a key the environment supplies is only that digest: its value stays
where the owner put it and is never copied into the hub's store. The list of removed keys
fails closed: when it cannot be read, the provider has no keys at all (:class:`PoolUnreadable`
names it) rather than the ones the owner took away.

Keys leave this module for their provider's senders only (:func:`build`, :func:`ready_key`,
:class:`PoolKey`), never for a route or the command line.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import re
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

import httpx

from agents.core.env_config import env_str, in_use, names_secret

from .auth_rotation import (
    DEFAULT_STRATEGY,
    REMEDIES,
    STRATEGIES,
    AuthLease,
    AuthProfilePool,
    is_rotatable_status,
    key_id,
)

logger = logging.getLogger("jarvis.llm.key_pools")

#: Under ``integration.``, the prefix the secret broker keeps internal (no handle reaches it).
KEY_PREFIX = "integration.pool.key."
META_PREFIX = "integration.pool.meta."
MIN_KEY, MAX_KEY = 8, 4096
MAX_KEYS = 32                    #: owner-added keys per provider
MAX_LABEL = 64
_MAX_REST = 3600.0               #: a stored rest longer than the longest one is a moved clock
_FORGET = 3600.0                 #: how long a rest that ended still counts as an earlier failure

_LOCK = threading.RLock()
_CACHE: dict = {"stamp": None, "removed": {}}
_STORE: dict = {"made_for": None, "store": None}
#: On a request whose sender reports the outcome to its pool itself.
_REPORTED = "nerva.pool_reported"
#: The key the running request was sent with, for the checks made while and after it is answered.
_KEPT: ContextVar[str] = ContextVar("key_pools_kept", default="")


class PoolError(ValueError):
    """A refused change, with a stable ``code`` and words for the owner (never a key)."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code


class PoolUnreadable(RuntimeError):
    """The hub's record of a provider's keys exists and cannot be read."""


class RemovedKeyRefused(httpx.RequestError):
    """A request carried a key the owner removed from this provider; nothing was sent."""


# ── providers ────────────────────────────────────────────────────────────────────

def pooled_profiles() -> list:
    """Every provider of the shared table that is asked with an API key."""
    from .providers import list_profiles

    return [p for p in list_profiles() if p.auth_env and p.auth_type in ("api-key", "bearer")]


def pooled_profile(provider: str):
    profile = next((p for p in pooled_profiles() if p.id == provider), None)
    if profile is None:
        raise PoolError("unknown_provider", "no provider with an API key has that name")
    return profile


def _digest(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


# ── the encrypted record ─────────────────────────────────────────────────────────

def _path() -> Path:
    from agents.core.paths import data_path

    return Path(data_path("security", "secrets.enc"))


def _stamp(path: Path) -> tuple | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return stat.st_mtime_ns, stat.st_size, stat.st_ino


def _store():
    """The hub's encrypted store, kept open while its location and its key are the same: with
    a passphrase, opening it stretches the key again (a tenth of a second). The store itself
    reads its file again when that changed."""
    from agents.core.secrets import SecretStore

    path = _path()

    def made_for() -> tuple:
        return (str(path), _digest(env_str("JARVIS_SECRET_KEY")),
                _stamp(path.with_suffix(path.suffix + ".salt")), _stamp(path.with_suffix(path.suffix + ".key")))

    with _LOCK:
        if _STORE["store"] is None or _STORE["made_for"] != made_for():
            _STORE["store"] = SecretStore(path=path)      # makes the key or salt file it needs
            _STORE["made_for"] = made_for()
        return _STORE["store"]


def _empty() -> dict:
    return {"strategy": DEFAULT_STRATEGY, "removed": [], "keys": []}


def _entries(path: Path) -> dict:
    """The store's names as the file has them. ``SecretStore`` reads a damaged file as an
    empty one, which here would bring removed keys back, so the file is read first."""
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(rows, dict):
            raise ValueError("not a table")
    except FileNotFoundError:
        return {}                     # nothing was ever stored; any other failure proves nothing
    except (OSError, ValueError) as exc:
        raise PoolUnreadable("the hub's encrypted store cannot be read") from exc
    return rows


def _meta(provider: str, *, rows: dict | None = None) -> dict:
    name = META_PREFIX + provider
    if name not in (_entries(_path()) if rows is None else rows):
        return _empty()
    try:
        meta = json.loads(_store().get(name) or "")
        strategy, removed, keys = meta["strategy"], meta["removed"], meta["keys"]
        if (strategy not in STRATEGIES or not all(isinstance(d, str) for d in removed)
                or not all(isinstance(k["id"], str) and isinstance(k["label"], str) for k in keys)):
            raise ValueError("damaged record")
    except Exception as exc:  # noqa: BLE001 — whatever is wrong with it, it is not an empty record
        raise PoolUnreadable(f"the hub's record of the {provider} keys cannot be read") from exc
    return {"strategy": strategy, "removed": list(removed), "keys": list(keys)}


def _write(provider: str, meta: dict) -> None:
    _store().set(META_PREFIX + provider, json.dumps(meta, sort_keys=True))


# ── building the pool ────────────────────────────────────────────────────────────

class _Ledger:
    """What a pool remembers in the shared quota file, by one-way key id: the rests (wall
    clock) and the key each conversation is on. Best effort: a file that cannot be read or
    written costs what it would have remembered, never a request."""

    def load(self, provider: str, managed_id: str) -> dict | None:
        from . import quota

        try:
            row = quota.get_store().load_rest(provider, managed_id)
            if row is None:
                return None
            until, failures, reason, status = row
            seconds = min(float(until) - time.time(), _MAX_REST)
            if seconds <= -_FORGET:
                return None
            # A rest that ended lately is no rest, but its count still sets the next one.
            return {"seconds": max(0.0, seconds), "failures": max(1, min(int(failures), 32)),
                    "reason": str(reason), "status": status if isinstance(status, int) else None}
        except Exception:  # noqa: BLE001
            logger.debug("a stored rest is not readable", exc_info=True)
            return None

    def save(self, provider: str, managed_id: str, *, seconds: float, failures: int, reason: str,
             status: int | None) -> None:
        from . import quota

        try:
            quota.get_store().save_rest(provider, managed_id, until=time.time() + seconds,
                                        failures=failures, reason=reason, status=status)
        except Exception:  # noqa: BLE001
            logger.debug("a rest could not be stored", exc_info=True)

    def clear(self, provider: str, managed_id: str) -> None:
        from . import quota

        try:
            quota.get_store().clear_rest(provider, managed_id)
        except Exception:  # noqa: BLE001
            logger.debug("a stored rest could not be cleared", exc_info=True)

    @staticmethod
    def _named(conversation: str) -> str:
        """A conversation id can name a chat or a person: the file holds a one-way form."""
        return hashlib.sha256(f"key-affinity\0{conversation}".encode()).hexdigest()

    def load_affinity(self, provider: str, conversation: str) -> str | None:
        from . import quota

        try:
            return quota.get_store().load_affinity(provider, self._named(conversation))
        except Exception:  # noqa: BLE001
            logger.debug("a conversation's stored key is not readable", exc_info=True)
            return None

    def save_affinity(self, provider: str, conversation: str, managed_id: str) -> None:
        from . import quota

        try:
            quota.get_store().save_affinity(provider, self._named(conversation), managed_id)
        except Exception:  # noqa: BLE001
            logger.debug("a conversation's key could not be stored", exc_info=True)


def _names(profile) -> tuple[str, ...]:
    return tuple(profile.env_vars or (profile.auth_env,))


def _bound_name(profile) -> str:
    """The key name of the provider that the owner bound to an external secret source, or ``""``
    (H254). That source is then the only place its key comes from: a key it ended or revoked is
    replaced by no other copy or account, the ones added here included. They stay stored and
    are used again when the name is taken off the source."""
    from agents.core.security.secret_sources.leases import LEASES

    return next((name for name in _names(profile) if LEASES.bound(name)), "")


def _seeds(profile) -> tuple[str, list[str]]:
    """``(name, keys)`` the environment supplies: the first of the provider's names that is
    set. A key that is left out later does not make a further name count."""
    from agents.core.security.secret_sources.leases import LEASES

    several = f"{profile.auth_env}S"
    for name in LEASES.homes(_names(profile)):
        pool = AuthProfilePool.from_env(name, several, profile.id)
        if pool.size:
            keys = [p.api_key for p in pool._profiles]
            return (several if env_str(several).strip() and not LEASES.bound(name) else name), keys
    return "", []


def sources_stamp(provider: str) -> str:
    """Changes when what the pool is built from does: the environment's values and the store."""
    profile = pooled_profile(provider)
    values = [env_str(name) for name in (f"{profile.auth_env}S", *profile.env_vars)]
    return _digest(json.dumps([values, _bound_name(profile), _stamp(_path())]))


def _source(name: str) -> str:
    """Where the environment has *name* from, for the owner to change it there."""
    from agents.core import integration_keys

    if integration_keys.admin_managed(name):
        return "administrator"
    if integration_keys.status(name)["source"] == "external":
        return "external"
    return "integrations" if integration_keys.placed_here(name) else "environment"


def build(provider: str, *, clock=time.monotonic) -> AuthProfilePool:
    """The provider's pool: environment keys, then the owner's, less the removed ones; of a
    provider bound to an external secret source, that source's key alone.
    Raises :class:`PoolUnreadable` when the record of removed keys cannot be read."""
    profile = pooled_profile(provider)
    with _LOCK:
        meta = _meta(provider)
        store = _store() if meta["keys"] else None
        removed = set(meta["removed"])
        name, seeds = _seeds(profile)
        where = {key: (_source(name), "") for key in seeds}
        keys = list(seeds)
        for row in () if _bound_name(profile) else meta["keys"]:
            try:
                value = store.get(f"{KEY_PREFIX}{provider}.{row['id']}")
            except Exception:  # noqa: BLE001 — one damaged key costs that key only
                value = None
            if not value:
                logger.warning("a stored key of the %s pool could not be read; it is left out", provider)
                continue
            keys.append(value)
            where.setdefault(value, ("added", row["label"]))
    pool = AuthProfilePool([k for k in keys if _digest(k) not in removed], provider=provider,
                           clock=clock, strategy=meta["strategy"], ledger=_Ledger())
    for p in pool._profiles:
        p.source, p.label = where[p.api_key]
        # The names a request record is known by must not move to another key when the pool
        # changes under a running turn (a Gemini cache belongs to the key that made it).
        p.id = f"{provider}-{p.key_id}"
    return pool


def pool_for(provider: str) -> AuthProfilePool:
    """:func:`build` for the router: an unreadable record is an empty pool and an error in
    the log, so the provider is off, never on with a key the owner may have removed."""
    try:
        return build(provider)
    except PoolUnreadable as exc:
        logger.error("%s is off: %s", provider, exc)
        return AuthProfilePool([], provider=provider)


def configured() -> dict[str, bool]:
    """``{provider: whether its pool has a key}`` for every pooled provider."""
    out = {}
    for profile in pooled_profiles():
        try:
            out[profile.id] = build(profile.id).size > 0
        except PoolUnreadable:
            out[profile.id] = False
    return out


def names_and_keys(provider: str) -> tuple[str, list[str]]:
    """``(name, keys)`` for the owner's key check: the pool's keys, and the variable that names
    the environment's ones, or ``""`` when the owner added every key in the hub."""
    pool = pool_for(provider)
    name = _seeds(pooled_profile(provider))[0] if any(p.source != "added" for p in pool._profiles) else ""
    return name, [p.api_key for p in pool._profiles]


def added_keys(provider: str) -> frozenset[str]:
    """The keys of the pool that the owner added for this very provider."""
    return frozenset(p.api_key for p in pool_for(provider)._profiles if p.source == "added")


def live_pools() -> dict[str, AuthProfilePool]:
    """The pools the running router's adapters use, by provider."""
    from agents.core.app_state import get_orch

    pools = getattr(getattr(get_orch(), "llm_router", None), "_key_pools", None)
    return dict(pools) if isinstance(pools, dict) else {}


def router_pool(router, provider: str) -> AuthProfilePool | None:
    """The provider's pool as *router* keeps it, for an adapter built beside the router's own (a
    fallback or a background model); None when the provider takes no API key."""
    kept = getattr(router, "key_pool", None)
    return kept(provider) if callable(kept) else None


@contextmanager
def keep_key(key: str):
    """Within it, :func:`ready_key` answers *key* for as long as the key is in the pool. A check
    of a request that is under way asks "is this still the route the owner allowed": a rest that
    began or ended meanwhile is no other route, a key the owner removed is one."""
    token = _KEPT.set(key or "")
    try:
        yield
    finally:
        _KEPT.reset(token)


def ready_key(provider: str, pool: AuthProfilePool | None = None, *, exclude=()) -> str:
    """A key of the provider's pool (or of *pool*, the one an adapter holds) that does not rest
    and that the shared 429 guard does not hold, else the first, else ``""``: for a feature
    that reads its key at each call and sends it itself. With *exclude* (the keys this request
    was sent with already) only another usable key counts, else ``""``.

    Asking changes nothing: ``fill_first`` begins at the key in use, the others at the first
    (theirs moves on with every new conversation). The answer changes with the health of the
    keys, so a request that is checked again while it runs does that under :func:`keep_key`."""
    from . import quota

    pool = pool_for(provider) if pool is None else pool
    kept = _KEPT.get()
    if kept and not exclude and any(p.api_key == kept for p in pool._profiles):
        return kept
    start = pool._active if pool.strategy == "fill_first" else 0
    rows = [*pool._profiles[start:], *pool._profiles[:start]]
    for p in rows:
        if p.api_key in exclude:
            continue
        try:
            held = quota.get_store().held(provider, _prints(p.api_key))
        except Exception:  # noqa: BLE001 — the guard's own hook still decides
            held = 0.0
        if not held and pool._is_healthy(p, pool._clock()):
            return p.api_key
    return rows[0].api_key if rows and not exclude else ""


def every_account(provider: str, binding: tuple) -> tuple:
    """*binding* (what a review, an approval or a data consent is bound to) with every key of
    the provider's pool in the place of the one it was made with. One key resting does not void
    it; adding, removing or replacing a key does. A key of no pool, or the only one of its
    pool, stays as it is."""
    if all(p.id != provider for p in pooled_profiles()):
        return binding
    keys = sorted(p.api_key for p in pool_for(provider)._profiles)
    if len(keys) < 2:
        return binding
    forms = {form for key in keys for form in (key, f"Bearer {key}")}
    return tuple("\0".join(keys) if isinstance(one, str) and one in forms else one for one in binding)


class PoolKey:
    """A provider's key for paid media: read at each request, one submit per approval."""

    def __init__(self, provider: str) -> None:
        self.provider = provider

    def __call__(self) -> str:
        return ready_key(self.provider)

    def accounts(self) -> str:
        """What an approval is bound to: every account of the pool. One of them resting does
        not void a request the owner approved; adding, removing or replacing a key does."""
        return "\0".join(sorted(p.api_key for p in pool_for(self.provider)._profiles))


def turn_key(provider: str) -> str | None:
    """H496 — the key the running turn's guest holds for *provider* itself, or None when the turn
    runs on this pool. Asked at each lease, so a key taken away (or a share ended) while a turn
    runs ends that turn's calls: a guest's miss never falls through to the owner's keys. The hub's
    own work inside the turn is authorized as the hub's and runs on the hub's keys."""
    from agents.core.security.credential_scope import (
        KIND_PROVIDER,
        CredentialNotShared,
        in_hub_work,
        resolve,
        turn_identity,
    )

    from .data_handling import DataHandlingRefused

    if not provider or in_hub_work() or not turn_identity().is_guest:
        return None
    try:
        return resolve(KIND_PROVIDER, provider).value
    except CredentialNotShared as exc:
        raise DataHandlingRefused(not_for_this_guest(exc, provider)) from None


def not_for_this_guest(exc, provider: str) -> str:
    """Why a guest's turn has no key for *provider*, in words for that guest and the log."""
    from agents.core.security.guest_credentials import GuestCredentialUnreadable

    if isinstance(exc, GuestCredentialUnreadable):
        return (f"{exc.reason}: the hub cannot read its record of the guests' own keys, so this turn does not use "
                f"{provider}; the owner can enter the key again")
    return (f"{exc.reason}: the owner has not shared the {provider} provider with guests; guest turns use "
            "local models")


def runs_on_own_key(backend) -> bool:
    """H496 — whether the running turn's guest pays for *backend*'s calls with its own key. Only an
    adapter with a pool can send one. Of a committee (``moa``), every cloud member must."""
    from agents.core.security.credential_scope import KIND_PROVIDER, own_value

    from .data_handling import _unwrap
    from .moa import MoACommitteeBackend

    native, outer = _unwrap(backend), getattr(backend, "_backend", None)
    committee = next((one for one in (backend, outer) if isinstance(one, MoACommitteeBackend)), None)
    if committee is not None:            # it unwraps to its aggregator alone
        rows = [*((one, route) for _spec, one, _model, route in committee._proposers),
                (committee._agg_backend, committee._agg_route)]
        cloud = [one for one, route in rows if not route.startswith("local")]
        return bool(cloud) and all(runs_on_own_key(one) for one in cloud)
    pool = getattr(native, "auth_pool", None)
    provider = getattr(pool, "provider", "")
    try:
        return bool(provider) and own_value(KIND_PROVIDER, provider) is not None
    except PermissionError:
        return False


#: The cost row of such a call: counted under a name of its own, and free for the owner.
OWN_KEY_METER = ("guest-key", {"input": 0.0, "output": 0.0})


def allowed_key(provider: str, key: str) -> str:
    """*key*, or ``""`` when the owner removed it from *provider* (or that cannot be told)."""
    if not key:
        return ""
    try:
        return "" if _digest(key) in _meta(provider)["removed"] else key
    except PoolUnreadable:
        return ""


# ── the owner's changes ──────────────────────────────────────────────────────────

def _check_writable(profile) -> None:
    """G1 — an administrator who pins the provider's key decides which account is used."""
    from agents.core.managed_scope import check_env_write

    for name in dict.fromkeys((profile.auth_env, *profile.env_vars, f"{profile.auth_env}S")):
        check_env_write(name)


def _mine(profile) -> tuple[dict, list[str]]:
    try:
        return _meta(profile.id), _seeds(profile)[1]
    except PoolUnreadable as exc:
        raise PoolError("pool_unreadable", f"{exc}; nothing was changed") from exc


def add(provider: str, value: str, label: str = "") -> dict:
    """Add one key. A key the environment already supplies is not copied: adding it only
    lifts its removal. Returns ``{"key_id", "added"}`` (``added`` False: it was there)."""
    profile = pooled_profile(provider)
    value, label = str(value or "").strip(), " ".join(str(label or "").split())
    if not MIN_KEY <= len(value) <= MAX_KEY or any(not 33 <= ord(ch) <= 126 for ch in value):
        raise PoolError("invalid_key", "a key is one word of 8 to 4096 printable characters")
    if names_secret(value):                 # H272: a pool sends what it holds
        from agents.core.secret_refs import HOLDS_THE_VALUE

        raise PoolError("invalid_key", f"{HOLDS_THE_VALUE}. {profile.auth_env} or {profile.auth_env}S may name it")
    if len(label) > MAX_LABEL or not label.isprintable() or value in label:
        raise PoolError("invalid_label", f"a label is at most {MAX_LABEL} printable characters and not the key")
    from .hermes_profiles import AdoptedKeyRefused, check_adopted_key

    try:
        check_adopted_key(profile, value)
    except AdoptedKeyRefused as exc:
        raise PoolError("foreign_key", str(exc)) from exc
    _check_writable(profile)
    if name := _bound_name(profile):
        raise PoolError("external_source", f"{name} comes from an external secret source, which is then the only "
                                           "place this provider's key is read from; change it there, or take it "
                                           "off the source with nerva secrets")
    managed_id = key_id(provider, value)
    with _LOCK:
        meta, seeds = _mine(profile)
        was_removed = _digest(value) in meta["removed"]
        known = value in seeds or any(row["id"] == managed_id for row in meta["keys"])
        if known and not was_removed:
            return {"key_id": managed_id, "added": False}
        if not known:
            if len(meta["keys"]) >= MAX_KEYS:
                raise PoolError("pool_full", f"a pool holds at most {MAX_KEYS} added keys; remove one first")
            _store().set(f"{KEY_PREFIX}{provider}.{managed_id}", value)
            meta["keys"].append({"id": managed_id, "label": label})
        meta["removed"] = [d for d in meta["removed"] if d != _digest(value)]
        _write(provider, meta)
        _Ledger().clear(provider, managed_id)
    return {"key_id": managed_id, "added": True}


def _forget(provider: str, meta: dict, managed_id: str, digest: str) -> None:
    """Record first, delete second: a stop in between leaves the key removed, not back."""
    if digest not in meta["removed"]:
        meta["removed"].append(digest)
    meta["keys"] = [row for row in meta["keys"] if row["id"] != managed_id]
    _write(provider, meta)
    _store().delete(f"{KEY_PREFIX}{provider}.{managed_id}")
    _Ledger().clear(provider, managed_id)


def remove(provider: str, managed_id: str | None) -> list[dict]:
    """Remove one key, or every key (``None``: log the provider out). Each answer row is
    ``{"key_id", "still_in"}``: the place outside the pool that still names the key, which
    this provider no longer reads it from, or ``""``."""
    profile = pooled_profile(provider)
    _check_writable(profile)
    with _LOCK:
        meta, seeds = _mine(profile)
        gone = set(meta["removed"])
        name = _seeds(profile)[0]
        present = {key_id(provider, k): (_digest(k), _source(name)) for k in seeds if _digest(k) not in gone}
        store = _store()
        for row in meta["keys"]:
            if row["id"] in present:
                continue
            try:
                value = store.get(f"{KEY_PREFIX}{provider}.{row['id']}") or ""
            except Exception:  # noqa: BLE001 — a key that cannot be read can still be removed
                value = ""
            present[row["id"]] = (_digest(value), "") if value else ("", "")
        wanted = list(present) if managed_id is None else [managed_id]
        if managed_id is not None and managed_id not in present:
            raise PoolError("unknown_key", "the pool has no key with that id")
        for one in wanted:
            _forget(provider, meta, one, present[one][0] or f"unreadable:{one}")
        return [{"key_id": one, "still_in": present[one][1]} for one in wanted]


def set_strategy(provider: str, strategy: str) -> str:
    profile = pooled_profile(provider)
    if strategy not in STRATEGIES:
        raise PoolError("unknown_strategy", f"a strategy is one of: {', '.join(STRATEGIES)}")
    with _LOCK:
        meta, _seeded = _mine(profile)
        meta["strategy"] = strategy
        _write(provider, meta)
    return strategy


def reset(provider: str, managed_id: str | None, live: AuthProfilePool | None = None) -> int:
    """Clear the rest of one key or all of them, and any shared 429 hold on them, so the next
    request asks the provider again. Returns how many keys were resting."""
    pooled_profile(provider)
    try:
        pool = build(provider)
    except PoolUnreadable as exc:
        raise PoolError("pool_unreadable", str(exc)) from exc
    if managed_id is not None and all(p.key_id != managed_id for p in pool._profiles):
        raise PoolError("unknown_key", "the pool has no key with that id")
    count = max(pool.reset(managed_id), live.reset(managed_id) if live is not None else 0)
    from . import model_rests, quota

    wanted = [p for p in pool._profiles if managed_id is None or p.key_id == managed_id]
    try:
        store = quota.get_store()
        count = max(count, sum(store.held(provider, _prints(p.api_key)) > 0 for p in wanted))
        store.release(provider, [one for p in wanted for one in _prints(p.api_key)])
    except Exception:  # noqa: BLE001
        logger.warning("the shared rate-limit holds of %s could not be cleared", provider)
    model_rests.end_provider(provider)
    return count


def _prints(key: str) -> tuple[str, ...]:
    """The fingerprints the shared rate-limit guard knows *key* by, bare or as a bearer."""
    return tuple(hashlib.sha256(text.encode()).hexdigest()[:12] for text in (key, f"Bearer {key}"))


def readmit(names, value: str) -> None:
    """The owner saved *value* in Integrations under one of *names*: a provider that reads the
    name uses it again even if it was removed from the pool before."""
    names = set(names)
    value = in_use(next(iter(names), ""), str(value or "").strip())    # H272: a removal knows the key, not its name
    if not value:
        return
    digest = _digest(value.strip())
    with _LOCK:
        for profile in pooled_profiles():
            if not names & {profile.auth_env, *profile.env_vars}:
                continue
            try:
                meta = _meta(profile.id)
            except PoolUnreadable:
                continue
            if digest in meta["removed"]:
                meta["removed"].remove(digest)
                _write(profile.id, meta)


# ── what the owner sees ──────────────────────────────────────────────────────────

def _with_holds(provider: str, pool: AuthProfilePool) -> dict:
    """The pool's status, with a key that the shared 429 guard holds (this process, or another
    one, was told to wait) shown as resting for as long as it is held, not as ready."""
    from . import quota

    status = pool.status()
    try:
        for row, p in zip(status["profiles"], pool._profiles, strict=True):
            held = quota.get_store().held(provider, _prints(p.api_key))
            if held > row["retry_in_s"]:
                row.update(healthy=False, state="resting", reason="rate_limit", last_status=429,
                           retry_in_s=math.ceil(held), remedy=REMEDIES["rate_limit"])
    except Exception:  # noqa: BLE001 — without the guard's file the pool's own view stands
        logger.debug("the shared rate-limit holds are not readable", exc_info=True)
    status["healthy"] = sum(row["healthy"] for row in status["profiles"])
    status["exhausted"] = status["size"] > 0 and status["healthy"] == 0
    return status


def overview(live: dict[str, AuthProfilePool] | None = None, provider: str = "") -> dict[str, dict]:
    """Every provider's pool (or only *provider*'s), masked: the running router's own pool where it has one (its
    health is the current one), else the pool as it would be built now."""
    out = {}
    for profile in [pooled_profile(provider)] if provider else pooled_profiles():
        try:
            meta = _meta(profile.id)
            pool = (live or {}).get(profile.id) or build(profile.id)
            row = {**_with_holds(profile.id, pool), "removed": len(meta["removed"]), "error": ""}
        except PoolUnreadable as exc:
            row = {**AuthProfilePool([], provider=profile.id).status(), "removed": 0,
                   "error": f"{exc}; the provider is off until the store can be read"}
        out[profile.id] = {**row, "display_name": profile.display_name, "key_name": profile.auth_env,
                           "in_use": profile.id in (live or {}) and row["size"] > 0}
    return out


# ── at the wire ──────────────────────────────────────────────────────────────────

def _removed_digests() -> dict[str, frozenset | None]:
    """The removed digests by provider, read again only when the store file changed. ``None``
    stands for a record that cannot be read: nothing says which keys were removed."""
    path = _path()
    try:
        stat = path.stat()
    except FileNotFoundError:
        return {}                     # nothing was ever stored, so nothing was removed
    except OSError:                   # it may be there: nothing says which keys were removed
        return dict.fromkeys(p.id for p in pooled_profiles())
    stamp = (str(path), stat.st_mtime_ns, stat.st_size, stat.st_ino)
    with _LOCK:
        if _CACHE["stamp"] == stamp:
            return _CACHE["removed"]
        found = {}
        try:
            rows = _entries(path)
        except PoolUnreadable:
            return dict.fromkeys(p.id for p in pooled_profiles())
        for name in rows:
            if not name.startswith(META_PREFIX):
                continue
            provider = name[len(META_PREFIX):]
            try:
                found[provider] = frozenset(_meta(provider, rows=rows)["removed"])
            except PoolUnreadable:
                found[provider] = None
        _CACHE.update(stamp=stamp, removed=found)
        return found


def _hosts(profile) -> set[str]:
    """Where the provider's keys are sent: its own address, and the one the owner set for it.
    The two native adapters keep their own address."""
    from .anthropic import ANTHROPIC_API_BASE
    from .gemini import GEMINI_API_BASE

    native = {"anthropic": ANTHROPIC_API_BASE, "gemini": GEMINI_API_BASE}.get(profile.id)
    hosts = set()
    for base in (native,) if native else (profile.default_base_url, profile.resolve_base_url()):
        try:
            hosts.add(httpx.URL(base or "").host)
        except httpx.InvalidURL:              # an address nothing can be sent to
            continue
    return hosts - {""}


def _carried(request: httpx.Request) -> set[str]:
    """The keys a request carries in its headers."""
    from .quota import KEY_HEADERS

    values = {request.headers.get(name, "").removeprefix("Bearer ").strip() for name in KEY_HEADERS}
    return values - {""}


def _addressed(backend: str, request: httpx.Request) -> set[str]:
    """The pooled providers a request of *backend* goes to: its own when it is one's client,
    else every one at the host (a plugin dials a pinned address and names the host)."""
    profiles = pooled_profiles()
    if any(p.id == backend for p in profiles):
        return {backend}
    named = {request.url.host, request.headers.get("host", "").rsplit(":", 1)[0].lower()}
    return {p.id for p in profiles if _hosts(p) & named}


# A 403 that names the message or the model. Whatever is not recognised counts as a refusal of
# the key, as every 403 did before. "Your account was flagged" is about the account.
_REFUSED_CONTENT = re.compile(
    r"\b(?:input|prompt|content|message|image|picture|text)s?\b[^.\"]{0,60}?\b(?:was|were|is|are|been|being)\b"
    r"[^.\"]{0,20}?\bflagged\b|flagged_input|content[ _]policy|content violates|safety_check|requires moderation", re.I)
_REFUSED_MODEL = re.compile(
    r"model_not_(?:found|allowed|available)"
    r"|\b(?:access|permission|permitted|allowed|entitled)\b[^.\n]{0,60}?\bmodels?\b"
    r"|\bmodel\b[^\n]{0,120}?\bnot (?:available|allowed|enabled|permitted|accessible)\b", re.I)
_REFUSAL_BYTES = 16 * 1024       #: how much of a 403 or a 400 is read for its words
_REFUSAL_SECONDS = 5.0           #: and for how long
_REFUSAL = "nerva.refusal"


class _Replayed(httpx.AsyncByteStream):
    """An answer whose first part was read: that part again, then the rest."""

    def __init__(self, first: list[bytes], rest, stream) -> None:
        self._first, self._rest, self._stream = first, rest, stream

    async def __aiter__(self):
        for chunk in self._first:
            yield chunk
        if self._rest is not None:
            async for chunk in self._rest:
                yield chunk

    async def aclose(self) -> None:
        await self._stream.aclose()


async def _first_part(response: httpx.Response) -> str:
    """The beginning of the answer's text; whoever reads the answer next still gets all of it."""
    try:
        return response.text[:_REFUSAL_BYTES]
    except httpx.ResponseNotRead:
        pass
    got, stream = [], response.stream
    rest = stream.__aiter__()
    try:
        async with asyncio.timeout(_REFUSAL_SECONDS):
            while sum(map(len, got)) < _REFUSAL_BYTES:
                got.append(await anext(rest))
    except StopAsyncIteration:
        rest = None
    except TimeoutError:                      # the wait broke the stream off: there is no more of it
        rest = None
    response.stream = _Replayed(got, rest, stream)
    encoding = {name: value for name, value in response.headers.items() if name.lower().startswith("content-")
                and name.lower() != "content-length"}
    try:
        return httpx.Response(200, headers=encoding, content=b"".join(got)[:2 * _REFUSAL_BYTES]).text
    except httpx.DecodingError:               # half a compressed body says nothing
        return ""


async def read_refusal(response: httpx.Response) -> None:
    """A response hook: note what a 403 or a 400 refused, for :func:`refused`."""
    if response.status_code not in (400, 403):
        return
    try:
        text = await _first_part(response)
    except httpx.HTTPError:                   # its reader meets the same failure
        return
    response.extensions[_REFUSAL] = refusal_of(response.status_code, text)


def refusal_of(status: int | None, text: str = "") -> str:
    """What a provider refused with *status* and *text*: ``"key"`` (it rests, and the next one
    may be asked), ``"model"`` (this account may not use the model: another may, and the key is
    as good as before for anything else), ``"request"`` (the message itself, whoever sends it),
    or ``""`` for a failure that is no refusal at all. Gemini and xAI answer a wrong, expired or
    revoked key with a 400 that says so; any other 400 is about the request."""
    if status == 400:
        from .key_checks import names_a_bad_key

        return "key" if names_a_bad_key(httpx.Response(400, text=text)) else ""
    if status is None or not is_rotatable_status(status):
        return ""
    if status == 403 and _REFUSED_CONTENT.search(text):
        return "request"
    return "model" if status == 403 and _REFUSED_MODEL.search(text) else "key"


def refused(response: httpx.Response) -> str:
    """:func:`refusal_of` for an answer whose client has the :func:`read_refusal` hook."""
    return response.extensions.get(_REFUSAL) or refusal_of(response.status_code)


def note_outcome(backend: str, response: httpx.Response) -> None:
    """Put what a provider said about a key into that key's pool, for a request whose sender
    has none (images, video, the approval judge, a plugin): a refusal rests the key, so the
    next request of any feature takes another one, and an answer ends its rest.

    Only a ``POST`` counts, which is what uses an account: a key limited on purpose may be
    refused a model list (``GET``) and still answer. A key of no pool is left alone."""
    request, status = response.request, response.status_code
    if (request.method != "POST" or request.extensions.get(_REPORTED) or backend.startswith("custom:")
            or backend.endswith("-key-check") or status >= 400 and refused(response) != "key"):
        return
    from . import quota

    carried = _carried(request)
    running = live_pools() if carried else {}
    for provider in _addressed(backend, request) if carried else ():
        for value in carried:
            if status < 400 and provider not in running and (
                    quota.get_store().load_rest(provider, key_id(provider, value)) is None):
                continue                      # it has no rest to end: no pool is built for that
            try:
                pool = running.get(provider) or build(provider)
            except PoolUnreadable:
                continue
            if not any(p.api_key == value for p in pool._profiles):
                continue
            if status < 400:
                pool.report_success(value)
            else:
                wait = quota.retry_after(response.headers) if status == 429 else None
                pool.report_failure(value, status=status, cooldown=min(wait or 0.0, quota.MAX_BLOCK_SECONDS))


def refuse_removed_key(backend: str, request: httpx.Request) -> None:
    """Stop a request that carries a key the owner removed from the provider it goes to: an
    adapter that read the key before, or a feature that reads its variable directly (images,
    video, the cloud-LLM plugin). When the record cannot be read, no key goes to that provider."""
    removed = _removed_digests()
    if not any(gone is None or gone for gone in removed.values()) or backend.startswith("custom:"):
        return
    digests = {_digest(value) for value in _carried(request)}
    providers = _addressed(backend, request) & set(removed)
    if digests and any(removed[provider] is None for provider in providers):
        raise RemovedKeyRefused(f"{backend}: the hub's record of removed keys cannot be read; nothing was sent",
                                request=request)
    gone = {provider for provider in providers if digests & removed[provider]}
    if gone and not any(_digest(key) in digests for other in _addressed(backend, request) - gone
                        for key in names_and_keys(other)[1]):
        # (Two providers can share a host and a key, as OpenAI's two do: while one of them
        # still has the key, a feature that goes to that host uses that one's.)
        raise RemovedKeyRefused(f"{backend}: the owner removed this key; nothing was sent", request=request)


class PoolAuth(httpx.Auth):
    """Sends one request with the pool's key and, when the provider refuses that key, sends it
    again with the next usable one, before a byte of an answer was read.

    The client's own hooks (data handling, destination pin, 429 guard, egress ledger) run for
    every send, as each is a physical request of its own. Only a refusal of the *key* (401,
    402, 403, 429, or a 400 that names it) moves on; an outage, a timeout or a rejected request
    never leaves for a second account, nor does a message the provider refused for what it says.
    ``pinned`` keeps the request on its account: it carries state only that account can read.
    ``on_key`` is told the header before each send."""

    requires_request_body = True

    def __init__(self, pool: AuthProfilePool, backend: str, *, affinity: str | None = None,
                 lease: AuthLease | None = None, pinned: bool = False, on_key=None) -> None:
        self.pool, self.backend, self.affinity = pool, backend, affinity
        self.pinned, self.on_key = pinned, on_key
        self.lease = lease if lease is not None else pool.lease(affinity)

    def _held_for(self, request: httpx.Request) -> float:
        """How long the shared 429 guard still holds the key this request carries."""
        from . import quota

        try:
            if not quota._cloud(request):
                return 0.0
            until = quota.get_store().blocked_until(
                self.backend, quota.key_fingerprint(request), model=quota.request_model(request))
        except Exception:  # noqa: BLE001 — the guard's own hook still decides
            return 0.0
        return max(0.0, until - time.time()) if until is not None else 0.0

    def auth_flow(self, request: httpx.Request):
        request.extensions[_REPORTED] = True          # this flow tells the pool itself
        lease, tried, asked = self.lease, [], False
        while lease is not None:
            tried.append(lease.profile_id)
            header = f"Bearer {lease.api_key}"
            request.headers["Authorization"] = header
            if self.on_key is not None:
                self.on_key(header)
            held = self._held_for(request)
            if held and self.pool.size > 1:       # with nothing to move on to, the guard answers
                self.pool.report_failure(lease.profile_id, cooldown=held, status=429)
            following = None if self.pinned or not held else self.pool.lease(
                self.affinity, exclude=tried, last_resort=not asked)
            if following is None:
                self.lease, asked = lease, True
                response = yield request
                status = response.status_code
                if status < 400:
                    self.pool.report_success(lease.profile_id)
                what = refused(response)
                if what not in ("key", "model"):
                    return
                if what == "key":
                    self.pool.report_failure(lease.profile_id, status=status)
                following = None if self.pinned else self.pool.lease(self.affinity, exclude=tried)
            lease = following


__all__ = [
    "KEY_PREFIX", "META_PREFIX", "PoolAuth", "PoolError", "PoolUnreadable", "RemovedKeyRefused", "add",
    "added_keys", "allowed_key", "build", "configured", "every_account", "keep_key", "live_pools", "names_and_keys", "not_for_this_guest",
    "note_outcome", "overview", "pool_for", "PoolKey", "pooled_profiles", "read_refusal", "readmit", "ready_key",
    "refusal_of", "refuse_removed_key", "refused", "remove", "reset", "router_pool", "runs_on_own_key", "set_strategy",
    "sources_stamp", "turn_key",
]
