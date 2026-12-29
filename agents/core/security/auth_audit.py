"""Best-effort, value-free authentication events in the security audit chain."""

from __future__ import annotations

import ipaddress
import json
import logging
import queue
import threading
import time
import weakref
from contextlib import suppress
from dataclasses import dataclass
from typing import Any

from agents.core.app_state import get_orch

from .audit import AuditLogger, open_offline
from .types import SecurityEvent, SecurityEventType

logger = logging.getLogger(__name__)

_sink: AuditLogger | None = None
_sink_lock = threading.Lock()
_FALLBACK = object()
_queue: queue.Queue[tuple[SecurityEventType | str, dict[str, object], float]] = queue.Queue(maxsize=64)
_slots = threading.BoundedSemaphore(64)
_worker: threading.Thread | None = None
_worker_lock = threading.Lock()
_pending_count = 0
_pending_cv = threading.Condition()
_last_warning = 0.0
_warning_lock = threading.Lock()
_KINDS = {
    SecurityEventType.AUTH_SUCCESS, SecurityEventType.AUTH_FAILURE,
    SecurityEventType.TOKEN_ISSUED, SecurityEventType.TOKEN_ROTATED,
    SecurityEventType.TOKEN_REVOKED,
}
#: Scope key that marks the HTTP request built from a WebSocket upgrade, so the guard's rows
#: say which door it was.
AUDIT_SURFACE_KEY = "nerva.audit_surface"
#: Scope key: the ``(tier, reason)`` of each refused secret of this request, header or cookie,
#: that has its row.
_AUDITED_KEY = "nerva.auth_failure_audited"
#: The door, when it was not a sign-in or a token for the hub's own pages. From ``webhook`` on,
#: one where a program or another device presents a secret of its own: tier ``service``.
_SURFACES = frozenset({
    "mcp", "workspace", "websocket", "pairing", "chat",
    "webhook", "a2a", "room_peer", "widget", "oauth", "browser_broker", "satellite", "media_screen",
    "capability", "runtime", "key_exchange", "editor", "backup", "plugin_frame",
    # H159: the owner's sign-in with a one-time code, or with an account at an identity provider.
    "sign_in_code", "sign_in_provider"})
#: What the presented secret opens: the owner's or a guest's routes, or a ``service`` door.
_TIERS = ("admin", "user", "all", "service")
_SURFACE_KINDS = {
    SecurityEventType.AUTH_SUCCESS, SecurityEventType.AUTH_FAILURE,
    SecurityEventType.TOKEN_ISSUED, SecurityEventType.TOKEN_REVOKED,
}
_REASONS = {
    "credential", "admin_credential", "local_bypass", "missing", "invalid",
    "network_disabled", "issue", "rotate", "revoke",
    # H509 owner browser sign-in: a request admitted by the session cookie, a cookie
    # write without its CSRF token, a sign-in / sign-out, a throttled sign-in.
    "session", "csrf", "sign_in", "sign_out", "throttled",
    # H512, the rest of a browser's life: use that extended a session, a cookie with no
    # live session behind it, a request without this hub's own-page evidence, one over a
    # network that sign-in refuses, a sign-in to a hub with no owner credential, a
    # company proxy that vouched for nobody, a sign-in or upgrade nobody could read, a
    # device or a pairing link refused for something else than its secret.
    "session_refresh", "session_invalid", "origin", "https_required", "no_credential",
    "no_identity", "malformed", "refused",
}
# H512: a guard admits every request, so a polling browser would queue dozens of
# identical success rows a minute and could take every queue slot ahead of a
# failure. An admission with one of these per-request reasons is queued once per
# window for the same tier, reason, client, surface and audit chain. Sign-in,
# sign-out and credential changes are never merged, and a written failure lets
# that client's next admission through. The table holds only sanitized fields.
_DEDUP_REASONS = frozenset({
    "credential", "admin_credential", "session", "session_refresh", "local_bypass"})
