"""H041: programs on this computer ask the owner's Nous Portal model at ``/v1/nous``.

Hermes Agent runs its proxy as a server of its own (``hermes proxy``, port 8645) that attaches the
sign-in to whatever a client sends. Here it is a part of the hub's own address, so there is no second
door: ``routers/nous_proxy.py`` admits the caller, and a request takes the same guarded road as a chat
with this account (:mod:`nous_portal_backend`), which counts it, holds it to the daily limit and adds
the sign-in last. The caller's own key and headers stay here.

One request runs in a task of its own. The checks and the count belong to that task, so they end with
it also when the program hangs up in the middle of an answer.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

from . import cloud_ledger, nous_gateway, nous_portal
from .data_handling import (
    DailyLimitRefused,
    DataHandlingRefused,
    PortalRefused,
    auxiliary_request_scope,
)

logger = logging.getLogger("jarvis.llm.nous_proxy")

TASK = "proxy"
#: What a program may say about the answer it wants. The rest names people, keeps the request at the
#: company or asks for other paid services, and is left out; the answer's header says what was.
FIELDS = frozenset({
    "messages", "max_tokens", "max_completion_tokens", "temperature", "top_p", "top_k", "min_p", "stop", "seed", "n",
    "presence_penalty", "frequency_penalty", "repetition_penalty", "logit_bias", "logprobs", "top_logprobs", "tools",
    "tool_choice", "parallel_tool_calls", "response_format", "reasoning", "reasoning_effort", "verbosity",
})
_KNOWN = FIELDS | {"model", "stream", "stream_options"}
_MAX_ANSWER = 16 * 1024 * 1024
_MAX_LINE = 1024 * 1024
#: Three long parts with dots between them: a sign-in, should a company's error repeat one.
_SIGNED = re.compile(r"[\w-]{8,}\.[\w-]{8,}\.[\w-]{4,}")


class ProxyRefused(Exception):
    """``str()`` is the sentence for the program and whoever reads its log."""

    def __init__(self, status: int, code: str, text: str, retry_after: str = ""):
        super().__init__(text)
        self.status, self.code, self.retry_after = status, code, retry_after


@dataclass
class Answer:
    """The answer of the portal: a whole one in *body*, or a stream of ready SSE bytes."""

    body: dict[str, Any] | None = None
    task: asyncio.Task | None = None
    pieces: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(maxsize=32))

    async def stream(self) -> AsyncIterator[bytes]:
        try:
            while (piece := await self.pieces.get()) is not None:
                yield piece
        finally:
            self.end()

    def end(self) -> None:
        if self.task is not None:
            self.task.cancel()


def refusal(orch: Any) -> str:
    """Why no program can use the account now, or ""."""
    from agents.core import session_runtime

    if why := nous_gateway.problem(nous_gateway.PROXY):
        return why
    row = nous_portal.chosen()
    if row is None:
        return f"no Nous Portal model is chosen ({nous_portal.WHERE})"
    allowed = session_runtime._setting(orch, session_runtime.CLOUD_SETTING, False) is True
    return session_runtime.cloud_problem(getattr(orch, "llm_router", None), nous_portal.PROVIDER, row["id"],
                                         allowed=allowed) or ""


def open_for(orch: Any) -> dict[str, Any]:
    """The chosen model, or :class:`ProxyRefused`."""
    if why := refusal(orch):
        raise ProxyRefused(403, "proxy_off", why[:1].upper() + why[1:])
    row = nous_portal.chosen()
    if row is None:
        raise ProxyRefused(403, "proxy_off", "No Nous Portal model is chosen")
    return row


def left_out(body: dict[str, Any]) -> list[str]:
    return sorted(name for name in body if name not in _KNOWN)


def _payload(body: dict[str, Any], model: str, stream: bool) -> dict[str, Any]:
    if body.get("model") not in (None, "", model, nous_portal.PROVIDER, f"{nous_portal.PROVIDER}:{model}"):
        raise ProxyRefused(404, "model_not_found", f"This account is set up for {model}; no other model can be asked here")
    if not isinstance(body.get("messages"), list) or not body["messages"]:
        raise ProxyRefused(400, "invalid_request", "\"messages\" must be a list with at least one message")
    tools = body.get("tools")
    if tools is not None and not (isinstance(tools, list) and all(
            isinstance(tool, dict) and tool.get("type") in ("function", "custom") for tool in tools)):
        # Any other kind is run, and billed, by the company; the daily limit does not know its price.
        raise ProxyRefused(400, "unsupported_tool", "Only tools that the program itself runs (type \"function\" or "
                                                    "\"custom\") can be asked for here")
    payload = {**{name: body[name] for name in body if name in FIELDS}, "model": model, "stream": stream,
               "tags": list(nous_portal.TAGS), **({"stream_options": {"include_usage": True}} if stream else {})}
    try:
        json.dumps(payload, ensure_ascii=False, allow_nan=False).encode()
    except (ValueError, RecursionError):
        raise ProxyRefused(400, "invalid_request", "The request holds half a character or a number that JSON does not "
                                                   "have, so it cannot be sent on") from None
    return payload


def _clean(text: Any) -> str:
    shown = "".join(char for char in str(text) if char.isprintable())
    return _SIGNED.sub("[removed]", shown)[:300]


def _their_words(raw: bytes) -> str:
    try:
        found = json.loads(raw)
    except (ValueError, RecursionError):
        return ""
    said = found.get("error") if isinstance(found, dict) else None
    said = said.get("message") if isinstance(said, dict) else said
    return f": {_clean(said)}" if isinstance(said, str) and said else ""


async def _bounded(response: Any, limit: int) -> bytes:
    data = bytearray()
    async for piece in response.aiter_bytes():
        data += piece
        if len(data) > limit:
            raise ProxyRefused(502, "answer_too_large", "The answer of Nous Portal is too large")
    return bytes(data)


async def _refused_there(response: Any) -> ProxyRefused:
    status = response.status_code
    try:
        said = _their_words(await _bounded(response, 65_536))
    except ProxyRefused:
        said = ""
    if status == 401:
        return ProxyRefused(502, "portal_sign_in", f"Nous Portal does not accept the sign-in ({nous_portal.WHERE})")
    if status == 402:
        return ProxyRefused(402, "insufficient_quota", f"The Nous Portal account has no credit for this{said}")
    if status == 429:
        after = response.headers.get("retry-after", "")
        return ProxyRefused(429, "rate_limit_exceeded", f"Nous Portal asks to wait{said}",
                            after if after.isascii() and after.isdigit() and len(after) < 6 else "")
    if 400 <= status < 500:
        return ProxyRefused(status, "portal_refused", f"Nous Portal refused the request{said}")
    return ProxyRefused(502, "portal_unavailable", f"Nous Portal answered HTTP {status}")


class _Relay:
    """The lines of a streamed answer on their way through: counted, and ended as the format asks."""

    def __init__(self, wants_usage: bool):
        self.wants_usage, self.pending = wants_usage, b""
        self.finished = self.done = False

    def feed(self, piece: bytes) -> bytes:
        self.pending += piece
        if len(self.pending) > _MAX_LINE and b"\n" not in self.pending:
            raise ProxyRefused(502, "answer_too_large", "A line of the answer of Nous Portal is too large")
        *lines, self.pending = self.pending.split(b"\n")
        return b"".join(self._line(line) + b"\n" for line in lines)

    def _line(self, line: bytes) -> bytes:
        if not line.startswith(b"data:"):
            return line
        said = line[5:].strip()
        if said == b"[DONE]":
            self.done = True
            return line
        try:
            frame = json.loads(said)
        except (ValueError, RecursionError):
            return line
        if not isinstance(frame, dict):
            return line
        if frame.get("error"):
            cloud_ledger.refused_midway()
            words = _their_words(said) or ": the answer broke off"
            return b"data: " + json.dumps({"error": {"message": f"Nous Portal{words}", "type": "server_error",
                                                     "code": "portal_error"}}).encode()
        choices = frame.get("choices") if isinstance(frame.get("choices"), list) else []
        self.finished |= any(isinstance(one, dict) and one.get("finish_reason") for one in choices)
        if isinstance(frame.get("usage"), dict):
            _settle(frame)
            if not choices and not self.wants_usage:
                return b""                      # only Nerva asked for it
        return line

    def end(self) -> bytes:
        tail = self._line(self.pending) + b"\n\n" if self.pending else b""
        self.pending = b""
        return tail + (b"data: [DONE]\n\n" if self.finished and not self.done else b"")


def _settle(answer: dict[str, Any]) -> None:
    from .tool_dialects import compatible_usage

    cloud_ledger.settle(compatible_usage(answer), answer)


async def _exchange(orch: Any, payload: dict[str, Any], wants_usage: bool, opened: asyncio.Future, answer: Answer) -> None:
    from agents.core.turn_usage import model_usage_scope, turn_usage_scope

    from .nous_portal_backend import backend_for
    from .request_context import session_scope

    model, stream = payload["model"], payload["stream"]
    router = orch.llm_router
    backend = backend_for(router, model)

    def still_on(_request: Any) -> None:
        try:
            nous_gateway.require(nous_gateway.PROXY)
        except nous_portal.PortalError as exc:
            raise PortalRefused(exc) from None

    with (turn_usage_scope(), session_scope(None),
          auxiliary_request_scope(router, backend, model, role=TASK, request_check=still_on),
          model_usage_scope(model=model, route="cloud-compatible", primary=False)):
        for attempt in (1, 2):
            async with backend.client.stream("POST", "/chat/completions", json=payload) as response:
                if response.status_code == 401 and attempt == 1:
                    continue                    # the second one leaves with a renewed sign-in
                if response.status_code != 200:
                    raise await _refused_there(response)
                if not stream:
                    try:
                        whole = json.loads(await _bounded(response, _MAX_ANSWER))
                    except (ValueError, RecursionError):
                        whole = None
                    if not isinstance(whole, dict) or whole.get("error"):
                        raise ProxyRefused(502, "portal_error", "Nous Portal gave an answer that cannot be read")
                    _settle(whole)
                    answer.body = whole
                    opened.set_result(None)
                    return
                if "text/event-stream" not in response.headers.get("content-type", ""):
                    raise ProxyRefused(502, "portal_error", "Nous Portal gave an answer that cannot be read")
                opened.set_result(None)
                relay = _Relay(wants_usage)
                async for piece in response.aiter_bytes():
                    if ready := relay.feed(piece):
                        await answer.pieces.put(ready)
                if last := relay.end():
                    await answer.pieces.put(last)
                return


def _as_refusal(exc: BaseException) -> ProxyRefused:
    if isinstance(exc, ProxyRefused):
        return exc
    if isinstance(exc, DailyLimitRefused):
        return ProxyRefused(429, "daily_limit", str(exc))
    if isinstance(exc, (DataHandlingRefused, nous_portal.PortalError)):
        return ProxyRefused(403, "proxy_refused", str(exc))
    logger.warning("a request of a local program to Nous Portal failed (type=%s)", type(exc).__name__)
    return ProxyRefused(502, "portal_unavailable", "Nous Portal did not answer; try again in a moment")


async def ask(orch: Any, body: dict[str, Any], *, stream: bool) -> Answer:
    """Send the request of a program and give back the portal's answer, or raise :class:`ProxyRefused`.
    Of a streamed answer the caller reads :meth:`Answer.stream`, and calls :meth:`Answer.end` when it
    will not."""
    row = await asyncio.to_thread(open_for, orch)
    payload = _payload(body, row["id"], stream)
    options = body.get("stream_options")
    wants_usage = isinstance(options, dict) and options.get("include_usage") is True
    opened, answer = asyncio.get_running_loop().create_future(), Answer()

    async def work() -> None:
        try:
            await _exchange(orch, payload, wants_usage, opened, answer)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - said to the program, here or in its stream
            said = _as_refusal(exc)
            if not opened.done():
                opened.set_exception(said)
                return
            await answer.pieces.put(b"data: " + json.dumps({"error": {
                "message": str(said), "type": "server_error", "code": said.code}}).encode() + b"\n\n")
        if stream:
            await answer.pieces.put(None)

    answer.task = asyncio.create_task(work())
    try:
        await opened
    except BaseException:
        answer.end()
        raise
    return answer


__all__ = ["Answer", "FIELDS", "ProxyRefused", "ask", "left_out", "open_for", "refusal"]
