"""packaged.py — a messenger whose adapter comes in an extension package (H091).

The package holds four pure steps in one function, ``channel(name, step, data)``, and its code runs only
in the sealed sandbox (``extensions/runtime.channel_step``: no network, no host files, no key):

* ``poll``     ``{cursor, secrets}``       → the request that fetches new messages;
* ``received`` ``{cursor, status, body}``  → ``{cursor, messages: [{id, chat, sender, text, direct}]}``;
* ``send``     ``{chat, text, secrets}``   → the request that sends one message;
* ``sent``     ``{status, body}``          → ``{ok}``, or ``{ok: False, kind, retry_after}``.

A request is data as well: ``{method, path, query, headers, json}``. :class:`PackagedChannel` judges it
and makes it, over TLS to the one host the owner agreed to, with no redirect followed and at most
:data:`MAX_BODY` read. ``secrets`` holds a stand-in for each key, new for every request: the key itself
is put in its place only here, and only in the path, the query or a header. A text cannot name a
stand-in it never saw, so nobody can talk a key out of the hub by writing to the bot.

Everything else is what every channel has: one resend rule and one typed answer (``base``), the reconnect
ladder and circuit (``reconnect``), the pairing gate and the owner's hours (``gateway``). Only direct
messages are handed over, a page mark is stored before its messages are (so a message is answered at most
once), and with pairing switched off nothing is fetched at all: this channel has no list of owners.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import secrets as randomness
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.parse import quote, quote_plus, urlencode

import httpx

from ..connector_failures import connector_io
from ..extensions.manifest import ChannelDeclaration
from ..extensions.runtime import ExtensionRuntimeError
from ..http_client import PluginEgressError, PluginHTTPClient, name_lookup_failed
from . import delivery_ledger
from .base import ChannelAdapter
from .descriptor import ChannelDescriptor
from .pairing import HeldReply, pairing_enabled
from .reconnect import (
    FATAL_REPROBE_S,
    MAX_RETRY_AFTER,
    Backoff,
    Failure,
    PollingCircuit,
    classify_exception,
    classify_status,
)
from .render import render_outbound
from .send_result import KINDS, SendResult

logger = logging.getLogger("jarvis.channels.packaged")

#: The most of one answer that is read. More is a failure, never a page cut short.
MAX_BODY = 1024 * 1024
MAX_MESSAGES = 50
#: The inbox keeps no more of a message than this.
MAX_TEXT = 16_000
MAX_CURSOR = 1024
MAX_REQUEST_JSON = 256 * 1024
#: A service may hold a poll open for new messages, but not longer than this.
EXCHANGE_SECONDS = 45.0

_PATH = re.compile(r"/[A-Za-z0-9._~!$&'()*+,;=:@%/-]{0,1023}")
_HEADER = re.compile(r"[A-Za-z][A-Za-z0-9-]{0,63}")
_KEPT_HEADERS = frozenset({"host", "content-length", "content-type", "transfer-encoding", "connection", "upgrade", "te",
                           "trailer", "expect", "accept-encoding"})
#: Kinds only the hub itself can state: whether it handed the message over, and whether it arrived.
_SERVICE_KINDS = frozenset(KINDS) - {"refused", "not_connected", "unconfirmed"}
#: The owner's agreement is gone or is another one: nothing but the owner can start this again.
ENDED = frozenset({"consent_required", "consent_changed"})
#: Nerva itself holds this channel back: nothing was asked, so nothing failed, and it goes on at the next
#: look once the owner has changed what holds it.
HELD = frozenset({"pairing_off", "missing_key", "egress_refused", "extensions_disabled", "package_unavailable",
                  "package_changed", "version_mismatch"})
_STATUS_KINDS = {400: "bad_format", 422: "bad_format", 401: "unauthorized", 403: "forbidden", 404: "not_found",
                 410: "not_found", 413: "too_long"}


class ChannelTrouble(Exception):
    """Why this channel cannot go on now, as a short word for the status page."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


class _Refused(Exception):
    """The service answered a poll with an HTTP status that is no success."""

    def __init__(self, status: int, retry_after: float | None) -> None:
        self.status, self.retry_after = status, retry_after
        super().__init__(f"http_{status}")


