"""S3: lifecycle events an extension may *watch*, and nothing more than watch.

The full parity backlog (including H021, H163 and H514) also asks for blocking
and modifying hooks. Those need their own kernel-governed authority contracts;
this bus implements observation, and provides no authorization return channel.
An extension already signed, consented, activated and sandboxed (S2) may be told
that something happened. Four properties make that different in kind from a hook:

* **Nothing comes back.** `ExtensionRuntime.observe` reads the exit code and not one
  byte of output. There is no return value to trust, so an observer cannot veto a
  decision, rewrite an identity, admit a sender or add prompt text — not because
  those are filtered out, but because there is no channel for them.
* **The payload is an allowlist.** The original lifecycle events carry only tiny
  summary fields. H485 guardian events additionally carry force-scanned command
  and description excerpts under an explicitly declared subscription. They mask
  recognized credentials and catalogue identifiers, not arbitrary private prose.
  No prompt, model answer, principal field, policy or receipt is assembled.
* **Emission never blocks the caller.** `emit` builds the payload, picks observers
  and returns. Delivery happens on its own task, because an observer runs in a
  container and a container start is measured in seconds while the hot paths that
  emit here budget milliseconds.
* **In order, one at a time.** Each extension has one line (`event_lanes`): it is told
  of the next event when it is done with the one before, in the order they happened. A
  slow extension delays only itself.
* **The backlog is bounded.** Past `MAX_PENDING_EACH` deliveries of one extension, or
  `max_pending` of all, events are dropped and counted. A slow or crashed observer costs
  a counter, never the chat.
* **It ends with the agreement.** `cancel` drops what waits for an extension and ends the
  delivery that runs; the runtime calls it when the extension is deactivated.

Every event here is of the ``observe`` class (:data:`EFFECT`). Those that decide
(``tool.before``, ``verify.before_stop``, ``command.before`` and ``message.before``) exist for the
owner's own hooks only (``hooks.store.EVENTS``) and cannot be declared by an extension.

The cost of that isolation is real and worth naming: one container per delivered
event. This is not a hot-path hook system and is not trying to be one.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import functools
import itertools
import logging
import threading
import time
import uuid
from typing import Any

from ..event_lanes import EventLanes
from .manifest import EVENTS

logger = logging.getLogger("jarvis.extensions.events")

# Exactly what each event carries, and nothing else. Adding a field here is a
# deliberate act with a privacy consequence; forgetting to add one is harmless.
FIELDS: dict[str, tuple[str, ...]] = {
    "command.started": ("command",),
    "command.completed": ("command", "status"),
    "session.started": ("session_id",),
    "session.ended": ("session_id",),
    "tool.completed": ("tool", "status"),
    "approval.smart.requested": ("request_id", "surface", "command", "description"),
    "approval.smart.decided": ("request_id", "surface", "command", "description", "choice", "decided_by"),
    "message.received": ("channel", "session_id", "turn_id", "chars"),
    "turn.completed": ("channel", "session_id", "turn_id", "status", "duration_ms"),
    "session.reset": ("session_id", "previous_session_id"),
    "model.requested": ("request_id", "turn_id", "session_id", "agent_id", "provider", "model"),
    "model.completed": ("request_id", "turn_id", "session_id", "agent_id", "provider", "model", "http_status",
                        "duration_ms"),
    "model.failed": ("request_id", "turn_id", "session_id", "agent_id", "provider", "model", "reason", "http_status",
                     "duration_ms"),
    "subagent.started": ("subagent_id", "agent_id", "session_id", "child_session_id"),
    "subagent.stopped": ("subagent_id", "agent_id", "session_id", "child_session_id", "status", "duration_ms"),
    "task.claimed": ("task_id", "board", "agent_id", "run_id"),
    "task.completed": ("task_id", "board", "agent_id", "run_id"),
    "task.blocked": ("task_id", "board", "agent_id", "run_id"),
    "reaction.changed": ("channel", "chat_kind", "chat_ref", "message_ref", "sender_ref", "added", "removed"),
    "approval.waiting": ("task_id", "kind", "agent_id", "risk_tier"),
    "job.completed": ("job_id", "run_id", "status", "duration_ms"),
    "context.compacted": ("session_id", "kind", "method", "messages_left_out"),
}
#: What an extension can do with any of them: see it. ``hooks.store`` names the other class.
EFFECT = "observe"
SMART_EVENTS = frozenset({"approval.smart.requested", "approval.smart.decided"})
MAX_FIELD_CHARS = 200
MAX_PENDING = 64
#: The most of them that one extension may hold, so that one which hangs leaves room.
MAX_PENDING_EACH = 32
DELIVERY_TIMEOUT_SECONDS = 60.0


class ExtensionEventBus:
    """Fan one lifecycle event out to the activated extensions that declared it."""

    def __init__(self, *, runtime, clock=time.time, max_pending: int = MAX_PENDING,
                 timeout: float = DELIVERY_TIMEOUT_SECONDS, loop=None) -> None:
        self.runtime = runtime
        self._clock = clock
        #: extension id -> what its observer did not take since the hub started, for the owner to see.
        self.trouble: dict[str, dict] = {}
        self._trouble_lock = threading.Lock()
        self._lanes = EventLanes(each=min(MAX_PENDING_EACH, max(1, int(max_pending))), total=max_pending)
        self._timeout = max(0.001, float(timeout))
        self._sequence = itertools.count(1)
        self._loop_lock = threading.Lock()
        self._unscheduled = 0
        # Captured so an emitter that is *not* on the event loop still reaches it.
        # The tool loop hands its events to a worker thread, so without this the
        # busiest of the four events would silently never be delivered.
        self._loop = loop
        if self._loop is None:
            with contextlib.suppress(RuntimeError):
                self._loop = asyncio.get_running_loop()
        # An extension that is deactivated hears nothing more, and stops hearing what it hears.
        retired = getattr(runtime, "on_retire", None)
        if isinstance(retired, list):
            retired.append(self.cancel)

    @property
    def dropped(self) -> int:
        """Deliveries that were given up: no room, or no loop to run on."""
        return self._lanes.dropped + self._unscheduled

    # ── the payload ──────────────────────────────────────────────────────────
    def _payload(self, event: str, fields: dict) -> dict:
        """Build the event from the allowlist. Unknown keys are refused, not dropped.

        Refusing rather than ignoring is the point: a caller that passes `body` or
        `token` has made a mistake about what this surface is for, and silently
        discarding it would let the same call be written again next to a field that
        *is* allowed.
        """
        allowed = FIELDS[event]
        if set(fields) - set(allowed):
            raise ValueError("unknown_event_field")
        if event in SMART_EVENTS:
            fields = self._smart_fields(event, fields)
        payload: dict[str, Any] = {
            "event": event,
            "event_id": f"{int(self._clock() * 1000):d}-{next(self._sequence):d}",
            "occurred_at": round(float(self._clock()), 3),
        }
        for name in allowed:
            value = fields.get(name)
            if value is None:
                payload[name] = None
            elif isinstance(value, str):
                payload[name] = value[:MAX_FIELD_CHARS]
            elif type(value) is bool or type(value) is int:
                payload[name] = value
            else:
                raise ValueError("invalid_event_field")
        return payload

    @staticmethod
    def _smart_fields(event: str, fields: dict) -> dict:
        """Force scanning before truncation at this consented text boundary.

        Unlike the other lifecycle events, these two carry excerpts of operation
        text. Recognized secrets are masked; arbitrary private prose is not.
        A preparation failure refuses observation, never the guardian decision.
        """
        from ..log_catalogue import CatalogueScanner
        from ..security.scanner import SecretScanner

        if set(fields) != set(FIELDS[event]) or any(type(v) is not str for v in fields.values()):
            raise ValueError("invalid_event_field")
        try:
            identity = uuid.UUID(fields["request_id"])
        except ValueError:
            raise ValueError("invalid_event_field") from None
        if identity.version != 4 or identity.hex != fields["request_id"] or fields["surface"] != "smart":
            raise ValueError("invalid_event_field")
        if event == "approval.smart.decided" and (
            fields["choice"] not in {"smart_approve", "smart_deny"} or fields["decided_by"] != "aux_llm"
        ):
            raise ValueError("invalid_event_field")
        clean = dict(fields)
        scanner = SecretScanner()
        catalogue = CatalogueScanner()
        for name, limit in (("command", 4000), ("description", 1000)):
            value = fields[name]
            if len(value) > limit:
                raise ValueError("invalid_event_field")
            value.encode("utf-8")
            redacted = scanner.redact(value)
            if type(redacted) is not str:
                raise ValueError("invalid_event_field")
            redacted.encode("utf-8")
            redacted = catalogue.redact(redacted)
            if type(redacted) is not str:
                raise ValueError("invalid_event_field")
            redacted.encode("utf-8")
            clean[name] = redacted
        return clean

    # ── delivery ─────────────────────────────────────────────────────────────
    def observers(self, event: str) -> tuple[str, ...]:
        if event not in EVENTS:
            return ()
        try:
            return tuple(self.runtime.observers(event))
        except Exception:
            logger.debug("extension observer lookup failed", exc_info=True)
            return ()

    async def _deliver(self, extension_id: str, event: str, payload: dict) -> None:
        try:
            async with asyncio.timeout(self._timeout):
                await self.runtime.observe(extension_id, event, payload)
        except TimeoutError:
            logger.info("extension %s did not observe %s: it took longer than %g seconds and was stopped",
                        extension_id, event, self._timeout)
            self._note(extension_id, "failed", "extension_timeout")
        except Exception as exc:
            # An observer's failure is its own. It is logged and counted, and it ends there.
            logger.info("extension %s did not observe %s", extension_id, event, exc_info=True)
            reason = getattr(exc, "reason", None)
            self._note(extension_id, "failed", reason if isinstance(reason, str) else "extension_failed")

    def _note(self, extension_id: str, what: str, reason: str) -> None:
        """Count it against the package that runs now, so that a new version starts from nothing."""
        active = getattr(self.runtime, "active", None)
        try:
            package = next((row.package_hash for row in active() if row.manifest.id == extension_id), None) if active else None
        except Exception:
            package = None
        with self._trouble_lock:
            row = self.trouble.get(extension_id)
            if row is None or (package is not None and row["package_hash"] != package):
                row = self.trouble[extension_id] = {"package_hash": package, "failed": 0, "dropped": 0, "reason": ""}
            row[what] += 1
            row["reason"] = reason

    def _target_loop(self):
        """The loop to deliver on, or None when there is none."""
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        with self._loop_lock:
            if self._loop is None and running is not None:
                self._loop = running
            loop = self._loop
        if loop is None or loop.is_closed():
            return None
        return loop

    def emit(self, event: str, **fields) -> dict:
        """Schedule observation without awaiting delivery; invalid payloads raise.

        Safe to call from a worker thread as well as from the loop: `record` on the
        tool-event store runs off-loop, and an event that only worked from one of the
        two call sites would be worse than none.

        The report is about *this hub's* dispatch decision. ``delivered`` means
        admitted to scheduling; task creation or observer delivery may still fail
        later. It never reports what an observer did with the event.
        """
        if event not in EVENTS or event not in FIELDS:
            # Refused, not delivered: an unknown event name is a bug in the caller,
            # and inventing a payload shape for it would hide that.
            raise ValueError("unknown_event")
        payload = self._payload(event, fields)
        targets = self.observers(event)
        report = {"event": event, "event_id": payload["event_id"],
                  "observers": list(targets), "delivered": [], "dropped": 0}
        if not targets:
            return report
        loop = self._target_loop()
        if loop is None:
            # Nothing to schedule on. Say so rather than blocking a sync caller on a
            # container start.
            report["dropped"] = len(targets)
            with self._loop_lock:
                self._unscheduled += len(targets)
            return report
        # The guardian's events leave the approval's context behind; the others keep the
        # context they were emitted in, as a task made on the spot would.
        context = contextvars.Context() if event in SMART_EVENTS else None
        for extension_id in targets:
            delivery = functools.partial(self._deliver, extension_id, event, dict(payload))
            if self._lanes.put(extension_id, extension_id, delivery, loop=loop,
                               context=context.copy() if context is not None else None):
                report["delivered"].append(extension_id)
            else:
                report["dropped"] += 1
                if not loop.is_closed():
                    self._note(extension_id, "dropped", "too_many_events_waiting")
        return report

    def cancel(self, extension_id: str) -> int:
        """Tell this extension nothing more: drop what waits for it and end the delivery under
        way (its container is stopped). Waits for nothing. Returns how many never started."""
        return self._lanes.cancel(extension_id, running=True)

    async def drain(self, timeout: float | None = None) -> int:
        """Wait until nothing is under way or waiting on this loop; how many there were."""
        return await self._lanes.drain(timeout)

    async def aclose(self, grace: float) -> None:
        """The hub stops: what is under way gets *grace* seconds, the rest is dropped."""
        await self._lanes.aclose(grace)


def prepare_smart_event_fields(event: str, fields: dict) -> dict:
    """Prepare a reusable sanitized excerpt for paired guardian observations."""
    if event not in SMART_EVENTS:
        raise ValueError("unknown_event")
    return ExtensionEventBus._smart_fields(event, fields)


class _BoundBus:
    """The one bus the emitting subsystems reach, bound when a runtime is composed.

    A module-level holder rather than a dependency threaded through three
    subsystems, following the `TOOL_EVENTS` precedent in
    `observability/tool_events.py`: the call sites are one guarded line each on hot
    paths, and a hub with no extensions must pay nothing for the seam.

    Everything here is swallowed **except** an unknown event name, which raises even
    on an unbound hub. That asymmetry is deliberate: a delivery failure is the
    observer's problem, but an event name this bus does not define is a bug in the
    caller, and a bug that only shows up once an extension happens to be installed
    is the kind that ships.
    """

    def __init__(self) -> None:
        self.bus: ExtensionEventBus | None = None

    def bind(self, runtime) -> ExtensionEventBus:
        self.bus = ExtensionEventBus(runtime=runtime)
        return self.bus

    def unbind(self) -> None:
        self.bus = None

    def cancel(self, extension_id: str) -> int:
        """End what this extension is being told (:meth:`ExtensionEventBus.cancel`)."""
        return self.bus.cancel(extension_id) if self.bus is not None else 0

    def emit(self, event: str, **fields) -> dict | None:
        if event not in EVENTS or event not in FIELDS:
            raise ValueError("unknown_event")
        _owner_hooks(event, fields)
        _outbound(event, fields)
        bus = self.bus
        if bus is None:
            return None
        try:
            return bus.emit(event, **fields)
        except ValueError:
            raise
        except Exception:
            logger.debug("extension event emission failed", exc_info=True)
            return None


#: G17: the lifecycle events an owner hook may also watch, under its own catalogue name.
OWNER_HOOK_EVENTS = {
    "command.completed": "command.completed",
    "session.started": "session.started",
    "session.ended": "session.ended",
    "tool.completed": "tool.after",
    "approval.smart.requested": "approval.requested",
    "approval.smart.decided": "approval.decided",
    **{name: name for name in (
        "message.received", "turn.completed", "session.reset", "model.requested", "model.completed", "model.failed",
        "subagent.started", "subagent.stopped", "task.claimed", "task.completed", "task.blocked", "reaction.changed",
        "approval.waiting", "job.completed", "context.compacted")},
}


def _owner_hooks(event: str, fields: dict) -> None:
    """Hand the same event to the owner's hooks (``agents.core.hooks.runner.observe``):
    fire and forget, never raises, nothing comes back. Bound or not, the extension bus
    is not involved: owner hooks are the owner's own approved programs."""
    target = OWNER_HOOK_EVENTS.get(event)
    if target is None:
        return
    try:
        from agents.core.hooks.runner import observe

        if target == "tool.after":
            observe(target, tool_name=fields.get("tool"), status=fields.get("status"))
        else:
            observe(target, **fields)
    except Exception:  # noqa: BLE001 — observation never breaks the emitter
        logger.debug("owner hook observation failed", exc_info=True)


