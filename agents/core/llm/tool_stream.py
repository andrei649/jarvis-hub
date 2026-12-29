"""One tool turn read while the model writes it (H362).

A provider answers a tool turn with one JSON body, or with the same body in pieces. Each
class here puts the pieces of one wire back into that body, so the adapter reads calls, stop
reason and counters with the code it uses for a whole answer, and only the visible words leave
early, through :class:`LiveText`. A turn that breaks off, or whose pieces do not add up, is a
failed call: half a call must never look like a whole one.

The Responses wire is not here; its final event already carries the whole body (``responses.py``).
"""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from typing import Any

import httpx

from .base import LLMBackend, ThinkingStreamFilter, _emit
from .provider_errors import ProviderSaidNo, raise_if_reported, read_error_head
from .repetition_guard import RepetitionStreamGuard, is_truncated_finish

#: More than any model's output with its framing: a call's arguments come a token per frame.
MAX_STREAM_BYTES = 32 * 1024 * 1024
MAX_FRAME_BYTES = 8 * 1024 * 1024


class StreamBroken(ProviderSaidNo):
    """The answer broke off, or said something this wire does not say. *status* is the HTTP
    status the provider's own error event stands for, *text* what it wrote (H394: only to name
    the failure) and *kind* the name when it is known here."""

    def __init__(self, reason: str, *, status: int | None = None, text: str = "", kind: str = "") -> None:
        super().__init__(status, text, kind)
        self.args = (reason,)
        self.response = httpx.Response(status) if status is not None else None


class LiveText:
    """The visible words of one turn on their way to the person: no reasoning, no loop."""

    def __init__(self, on_token: Callable) -> None:
        self._on_token = on_token
        self._visible = ThinkingStreamFilter()
        self._loop = RepetitionStreamGuard()   # H393: never paint a loop live

    async def feed(self, text: str) -> None:
        await _emit(self._on_token, self._loop.feed(self._visible.feed(text)))

    async def settle(self, answer: str) -> None:
        """The turn ended with *answer*: send what was held back, unless it was dropped."""
        await _emit(self._on_token, self._loop.feed(self._visible.flush()))
        await _emit(self._on_token, self._loop.release(LLMBackend._shown(answer)))


async def _frames(response: httpx.Response):
    """The ``data:`` payloads of an event stream. Split at line feeds only: a JSON string may
    hold U+2028 or U+0085 as they are, which ``aiter_lines`` takes for line ends."""
    pending, total = bytearray(), 0
    async for chunk in response.aiter_bytes():
        total += len(chunk)
        pending += chunk
        if total > MAX_STREAM_BYTES:
            raise StreamBroken("the provider's answer is too large")
        if b"\n" in chunk:
            *lines, pending = pending.split(b"\n")
            for line in lines:
                if line.startswith(b"data:"):
                    yield bytes(line[5:]).strip()
        if len(pending) > MAX_FRAME_BYTES:
            raise StreamBroken("a frame of the provider's answer is too large")
    if pending.startswith(b"data:"):
        yield bytes(pending[5:]).strip()


def _failed(turn, frame: dict, request: httpx.Request) -> Exception:
    """The error event *frame* as an exception. Before anything was written it is the refusal it
    would have been as a status, so that another key or model may be asked."""
    status, text = turn.error_status(frame), json.dumps(frame.get("error"), ensure_ascii=False)[:4000]
    if status is None or turn.began:
        try:
            raise_if_reported(frame)
        except ProviderSaidNo as said:      # a status some servers write as a word (H394)
            status = status or said.status
        return StreamBroken("the provider ended its answer with an error", status=status, text=text)
    from .key_pools import _REFUSAL, refusal_of

    response = httpx.Response(status, text=text, request=request)
    response.extensions[_REFUSAL] = refusal_of(status, text)
    return httpx.HTTPStatusError(f"HTTP {status} inside an answer", request=request, response=response)