class PackageSteps(Protocol):
    """The way to the package's code; both raise ``ExtensionRuntimeError`` when a gate is shut."""

    def ready(self) -> None: ...

    async def step(self, step: str, data: dict, *, then: dict | None = None) -> Any: ...


@dataclass(frozen=True)
class Request:
    method: str
    path: str
    query: tuple[tuple[str, str], ...]
    headers: tuple[tuple[str, str], ...]
    body: bytes | None
    #: key name -> the stand-in the code was given for it.
    stand_ins: Mapping[str, str] = field(repr=False)


def descriptor_of(declaration: ChannelDeclaration) -> ChannelDescriptor:
    return ChannelDescriptor(dialect=declaration.dialect, max_message_length=declaration.max_message_length,
                             send_kinds=declaration.send_kinds, target_keys=("chat_id",),
                             inbound_rules=("sender", "schedule"))


def stand_ins(keys: Mapping[str, str]) -> dict[str, str]:
    return {name: f"key-{randomness.token_hex(16)}" for name in keys}


def _pairs(value: Any, most: int, name_ok: Callable[[str], bool]) -> tuple[tuple[str, str], ...]:
    if value is None:
        return ()
    if not isinstance(value, dict) or len(value) > most:
        raise ChannelTrouble("bad_request")
    pairs = []
    for name, item in value.items():
        text = str(item) if type(item) in (str, int) else None
        if text is None or len(text) > 2048 or not text.isprintable() or not name_ok(name):
            raise ChannelTrouble("bad_request")
        pairs.append((name, text))
    return tuple(pairs)


