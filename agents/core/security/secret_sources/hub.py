"""What a running hub does when a leased key changes: rotated, ended, or back.

``env_config`` already answers the new value (or none) to every read. What is left is the
code that read a key once, when it was built: the model router's backends, a few plugins
and the Telegram channel. They are brought to the value in effect here. Until that is done
the request hooks refuse the ended value (``leases.ended``), so a step that
fails leaves a client that is refused, never one that carries on with the old key. It is
tried again until it succeeds (:class:`_Unapplied`), and the owner's list says so meanwhile.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
import time
from collections.abc import Awaitable, Callable
from typing import Any

from agents.core import secret_refs
from agents.core.env_config import env_str

from . import leases

logger = logging.getLogger("jarvis.security.secret_leases")

#: How long the start waits for the sources; a slower one is applied when it answers.
START_WAIT_SECONDS = 20.0
#: How often an ended lease, or a change the owner made with the CLI, is looked for.
TICK_SECONDS = 1.0
#: How soon a step that did not succeed is tried again; the wait doubles up to the longest.
RETRY_SECONDS = 5.0
MAX_RETRY_SECONDS = 300.0
TELEGRAM = "TELEGRAM_BOT_TOKEN"


async def open_leases(wait: float = START_WAIT_SECONDS) -> None:
    """Install the leases and fill them, before the first provider or bot key is read."""
    from agents.core import integration_keys

    UNAPPLIED.reset()
    ASKS.reset()
    leases.start()
    work = asyncio.ensure_future(asyncio.to_thread(leases.LEASES.refresh))
    done, _ = await asyncio.wait({work}, timeout=wait)
    if not done:
        logger.warning("an external key source did not answer in time; its keys stay unset until it does")
    leases.LEASES.publish()
    integration_keys.withdraw_bound()
    await asyncio.to_thread(secret_refs.moved)      # H272: what later looks are compared with


def supplied_elsewhere(name: str) -> bool:
    """Whether *name* takes its value from an external source or from the hub's own store
    (H272), which may have none now and have one later."""
    return leases.LEASES.bound(name) or secret_refs.reference_in_env(name) is not None


#: A change is seen once (``secret_refs.moved``). Whoever looks next waits until it was acted on, so the answer to
#: a stored or revoked key does not leave before the old value is refused.
_moving = threading.Lock()


def references_moved() -> set[str]:
    """H272 — the variables naming a stored secret that read differently since the last look
    (stored, rotated, deleted or ended): the old value is refused on the wire from here on,
    and :func:`_apply` brings the hub to the new one. Waits for a disk: call it in a worker thread."""
    with _moving:
        moved = secret_refs.moved()
        for name, (old, new) in moved.items():
            leases.LEASES.replaced(name, old, new)
            logger.info("%s reads another stored value, or none, from now on", name)
        leases.LEASES.give_back()
        # A list of keys (``OPENROUTER_API_KEYS``) concerns whatever is built with the one key.
        UNAPPLIED.mark(set(moved) | {single for name in moved if (single := leases.list_of(name))})
    return set(moved)


_WATCHES: set[asyncio.Task] = set()      # a task nobody holds can be collected while it waits


def follow(get_orch: Callable[[], Any]) -> asyncio.Task:
    """Start :func:`watch` on the running loop."""
    task = asyncio.create_task(watch(get_orch), name="external-key-leases")
    _WATCHES.add(task)
    task.add_done_callback(_WATCHES.discard)
    return task


async def watch(get_orch: Callable[[], Any]) -> None:
    """Keep the leases, and bring the hub to them, for as long as it runs."""
    await asyncio.gather(_keep(get_orch), _apply(get_orch))


async def _keep(get_orch: Callable[[], Any]) -> None:
    """Refresh the leases when due. While a source keeps a refresh waiting, what the owner
    decides (a revocation, an end date, a name taken off) is taken in at every tick."""
    look: asyncio.Future | None = None
    try:
        while True:
            try:
                if look is None:
                    await asyncio.sleep(TICK_SECONDS)
                    look = asyncio.ensure_future(asyncio.to_thread(_look))
                await asyncio.wait({look}, timeout=TICK_SECONDS)
                if look.done():
                    done, look = look, None
                    changed = done.result()
                else:
                    changed = await asyncio.to_thread(_decide)
                if changed:
                    await _audit(get_orch(), changed)
            except Exception as exc:  # noqa: BLE001 - the next tick tries again; an ended key stays refused
                logger.warning("looking for key changes failed (%s)", type(exc).__name__)
    finally:
        if look is not None:
            look.cancel()


async def _apply(get_orch: Callable[[], Any]) -> None:
    """Its own loop: a step that takes long (a bot that does not close) must not keep
    :func:`_keep` from noticing that another key was revoked."""
    while True:
        await asyncio.sleep(TICK_SECONDS)
        try:
            await _settle(get_orch(), when_due=True)
        except Exception as exc:  # noqa: BLE001 - the next tick tries again
            logger.warning("applying a key change failed (%s)", type(exc).__name__)


async def ask_again(orch: Any) -> set[str]:
    """Ask every source now and apply what changed, and what an earlier try left. The names
    the hub reads differently now, those :func:`_keep` noticed meanwhile included."""
    before = leases.LEASES.readings()
    changed = await ASKS.answer(orch)
    after = leases.LEASES.readings()
    return changed | {name for name in before.keys() | after.keys()
                      if (name in before, before.get(name)) != (name in after, after.get(name))}


class _Asks:
    """The owner's presses of "ask the sources again". A source that hangs holds one thread of the
    pool, however often it is pressed: those that wait share the next look, which begins after
    each of them asked. The threads that are left take in what the owner ends meanwhile."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self._turn = asyncio.Lock()
        self._next: asyncio.Task | None = None

    async def answer(self, orch: Any) -> set[str]:
        if self._next is None or self._next.done():
            self._next = asyncio.create_task(self._ask(orch))
        return await asyncio.shield(self._next)      # one that goes away does not end it for the others

    async def _ask(self, orch: Any) -> set[str]:
        async with self._turn:
            self._next = None
            changed = await asyncio.to_thread(_look, now=True)
            if changed:
                await _audit(orch, changed)
            await _settle(orch)
            with contextlib.suppress(Exception):     # an unreadable store: the owner's list says so
                await asyncio.to_thread(leases.LEASES.check_handles)
            return changed


