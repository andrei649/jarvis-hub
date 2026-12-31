"""
browser_broker.py — H086 Identity-Scoped Browser-Control Broker & One-Shot HTTPS Artifact Store.

Connects a remotely driven browser (running on another machine, container, or isolated
desktop session) to callers through an identity-scoped, transport-agnostic broker, and
provides authenticated one-shot HTTPS upload/download of bounded browser-control artifacts
(screenshots, DOM snapshots, console logs, PDF exports).

Security invariants (Nerva > Hermes/OpenClaw):
  1. **Strict identity scoping (`principal_id`)**: every remote browser controller session,
     dispatched command, and artifact ticket is bound to one `principal_id`. Cross-identity
     reads, step dispatches, or ticket mints fail closed (`403 identity_mismatch`).
  2. **Transport-agnostic adapter protocol (`BrokerTransport`)**: callers dispatch steps
     uniformly whether the remote browser uses a push callback/WebSocket adapter
     (`CallbackBrokerTransport`) or an async poll/result queue (`QueueBrokerTransport`).
  3. **Governed step normalization & SSRF guard**: every step passes through
     `browser_kernel.normalize_step`, action allowlisting (`APPROVED_MUTATIONS | APPROVED_READS`),
     and `security.ssrf` URL validation before reaching any transport.
  4. **Authenticated one-shot HTTPS artifact transfer**: upload and download tickets are
     32-byte random secrets stored only as SHA-256 digests (`hmac.compare_digest`), capped at
     `5 MiB` (`MAX_ARTIFACT_BYTES`) and `64` retained items, require HTTPS (allowing loopback
     HTTP only for local development/tests when enabled), and burn atomically on first use
     (`410 ticket_already_used` on replay).
  5. **Vault fills**: a fill that waits in the queue holds only the secret's name. The value is
     read when the browser picks the command up, so one replaced or deleted meanwhile is never
     handed over (`vault_secret_not_found`). It is handed over only once every step before it is
     answered and the page the browser last named is still on the approved site
     (`vault_fill_origin_mismatch`; `vault_fill_page_unknown` when an answer never came, or
     when the owner took the browser meanwhile, and nobody named its page since). A value that was handed over is masked in what a
     browser reports back (page content, addresses, errors), as text, HTML, JSON or a URL
     writes it; another encoding (base64) is not recognised. An uploaded artifact (a
     screenshot, a DOM dump) is kept as it was sent.
  6. **Browsers the owner attached (H246)**: a browser that ``nerva browser attach`` registers
     (``runs_plans``) takes its steps from one approved plan at a time, never from the admin
     step route, which knows neither the site list nor the kernel. The browser asks before it
     carries a step out (``start_command``), so a stop, a takeover or another site ends or
     pauses it there. What it read goes to that plan alone: no status shows it.
"""

from __future__ import annotations

import hashlib
import hmac
import html
import inspect
import itertools
import re
import secrets
import threading
import time
import uuid
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.parse import unquote, urlparse

from agents.core.browser_kernel import (
    APPROVED_MUTATIONS,
    APPROVED_READS,
    OWN_BROWSER_ONLY,
    normalize_step,
)
from agents.core.env_config import env_flag
from agents.core.security.ssrf import BLOCKED_HOSTS, is_private_ip

ALLOWED_ACTIONS = (APPROVED_MUTATIONS | APPROVED_READS) - OWN_BROWSER_ONLY
MAX_ARTIFACT_BYTES = 5 * 1024 * 1024  # 5 MiB hard ceiling
MAX_ARTIFACTS = 64
MAX_SESSIONS = 64
MAX_COMMANDS_PER_SESSION = 128
MAX_AUDIT_EVENTS = 256
DEFAULT_LEASE_TTL_S = 120.0
DEFAULT_TAKEOVER_TTL_S = 600.0
DEFAULT_TICKET_TTL_S = 300.0
_STEP_ANSWER_S = 120.0       # how long a vault fill waits for the answer to a step before it
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost", "testclient"})
PLAN_ACTIONS = frozenset({"navigate", "extract", "snapshot", "wait", "click", "type", "submit"})
#: Also the name of its profile folder, so it is lower case and has no path or space in it.
BROWSER_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")
_VAULT_KEY_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,128}$")
_MASK = "[REDACTED]"
_MAX_MASK_DEPTH = 64
_MAX_ESCAPE_LAYERS = 8          # a URL in JSON in an attribute is three
_JSON_LETTERS = {"n": "\n", "r": "\r", "t": "\t", "b": "\b", "f": "\f"}
_ESCAPED = re.compile(           # one character, as a URL, HTML or JSON writes it
    r"%[0-7][0-9a-f]|%[cd][0-9a-f]%[89ab][0-9a-f]|%e[0-9a-f](?:%[89ab][0-9a-f]){2}|%f[0-7](?:%[89ab][0-9a-f]){3}"
    r"|&(?:#[0-9]{1,8}|#x[0-9a-f]{1,8}|[a-z][a-z0-9]{1,31});"
    r"|\\ud[89ab][0-9a-f]{2}\\ud[c-f][0-9a-f]{2}|\\u[0-9a-f]{4}|\\.?",
    re.IGNORECASE | re.DOTALL,
)
_RESERVED_VAULT_PREFIXES = ("h034.", "integration.", "mcp.secret.", "mcp.oauth.", "mcp.signing.")

ALLOWED_ARTIFACT_MIMES = frozenset(
    {
        "image/png",
        "image/jpeg",
        "image/webp",
        "application/json",
        "text/plain",
        "text/html",
        "application/pdf",
    }
)


class BrowserBrokerError(Exception):
    """Structured error raised by the browser-control broker and artifact store."""

    def __init__(self, reason: str, status: int = 400, detail: str = "") -> None:
        super().__init__(detail or reason)
        self.reason = reason
        self.status = status
        self.detail = detail or reason


def _sha256_hex(raw: str | bytes) -> str:
    data = raw.encode("utf-8") if isinstance(raw, str) else raw
    return hashlib.sha256(data).hexdigest()


def _normalize_principal(principal_id: str) -> str:
    cleaned = (principal_id or "").strip()
    if not cleaned or len(cleaned) > 120:
        raise BrowserBrokerError("invalid_principal", status=400, detail="valid principal_id required")
    return cleaned


def _check_https_transport(scheme: str, client_host: str, *, allow_loopback_http: bool | None = None) -> None:
    norm_scheme = (scheme or "").strip().lower()
    if norm_scheme == "https":
        return
    loopback_ok = (
        env_flag("JARVIS_BROWSER_BROKER_ALLOW_LOOPBACK_HTTP", default=True)
        if allow_loopback_http is None
        else bool(allow_loopback_http)
    )
    host = (client_host or "").strip().lower()
    if norm_scheme == "http" and loopback_ok and host in LOOPBACK_HOSTS:
        return
    raise BrowserBrokerError(
        "https_required",
        status=403,
        detail="one-shot browser artifact transfer requires HTTPS transport",
    )


def _validate_step_ssrf(normalized: Mapping[str, Any], *, allow_private_urls: bool) -> None:
    args = normalized.get("args") or {}
    url = args.get("url")
    if not isinstance(url, str) or not url.strip():
        return
    parsed = urlparse(url.strip())
    scheme = (parsed.scheme or "").lower()
    if scheme not in {"http", "https"}:
        raise BrowserBrokerError(
            "disallowed_url_scheme",
            status=403,
            detail=f"browser step URL scheme {scheme!r} is forbidden",
        )
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise BrowserBrokerError("invalid_url", status=422, detail="URL missing hostname")
    if host in BLOCKED_HOSTS:
        raise BrowserBrokerError("ssrf_blocked", status=403, detail=f"host {host} is blocked")
    if not allow_private_urls:
        if host in {"localhost", "localhost.localdomain"} or host.endswith(".local"):
            raise BrowserBrokerError("ssrf_blocked", status=403, detail="loopback/local host blocked")
        if is_private_ip(host):
            raise BrowserBrokerError("ssrf_blocked", status=403, detail="private/non-global IP blocked")


def _normalize_https_origin(raw_url: str, *, allow_private_urls: bool) -> str:
    cleaned = (raw_url or "").strip()
    if not cleaned:
        raise BrowserBrokerError("invalid_origin", status=400, detail="origin URL is required")
    try:
        parsed = urlparse(cleaned)
    except ValueError as exc:
        raise BrowserBrokerError("invalid_origin", status=400, detail="invalid origin URL") from exc
    if parsed.username or parsed.password:
        raise BrowserBrokerError("invalid_origin", status=400, detail="origin URL must not contain credentials")
    scheme = (parsed.scheme or "").lower()
    if scheme != "https":
        raise BrowserBrokerError(
            "https_required",
            status=403,
            detail="password-blind vault fill requires an HTTPS origin",
        )
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise BrowserBrokerError("invalid_origin", status=400, detail="HTTPS origin missing hostname")
    try:
        port = parsed.port
    except ValueError as exc:
        raise BrowserBrokerError("invalid_origin", status=400, detail="invalid origin port") from exc
    if host in BLOCKED_HOSTS:
        raise BrowserBrokerError("ssrf_blocked", status=403, detail=f"host {host} is blocked")
    if not allow_private_urls:
        if host in {"localhost", "localhost.localdomain"} or host.endswith(".local"):
            raise BrowserBrokerError("ssrf_blocked", status=403, detail="loopback/local host blocked")
        if is_private_ip(host):
            raise BrowserBrokerError("ssrf_blocked", status=403, detail="private/non-global IP blocked")
    formatted_host = f"[{host}]" if ":" in host else host
    if port is None or port == 443:
        return f"https://{formatted_host}"
    return f"https://{formatted_host}:{port}"


