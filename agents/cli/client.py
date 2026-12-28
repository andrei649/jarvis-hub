"""A stdlib-only client for the running hub, used by every online `nerva` verb.

Nothing here is a second API: the client speaks to the same routes the HUD speaks to,
with the same credentials (`JARVIS_ADMIN_TOKEN` / `JARVIS_USER_TOKEN`), so a verb can do
exactly what the HUD can do and nothing more. Stdlib only so it runs in a broken install.
"""

from __future__ import annotations

import contextlib
import http.client
import ipaddress
import json
import os
import re
import secrets
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator, Mapping
from typing import Any

from agents.core import profile_endpoint

DEFAULT_HUB_URL = "http://127.0.0.1:8080"

#: The profile a write is meant for; the hub refuses it when it runs another one.
PROFILE_HEADER = "X-Nerva-Profile"
#: Requests that send a body but change no setting of a profile: talk, work, and the two
#: things one installation shares. Everything else that is not a GET is announced with its
#: profile first (H203), so a new command is announced until it is listed here.
NOT_SETTINGS = ("/chat/", "/sessions/", "/api/vlm/composer/describe", "/api/voice/stt", "/api/voice/mic/",
                "/api/channels/send", "/api/kanban/", "/api/browser/broker/",
                "/api/security/dependencies/audit", "/api/ops/estop/", "/api/admin/ops/update/")
#: The emergency stop typed as a turn: it stops every profile, so it is tied to none.
_STOP_TURN = re.compile(r"/(?:nerva\s+)?(?:pause|stop|estop)(?!\S)", re.IGNORECASE)


def changes_settings(method: str, path: str, body: Any) -> bool:
    """Whether a request can change a setting of the profile that answers. Of the turns, a
    slash command can (``/approvals auto``, or an owner's own name for it): the hub knows
    which, this client does not, so each of them counts."""
    if method in ("GET", "HEAD"):
        return False
    if path in ("/chat", "/chat/stream"):
        text = str(body.get("message") or "").strip() if isinstance(body, dict) else ""
        return text.startswith("/") and _STOP_TURN.match(text) is None
    return not path.startswith(NOT_SETTINGS)


class HubError(Exception):
    """The hub answered with an error status."""

    def __init__(self, status: int, reason: str, *, usage: Any = None,
                 runtime_stops: Any = None, code: str = "", message: str | None = None,
                 needs: Any = None, receipt: Any = None) -> None:
        super().__init__(f"HTTP {status}: {reason}")
        self.status = status
        self.reason = reason
        #: The hub's machine-readable reason ("local_edits"), or "" when it gave none.
        self.code = code
        #: The reply's own sentence beside its code. Kept out of repr/str; a verb that knows
        #: its route writes one there prints it.
        self.message = message
        # Only bounded, known telemetry crosses the error object. The response
        # body can contain private prompts and must never enter repr/str.
        self.usage = usage
        self.runtime_stops = runtime_stops
        # H031: which of the known model-choice confirmations the hub asks for.
        self.needs = tuple(needs or ())
        #: H018: how a send that did not go through ended (``state``, ``message_ids``), when the hub said so.
        self.receipt = receipt


class HubUnavailable(HubError):
    """No hub answered at the configured address."""

    def __init__(self, url: str, detail: str, *, timed_out: bool = False, reached: bool = False) -> None:
        super().__init__(0, f"no hub at {url} ({detail})")
        self.url = url
        #: The time limit passed. A request that changes something may still be running on the hub.
        self.timed_out = timed_out
        #: The request went out before the connection failed: the hub may have done what it asked.
        self.reached = reached


class StreamTooLarge(HubUnavailable):
    """An event past what this client reads: asking for it again would end the same way."""


class ProfileHubNotFound(HubError):
    """No hub was found that runs the selected named profile. This alone does not mean that
    none runs: its address record may be missing, stale or another run's."""