ASKS = _Asks()


def _look(*, now: bool = False) -> set[str]:
    """Refresh the leases, and note what changed in the same thread: a caller that is
    cancelled meanwhile does not lose the change."""
    changed = leases.LEASES.tick(now=now)
    UNAPPLIED.mark(changed)
    references_moved()
    return changed


def _decide() -> set[str]:
    """:func:`_look` for the time a source keeps it waiting: asks none."""
    changed = leases.LEASES.decide()
    UNAPPLIED.mark(changed)
    return changed


class _Unapplied:
    """The changed names each step has still to bring to the running hub. A step is done with
    a name only when it says so (one that is cancelled does not) and the name did not change
    again meanwhile; until then it is run again, less and less often."""

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self.reset()

    def reset(self) -> None:
        with self._guard:
            self._names: dict[str, dict[str, int]] = {}      # step -> name -> which change
            self._changes = 0
            self._at, self._wait = 0.0, RETRY_SECONDS
            self.turn = asyncio.Lock()       # one at a time, so the last value applied is the newest

    def mark(self, names: set[str]) -> None:
        if names:
            with self._guard:
                self._changes += 1
                for step in STEPS:
                    self._names.setdefault(step, {}).update(dict.fromkeys(names, self._changes))
                self._at, self._wait = 0.0, RETRY_SECONDS

    def names(self, step: str) -> dict[str, int]:
        with self._guard:
            return dict(self._names.get(step, {}))

    def done(self, step: str, names: dict[str, int]) -> None:
        with self._guard:
            left = self._names.get(step, {})
            for name, change in names.items():
                if left.get(name) == change:
                    del left[name]

    def due(self) -> bool:
        with self._guard:
            return any(self._names.values()) and time.monotonic() >= self._at

    def wait_longer(self) -> None:
        with self._guard:
            self._at = time.monotonic() + self._wait
            self._wait = min(self._wait * 2, MAX_RETRY_SECONDS)

    def waiting(self) -> dict[str, list[str]]:
        """``{name: the steps that have not taken its change}``, for the owner's list."""
        with self._guard:
            found: dict[str, list[str]] = {}
            for step in STEPS:
                for name in self._names.get(step, ()):
                    found.setdefault(name, []).append(step)
            return found


