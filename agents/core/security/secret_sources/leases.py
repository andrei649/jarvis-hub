"""Provider and bot keys held outside Nerva, leased to the running hub.

The secret broker resolves a ``{{secret:NAME}}`` handle when an approved action runs. A
model provider's key or the Telegram bot token has no such moment: the code that uses it
reads it by name through ``env_config``. This module gives those reads the same broker's
sources. For each name the owner mapped to a source (``nerva secrets … set NAME …``) it
keeps a *lease*: the value in memory, until it ends. The rules:

* **The source is the only home of a mapped name.** ``.env``, a key stored in the HUD and
  any other source are not read for it; they are reported as conflicts (:func:`describe`).
* **No live lease, no value.** A source that answers "missing", "expired", "revoked" or
  "refused" ends the lease with that answer. One that cannot be reached ends it when it
  runs out (``lease_seconds``, 5 minutes unless set): the lease is never extended, and
  nothing is written to disk to survive it.
* **A bulk source fills gaps only, and only when asked.** With ``setup --hub-keys``, a name
  found in the Bitwarden Secrets Manager project is used when neither the environment nor
  the HUD supplies it.
* **The owner's own decisions need no source.** A name revoked, past its end date, taken off
  its source or pointed elsewhere loses its value before any source is asked
  (:meth:`CredentialLeases.decide`), also while a source hangs and a refresh is running.
* **An ended value is refused on the wire too.** A client built before a key was rotated,
  revoked or bound still holds the old text, a source's or the copy in ``.env``. The model,
  plugin and Telegram request hooks stop a request that carries it: a plugin's anywhere in
  the built request (``outgoing``), the other two in the address and the headers.

Only names the hub already declares as provider or channel keys (``integration_keys``), and
the :data:`READ_AT_USE` ones, can be leased, so a mapping cannot set any other of the hub's
variables. Values are never placed in ``os.environ``, logged or written anywhere.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from pathlib import Path

import httpx

from agents.core.env_config import env_str, in_use

from . import outgoing
from .base import UNREACHABLE, ErrorKind, Resolution
from .registry import MAPPED, BulkUnavailable, ExternalSecretSources

logger = logging.getLogger("jarvis.security.secret_leases")

DEFAULT_LEASE_SECONDS = 300.0
MIN_LEASE_SECONDS = 5.0
MAX_LEASE_SECONDS = 900.0
#: How soon a name without a live value is asked for again.
RETRY_SECONDS = 30.0
MAX_WITHDRAWN = 1024
#: A withdrawn text shorter than this is not searched for in requests: it would match
#: ordinary words. Real provider and bot keys are far longer.
MIN_WITHDRAWN = 8
PENDING = "pending"
#: Read when an approved action uses it, and by nothing else.
ON_USE = "on_use"
#: Provider keys leased whether or not a panel sets them, read through ``env_config`` each
#: time they are used. The other credentials Nerva's plugins read once, at the start, are not leased: :func:`describe` says
#: that a copy of one in the environment is still what those plugins read.
READ_AT_USE = frozenset({"ELEVENLABS_API_KEY", "FISH_AUDIO_API_KEY", "KREA_API_KEY"})
#: Names a library that Nerva uses takes from the environment itself, whatever the name is
#: bound to, and what for: the owner's list says that such a copy is still read.
READ_BY_LIBRARIES = {"HF_TOKEN": "the speech model download"}  # nosec B105 - what reads the variable, not a value
#: The states of a copy in ``.env`` or the HUD that is not in use although no source claims it.
REPLACED, ENDED = "replaced", "ended"
#: The provider of a name whose stored mapping can no longer be read.
UNREADABLE = "unreadable"


class WithdrawnCredential(PermissionError):
    """A request carried a key that ended at its source, or a copy of a bound name; it was stopped."""


@dataclass(frozen=True)
class Lease:
    provider: str
    signature: str = ""
    value: str | None = field(default=None, repr=False)
    error: ErrorKind | None = None
    ends: float = 0.0          # monotonic
    checked: float | None = None   # wall clock

    def live(self, now: float) -> bool:
        return self.value is not None and now < self.ends


def lease_seconds(cfg: dict) -> float:
    try:
        return min(max(float(cfg.get("lease_seconds", DEFAULT_LEASE_SECONDS)), MIN_LEASE_SECONDS), MAX_LEASE_SECONDS)
    except (TypeError, ValueError):
        return DEFAULT_LEASE_SECONDS


def _store_path() -> Path:
    from agents.core import integration_keys

    return integration_keys._store_path()


def leasable_names() -> frozenset[str]:
    """The provider and channel keys the hub declares (the Integrations and Channels panels'
    and :data:`READ_AT_USE`). Not the owner's apps for a sign-in (``ACCOUNT_APPS``): the code
    that signs in reads those from the environment itself, so a source would not be the only
    place they come from. Nor an account's token given by hand (``OWNER_KEYS``), which is read
    once, at start."""
    from agents.core import integration_keys, integrations_catalog

    apps = {name for app in integrations_catalog.ACCOUNT_APPS for name in integrations_catalog.app_names(app)}
    return integration_keys._allowed_names()[0] - apps - integration_keys.OWNER_KEYS.keys() | READ_AT_USE


def _readers() -> list[tuple[str, ...]]:
    """The key names each provider reads, in its order."""
    from agents.core import integrations_catalog

    return [tuple(entry.keys) for entry in integrations_catalog.entries()]


def _several(name: str) -> str:
    """The variable that holds several keys of *name*'s provider (``<NAME>S``, read by every
    provider with a key pool), when it is set, else "". Those are copies too: none of them is
    read once the name is bound."""
    if not env_str(f"{name}S").strip():              # no such name is ever leased itself
        return ""
    from agents.core.llm.key_pools import pooled_profiles

    return f"{name}S" if any(profile.auth_env == name for profile in pooled_profiles()) else ""


def list_of(name: str) -> str:
    """The key name whose provider reads several keys from the variable *name* (:func:`_several`
    seen from the other side), or ""."""
    if not name.endswith("S"):
        return ""
    from agents.core.llm.key_pools import pooled_profiles

    return name[:-1] if any(profile.auth_env == name[:-1] for profile in pooled_profiles()) else ""


def _read_now() -> set[str]:
    """Every key some variable of the hub's environment holds now, those of a list each, and the
    ones the owner gave a key pool, an MCP server or a credential setting as such."""
    from agents.core.env_config import credential_values
    from agents.core.env_provenance import masked
    from agents.core.llm.auth_rotation import _split_keys

    found = set()
    for name, value in credential_values(masked, min_length=MIN_WITHDRAWN):
        found.update([value.strip()], _split_keys(value) if list_of(name) else ())
    return found | _given_elsewhere()


def _given_elsewhere() -> set[str]:
    from agents.core import settings_db
    from agents.core.llm import key_pools
    from agents.core.mcp.catalog import SECRET_PREFIX

    found = set()
    try:
        store = key_pools._store()               # the one that stays open
        for name in store.names():
            if name.startswith((key_pools.KEY_PREFIX, SECRET_PREFIX)):
                found.add((store.get(name) or "").strip())
        for category, key in settings_db._SPEC:
            if key in settings_db.SECRET_KEYS:
                found.add(str(settings_db.get_value(category, key, "") or "").strip())
    except Exception as exc:  # noqa: BLE001 — what cannot be read keeps no old key in use
        logger.debug("the hub's own keys cannot be read (%s)", type(exc).__name__)
    return found - {""}


def _copies(name: str) -> set[str]:
    """Every key the hub's environment holds for *name*'s provider under that name."""
    found = {(in_use(name, os.environ.get(name)) or "").strip()}
    if several := _several(name):
        from agents.core.llm.auth_rotation import _split_keys

        found.update(_split_keys(env_str(several)))
    return found - {""}


class CredentialLeases:
    def __init__(self, *, store_path: Callable[[], Path] = _store_path,
                 names: Callable[[], Iterable[str]] = leasable_names,
                 clock: Callable[[], float] = time.monotonic, wall: Callable[[], float] = time.time,
                 sources: ExternalSecretSources | None = None):
        self._store_path = store_path if sources is None else lambda: sources.store.path
        self._names = names
        self._clock = clock
        self._wall = wall
        self.sources = sources
        self._rows: dict[str, Lease] = {}
        self._bulk_shadowed: dict[str, str] = {}
        self._handles: dict[str, tuple[str, ErrorKind | None, float]] = {}
        self._published: dict[str, str | None] = {}
        self._withdrawn: dict[str, str] = {}     # a source's value that ended -> its name
        self._superseded: dict[str, str] = {}    # the part of it a stored secret's change put there (H272)
        self._set_aside: dict[str, str] = {}     # a copy a binding put out of use -> the bound name
        self._groups: list[tuple[str, ...]] = []
        self._leasable: frozenset[str] = frozenset()
        self._ticking = threading.Lock()
        self._deciding = threading.RLock()       # held to replace ``_rows``; never while a source is asked
        self._refreshing = threading.Lock()
        self._publishing = threading.Lock()
        self._stamp: object = None
        self._due = 0.0

    # ── reads (any thread, no I/O) ───────────────────────────────────────────

    def read(self, name: str) -> tuple[bool, str | None]:
        row = self._rows.get(name)
        if row is None:
            return False, None
        return True, row.value if row.live(self._clock()) else None

    def bound(self, name: str) -> bool:
        """Whether the owner mapped *name* to a source, so that no copy elsewhere is read."""
        row = self._rows.get(name)
        return row is not None and row.provider != "bitwarden"

    def homes(self, names: Iterable[str]) -> tuple[str, ...]:
        """Which of the *names* one provider reads may supply its key: the bound ones when
        there are any, so an alias left in ``.env`` does not stand in for a revoked key."""
        names = tuple(names)
        return tuple(name for name in names if self.bound(name)) or names

    def provider(self, name: str) -> str | None:
        row = self._rows.get(name)
        return row.provider if row is not None else None

    def _replaced_by(self, name: str, groups: Iterable[tuple[str, ...]], bound: Callable[[str], bool]) -> str | None:
        """The bound name that every provider which reads *name* uses instead of it, if any:
        :meth:`homes` seen from the other side."""
        if bound(name):
            return None
        others = [next((other for other in names if bound(other)), None) for names in groups if name in names]
        return others[0] if others and all(others) else None

    def ended(self) -> dict[str, str]:
        """``{value: name}`` of every key that may not be sent now: its lease ended, or it is
        a copy of a name that a source answers for now. A name taken off its source gives the
        same text back, once ``.env`` or the HUD supplies it."""
        if not (self._withdrawn or self._set_aside or self._rows):
            return {}
        now, rows = self._clock(), dict(self._rows)
        found = {value: name for value, name in list(self._withdrawn.items())
                 if name in rows or value not in _copies(name)}
        if self._set_aside:
            # What some name reads now: a live lease, or a copy of a name no source claims.
            read = {row.value for row in rows.values() if row.live(now)}
            read.update(*(_copies(name) for name in self._leasable
                          if name not in rows and not self._replaced_by(name, self._groups, self.bound)))
            for value, name in list(self._set_aside.items()):
                if value not in read:
                    found.setdefault(value, name)
        for name, row in rows.items():
            if row.value and len(row.value) >= MIN_WITHDRAWN and not row.live(now):
                found.setdefault(row.value, name)
        return found

    def replaced(self, name: str, old: str | None, new: str | None) -> None:
        """H272 — the variable *name*, which names a stored secret, read *old* and reads *new*:
        a client built with *old* may not send it any more. A list of keys is taken key by key,
        and a key that the hub still holds for something else (:func:`_read_now`) stays in use."""
        from agents.core.llm.auth_rotation import _split_keys

        several = bool(list_of(name))
        before, after = ((_split_keys(text) if several else [text]) if text else [] for text in (old, new))
        kept = _read_now() if before else set()
        for value in before:
            if len(value) >= MIN_WITHDRAWN and value not in kept:
                self._withdrawn[value] = self._superseded[value] = name
        for value in after:
            self._withdrawn.pop(value, None)
        while len(self._superseded) > MAX_WITHDRAWN:
            self._superseded.pop(next(iter(self._superseded)))

    def give_back(self) -> None:
        """H272 — a key :meth:`replaced` put out of use may be sent again once the owner gives it
        to another variable, pool, server or setting. A source's own refusal stays."""
        if not self._superseded:
            return
        read, rows = _read_now(), self._rows
        for value, name in list(self._superseded.items()):
            if self._withdrawn.get(value) != name or name in rows:
                self._superseded.pop(value, None)
            elif value in read:
                self._superseded.pop(value, None)
                self._withdrawn.pop(value, None)

    def withdrawn(self, text: str) -> str | None:
        """The name of a key in *text* that may not be sent any more (:meth:`ended`), or None."""
        return outgoing.carried([text.encode()], self.ended())

    # ── refresh (a worker thread) ────────────────────────────────────────────

    def adopt(self, sources: ExternalSecretSources) -> ExternalSecretSources:
        """One set of sources per hub: the secret broker's and these leases'. Answers the
        set to use, so the broker redacts what a lease resolved."""
        if sources.store.path != self._store_path():
            return sources
        if self.sources is None or self.sources.store.path != sources.store.path:
            self.sources = sources
        return self.sources

    def _current_sources(self) -> ExternalSecretSources | None:
        path = self._store_path()
        if self.sources is None or self.sources.store.path != path:
            self.sources = None
            if path.exists():            # no store, no sources: none is created to look
                from agents.core.secrets import SecretStore

                self.sources = ExternalSecretSources(SecretStore(path=path), wall=self._wall)
        return self.sources

    def _check_store(self) -> None:
        """Raise when the store's file is damaged. ``SecretStore`` reads such a file as an
        empty one, and here that would look like "nothing is mapped"."""
        path = self._store_path()
        if path.exists() and not isinstance(json.loads(path.read_bytes().decode("utf-8")), dict):
            raise ValueError("not a secret store")

    def _store_stamp(self) -> object:
        try:
            info = self._store_path().stat()
        except OSError:
            return None
        return info.st_ino, info.st_mtime_ns, info.st_size

    def tick(self, *, now: bool = False) -> set[str]:
        """Refresh when it is due, asked for (*now*) or the owner changed something, then
        :meth:`publish`. One at a time, so the caller that asked is told what changed. It
        waits for the slowest source: :meth:`decide` does not."""
        with self._ticking:
            if now or self._clock() >= self._due or self._store_stamp() != self._stamp:
                return self._refresh_now(publish=True)
            return self.publish()

    def refresh(self) -> None:
        """Ask every source now. Never raises: a name whose source cannot answer is refused."""
        self._refresh_now()

    def _refresh_now(self, *, publish: bool = False) -> set[str]:
        with self._refreshing:
            self._stamp = self._store_stamp()
            names = self._leasable = frozenset(self._names())
            try:
                self._groups = _readers()
                rows, before = self._ask(names)
            except Exception as exc:  # noqa: BLE001 - the stored configuration cannot be read
                rows, before = self._unreadable(exc), {}
            # Together: a decision made meanwhile is neither overwritten nor told twice.
            with self._deciding:
                self._settle(rows, before)
                return self.publish() if publish else set()

    def decide(self) -> set[str]:
        """Apply what the owner's store says by itself (:meth:`_decided`) without asking any
        source, and :meth:`publish` that. For the time a refresh is running: it neither waits
        for the refresh nor is undone by it. Never raises."""
        with self._deciding:
            self._settle(self._rows, {})
            now = self._clock()
            return self.publish({name for name in self._rows.keys() | self._published.keys()
                                 if name not in self._rows or not self._rows[name].live(now)})

    def _settle(self, rows: dict[str, Lease], before: dict[str, Lease]) -> None:
        """Put *rows* in effect, after what the owner decided until now. *before* is what the
        refresh that made them started from: a lease it only kept, and which ended
        meanwhile, stays ended."""
        for name, old in before.items():
            if rows.get(name) is old and self._rows.get(name) is not old:
                rows = {**rows, name: self._rows.get(name) or Lease(old.provider)}
        try:
            rows = self._decided(rows)
        except Exception as exc:  # noqa: BLE001 - the stored configuration cannot be read
            rows = self._unreadable(exc)
        now = self._clock()
        held = {row.value for row in rows.values() if row.live(now)}
        for name, old in self._rows.items():
            if old.value and old.value not in held and len(old.value) >= MIN_WITHDRAWN:
                self._withdrawn[old.value] = name        # first: no request slips in between
        self._rows = rows
        self._put_aside()

    def _unreadable(self, exc: Exception) -> dict[str, Lease]:
        if not any(row.provider == UNREADABLE for row in self._rows.values()):
            logger.warning("external key sources cannot be read (%s)", type(exc).__name__)
        self._due = self._clock() + RETRY_SECONDS
        return {name: Lease(UNREADABLE, error=ErrorKind.REFUSED, checked=self._wall())
                for name in self._maybe_mapped(self._leasable)}

    def _decided(self, rows: dict[str, Lease]) -> dict[str, Lease]:
        """*rows* after everything the store settles without a request: a name it refuses
        (revoked, past its end date, no stored token) has no value; a name newly claimed, or
        pointed somewhere else, has none until its source answers; a name no source claims
        any more is gone, so ``.env`` or the HUD supplies it again."""
        self._check_store()
        sources = self._current_sources()
        if not self._store_path().exists() and any(self.bound(name) for name in self._rows):
            raise FileNotFoundError("the secret store is gone")
        if sources is None:
            return {}
        now, decided = self._clock(), {}
        for name in sources.mapped_names() & self._leasable:
            provider = next(iter(sources.claimants(name)), None)
            if provider is None:             # taken off since the line above
                continue
            signature, row = sources.claim_signature(provider, name), rows.get(name)
            refusal, left = sources.standing(provider, name)
            if row is None or (row.provider, row.signature) != (provider, signature):
                row = Lease(provider, signature)
            if refusal is not None and row.error != refusal:
                row = Lease(provider, signature, error=refusal, checked=self._wall())
            elif left is not None and row.ends > now + left:
                row = replace(row, ends=now + left)
            decided[name] = row
        decided.update((name, row) for name, row in rows.items()
                       if name not in decided and row.provider == "bitwarden"
                       and row.signature == sources.claim_signature("bitwarden", name))
        return decided

    def _maybe_mapped(self, names: frozenset[str]) -> set[str]:
        """The names that may not fall back to an older copy while the mapping cannot be
        read: every one when the file still holds a mapping (the entry's own name is not
        encrypted), else those this hub had bound."""
        from .registry import _CONFIG_PREFIX

        try:
            raw = self._store_path().read_bytes()
        except OSError:
            raw = b""
        if any((_CONFIG_PREFIX + provider).encode() in raw for provider in MAPPED):
            return set(names)
        return {name for name in self._rows if self.bound(name)}

    def _ask(self, names: frozenset[str]) -> tuple[dict[str, Lease], dict[str, Lease]]:
        """What the sources answer now, and the leases this started from."""
        with self._deciding:
            # A slow source must not leave an older copy, or a key the owner ended, in use.
            self._settle(self._rows, {})
            before = self._rows
        self._check_store()
        sources = self._current_sources()
        if sources is None:
            self._due = self._clock() + RETRY_SECONDS
            return {}, before
        mapped = sources.mapped_names() & names
        # Taken before asking: an answer belongs to the reference it was asked for.
        asked = {name: {provider: sources.claim_signature(provider, name) for provider in sources.claimants(name)}
                 for name in mapped}
        rows = {name: self._lease(sources, answer, asked[name].get(answer.provider, ""), before.get(name))
                for name, answer in (sources.resolve_names(mapped) if mapped else {}).items()}
        bulk, self._bulk_shadowed = self._bulk(sources, names - mapped, before)
        rows.update(bulk)
        waits = [RETRY_SECONDS if row.value is None or row is before.get(name)
                 else max(MIN_LEASE_SECONDS, row.ends - self._clock()) / 2 for name, row in rows.items()]
        self._due = self._clock() + min(waits, default=RETRY_SECONDS)
        return rows, before

    def _lease(self, sources, answer: Resolution, signature: str, old: Lease | None) -> Lease:
        now = self._clock()
        if answer.value is None:
            if ((answer.error in UNREACHABLE or answer.superseded)
                    and old is not None and old.signature == signature and old.live(now)):
                return old               # not extended: it still ends when it was going to
            return Lease(answer.provider, signature, error=answer.error or ErrorKind.MISSING, checked=self._wall())
        length = lease_seconds(sources.configuration(answer.provider))
        if answer.expires_in is not None:
            length = min(length, answer.expires_in)
        return Lease(answer.provider, signature, answer.value, ends=now + length, checked=self._wall())

    def check_handles(self) -> None:
        """Ask the sources, now, about the mapped names only approved actions use. Their
        values are not kept here; whether there is one is what the owner's list shows."""
        sources, names = self._current_sources(), frozenset(self._names())
        if sources is None:
            return
        self._handles = {
            name: (sources.claim_signature(answer.provider, name), answer.error, self._wall())
            for name, answer in sources.resolve_names(sources.mapped_names() - names).items()}

    def _bulk(self, sources, names: frozenset[str], before: dict[str, Lease]) -> tuple[dict[str, Lease], dict[str, str]]:
        signatures = {name: sources.claim_signature("bitwarden", name) for name in names}
        try:
            found = sources.resolve_bulk(set(names))
        except BulkUnavailable as exc:
            now = self._clock()
            kept = {name: row for name, row in before.items()
                    if row.provider == "bitwarden" and row.live(now) and exc.kind in UNREACHABLE}
            return kept, dict(self._bulk_shadowed)
        shadowed = {name: "bitwarden" for name in found if (os.environ.get(name) or "").strip()}
        return ({name: self._lease(sources, answer, signatures[name], None) for name, answer in found.items()
                 if name not in shadowed}, shadowed)

    def _put_aside(self) -> None:
        """Remember the copies in the environment that a binding put out of use, from the
        moment the name is claimed: a client that runs on one was not built from a lease."""
        for name in sorted(self._leasable):
            home = name if self.bound(name) else self._replaced_by(name, self._groups, self.bound)
            for value in _copies(name) if home else ():
                if len(value) >= MIN_WITHDRAWN:
                    self._set_aside[value] = home
        while len(self._set_aside) > MAX_WITHDRAWN:
            self._set_aside.pop(next(iter(self._set_aside)))

    def publish(self, only: set[str] | None = None) -> set[str]:
        """The names (among *only*, when given) the hub reads differently since they were last
        told: another value, or a claim that came or went. The second counts by itself,
        because an unclaimed name is read from ``.env`` or the HUD: one bound to a source
        that has no value lost its key, and one taken off such a source has it back. A
        source's value that is no longer any name's is withdrawn (:meth:`withdrawn`)."""
        with self._publishing:
            now = self._clock()
            self._put_aside()
            # An unreadable store claims every name it might hold; one without a copy anywhere
            # reads as unset before and after.
            reads = {name: row.value if row.live(now) else None for name, row in list(self._rows.items())
                     if row.provider != UNREADABLE or name in self._published or _copies(name)}
            if only is not None:
                reads = {name: value for name, value in reads.items() if name in only} | {
                    name: value for name, value in self._published.items() if name not in only}
            changed = {name for name in reads.keys() | self._published.keys()
                       if name not in reads or name not in self._published or reads[name] != self._published[name]}
            for name in changed:
                old = self._published.get(name)
                if old and len(old) >= MIN_WITHDRAWN:
                    self._withdrawn[old] = name
            for row in list(self._rows.values()):
                if row.live(now):
                    self._withdrawn.pop(row.value, None)
            while len(self._withdrawn) > MAX_WITHDRAWN:
                self._withdrawn.pop(next(iter(self._withdrawn)))
            self._published = reads
            return changed

    def readings(self) -> dict[str, str | None]:
        """What :meth:`publish` last told: ``{claimed name: its value or None}``."""
        return dict(self._published)

    def forget(self) -> None:
        self._rows, self._published, self._withdrawn, self._bulk_shadowed, self._handles = {}, {}, {}, {}, {}
        self._superseded = {}
        self._set_aside, self._groups, self._leasable = {}, [], frozenset()
        self.sources, self._stamp, self._due = None, None, 0.0

    # ── what the owner sees ──────────────────────────────────────────────────

    def describe(self) -> list[dict]:
        """One row per key that has a home: the source that answers for it, whether it has a
        usable value now, and every other place that also holds it. ``still_read`` are those of
        the other places something does read: a key the hub's own code uses and an approved
        action's ``{{secret:NAME}}`` can have different homes, and ``library`` names the part
        that takes the copy in the environment by itself (:data:`READ_BY_LIBRARIES`).
        ``replaced_by`` is the bound name its provider reads instead of this one. Names, places
        and states only; never a value, a reference or a token."""
        from agents.core import integration_keys

        self._check_store()
        sources = self._current_sources()
        names = frozenset(self._names())
        mapped = sources.mapped_names() if sources is not None else set()
        stored = set(sources.store.names()) if sources is not None else set()
        now, rows, groups = self._clock(), [], _readers() if mapped & names else []
        for name in sorted(names | mapped):
            row, leased = self._rows.get(name), name in names
            homes = sources.claimants(name) if name in mapped else (
                [UNREADABLE] if row is not None and row.provider == UNREADABLE else [])
            managed = ["managed"] if integration_keys.admin_managed(name) else []
            env = ["env"] if not managed and (integration_keys.env_owned(name)
                                              or bool(_several(name))) else []
            hub = ["hub"] if integration_keys.KEY_PREFIX + name in stored else []
            broker = ["broker"] if name in stored else []
            bulk = ["bitwarden"] if name in self._bulk_shadowed or (row and row.provider == "bitwarden") else []
            # What the hub's own code reads, and what an approved action reads, in their orders.
            own = managed + (homes if leased else []) + env + hub + bulk
            action = homes or broker or bulk
            places = list(dict.fromkeys((own if leased else homes + own) + broker))
            if not places:
                continue
            read = {(own or [""])[0], (action or [""])[0]}
            first = places[0]
            library = READ_BY_LIBRARIES.get(name) if "env" in places[1:] else None
            if library:
                read.add("env")
            instead = (self._replaced_by(name, groups, (mapped & names).__contains__)
                       if first in ("env", "hub") and leased else None)
            rows.append({
                "name": name, "source": first,
                "state": REPLACED if instead else self._state(sources, name, first, leased),
                "kind": "key" if leased else "handle", "conflicts": places[1:],
                "still_read": [place for place in places[1:] if place in read],
                "library": library, "replaced_by": instead,
                "checked_at": row.checked if row is not None else self._handles.get(name, ("", None, None))[2],
                "seconds_left": round(row.ends - now) if row is not None and row.live(now) else None,
            })
        return rows

    def _state(self, sources, name: str, first: str, leased: bool) -> str:
        row = self._rows.get(name)
        if first in MAPPED and (row is None or not row.live(self._clock())):
            refusal = sources.reference_state(first, name)[0]
            if refusal is not None:      # the owner's own decision: known without asking
                return str(refusal)
        if first in MAPPED and not leased:
            signature, error, _checked = self._handles.get(name, ("", None, None))
            if first == "onepassword" and error == ErrorKind.NOT_CONFIGURED:
                return ON_USE            # no stored token: the owner's own session answers then
            return str(error) if error and signature == sources.claim_signature(first, name) else ON_USE
        if first == "broker":            # the hub's own code does not read that store
            return ON_USE
        if first in (*MAPPED, "bitwarden", UNREADABLE):
            if row is not None and row.live(self._clock()):
                return "ok"
            if row is not None and row.error:
                return str(row.error)
            return PENDING if row is None or row.value is None else str(ErrorKind.EXPIRED)
        if first == "managed":
            return "ok"
        if self.bound(name):
            return PENDING               # taken off its source, not applied yet
        # The same text ended at another name's source: requests that carry it are stopped.
        ended = _copies(name) and all(self.withdrawn(value) for value in _copies(name))
        return ENDED if ended else "ok"