#: Bind addresses that mean "every interface" — a hub bound there is dialled over
#: loopback (connecting *to* 0.0.0.0 fails on Windows; ``http://:::8080`` is no URL).
WILDCARD_HOSTS = frozenset({"0.0.0.0", "::", "[::]"})  # nosec B104 — compared against, never bound


def carries_secrets(url: str) -> bool:
    """Whether a secret may travel to the hub at *url*: one on this machine, or https.
    Plain http to another host is read by every hop (and proxy) on the way."""
    if is_loopback_url(url):
        return True
    try:
        return urllib.parse.urlsplit(url).scheme.lower() == "https"
    except ValueError:
        return False


def hub_url(environ: Mapping[str, str] | None = None) -> str:
    """The hub's base URL: ``NERVA_HUB_URL``, else the hub's own bind
    (``JARVIS_HOST``/``JARVIS_PORT``). ``scripts/doctor.py`` mirrors this (stdlib-only,
    import-light); ``tests/test_doctor.py`` pins the two equal."""
    env = os.environ if environ is None else environ
    explicit = (env.get("NERVA_HUB_URL") or "").strip()
    if explicit:
        return explicit.rstrip("/")
    host = (env.get("JARVIS_HOST") or "127.0.0.1").strip() or "127.0.0.1"
    port = (env.get("JARVIS_PORT") or "8080").strip() or "8080"
    if host in WILDCARD_HOSTS:
        host = "127.0.0.1"
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"  # an IPv6 literal (::1): unbracketed, the URL has no host
    return f"http://{host}:{port}"


def _token(env: Mapping[str, str], name: str) -> str:
    """The hub token *name* in *env*; one kept in the hub's own store (H272) is read there."""
    value = env.get(name) or ""
    if "{{" in value:
        from agents.core.env_config import in_use

        value = in_use(name, value) or ""
    return value.strip()