_DEDUP_WINDOW = 60.0
_DEDUP_MAX = 256
_dedup: dict[tuple[object, ...], tuple[float, Any]] = {}
_dedup_lock = threading.Lock()
_dedup_clock = time.monotonic
_DUPLICATE = object()
# A refusal costs a stranger nothing to repeat, so every one but a wrong secret (``invalid``)
# is one row per window for the same tier, reason, client, surface and audit chain, with a
# count of the merged ones. A wrong secret is a row each time, unless the caller asks for the
# merge (``merge=True``): the per-address rate limiter, past which a flood would be a row each;
# the doors of the ``service`` tier, pairing codes and the key of a running answer, where one
# stale secret is repeated for days; and a stale guest token beside the right owner secret.
# The next row for the key carries the count as ``repeated``; when none comes, the worker
# writes the last merged refusal with the count before it. Any failure that finds no queue
# slot joins a count too. A full table writes further keys unmerged, and counts one that then
# finds no slot under the client ``unknown``.
_REPEATABLE_REASONS = frozenset({
    "origin", "https_required", "no_credential", "no_identity", "malformed", "throttled",
    "session_invalid", "missing", "network_disabled", "csrf", "refused",
})
_SWEEP_SECONDS = _DEDUP_WINDOW


@dataclass
class _Refusal:
    """The refusals of one key since its last written row (sanitized fields only)."""

    stamp: float          # monotonic time of the written row
    ref: Any
    merged: int = 0
    last_time: float = 0.0


_refusals: dict[tuple[object, ...], _Refusal] = {}


def _warn(message: str) -> None:
    """Limit warning volume during a sustained sink outage."""
    global _last_warning
    with _warning_lock:
        now = time.monotonic()
        if now - _last_warning < 60:
            return
        _last_warning = now
    # A broken logging handler is still an audit failure, never an auth failure.
    with suppress(Exception):
        logger.warning("authentication audit %s", message)


def _resolve_sink() -> AuditLogger:
    """Share the live orchestrator's chain; the CLI owns a lazy fallback sink."""
    active = _active_sink()
    return active if active is not None else _fallback_sink()


def _fallback_sink() -> AuditLogger:
    """Resolve only the offline sink, regardless of later orchestrator changes."""
    global _sink
    if _sink is None:
        with _sink_lock:
            if _sink is None:
                _sink = open_offline()
    return _sink


def _active_sink() -> Any:
    """Capture the live sink without opening SQLite on an async guard path."""
    orch = get_orch()
    return getattr(orch, "audit", None) if orch is not None else None


def _safe_client(client: object) -> str:
    if client == "localhost":
        return "localhost"
    try:
        value = str(client)
        if len(value) > 64:
            return "unknown"
        return str(ipaddress.ip_address(value.split("%", 1)[0]))
    except (ipaddress.AddressValueError, ValueError, TypeError):
        return "unknown"


def record_auth_event(
    kind: SecurityEventType | str, *, tier: str, outcome: str = "",
    reason: str, client: object = "", token: object = None,
    count: int | None = None, revoke_env: bool = False,
    sink: Any = None, surface: object = None, **meta: object,
) -> None:
    """Append one whitelist-only event; drop secrets and arbitrary metadata.

    ``token`` and ``meta`` are accepted solely so callers can hand over mixed
    metadata safely. Neither is inspected, formatted, or serialized.
    """
    _record_auth_event(
        kind, time.time(), tier=tier, reason=reason, client=client,
        count=count, revoke_env=revoke_env, sink=sink, surface=surface,
    )


