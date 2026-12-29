"""
auth_rotation.py — H12.20 Auth-profile rotation + failover for cloud LLM backends.

A cloud provider can be given **several** API keys / accounts; the
pool rotates to the next healthy key when one fails with a rotatable error
(401/403 auth, 402 billing, 429 rate-limit/quota). A failed key goes into an
exponential cooldown and is retried later — so a single rate-limited or expired key
no longer takes the whole cloud tier down. An account that is out of credit (402)
rests for an hour (H596); any other failure — a 5xx, a timeout, a request the provider
judged invalid — rests no key and is never sent again under another account.

* **Backward compatible.** A pool built from a single key behaves exactly like the
  old single-key backend (one profile, no rotation).
* **Self-contained + offline-testable.** No network, no clock dependency (an
  injectable ``clock`` makes cooldown deterministic in tests).

Keys are read from the environment: a comma/whitespace-separated ``*_API_KEYS``
(multi) falling back to the single ``*_API_KEY``; ``key_pools`` adds the ones the owner
keeps in the hub and leaves out the ones the owner removed (H372).

* **Which key a turn takes** is the pool's :data:`STRATEGIES` choice (H033). Every strategy
  keeps a conversation on the key it started with while that key is usable: a provider's
  prompt cache belongs to one account, so a key change in the middle costs the whole cache.
  A conversation that had to move stays where it moved to. The binding outlives a change of strategy, a re-detect (:meth:`AuthProfilePool.continue_from`)
  and, with a ``ledger``, a restart.
* **Every refusal is recorded**, for a pool of one key as well, with its status, reason and
  the rest it earned; the ``ledger`` keeps the rests too.
"""

from __future__ import annotations

import hashlib
import math
import random
import re
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Callable, Optional

# Status codes that mean "this credential is the problem — try another one".
# H596: 402 is a billing refusal (Anthropic's ``billing_error``): the account behind
# the key is out of credit, so the request was not served and another key may serve it.
_ROTATABLE_STATUS = frozenset({401, 402, 403, 429})

_BASE_COOLDOWN = 30.0      # seconds, first failure
_MAX_COOLDOWN = 900.0      # cap (15 min)
# H596 — an account that is out of credit does not refill in seconds: a key refused for
# billing rests for an hour before the pool asks it again.
_BILLING_STATUS = 402
_BILLING_COOLDOWN = 3600.0


#: H033 — how a pool picks the key for new work.
STRATEGIES = ("fill_first", "round_robin", "least_used", "random")
DEFAULT_STRATEGY = "fill_first"
#: Conversations whose key is remembered (the least recently used one is forgotten).
_MAX_AFFINITY = 1024
#: How often the stored binding of a conversation that goes on is marked as used, in seconds.
_AFFINITY_REFRESH = 3600.0
#: A shorter value than this shows none of its characters: four of them would be most of it.
_HINT_MIN_LENGTH = 12

#: A 400 is reported only when the provider says in it that the key is bad (``key_pools.refusal_of``).
_REASONS = {400: "rejected", 401: "rejected", 402: "billing", 403: "forbidden", 429: "rate_limit"}
REMEDIES = {
    "rejected": "the provider does not accept this key: replace it, or remove it from the pool",
    "billing": "the account is out of credit: add credit, then clear the rest to use the key again now",
    "forbidden": "the provider refuses this account access: check its plan or permissions",
    "rate_limit": "the provider is limiting this key: nothing to do, it is used again when the rest ends",
    "failed": "a request with this key failed: nothing to do, it is used again when the rest ends",
}


def key_id(provider: str, key: str) -> str:
    """The name a key is managed under: stable across restarts and reordering, and derived
    from a one-way hash, so it says nothing about the key."""
    return hashlib.sha256(f"{provider}\0{key}".encode()).hexdigest()[:10]


def key_hint(key: str) -> str:
    """The masked form of a key: its first four characters, or none for a short value."""
    if not key:
        return ""
    return (key[:4] if len(key) >= _HINT_MIN_LENGTH else "") + "…"


def is_rotatable_status(status: int) -> bool:
    """True for auth/billing/quota/rate-limit statuses that warrant trying another key."""
    return status in _ROTATABLE_STATUS


def _split_keys(raw: str) -> list[str]:
    """Parse a multi-key env value (comma / whitespace / newline separated)."""
    return [k for k in re.split(r"[,\s]+", (raw or "").strip()) if k]


@dataclass(frozen=True, slots=True)
class AuthLease:
    """Immutable credential snapshot for one provider request attempt."""

    profile_id: str
    api_key: str = field(repr=False)