async def read_turn(response: httpx.Response, turn: Any, say: Callable[[str], Awaitable[None]]) -> dict:
    """The body *response* would have been in one piece, its words handed to *say* as they come."""
    if response.is_error and not isinstance(getattr(response, "nerva_error_head", None), str):
        await read_error_head(response)
    response.raise_for_status()
    if "application/json" in response.headers.get("content-type", ""):
        # A server that does not stream this answers whole.
        body = json.loads(await response.aread())
        if not isinstance(body, dict):
            raise ValueError("response body is not an object")
        await say(turn.words_of(body))
        return body
    async for data in _frames(response):
        if data == b"[DONE]":
            turn.done = True
            break
        if not data:
            continue
        try:
            frame = json.loads(data)
        except ValueError:
            raise StreamBroken("a frame of the provider's answer is not JSON") from None
        if not isinstance(frame, dict):
            raise StreamBroken("a frame of the provider's answer is not an object")
        if frame.get("error") or frame.get("type") == "error":
            raise _failed(turn, frame, response.request)
        words = turn.add(frame)
        if words:
            await say(words)
        if turn.done:
            break
    if not turn.complete():
        raise StreamBroken("the provider's answer ended early", kind="idle_timeout")
    return turn.body()


def _object(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _string(value: Any) -> str:
    """*value* as text: absent is empty, anything else is not this wire."""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise StreamBroken("a frame of the provider's answer holds no text where text belongs")
    return value


class AnthropicTurn:
    """Anthropic Messages events."""

    #: H374: the HTTP status an ``error`` event stands for. An overload comes this way.
    STATUS = {"overloaded_error": 529, "rate_limit_error": 429, "authentication_error": 401,
              "billing_error": 402, "permission_error": 403, "api_error": 500, "timeout_error": 504,
              "invalid_request_error": 400, "request_too_large": 413}

    def __init__(self) -> None:
        self.done = False
        self._blocks: dict[int, dict] = {}
        self._arguments: dict[int, str] = {}
        self._open: set[int] = set()
        self._stop: str | None = None
        self._usage: dict = {}
        self._counted = False

    @property
    def began(self) -> bool:
        return bool(self._blocks)

    def error_status(self, frame: dict) -> int | None:
        kind = _object(frame.get("error")).get("type")
        return self.STATUS.get(kind) if isinstance(kind, str) else None

    @staticmethod
    def words_of(body: dict) -> str:
        from .tool_dialects import anthropic_text
        return anthropic_text(body.get("content"))

    def add(self, frame: dict) -> str:
        kind, at = frame.get("type"), frame.get("index")
        if kind == "message_start":
            self._usage = dict(_object(_object(frame.get("message")).get("usage")))
        elif kind == "content_block_start":
            block = dict(_object(frame.get("content_block")))
            if type(at) is not int or at in self._blocks:
                raise StreamBroken("a block of the provider's answer has no place of its own")
            self._blocks[at] = block
            self._open.add(at)
            if block.get("type") == "text":
                block["text"] = _string(block.get("text"))
                return block["text"]
        elif kind == "content_block_delta":
            return self._add_to(at, _object(frame.get("delta")))
        elif kind == "content_block_stop":
            self._open.discard(at)
        elif kind == "message_delta":
            stop = _object(frame.get("delta")).get("stop_reason")
            self._stop = stop if isinstance(stop, str) and stop else self._stop
            usage = _object(frame.get("usage"))
            # The counts are running totals; only the last output count is the turn's own.
            self._usage.update(usage)
            self._counted = "output_tokens" in usage
        elif kind == "message_stop":
            self.done = True
        return ""

    def _add_to(self, at: Any, delta: dict) -> str:
        if at not in self._open:
            raise StreamBroken("the provider added to a block that is not open")
        block, kind = self._blocks[at], delta.get("type")
        if kind == "text_delta":
            words = _string(delta.get("text"))
            block["text"] = block.get("text", "") + words
            return words if block.get("type") == "text" else ""
        if kind == "input_json_delta":
            self._arguments[at] = self._arguments.get(at, "") + _string(delta.get("partial_json"))
        elif kind == "thinking_delta":
            block["thinking"] = _string(block.get("thinking")) + _string(delta.get("thinking"))
        elif kind == "signature_delta":
            block["signature"] = _string(block.get("signature")) + _string(delta.get("signature"))
        return ""

    def complete(self) -> bool:
        return self._stop is not None and not self._open

    def body(self) -> dict:
        for at, text in self._arguments.items():
            if text.strip():
                try:
                    self._blocks[at]["input"] = json.loads(text)
                except ValueError:
                    self._blocks[at]["input"] = text      # no object: the call boundary refuses it
        last = max(self._blocks, default=None)
        if (last is not None and is_truncated_finish(self._stop) and self._blocks[last].get("type") == "tool_use"
                and not self._arguments.get(last, "").strip()):
            self._blocks[last]["input"] = ""                  # cut off before its arguments: no call either
        if not self._counted:
            self._usage.pop("output_tokens", None)
        return {"content": [self._blocks[at] for at in sorted(self._blocks)],
                "stop_reason": self._stop, "usage": self._usage}


class GeminiTurn:
    """Gemini ``streamGenerateContent`` frames: each is a small whole answer."""

    def __init__(self) -> None:
        self.done = False
        self._parts: list = []
        self._finish: str | None = None
        self._feedback: dict = {}
        self._usage: dict | None = None

    @property
    def began(self) -> bool:
        return bool(self._parts)

    def error_status(self, frame: dict) -> int | None:
        code = _object(frame.get("error")).get("code")
        return code if type(code) is int and 400 <= code <= 599 else None

    @staticmethod
    def words_of(body: dict) -> str:
        from .tool_dialects import gemini_text
        candidates = body.get("candidates")
        first = _object(candidates[0]) if isinstance(candidates, list) and candidates else {}
        return gemini_text(_object(first.get("content")).get("parts"))

    def add(self, frame: dict) -> str:
        from .tool_dialects import gemini_text
        words = ""
        candidates = frame.get("candidates")
        for candidate in candidates if isinstance(candidates, list) else ():
            candidate = _object(candidate)
            if candidate.get("index", 0) != 0:       # one answer is asked for
                raise StreamBroken("the provider sent a second answer")
            parts = _object(candidate.get("content")).get("parts")
            if isinstance(parts, list):
                self._parts.extend(parts)
                words += gemini_text(parts)
            finish = candidate.get("finishReason")
            self._finish = finish if isinstance(finish, str) and finish else self._finish
        self._feedback = _object(frame.get("promptFeedback")) or self._feedback
        # Running totals: those of the frame that ends the answer, or none.
        usage = frame.get("usageMetadata")
        self._usage = usage if isinstance(usage, dict) and self.complete() else None
        return words

    def complete(self) -> bool:
        return self._finish is not None or bool(self._feedback.get("blockReason"))

    def body(self) -> dict:
        body: dict[str, Any] = {"promptFeedback": self._feedback, "candidates": []}
        if self._finish is not None:
            body["candidates"] = [{"content": {"role": "model", "parts": self._parts}, "finishReason": self._finish}]
        if self._usage is not None:
            body["usageMetadata"] = self._usage
        return body


def reasoning_of(message: dict) -> str:
    """The thinking in a message, or a piece of one, in OpenAI's format (H194). It is only shown,
    so a shape nobody knows is no thinking, never a broken answer."""
    said = message.get("reasoning") or message.get("reasoning_content")
    return said if isinstance(said, str) else ""


class ChatTurn:
    """Chat-completions chunks, as OpenRouter, DeepInfra and every compatible server send them."""

    def __init__(self) -> None:
        self.done = False
        self._content: list[str] = []
        self._calls: list[dict] = []
        self._thought: list[str] = []
        self._refusal = ""
        self._at: dict[Any, dict] = {}
        self._finish: str | None = None
        self._usage: dict | None = None

    @property
    def began(self) -> bool:
        return bool(self._content or self._calls or self._refusal)

    def error_status(self, frame: dict) -> int | None:
        code = _object(frame.get("error")).get("code")
        return code if type(code) is int and 400 <= code <= 599 else None

    @staticmethod
    def words_of(body: dict) -> str:
        choices = body.get("choices")
        first = _object(choices[0]) if isinstance(choices, list) and choices else {}
        content = _object(first.get("message")).get("content")
        return content if isinstance(content, str) else ""

    def add(self, frame: dict) -> str:
        if isinstance(frame.get("usage"), dict):
            self._usage = frame["usage"]
        choices = frame.get("choices")
        choice = _object(choices[0]) if isinstance(choices, list) and choices else {}
        if choice.get("index") not in (None, 0):
            raise StreamBroken("the provider sent a second answer")
        finish = choice.get("finish_reason")
        self._finish = finish if isinstance(finish, str) and finish else self._finish
        delta = _object(choice.get("delta"))
        calls = delta.get("tool_calls")
        if calls is not None and not isinstance(calls, list):
            raise StreamBroken("the provider's tool calls are not a list")
        for piece in calls or ():
            self._add_call(_object(piece))
        if isinstance(refusal := delta.get("refusal"), str):     # H394: declined, not an empty answer
            self._refusal += refusal
        self._thought.append(reasoning_of(delta))       # H194
        words = _string(delta.get("content"))
        if words:
            self._content.append(words)
        return words

    def _add_call(self, piece: dict) -> None:
        """A piece belongs to the call at its index. Some servers send whole calls that all say
        index 0, or no index: there a new id starts a new call."""
        index, call_id, function = piece.get("index"), piece.get("id"), _object(piece.get("function"))
        call = self._at.get(index)
        if call is None or (call_id and call["id"] and call_id != call["id"]):
            call = {"id": "", "type": "function", "function": {"name": "", "arguments": ""}}
            self._at[index] = call
            self._calls.append(call)
        call["id"] = call["id"] or call_id or ""
        said = call["function"]
        name = _string(function.get("name"))
        if name != said["name"]:              # sent once, in pieces, or again with every piece
            said["name"] += name
        said["arguments"] += _string(function.get("arguments"))

    def complete(self) -> bool:
        return self._finish is not None or self.done and self.began

    def body(self) -> dict:
        cut = self._finish in (None, "content_filter") or is_truncated_finish(self._finish)
        for call in self._calls:
            # A call without arguments; the last one of an answer that was cut off may only lack them yet.
            if not call["function"]["arguments"] and not (cut and call is self._calls[-1]):
                call["function"]["arguments"] = "{}"
        body: dict[str, Any] = {"choices": [{"finish_reason": self._finish, "message": {
            "content": "".join(self._content), "tool_calls": self._calls, "refusal": self._refusal or None,
            **({"reasoning": thought} if (thought := "".join(self._thought)) else {})}}]}
        if self._usage is not None:
            body["usage"] = self._usage
        return body


_STREAM_REFUSED_STATUS = frozenset({400, 404, 405, 415, 422, 501})
_STREAM_WORD = re.compile(r"(?<![a-z])stream", re.IGNORECASE)     # not "upstream"


#: What the hub makes of the owner's own server's refusal; its reason stays there.
_REASON_WITHHELD = "custom_request_failed"


def refuses_streaming(exc: BaseException) -> bool:
    """Whether a server turned the request down because it was to be streamed (some do for
    requests with tools, some for ``stream_options``), or may have: the request can be asked whole."""
    if not isinstance(exc, httpx.HTTPStatusError) or exc.response.status_code not in _STREAM_REFUSED_STATUS:
        return False
    head = getattr(exc.response, "nerva_error_head", None)
    return isinstance(head, str) and (_STREAM_WORD.search(head) is not None or _REASON_WITHHELD in head)


__all__ = ["AnthropicTurn", "ChatTurn", "GeminiTurn", "LiveText", "StreamBroken", "read_turn", "reasoning_of",
           "refuses_streaming"]