async def _settle(orch: Any, *, when_due: bool = False) -> None:
    """Bring *orch* to the values now in effect. Every step is tried; one that did not
    succeed keeps its names for the next try."""
    if when_due and not UNAPPLIED.due():
        return
    async with UNAPPLIED.turn:
        if when_due and not UNAPPLIED.due():
            return                           # another caller has just tried
        if orch is None:
            UNAPPLIED.wait_longer()
            return
        failed = False
        for step, run in STEPS.items():
            names = UNAPPLIED.names(step)
            if not names:
                continue
            try:
                mine = await _concerning(step, set(names))
                UNAPPLIED.done(step, {name: change for name, change in names.items() if name not in mine})
                done = not mine or await run(orch, mine)
            except Exception as exc:  # noqa: BLE001
                done = False
                logger.warning("a key change was not applied to %s (%s)", step, type(exc).__name__)
            if done:
                UNAPPLIED.done(step, names)
            else:
                failed = True
        if failed:
            UNAPPLIED.wait_longer()


async def _concerning(step: str, names: set[str]) -> set[str]:
    """Those of *names* the step has something to do for: the others do not wait for it."""
    if step == "telegram":
        return names & {TELEGRAM}
    if step != "models":
        return names
    from agents.core import integrations_catalog

    return names & {key for entry in await asyncio.to_thread(integrations_catalog.entries)
                    if entry.kind == integrations_catalog.KIND_MODEL for key in entry.keys}


async def _stored(_orch: Any, _names: set[str]) -> bool:
    """A name taken off its source goes back to the copy the owner keeps in the HUD, if any."""
    from agents.core import integration_keys

    await asyncio.to_thread(integration_keys.apply_stored)
    integration_keys.withdraw_bound()
    return True


async def _audit(orch: Any, names: set[str]) -> None:
    try:
        await _record(orch, names)
    except Exception as exc:  # noqa: BLE001 - a store that cannot be read; the change is applied all the same
        logger.warning("a key change was not recorded in the audit log (%s)", type(exc).__name__)


async def _record(orch: Any, names: set[str]) -> None:
    from agents.core.security.types import SecurityEvent, SecurityEventType

    audit = getattr(orch, "audit", None)
    if audit is None:
        return
    states = {row["name"]: row for row in await asyncio.to_thread(leases.LEASES.describe)}
    text = ", ".join(f"{name}: {row['source']} {row['state']}" if (row := states.get(name)) else f"{name}: unset"
                     for name in sorted(names))
    await asyncio.to_thread(audit.log, SecurityEvent(
        event_type=SecurityEventType.SETTINGS_CHANGE, timestamp=time.time(),
        content_preview=f"external key sources: {text}", action_taken="external_key_changed"))


async def _plugins(orch: Any, names: set[str]) -> bool:
    plugins = getattr(orch, "plugins", {}) or {}
    # The cloud-LLM plugin is not here: it takes its key from the key pools at each request (H372).
    if "TAVILY_API_KEY" in names and hasattr(plugins.get("websearch"), "tavily_api_key"):
        plugins["websearch"].tavily_api_key = env_str("TAVILY_API_KEY")
    if TELEGRAM in names and (bot := plugins.get("telegram")) is not None and hasattr(bot, "adopt_token"):
        from agents.core.channel_config import bot_token

        bot.adopt_token(await asyncio.to_thread(bot_token, "telegram"))      # none while the owner has it off
    return True


async def _router(orch: Any, _names: set[str]) -> bool:
    from agents.core.routers.integrations_setup import redetect_router

    await redetect_router(orch)              # it raises when it fails; False: there is no router
    return True


async def _telegram(orch: Any, _names: set[str]) -> bool:
    from agents.core.channels.manager import CREDENTIAL_CHANGE_SETTLED

    manager = getattr(orch, "channel_manager", None)
    if manager is None or manager.get("telegram") is None:
        if env_str(TELEGRAM):
            logger.info("the Telegram bot was not wired at start; it starts at the next restart")
        return True
    outcome = await manager.change_credential("telegram", env_str(TELEGRAM))
    logger.info("the Telegram bot follows its external source: %s", outcome["status"])
    return outcome["status"] in CREDENTIAL_CHANGE_SETTLED


#: What a change is brought to, in this order; the names the owner's list uses for them.
STEPS: dict[str, Callable[[Any, set[str]], Awaitable[bool]]] = {
    "stored": _stored, "plugins": _plugins, "models": _router, "telegram": _telegram}
UNAPPLIED = _Unapplied()