def _unescaped(found: re.Match[str]) -> str:
    text = found[0]
    if text[0] == "%":
        return unquote(text, errors="replace")
    if text[0] == "&":
        return html.unescape(text)
    if text[1:2] == "u" and len(text) > 2:
        return bytes.fromhex(text.lower().replace("\\u", "")).decode("utf-16-be", "replace")
    return _JSON_LETTERS.get(text[1:], text[1:])


def _readings(text: str) -> Iterator[tuple[str, Sequence[int], Sequence[int]]]:
    """*text* as it stands, then with one layer of escapes after another taken off (a URL, HTML,
    JSON, in any order and mix), and where in *text* each character begins and ends."""
    begins: Sequence[int] = range(len(text))
    ends: Sequence[int] = range(1, len(text) + 1)
    for _ in range(_MAX_ESCAPE_LAYERS):
        yield text.replace("+", " "), begins, ends      # a form in a URL writes a space so
        parts, new_begins, new_ends, at = [], [], [], 0
        for found in _ESCAPED.finditer(text):
            start, end = found.span()
            plain = _unescaped(found)
            if plain == found[0]:
                continue
            parts += [text[at:start], plain]
            new_begins += [*begins[at:start], *[begins[start]] * len(plain)]
            new_ends += [*ends[at:start], *[ends[end - 1]] * len(plain)]
            at = end
        if not parts:
            return
        text = "".join([*parts, text[at:]])
        begins, ends = [*new_begins, *begins[at:]], [*new_ends, *ends[at:]]


def _needles(value: str) -> frozenset[str]:
    """What to look for in every reading of a text: *value*, and *value* read the same way,
    because it may itself contain what looks like an escape. A reading of one or two characters
    is left out: it would mask half the page."""
    plain = [reading for reading, _, _ in _readings(value)]
    return frozenset({plain[0], *(text for text in plain if len(text) >= 3)})


def _without(text: str, needles: frozenset[str]) -> str:
    hits = set()
    for reading, begins, ends in _readings(text):
        for needle in needles:
            at = reading.find(needle)
            while at >= 0:
                hits.add((begins[at], ends[at + len(needle) - 1]))
                at = reading.find(needle, at + len(needle))
    kept, done = [], 0
    for begin, end in sorted(hits):
        if begin >= done:
            kept += [text[done:begin], _MASK]
        done = max(done, end)
    return "".join([*kept, text[done:]])


def _masked(reported: Any, filled: frozenset[str], depth: int = 0) -> Any:
    """What a browser *reported*, without the vault values filled into its pages."""
    if not filled:
        return reported
    if isinstance(reported, str):
        return _without(reported, filled)
    if isinstance(reported, (int, float)) and not isinstance(reported, bool):
        return _MASK if str(reported) in filled else reported      # a value of digits
    if depth >= _MAX_MASK_DEPTH and isinstance(reported, (Mapping, list, tuple)):
        return _MASK        # too deep to read through: withheld, not passed on unread
    if isinstance(reported, Mapping):
        return {_masked(key, filled): _masked(value, filled, depth + 1) for key, value in reported.items()}
    if isinstance(reported, (list, tuple)):
        return [_masked(value, filled, depth + 1) for value in reported]
    return reported


def _origin_of(url: str) -> str:
    """Of a page in the owner's own browser only the site is remembered and shown."""
    found = re.match(r"https?://[^/?#@]+(?=[/?#]|$)", url, re.IGNORECASE)
    return found[0] if found else ""


def _page_address(url: str, filled: frozenset[str]) -> str:
    """The address to remember for a page. Its origin stays as reported, because a vault fill
    is checked against it; a value in the rest (a form sent with GET) is masked before the cut."""
    origin = re.match(r"[^/?#]*//[^/?#]*", url)
    cut = origin.end() if origin else 0
    return (url[:cut] + _masked(url[cut:], filled))[:2000]


def _https_origin_or_empty(raw_url: str, *, allow_private_urls: bool) -> str:
    """The HTTPS origin of a URL, or "" when it has none a vault fill could be bound to."""
    try:
        return _normalize_https_origin(raw_url, allow_private_urls=allow_private_urls)
    except BrowserBrokerError:
        return ""


def _wire_args(wire: Mapping[str, Any]) -> Mapping[str, Any]:
    return (wire.get("step") or {}).get("args") or {}


def _carries_vault_secret(wire: Mapping[str, Any]) -> bool:
    """True for the wire payload of a password-blind vault fill."""
    return bool(_wire_args(wire).get("password_blind"))


class BrokerTransport(Protocol):
    """Transport-agnostic interface between the broker and a remotely driven browser."""

    name: str

    async def send_command(self, session_id: str, command: dict[str, Any]) -> dict[str, Any] | None:
        """Deliver a normalized command. Return an immediate result dict if synchronous/RPC,
        or None if queued for asynchronous remote pickup.

        A human takeover cancels what the broker still holds in its own poll queue. The broker
        cannot recall a command a controller, or a transport with its own queue, already
        took: such a controller must drop the commands it holds when a takeover starts
        (a poll answers ``takeover_active``) instead of running them after the handback."""


class QueueBrokerTransport:
    """Default transport-agnostic queue adapter (supports HTTP poll, SSE, or custom bridge)."""

    name = "queue"

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pending: dict[str, list[dict[str, Any]]] = {}

    async def send_command(self, session_id: str, command: dict[str, Any]) -> dict[str, Any] | None:
        self.put(session_id, command)
        return None

    def waiting(self, session_id: str) -> bool:
        with self._lock:
            return bool(self._pending.get(session_id))

    def put(self, session_id: str, command: dict[str, Any]) -> None:
        with self._lock:
            self._pending.setdefault(session_id, []).append(dict(command))

    def drain(self, session_id: str, limit: int = 16,
              hold: Callable[[dict[str, Any]], bool] | None = None) -> list[dict[str, Any]]:
        """The next commands in order, up to the first one that *hold* keeps waiting."""
        with self._lock:
            bucket = self._pending.get(session_id, [])
            take = bucket[: max(1, min(limit, 64))]
            if hold is not None:
                take = list(itertools.takewhile(lambda command: not hold(command), take))
            self._pending[session_id] = bucket[len(take) :]
            return take

    def clear(self, session_id: str) -> None:
        with self._lock:
            self._pending.pop(session_id, None)

    def discard(
        self, session_id: str, selects: Callable[[dict[str, Any]], bool]
    ) -> list[dict[str, Any]]:
        """Remove and return the pending commands the predicate selects."""
        with self._lock:
            kept: list[dict[str, Any]] = []
            dropped: list[dict[str, Any]] = []
            for cmd in self._pending.get(session_id, []):
                (dropped if selects(cmd) else kept).append(cmd)
            if dropped:
                self._pending[session_id] = kept
            return dropped


class CallbackBrokerTransport:
    """Direct callback/RPC/WebSocket adapter for push-connected remote browsers."""

    def __init__(
        self,
        handler: Callable[[str, dict[str, Any]], Any],
        *,
        name: str = "callback",
    ) -> None:
        self.name = name
        self._handler = handler

    async def send_command(self, session_id: str, command: dict[str, Any]) -> dict[str, Any] | None:
        res = self._handler(session_id, dict(command))
        if inspect.isawaitable(res):
            res = await res
        return dict(res) if isinstance(res, Mapping) else {"result": res}


#: What a plan's gate answers for a page's address (None: the step may go on looking).
#: "" is yes; anything else is the reason the plan ends, and the site it is about.
PlanGate = Callable[["str | None", str], tuple[str, str]]


@dataclass
class _Plan:
    """The one approved plan that has an attached browser."""

    plan_id: str
    task_id: int
    steps: int
    gate: PlanGate = field(repr=False)
    started_at: float
    step: int = 0
    ended: tuple[str, str] = ("", "")       # the reason and the site, once something ended it
    notes: list[str] = field(default_factory=list)


@dataclass
class _ControllerSession:
    session_id: str
    principal_id: str
    label: str
    token_sha256: str
    capabilities: list[str]
    allow_private_urls: bool
    transport_name: str
    transport: BrokerTransport
    lease_ttl_s: float
    created_at: float
    last_heartbeat_at: float
    expires_at: float
    detached: bool = False
    current_url: str = ""           # where the last step sends it; reported_url once that step is over
    reported_url: str = ""          # the last address the browser, or the owner who had it, named
    takeover_active: bool = False
    takeover_owner: str | None = None
    takeover_started_at: float | None = None
    takeover_expires_at: float | None = None
    handback_note: str = ""
    runs_plans: bool = False
    plan: _Plan | None = None
    # Counts takeover starts and handbacks. A non-plan command issued before the latest one is
    # stale: it is not delivered any more and its result cannot say where the browser is now.
    takeover_epoch: int = 0