def _record_auth_event(
    kind: SecurityEventType | str, event_time: float, /, *, tier: str,
    reason: str, client: object = "", count: int | None = None,
    revoke_env: bool = False, sink: Any = None, surface: object = None,
    repeated: int = 0,
) -> None:
    """Internal writer; ``event_time`` is captured by our submitter, never input."""
    try:
        event_type = SecurityEventType(kind)
        if event_type not in _KINDS:
            return
        safe_tier = tier if tier in _TIERS else "unknown"
        safe_reason = reason if reason in _REASONS else "unknown"
        fields: dict[str, object] = {
            "tier": safe_tier,
            "outcome": "success" if event_type in (
                SecurityEventType.AUTH_SUCCESS, SecurityEventType.TOKEN_ISSUED,
                SecurityEventType.TOKEN_ROTATED, SecurityEventType.TOKEN_REVOKED,
            ) else "failure",
            "reason": safe_reason,
        }
        if event_type in (SecurityEventType.AUTH_SUCCESS, SecurityEventType.AUTH_FAILURE):
            fields["client"] = _safe_client(client)
        else:
            fields["count"] = max(0, min(int(count or 0), 1_000_000))
            fields["revoke_env"] = bool(revoke_env)
        if event_type in _SURFACE_KINDS and type(surface) is str and surface in _SURFACES:
            fields["surface"] = surface
        if repeated > 0:
            fields["repeated"] = min(int(repeated), 1_000_000)
        event = SecurityEvent(
            event_type=event_type,
            timestamp=event_time,
            content_preview=json.dumps(fields, sort_keys=True, separators=(",", ":")),
            action_taken=f"{safe_tier}:{safe_reason}",
        )
        target = _fallback_sink() if sink is _FALLBACK else sink
        (target if target is not None else _resolve_sink()).log(event)
    except Exception as exc:
        _warn(f"write failed ({type(exc).__name__})")


def _run_worker() -> None:
    global _pending_count
    while True:
        try:
            # A key enters the table just before its row is queued, so the worker is awake
            # to see it and keeps waking until every count is written.
            item = _queue.get(timeout=_SWEEP_SECONDS if _refusals else None)
        except queue.Empty:
            _sweep_refusals()
            continue
        kind, fields, submitted_at = item
        _sweep_refusals()
        try:
            _record_auth_event(kind, submitted_at, **fields)
        except Exception as exc:
            _warn(f"worker failed ({type(exc).__name__})")
        finally:
            _slots.release()
            _queue.task_done()
            with _pending_cv:
                _pending_count -= 1
                _pending_cv.notify_all()


def _ensure_worker() -> None:
    global _worker
    if _worker is None or not _worker.is_alive():
        with _worker_lock:
            if _worker is None or not _worker.is_alive():
                worker = threading.Thread(target=_run_worker, name="auth-audit", daemon=True)
                worker.start()
                _worker = worker


def _sink_ref(sink: Any) -> Any:
    """A reference that proves sink identity later without keeping it alive."""
    if sink is _FALLBACK:
        return _FALLBACK
    try:
        return weakref.ref(sink)
    except TypeError:
        return None


def _dedup_claim(fields: dict[str, object], sink: Any) -> object:
    """Reserve an admission for one window.

    Returns ``_DUPLICATE`` when an identical admission to this sink was queued
    less than ``_DEDUP_WINDOW`` seconds ago, ``None`` when the sink cannot be
    identified later (the event is then always written), or the reservation to
    hand back if the event cannot be queued. Merged admissions do not move the
    window: it runs from the written row.
    """
    ref = _sink_ref(sink)
    if ref is None:
        return None
    key = (fields["tier"], fields["reason"], fields["client"], fields.get("surface", ""), id(sink))
    now = _dedup_clock()
    with _dedup_lock:
        held = _dedup.pop(key, None)
        if held is not None:
            stamp, held_ref = held
            same = (held_ref is _FALLBACK) if ref is _FALLBACK else (
                held_ref is not _FALLBACK and held_ref() is sink)
            if same and 0 <= now - stamp < _DEDUP_WINDOW:
                _dedup[key] = held
                return _DUPLICATE
        while len(_dedup) >= _DEDUP_MAX:
            del _dedup[next(iter(_dedup))]
        entry = (now, ref)
        _dedup[key] = entry
    return key, entry


def _same_sink(ref: Any, sink: Any) -> bool:
    return sink is _FALLBACK if ref is _FALLBACK else ref() is sink


def _refusal_claim(fields: dict[str, object], sink: Any) -> object:
    """Merge a repeatable refusal: ``_DUPLICATE`` inside the window, else the reservation
    to hand back. The row about to be written takes the merged count as ``repeated``."""
    ref = _sink_ref(sink)
    if ref is None:
        return None
    key = (fields["tier"], fields["reason"], fields["client"], fields.get("surface", ""), id(sink))
    now = _dedup_clock()
    with _dedup_lock:
        held = _refusals.get(key)
        if held is not None and not _same_sink(held.ref, sink):
            held = None   # another chain that had this address
        if held is not None and 0 <= now - held.stamp < _DEDUP_WINDOW:
            held.merged += 1
            held.last_time = time.time()
            return _DUPLICATE
        if key not in _refusals and len(_refusals) >= _DEDUP_MAX:
            return None
        if held is not None and held.merged:
            fields["repeated"] = held.merged
        entry = _Refusal(now, ref)
        _refusals[key] = entry
    return key, entry, held


