"""
auth_rotation.py — H12.20 Auth-profile rotation + failover for cloud LLM backends.

A provider (Anthropic, Gemini) can be given **several** API keys / accounts; the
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
(multi) falling back to the single ``*_API_KEY``.
"""

from __future__ import annotations

import re
import time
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
    """One credential + its health (failure count, cooldown)."""

    __slots__ = ("id", "api_key", "failures", "cooldown_until")

    def __init__(self, profile_id: str, api_key: str) -> None:
        self.id = profile_id
        self.api_key = api_key
        self.failures = 0
        self.cooldown_until = 0.0


class AuthProfilePool:
    """Ordered credentials for one provider, with rotation + cooldown."""

    def __init__(self, keys: Optional[list[str]] = None, provider: str = "",
                 base_cooldown: float = _BASE_COOLDOWN, max_cooldown: float = _MAX_COOLDOWN,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.provider = provider
        self._base = base_cooldown
        self._max = max_cooldown
        self._clock = clock
        self._active = 0
        seen: set[str] = set()
        self._profiles: list[AuthProfile] = []
        for i, key in enumerate(keys or []):
            if not key or key in seen:        # skip empties + dedup
                continue
            seen.add(key)
            self._profiles.append(AuthProfile(f"{provider or 'key'}-{i+1}", key))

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

    def lease(self) -> AuthLease | None:
        """Capture the current profile without exposing mutable pool state."""
        profile = self.current()
        if profile is None:
            return None
        return AuthLease(profile_id=profile.id, api_key=profile.api_key)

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
        p = self._find(key)
        if p is None:
            return None
        p.failures += 1
        backoff = min(self._base * (2 ** (p.failures - 1)), self._max)
        if status == _BILLING_STATUS:
            cooldown = max(_BILLING_COOLDOWN, cooldown)
        p.cooldown_until = max(p.cooldown_until, self._clock() + max(backoff, cooldown))
        return self.rotate()

    def report_success(self, key: Optional[str] = None) -> None:
        """Reset a profile's failure state after a good response."""
        p = self._find(key)
        if p is not None:
            p.failures = 0
            p.cooldown_until = 0.0

    # ── observability ─────────────────────────────────────────────────────────

    def status(self) -> dict:
        """Masked snapshot for an admin endpoint (never exposes a full key)."""
        now = self._clock()
        return {
            "provider": self.provider,
            "size": self.size,
            "healthy": self.healthy_count(),
            "active": self._profiles[self._active].id if self._profiles else None,
            "profiles": [
                {"id": p.id, "key_hint": (p.api_key[:4] + "…") if p.api_key else "",
                 "failures": p.failures, "healthy": self._is_healthy(p, now)}
                for p in self._profiles
            ],
        }
