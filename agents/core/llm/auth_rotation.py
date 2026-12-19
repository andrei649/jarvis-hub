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
* **Visible (H033).** ``status()`` says, per key, whether it rests, why (out of credit,
  refused, rate-limited), how many seconds are left and what the owner can do.
* **Rotation policy (H033).** ``fill_first`` (the default, and the behavior before the
  policy existed) stays on one key until the provider refuses it; ``round_robin`` moves to
  the next ready key after each answer. A policy given as a reader (the ``llm`` setting)
  is read again on every answer; a value it cannot use means ``fill_first``.

Keys are read from the environment: a comma/whitespace-separated ``*_API_KEYS``
(multi) falling back to the single ``*_API_KEY``.
"""

from __future__ import annotations

import math
import os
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

# H033 — how the keys of one pool take turns (the ``llm.auth_pool_strategy`` setting).
FILL_FIRST = "fill_first"
ROUND_ROBIN = "round_robin"
STRATEGIES = (FILL_FIRST, ROUND_ROBIN)

# H033 — why a key last failed, and what the owner can do about it.
_REMEDIES = {
    "billing": "Add credit to this account, or remove the key from the pool.",
    "auth": "Replace this key: the provider refused it (revoked, expired or not allowed).",
    "rate_limit": "Wait: the provider rate-limited this key, and it is tried again when its rest ends.",
    "refused": "Check this key: it is tried again when its rest ends.",
}


def _failure_reason(status: Optional[int]) -> str:
    """The failure class of a refused key: a 402 is billing, a 401/403 auth, a 429 a rate limit."""
    if status == _BILLING_STATUS:
        return "billing"
    if status in (401, 403):
        return "auth"
    if status == 429:
        return "rate_limit"
    return "refused"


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

    __slots__ = ("id", "api_key", "failures", "cooldown_until", "last_status", "reason")

    def __init__(self, profile_id: str, api_key: str) -> None:
        self.id = profile_id
        self.api_key = api_key
        self.failures = 0
        self.cooldown_until = 0.0
        # H033 — the last refusal (HTTP status, when the caller had one, and its class);
        # cleared by a good answer.
        self.last_status: Optional[int] = None
        self.reason = ""


class AuthProfilePool:
    """Ordered credentials for one provider, with rotation + cooldown."""

    def __init__(self, keys: Optional[list[str]] = None, provider: str = "",
                 base_cooldown: float = _BASE_COOLDOWN, max_cooldown: float = _MAX_COOLDOWN,
                 clock: Callable[[], float] = time.monotonic,
                 strategy: str | Callable[[], object] = FILL_FIRST) -> None:
        if not callable(strategy) and strategy not in STRATEGIES:
            raise ValueError(f"unknown auth pool strategy {strategy!r}; expected one of {STRATEGIES}")
        self.provider = provider
        self._base = base_cooldown
        self._max = max_cooldown
        self._clock = clock
        self._strategy = strategy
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
                 clock: Callable[[], float] = time.monotonic,
                 strategy: str | Callable[[], object] = FILL_FIRST) -> "AuthProfilePool":
        """Build from ``multi_var`` (preferred) or the single ``single_var``."""
        keys = _split_keys(os.environ.get(multi_var, ""))
        if not keys:
            single = os.environ.get(single_var, "").strip()
            keys = [single] if single else []
        return cls(keys, provider=provider, clock=clock, strategy=strategy)

    # ── state ─────────────────────────────────────────────────────────────────

    @property
    def size(self) -> int:
        return len(self._profiles)

    def strategy(self) -> str:
        """The rotation policy in force (H033). A reader that fails or answers a value this
        pool does not know means ``fill_first``: the pool never spreads requests over the
        accounts unless the owner chose it."""
        chosen = self._strategy
        if callable(chosen):
            try:
                chosen = chosen()
            except Exception:  # noqa: BLE001 — an unreadable choice is the default
                return FILL_FIRST
        return chosen if isinstance(chosen, str) and chosen in STRATEGIES else FILL_FIRST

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
        until = self._clock() + max(backoff, cooldown)
        if until >= p.cooldown_until:
            # H033 — the refusal shown is the one the rest runs on: a shorter one reported
            # later (a 429 during a billing hour) does not hide why the key rests.
            p.last_status = status if isinstance(status, int) else None
            p.reason = _failure_reason(p.last_status)
        p.cooldown_until = max(p.cooldown_until, until)
        return self.rotate()

    def report_success(self, key: Optional[str] = None) -> None:
        """Reset a profile's failure state after a good response.

        Under ``round_robin`` (H033) the next request then starts on the next ready key
        after the one that answered; under ``fill_first`` it stays on this one."""
        p = self._find(key)
        if p is not None:
            p.failures = 0
            p.cooldown_until = 0.0
            p.last_status = None
            p.reason = ""
            if self.size > 1 and self.strategy() == ROUND_ROBIN:
                self._active = self._profiles.index(p)
                self.rotate()

    # ── observability ─────────────────────────────────────────────────────────

    def status(self) -> dict:
        """Masked snapshot for an admin endpoint (never exposes a full key).

        H033 — each key also says whether it rests (``state``), why it was last refused
        (``reason``, ``last_status``), the whole seconds left of its rest (``retry_in_s``)
        and what the owner can do (``remedy``); the pool says its rotation ``strategy``."""
        now = self._clock()
        return {
            "provider": self.provider,
            "size": self.size,
            "healthy": self.healthy_count(),
            "active": self._profiles[self._active].id if self._profiles else None,
            "strategy": self.strategy(),
            "profiles": [
                {"id": p.id, "key_hint": (p.api_key[:4] + "…") if p.api_key else "",
                 "failures": p.failures, "healthy": self._is_healthy(p, now),
                 "state": "ready" if self._is_healthy(p, now) else "resting",
                 "reason": p.reason, "last_status": p.last_status,
                 "retry_in_s": max(0, math.ceil(p.cooldown_until - now)),
                 "remedy": _REMEDIES.get(p.reason, "")}
                for p in self._profiles
            ],
        }