class _RefuseRedirects(urllib.request.HTTPRedirectHandler):
    """A redirect is refused: the 3xx stays an error. urllib carries every header but
    the content ones to wherever a redirect points, both tokens included."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _dialled_host(url: str) -> str:
    """The host urllib dials for *url*. A bare IPv6 netloc (``http://::1:8080``) has no
    ``hostname`` for ``urlsplit``, yet http.client dials it, splitting the port at the
    last colon after any ``]``; the same split is made here. It is made first for any
    unbracketed netloc with two colons or more: ``urlsplit`` reads
    ``0:0:0:0:0:0:0:1:8080`` as host ``0``, which is not what is dialled (review-H273f n1)."""
    parts = urllib.parse.urlsplit(url)
    netloc = parts.netloc.rpartition("@")[2]
    if "[" not in netloc and netloc.count(":") > 1:
        return netloc[:netloc.rfind(":")]
    if parts.hostname:
        return parts.hostname
    colon, bracket = netloc.rfind(":"), netloc.rfind("]")
    return netloc[:colon] if colon > bracket else netloc


def is_loopback_url(url: str) -> bool:
    """Whether *url* names this machine, by address rather than spelling: ``localhost``
    (a trailing dot too) or any loopback address (``127.0.0.2``, ``127.1``, ``::1`` …).
    ``scripts/doctor.py`` keeps the same rule in its own stdlib-only copy."""
    try:
        host = _dialled_host(url)
    except ValueError:
        return False
    host = host.strip("[]").rstrip(".").lower()
    if host == "localhost":
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        try:
            address = ipaddress.IPv4Address(socket.inet_aton(host))
        except OSError:
            return False
    # An IPv4-mapped loopback (::ffff:127.0.0.1): the patched ipaddress counts it as
    # loopback, the 3.12 releases before that fix do not.
    mapped = getattr(address, "ipv4_mapped", None)
    return bool(address.is_loopback or (mapped is not None and mapped.is_loopback))


def hub_open(request, timeout: float = 30.0):
    """Open a request to the hub over http or https (H273 third review, the doctor's A1
    for the CLI): a redirect is refused, and a hub on this machine or in the home network is
    never reached through a proxy (an ``http_proxy`` with no ``no_proxy`` entry would otherwise
    receive the tokens in clear text). Any other scheme is a ``ValueError``."""
    url = str(getattr(request, "full_url", request))
    if urllib.parse.urlsplit(url).scheme.lower() not in ("http", "https"):
        raise ValueError("the hub address is not http or https")
    handlers: list = [_RefuseRedirects()]
    from agents.core.outbound import at_home

    if is_loopback_url(url) or at_home(urllib.parse.urlsplit(url).hostname or ""):
        handlers.append(urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(*handlers).open(request, timeout=timeout)


#: Headers only the client itself sets (content type and credentials).
_OWN_HEADERS = frozenset({"accept", "content-type", "x-admin-token", "x-user-token",
                          profile_endpoint.HEADER.lower(), PROFILE_HEADER.lower()})


class HubClient:
    def __init__(
        self,
        base_url: str = DEFAULT_HUB_URL,
        *,
        admin_token: str = "",
        user_token: str = "",
        opener: Callable[..., Any] = hub_open,
        timeout: float = 30.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.admin_token = admin_token
        self.user_token = user_token
        self._opener = opener
        self._timeout = timeout
        self._profile_run: str | None = None
        #: Set by the terminal's chat: a reply is shown as it stands, so the model is told where it is read.
        self.shows_text = False
        #: H226: what this client is, for the hub's record of who answered where.
        self.surface = "terminal"
        #: H226: the prompts beside a question this terminal answers while a turn waits
        #: (``approval``, ``confirm``). Empty when nobody is there to read one.
        self.answers: tuple[str, ...] = ()
        #: Called once, before the first request that edits settings. The name it returns
        #: goes with every such request.
        self.before_edit: Callable[[], str | None] | None = None
        self._edits: str | None = None

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None, **kwargs: Any) -> HubClient:
        env = os.environ if environ is None else environ
        if profile_endpoint.selections(env):
            from agents.core.env_alias import conflicts, normalized

            if set(conflicts(env)) & {"JARVIS_PROFILE", "JARVIS_HOME", "JARVIS_MEMORY_DIR", "JARVIS_USER_HOME"}:
                raise HubError(409, "Conflicting local profile settings. Use one spelling for each setting.")
            env = normalized(env)
        url = hub_url(env)
        selected = (env.get("JARVIS_PROFILE") or "").strip()
        run = None
        if selected:
            named = selected != "default"
            recorded = named and not (env.get("NERVA_HUB_URL") or "").strip()    # the address is in the record
            if not recorded and (not is_loopback_url(url) or urllib.parse.urlsplit(url).username is not None):
                raise HubError(409, "Local profile selection requires a loopback hub. For a remote "
                               "hub, select its URL without a local profile.")
            run = "default"
            if named:
                try:
                    port, run = profile_endpoint.read(env)
                except (OSError, RuntimeError, ValueError):
                    raise ProfileHubNotFound(409, "No usable local profile endpoint. Start the selected profile "
                                             "with nerva profile start NAME --port PORT.") from None
                if recorded:
                    url = f"http://127.0.0.1:{port}"
        client = cls(
            url,
            admin_token=_token(env, "JARVIS_ADMIN_TOKEN"),
            user_token=_token(env, "JARVIS_USER_TOKEN"),
            **kwargs,
        )
        client._profile_run = run
        return client

    def _announce(self, method: str, path: str, body: Any) -> dict[str, str]:
        if not changes_settings(method, path, body):
            return {}
        if self.before_edit is not None:
            # Taken first: the callback asks the hub through this same client.
            say, self.before_edit = self.before_edit, None
            self._edits = say()
        return {PROFILE_HEADER: self._edits} if self._edits else {}

    def open_request(self, request: urllib.request.Request, *, timeout: float,
                     opener: Callable[..., Any] | None = None):
        dial = opener or self._opener
        if self._profile_run:
            # Never include the question, action, or account headers in the probe.
            header = profile_endpoint.HEADER
            probe = urllib.request.Request(f"{self.base_url}/healthz",
                                           headers={header: "probe", "Cache-Control": "no-cache"})
            failed = None
            try:
                with dial(probe, timeout=min(timeout, 5.0)) as response:
                    run = response.headers.get(header)
            except urllib.error.HTTPError as exc:    # another program may have the port, and no /healthz
                failed, run = exc, exc.headers.get(header) if exc.headers else None
            except (TimeoutError, ConnectionError, http.client.HTTPException) as exc:
                raise urllib.error.URLError(exc) from None    # the request itself never went out
            if run != self._profile_run:
                raise ProfileHubNotFound(409, "The hub does not match the selected profile. Check "
                                         "NERVA_HUB_URL and restart the intended profile with this version.")
            if failed is not None:
                raise failed
            request.add_header(header, self._profile_run)
        return dial(request, timeout=timeout)

    def _sends_admin_token(self) -> bool:
        """The admin token goes to a hub on this machine, or over https to one the owner
        named. Never in clear text off this machine: plain http to another host is read
        by every hop (and proxy) on the way."""
        return carries_secrets(self.base_url)

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        if self.shows_text:
            headers["X-Nerva-Terminal"] = "1"
        headers["X-Nerva-Client"] = self.surface
        if self.answers:
            headers["X-Nerva-Answers"] = ",".join(self.answers)
        if self.admin_token and self._sends_admin_token():
            headers["x-admin-token"] = self.admin_token
        if self.user_token:
            headers["x-user-token"] = self.user_token
        return headers

    def request(self, method: str, path: str, body: Any = None, *,
                timeout: float | None = None, headers: Mapping[str, str] | None = None) -> Any:
        """*headers* are added to this call's own (never replacing the credential ones)."""
        raw = self._bytes(method, path, body, timeout=timeout, headers=headers)
        if not raw:
            return None
        try:
            return json.loads(raw)
        except ValueError:
            return raw.decode("utf-8", errors="replace")

    def fetch(self, path: str, *, limit: int, timeout: float | None = None) -> bytes:
        """A file's bytes as they are, at most *limit* of them (more is a ``ValueError``)."""
        raw = self._bytes("GET", path, None, timeout=timeout, headers=None, limit=limit)
        if len(raw) > limit:
            raise ValueError(f"the file is larger than {limit:,} bytes")
        return raw

    def send(self, path: str, data: bytes, *, kind: str, timeout: float | None = None) -> Any:
        """POST *data* as it is, such as a recording (*kind* is its media type); the hub's JSON answer."""
        return json.loads(self._bytes("POST", path, data, timeout=timeout, headers=None, kind=kind) or b"null")

    def _bytes(self, method: str, path: str, body: Any, *, timeout: float | None,
               headers: Mapping[str, str] | None, limit: int | None = None, kind: str = "") -> bytes:
        data = None if body is None else body if kind else json.dumps(body).encode("utf-8")
        sent = {**{k: v for k, v in (headers or {}).items() if k.lower() not in _OWN_HEADERS},
                **self._announce(method, path, body), **self._headers(), **({"Content-Type": kind} if kind else {})}
        request = urllib.request.Request(
            f"{self.base_url}{path}", data=data, method=method, headers=sent
        )
        try:
            with self.open_request(request, timeout=self._timeout if timeout is None else timeout) as response:
                return response.read() if limit is None else response.read(limit + 1)
        except urllib.error.HTTPError as exc:
            reason, usage, stops, code, message, needs = _error_details(exc)
            raise HubError(exc.code, reason, usage=usage, runtime_stops=stops, code=code, message=message,
                           needs=needs, receipt=getattr(exc, "send_receipt", None)) from None
        except (urllib.error.URLError, OSError, TimeoutError, http.client.HTTPException, ValueError) as exc:
            # HTTPException: a reply cut off mid-body (IncompleteRead) or a garbled
            # status line is the hub being unreachable, not a crash in the verb; a
            # ValueError is an address that is not an http(s) URL.
            cause = getattr(exc, "reason", exc)
            # urllib wraps what failed before the request was out; a bare error came after. Only an
            # address that cannot be dialled is refused bare as well.
            reached = not isinstance(exc, (urllib.error.URLError, ValueError, http.client.InvalidURL))
            raise HubUnavailable(self.base_url, str(cause), timed_out=isinstance(cause, TimeoutError),
                                 reached=reached) from None

    def stream(self, path: str, body: Any, *, timeout: float | None = None,
               headers: Mapping[str, str] | None = None, opener: Callable[..., Any] | None = None,
               on_response: Callable[[Any], None] | None = None,
               stopped: Callable[[], bool] | None = None,
               largest: int = 0) -> Iterator[dict[str, Any]]:
        """POST *body* and yield the server-sent events of the reply, one JSON object each
        (H223, ``/chat/stream``). Only ``data:`` lines are read; a line longer than
        :data:`STREAM_LINE_LIMIT` (or *largest*) ends the stream (never buffered whole), and an event
        that is not a JSON object is skipped. Errors before the first event are the same
        :class:`HubError` / :class:`HubUnavailable` that :meth:`request` raises.

        H177: a chat turn that names itself (``X-Nerva-Turn-Id``) survives a dropped
        connection. The hub keeps the turn for a while and this picks it up after the last
        event it yielded, so none is lost or repeated; the prompt is never sent twice. A
        ``{"type": "reconnecting"}`` event of the client's own marks each attempt after a
        drop. A hub without that support answers as before. ``/chat/stream/attach`` (H223)
        reads a turn that lost its terminal the same way, from its first word. *on_response* receives each open
        connection (to close it from another thread) and *stopped* says that was deliberate."""
        kept = {k: v for k, v in (headers or {}).items() if k.lower() not in _OWN_HEADERS}
        kept |= self._announce("POST", path, body)
        again = path == "/chat/stream/attach"
        turn = (again or path == "/chat/stream") and any(k.lower() == "x-nerva-turn-id" for k in kept)
        if turn:
            kept["X-Nerva-Reconnect"] = secrets.token_hex(32)

        reached = False   # the hub may have the prompt although its answer never came

        def dial(target: str, payload: Any, extra: Mapping[str, str], limit: float) -> Any:
            nonlocal reached
            request = urllib.request.Request(
                f"{self.base_url}{target}", data=json.dumps(payload).encode("utf-8"), method="POST",
                headers={**kept, **extra, **self._headers(), "Accept": "text/event-stream"})
            try:
                response = self.open_request(request, timeout=limit, opener=opener)
            except urllib.error.HTTPError as exc:
                reached = exc.code in (502, 504)
                reason, usage, stops, code, message, needs = _error_details(exc)
                raise HubError(exc.code, reason, usage=usage, runtime_stops=stops, code=code, message=message,
                               needs=needs) from None
            except (urllib.error.URLError, OSError, TimeoutError, http.client.HTTPException, ValueError) as exc:
                # urllib wraps what failed before the request was out; a bare error came after.
                reached = not isinstance(exc, (urllib.error.URLError, ValueError))
                cause = getattr(exc, "reason", exc)
                raise HubUnavailable(self.base_url, str(cause), timed_out=isinstance(cause, TimeoutError)) from None
            if on_response is not None:
                on_response(response)
            return response

        limit = self._timeout if timeout is None else timeout
        lost: HubError | None = None
        try:
            response = dial(path, body if body is not None else {}, {}, limit)
        except HubError as exc:
            if again or not turn or not reached:
                raise
            response, lost = None, exc
        window = _replay_window(response) if turn and response is not None else 0.0
        if response is not None and not window:
            with response:
                yield from _sse_events(response, self.base_url, largest)
            return
        yield from self._kept_turn(response, lost, dial, window or 10.0, stopped or (lambda: False), largest,
                                   -1 if again else 0)

    def _kept_turn(self, response: Any, lost: HubError | None, dial: Callable[..., Any], window: float,
                   stopped: Callable[[], bool], largest: int, cursor: int = 0) -> Iterator[dict[str, Any]]:
        """Read one kept turn to its end over as many connections as that takes. *lost* is
        why the last one ended; it is what the caller sees when the turn cannot be reached.
        *cursor* is the last event the caller has: -1 when it has none, not even the start."""
        deadline, pause, seen = 0.0, STREAM_RETRY_SECONDS, _Seen()
        try:
            while True:
                if response is not None:
                    # A kept stream speaks every two seconds, so silence means a dead socket.
                    _limit_silence(response, STREAM_SILENCE_SECONDS)
                    try:
                        with response:
                            for event, number in _numbered_events(response, self.base_url, largest):
                                if event is None:   # the hub is there: the next break gets its own window
                                    deadline, pause = 0.0, STREAM_RETRY_SECONDS
                                    continue
                                folded = event.get("type") == "replay" and number > cursor
                                if number != cursor + 1 and not folded:
                                    raise HubError(409, "the hub's stream skipped an event")
                                cursor, deadline, pause = number, 0.0, STREAM_RETRY_SECONDS
                                if folded:   # the hub kept the start of a long reply in one piece
                                    yield from seen.missing(event)
                                    continue
                                seen.add(event)
                                yield event
                                if event.get("type") in ("end", "session_replaced"):
                                    return
                        lost = HubUnavailable(self.base_url, "the stream closed before its end")
                    except StreamTooLarge:
                        raise
                    except HubUnavailable as exc:
                        lost = exc
                    response = None
                now = time.monotonic()
                if stopped():
                    raise lost
                if deadline:   # this attempt got nothing new: wait before the next one
                    if now >= deadline:
                        raise lost
                    time.sleep(min(pause, deadline - now))
                    pause = min(2 * pause, 5.0)
                else:
                    deadline = now + window
                    yield {"type": "reconnecting"}
                try:
                    response = dial("/chat/stream/resume", {}, {"Last-Event-ID": str(cursor), "X-Nerva-Replay": "1"},
                                    STREAM_SILENCE_SECONDS)
                except HubError as exc:
                    # Refused means the turn is gone; anything else is still the outage.
                    if not isinstance(exc, HubUnavailable) and exc.status not in (502, 503, 504):
                        raise lost from None
        finally:
            # Finished, given up or closed by the caller: the hub need not keep the turn.
            with contextlib.suppress(HubError):
                dial("/chat/stream/discard", {}, {}, 2.0).close()

    def get(self, path: str) -> Any:
        return self.request("GET", path)

    def post(self, path: str, body: Any = None, *, timeout: float | None = None,
             headers: Mapping[str, str] | None = None) -> Any:
        """*timeout* is this call's own, for a route that waits on a model longer than
        the client's default (the vision turn: review-H586 m1)."""
        return self.request("POST", path, body if body is not None else {}, timeout=timeout, headers=headers)