@dataclass
class _BrokerCommand:
    command_id: str
    session_id: str
    principal_id: str
    step: dict[str, Any]
    status: str  # "queued" | "completed" | "failed"
    created_at: float
    completed_at: float | None = None
    output: dict[str, Any] | None = None
    error: str = ""
    # A queued vault fill: reads the value when the browser picks the command up.
    read_value: Callable[[], str | None] | None = field(default=None, repr=False)
    plan_id: str = ""               # a step of an approved plan: only that plan reads its output
    started: bool = False           # the browser was told to go on with it
    handed_at: float = 0.0          # when the browser picked it up
    passed: bool = False            # it may never be answered, but the page was named after it
    takeover_epoch: int = 0
    prior_url: str = ""             # active URL before a queued navigate speculatively updated it


@dataclass
class _ArtifactEntry:
    artifact_id: str
    session_id: str
    principal_id: str
    filename: str
    mime_type: str
    max_bytes: int
    upload_token_sha256: str
    upload_expires_at: float
    created_at: float
    upload_used: bool = False
    uploaded_at: float | None = None
    data: bytes | None = None
    sha256: str = ""
    size_bytes: int = 0
    download_tickets: dict[str, tuple[str, float, bool]] = field(default_factory=dict)
    # ticket_id -> (token_sha256, expires_at, used)