def _refusal_count(fields: dict[str, object], sink: Any) -> bool:
    """Count a failure that found no queue slot and holds no reservation. True when it was
    counted: under its own key, or under the client ``unknown`` when the table is full (those
    keys are a closed set, so the table stays bounded)."""
    ref = _sink_ref(sink)
    if ref is None:
        return False
    with _dedup_lock:
        for client in (fields["client"], "unknown"):
            key = (fields["tier"], fields["reason"], client, fields.get("surface", ""), id(sink))
            held = _refusals.get(key)
            if held is not None and not _same_sink(held.ref, sink):
                held = None
            if held is not None or key in _refusals or len(_refusals) < _DEDUP_MAX or client == "unknown":
                break
        if held is None:
            held = _refusals[key] = _Refusal(_dedup_clock() - _DEDUP_WINDOW, ref)
        held.merged += 1
        held.last_time = time.time()
    return True


def _refusal_release(claim: tuple) -> None:
    """The row was not queued: count it, and any merged behind it, with the ones merged before
    it. The key's window is over, so its next refusal or the next sweep writes the count."""
    key, entry, held = claim
    with _dedup_lock:
        if _refusals.get(key) is not entry:
            return
        if held is None:
            held = _Refusal(entry.stamp - _DEDUP_WINDOW, entry.ref)
        held.merged += entry.merged + 1
        held.last_time = time.time()
        _refusals[key] = held


def _sweep_refusals() -> None:
    """On the worker: write the counts of keys whose window has passed and forget them."""
    try:
        now = _dedup_clock()
        with _dedup_lock:
            due = [(key, _refusals.pop(key)) for key, held in list(_refusals.items())
                   if not 0 <= now - held.stamp < _DEDUP_WINDOW]
        for (tier, reason, client, surface, _sink), held in due:
            sink = held.ref if held.ref is _FALLBACK else held.ref()
            if held.merged and sink is not None:
                _record_auth_event(
                    SecurityEventType.AUTH_FAILURE, held.last_time, tier=tier, reason=reason,
                    client=client, surface=surface, sink=sink, repeated=held.merged - 1)
    except Exception as exc:
        _warn(f"merge failed ({type(exc).__name__})")


def _dedup_release(claim: object, event_type: SecurityEventType, fields: dict[str, object],
                   sink: Any) -> bool:
    """The event was not queued: count a failure for a later row (True), or forget an
    admission's reservation so that the next one is written."""
    if type(claim) is tuple and len(claim) == 3:
        _refusal_release(claim)
        return True
    if type(claim) is tuple:
        key, entry = claim
        with _dedup_lock:
            if _dedup.get(key) is entry:
                del _dedup[key]
    return event_type is SecurityEventType.AUTH_FAILURE and _refusal_count(fields, sink)


def _dedup_apply(event_type: SecurityEventType, fields: dict[str, object], sink: Any,
                 merge: bool = False) -> object:
    """Apply the H512 merge rules; on any error the event is written."""
    try:
        claim: object = None
        if event_type is SecurityEventType.AUTH_FAILURE:
            if merge or fields["reason"] in _REPEATABLE_REASONS:
                claim = _refusal_claim(fields, sink)
                if claim is _DUPLICATE:
                    return claim   # its window's row already let the client's next one through
            client, sink_id = fields["client"], id(sink)
            with _dedup_lock:
                for key in [k for k in _dedup if k[2] == client and k[4] == sink_id]:
                    del _dedup[key]
            return claim
        elif event_type is SecurityEventType.AUTH_SUCCESS and fields["reason"] in _DEDUP_REASONS:
            return _dedup_claim(fields, sink)
    except Exception as exc:
        _warn(f"merge failed ({type(exc).__name__})")
    return None