#: The longest server-sent-event line read (one token or the end event's JSON).
STREAM_LINE_LIMIT = 1 << 20
#: One event's whole size (all its ``data:`` lines together) and line count: an event
#: that never ends (no blank line) is refused, not buffered (review M1).
STREAM_EVENT_LIMIT = 3 << 20
STREAM_EVENT_LINES = 1024
#: A kept chat turn's connection that says nothing for this long is dead (H177).
STREAM_SILENCE_SECONDS = 10.0
STREAM_RETRY_SECONDS = 0.5
STREAM_RECONNECT_SECONDS = 300.0


class _Seen:
    """What the caller already has of a kept turn, so a folded replay adds only the rest."""

    def __init__(self) -> None:
        self.text = 0
        self.others: list[dict[str, Any]] = []

    def add(self, event: dict[str, Any]) -> None:
        if event.get("type") == "token":
            self.text += len(event.get("text") or "")
        elif event.get("type") not in ("outcome_progress", "status"):   # each one replaces the last
            self.others.append(event)

    def missing(self, replay: dict[str, Any]) -> Iterator[dict[str, Any]]:
        had, skip = list(self.others), self.text
        events = replay.get("events")
        for event in events if isinstance(events, list) else []:
            if not isinstance(event, dict):
                continue
            if event.get("type") == "token":
                # A shortened start cannot be lined up; the end event carries the whole text.
                text = "" if replay.get("shortened") else str(event.get("text") or "")[skip:]
                if not text:
                    continue
                event = {**event, "text": text}
            elif event in had:
                had.remove(event)
                continue
            self.add(event)
            yield event