#: The hub's own leases. Empty, and not installed, until :func:`start`.
LEASES = CredentialLeases()


def start() -> None:
    """Let ``env_config`` read these leases. Called once by an entry point, before the
    first key is read; :meth:`CredentialLeases.refresh` fills them."""
    from agents.core import env_config

    env_config.set_external_reader(LEASES.read)


def stop() -> None:
    from agents.core import env_config

    env_config.set_external_reader(None)
    LEASES.forget()


def running() -> bool:
    from agents.core import env_config

    return env_config._EXTERNAL is not None


def refusal(name: str) -> str:
    return f"the key for {name} is not the one its secret source supplies now"


def refuse_withdrawn(url: object, headers: Iterable[tuple[str, str]] = ()) -> None:
    """Raise :class:`WithdrawnCredential` when the address or a header carries a key whose
    lease has ended. It names the variable, never the value."""
    name = outgoing.carried([str(url).encode(), *(str(value).encode() for _key, value in headers)], LEASES.ended())
    if name is not None:
        raise WithdrawnCredential(refusal(name))


async def check_request(request: httpx.Request, stop: Callable[[str], None]) -> None:
    """Call *stop* (which raises) with the name of an ended key that is anywhere in a built
    *request*: address, headers and body, in whatever way it was given. A body that is
    read only while it is sent is checked then (:class:`outgoing.CheckedStream`)."""
    ended = LEASES.ended()
    if not ended:
        return
    parts = [str(request.url).encode(), *(part for pair in request.headers.raw for part in pair)]
    try:
        parts.append(request.content)
    except httpx.RequestNotRead:
        request.stream = outgoing.CheckedStream(request.stream, ended, stop)
    name = await outgoing.find(parts, ended)
    if name is not None:
        stop(name)
