"""
manager.py — ChannelManager: the channel registry + per-channel I/O (CLN-2).

Extracted from the Orchestrator god-object so the "which channels exist and how we
start/stop/send on them" concern is decoupled from orchestration lifecycle. The
Orchestrator keeps a `channels` property that delegates here, so existing
`orch.channels[...]` access is unchanged.
"""

import asyncio
import logging
import re
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from typing import Any, Literal

from ..automation_contracts import ContractTemplate, contract_denial, predicate
from ..errors import E_CHANNEL_START_FAIL
from ..log import log_error
from . import delivery_ledger, redelivery, reply_stream, turn_answers, turn_key
from . import escalation as escalation_policy
from .base import ChannelAdapter
from .catalog import declared, packaged
from .descriptor import REPLY_KIND, SEND_KIND, ChannelDescriptor
from .send_result import SendResult, result_of

logger = logging.getLogger("jarvis.channels.manager")

_NOTICE_LABELS = {"telegram": "Telegram", "web": "web", "voice": "voice"}


@dataclass(slots=True)
class CardAttempt:
    """One caller's metadata-only view of a Telegram card send.

    ``send_pending_card`` still returns only the native message ID. The pending
    input runtime uses this local observation to decide whether a plain fallback
    could duplicate a card whose delivery was sent, partial, or uncertain.
    """

    disposition: Literal["not_attempted", "skipped", "sent", "failed", "partial", "unknown"] = "not_attempted"
    #: H090: how the send ended, in the words every send answers with; None when none was tried.
    result: SendResult | None = None


def _safe_mode_active() -> bool:
    """A failed policy read must never authorize a channel restart."""
    try:
        from agents.core import safe_mode

        return bool(safe_mode.enabled())
    except Exception:
        return True

#: The answers of :meth:`ChannelManager.change_credential` that need no second call: the channel
#: took the change, or waits for something other than a retry.
CREDENTIAL_CHANGE_SETTLED = frozenset(
    {"resumed", "no_credential", "invalid_credential", "paused", "safe_mode", "shutdown", "unknown"})

CHANNEL_SEND_CONTRACT_KIND = SEND_KIND
CHANNEL_REPLY_TRANSPORT_CONTRACT_KIND = "channel.reply.transport"
_SAFE_CONTRACT_TOKEN = re.compile(r"^[A-Za-z0-9_.:/@\-]{1,200}$")


def _sends(channel: Any, kind: str) -> bool:
    """A message leaves only on a channel the catalog knows (a shipped one, or a package's that is
    turned on), under a kind that declaration names; any other channel name is refused by the
    contract, whatever adapter is registered under it and whatever that adapter declares."""
    descriptor = declared(channel)
    return descriptor is not None and kind in descriptor.send_kinds


def _delivery_target(channel: str, adapter, kwargs: dict) -> str:
    """H081 — the chat a reply goes to, for the ledger row and the dead-target registry. A
    channel with no per-chat target is "default"."""
    descriptor = declared(channel)
    for key in descriptor.target_keys if descriptor is not None else ():
        value = kwargs.get(key)
        if value not in (None, ""):
            return str(value)
    return "default"


def _delivery_text(response) -> str:
    text = getattr(response, "text", None)
    return text if isinstance(text, str) else str(response if response is not None else "")


def _safe_contract_token(value: Any) -> bool:
    return bool(_SAFE_CONTRACT_TOKEN.match(str(value or "")))


def _safe_kwarg_keys(view, now) -> bool:
    keys = view.get("kwarg_keys")
    if not isinstance(keys, list) or not all(isinstance(k, str) for k in keys):
        return False
    return keys == sorted(keys) and all(_safe_contract_token(k) for k in keys)


def _send_shape_valid(view, now) -> bool:
    return (
        view.get("kind") == CHANNEL_SEND_CONTRACT_KIND
        and _sends(view.get("channel"), SEND_KIND)
        and _safe_contract_token(view.get("channel"))
    )


def _reply_shape_valid(view, now) -> bool:
    return (
        view.get("kind") == CHANNEL_REPLY_TRANSPORT_CONTRACT_KIND
        and _sends(view.get("channel"), REPLY_KIND)
        and _safe_contract_token(view.get("channel"))
    )


def _message_len_valid(view, now) -> bool:
    length = view.get("message_len")
    return isinstance(length, int) and not isinstance(length, bool) and length >= 0


def _kwarg_count_valid(view, now) -> bool:
    count = view.get("kwarg_count")
    return isinstance(count, int) and not isinstance(count, bool) and 0 <= count <= 32


def _channel_send_contract_template() -> ContractTemplate:
    return ContractTemplate(
        kind=CHANNEL_SEND_CONTRACT_KIND,
        description="Generic channel-send transport gate.",
        constraints=(
            predicate("send_shape_valid", _send_shape_valid, reason="invalid_shape"),
            predicate("kwarg_keys_safe", _safe_kwarg_keys, reason="bad_kwarg_keys"),
            predicate("message_len_valid", _message_len_valid, reason="bad_message_len"),
            predicate("kwarg_count_valid", _kwarg_count_valid, reason="bad_kwarg_count"),
        ),
        requires_approval=False,
    )


def _channel_reply_transport_contract_template() -> ContractTemplate:
    return ContractTemplate(
        kind=CHANNEL_REPLY_TRANSPORT_CONTRACT_KIND,
        description="Transport gate used only by the governed channel.reply executor.",
        constraints=(
            predicate("reply_shape_valid", _reply_shape_valid, reason="invalid_shape"),
            predicate("kwarg_keys_safe", _safe_kwarg_keys, reason="bad_kwarg_keys"),
            predicate("message_len_valid", _message_len_valid, reason="bad_message_len"),
            predicate("kwarg_count_valid", _kwarg_count_valid, reason="bad_kwarg_count"),
        ),
        requires_approval=False,
    )


CHANNEL_SEND_CONTRACT = _channel_send_contract_template()
CHANNEL_REPLY_TRANSPORT_CONTRACT = _channel_reply_transport_contract_template()


def _require_contract(channel: ChannelAdapter) -> None:
    """H090: raises TypeError for an adapter that does not keep the channel contract, so none is
    ever reachable with a send that skips the common gate, resend rule and typed answer, or with
    an outbound path nobody declared a governed kind for."""
    name = type(channel).__name__
    if not isinstance(channel, ChannelAdapter):
        raise TypeError(f"{name} is not a ChannelAdapter")
    if not getattr(type(channel).send, "__outbound_safe__", False):
        raise TypeError(f"{name}.send must be a coroutine function: the channel contract wraps it")
    if not isinstance(channel.descriptor, ChannelDescriptor):
        raise TypeError(f"{name}.descriptor must be a ChannelDescriptor")
    if not channel.descriptor.send_kinds:
        raise TypeError(f"{name}.descriptor names no send kind (send_kinds)")