def _replay_window(response: Any) -> float:
    """How long the hub keeps this turn after a drop; 0 when it does not keep it at all."""
    headers = getattr(response, "headers", None)
    get = getattr(headers, "get", None)
    if not callable(get) or get("X-Nerva-Reconnect") != "1":
        return 0.0
    try:
        # The hub may keep a reply for longer; a terminal should not hang that long on a dead hub.
        return min(STREAM_RECONNECT_SECONDS, max(1.0, float(get("X-Nerva-Reconnect-Window") or 10)))
    except ValueError:
        return 10.0


def _limit_silence(response: Any, seconds: float) -> None:
    """The request's own timeout covers a slow first answer; from here the hub keeps talking."""
    with contextlib.suppress(AttributeError, OSError):
        response.fp.raw._sock.settimeout(seconds)


def _sse_events(response: Any, base_url: str, largest: int = 0) -> Iterator[dict[str, Any]]:
    for event, _number in _numbered_events(response, base_url, largest):
        if event is not None:
            yield event


def _numbered_events(response: Any, base_url: str,
                     largest: int = 0) -> Iterator[tuple[dict[str, Any] | None, int]]:
    """Each event with its ``id:`` (0 when the stream has none); None for a sign of life (``: ping``)."""
    line_limit, event_limit = max(largest, STREAM_LINE_LIMIT), max(largest, STREAM_EVENT_LIMIT)
    data: list[str] = []
    size = number = 0
    while True:
        try:
            raw = response.readline(line_limit + 1)
        except (OSError, TimeoutError, http.client.HTTPException, ValueError) as exc:
            raise HubUnavailable(base_url, str(getattr(exc, "reason", exc))) from None
        if not raw:
            return
        if len(raw) > line_limit:
            raise StreamTooLarge(base_url, "a streamed event was longer than the client reads")
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        if line.startswith("data:"):
            piece = line[5:].lstrip(" ")
            size += len(piece) + 1
            if size > event_limit or len(data) >= STREAM_EVENT_LINES:
                raise StreamTooLarge(base_url, "a streamed event was larger than the client reads; "
                                               "the stream was stopped")
            data.append(piece)
            continue
        if line.startswith(":"):
            yield None, 0
            continue
        if line.startswith("id:") and line[3:].strip().isdecimal():
            number = int(line[3:].strip()[:16])
            continue
        if line or not data:
            continue
        payload, data, size = "\n".join(data), [], 0
        try:
            event = json.loads(payload)
        except ValueError:
            continue
        if isinstance(event, dict):
            yield event, number


