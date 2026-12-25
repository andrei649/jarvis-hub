"""Nerva source registry and owner-held session state.

Precedence follows Hermes agent/secret_sources/registry.py at 59b2aeef6c7a
(MIT): an explicit mapped reference (1Password, vault, command) beats bulk Bitwarden
values, and the first mapped source to claim a name is the only one asked for it. A name
whose source has no value for it (missing, expired, revoked, refused) has no value: no
other source and no older copy answers in its place.
"""

from __future__ import annotations

import json
import subprocess  # nosec B404 - injected helper runner uses run_helper's argv and narrow environment
import threading
import time
from collections.abc import Callable
from typing import Any

from agents.core.env_config import names_secret
from agents.core.secrets import SecretStore

from . import bitwarden, command, onepassword, vault
from .base import ErrorKind, FetchResult, Resolution, Runner, valid_env_name

#: Sources that name each value they supply, in claiming order; then the bulk one.
MAPPED = ("onepassword", "vault", "command")
_PROVIDERS = (*MAPPED, "bitwarden")
_CONFIG_PREFIX = "h034.config."
_TOKEN_PREFIX = "h034.token."  # nosec B105 - SecretStore key namespace, not a credential value
#: The sources' own bootstrap credentials: never supplied by a source.
PROTECTED = frozenset({"BWS_ACCESS_TOKEN", "OP_SERVICE_ACCOUNT_TOKEN", "OP_SESSION"})


class OwnerSessions:
    """In-process, per-owner session tokens with an idle TTL; no prompts."""

    def __init__(self, ttl_seconds: float = 1800, clock: Callable[[], float] = time.monotonic):
        self.ttl_seconds = ttl_seconds
        self.clock = clock
        self._sessions: dict[tuple[str, str], tuple[str, float]] = {}
        self._lock = threading.Lock()

    def put(self, owner_id: str, provider: str, token: str) -> None:
        if not owner_id or not token or provider not in _PROVIDERS:
            raise ValueError("owner, provider and session token are required")
        with self._lock:
            self._sessions[(owner_id, provider)] = (token, self.clock())

    def get(self, owner_id: str | None, provider: str, *, touch: bool = True) -> str | None:
        if not owner_id:
            return None
        with self._lock:
            entry = self._sessions.get((owner_id, provider))
            if entry is None:
                return None
            token, last = entry
            if self.clock() - last > self.ttl_seconds:
                self._sessions.pop((owner_id, provider), None)
                return None
            if touch:
                self._sessions[(owner_id, provider)] = (token, self.clock())
            return token

    def lock(self, owner_id: str, provider: str | None = None) -> None:
        with self._lock:
            for key in tuple(self._sessions):
                if key[0] == owner_id and (provider is None or key[1] == provider):
                    self._sessions.pop(key, None)


class BulkUnavailable(RuntimeError):
    """The bulk source could not be read: which names it holds is unknown."""

    def __init__(self, kind: ErrorKind):
        super().__init__(str(kind))
        self.kind = kind


MAPPING_REFUSED = ("{name} may not be mapped: it decides what programs load, launch or trust, where their traffic "
                   "goes, or it is the hub's own. Set it outside the hub if it is needed")


def mapping_refused(name: str) -> bool:
    """Whether the hub's environment-write policy refuses *name*, in either case (H270)."""
    from agents.core.code_env import persistent_write_refusal

    return persistent_write_refusal(name.upper()) is not None


