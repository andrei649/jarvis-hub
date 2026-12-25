"""H606 — a model that just failed rests, so the next message does not wait for it again.

The owner's fallback lists (``local_fallback`` for a reply, ``auxiliary_chain`` for a
background task) write a rest here when a call fails in a way another model may repair. While
a model rests, the lists ask the next one first. It is still asked when no other model in the
list can answer, so a rest never leaves a message without an answer.

A rest lasts :data:`REST_SECONDS`. A failure within :data:`MAX_REST_SECONDS` after a rest
doubles the next one, up to that same limit; one during a rest does not. A wait the provider named itself is used instead, under the same
limit. An answer ends it. A refused key or account rests every model of that provider. The rests live
in the profile's quota file (``quota``), so they survive a restart. Only a list writes or
reads them: without one, every message asks the chosen model, as before.

A file that cannot be read or written means no rests, never a refused message.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass

from . import quota
from .provider_errors import ProviderFailure, moves_chain

logger = logging.getLogger("jarvis.llm.model_rests")

REST_SECONDS = 30.0
MAX_REST_SECONDS = 900.0


@dataclass(frozen=True)
class Rest:
    until: float
    failures: int
    reason: str      # "HTTP 503", "connection failed": never the provider's own words

    def holds(self, now: float) -> bool:
        """Still running. An end further away than any rest lasts comes from a clock that was
        set back, and holds nothing."""
        return now < self.until <= now + MAX_REST_SECONDS

    def words(self) -> str:
        from .. import owner_clock

        return f"resting until {owner_clock.shown(self.until, '%H:%M:%S')} after {self.reason}"


def reason_of(failure: ProviderFailure) -> str:
    return f"HTTP {failure.status}" if failure.status else "connection failed"


def rests(failure: ProviderFailure) -> bool:
    """Whether this failure is worth a rest: one that lets the list move on, or a provider that
    did not answer in time. The latter is not asked twice for one message, but the next one
    need not wait for it."""
    return bool(moves_chain(failure)) or failure.kind in ("unreachable", "idle_timeout")


def note(provider: str, place: str, model: str, failure: ProviderFailure) -> None:
    """The model failed: start its rest, or the longer next one."""
    name = (provider, place, "" if moves_chain(failure) == "provider" else model)
    now = time.time()

    def renew(held):
        rest = Rest(*held) if held else Rest(0.0, 0, "")
        failures, until = rest.failures, rest.until if rest.holds(now) else now
        if until == now:       # a call made before the rest began says nothing new about it
            failures = failures + 1 if 0 <= now - rest.until < MAX_REST_SECONDS else 1
        wait = failure.retry_in or REST_SECONDS * 2 ** min(failures - 1, 10)
        return max(until, now + min(MAX_REST_SECONDS, wait)), failures, reason_of(failure)

    try:
        quota.get_store().rest_model(name, renew)
    except Exception:  # noqa: BLE001 - see the module docstring
        logger.warning("the rest of a failed model was not saved", exc_info=True)


class Rests:
    """The rests as one message or task sees them, read once."""

    def __init__(self) -> None:
        try:
            self._rows = {name: Rest(*row) for name, row in quota.get_store().model_rests().items()}
        except Exception:  # noqa: BLE001 - see the module docstring
            logger.warning("the rests of failed models could not be read", exc_info=True)
            self._rows = {}

    def names(self) -> list[tuple]:
        return list(self._rows)

    def of(self, provider: str, place: str, model: str) -> Rest | None:
        """The rest that holds this model now: its own or its provider's, whichever ends later."""
        now = time.time()
        held = [rest for name in ((provider, place, model), (provider, place, ""))
                if (rest := self._rows.get(name)) is not None and rest.holds(now)]
        return max(held, key=lambda rest: rest.until, default=None)

    def answered(self, provider: str, place: str, model: str, *, failed: bool = False) -> None:
        """The model answered. Nothing is written unless it had a rest (*failed*: it was given
        one after these rests were read)."""
        names = [name for name in ((provider, place, model), (provider, place, "")) if failed or name in self._rows]
        if names:
            end(names)

    def listed(self) -> list[dict]:
        now = time.time()
        return [{"provider": provider, "place": place, "model": model, "until": rest.until, "reason": rest.reason,
                 "text": rest.words()}
                for (provider, place, model), rest in sorted(self._rows.items()) if rest.holds(now)]


def end(names=None) -> bool:
    """End these rests, or all of them. False when they could not be ended."""
    try:
        quota.get_store().end_model_rests(names)
    except Exception:  # noqa: BLE001 - see the module docstring
        logger.warning("the rests of failed models could not be ended", exc_info=True)
        return False
    return True


def end_provider(provider: str) -> None:
    """The owner added a key of this provider or reset its pool: ask it again at once."""
    end([name for name in Rests().names() if name[0] == provider])


def end_refused() -> None:
    """The keys were read again: ask the providers whose key or account was refused."""
    end([name for name in Rests().names() if not name[2]])


__all__ = ["MAX_REST_SECONDS", "REST_SECONDS", "Rest", "Rests", "end", "end_provider", "end_refused", "note",
           "reason_of", "rests"]