def _error_reason(exc: urllib.error.HTTPError) -> str:
    return _error_details(exc)[0]


_CONFIRMATIONS = ("confirm_expensive", "acknowledge_training")
_CODE = re.compile(r"[a-z][a-z0-9_]{0,63}\Z")
#: One HTTP error read: the reason, its usage and stops, its code, the hub's sentence, and
#: the confirmations it asks for.
_Details = tuple[str, dict[str, Any] | None, list[str] | None, str, str | None, list[str]]


def _error_code(payload: dict[str, Any]) -> str:
    """The code an error body names: its ``reason``, or an ``error`` that is one word."""
    for key in ("reason", "error"):
        value = payload.get(key)
        if isinstance(value, str) and _CODE.fullmatch(value):
            return value
    return ""


def _error_details(exc: urllib.error.HTTPError) -> _Details:
    fallback = exc.reason if isinstance(exc.reason, str) else str(exc.code)
    try:
        raw = exc.read(65_537)
        if len(raw) > 65_536:
            return fallback, None, None, "", None, []
        payload = json.loads(raw.decode("utf-8", errors="replace"))
    except Exception:
        return fallback, None, None, "", None, []
    if isinstance(payload, dict):
        usage = _bounded_usage(payload.get("usage"))
        stops = _bounded_stops(payload.get("runtime_stops"))
        code = _error_code(payload)
        said = payload.get("message")
        exc.send_receipt = _bounded_receipt(payload.get("receipt"))
        asked = payload.get("needs")
        needs = [flag for flag in _CONFIRMATIONS if isinstance(asked, list) and flag in asked]
        said = said[:900] if isinstance(said, str) and said else None
        for key in ("detail", "error", "reason", "message"):
            value = payload.get(key)
            if isinstance(value, str) and value:
                return value, usage, stops, code, said, needs
        # FastAPI's validation answer: the first reason, never the rejected input.
        detail = payload.get("detail")
        if isinstance(detail, list) and detail and isinstance(detail[0], dict):
            msg = detail[0].get("msg")
            loc = detail[0].get("loc")
            field = str(loc[-1]) if isinstance(loc, (list, tuple)) and loc else ""
            if isinstance(msg, str) and msg:
                msg = msg.removeprefix("Value error, ")
                return (f"{field}: {msg}" if field and field != "body" else msg)[:200], usage, stops, code, said, needs
        return fallback, usage, stops, code, said, needs
    return fallback, None, None, "", None, []