class AuthProfile:
    """One credential + its health (failure count, cooldown, why it rests)."""

    __slots__ = ("id", "api_key", "failures", "cooldown_until", "reason", "last_status",
                 "uses", "source", "label", "key_id")

    def __init__(self, profile_id: str, api_key: str, *, source: str = "", label: str = "",
                 key_id: str = "") -> None:
        self.id = profile_id
        self.api_key = api_key
        self.failures = 0
        self.cooldown_until = 0.0
        self.reason = ""
        self.last_status: Optional[int] = None
        self.uses = 0
        self.source = source
        self.label = label
        self.key_id = key_id


class AuthProfilePool:
    """Ordered credentials for one provider, with rotation + cooldown."""

    def __init__(self, keys: Optional[list[str]] = None, provider: str = "",
                 base_cooldown: float = _BASE_COOLDOWN, max_cooldown: float = _MAX_COOLDOWN,
                 clock: Callable[[], float] = time.monotonic, *,
                 strategy: str = DEFAULT_STRATEGY, ledger=None) -> None:
        self.provider = provider
        self.strategy = strategy if strategy in STRATEGIES else DEFAULT_STRATEGY
        self._base = base_cooldown
        self._max = max_cooldown
        self._clock = clock
        self._ledger = ledger
        self._successor: Optional["AuthProfilePool"] = None    # the pool that replaced this one
        self._active = 0
        self._last = -1                       # round_robin: the key handed out last
        # conversation → (profile id, when the ledger last heard of it, None for never here)
        self._affinity: OrderedDict[str, tuple[str, Optional[float]]] = OrderedDict()
        self._lock = threading.RLock()
        seen: set[str] = set()
        self._profiles: list[AuthProfile] = []
        for i, key in enumerate(keys or []):
            if not key or key in seen:        # skip empties + dedup
                continue
            seen.add(key)
            self._profiles.append(AuthProfile(f"{provider or 'key'}-{i+1}", key,
                                              key_id=key_id(provider, key)))
        self._restore_rests()

    def _restore_rests(self) -> None:
        """Take up the rests the ledger holds for these keys (best effort: a ledger that
        cannot be read leaves every key ready, as before there was one)."""
        if self._ledger is None or not self._profiles:
            return
        now = self._clock()
        for p in self._profiles:
            row = self._ledger.load(self.provider, p.key_id)
            if row is not None:
                p.failures = row["failures"]
                p.cooldown_until = now + row["seconds"]
                p.reason = row["reason"]
                p.last_status = row["status"]

    # ── construction ──────────────────────────────────────────────────────────

    @classmethod
    def from_env(cls, single_var: str, multi_var: str, provider: str = "",
                 clock: Callable[[], float] = time.monotonic) -> "AuthProfilePool":
        """Build from ``multi_var`` (preferred) or the single ``single_var``."""
        from agents.core.env_config import env_str
        from agents.core.security.secret_sources.leases import LEASES

        # H254: a key bound to an external secret source is the only one of this pool; the
        # extra accounts in .env are older copies then.
        keys = [] if LEASES.bound(single_var) else _split_keys(env_str(multi_var))
        if not keys:
            single = env_str(single_var).strip()
            keys = [single] if single else []
        return cls(keys, provider=provider, clock=clock)

    # ── state ─────────────────────────────────────────────────────────────────

    @property
    def size(self) -> int:
        return len(self._profiles)

    def _is_healthy(self, p: AuthProfile, now: float) -> bool:
        return now >= p.cooldown_until

    def healthy_count(self) -> int:
        now = self._clock()
        return sum(1 for p in self._profiles if self._is_healthy(p, now))

    def current(self) -> Optional[AuthProfile]:
        """The active profile — prefer a healthy one, else fall back to any (so a
        single cooling key is still attempted rather than disabling the tier)."""
        if not self._profiles:
            return None
        now = self._clock()
        active = self._profiles[self._active]
        if self._is_healthy(active, now):
            return active
        for off in range(1, len(self._profiles)):
            idx = (self._active + off) % len(self._profiles)
            if self._is_healthy(self._profiles[idx], now):
                self._active = idx
                return self._profiles[idx]
        return active   # none healthy → last resort

    def current_key(self) -> Optional[str]:
        p = self.current()
        return p.api_key if p else None

    def lease(self, affinity: Optional[str] = None, *, exclude=(), last_resort: bool = False) -> AuthLease | None:
        """Capture the credential for one request, picked by the pool's strategy, without
        exposing mutable pool state.

        ``affinity`` names the conversation: its later requests get the key of its first one
        while that key is usable. ``exclude`` holds the profile ids already tried for this
        request: with it, only another *usable* key is handed out (``None`` when none is
        left), so a refused request is never sent again under a key that rests. ``last_resort``
        is for a request that no provider has seen yet (the shared 429 guard held every key so
        far): then the key whose rest ends first is still worth the one try.

        A guest's turn is answered here too (H496): with the key that guest holds itself, which is
        no profile of this pool and is replaced by none of its keys when the provider refuses it,
        else with the owner's when they were shared with that guest, else not at all."""
        from .key_pools import turn_key

        own = turn_key(self.provider)
        if own is not None:
            profile_id = f"{self.provider}-{key_id(self.provider, own)}"
            return None if profile_id in exclude else AuthLease(profile_id=profile_id, api_key=own)
        with self._lock:
            profile = self._select(affinity, frozenset(exclude))
            if profile is None and last_resort:
                profile = min((p for p in self._profiles if p.id not in exclude),
                              key=lambda p: p.cooldown_until, default=None)
            if profile is None:
                return None
            profile.uses += 1
            return AuthLease(profile_id=profile.id, api_key=profile.api_key)

    def _select(self, affinity: Optional[str], exclude: frozenset) -> Optional[AuthProfile]:
        now = self._clock()
        usable = [p for p in self._profiles if p.id not in exclude and self._is_healthy(p, now)]
        if exclude and not usable:
            return None
        held = self._held(affinity) if affinity else None
        chosen = next((p for p in usable if p.id == held), None)
        if chosen is None:
            if self.strategy == "fill_first":
                chosen = self.current()
                if chosen is not None and chosen.id in exclude:
                    chosen = usable[0]
            else:
                chosen = self._next_by_strategy(usable or self._profiles)
            if chosen is None:
                return None
            # Only new work moves the pointer: a conversation that stays on its own key does
            # not pull the others onto it.
            self._active = self._profiles.index(chosen)
        if affinity and chosen in usable:        # a key that rests is a last resort, not a new home
            self._bind(affinity, chosen)
        return chosen

    def _held(self, affinity: str) -> Optional[str]:
        """The id of the key this conversation is on, from memory or (after a restart) the ledger."""
        held = self._affinity.get(affinity, (None, None))[0]
        if held is None and self._ledger is not None:
            managed_id = self._ledger.load_affinity(self.provider, affinity)
            held = next((p.id for p in self._profiles if p.key_id == managed_id), None)
            if held is not None:
                self._remember(affinity, held, None)
        return held

    def _bind(self, affinity: str, profile: AuthProfile) -> None:
        """Keep the conversation on this key. The ledger is told of a new key, and once an hour
        that the conversation goes on: it forgets the ones not used for the longest first."""
        held, told = self._affinity.get(affinity, (None, None))
        now = self._clock()
        if self._ledger is not None and (held != profile.id or told is None or now - told >= _AFFINITY_REFRESH):
            self._ledger.save_affinity(self.provider, affinity, profile.key_id)
            told = now
        self._remember(affinity, profile.id, told)

    def _remember(self, affinity: str, profile_id: str, told: Optional[float]) -> None:
        self._affinity[affinity] = (profile_id, told)
        self._affinity.move_to_end(affinity)
        while len(self._affinity) > _MAX_AFFINITY:
            self._affinity.popitem(last=False)

    def continue_from(self, previous: Optional["AuthProfilePool"]) -> "AuthProfilePool":
        """Take over from the pool this one replaces (a re-detect, an added or removed key):
        the conversations stay on the keys that are still here, and the strategy goes on from
        where it was instead of starting again. Returns the pool."""
        if previous is None or previous is self:
            return self
        with previous._lock:
            previous._successor = self
            old = {p.id: p for p in previous._profiles}
            affinity = list(previous._affinity.items())
            active = previous._profiles[previous._active].id if previous._profiles else None
            last = previous._profiles[previous._last].id if 0 <= previous._last < previous.size else None
        with self._lock:
            place = {p.id: i for i, p in enumerate(self._profiles)}
            for p in self._profiles:
                if p.id in old:
                    p.uses = old[p.id].uses
            for name, (one, told) in affinity:
                if one in place:
                    self._remember(name, one, told)
            self._active = place.get(active, 0)
            self._last = place.get(last, -1)
        return self

    def _next_by_strategy(self, candidates: list) -> Optional[AuthProfile]:
        if not candidates:
            return None
        if self.strategy == "random":
            return random.choice(candidates)  # nosec B311 - spreads the load over keys the owner has; no secret is made
        if self.strategy == "least_used":
            return min(candidates, key=lambda p: p.uses)
        order = {id(p): i for i, p in enumerate(self._profiles)}
        chosen = next((p for p in candidates if order[id(p)] > self._last), candidates[0])
        self._last = order[id(chosen)]
        return chosen

    def same_keys(self, other: "AuthProfilePool") -> bool:
        """Whether the two hold the same keys in the same order under the same strategy."""
        return (self.strategy == other.strategy
                and [(p.id, p.source, p.label) for p in self._profiles]
                == [(p.id, p.source, p.label) for p in other._profiles])

    def _find(self, key: Optional[str]) -> Optional[AuthProfile]:
        if key is None:
            return self.current()
        for p in self._profiles:
            if p.api_key == key or p.id == key:
                return p
        return None

    # ── failover ──────────────────────────────────────────────────────────────

    def rotate(self) -> Optional[AuthProfile]:
        """Advance the active pointer to the next healthy profile (wrap)."""
        if not self._profiles:
            return None
        now = self._clock()
        for off in range(1, len(self._profiles) + 1):
            idx = (self._active + off) % len(self._profiles)
            if self._is_healthy(self._profiles[idx], now):
                self._active = idx
                return self._profiles[idx]
        # none healthy — still advance by one so we don't spin on the same key
        self._active = (self._active + 1) % len(self._profiles)
        return self._profiles[self._active]

    def report_failure(self, key: Optional[str] = None, cooldown: float = 0.0,
                       status: Optional[int] = None) -> Optional[AuthProfile]:
        """Mark a profile failed (exponential cooldown) and rotate away from it.

        ``cooldown`` is a floor: a key the shared 429 guard holds (H373) cools at least
        as long as its hold, so the pool does not come back to it while it is held.

        ``status`` is the HTTP status that failed the key, when the caller has it (H596):
        a billing refusal (402) rests the key for an hour. A failure never shortens a
        rest already in force, so a shorter failure reported later (a call that was
        still in flight) cannot end that hour early."""
        with self._lock:
            p = self._find(key)
            if p is None:
                return None
            p.failures += 1
            backoff = min(self._base * (2 ** (p.failures - 1)), self._max)
            if status == _BILLING_STATUS:
                cooldown = max(_BILLING_COOLDOWN, cooldown)
            now = self._clock()
            until = now + max(backoff, cooldown)
            if until >= p.cooldown_until or not p.reason:
                # The reason shown is the one of the rest in force, not of a shorter later one.
                p.reason = _REASONS.get(status, "failed")
                p.last_status = status
            p.cooldown_until = max(p.cooldown_until, until)
            if self._ledger is not None:
                self._ledger.save(self.provider, p.key_id, seconds=p.cooldown_until - now,
                                  failures=p.failures, reason=p.reason, status=p.last_status)
            following, successor = self.rotate(), self._successor
        if successor is not None:         # refused on an adapter that was replaced meanwhile
            successor.report_failure(p.id, cooldown=cooldown, status=status)
        return following

    def report_success(self, key: Optional[str] = None) -> None:
        """Reset a profile's failure state after a good response."""
        with self._lock:
            p = self._find(key)
            if p is not None:
                self._clear(p)

    def _clear(self, p: AuthProfile) -> bool:
        if not (p.failures or p.cooldown_until):
            return False
        p.failures = 0
        p.cooldown_until = 0.0
        p.reason = ""
        p.last_status = None
        if self._ledger is not None:
            self._ledger.clear(self.provider, p.key_id)
        return True

    def reset(self, managed_id: Optional[str] = None) -> int:
        """Clear the rest of one key (by its ``key_id``) or of all of them. Returns how many had
        one. ``fill_first`` goes back to the first of them, so it is asked again now rather
        than when the key that took over is refused."""
        with self._lock:
            now = self._clock()
            resting = []
            for i, p in enumerate(self._profiles):
                if managed_id is None or p.key_id == managed_id:
                    if not self._is_healthy(p, now):
                        resting.append(i)
                    self._clear(p)               # an ended rest's count goes too
            if resting:
                self._active = resting[0]
            return len(resting)

    # ── observability ─────────────────────────────────────────────────────────

    def status(self) -> dict:
        """Masked snapshot for an admin endpoint (never exposes a full key)."""
        with self._lock:
            now = self._clock()
            return {
                "provider": self.provider,
                "strategy": self.strategy,
                "size": self.size,
                "healthy": self.healthy_count(),
                "exhausted": self.size > 0 and self.healthy_count() == 0,
                "active": self._profiles[self._active].id if self._profiles else None,
                "profiles": [self._row(p, now) for p in self._profiles],
            }

    def _row(self, p: AuthProfile, now: float) -> dict:
        healthy = self._is_healthy(p, now)
        reason = None if healthy else (p.reason or "failed")
        return {
            "id": p.id, "key_id": p.key_id, "key_hint": "…" if p.source == "external" else key_hint(p.api_key),   # H254: none of it is shown
            "source": p.source, "label": p.label,
            "failures": p.failures, "healthy": healthy,
            "state": "ready" if healthy else "resting",
            "reason": reason,
            "last_status": p.last_status,
            "retry_in_s": 0 if healthy else math.ceil(p.cooldown_until - now),
            "remedy": REMEDIES[reason] if reason else "",
        }