def submit_auth_event(kind: SecurityEventType | str, *, merge: bool = False,
                      **fields: object) -> None:
    """Queue a guard event without waiting for SQLite; 64 may be pending.

    An identical per-request admission, and an identical refusal other than a wrong secret,
    is queued once per ``_DEDUP_WINDOW`` seconds (H512); merged refusals are counted. A
    wrong secret is queued each time, or merged and counted too with *merge*. At 64 pending
    a failure is counted for a later row and any other event is dropped with a warning.
    """
    global _pending_count
    try:
        event_type = SecurityEventType(kind)
        if event_type not in _KINDS:
            return
        tier = fields.get("tier")
        reason = fields.get("reason")
        safe_fields: dict[str, object] = {
            "tier": tier if tier in _TIERS else "unknown",
            "reason": reason if reason in _REASONS else "unknown",
            "client": _safe_client(fields.get("client", "")),
            "count": max(0, min(int(fields.get("count") or 0), 1_000_000)),
            "revoke_env": bool(fields.get("revoke_env", False)),
        }
        surface = fields.get("surface")
        if event_type in _SURFACE_KINDS and type(surface) is str and surface in _SURFACES:
            safe_fields["surface"] = surface
        # The orchestrator may be replaced between submission and writing. Keep
        # the request's original sink rather than routing its row into a new one.
        sink = fields.get("sink")
        if sink is None:
            active = _active_sink()
            sink = active if active is not None else _FALLBACK
        if sink is not _FALLBACK and not callable(getattr(sink, "log", None)):
            sink = _FALLBACK
        safe_fields["sink"] = sink
    except Exception as exc:
        _warn(f"prepare failed ({type(exc).__name__})")
        return
    claim = _dedup_apply(event_type, safe_fields, sink, merge)
    if claim is _DUPLICATE:
        return
    if not _slots.acquire(blocking=False):
        counted = _dedup_release(claim, event_type, safe_fields, sink)
        _warn("queue full; refusals are counted, not written one by one" if counted
              else "queue full; event dropped")
        return
    counted = False
    try:
        _ensure_worker()
        with _pending_cv:
            _pending_count += 1
            counted = True
        _queue.put_nowait((event_type, safe_fields, time.time()))
    except Exception as exc:
        _slots.release()
        if counted:
            with _pending_cv:
                _pending_count -= 1
                _pending_cv.notify_all()
        _dedup_release(claim, event_type, safe_fields, sink)
        _warn(f"enqueue failed ({type(exc).__name__})")


def share_failure_claim(request: Any) -> None:
    """Make the claim's holder on this scope, so that a copy of it made further in shares it."""
    request.scope.setdefault(_AUDITED_KEY, [])


def claim_failure_row(request: Any, tier: str = "", reason: str = "") -> bool:
    """True for the first caller in a request. The rate limiter, the guard and the chat door
    may each compare one wrong secret, and that is one guess: one row."""
    scope = getattr(request, "scope", None)
    if not isinstance(scope, dict):
        return True
    done = scope.setdefault(_AUDITED_KEY, [])
    done.append((tier, reason))
    return len(done) == 1


def claim_refusal_row(request: Any, tier: str, reason: str) -> bool:
    """For a guard, whose refusal is a row whatever this request was let in with before. False
    only for a wrong secret that already has its row for *tier*: a guest's request that carries
    one is let in, and refused by a handler that then asks for the owner."""
    scope = getattr(request, "scope", None)
    done = scope.get(_AUDITED_KEY, ()) if isinstance(scope, dict) else ()
    known = reason == "invalid" and (tier, reason) in done
    claim_failure_row(request, tier, reason)
    return not known


def wait_pending(timeout: float | None) -> bool:
    """Wait for already queued rows up to ``timeout`` seconds."""
    deadline = None if timeout is None else time.monotonic() + max(0.0, timeout)
    with _pending_cv:
        while _pending_count:
            remaining = None if deadline is None else deadline - time.monotonic()
            if remaining is not None and remaining <= 0:
                return False
            _pending_cv.wait(remaining)
    return True


def flush_pending() -> None:
    """Wait for submitted rows in deterministic tests only.

    Production never calls this: a stuck audit sink must not delay shutdown.
    """
    wait_pending(None)