def _bounded_receipt(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict) or not _CODE.fullmatch(str(value.get("state") or "")):
        return None
    ids, chat = value.get("message_ids"), value.get("chat")
    return {"state": value["state"],
            "message_ids": [n for n in ids[:50] if type(n) is int] if isinstance(ids, list) else [],
            "chat": chat[:32] if isinstance(chat, str) else ""}


_USAGE_FIELDS = frozenset({
    "schema", "api_calls", "input_tokens", "output_tokens", "estimated_cost_usd",
    "model", "provider", "usage_basis", "cost_basis", "breakdown_truncated",
    "price_verified_at",
})
_BREAKDOWN_FIELDS = _USAGE_FIELDS - {"schema", "breakdown_truncated", "price_verified_at"}


def _bounded_usage(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict) or len(value) > 32:
        return None
    rows = value.get("breakdown")
    if not isinstance(rows, list) or len(rows) > 16 or any(not isinstance(row, dict) or len(row) > 20 for row in rows):
        return None
    result = {key: item for key, item in value.items() if key in _USAGE_FIELDS
              and (item is None or isinstance(item, (str, int, float, bool)))
              and (not isinstance(item, str) or len(item) <= 120)}
    result["breakdown"] = [
        {key: item for key, item in row.items() if key in _BREAKDOWN_FIELDS
         and (item is None or isinstance(item, (str, int, float, bool)))
         and (not isinstance(item, str) or len(item) <= 120)} for row in rows
    ]
    return result


def _bounded_stops(value: Any) -> list[str] | None:
    if not isinstance(value, list) or len(value) > 32:
        return None
    if any(not isinstance(item, str) or len(item) > 40 for item in value):
        return None
    return list(value)