class ChannelManager:
    #: H068: whether replies to the chat of these send options are written in place (the owner's
    #: ``streaming`` choice). The orchestrator sets it; without it an approved reply is sent whole.
    streams: Callable[[str, dict], bool] | None = None

    def __init__(self):
        self.channels: dict[str, ChannelAdapter] = {}
        self._notices: set = set()
        self._notice_owners: dict[asyncio.Task, tuple[str, ChannelAdapter, int, int]] = {}
        self._failure_escalation = escalation_policy.FailureEscalation()
        self._escalation_monitor: asyncio.Task | None = None
        self._escalation_loop: asyncio.AbstractEventLoop | None = None
        self._redelivery: asyncio.Task | None = None
        # H083: track the current adapter while preserving platform pause intent
        # across replacement. These controls do not write profile/config state.
        self._platform_paused: dict[str, tuple[ChannelAdapter, str]] = {}
        #: H254: a changed token its channel has not started with yet, and whether the owner
        #: paused the channel (else a pause beside it is this module's own, and temporary).
        self._next_credential: dict[str, tuple[ChannelAdapter, str, bool]] = {}
        self._platform_locks: dict[str, asyncio.Lock] = {}
        self._platform_revisions: dict[str, int] = {}
        self._platform_epoch = 0
        self._platform_stopping = False
        self._platform_stop_in_progress = False
        self._platform_stop_calls = 0
        self._platform_starts: dict[str, asyncio.Task] = {}
        self._platform_cleanup: dict[str, set[asyncio.Task]] = {}
        self._platform_retired: dict[str, list[ChannelAdapter]] = {}
        self._platform_retire_tasks: dict[tuple[str, int], asyncio.Task] = {}

    def register(self, channel: ChannelAdapter) -> None:
        _require_contract(channel)
        cid = channel.channel_id
        old = self.channels.get(cid)
        if old is not channel:
            self._failure_escalation.retire(cid)
            self._cancel_notice_tasks(cid)
            if old is not None:
                self._platform_retired.setdefault(cid, []).append(old)
                try:
                    loop = asyncio.get_running_loop()
                except RuntimeError:
                    pass  # An explicit async start/stop drains it before replacement starts.
                else:
                    task = loop.create_task(self._bounded_platform_stop(cid, old))
                    self._platform_retire_tasks[(cid, id(old))] = task
                    self._track_platform_cleanup(cid, task)
            self._platform_revisions[cid] = self._platform_revisions.get(cid, 0) + 1
            credential = self._next_credential.pop(cid, None)
            if credential is not None and not credential[2]:
                self._platform_paused.pop(cid, None)
            if cid in self._platform_paused:
                # The owner's pause applies to the platform even if its adapter
                # object is replaced. A stale operation still cannot start it.
                self._platform_paused[cid] = (channel, "paused")
            pending = self._platform_starts.get(cid)
            if pending is not None:
                pending.cancel()
        self.channels[channel.channel_id] = channel
        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            pass
        else:
            if self._escalation_loop is None or self._escalation_loop.is_closed():
                self._escalation_loop = running_loop
        health = getattr(channel, "health", None)
        if health is not None and hasattr(health, "on_fatal"):
            revision = self._platform_revisions.get(cid, 0)
            health.on_fatal = lambda reason, cid=cid, source=channel, revision=revision: (
                self._fatal_notice(cid, reason, source, revision))
        logger.info(f"Channel registered: {channel.channel_id}")

    def get(self, channel_id: str):
        return self.channels.get(channel_id)

    def queue_command_menu_refresh(self, *, owner_current=None) -> asyncio.Task[bool] | None:
        """Queue one current Telegram menu publish after an owner skill reload.

        The adapter owns the task and its transport lifetime. This synchronous
        gate reads no private skill catalog and never calls a provider itself.
        """
        cid = "telegram"
        ch = self.channels.get(cid)
        if ch is None or (owner_current is not None and not callable(owner_current)):
            return None
        revision = self._platform_revisions.get(cid)
        epoch = self._platform_epoch

        def current() -> bool:
            try:
                paused = self._platform_paused.get(cid)
                return (not self._platform_stopping
                        and self._platform_epoch == epoch
                        and self._platform_revisions.get(cid) == revision
                        and self.channels.get(cid) is ch
                        and (paused is None or paused[0] is not ch)
                        and not self._platform_retired.get(cid)
                        and not self._platform_cleanup.get(cid)
                        and (owner_current is None or owner_current() is True))
            except Exception:
                return False

        if not current():
            return None
        request = getattr(ch, "request_command_menu_refresh", None)
        return request(guard=current) if callable(request) else None

    def _platform_lock(self, cid: str) -> asyncio.Lock:
        return self._platform_locks.setdefault(cid, asyncio.Lock())

    def _track_platform_cleanup(self, cid: str, task: asyncio.Task) -> None:
        pending = self._platform_cleanup.setdefault(cid, set())
        pending.add(task)

        def done(finished: asyncio.Task) -> None:
            pending.discard(finished)
            if not finished.cancelled():
                with suppress(Exception):
                    finished.exception()  # retrieve a late failure, never echo its details

        task.add_done_callback(done)

    def _current_escalation_source(self, cid: str, source: ChannelAdapter,
                                   revision: int, epoch: int) -> bool:
        if (self._platform_stopping or epoch != self._platform_epoch
                or self.channels.get(cid) is not source
                or self._platform_revisions.get(cid) != revision):
            return False
        paused = self._platform_paused.get(cid)
        return not ((paused is not None and paused[0] is source)
                    or self._platform_retired.get(cid) or self._platform_cleanup.get(cid))

    def _ready_escalation_destination(self, cid: str, destination: ChannelAdapter,
                                      revision: int, epoch: int) -> bool:
        if (not self._current_escalation_source(cid, destination, revision, epoch)
                or not getattr(destination, "_running", False)):
            return False
        try:
            return destination.health.state != "fatal"
        except Exception:
            return False

    @staticmethod
    def _confirmed_failure(source: ChannelAdapter, snapshot: dict) -> bool:
        if type(snapshot) is not dict:
            return False
        if snapshot.get("state") == "fatal":
            return True
        return (snapshot.get("state") == "retrying" and getattr(source, "_running", False)
                and type(snapshot.get("failures")) is int and snapshot["failures"] > 0)

    def _sample_escalation(self, epoch: int) -> None:
        current = {cid: (source, self._platform_revisions.get(cid, 0))
                   for cid, source in tuple(self.channels.items())}
        self._failure_escalation.prune(current)
        for cid, (source, revision) in current.items():
            if (self._platform_stopping or epoch != self._platform_epoch
                    or self.channels.get(cid) is not source
                    or self._platform_revisions.get(cid) != revision):
                continue
            if not self._current_escalation_source(cid, source, revision, epoch):
                self._failure_escalation.observe(cid, source, revision,
                                                 {"state": "unknown"}, False)
                continue
            try:
                raw = source.health_snapshot()
                snapshot = raw if type(raw) is dict else {"state": "unknown"}
            except Exception:
                snapshot = {"state": "unknown"}
            if not self._current_escalation_source(cid, source, revision, epoch):
                continue
            eligible = snapshot.get("state") == "fatal" or bool(getattr(source, "_running", False))
            if self._failure_escalation.observe(cid, source, revision, snapshot, eligible):
                self._queue_escalation_notice(cid, source, revision, epoch,
                                              fatal=snapshot.get("state") == "fatal")

    async def _monitor_escalation(self, epoch: int) -> None:
        while epoch == self._platform_epoch and not self._platform_stopping:
            await asyncio.sleep(escalation_policy.MONITOR_INTERVAL)
            if epoch != self._platform_epoch or self._platform_stopping:
                return
            self._sample_escalation(epoch)

    async def _replace_escalation_monitor(self, epoch: int) -> None:
        old, self._escalation_monitor = self._escalation_monitor, None
        if old is not None:
            old.cancel()
            await asyncio.gather(old, return_exceptions=True)
        if epoch == self._platform_epoch and not self._platform_stopping:
            self._escalation_monitor = asyncio.create_task(
                self._monitor_escalation(epoch), name="channel-failure-monitor")

    async def _replace_redelivery(self, epoch: int) -> None:
        """H081: send again what a dead process or an outage cut off, once its channel works."""
        await self._stop_redelivery()
        if epoch != self._platform_epoch or self._platform_stopping:
            return

        def ready(cid: str) -> bool:
            channel, revision = self.channels.get(cid), self._platform_revisions.get(cid)
            return (channel is not None and revision is not None
                    and self._ready_escalation_destination(cid, channel, revision, epoch)
                    and channel.health.state == "healthy")

        self._redelivery = asyncio.create_task(redelivery.run(
            self, ready, lambda: epoch == self._platform_epoch and not self._platform_stopping),
            name="channel-redelivery")

    async def _stop_redelivery(self) -> None:
        from agents.core.lifecycle_budget import TASK_CANCEL_BUDGET

        task, self._redelivery = getattr(self, "_redelivery", None), None
        if task is not None:
            task.cancel()
            await asyncio.wait({task}, timeout=TASK_CANCEL_BUDGET)

    def _cancel_notice_tasks(self, cid: str | None = None) -> None:
        for task, owner in tuple(self._notice_owners.items()):
            if cid is None or owner[0] == cid:
                task.cancel()

    async def _stop_escalation(self) -> None:
        from agents.core.lifecycle_budget import TASK_CANCEL_BUDGET

        monitor, self._escalation_monitor = self._escalation_monitor, None
        if monitor is not None:
            monitor.cancel()
            await asyncio.wait({monitor}, timeout=TASK_CANCEL_BUDGET)
        self._cancel_notice_tasks()
        if self._notices:
            await asyncio.wait(set(self._notices), timeout=TASK_CANCEL_BUDGET)
        self._failure_escalation.reset()

    async def wait_platform_cleanup(self, cid: str) -> None:
        """Wait for already scheduled late cleanup (used by lifecycle tests)."""
        while pending := tuple(self._platform_cleanup.get(cid, ())):
            await asyncio.gather(*pending, return_exceptions=True)

    async def _drain_retired(self, cid: str) -> bool:
        """Close each replaced instance before its replacement may start."""
        for old in list(self._platform_retired.get(cid, ())):
            key = (cid, id(old))
            task = self._platform_retire_tasks.get(key)
            if task is None:
                task = asyncio.create_task(self._bounded_platform_stop(cid, old))
                self._platform_retire_tasks[key] = task
                self._track_platform_cleanup(cid, task)
            try:
                stopped = await asyncio.shield(task)
            except asyncio.CancelledError:
                raise
            except Exception:
                stopped = False
            self._platform_retire_tasks.pop(key, None)
            if not stopped:
                return False
            if old in self._platform_retired.get(cid, ()):
                self._platform_retired[cid].remove(old)
        return True

    async def _bounded_platform_stop(self, cid: str, ch: ChannelAdapter) -> bool:
        from agents.core.lifecycle_budget import CHANNEL_STOP_BUDGET

        task = asyncio.create_task(ch.stop())
        try:
            done, _ = await asyncio.wait({task}, timeout=CHANNEL_STOP_BUDGET)
        except asyncio.CancelledError:
            task.cancel()
            self._track_platform_cleanup(cid, task)
            raise
        if not done:
            task.cancel()
            self._track_platform_cleanup(cid, task)
            logger.warning("Channel %s stop did not finish within its budget", cid)
            return False
        if task.cancelled() or task.exception() is not None:
            logger.warning("Channel %s stop failed", cid)
            return False
        return not getattr(ch, "_running", False)

    async def _cleanup_late_start(self, cid: str, ch: ChannelAdapter,
                                  start_task: asyncio.Task) -> None:
        # A shielded SDK worker can finish after its caller timed out or shutdown
        # began. Once it does, close exactly that adapter, never its replacement.
        with suppress(BaseException):
            await start_task
        await self._stop_after_start(cid, ch)

    async def _stop_after_start(self, cid: str, ch: ChannelAdapter) -> None:
        """A failed cleanup is never silently treated as a safe next start."""
        stopped = await self._bounded_platform_stop(cid, ch)
        if not stopped and self.channels.get(cid) is ch:
            self._platform_paused[cid] = (ch, "stop_unconfirmed")

    async def _bounded_platform_start(self, cid: str, ch: ChannelAdapter,
                                      *, owner_resume: bool = False) -> str:
        from agents.core.lifecycle_budget import CHANNEL_START_BUDGET

        epoch = self._platform_epoch
        revision = self._platform_revisions.get(cid, 0)
        task = asyncio.create_task(ch.start())
        self._platform_starts[cid] = task
        try:
            done, _ = await asyncio.wait({task}, timeout=CHANNEL_START_BUDGET)
            if not done:
                task.cancel()
                cleanup = asyncio.create_task(self._cleanup_late_start(cid, ch, task))
                self._track_platform_cleanup(cid, cleanup)
                return "start_unconfirmed"
            if (self._platform_stopping or epoch != self._platform_epoch
                    or revision != self._platform_revisions.get(cid)
                    or self.channels.get(cid) is not ch):
                await self._stop_after_start(cid, ch)
                return "owner_changed" if self.channels.get(cid) is not ch else "shutdown"
            if owner_resume and _safe_mode_active():
                await self._stop_after_start(cid, ch)
                return "safe_mode"
            if (task.cancelled() or task.exception() is not None
                    or not getattr(ch, "_running", False)):
                await self._stop_after_start(cid, ch)
                return "start_failed"
            return "resumed"
        except asyncio.CancelledError:
            task.cancel()
            cleanup = asyncio.create_task(self._cleanup_late_start(cid, ch, task))
            self._track_platform_cleanup(cid, cleanup)
            raise
        finally:
            if self._platform_starts.get(cid) is task:
                self._platform_starts.pop(cid, None)

    async def platform_snapshot(self) -> dict[str, dict]:
        """Bounded callers may render the registered channels and pause intent."""
        rows = {}
        for cid, ch in list(self.channels.items()):
            try:
                row = ch.health_snapshot()
                row = dict(row) if isinstance(row, dict) else {"state": "unknown"}
            except Exception:
                row = {"state": "unknown"}
            paused = self._platform_paused.get(cid)
            row["pause_state"] = ("cleanup_unconfirmed" if self._platform_retired.get(cid)
                                  else paused[1] if paused and paused[0] is ch else None)
            rows[cid] = row
        return rows

    def _pause_is_the_owners(self, cid: str) -> None:
        """A token change that is still being tried must not lift the pause (H254)."""
        if (pending := self._next_credential.get(cid)) is not None:
            self._next_credential[cid] = (pending[0], pending[1], True)

    async def pause_failed(self, cid: str) -> dict[str, str]:
        if self._platform_stopping:
            return {"status": "shutdown"}
        async with self._platform_lock(cid):
            ch = self.channels.get(cid)
            if ch is None:
                return {"status": "unknown"}
            paused = self._platform_paused.get(cid)
            if paused and paused[0] is ch:
                self._pause_is_the_owners(cid)
                return {"status": "already_paused"}
            if self._platform_stopping:
                return {"status": "shutdown"}
            try:
                health = ch.health_snapshot()
            except Exception:
                return {"status": "not_failed"}
            if not isinstance(health, dict) or not (
                health.get("state") == "fatal" or
                (health.get("state") == "retrying"
                 and type(health.get("failures")) is int and health["failures"] > 0)
            ):
                return {"status": "not_failed"}
            epoch = self._platform_epoch
            revision = self._platform_revisions.get(cid)
            self._pause_is_the_owners(cid)
            self._platform_paused[cid] = (ch, "stop_unconfirmed")
            stopped = await self._bounded_platform_stop(cid, ch)
            if (epoch != self._platform_epoch or revision != self._platform_revisions.get(cid)
                    or self.channels.get(cid) is not ch):
                return {"status": "owner_changed"}
            if stopped:
                self._platform_paused[cid] = (ch, "paused")
                return {"status": "paused"}
            return {"status": "stop_unconfirmed"}

    async def resume_paused(self, cid: str) -> dict[str, str]:
        if self._platform_stopping:
            return {"status": "shutdown"}
        async with self._platform_lock(cid):
            ch = self.channels.get(cid)
            if ch is None:
                return {"status": "unknown"}
            paused = self._platform_paused.get(cid)
            if paused is None or paused[0] is not ch:
                return {"status": "not_paused"}
            if self._platform_stopping:
                return {"status": "shutdown"}
            if _safe_mode_active():
                return {"status": "safe_mode"}
            if self._platform_cleanup.get(cid):
                return {"status": "start_unconfirmed"}
            epoch = self._platform_epoch
            revision = self._platform_revisions.get(cid)
            if not await self._drain_retired(cid):
                return {"status": "cleanup_unconfirmed"}
            if (self._platform_stopping or epoch != self._platform_epoch):
                return {"status": "shutdown"}
            if self.channels.get(cid) is not ch or revision != self._platform_revisions.get(cid):
                return {"status": "owner_changed"}
            if _safe_mode_active():
                return {"status": "safe_mode"}
            if paused[1] == "stop_unconfirmed":
                # _running may turn False before an SDK close finishes. Retry the
                # idempotent stop; a flag alone is never evidence of teardown.
                if not await self._bounded_platform_stop(cid, ch):
                    return {"status": "stop_unconfirmed"}
                if (self.channels.get(cid) is not ch
                        or revision != self._platform_revisions.get(cid)):
                    return {"status": "owner_changed"}
                if self._platform_stopping or epoch != self._platform_epoch:
                    return {"status": "shutdown"}
                if _safe_mode_active():
                    return {"status": "safe_mode"}
                self._platform_paused[cid] = (ch, "paused")
            pending = self._next_credential.get(cid)
            if pending is not None and pending[0] is ch:
                ch.set_token(pending[1])         # stopped, by the check above or by the pause
                if not pending[1]:
                    ch.health.failed_fatally("invalid_credential")
                    return {"status": "no_credential"}
            result = await self._bounded_platform_start(cid, ch, owner_resume=True)
            if result == "resumed":
                self._platform_paused.pop(cid, None)
                self._next_credential.pop(cid, None)
            return {"status": result}

    async def activate(self, cid: str, token: str, *, build: Callable[[str], ChannelAdapter],
                       refresh: Callable[[ChannelAdapter], None]) -> dict[str, str]:
        """H017 — the owner starts channel *cid* now, with *token* and the settings in effect.

        A channel that was not wired at start is built (*build*), registered and started. One
        that exists is closed and opened again in place (*refresh* gives it the settings it was
        built with), so the hooks its owners put on it stay; an owner's pause is lifted, since
        the owner asked for it to run. In safe mode nothing is closed and nothing starts."""
        if self._platform_stopping:
            return {"status": "shutdown"}
        if _safe_mode_active():
            return {"status": "safe_mode"}
        async with self._platform_lock(cid):
            if self.channels.get(cid) is None:
                if not token:
                    return {"status": "no_credential"}
                ch = build(token)
                self.register(ch)
                return {"status": await self._start_with_new_credential(cid, ch, token, False)}
        return await self.change_credential(cid, token, refresh=refresh)

    async def open(self, cid: str, *, build: Callable[[], ChannelAdapter], anew: bool = False) -> dict[str, str]:
        """H118 — the owner turns on channel *cid*, which has no token. One that runs is left as
        it is, with the browsers and calls it holds, unless *anew*: then it is closed first and
        the new one starts with the settings in effect."""
        if self._platform_stopping:
            return {"status": "shutdown"}
        if _safe_mode_active():
            return {"status": "safe_mode"}
        async with self._platform_lock(cid):
            ch = self.channels.get(cid)
            if ch is not None:
                if getattr(ch, "_running", False) and not anew:
                    return {"status": "resumed"}
                if (closed := await self._close_for_good(cid, ch)) != "stopped":
                    return {"status": closed}
            ch = build()
            self.register(ch)
            return {"status": await self._bounded_platform_start(cid, ch, owner_resume=True)}

    async def deactivate(self, cid: str) -> dict[str, str]:
        """H151 — the owner turned channel *cid* off: close it and forget it, as after a start
        without it. Nothing comes in or goes out on it until :meth:`activate` or :meth:`open`."""
        if self._platform_stopping:
            return {"status": "shutdown"}
        async with self._platform_lock(cid):
            ch = self.channels.get(cid)
            return {"status": "stopped" if ch is None else await self._close_for_good(cid, ch)}

    async def _close_for_good(self, cid: str, ch: ChannelAdapter) -> str:
        """Stop *ch* and take it off the registry. One that did not confirm its stop stays, so
        nothing can open a second session beside it."""
        stopped = await self._bounded_platform_stop(cid, ch)
        if self.channels.get(cid) is not ch:
            return "owner_changed"
        if not stopped or self._platform_cleanup.get(cid):
            self._pause_is_the_owners(cid)
            self._platform_paused[cid] = (ch, "stop_unconfirmed")
            return "stop_unconfirmed"
        self._failure_escalation.retire(cid)
        self._cancel_notice_tasks(cid)
        self._platform_revisions[cid] = self._platform_revisions.get(cid, 0) + 1
        self._platform_paused.pop(cid, None)
        self._next_credential.pop(cid, None)
        self.channels.pop(cid)
        logger.info("Channel turned off: %s", cid)
        return "stopped"

    async def change_credential(self, cid: str, token: str, *,
                                refresh: Callable[[ChannelAdapter], None] | None = None) -> dict[str, str]:
        """H254 — the channel's token was rotated or ended at its external source: close the
        old session, then open one with *token*. With no token it stays closed and says so.
        A channel the owner paused keeps its pause and starts with the new token later.

        Safe to repeat until it succeeds: the token is kept as the channel's next one from
        the first call on, so neither a retry nor the owner's resume starts the old one.

        *refresh* is :meth:`activate`'s: the channel is reopened although its token is the same."""
        if self._platform_stopping:
            return {"status": "shutdown"}
        async with self._platform_lock(cid):
            ch = self.channels.get(cid)
            if ch is None or not callable(getattr(ch, "set_token", None)):
                return {"status": "unknown"}
            pending = self._next_credential.get(cid)
            if refresh is not None:
                refresh(ch)
            if (refresh is None and token and pending is None and cid not in self._platform_paused
                    and getattr(ch, "_running", False) and getattr(ch, "token", None) == token):
                return {"status": "resumed"}         # it runs with this token already
            by_owner = refresh is None and (
                pending[2] if pending is not None else cid in self._platform_paused)
            self._next_credential[cid] = (ch, token, by_owner)
            stopped = await self._bounded_platform_stop(cid, ch)
            if self.channels.get(cid) is not ch:
                return {"status": "owner_changed"}
            if not stopped:
                # Never a second session beside one that may still be open. The ended token
                # itself is refused by the channel's request hook.
                self._platform_paused[cid] = (ch, "stop_unconfirmed")
                return {"status": "stop_unconfirmed"}
            ch.set_token(token)
            if by_owner:
                self._platform_paused[cid] = (ch, "paused")
            elif self._platform_cleanup.get(cid):
                return {"status": "stop_unconfirmed"}
            else:
                self._platform_paused.pop(cid, None)
            status = await self._start_with_new_credential(cid, ch, token, by_owner)
            if status not in ("start_failed", "start_unconfirmed"):
                self._next_credential.pop(cid, None)
            return {"status": status}

    async def _start_with_new_credential(self, cid: str, ch: ChannelAdapter, token: str, by_owner: bool) -> str:
        if not token:
            ch.health.failed_fatally("invalid_credential")
            return "no_credential"
        if by_owner:
            return "paused"
        if self._platform_stopping:
            return "shutdown"
        if _safe_mode_active():
            return "safe_mode"
        status = await self._bounded_platform_start(cid, ch)
        if status == "start_failed" and ch.health_snapshot().get("fatal") == "invalid_credential":
            return "invalid_credential"              # an answer, not a failure: trying again changes nothing
        return status

    async def start_all(self) -> None:
        if self._platform_stop_calls:
            return
        # An explicit new lifecycle can reopen after stop_all; a pending old start
        # still carries its earlier epoch and must close its own adapter when done.
        self._platform_stopping = False
        self._platform_epoch += 1
        epoch = self._platform_epoch
        self._escalation_loop = asyncio.get_running_loop()
        await self._replace_escalation_monitor(epoch)
        if self._platform_stopping or epoch != self._platform_epoch:
            return
        # H081: close the ledger rows a previous process left open.
        store = delivery_ledger.store()
        if store is not None:
            try:
                store.recover()
            except Exception:
                logger.warning("Delivery ledger recovery failed", exc_info=True)
        await self._replace_redelivery(epoch)
        if self._platform_stopping or epoch != self._platform_epoch:
            return
        for cid, ch in list(self.channels.items()):
            async with self._platform_lock(cid):
                if self._platform_stopping or epoch != self._platform_epoch:
                    return
                if self.channels.get(cid) is not ch:
                    continue
                if not await self._drain_retired(cid):
                    log_error(logger, E_CHANNEL_START_FAIL, name=cid, detail="old adapter cleanup unconfirmed")
                    continue
                if (self._platform_stopping or epoch != self._platform_epoch
                        or self.channels.get(cid) is not ch):
                    return
                if cid in self._platform_paused or self._platform_cleanup.get(cid):
                    continue
                if getattr(ch, "_running", False):
                    continue
                result = await self._bounded_platform_start(cid, ch)
                if result != "resumed":
                    log_error(logger, E_CHANNEL_START_FAIL, name=cid, detail=result)

    async def stop_all(self) -> None:
        """Stop every channel, each within CHANNEL_STOP_BUDGET (H677): one that hangs is
        named and left behind, never allowed to hold the rest of shutdown."""
        # Legacy in-process harnesses construct a manager with __new__ and only set
        # channels. Give that minimal object the same lifecycle bookkeeping.
        if not hasattr(self, "_platform_epoch"):
            self._platform_epoch = 0
            self._platform_starts = {}
            self._platform_cleanup = {}
            self._platform_retired = {}
            self._platform_retire_tasks = {}
            self._platform_stop_calls = 0
        if not hasattr(self, "_failure_escalation"):
            self._failure_escalation = escalation_policy.FailureEscalation()
            self._escalation_monitor = None
            self._escalation_loop = None
            self._notices = set()
            self._notice_owners = {}
        self._platform_stopping = True
        self._platform_stop_calls += 1
        self._platform_stop_in_progress = True
        self._platform_epoch += 1
        for task in tuple(self._platform_starts.values()):
            task.cancel()
        try:
            await self._stop_escalation()
            await self._stop_redelivery()
            for cid, ch in list(self.channels.items()):
                # Do not wait for a start/resume lock: a shielded SDK worker may
                # still own it. Stop gets its own short budget, then late-start
                # cleanup closes that same adapter once the worker finally exits.
                await self._bounded_platform_stop(cid, ch)
            for cid in list(self._platform_retired):
                await self._drain_retired(cid)
        finally:
            self._platform_stop_calls -= 1
            self._platform_stop_in_progress = bool(self._platform_stop_calls)

    def _fatal_notice(self, channel_id: str, _reason: str,
                      source: ChannelAdapter | None = None, revision: int | None = None) -> None:
        """Admit a native fatal callback on the manager loop with exact source ownership."""
        source = self.channels.get(channel_id) if source is None else source
        revision = self._platform_revisions.get(channel_id) if revision is None else revision
        loop = self._escalation_loop
        if source is None or revision is None or loop is None or loop.is_closed():
            return
        epoch = self._platform_epoch
        try:
            if asyncio.get_running_loop() is loop:
                self._admit_fatal_notice(channel_id, source, revision, epoch)
                return
        except RuntimeError:
            pass
        # Closed loop: the future monitor can observe an unspent fatal state.
        with suppress(RuntimeError):
            loop.call_soon_threadsafe(self._admit_fatal_notice, channel_id, source, revision, epoch)

    def _admit_fatal_notice(self, cid: str, source: ChannelAdapter,
                            revision: int, epoch: int) -> None:
        if not self._current_escalation_source(cid, source, revision, epoch):
            return
        if self._failure_escalation.fatal(cid, source, revision):
            self._queue_escalation_notice(cid, source, revision, epoch, fatal=True)

    def _queue_escalation_notice(self, cid: str, source: ChannelAdapter,
                                 revision: int, epoch: int, *, fatal: bool) -> None:
        """Spend the episode once; use only an existing governed direct-send route."""
        from .outbound import resolve_destination

        label = _NOTICE_LABELS.get(cid)
        subject = f"Nerva's {label} channel" if label else "A channel"
        text = (f"{subject} is unavailable. Check Channel Status."
                if fatal else f"{subject} has been unavailable for several minutes. Check Channel Status.")
        for other in ("telegram",):
            adapter = self.channels.get(other)
            dest_revision = self._platform_revisions.get(other)
            if (other == cid or adapter is None or dest_revision is None
                    or not self._ready_escalation_destination(
                        other, adapter, dest_revision, epoch)):
                continue
            try:
                kwargs, _why = resolve_destination(self, other)
            except Exception:
                logger.warning("Owner notice destination could not be resolved")
                continue
            if kwargs is None:
                continue
            task = asyncio.create_task(self._deliver_escalation_notice(
                cid, source, revision, epoch, other, adapter, dest_revision, text, kwargs))
            self._notices.add(task)
            self._notice_owners[task] = (cid, source, revision, epoch)

            def done(finished: asyncio.Task) -> None:
                self._notices.discard(finished)
                self._notice_owners.pop(finished, None)
                if not finished.cancelled():
                    with suppress(Exception):
                        finished.exception()

            task.add_done_callback(done)
            return
        logger.error("A channel is unavailable and no owner notice destination is ready")

    async def _deliver_escalation_notice(self, cid: str, source: ChannelAdapter,
                                          revision: int, epoch: int, other: str,
                                          destination: ChannelAdapter, dest_revision: int | None,
                                          text: str, kwargs: dict) -> None:
        if not self._current_escalation_source(cid, source, revision, epoch):
            return
        if (dest_revision is None or not self._ready_escalation_destination(
                other, destination, dest_revision, epoch)):
            return
        try:
            raw = source.health_snapshot()
            snapshot = raw if type(raw) is dict else {"state": "unknown"}
        except Exception:
            return
        if (not self._current_escalation_source(cid, source, revision, epoch)
                or not self._confirmed_failure(source, snapshot)
                or not self._ready_escalation_destination(
                    other, destination, dest_revision, epoch)):
            return
        await self.send(other, text, voice=False, plain=True, **kwargs)

    async def send(self, channel: str, response, **kwargs) -> SendResult:
        """Dispatch a generic response on a direct-send channel. A channel that does not
        declare ``channel.send`` (:func:`_sends`) is refused, never sent."""
        ch = self.channels.get(channel)
        if not ch:
            return SendResult.refused("no_channel")
        from .outbound_safety import is_silence

        # Even a no-op reply must not silently accept an invalid supplied key.
        if "delivery_key" in kwargs and not delivery_ledger.valid_delivery_key(kwargs["delivery_key"]):
            return SendResult.refused("bad_delivery_key")
        if is_silence(_delivery_text(response)):
            # H069: the agent's choice to send nothing — no message and no receipt.
            return SendResult.sent("silence")
        delivery_key = kwargs.pop("delivery_key", None)
        if self._contract_denial(channel, response, kwargs) is not None:
            return SendResult.refused("contract")
        if channel in ("telegram", "web") or packaged(channel) is not None:
            return await self._ledgered(channel, ch, response, kwargs, delivery_key,
                                        lambda: ch.send(response, **kwargs), reply=True)
        elif channel == "voice":
            return await self._ledgered(channel, ch, response, kwargs, delivery_key,
                                        lambda: ch.send(response))
        return SendResult.refused("no_channel")

    async def delete_reply(self, channel: str, chat, message_id: int, *, asker: str | None,
                           owner: bool) -> tuple[str, int, int]:
        """H683 — take back the reply *message_id* is a part of, every message of it. The person it
        answered may, and the *owner*. It crosses the contract its send crossed. Answers how that
        went, how many of its messages are gone, and how many it had: ``deleted``, ``partly``
        (Telegram refused the rest), ``unconfirmed``, or why nothing was tried: ``unsupported``,
        ``being_written``, ``unknown`` (no reply of the last days), ``not_yours``, ``refused``."""
        ch = self.channels.get(channel)
        if ch is None or not ch.descriptor.supports_delete:
            return "unsupported", 0, 0
        if ch.being_written(chat, message_id):
            return "being_written", 0, 0
        store = delivery_ledger.store()
        reply = store.sent_reply(channel, chat, message_id) if store is not None else None
        if reply is None:
            return "unknown", 0, 0
        parts = len(reply.message_ids)
        if not owner and (asker is None or reply.asker != asker):
            return "not_yours", 0, parts
        if self._contract_denial(channel, "", {"chat_id": chat}) is not None:
            return "refused", 0, parts
        results = {number: await ch.delete_message(chat, number) for number in reply.message_ids}
        gone = [number for number, result in results.items() if result]
        if gone:
            store.taken_back(reply, gone)
        if len(gone) == parts:
            return "deleted", parts, parts
        refused = any(result.reason == "not_deletable" for result in results.values())
        return "partly" if refused else "unconfirmed", len(gone), parts

    async def send_again(self, channel: str, response, delivery: delivery_ledger.Delivery,
                         **kwargs) -> SendResult:
        """H081 — one more try of a kept reply, as its own receipt (:mod:`.redelivery`)."""
        ch = self.channels.get(channel)
        if ch is None or self._contract_denial(channel, response, kwargs) is not None:
            delivery.give_up("not_sent")
            return SendResult.refused("contract")
        return await self._ledgered(channel, ch, response, kwargs, None,
                                    lambda: ch.send(response, **kwargs), delivery=delivery)

    @staticmethod
    async def _ledgered(channel: str, adapter, response, kwargs: dict,
                        delivery_key, send, *, require_ack: bool = False,
                        card_attempt: CardAttempt | None = None, card: bool = False, answer: bool = True,
                        reply: bool = False,
                        delivery: delivery_ledger.Delivery | None = None) -> SendResult:
        """H081 — one send with its ledger row: pending, attempting, then sent / failed /
        partial / unknown. A dead target or a duplicate ``delivery_key`` is not sent (a
        duplicate of a delivered send answers True). A caller's own key needs a durable
        claim before transport; any other send gets a key here (:mod:`.turn_key`), goes out
        even when no receipt can be written. *reply*: words, whose text is kept when they
        belong to a chat's turn (a card is not: its buttons end with the process). *card*: it asks
        for a decision, so no ``/delete`` takes it back (H683). *answer*
        False: the caller records the message in its inbox thread itself. *delivery*: the open
        row of an earlier try, instead of a new one. A resend of the common rule
        (``ChannelAdapter.with_retry``) happens inside *send*: it is the same row and the same key."""
        keyed = delivery_key is not None
        claimed = keyed or delivery is not None
        if not delivery_ledger.valid_delivery_key(delivery_key):
            return SendResult.refused("bad_delivery_key")
        try:
            store = delivery_ledger.store()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("Delivery ledger unavailable", exc_info=True)
            store = None
        if keyed and store is None:
            return SendResult.refused("not_recorded")
        target = _delivery_target(channel, adapter, kwargs)
        if store is not None and delivery is None:
            try:
                claim = {"key": delivery_key} if keyed else {
                    "key": turn_key.next_key(channel, target), "auto": True,
                    "keep": redelivery.kept(channel, target, response, kwargs) if reply else None}
                delivery = store.open_delivery(channel, target, _delivery_text(response), **claim)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning("Delivery ledger claim unavailable", exc_info=True)
                if keyed:
                    return SendResult.refused("not_recorded")
        if keyed and delivery is None:
            return SendResult.refused("not_recorded")
        if delivery is not None and not delivery.send:
            if card_attempt is not None:
                card_attempt.disposition = "skipped"
            if delivery.already_sent:
                return SendResult.sent("duplicate")
            return (SendResult.failed("not_found", "dead_target") if delivery.dead
                    else SendResult.refused("already_tried"))
        outcome, token = delivery_ledger.begin_outcome()
        try:
            if delivery is not None:
                if claimed:
                    try:
                        if delivery.attempting_checked() is not True:
                            return SendResult.refused("not_recorded")
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        logger.warning("Delivery ledger attempt claim unavailable", exc_info=True)
                        return SendResult.refused("not_recorded")
                else:
                    delivery.attempting()
            try:
                if card_attempt is not None:
                    # An exception inside the adapter may follow a completed POST.
                    # Keep the conservative state until the adapter returns.
                    card_attempt.disposition = "unknown"
                with turn_answers.claimed() as files:
                    result = result_of(await send(), outcome)
                ok = bool(result)
                if (require_ack and not ok and outcome.kind is None and not outcome.partial
                        and not outcome.ambiguous and not outcome.dead and not outcome.fatal):
                    # A card transport returned no usable native receipt. It may have
                    # reached the platform; retain an adapter's definite failure note.
                    outcome.kind = "missing_ack"
                    outcome.ambiguous = True
                    result = result_of(False, outcome)
            except BaseException as exc:
                if card_attempt is not None:
                    card_attempt.disposition = "unknown"
                if delivery is not None:
                    delivery.raised(exc)
                if answer and isinstance(exc, asyncio.CancelledError):
                    turn_answers.note(channel, target, response, confirmed=False, files=files)
                raise
        finally:
            delivery_ledger.end_outcome(token)
        if card_attempt is not None:
            card_attempt.disposition = (
                "sent" if ok else "partial" if outcome.partial else
                "unknown" if outcome.ambiguous else "failed"
            )
            card_attempt.result = result
        if delivery is not None:
            delivery.finished(ok, outcome, card=card)
        if answer and (ok or outcome.partial or outcome.ambiguous or files):
            turn_answers.note(channel, target, response, confirmed=bool(ok or files), files=files)
        delivery_ledger.note_target(store, channel, target, ok, outcome)
        health = getattr(adapter, "health", None)
        if (outcome.fatal and health is not None and hasattr(health, "failed_fatally")
                and getattr(health, "state", None) != "healthy"):
            # H100: the platform refused the credential on a send of a channel with no
            # healthy poll proving otherwise: show it, do not hide it.
            health.failed_fatally(outcome.fatal)
        return result

    async def send_pending_card(self, channel: str, response, markup: dict, *,
                                attempt: CardAttempt | None = None, **kwargs) -> int | None:
        """Direct Telegram prompt delivery through the existing send contract.

        A verified Bot API message receipt is required to bind buttons; any other
        channel is refused.
        """
        # The ledger stores no native receipt. A keyed duplicate cannot return a
        # bindable message ID, so these prompt APIs refuse supplied keys outright.
        if attempt is not None and type(attempt) is not CardAttempt:
            return None
        if attempt is not None:
            attempt.disposition = "not_attempted"
        if "delivery_key" in kwargs:
            return None
        ch = self.channels.get(channel)
        send = getattr(ch, "send_pending_card", None)
        if (channel != "telegram" or not callable(send) or type(markup) is not dict
                or self._contract_denial(channel, response, {**kwargs, "reply_markup": markup})
                is not None):
            return None
        receipt = None

        async def transport():
            nonlocal receipt
            receipt = await send(response, reply_markup=markup, **kwargs)
            return type(receipt) is int and receipt > 0

        ok = await self._ledgered(channel, ch, response, kwargs, None, transport,
                                  require_ack=True, card_attempt=attempt, card=True)
        return receipt if ok else None

    async def send_channel_reply(self, channel: str, response, **kwargs) -> SendResult:
        """Dispatch an already-governed `channel.reply` task.

        This is the transport seam consumed by ChannelReplyBroker.execute after the
        durable approval/Ultron path. A channel that does not declare ``channel.reply``
        (:func:`_sends`) is refused, never sent.
        """
        ch = self.channels.get(channel)
        if not ch:
            return SendResult.refused("no_channel")
        delivery_key = kwargs.pop("delivery_key", None)
        if self._reply_contract_denial(channel, response, kwargs) is not None:
            return SendResult.refused("contract")
        if _sends(channel, REPLY_KIND):
            # H068: a long one is written in place, under this one contract and this one receipt.
            in_place = reply_stream.written_in_place(ch, response, kwargs) and self._streams_to(channel, kwargs)
            send = ((lambda: reply_stream.write(ch, response, kwargs)) if in_place
                    else (lambda: ch.send(response, **kwargs)))
            return await self._ledgered(channel, ch, response, kwargs, delivery_key, send, answer=False)
        return SendResult.refused("no_channel")

    def _streams_to(self, channel: str, options: dict) -> bool:
        try:
            return self.streams is not None and self.streams(channel, options) is True
        except Exception:
            logger.warning("whether to write in place on %s cannot be read; sending whole", channel, exc_info=True)
            return False

    async def send_channel_file(self, channel: str, item, *, chat_id, message_thread_id=None,
                                delivery_key=None, **_reply) -> SendResult:
        """H107: the file of an approved ``channel.reply`` task. The channel must carry files, and
        the chat must still be the owner's: who that is can change while a request waits. A file
        the platform does not take is answered there with the reason."""
        sent, outcome = await self._owner_file(channel, item, chat_id, message_thread_id, delivery_key,
                                               self._reply_contract_denial, answer=False)
        if outcome is not None:
            topic = {} if message_thread_id is None else {"message_thread_id": message_thread_id}
            await self.send_channel_reply(channel, self.channels[channel].undelivered("The file you approved", outcome),
                                          chat_id=chat_id, plain=True, voice=False, **topic)
        return sent

    async def send_file(self, channel: str, item, what: str, *, chat_id, message_thread_id=None,
                        delivery_key: str) -> str:
        """H480: a file a script sends to the owner's chat, with no turn and no request: "" when
        Telegram took it, else the sentence that says what became of *what*."""
        sent, outcome = await self._owner_file(channel, item, chat_id, message_thread_id, delivery_key,
                                               self._contract_denial, answer=True)
        if sent:
            return ""
        if outcome is not None:
            return self.channels[channel].undelivered(what, outcome).rstrip(".")
        return (f"{what} was not sent: its delivery could not be recorded, or this chat no longer "
                "takes messages from the bot")

    async def _owner_file(self, channel: str, item, chat_id, message_thread_id, delivery_key,
                          denial, *, answer: bool) -> tuple[SendResult, delivery_ledger.SendOutcome | None]:
        """One checked file to a chat that is the owner's now: whether it went, and what the
        platform said of one it did not take (None when it was never handed over)."""
        ch = self.channels.get(channel)
        owners = getattr(ch, "is_owner_chat", None)
        if ch is None or not ch.descriptor.supports_media or not callable(owners) or owners(chat_id) is not True:
            return SendResult.refused("recipient_not_allowed"), None
        label, where = f"[file: {item.name}]", {"chat_id": chat_id}
        if denial(channel, label, where) is not None:
            return SendResult.refused("contract"), None
        failed: list = []

        async def transport() -> SendResult:
            ok = await ch.send_file(chat_id, item, message_thread_id=message_thread_id)
            if not ok:
                failed.append(delivery_ledger.current_outcome())
            return ok

        sent = await self._ledgered(channel, ch, label, where, delivery_key, transport, answer=answer)
        return sent, failed[0] if failed else None

    @staticmethod
    def _contract_payload_for(kind: str, channel: str, response, kwargs: dict) -> dict:
        keys = sorted(str(k) for k in kwargs)
        return {
            "kind": kind,
            "channel": channel,
            "message_len": len(str(response or "")),
            "kwarg_keys": keys,
            "kwarg_count": len(keys),
        }

    def _contract_payload(self, channel: str, response, kwargs: dict) -> dict:
        return self._contract_payload_for(CHANNEL_SEND_CONTRACT_KIND, channel, response, kwargs)

    def _reply_contract_payload(self, channel: str, response, kwargs: dict) -> dict:
        return self._contract_payload_for(
            CHANNEL_REPLY_TRANSPORT_CONTRACT_KIND, channel, response, kwargs
        )

    def _contract_denial(self, channel: str, response, kwargs: dict) -> str | None:
        try:
            decision = CHANNEL_SEND_CONTRACT.evaluate(
                self._contract_payload(channel, response, kwargs),
                now=time.time(),
            )
        except Exception:
            logger.warning(
                "channel-send contract evaluation failed for %s",
                channel,
                exc_info=True,
            )
            return "contract_error"
        return contract_denial(decision)

    def _reply_contract_denial(self, channel: str, response, kwargs: dict) -> str | None:
        try:
            decision = CHANNEL_REPLY_TRANSPORT_CONTRACT.evaluate(
                self._reply_contract_payload(channel, response, kwargs),
                now=time.time(),
            )
        except Exception:
            logger.warning(
                "channel-reply transport contract evaluation failed for %s",
                channel,
                exc_info=True,
            )
            return "contract_error"
        return contract_denial(decision)