class ExternalSecretSources:
    """Resolve only at an approved broker action. Configuration and tokens use SecretStore."""

    def __init__(self, store: SecretStore, *, runner: Runner = subprocess.run,
                 sessions: OwnerSessions | None = None, clock: Callable[[], float] = time.monotonic,
                 wall: Callable[[], float] = time.time, vault_get=vault.http_get,
                 command_runner: command.Runner = command.run_bounded):
        self.store = store
        self.runner = runner
        self.wall = wall
        self.vault_get = vault_get
        self.command_runner = command_runner
        self.sessions = sessions or OwnerSessions(clock=clock)
        self.clock = clock
        # value, expires, provider, owner (owner=None only for encrypted stored token)
        self._cache: dict[str, tuple[str, float, str, str | None]] = {}
        # Previously resolved values remain redactable after TTL/auth/config changes.
        # Process memory only; bounded to avoid an unbounded rotation history.
        self._redaction_history: list[tuple[str, str]] = []
        self._lock = threading.RLock()
        self._store_stamp = self._stamp()

    def _stamp(self) -> tuple[int, int, int] | None:
        try:
            stat = self.store.path.stat()
            return (stat.st_ino, stat.st_mtime_ns, stat.st_size)
        except FileNotFoundError:
            return None

    def _refresh_store(self) -> None:
        """Observe another process/SecretStore instance's atomic replacement."""
        stamp = self._stamp()
        with self._lock:
            if stamp != self._store_stamp:
                # SecretStore has no public refresh method. Its reads otherwise
                # reuse a per-instance decrypted snapshot until this flag resets.
                self.store._loaded = False
                self._store_stamp = stamp
                self._cache.clear()

    def _remember(self, name: str, value: str) -> None:
        if not value:
            return
        with self._lock:
            pair = (name, value)
            if pair not in self._redaction_history:
                self._redaction_history.append(pair)
                if len(self._redaction_history) > 1024:
                    self._redaction_history.pop(0)

    def redaction_values(self) -> list[tuple[str, str]]:
        with self._lock:
            return list(self._redaction_history)

    def configuration(self, provider: str) -> dict:
        self._check_provider(provider)
        self._refresh_store()
        raw = self.store.get(_CONFIG_PREFIX + provider)
        if not raw:
            return {}
        try:
            value = json.loads(raw)
            return value if isinstance(value, dict) else {}
        except (TypeError, ValueError):
            return {}

    def configure(self, provider: str, config: dict) -> None:
        self._check_provider(provider)
        if not isinstance(config, dict):
            raise ValueError("configuration must be an object")
        if any(key in config for key in ("token", "access_token", "service_account_token", "password")):
            raise ValueError("credentials must use set_token, not source configuration")
        if provider == "onepassword":
            refs = config.get("env", {})
            if not isinstance(refs, dict) or any(not valid_env_name(k) or not onepassword.valid_reference(v)
                                                    for k, v in refs.items()):
                raise ValueError("onepassword.env requires ENV_VAR to op://vault/item/field references")
            config = {**config, "env": {name: reference.strip() for name, reference in refs.items()}}
        if provider == "vault":
            refs = config.get("env", {})
            if not isinstance(refs, dict) or any(not valid_env_name(k) or not vault.valid_reference(v)
                                                    for k, v in refs.items()):
                raise ValueError("vault.env requires ENV_VAR to mount/path#field references")
            vault.check_config(config)
        if provider == "command":
            refs = config.get("env", {})
            if not isinstance(refs, dict):
                raise ValueError("command.env must map ENV_VAR to an adapter reference")
            for name, ref in refs.items():
                if not valid_env_name(name) or not isinstance(ref, dict) or set(ref) != {"adapter", "params"}:
                    raise ValueError("command.env must map ENV_VAR to an adapter reference")
                # A reference another adapter's owner removed stays stored and refused.
                if ref["adapter"] in command.ADAPTERS:
                    command.fill(command.ADAPTERS[ref["adapter"]], ref["params"])
        if provider in MAPPED:
            # H270: a name the shared environment-write policy refuses is not mapped. One an
            # older build stored does not stop the owner from changing or removing the rest.
            held = self.configuration(provider).get("env") or {}
            for name in config.get("env", {}):
                if name not in held and mapping_refused(name):
                    raise ValueError(MAPPING_REFUSED.format(name=name))
        if provider == "bitwarden" and config.get("server_url"):
            from urllib.parse import urlsplit
            parsed = urlsplit(str(config["server_url"]))
            if (parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password
                    or parsed.query or parsed.fragment):
                raise ValueError("Bitwarden server URL must be HTTPS without credentials")
        self.store.set(_CONFIG_PREFIX + provider, json.dumps(config, sort_keys=True))
        self.clear_cache()

    def set_token(self, provider: str, token: str, *, adapter: str = "") -> None:
        """Store a source's bootstrap token; the command source keeps one per *adapter*."""
        if not token or not token.strip():
            raise ValueError("empty token")
        if names_secret(token):                 # H272: the source would be sent the name
            raise ValueError("a source's token is the value, not the name of a stored secret")
        self.store.set(self._token_name(provider, adapter), token.strip())
        self.clear_cache()

    def token_present(self, provider: str, *, adapter: str = "") -> bool:
        name = self._token_name(provider, adapter)
        self._refresh_store()
        return bool(self.store.get(name))

    def _token_name(self, provider: str, adapter: str = "") -> str:
        self._check_provider(provider)
        if (provider == "command") != bool(adapter):
            raise ValueError("a command token belongs to one adapter")
        return _TOKEN_PREFIX + provider + (f".{adapter}" if adapter else "")

    def _stored_token(self, provider: str, cfg: dict) -> Any:
        """The bootstrap credential of *provider* as a comparable value. For the command
        source: one per adapter its references use, and some adapters need none."""
        if provider != "command":
            return self.store.get(_TOKEN_PREFIX + provider)
        used = {str(ref.get("adapter")) for ref in (cfg.get("env") or {}).values() if isinstance(ref, dict)}
        return {ident: self.store.get(self._token_name(provider, ident)) or "" for ident in sorted(used) if ident}

    # ── claims ───────────────────────────────────────────────────────────────

    def claimants(self, name: str) -> list[str]:
        """Every enabled mapped source that has a reference for *name*, first claim first."""
        return [provider for provider in MAPPED
                if (cfg := self.configuration(provider)).get("enabled") and name in (cfg.get("env") or {})]

    def claims(self, name: str) -> bool:
        return bool(self.claimants(name))

    def mapped_names(self) -> set[str]:
        """Every name an enabled mapped source claims."""
        return {name for provider in MAPPED if (cfg := self.configuration(provider)).get("enabled")
                for name in (cfg.get("env") or {})}

    def reference_state(self, provider: str, name: str) -> tuple[ErrorKind | None, float | None]:
        """What the owner decided about one reference: revoked or past its end date (then
        its source is not even asked), and the seconds left until an end date."""
        meta = (self.configuration(provider).get("references") or {}).get(name) or {}
        if meta.get("revoked"):
            return ErrorKind.REVOKED, None
        ends = meta.get("expires_at")
        if ends is None:
            return None, None
        left = float(ends) - self.wall() if isinstance(ends, (int, float)) else 0.0
        return (None, left) if left > 0 else (ErrorKind.EXPIRED, None)

    def standing(self, provider: str, name: str) -> tuple[ErrorKind | None, float | None]:
        """:meth:`reference_state`, and whether *provider* has a stored token to ask with:
        everything about *name* that is known before its source is asked."""
        refusal, left = self.reference_state(provider, name)
        if refusal is None and not self._stored_token(provider, self.configuration(provider)):
            return ErrorKind.NOT_CONFIGURED, None
        return refusal, left

    def clear_cache(self) -> None:
        with self._lock:
            self._cache.clear()

    def known_value(self, name: str) -> str | None:
        with self._lock:
            entry = self._cache.get(name)
            return entry[0] if entry is not None and self.clock() < entry[1] else None

    def known_values(self) -> dict[str, str]:
        with self._lock:
            return {key: entry[0] for key, entry in self._cache.items() if self.clock() < entry[1]}

    def resolve(self, name: str, *, owner_id: str | None = None, background: bool = False,
                fresh: bool = False) -> str | None:
        if not valid_env_name(name):
            return None
        self._refresh_store()
        with self._lock:
            entry = self._cache.get(name)
            if not fresh and entry and self.clock() < entry[1]:
                value, _expires, provider, cache_owner = entry
                # A command adapter may need no token; a changed one already emptied the cache.
                current_token = provider == "command" or self.store.get(_TOKEN_PREFIX + provider)
                if ((cache_owner is None and current_token)
                        or (cache_owner == owner_id and not background
                            and self.sessions.get(owner_id, provider, touch=False))):
                    return value
        for provider in _PROVIDERS:
            cfg = self.configuration(provider)
            if not cfg.get("enabled"):
                continue
            mapped_claim = provider in MAPPED and name in (cfg.get("env") or {})
            if provider in MAPPED and not mapped_claim:
                continue
            refusal, left = self.reference_state(provider, name) if mapped_claim else (None, None)
            if refusal is not None:
                return None
            token = self._stored_token(provider, cfg)
            session = False
            if not token and not background:
                token = self.sessions.get(owner_id, provider)
                session = bool(token)
            if not token:
                if mapped_claim:
                    return None
                continue
            # 1Password references are read together, as before; the others one by one.
            asked = {name} if provider != "onepassword" else {
                key for key in cfg["env"] if self.reference_state(provider, key)[0] is None}
            result = self._fetch(provider, cfg, token, session=session, names=asked)
            if not self._still_configured(provider, cfg, token, result, owner_id=owner_id, session=session):
                return None
            if result.error_kind is not None:
                self._drop_cached(provider)
                if mapped_claim:
                    return None
                continue
            # The provider bootstrap credentials can never be sourced by themselves.
            try:
                ttl = min(max(float(cfg.get("cache_ttl_seconds", 60)), 0), 300)
            except (TypeError, ValueError):
                ttl = 60.0
            mapped = self.mapped_names() if provider not in MAPPED else set()
            with self._lock:
                for key in result.name_errors:
                    self._cache.pop(key, None)
                for key, value in result.secrets.items():
                    if key not in PROTECTED and value and key not in mapped and not result.warnings:
                        limits = [ttl, result.expires_in.get(key, ttl)]
                        if key == name and left is not None:
                            limits.append(left)
                        elif provider in MAPPED and key != name:
                            state, ends = self.reference_state(provider, key)
                            limits.append(0.0 if state is not None else ttl if ends is None else ends)
                        self._cache[key] = (value, self.clock() + min(limits), provider,
                                            owner_id if session else None)
            if name in result.secrets and name not in PROTECTED:
                return result.secrets[name]
            if mapped_claim:
                return None
        return None

    def _drop_cached(self, provider: str) -> None:
        with self._lock:
            for key, cached in tuple(self._cache.items()):
                if cached[2] == provider:
                    self._cache.pop(key, None)

    def _still_configured(self, provider: str, cfg: dict, token: Any, result: FetchResult, *,
                          owner_id: str | None = None, session: bool = False) -> bool:
        """Whether *result* may be used: a CLI process can revoke or rotate the source
        while its helper is running. The returned values are remembered for scrubbing
        either way, but a stale configuration or an expired session grants nothing."""
        for key, value in result.secrets.items():
            if key not in PROTECTED:
                self._remember(key, value)
        current_token = self._stored_token(provider, current_cfg := self.configuration(provider))
        session_current = self.sessions.get(owner_id, provider, touch=False) if session else None
        return not (current_cfg != cfg or (not session and current_token != token)
                    or (session and (current_token or session_current != token)))

    def resolve_names(self, names: set[str]) -> dict[str, Resolution]:
        """Ask, now, the mapped source of each of *names*, with stored credentials only: a
        claimed name always gets an answer, its value or why it has none. This is what the
        hub's provider and bot leases are made of."""
        self._refresh_store()
        answers: dict[str, Resolution] = {}
        for provider in MAPPED:
            cfg = self.configuration(provider)
            if not cfg.get("enabled"):
                continue
            mine = {name for name in (cfg.get("env") or {}) if name in names and name not in answers}
            ends: dict[str, float | None] = {}
            for name in sorted(mine):
                refusal, left = self.reference_state(provider, name)
                if refusal is not None:
                    answers[name] = Resolution(provider, error=refusal)
                else:
                    ends[name] = left
            if not ends:
                continue
            token = self._stored_token(provider, cfg)
            result = (self._fetch(provider, cfg, token, session=False, names=set(ends)) if token
                      else FetchResult(error_kind=ErrorKind.NOT_CONFIGURED))
            current = self._still_configured(provider, cfg, token, result)
            for name, left in ends.items():
                value = result.secrets.get(name) if result.error_kind is None and name not in PROTECTED else None
                if not current:          # the configuration moved under the call: ask again
                    answers[name] = Resolution(provider, error=ErrorKind.INTERNAL, superseded=True)
                elif value:
                    limits = [x for x in (left, result.expires_in.get(name)) if x is not None]
                    answers[name] = Resolution(provider, value, expires_in=min(limits) if limits else None)
                else:
                    answers[name] = Resolution(
                        provider, error=result.error_kind or result.name_errors.get(name) or ErrorKind.MISSING)
        return answers

    def claim_signature(self, provider: str, name: str) -> str:
        """What *provider* was asked for *name*: it changes when the owner points the name,
        or its source, somewhere else."""
        cfg = self.configuration(provider)
        settings = {key: value for key, value in cfg.items() if key not in ("env", "references")}
        return json.dumps([provider, settings, (cfg.get("env") or {}).get(name)], sort_keys=True)

    def resolve_bulk(self, names: set[str]) -> dict[str, Resolution]:
        """The values the bulk source holds for *names*; :class:`BulkUnavailable` when it
        could not be read."""
        self._refresh_store()
        cfg = self.configuration("bitwarden")
        token = self._stored_token("bitwarden", cfg)
        # Off unless the owner asked for it: a provider key that merely lies in the project
        # must not switch that provider on. Approved actions' handles do not need this.
        if not cfg.get("enabled") or cfg.get("hub_keys") is not True or not token or not names:
            return {}
        result = self._fetch("bitwarden", cfg, token, session=False)
        if result.error_kind is not None or not self._still_configured("bitwarden", cfg, token, result):
            raise BulkUnavailable(result.error_kind or ErrorKind.NETWORK)
        return {name: Resolution("bitwarden", value) for name, value in result.secrets.items()
                if name in names and value and name not in PROTECTED}

    def fetch_report(self, provider: str, *, owner_id: str | None = None) -> FetchResult:
        self._check_provider(provider)
        self._refresh_store()
        cfg = self.configuration(provider)
        if not cfg.get("enabled"):
            return FetchResult(error=f"{provider} is disabled")
        token = self._stored_token(provider, cfg)
        session = False
        if not token:
            token = self.sessions.get(owner_id, provider)
            session = bool(token)
        refused = {name: state for name in (cfg.get("env") or {}) if provider in MAPPED
                   and (state := self.reference_state(provider, name)[0]) is not None}
        names = None if provider not in MAPPED or not refused else set(cfg["env"]) - set(refused)
        result = (self._fetch(provider, cfg, token or "", session=session, names=names)
                  if names is None or names else FetchResult())
        result.name_errors.update(refused)
        for key in PROTECTED:
            result.secrets.pop(key, None)
        for name, value in result.secrets.items():
            self._remember(name, value)
        return result

    def _fetch(self, provider: str, cfg: dict, token: Any, *, session: bool,
               names: set[str] | None = None) -> FetchResult:
        """Ask one source, for *names* only when they are given (mapped sources)."""
        if names is not None and provider in MAPPED:
            cfg = {**cfg, "env": {name: ref for name, ref in (cfg.get("env") or {}).items() if name in names}}
        if provider == "onepassword":
            return onepassword.fetch(cfg, token, self.runner, session=session)
        if provider == "vault":
            return vault.fetch(cfg, token, self.vault_get, wall=self.wall)
        if provider == "command":
            return command.fetch(cfg, token or {}, self.command_runner)
        return bitwarden.fetch(cfg, token, self.runner)

    @staticmethod
    def _check_provider(provider: str) -> None:
        if provider not in _PROVIDERS:
            raise ValueError("unknown secret source")