def read_request(spec: Any, given: Mapping[str, str]) -> Request:
    """The request a package described, or :class:`ChannelTrouble` for one the hub does not make."""
    if (not isinstance(spec, dict) or set(spec) - {"method", "path", "query", "headers", "json"}
            or spec.get("method") not in ("GET", "POST")
            or not isinstance(spec.get("path"), str) or _PATH.fullmatch(spec["path"]) is None):
        raise ChannelTrouble("bad_request")
    headers = _pairs(spec.get("headers"), 16, lambda name: (
        _HEADER.fullmatch(name) is not None and name.lower() not in _KEPT_HEADERS
        and not name.lower().startswith("proxy-")))
    if any(not value.isascii() for _name, value in headers):
        raise ChannelTrouble("bad_request")
    query = _pairs(spec.get("query"), 32, lambda name: 0 < len(name) <= 64 and name.isprintable())
    body = None
    if spec.get("json") is not None:
        try:
            text = json.dumps(spec["json"], ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        except (TypeError, ValueError, RecursionError):
            raise ChannelTrouble("bad_request") from None
        if spec["method"] != "POST" or len(text) > MAX_REQUEST_JSON:
            raise ChannelTrouble("bad_request")
        if any(stand_in in text for stand_in in given.values()):
            # A body can hold the words of a chat. A key belongs in the path, the query or a header.
            raise ChannelTrouble("key_in_body")
        body = text.encode("utf-8", errors="replace")
    return Request(spec["method"], spec["path"], query, headers, body, dict(given))


def filled(request: Request, keys: Mapping[str, str]) -> tuple[str, dict[str, str]]:
    """The path with its query, and the headers, with each key where its stand-in was."""
    def fill(text: str, shown: Callable[[str], str] = str) -> str:
        for name, stand_in in request.stand_ins.items():
            if stand_in in text:
                if name not in keys:
                    raise ChannelTrouble("missing_key")     # taken out since the request was described
                text = text.replace(stand_in, shown(keys[name]))
        return text

    target = fill(request.path, lambda key: quote(key, safe=""))
    if request.query:
        target += "?" + urlencode([(name, fill(value)) for name, value in request.query])
    return target, {name: fill(value) for name, value in request.headers}


def without_keys(body: str, keys: Mapping[str, str]) -> str:
    """*body* as the package's code may see it: a service that repeats a key does not tell it."""
    for key in keys.values():
        written = json.dumps(key)[1:-1]
        for shape in {key, written, written.replace("/", "\\/"), quote(key, safe=""), quote_plus(key)} if len(key) >= 8 else ():
            body = body.replace(shape, "[key]")
    return body


@dataclass(frozen=True)
class Message:
    id: str
    chat: str
    sender: str
    text: str


def _whole(text: str) -> str:
    """*text* with a question mark for each half of a character: no file and no request can hold one,
    so the conversation it stood in could not be stored or answered again."""
    return text.encode("utf-8", errors="replace").decode("utf-8")


def _address(value: Any) -> str | None:
    text = str(value) if type(value) in (str, int) else ""
    return text if 0 < len(text) <= 100 and text.isprintable() and text == text.strip() else None


def read_page(page: Any) -> tuple[str | None, list[Message], int]:
    """``(cursor, messages, left out)``. A single message that is not usable is left out and counted;
    an answer of another shape is a failure, and its page mark is not kept."""
    if not isinstance(page, dict) or set(page) != {"cursor", "messages"} or not isinstance(page["messages"], list):
        raise ChannelTrouble("bad_answer")
    cursor = page["cursor"]
    if cursor is not None and (not isinstance(cursor, str) or len(cursor) > MAX_CURSOR or _whole(cursor) != cursor):
        raise ChannelTrouble("bad_answer")
    if len(page["messages"]) > MAX_MESSAGES:
        raise ChannelTrouble("page_too_large")
    messages = []
    for row in page["messages"]:
        row = row if isinstance(row, dict) else {}
        ident, chat, sender = (_address(row.get(name)) for name in ("id", "chat", "sender"))
        text = row.get("text")
        # A room is read by people nobody let in. This channel answers one person at a time.
        if ident and chat and sender and isinstance(text, str) and text.strip() and row.get("direct") is True:
            messages.append(Message(ident, chat, sender, _whole(text)))
    return cursor, messages, len(page["messages"]) - len(messages)


def read_sent(answer: Any) -> SendResult:
    if isinstance(answer, dict) and answer.get("ok") is True:
        return SendResult.sent()
    if not isinstance(answer, dict) or answer.get("ok") is not False:
        return SendResult.unconfirmed()
    kind = answer.get("kind")
    return SendResult.failed(kind if isinstance(kind, str) and kind in _SERVICE_KINDS else "unknown",
                             retry_after=_seconds(answer.get("retry_after")))


def _seconds(value: Any) -> float | None:
    try:
        found = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return min(found, MAX_RETRY_AFTER) if found > 0 else None


def _refusal(status: int, retry_after: float | None) -> SendResult:
    if status == 429:
        return SendResult.failed("rate_limited", retry_after=retry_after)
    if status >= 500:
        return SendResult.unconfirmed("server_error")
    return SendResult.failed(_STATUS_KINDS.get(status, "unknown"), f"http_{status}")


class PackagedChannel(ChannelAdapter):
    def __init__(self, channel_id: str, declaration: ChannelDeclaration, *, steps: PackageSteps,
                 keys: Callable[[], dict[str, str]], client: Callable[[], PluginHTTPClient], cursor: str | None,
                 keep_cursor: Callable[[str | None], None], admitted: Callable[[str], bool],
                 handler: Callable[..., Awaitable[Any]]) -> None:
        super().__init__(channel_id, handler)
        self.declaration = declaration
        self.descriptor = descriptor_of(declaration)  # type: ignore[misc]  # one class, a declaration for each
        self._steps, self._keys, self._open = steps, keys, client
        self._cursor, self._keep_cursor, self._admitted = cursor, keep_cursor, admitted
        self._client: PluginHTTPClient | None = None
        self._loop: asyncio.Task | None = None
        self._turns: set[asyncio.Task] = set()
        self._next: Request | None = None
        self._backoff, self._circuit = Backoff(), PollingCircuit()
        self._wake = asyncio.Event()
        #: Set after the first poll, whatever became of it: turning a channel on waits for it.
        self.tried = asyncio.Event()

    # ── life ─────────────────────────────────────────────────────────────────

    async def start(self) -> None:
        if self._running:
            return
        self.health.starting()
        self._backoff.reset()
        self._circuit.reset()
        self._next = None
        self.tried.clear()
        self._client = self._open()
        self._running = True
        self._loop = asyncio.create_task(self._poll_loop(), name=f"{self.channel_id}-poll")

    async def stop(self) -> None:
        self._running = False
        self.health.stopped()
        loop, self._loop = self._loop, None
        if loop is not None and loop is not asyncio.current_task():
            loop.cancel()
            await asyncio.wait({loop})
        await self.close_lanes()
        for turn in tuple(self._turns):
            turn.cancel()
        client, self._client = self._client, None
        if client is not None:
            await client.close()

    def look_again(self) -> None:
        """A key was set: do not wait for the rest of a pause that an old one caused."""
        self._circuit.reset()
        self._wake.set()

    async def _rest(self, seconds: float) -> None:
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(self._wake.wait(), max(0.0, seconds))
        self._wake.clear()

    # ── what comes in ────────────────────────────────────────────────────────

    async def _poll_loop(self) -> None:
        while self._running:
            lease, wait = self._circuit.admit()
            if lease is None:
                await self._rest(wait)
                continue
            try:
                await self._cycle()
            except asyncio.CancelledError:
                self._circuit.release(lease)
                raise
            except Exception as exc:
                failed = self._failed(exc, lease)
                self.tried.set()
                if failed is None:
                    self._running = False
                    return
                wait = failed
            else:
                self._circuit.success(lease)
                self._backoff.success()
                self.health.ok()
                self.tried.set()
                wait = float(self.declaration.poll_seconds)
            await self._rest(wait)

    def _failed(self, exc: Exception, lease: Any) -> float | None:
        """Seconds until the next try, or None when only the owner can start this channel again."""
        self._next = None
        reason = getattr(exc, "reason", None) if isinstance(exc, (ChannelTrouble, ExtensionRuntimeError)) else None
        if reason in ENDED:
            self._circuit.release(lease)
            self.health.failed_fatally(str(reason))
            logger.warning("Channel %s stopped: %s", self.channel_id, reason)
            return None
        if isinstance(exc, _Refused):
            failure = classify_status(exc.status)
            failure.retry_after = exc.retry_after
        elif reason is not None:
            failure = Failure(str(reason))
        elif isinstance(exc, PluginEgressError):
            failure = Failure("network" if name_lookup_failed(exc) else "egress_refused")
        elif isinstance(exc, TimeoutError):
            failure = Failure("timeout")
        else:
            failure = classify_exception(exc)
        if failure.kind != self.health.error:       # once for each cause, not at every try
            logger.warning("Channel %s: no news could be fetched (%s)", self.channel_id, failure.kind)
        if failure.kind in HELD:
            self._circuit.release(lease)
            wait = float(self.declaration.poll_seconds)
            self.health.retrying(failure.kind, wait)
            return wait
        if failure.fatal:
            self._circuit.release(lease)
            self.health.failed_fatally(failure.kind, reprobe_in=FATAL_REPROBE_S)
            return FATAL_REPROBE_S
        wait = max(self._backoff.failure(), self._circuit.failure(lease, failure.retry_after))
        self.health.retrying(failure.kind, wait)
        return wait

    async def _cycle(self) -> None:
        if not pairing_enabled():
            raise ChannelTrouble("pairing_off")
        keys = await asyncio.to_thread(self._keys)
        if self._next is None:
            given = stand_ins(keys)
            self._next = read_request(await self._steps.step("poll", {"cursor": self._cursor, "secrets": given}), given)
        request, self._next = self._next, None
        self._steps.ready()     # this request was described before the pause: the owner may have said no since
        status, body, retry_after = await self._exchange(request, keys)
        if not 200 <= status < 300:
            raise _Refused(status, retry_after)
        given = stand_ins(keys)
        read = await self._steps.step("received", {"cursor": self._cursor, "status": status, "body": body},
                                      then={"secrets": given})
        if not isinstance(read, dict):
            raise ChannelTrouble("bad_answer")
        cursor, messages, left_out = read_page(read.get("result"))
        if cursor != self._cursor:
            await asyncio.to_thread(self._keep_cursor, cursor)
            self._cursor = cursor
        if left_out:
            logger.info("Channel %s: %d messages were not direct messages with a text and were left out",
                        self.channel_id, left_out)
        for message in messages:
            turn = asyncio.create_task(self._hand_over(message), name=f"{self.channel_id}-message")
            self._turns.add(turn)
            turn.add_done_callback(self._turns.discard)
        self._next = read_request(read.get("next"), given)

    def session_key(self, options: dict) -> str | None:
        return options.get("chat_id")

    async def _hand_over(self, message: Message) -> None:
        try:
            if not pairing_enabled():
                return
            if len(message.text) > MAX_TEXT:
                if self._admitted(message.sender):
                    await self.send(f"Your message is longer than {MAX_TEXT:,} characters, so it was not read. "
                                    "Send it in parts.", chat_id=message.chat)
                return
            answer = await self.receive(message.text, chat_id=message.chat, sender=message.sender, chat_type="private",
                                        provider_id=f"{self.channel_id}:{message.chat}:{message.id}")
            if isinstance(answer, HeldReply):       # every other answer was sent by its turn
                await self.send(str(answer), chat_id=message.chat)
        except Exception as exc:
            logger.warning("Channel %s: a message could not be handled (%s)", self.channel_id, type(exc).__name__)

    # ── what goes out ────────────────────────────────────────────────────────

    async def send(self, message: str, chat_id: Any = None, **_options: Any) -> SendResult:
        chat = _address(chat_id)
        if chat is None:
            return SendResult.failed("not_found", "no_chat")
        for arrived, part in enumerate(render_outbound(str(message), self.descriptor)):
            result = await self.with_retry(lambda part=part: self._send_part(chat, part))
            if not result:
                if arrived:
                    delivery_ledger.note_partial()
                return result
        return SendResult.sent()

    async def _send_part(self, chat: str, text: str) -> SendResult:
        try:
            keys = await asyncio.to_thread(self._keys)
            given = stand_ins(keys)
            request = read_request(await self._steps.step("send", {"chat": chat, "text": text, "secrets": given}), given)
        except (ChannelTrouble, ExtensionRuntimeError) as exc:
            return SendResult.refused(exc.reason)
        try:
            status, body, retry_after = await self._exchange(request, keys)
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.ProxyError):
            return SendResult.failed("not_connected")
        except PluginEgressError as exc:
            return SendResult.failed("not_connected") if name_lookup_failed(exc) else SendResult.refused("egress_refused")
        except (httpx.HTTPError, TimeoutError, ChannelTrouble):
            return SendResult.unconfirmed("no_answer")
        if not 200 <= status < 300:
            return _refusal(status, retry_after)
        try:
            return read_sent(await self._steps.step("sent", {"status": status, "body": body}))
        except ExtensionRuntimeError:
            return SendResult.unconfirmed()

    # ── one request ──────────────────────────────────────────────────────────

    async def _exchange(self, request: Request, keys: Mapping[str, str]) -> tuple[int, str, float | None]:
        client = self._client
        if client is None:
            raise httpx.ConnectError("the channel is not open")
        target, headers = filled(request, keys)
        headers["Accept-Encoding"] = "identity"
        if request.body is not None:
            headers["Content-Type"] = "application/json"
        read = bytearray()
        # The HTTP library writes the address of each request to the log, and a key can stand in it.
        with connector_io():
            async with asyncio.timeout(EXCHANGE_SECONDS):
                async with client.stream(request.method, f"https://{self.declaration.api_host}{target}", headers=headers,
                                         follow_redirects=False,
                                         **({} if request.body is None else {"content": request.body})) as response:
                    async for piece in response.aiter_bytes():
                        read += piece
                        if len(read) > MAX_BODY:
                            raise ChannelTrouble("page_too_large")
                    status, asked = response.status_code, _seconds(response.headers.get("retry-after"))
        return status, without_keys(read.decode("utf-8", errors="replace"), keys), asked


__all__ = ["ChannelTrouble", "Message", "PackagedChannel", "Request", "descriptor_of", "filled", "read_page",
           "read_request", "read_sent", "stand_ins", "without_keys"]