class BrowserControlBroker:
    """Identity-scoped remote-browser broker + one-shot HTTPS bounded artifact store."""

    def __init__(
        self,
        *,
        allow_loopback_http: bool | None = None,
        secret_resolver: Callable[[str], str | None] | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self._default_queue = QueueBrokerTransport()
        self._sessions: dict[str, _ControllerSession] = {}
        self._commands: dict[str, _BrokerCommand] = {}
        self._artifacts: dict[str, _ArtifactEntry] = {}
        self._audit_events: list[dict[str, Any]] = []
        self._allow_loopback_http = allow_loopback_http
        self._secret_resolver = secret_resolver
        # Every value a browser was handed since the hub started, in memory only, so that a page
        # that repeats one (in this session or a later one) is not stored or shown with it.
        self._filled: frozenset[str] = frozenset()

    # ── housekeeping ─────────────────────────────────────────────────────────

    def _record_audit_locked(
        self,
        event: str,
        *,
        session_id: str,
        principal_id: str,
        now: float,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        entry: dict[str, Any] = {
            "event": event,
            "session_id": session_id,
            "principal_id": principal_id,
            "timestamp": now,
        }
        if details:
            entry["details"] = dict(details)
        self._audit_events.append(entry)
        if len(self._audit_events) > MAX_AUDIT_EVENTS:
            self._audit_events = self._audit_events[-MAX_AUDIT_EVENTS:]

    def _is_takeover_active_locked(self, sess: _ControllerSession, now: float) -> bool:
        if not sess.takeover_active:
            return False
        if sess.takeover_expires_at is not None and now > sess.takeover_expires_at:
            sess.takeover_active = False
            sess.takeover_owner = None
            sess.takeover_expires_at = None
            if sess.plan is not None:       # nobody said the browser is ready: do not go on in it
                sess.plan.ended = sess.plan.ended if sess.plan.ended[0] else ("browser_handback_expired", "")
            self._record_audit_locked(
                "takeover_expired",
                session_id=sess.session_id,
                principal_id=sess.principal_id,
                now=now,
            )
            return False
        return True

    def _is_plan_wire_locked(self, wire: Mapping[str, Any]) -> bool:
        stored = self._commands.get(str(wire.get("command_id") or ""))
        return bool(stored is not None and stored.plan_id)

    def _fail_undelivered_locked(
        self, sess: _ControllerSession, wire: Mapping[str, Any], reason: str, now: float
    ) -> None:
        """Settle a command that left the queue without reaching the controller."""
        command_id = str(wire.get("command_id") or "")
        blind = _carries_vault_secret(wire)
        stored = self._commands.get(command_id)
        if stored is not None and stored.status == "queued":
            stored.status = "failed"
            stored.completed_at = now
            stored.error = reason
            if blind:
                stored.output = {"filled": False, "redacted": True}
        if not blind:
            return
        if reason == "https_required":
            event, details = "vault_fill_withheld_insecure_transport", {"command_id": command_id}
        else:
            event, details = "vault_fill_cancelled", {"command_id": command_id, "reason": reason}
        self._record_audit_locked(
            event,
            session_id=sess.session_id,
            principal_id=sess.principal_id,
            now=now,
            details=details,
        )

    def _cancel_queued_locked(
        self,
        sess: _ControllerSession,
        now: float,
        *,
        reason: str,
        selects: Callable[[dict[str, Any]], bool],
    ) -> int:
        """Take the selected commands of a session out of its poll queue and fail them."""
        if not isinstance(sess.transport, QueueBrokerTransport):
            return 0
        dropped = sess.transport.discard(sess.session_id, selects)
        for wire in dropped:
            self._fail_undelivered_locked(sess, wire, reason, now)
        return len(dropped)

    def _pending_navigate_url_locked(self, after: _BrokerCommand, before_id: str = "") -> str:
        """URL of the last unsettled navigate issued after one command (and before another)."""
        seen, url = False, ""
        for command_id, cmd in self._commands.items():
            if command_id == before_id:
                return url
            if cmd is after:
                seen = True
            elif (
                seen
                and cmd.session_id == after.session_id
                and cmd.status == "queued"
                and not cmd.passed
                and cmd.step.get("action") == "navigate"
            ):
                url = str((cmd.step.get("args") or {}).get("url") or "")
        return "" if before_id else url

    def _effective_url_at_command_locked(
        self, sess: _ControllerSession, target: _BrokerCommand
    ) -> str:
        """Active URL expected when *target* reaches the head of the poll queue."""
        seen_target = False
        before_nav_url = ""
        for cmd in self._commands.values():
            if cmd is target:
                seen_target = True
                continue
            if cmd.session_id != sess.session_id or cmd.status != "queued" or cmd.passed:
                continue
            if cmd.step.get("action") != "navigate":
                continue
            if not seen_target:
                before_nav_url = str((cmd.step.get("args") or {}).get("url") or "")
            else:
                return before_nav_url or cmd.prior_url
        return before_nav_url or sess.current_url

    def _cancel_fills_off_origin_locked(
        self,
        sess: _ControllerSession,
        origin: str,
        now: float,
        reporter: _BrokerCommand | None = None,
    ) -> None:
        """Cancel the queued vault fills approved for another origin ("" = all of them)."""

        def off_origin(wire: Mapping[str, Any]) -> bool:
            if not _carries_vault_secret(wire):
                return False
            expected = _wire_args(wire).get("expected_origin")
            if origin and expected == origin:
                return False
            if reporter is None:
                return True
            upcoming = self._pending_navigate_url_locked(
                reporter, before_id=str(wire.get("command_id") or "")
            )
            return expected != _https_origin_or_empty(
                upcoming, allow_private_urls=sess.allow_private_urls
            )

        self._cancel_queued_locked(sess, now, reason="origin_changed", selects=off_origin)

    def _set_active_url_locked(
        self,
        sess: _ControllerSession,
        url: str,
        now: float,
        reporter: _BrokerCommand | None = None,
    ) -> None:
        """Record where the browser is now, as reported or handed back ("" = unknown)."""
        stored_url = (
            _page_address(_origin_of(url) if sess.runs_plans else url, self._filled)
            if url
            else ""
        )
        sess.reported_url = stored_url
        sess.current_url = stored_url
        origin = _https_origin_or_empty(stored_url, allow_private_urls=sess.allow_private_urls)
        self._cancel_fills_off_origin_locked(sess, origin, now, reporter)

    def _record_result_page_locked(
        self, sess: _ControllerSession, cmd: _BrokerCommand, output: Mapping[str, Any], now: float
    ) -> None:
        """Update the active URL from the result of a command that has just been settled."""
        succeeded = cmd.status == "completed" and not cmd.error
        reported = output.get("url")
        url = reported.strip()[:2000] if isinstance(reported, str) else ""
        action = cmd.step.get("action")
        if not cmd.plan_id and cmd.takeover_epoch != sess.takeover_epoch:
            if (url and url != sess.current_url) or (not url and action in {"navigate", "back"}):
                self._set_active_url_locked(sess, "", now)
            return
        rows = list(self._commands.values())
        at = next((i for i, other in enumerate(rows) if other is cmd), len(rows))
        opened = (
            str((cmd.step.get("args") or {}).get("url") or "").strip()[:2000]
            if succeeded and action == "navigate"
            else ""
        )
        if url or opened:
            self._pass_locked(sess, rows[:at])
        if url:
            self._set_active_url_locked(sess, url, now, reporter=cmd)
        elif opened:
            self._set_active_url_locked(sess, opened, now, reporter=cmd)
        elif action == "navigate" and not succeeded:
            fallback_origin = _https_origin_or_empty(
                sess.reported_url, allow_private_urls=sess.allow_private_urls
            )
            self._cancel_fills_off_origin_locked(sess, fallback_origin, now, reporter=cmd)
            if not self._pending_navigate_url_locked(cmd):
                sess.current_url = sess.reported_url
        elif action == "back" and cmd.status == "completed":
            sess.reported_url = ""
            self._cancel_fills_off_origin_locked(sess, "", now, reporter=cmd)
            if not self._pending_navigate_url_locked(cmd):
                sess.current_url = ""
        elif not any(
            other.session_id == sess.session_id
            and other.status == "queued"
            and not other.passed
            and other.step.get("action") == "navigate"
            and (not other.handed_at or now - other.handed_at < _STEP_ANSWER_S)
            for other in rows
        ):
            sess.current_url = sess.reported_url

    def _check_vault_fill_locked(
        self, sess: _ControllerSession, expected_origin: str, now: float
    ) -> str:
        """Refuse a vault fill unless the agent holds the browser and it is on expected_origin."""
        if self._is_takeover_active_locked(sess, now):
            self._record_audit_locked(
                "blocked_during_takeover",
                session_id=sess.session_id,
                principal_id=sess.principal_id,
                now=now,
                details={"action": "vault_fill"},
            )
            raise BrowserBrokerError(
                "human_takeover_active",
                status=409,
                detail="human_takeover_active",
            )
        if sess.plan is not None:
            raise BrowserBrokerError("browser_busy", status=409, detail="an approved plan has this browser")
        if "type" not in sess.capabilities:
            raise BrowserBrokerError(
                "capability_not_granted",
                status=403,
                detail="controller session does not advertise capability 'type'",
            )
        norm_expected = _normalize_https_origin(
            expected_origin,
            allow_private_urls=sess.allow_private_urls,
        )
        if not sess.current_url:
            raise BrowserBrokerError(
                "browser_origin_unknown",
                status=409,
                detail="browser session has no active URL to verify against expected_origin",
            )
        norm_current = _normalize_https_origin(
            sess.current_url,
            allow_private_urls=sess.allow_private_urls,
        )
        if not hmac.compare_digest(norm_current, norm_expected):
            self._record_audit_locked(
                "vault_fill_origin_mismatch",
                session_id=sess.session_id,
                principal_id=sess.principal_id,
                now=now,
                details={"expected_origin": norm_expected, "active_origin": norm_current},
            )
            raise BrowserBrokerError(
                "origin_mismatch",
                status=403,
                detail="active browser origin does not match expected HTTPS origin",
            )
        return norm_expected

    def _evict_locked(self, now: float) -> None:
        expired_artifacts = [
            aid
            for aid, art in self._artifacts.items()
            if (not art.upload_used and now > art.upload_expires_at)
            or (art.uploaded_at is not None and now - art.uploaded_at > DEFAULT_TICKET_TTL_S * 4)
        ]
        for aid in expired_artifacts:
            self._artifacts.pop(aid, None)
        while len(self._artifacts) >= MAX_ARTIFACTS:
            oldest_id = min(self._artifacts, key=lambda k: self._artifacts[k].created_at)
            self._artifacts.pop(oldest_id, None)

    def _require_session_for_principal_locked(
        self, session_id: str, principal_id: str, *, require_live: bool = True
    ) -> _ControllerSession:
        principal = _normalize_principal(principal_id)
        sess = self._sessions.get(session_id)
        if sess is None:
            raise BrowserBrokerError("session_not_found", status=404, detail="controller session not found")
        if sess.principal_id != principal:
            raise BrowserBrokerError(
                "identity_mismatch",
                status=403,
                detail="caller identity is not permitted to access this browser session",
            )
        if require_live:
            if sess.detached:
                raise BrowserBrokerError("controller_detached", status=410, detail="controller detached")
            if time.time() > sess.expires_at:
                raise BrowserBrokerError(
                    "controller_lease_expired",
                    status=410,
                    detail="remote browser controller lease expired",
                )
        return sess

    def _require_controller_auth_locked(self, session_id: str, controller_token: str) -> _ControllerSession:
        sess = self._sessions.get(session_id)
        if sess is None:
            raise BrowserBrokerError("session_not_found", status=404, detail="controller session not found")
        presented_hash = _sha256_hex(controller_token or "")
        if not controller_token or not hmac.compare_digest(sess.token_sha256, presented_hash):
            raise BrowserBrokerError("invalid_controller_token", status=401, detail="invalid controller token")
        if sess.detached:
            raise BrowserBrokerError("controller_detached", status=410, detail="controller detached")
        return sess

    def _public_session(self, sess: _ControllerSession, now: float | None = None) -> dict[str, Any]:
        ts = now if now is not None else time.time()
        takeover_live = self._is_takeover_active_locked(sess, ts)
        plan = sess.plan
        return {
            "session_id": sess.session_id,
            "principal_id": sess.principal_id,
            "label": sess.label,
            "capabilities": list(sess.capabilities),
            "allow_private_urls": sess.allow_private_urls,
            "transport": sess.transport_name,
            "created_at": sess.created_at,
            "last_heartbeat_at": sess.last_heartbeat_at,
            "expires_at": sess.expires_at,
            "detached": sess.detached,
            "live": (not sess.detached) and (ts <= sess.expires_at),
            "current_url": _masked(sess.current_url, self._filled),
            "takeover_active": takeover_live,
            "takeover_owner": sess.takeover_owner if takeover_live else None,
            "takeover_started_at": sess.takeover_started_at if takeover_live else None,
            "takeover_expires_at": sess.takeover_expires_at if takeover_live else None,
            "handback_note": sess.handback_note,
            "runs_plans": sess.runs_plans,
            "plan": None if plan is None else {
                "task_id": plan.task_id,
                "step": plan.step,
                "steps": plan.steps,
                "started_at": plan.started_at,
                "state": "waiting_for_owner" if takeover_live else "running",
            },
        }

    # ── controller registration & lifecycle ──────────────────────────────────

    def register_controller(
        self,
        *,
        principal_id: str,
        label: str = "",
        capabilities: list[str] | None = None,
        allow_private_urls: bool = False,
        lease_ttl_s: float = DEFAULT_LEASE_TTL_S,
        transport: BrokerTransport | None = None,
        initial_url: str = "",
        runs_plans: bool = False,
    ) -> dict[str, Any]:
        principal = _normalize_principal(principal_id)
        if runs_plans:
            if not BROWSER_NAME.fullmatch(label or ""):
                raise BrowserBrokerError(
                    "invalid_browser_name", status=422,
                    detail="a browser's name is 1 to 32 lower-case letters, digits, - and _, "
                           "and begins with a letter or digit")
            capabilities, allow_private_urls, transport, initial_url = sorted(PLAN_ACTIONS), False, None, ""
        ttl = max(10.0, min(float(lease_ttl_s), 3600.0))
        caps = sorted(
            {str(c).strip().lower() for c in (capabilities or list(ALLOWED_ACTIONS)) if str(c).strip()}
            & ALLOWED_ACTIONS
        )
        if not caps:
            caps = sorted(ALLOWED_ACTIONS)
        clean_initial_url = (initial_url or "").strip()[:2000]
        if clean_initial_url:
            _validate_step_ssrf(
                {"args": {"url": clean_initial_url}},
                allow_private_urls=bool(allow_private_urls),
            )
        chosen_transport = transport if transport is not None else self._default_queue
        raw_token = secrets.token_urlsafe(32)
        session_id = f"bctl_{uuid.uuid4().hex[:16]}"
        now = time.time()

        sess = _ControllerSession(
            session_id=session_id,
            principal_id=principal,
            label=(label or "remote-browser").strip()[:80],
            token_sha256=_sha256_hex(raw_token),
            capabilities=caps,
            allow_private_urls=bool(allow_private_urls),
            transport_name=getattr(chosen_transport, "name", "custom"),
            transport=chosen_transport,
            lease_ttl_s=ttl,
            created_at=now,
            last_heartbeat_at=now,
            expires_at=now + ttl,
            current_url=clean_initial_url,
            reported_url=clean_initial_url,
            runs_plans=runs_plans,
        )
        with self._lock:
            if runs_plans:
                self._take_name_locked(principal, sess.label, now)
            if len(self._sessions) >= MAX_SESSIONS:
                # Evict detached or oldest expired session first.
                stale = [
                    sid
                    for sid, s in self._sessions.items()
                    if s.detached or now > s.expires_at
                ]
                if stale:
                    self._sessions.pop(stale[0], None)
                else:
                    raise BrowserBrokerError("broker_capacity_reached", status=429, detail="too many sessions")
            self._sessions[session_id] = sess
            return {
                "ok": True,
                "session": self._public_session(sess, now),
                "controller_token": raw_token,
            }

    def _take_name_locked(self, principal: str, name: str, now: float) -> None:
        for other in self._sessions.values():
            if not other.runs_plans or other.detached or (other.principal_id, other.label) != (principal, name):
                continue
            if now <= other.expires_at:
                raise BrowserBrokerError(
                    "browser_name_in_use", status=409,
                    detail=f"a browser named {name} is attached already. Detach it, or choose another name. "
                           f"One whose program was killed goes by itself within {int(other.lease_ttl_s)} seconds.")
            self._detach_locked(other)

    def _detach_locked(self, sess: _ControllerSession) -> None:
        sess.detached = True
        self._default_queue.clear(sess.session_id)

    def status(self, *, principal_id: str, attached: bool = True) -> dict[str, Any]:
        """*attached* False leaves out the owner's attached browsers and their steps."""
        principal = _normalize_principal(principal_id)
        now = time.time()
        with self._lock:
            self._evict_locked(now)
            sessions = [
                self._public_session(s, now)
                for s in self._sessions.values()
                if s.principal_id == principal and (attached or not s.runs_plans)
            ]
            hidden = {s.session_id for s in self._sessions.values() if s.runs_plans and not attached}
            artifacts = [
                {
                    "artifact_id": a.artifact_id,
                    "session_id": a.session_id,
                    "filename": a.filename,
                    "mime_type": a.mime_type,
                    "uploaded": a.upload_used and a.data is not None,
                    "size_bytes": a.size_bytes,
                    "sha256": a.sha256,
                    "created_at": a.created_at,
                }
                for a in self._artifacts.values()
                if a.principal_id == principal and a.session_id not in hidden
            ]
            commands = [
                {
                    "command_id": c.command_id,
                    "session_id": c.session_id,
                    "action": c.step.get("action", ""),
                    "status": c.status,
                    "created_at": c.created_at,
                    "completed_at": c.completed_at,
                }
                for c in list(self._commands.values())[-30:]
                if c.principal_id == principal and c.session_id not in hidden
            ]
            audit_events = [
                dict(ev)
                for ev in self._audit_events[-50:]
                if ev.get("principal_id") == principal and ev.get("session_id") not in hidden
            ]
        return {
            "ok": True,
            "principal_id": principal,
            "sessions": sessions,
            "artifacts": artifacts,
            "recent_commands": commands,
            "audit_events": audit_events,
            "limits": {
                "max_artifact_bytes": MAX_ARTIFACT_BYTES,
                "max_artifacts": MAX_ARTIFACTS,
                "default_ticket_ttl_s": DEFAULT_TICKET_TTL_S,
            },
        }

    def start_takeover(
        self,
        session_id: str,
        *,
        principal_id: str,
        ttl_s: float = DEFAULT_TAKEOVER_TTL_S,
        reason: str = "",
    ) -> dict[str, Any]:
        bounded_ttl = max(10.0, min(float(ttl_s), 3600.0))
        clean_reason = (reason or "").strip()[:300]
        now = time.time()
        with self._lock:
            sess = self._require_session_for_principal_locked(session_id, principal_id, require_live=True)
            sess.takeover_active = True
            sess.takeover_owner = sess.principal_id
            sess.takeover_started_at = now
            sess.takeover_expires_at = now + bounded_ttl
            sess.takeover_epoch += 1
            cancelled = self._cancel_queued_locked(
                sess,
                now,
                reason="takeover_started",
                selects=lambda wire: not self._is_plan_wire_locked(wire),
            )
            sess.current_url = ""
            sess.reported_url = ""
            self._record_audit_locked(
                "takeover_started",
                session_id=session_id,
                principal_id=sess.principal_id,
                now=now,
                details={
                    "ttl_s": bounded_ttl,
                    "reason": clean_reason,
                    "cancelled_commands": cancelled,
                },
            )
            return {"ok": True, "session": self._public_session(sess, now)}

    def handback_takeover(
        self,
        session_id: str,
        *,
        principal_id: str,
        note: str = "",
        current_url: str = "",
    ) -> dict[str, Any]:
        clean_note = (note or "").strip()[:500]
        clean_url = (current_url or "").strip()[:2000]
        now = time.time()
        with self._lock:
            sess = self._require_session_for_principal_locked(session_id, principal_id, require_live=True)
            if clean_url:
                _validate_step_ssrf(
                    {"args": {"url": clean_url}},
                    allow_private_urls=sess.allow_private_urls,
                )
            cancelled = 0
            if sess.takeover_started_at is not None:
                sess.takeover_started_at = None
                sess.takeover_epoch += 1
                cancelled = self._cancel_queued_locked(
                    sess,
                    now,
                    reason="takeover_handed_back",
                    selects=lambda wire: not self._is_plan_wire_locked(wire),
                )
                sess.current_url = ""
                sess.reported_url = ""
            if clean_url:
                self._pass_locked(sess, self._commands.values())
                self._set_active_url_locked(sess, clean_url, now)
            sess.takeover_active = False
            sess.takeover_owner = None
            sess.takeover_expires_at = None
            sess.handback_note = clean_note
            if sess.plan is not None and clean_note:
                sess.plan.notes = [*sess.plan.notes, clean_note][-3:]
            self._record_audit_locked(
                "handback_completed",
                session_id=session_id,
                principal_id=sess.principal_id,
                now=now,
                details={"note": clean_note, "cancelled_commands": cancelled},
            )
            return {"ok": True, "session": self._public_session(sess, now)}

    def heartbeat(self, session_id: str, *, controller_token: str) -> dict[str, Any]:
        now = time.time()
        with self._lock:
            sess = self._require_controller_auth_locked(session_id, controller_token)
            self._renew_locked(sess, now)
            return {"ok": True, "session": self._public_session(sess, now)}

    def detach_by_controller(self, session_id: str, *, controller_token: str) -> dict[str, Any]:
        now = time.time()
        with self._lock:
            sess = self._require_controller_auth_locked(session_id, controller_token)
            self._detach_locked(sess)
            return {"ok": True, "session": self._public_session(sess, now)}

    def detach_session(self, session_id: str, *, principal_id: str) -> dict[str, Any]:
        now = time.time()
        with self._lock:
            sess = self._require_session_for_principal_locked(
                session_id, principal_id, require_live=False
            )
            self._detach_locked(sess)
            return {"ok": True, "session": self._public_session(sess, now)}

    # ── governed step dispatch & remote pickup ───────────────────────────────

    async def dispatch_step(
        self,
        session_id: str,
        *,
        principal_id: str,
        step: Mapping[str, Any],
    ) -> dict[str, Any]:
        normalized = normalize_step(step)
        action = normalized.get("action", "")
        if action not in ALLOWED_ACTIONS:
            raise BrowserBrokerError(
                "unsupported_action",
                status=422,
                detail=f"browser step action {action!r} is not permitted",
            )
        with self._lock:
            sess = self._require_session_for_principal_locked(session_id, principal_id, require_live=True)
            now = time.time()
            if sess.runs_plans:
                raise BrowserBrokerError(
                    "approved_plans_only", status=409,
                    detail="this browser is attached for approved plans. Ask Nerva to use it, or take it over "
                           "and use it yourself.")
            if self._is_takeover_active_locked(sess, now):
                self._record_audit_locked(
                    "blocked_during_takeover",
                    session_id=session_id,
                    principal_id=sess.principal_id,
                    now=now,
                    details={"action": action},
                )
                raise BrowserBrokerError(
                    "human_takeover_active",
                    status=409,
                    detail="human_takeover_active",
                )
            if action not in sess.capabilities:
                raise BrowserBrokerError(
                    "capability_not_granted",
                    status=403,
                    detail=f"controller session does not advertise capability {action!r}",
                )
            _validate_step_ssrf(normalized, allow_private_urls=sess.allow_private_urls)
            prior_url = sess.current_url
            nav_url = str((normalized.get("args") or {}).get("url") or "").strip()
            if action == "navigate" and nav_url:
                sess.current_url = nav_url[:2000]
            cmd_id = f"bcmd_{uuid.uuid4().hex[:16]}"
            if len(self._commands) >= MAX_SESSIONS * MAX_COMMANDS_PER_SESSION:
                oldest_cmd = min(self._commands, key=lambda k: self._commands[k].created_at)
                self._commands.pop(oldest_cmd, None)
            cmd = _BrokerCommand(
                command_id=cmd_id,
                session_id=session_id,
                principal_id=sess.principal_id,
                step=normalized,
                status="queued",
                created_at=now,
                takeover_epoch=sess.takeover_epoch,
                prior_url=prior_url if action == "navigate" else "",
            )
            self._commands[cmd_id] = cmd
            transport = sess.transport

        wire_payload = {
            "command_id": cmd_id,
            "session_id": session_id,
            "step": normalized,
            "created_at": now,
        }
        immediate = await transport.send_command(session_id, wire_payload)
        if immediate is not None:
            with self._lock:
                stored = self._commands.get(cmd_id)
                if stored is not None:
                    stored.status = "failed" if immediate.get("ok") is False else "completed"
                    stored.output = _masked(dict(immediate), self._filled)
                    stored.completed_at = time.time()
                    if immediate.get("error"):
                        stored.error = _masked(str(immediate["error"]), self._filled)[:500]
                    live_sess = self._sessions.get(session_id)
                    if live_sess is not None:
                        self._record_result_page_locked(
                            live_sess, stored, immediate, stored.completed_at
                        )
        return self.get_command_status(cmd_id, principal_id=principal_id)

    async def vault_fill_credential(
        self,
        session_id: str,
        *,
        principal_id: str,
        vault_key: str,
        expected_origin: str,
        selector: str,
        secret_resolver: Callable[[str], str | None] | None = None,
    ) -> dict[str, Any]:
        clean_key = (vault_key or "").strip()
        if not _VAULT_KEY_RE.fullmatch(clean_key) or clean_key.startswith(_RESERVED_VAULT_PREFIXES):
            raise BrowserBrokerError(
                "invalid_vault_key",
                status=400,
                detail="vault_key must be a valid non-reserved secret identifier",
            )
        clean_selector = (selector or "").strip()
        if not clean_selector or len(clean_selector) > 240 or any(ord(c) < 32 for c in clean_selector):
            raise BrowserBrokerError(
                "invalid_selector",
                status=400,
                detail="selector must be a bounded single-line CSS selector",
            )

        with self._lock:
            sess = self._require_session_for_principal_locked(session_id, principal_id, require_live=True)
            norm_expected = self._check_vault_fill_locked(sess, expected_origin, time.time())
            transport = sess.transport

        resolver = secret_resolver or self._secret_resolver
        resolved_value = resolver(clean_key) if resolver is not None else None
        if not isinstance(resolved_value, str) or not resolved_value:
            raise BrowserBrokerError(
                "vault_secret_not_found",
                status=404,
                detail=f"vault key {clean_key!r} was not found in SecretStore",
            )

        # The default queue holds no value: a secret that is replaced or deleted while the
        # command waits must not reach the browser, so it is read at pickup (_hand_over).
        queued = transport is self._default_queue

        def _scrub(raw: Any) -> str:
            return _masked(str(raw or ""), _needles(resolved_value))[:500]

        cmd_id = f"bcmd_{uuid.uuid4().hex[:16]}"
        redacted_step = {
            "action": "vault_fill",
            "args": {
                "selector": clean_selector,
                "origin": norm_expected,
                "vault_key": clean_key,
                "redacted": True,
            },
            "risk_tier": 3,
        }
        with self._lock:
            now = time.time()
            # The secret was resolved outside the lock. Check again right before the command
            # leaves: a takeover or another page since the first check stops the fill here.
            sess = self._require_session_for_principal_locked(
                session_id, principal_id, require_live=True
            )
            self._check_vault_fill_locked(sess, expected_origin, now)
            if len(self._commands) >= MAX_SESSIONS * MAX_COMMANDS_PER_SESSION:
                oldest_cmd = min(self._commands, key=lambda k: self._commands[k].created_at)
                self._commands.pop(oldest_cmd, None)
            self._commands[cmd_id] = _BrokerCommand(
                command_id=cmd_id,
                session_id=session_id,
                principal_id=_normalize_principal(principal_id),
                step=redacted_step,
                status="queued",
                created_at=now,
                read_value=(lambda: resolver(clean_key)) if queued else None,
                takeover_epoch=sess.takeover_epoch,
            )
            if not queued:
                self._note_filled_locked(resolved_value)

        wire_payload = {
            "command_id": cmd_id,
            "session_id": session_id,
            "step": {
                "action": "type",
                "args": {
                    "selector": clean_selector,
                    "text": "" if queued else resolved_value,
                    "password_blind": True,  # nosec B105
                    "expected_origin": norm_expected,
                },
                "risk_tier": 3,
            },
            "created_at": now,
        }
        try:
            immediate = await transport.send_command(session_id, wire_payload)
        except Exception as exc:
            safe_detail = _scrub(exc) or "transport fill failed"
            with self._lock:
                stored = self._commands.get(cmd_id)
                if stored is not None:
                    stored.status = "failed"
                    stored.completed_at = time.time()
                    stored.error = safe_detail
            raise BrowserBrokerError("vault_fill_failed", status=502, detail=safe_detail) from None

        final_status = "queued"
        with self._lock:
            now_done = time.time()
            stored = self._commands.get(cmd_id)
            if immediate is not None and stored is not None:
                stored.status = "failed" if immediate.get("ok") is False else "completed"
                stored.completed_at = now_done
                stored.output = {"filled": stored.status == "completed", "origin": norm_expected, "redacted": True}
                if immediate.get("error"):
                    stored.error = _scrub(immediate.get("error"))
            if stored is not None:
                final_status = stored.status
            self._record_audit_locked(
                "vault_fill_dispatched",
                session_id=session_id,
                principal_id=_normalize_principal(principal_id),
                now=now_done,
                details={
                    "vault_key": clean_key,
                    "origin": norm_expected,
                    "selector": clean_selector,
                    "filled": final_status == "completed",
                    "status": final_status,
                },
            )

        return {
            "ok": True,
            "command_id": cmd_id,
            "session_id": session_id,
            "vault_key": clean_key,
            "origin": norm_expected,
            "selector": clean_selector,
            "status": final_status,
            "filled": final_status == "completed",
            "redacted": True,
        }

    def poll_commands(
        self,
        session_id: str,
        *,
        controller_token: str,
        limit: int = 16,
        scheme: str = "https",
        client_host: str = "",
    ) -> dict[str, Any]:
        now = time.time()
        try:
            _check_https_transport(
                scheme, client_host, allow_loopback_http=self._allow_loopback_http
            )
            secure_transport = True
        except BrowserBrokerError:
            secure_transport = False
        commands: list[dict[str, Any]] = []
        with self._lock:
            sess = self._require_controller_auth_locked(session_id, controller_token)
            self._renew_locked(sess, now)
            if self._is_takeover_active_locked(sess, now):
                return {"ok": True, "session_id": session_id, "commands": [], "takeover_active": True}
            # Drained under the broker lock: a takeover cannot begin between the check above
            # and the hand-out below.
            drained = self._default_queue.drain(
                session_id,
                limit=limit,
                hold=lambda item: self._fill_waits_locked(sess, item, now),
            )
            for item in drained:
                stored = self._commands.get(str(item.get("command_id") or ""))
                blind = _carries_vault_secret(item)
                if stored is not None and not stored.plan_id and stored.takeover_epoch != sess.takeover_epoch:
                    self._fail_undelivered_locked(sess, item, "takeover_started", now)
                elif blind and not secure_transport:
                    self._fail_undelivered_locked(sess, item, "https_required", now)
                elif blind and stored is None:
                    self._fail_undelivered_locked(sess, item, "command_expired", now)
                else:
                    handed = self._hand_over_locked(sess, item, stored, now)
                    if handed is not None:
                        if stored is not None:
                            stored.handed_at = now
                        commands.append(handed)
        return {"ok": True, "session_id": session_id, "commands": commands}

    # ── one approved plan in a browser the owner attached (H246) ─────────────

    def attached(self, *, principal_id: str = "owner") -> dict[str, str]:
        """The browsers that can run a plan now: name -> this attachment's id."""
        now = time.time()
        with self._lock:
            return {s.label: s.session_id for s in self._sessions.values()
                    if s.runs_plans and s.principal_id == principal_id and not s.detached and now <= s.expires_at}

    def begin_plan(self, session_id: str, *, principal_id: str, task_id: int, steps: int, gate: PlanGate) -> str:
        now = time.time()
        with self._lock:
            sess = self._require_session_for_principal_locked(session_id, principal_id, require_live=True)
            if not sess.runs_plans:
                raise BrowserBrokerError("session_not_found", status=404, detail="controller session not found")
            if sess.plan is not None or any(
                    c.session_id == session_id and c.status == "queued" for c in self._commands.values()):
                raise BrowserBrokerError("browser_busy", status=409, detail="another step or plan has this browser")
            sess.plan = _Plan(plan_id=uuid.uuid4().hex, task_id=int(task_id), steps=int(steps), gate=gate,
                              started_at=now)
            self._record_audit_locked("plan_started", session_id=session_id, principal_id=sess.principal_id,
                                      now=now, details={"task_id": int(task_id), "steps": int(steps)})
            return sess.plan.plan_id

    def _plan_locked(self, session_id: str, plan_id: str) -> tuple[_ControllerSession, _Plan]:
        """The plan and its live browser, or :class:`BrowserBrokerError` with why there is none."""
        sess = self._sessions.get(session_id)
        if sess is None:
            raise BrowserBrokerError("session_not_found", status=404, detail="controller session not found")
        self._require_session_for_principal_locked(session_id, sess.principal_id, require_live=True)
        if sess.plan is None or sess.plan.plan_id != plan_id:
            raise BrowserBrokerError("plan_ended", status=409, detail="the plan has ended")
        return sess, sess.plan

    def plan_waits(self, session_id: str, plan_id: str) -> bool:
        """Whether the owner has the browser now. Raises when the plan cannot go on."""
        with self._lock:
            sess, plan = self._plan_locked(session_id, plan_id)
            held = self._is_takeover_active_locked(sess, time.time())
            if plan.ended[0]:
                raise BrowserBrokerError(plan.ended[0], status=409, detail=plan.ended[1])
            return held

    def send_step(self, session_id: str, plan_id: str, index: int, step: Mapping[str, Any]) -> str:
        """Queue one step for the browser; "" while the owner has it."""
        if self.plan_waits(session_id, plan_id):
            return ""
        now, command_id = time.time(), f"bcmd_{uuid.uuid4().hex[:16]}"
        args = {key: value for key, value in step.items() if key != "action"}
        with self._lock:
            sess, plan = self._plan_locked(session_id, plan_id)
            if self._is_takeover_active_locked(sess, now):
                return ""
            plan.step = int(index) + 1
            if len(self._commands) >= MAX_SESSIONS * MAX_COMMANDS_PER_SESSION:
                self._commands.pop(min(self._commands, key=lambda k: self._commands[k].created_at), None)
            # What was typed and where stays out of the record that the status routes show.
            self._commands[command_id] = _BrokerCommand(
                command_id=command_id, session_id=session_id, principal_id=sess.principal_id,
                step={"action": step["action"], "args": {}}, status="queued", created_at=now, plan_id=plan_id)
            self._default_queue.put(session_id, {
                "command_id": command_id, "session_id": session_id, "created_at": now,
                "step": {"action": step["action"], "args": args}})
        return command_id

    def take_result(self, plan_id: str, command_id: str) -> tuple[bool, dict[str, Any], str] | None:
        """What the browser answered to a plan's step, handed over once; None while it is out."""
        with self._lock:
            cmd = self._commands.get(command_id)
            if cmd is None or cmd.plan_id != plan_id:
                raise BrowserBrokerError("plan_ended", status=409, detail="the plan has ended")
            if cmd.status == "queued":
                return None
            output, cmd.output = cmd.output or {}, None
            return cmd.status == "completed", output, cmd.error

    def stop_plan(self, session_id: str, *, principal_id: str) -> dict[str, Any]:
        """The owner ends the plan in this browser; the browser stays attached."""
        with self._lock:
            sess = self._require_session_for_principal_locked(session_id, principal_id, require_live=False)
            if sess.plan is None:
                raise BrowserBrokerError("no_plan_running", status=409, detail="no plan has this browser")
            if not sess.plan.ended[0]:
                sess.plan.ended = ("browser_plan_stopped", "")
            return {"ok": True, "session": self._public_session(sess)}

    def end_plan(self, session_id: str, plan_id: str, *, reason: str = "") -> list[str]:
        """Free the browser. A step that is still out is withdrawn: its result no longer counts.
        Returns the notes of the hand-backs during the plan."""
        now = time.time()
        with self._lock:
            sess = self._sessions.get(session_id)
            if sess is None or sess.plan is None or sess.plan.plan_id != plan_id:
                return []
            plan, sess.plan = sess.plan, None
            self._default_queue.clear(session_id)
            for cmd in self._commands.values():
                if cmd.plan_id == plan_id:
                    cmd.output = None
                    if cmd.status == "queued":
                        cmd.status, cmd.completed_at, cmd.error = "failed", now, "withdrawn"
            self._record_audit_locked("plan_ended", session_id=session_id, principal_id=sess.principal_id,
                                      now=now, details={"task_id": plan.task_id, "reason": reason or "done"})
            return list(plan.notes)

    def start_command(self, session_id: str, command_id: str, *, controller_token: str, url: str = "",
                      ready: bool = True) -> dict[str, Any]:
        """The browser asks, right before it carries a step out (*ready*, with the address of its
        page) and while it still looks for the element, whether to go on. Resolves names: call
        it off the event loop."""
        with self._lock:
            sess, cmd, held = self._asked_locked(session_id, command_id, controller_token)
            plan = sess.plan if cmd.plan_id else None
            action = str(cmd.step.get("action") or "")
        if held:
            return {"ok": True, "go": False, "wait": True}
        if plan is not None:
            refusal = plan.gate(url if ready else None, action)
            with self._lock:
                sess, cmd, held = self._asked_locked(session_id, command_id, controller_token)
                if refusal[0]:
                    plan.ended = plan.ended if plan.ended[0] else refusal
                    raise BrowserBrokerError("plan_ended", status=409, detail="the plan has ended")
                if held:
                    return {"ok": True, "go": False, "wait": True}
                cmd.started = cmd.started or ready
        return {"ok": True, "go": True, "wait": False}

    def _asked_locked(self, session_id: str, command_id: str,
                      controller_token: str) -> tuple[_ControllerSession, _BrokerCommand, bool]:
        now = time.time()
        sess = self._require_controller_auth_locked(session_id, controller_token)
        cmd = self._commands.get(command_id)
        if cmd is None or cmd.session_id != session_id:
            raise BrowserBrokerError("command_not_found", status=404, detail="command not found")
        self._renew_locked(sess, now)
        held = self._is_takeover_active_locked(sess, now)
        if cmd.status != "queued" or not self._wanted_locked(sess, cmd):
            raise BrowserBrokerError("plan_ended", status=409, detail="this step is no longer wanted")
        return sess, cmd, held

    @staticmethod
    def _wanted_locked(sess: _ControllerSession, cmd: _BrokerCommand) -> bool:
        return not cmd.plan_id or (
            sess.plan is not None and sess.plan.plan_id == cmd.plan_id and not sess.plan.ended[0])

    def _renew_locked(self, sess: _ControllerSession, now: float) -> None:
        """The browser gave a sign of life. One that comes after its lease ran out keeps the
        browser attached, but the plan it had is over and any vault fill still queued is cancelled."""
        if now > sess.expires_at:
            if sess.plan is not None and not sess.plan.ended[0]:
                sess.plan.ended = ("controller_lease_expired", "")
            self._cancel_queued_locked(
                sess, now, reason="controller_lease_expired", selects=_carries_vault_secret
            )
        sess.last_heartbeat_at = now
        sess.expires_at = now + sess.lease_ttl_s

    def has_news(self, session_id: str, *, controller_token: str) -> bool:
        """Whether something is queued for a poll, a vault fill that still waits for an answer too. It does
        not renew the lease."""
        with self._lock:
            sess = self._require_controller_auth_locked(session_id, controller_token)
            return not self._is_takeover_active_locked(sess, time.time()) and self._default_queue.waiting(session_id)

    def _note_filled_locked(self, value: str) -> None:
        self._filled |= _needles(value)

    def _steps_before_locked(self, fill: _BrokerCommand) -> list[_BrokerCommand]:
        """What this browser was sent before *fill* and has not answered yet."""
        before = itertools.takewhile(lambda cmd: cmd is not fill, self._commands.values())
        return [cmd for cmd in before if cmd.session_id == fill.session_id and cmd.status == "queued"]

    def _fill_waits_locked(
        self, sess: _ControllerSession, command: dict[str, Any], now: float
    ) -> bool:
        """A vault fill stays here until the steps before it are answered: each of them can lead to
        another site, and only then the browser has said where it is. A step whose answer does not come
        holds up what follows for a bounded time."""
        fill = self._commands.get(str(command.get("command_id") or ""))
        if fill is None or fill.read_value is None:
            return False
        if not fill.plan_id and fill.takeover_epoch != sess.takeover_epoch:
            return False
        return any(
            not cmd.passed and (not cmd.handed_at or now - cmd.handed_at < _STEP_ANSWER_S)
            for cmd in self._steps_before_locked(fill)
        )

    @staticmethod
    def _pass_locked(sess: _ControllerSession, before: Iterable[_BrokerCommand]) -> None:
        """The page was named after these steps: one whose answer was lost says nothing about it any more."""
        for cmd in before:
            if cmd.session_id == sess.session_id and cmd.handed_at:
                cmd.passed = True

    def _hand_over_locked(
        self,
        sess: _ControllerSession,
        command: dict[str, Any],
        stored: _BrokerCommand | None,
        now: float,
    ) -> dict[str, Any] | None:
        """*command* as the browser gets it. A vault fill gets the value stored now; when there
        is none any more, or the page is not the approved site's any more, it is settled as failed and
        nothing is handed over."""
        if stored is None:
            return None                 # dropped for capacity: its result could not be recorded
        if stored.read_value is None:
            return command
        why, value = "vault_secret_not_found", None
        unknown = any(not cmd.passed for cmd in self._steps_before_locked(stored))
        effective_url = self._effective_url_at_command_locked(sess, stored)
        there = _https_origin_or_empty(effective_url, allow_private_urls=sess.allow_private_urls)
        if unknown:
            why = "vault_fill_page_unknown"
        elif not hmac.compare_digest(there, str(command["step"]["args"].get("expected_origin") or "")):
            why = "vault_fill_origin_mismatch"      # it waited, and meanwhile the browser went elsewhere
        else:
            try:
                value = stored.read_value()
            except Exception:
                value = None            # an unreadable store is no value
        if isinstance(value, str) and value:
            self._note_filled_locked(value)
            step = command["step"]
            return {**command, "step": {**step, "args": {**step["args"], "text": value}}}
        stored.status, stored.completed_at, stored.error = "failed", now, why
        stored.output = {"filled": False, "redacted": True}
        self._record_audit_locked(
            "vault_fill_withheld",
            session_id=sess.session_id,
            principal_id=sess.principal_id,
            now=now,
            details={"vault_key": stored.step["args"]["vault_key"], "reason": stored.error},
        )
        return None

    def submit_result(
        self,
        session_id: str,
        command_id: str,
        *,
        controller_token: str,
        ok: bool = True,
        output: dict[str, Any] | None = None,
        error: str = "",
    ) -> dict[str, Any]:
        now = time.time()
        with self._lock:
            sess = self._require_controller_auth_locked(session_id, controller_token)
            self._renew_locked(sess, now)
            cmd = self._commands.get(command_id)
            if cmd is None or cmd.session_id != session_id:
                raise BrowserBrokerError("command_not_found", status=404, detail="command not found")
            if cmd.status != "queued":
                raise BrowserBrokerError(
                    "command_already_settled", status=409, detail="command result already recorded"
                )
            if not self._wanted_locked(sess, cmd):
                raise BrowserBrokerError("plan_ended", status=409, detail="this step is no longer wanted")
            if cmd.plan_id and ok and not cmd.started:
                raise BrowserBrokerError(
                    "command_not_started", status=409, detail="the browser did not ask before this step")
            cmd.status = "completed" if ok else "failed"
            cmd.completed_at = now
            safe_output = dict(output or {})
            if cmd.step.get("action") == "vault_fill":
                safe_output = {"filled": bool(ok), "redacted": True}
            cmd.output = _masked(safe_output, self._filled)
            cmd.error = _masked(error or "", self._filled)[:500] if cmd.step.get("action") != "vault_fill" else ("vault_fill_failed" if not ok else "")
            if cmd.step.get("action") != "vault_fill":
                self._record_result_page_locked(sess, cmd, safe_output, now)
            return {
                "ok": True,
                "command_id": cmd.command_id,
                "status": cmd.status,
                "completed_at": cmd.completed_at,
            }

    def get_command_status(self, command_id: str, *, principal_id: str) -> dict[str, Any]:
        principal = _normalize_principal(principal_id)
        with self._lock:
            cmd = self._commands.get(command_id)
            if cmd is None:
                raise BrowserBrokerError("command_not_found", status=404, detail="command not found")
            if cmd.principal_id != principal:
                raise BrowserBrokerError(
                    "identity_mismatch",
                    status=403,
                    detail="caller identity cannot read this command",
                )
            return {
                "ok": True,
                "command_id": cmd.command_id,
                "session_id": cmd.session_id,
                "principal_id": cmd.principal_id,
                "step": dict(cmd.step),
                "status": cmd.status,
                "created_at": cmd.created_at,
                "completed_at": cmd.completed_at,
                # What a plan read in the owner's browser is for that plan, not for this page.
                "output": dict(cmd.output) if isinstance(cmd.output, dict) and not cmd.plan_id else None,
                "error": cmd.error,
            }

    # ── one-shot HTTPS bounded artifact store ────────────────────────────────

    def mint_upload_ticket(
        self,
        session_id: str,
        *,
        principal_id: str,
        filename: str = "artifact.png",
        mime_type: str = "image/png",
        max_bytes: int = MAX_ARTIFACT_BYTES,
        ttl_s: float = DEFAULT_TICKET_TTL_S,
    ) -> dict[str, Any]:
        mime = (mime_type or "").strip().lower()
        if mime not in ALLOWED_ARTIFACT_MIMES:
            raise BrowserBrokerError(
                "unsupported_mime_type",
                status=415,
                detail=f"artifact mime_type {mime!r} is not allowed",
            )
        bounded_max = int(max_bytes)
        if bounded_max < 1 or bounded_max > MAX_ARTIFACT_BYTES:
            raise BrowserBrokerError(
                "artifact_too_large",
                status=413,
                detail=f"max_bytes must be between 1 and {MAX_ARTIFACT_BYTES}",
            )
        clean_name = (filename or "artifact.bin").strip().replace("/", "_").replace("\\", "_")[:120]
        now = time.time()
        bounded_ttl = max(5.0, min(float(ttl_s), 900.0))

        with self._lock:
            self._evict_locked(now)
            sess = self._require_session_for_principal_locked(session_id, principal_id, require_live=True)
            artifact_id = f"bart_{uuid.uuid4().hex[:16]}"
            upload_token = secrets.token_urlsafe(32)
            entry = _ArtifactEntry(
                artifact_id=artifact_id,
                session_id=sess.session_id,
                principal_id=sess.principal_id,
                filename=clean_name,
                mime_type=mime,
                max_bytes=bounded_max,
                upload_token_sha256=_sha256_hex(upload_token),
                upload_expires_at=now + bounded_ttl,
                created_at=now,
            )
            self._artifacts[artifact_id] = entry
            return {
                "ok": True,
                "artifact_id": artifact_id,
                "session_id": sess.session_id,
                "principal_id": sess.principal_id,
                "mime_type": mime,
                "max_bytes": bounded_max,
                "expires_at": entry.upload_expires_at,
                "upload_ticket": upload_token,
                "upload_path": f"/api/browser/broker/artifacts/{artifact_id}/upload",
            }

    def consume_upload(
        self,
        artifact_id: str,
        *,
        upload_ticket: str,
        data: bytes,
        content_type: str = "",
        scheme: str = "https",
        client_host: str = "",
    ) -> dict[str, Any]:
        _check_https_transport(
            scheme, client_host, allow_loopback_http=self._allow_loopback_http
        )
        if not isinstance(data, (bytes, bytearray)):
            raise BrowserBrokerError("invalid_payload", status=400, detail="bytes payload required")
        raw_bytes = bytes(data)
        now = time.time()

        with self._lock:
            entry = self._artifacts.get(artifact_id)
            if entry is None:
                raise BrowserBrokerError("artifact_not_found", status=404, detail="artifact not found")
            if entry.upload_used:
                raise BrowserBrokerError(
                    "ticket_already_used",
                    status=410,
                    detail="one-shot upload ticket has already been consumed",
                )
            presented_hash = _sha256_hex(upload_ticket or "")
            if not upload_ticket or not hmac.compare_digest(entry.upload_token_sha256, presented_hash):
                raise BrowserBrokerError("invalid_ticket", status=401, detail="invalid upload ticket")
            if now > entry.upload_expires_at:
                entry.upload_used = True
                raise BrowserBrokerError("ticket_expired", status=410, detail="upload ticket expired")
            if content_type:
                norm_ct = content_type.split(";", 1)[0].strip().lower()
                if norm_ct and norm_ct != entry.mime_type:
                    raise BrowserBrokerError(
                        "mime_mismatch",
                        status=415,
                        detail=f"expected {entry.mime_type}, got {norm_ct}",
                    )
            if len(raw_bytes) == 0:
                raise BrowserBrokerError("empty_artifact", status=400, detail="artifact payload is empty")
            if len(raw_bytes) > entry.max_bytes or len(raw_bytes) > MAX_ARTIFACT_BYTES:
                raise BrowserBrokerError(
                    "artifact_too_large",
                    status=413,
                    detail=f"artifact exceeds {entry.max_bytes} byte limit",
                )

            # Burn ticket atomically and store bounded bytes.
            entry.upload_used = True
            entry.uploaded_at = now
            entry.data = raw_bytes
            entry.size_bytes = len(raw_bytes)
            entry.sha256 = _sha256_hex(raw_bytes)
            return {
                "ok": True,
                "artifact_id": entry.artifact_id,
                "session_id": entry.session_id,
                "size_bytes": entry.size_bytes,
                "sha256": entry.sha256,
                "mime_type": entry.mime_type,
            }

    def mint_download_ticket(
        self,
        artifact_id: str,
        *,
        principal_id: str,
        ttl_s: float = DEFAULT_TICKET_TTL_S,
    ) -> dict[str, Any]:
        principal = _normalize_principal(principal_id)
        now = time.time()
        bounded_ttl = max(5.0, min(float(ttl_s), 900.0))

        with self._lock:
            self._evict_locked(now)
            entry = self._artifacts.get(artifact_id)
            if entry is None:
                raise BrowserBrokerError("artifact_not_found", status=404, detail="artifact not found")
            if entry.principal_id != principal:
                raise BrowserBrokerError(
                    "identity_mismatch",
                    status=403,
                    detail="caller identity cannot mint a download ticket for this artifact",
                )
            if not entry.upload_used or entry.data is None:
                raise BrowserBrokerError(
                    "artifact_not_uploaded",
                    status=409,
                    detail="artifact bytes have not been uploaded yet",
                )
            ticket_id = uuid.uuid4().hex[:12]
            secret_part = secrets.token_urlsafe(32)
            compound_ticket = f"{ticket_id}.{secret_part}"
            expires_at = now + bounded_ttl
            entry.download_tickets[ticket_id] = (_sha256_hex(secret_part), expires_at, False)
            return {
                "ok": True,
                "artifact_id": entry.artifact_id,
                "filename": entry.filename,
                "mime_type": entry.mime_type,
                "size_bytes": entry.size_bytes,
                "sha256": entry.sha256,
                "expires_at": expires_at,
                "download_ticket": compound_ticket,
                "download_path": f"/api/browser/broker/artifacts/{entry.artifact_id}/download",
            }

    def consume_download(
        self,
        artifact_id: str,
        *,
        download_ticket: str,
        scheme: str = "https",
        client_host: str = "",
        purge_on_read: bool = True,
    ) -> dict[str, Any]:
        _check_https_transport(
            scheme, client_host, allow_loopback_http=self._allow_loopback_http
        )
        raw_ticket = (download_ticket or "").strip()
        if "." not in raw_ticket:
            raise BrowserBrokerError("invalid_ticket", status=401, detail="invalid download ticket")
        ticket_id, secret_part = raw_ticket.split(".", 1)
        now = time.time()

        with self._lock:
            entry = self._artifacts.get(artifact_id)
            if entry is None:
                raise BrowserBrokerError("artifact_not_found", status=404, detail="artifact not found")
            record = entry.download_tickets.get(ticket_id)
            if record is None:
                raise BrowserBrokerError("invalid_ticket", status=401, detail="unknown download ticket")
            expected_hash, expires_at, already_used = record
            if already_used:
                raise BrowserBrokerError(
                    "ticket_already_used",
                    status=410,
                    detail="one-shot download ticket has already been consumed",
                )
            presented_hash = _sha256_hex(secret_part)
            if not hmac.compare_digest(expected_hash, presented_hash):
                raise BrowserBrokerError("invalid_ticket", status=401, detail="invalid download ticket")
            if now > expires_at:
                entry.download_tickets[ticket_id] = (expected_hash, expires_at, True)
                raise BrowserBrokerError("ticket_expired", status=410, detail="download ticket expired")
            if entry.data is None:
                raise BrowserBrokerError(
                    "artifact_already_consumed",
                    status=410,
                    detail="artifact bytes have already been consumed",
                )

            # Burn ticket atomically on first read.
            entry.download_tickets[ticket_id] = (expected_hash, expires_at, True)
            payload = entry.data
            if purge_on_read:
                entry.data = None
            return {
                "artifact_id": entry.artifact_id,
                "filename": entry.filename,
                "mime_type": entry.mime_type,
                "size_bytes": entry.size_bytes,
                "sha256": entry.sha256,
                "data": payload,
            }