def _outbound(event: str, fields: dict) -> None:
    """H409: the same event for the webhooks the owner registered (``outbound_webhooks``).
    With none that wants it this is one lookup; it never waits and never raises."""
    from agents.core.outbound_webhooks import publish

    publish(event, fields)


EXTENSION_EVENTS = _BoundBus()


def tell(event: str, **fields) -> None:
    """Emit from a place that must not fail for it: a wrong event or field is logged."""
    try:
        EXTENSION_EVENTS.emit(event, **fields)
    except Exception:  # noqa: BLE001 — observation never breaks what it observes
        logger.warning("the lifecycle event %s could not be sent", event, exc_info=True)


def tell_session_moved(previous: object, created: object) -> None:
    """A conversation took the place of another one (or is the first there): the old one
    ended, the new one started, and, when there was an old one, which replaced which."""
    if previous:
        tell("session.ended", session_id=str(previous))
    tell("session.started", session_id=str(created))
    if previous:
        tell("session.reset", session_id=str(created), previous_session_id=str(previous))


async def close_observers(grace: float) -> None:
    """The hub stops: end what the owner's hooks and the extensions are still being told."""
    from ..hooks import runner

    bus = EXTENSION_EVENTS.bus
    await asyncio.gather(runner.aclose(grace), *([bus.aclose(grace)] if bus is not None else []))


__all__ = ["DELIVERY_TIMEOUT_SECONDS", "EFFECT", "EXTENSION_EVENTS", "FIELDS", "MAX_PENDING", "MAX_PENDING_EACH",
           "ExtensionEventBus", "close_observers", "prepare_smart_event_fields", "tell", "tell_session_moved"]
