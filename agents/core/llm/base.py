"""
base.py — Abstract LLM backend interface with streaming support.
Supports LM Studio (OpenAI-compatible API) and Ollama.
"""

import asyncio
import copy
import inspect
import json
import logging
import re
import time
from abc import ABC, abstractmethod
from typing import Any, Callable

import httpx

from ..failure_surface import IDLE_STEPS, OVERFLOW_STEPS, steps
from .auxiliary_recovery import (
    may_repair_output_cap,
    may_repair_temperature,
    no_parameter_repair,
    note_output_cap_rejection,
    omit_rejected_temperature,
    rejects_temperature,
    remember_temperature_rejection,
)
from .egress import llm_async_client
from .empty_replies import note_finish
from .host_protocol import HostProtocolRefused
from .physical_local import ollama_wire_model, physical_local_ollama
from .provider_errors import (
    ProviderSaidNo,
    classify_failure,
    first_choice,
    note_provider_failure,
    raise_if_reported,
)
from .reasoning_effort import (
    LMSTUDIO_EFFORT_FIELD,
    ReasoningEffortRefused,
    forget_lmstudio_options,
    lmstudio_effort,
)
from .repetition_guard import RepetitionStreamGuard, is_repetition_dominated, is_truncated_finish
from .request_context import required_job_reasoning, selected_reasoning
from .tool_dialects import lmstudio_usage, ollama_messages, ollama_tool_calls, ollama_usage
from .tool_protocol import ToolSpec, ToolTurn, parse_openai_tool_calls
from .usage_context import report_text_usage

logger = logging.getLogger("jarvis.llm.base")


def _require_no_job_reasoning():
    # These local adapters have no verified per-model effort control. Refuse an
    # explicit scheduled pin before a generation request instead of ignoring it.
    if required_job_reasoning() is not None:
        raise ReasoningEffortRefused()


# ── Output-budget ("max tokens") resolution ───────────────────────────────────
# A single dial, not two. `max_tokens <= 0` (or falsy) means **auto**: let the
# model answer using its full loaded context — i.e. whatever you sized in LM
# Studio / Ollama — instead of a second, smaller Jarvis-side cap that silently
# truncates reasoning models mid-thought. Local servers express "use the whole
# context" natively (LM Studio: omit the field; Ollama: num_predict = -1). Cloud
# APIs can't — they require a concrete positive ceiling — so for them auto falls
# back to CLOUD_AUTO_MAX_TOKENS.
CLOUD_AUTO_MAX_TOKENS = 8192

LOCAL_SELECTION_UNAVAILABLE_REPLY = (
    "⚠️ No local language model is available. "
    "Start LM Studio or Ollama and try again."
)
BANK_FIGURES_LOCAL_REPLY = (
    "⚠️ Bank figures are answered by a model on this computer only, and none can take this turn. "
    "Start LM Studio or Ollama and ask Gecko, or turn on "
    "\"Let a cloud model read bank balances and spending\" in Settings, LLM."
)
BANK_FIGURES_ELSEWHERE_REPLY = (
    "⚠️ Bank figures are answered by a model on this computer only, and your model server is on another "
    "computer or behind a proxy. Start LM Studio or Ollama here, set its address in Settings, LLM, and restart "
    "Nerva, or turn on \"Let a cloud model read bank balances and spending\" there, which also lets the other "
    "computer answer."
)
BANK_FIGURES_REPLIES = (BANK_FIGURES_LOCAL_REPLY, BANK_FIGURES_ELSEWHERE_REPLY)
CLOUD_SELECTION_UNAVAILABLE_REPLY = (
    "⚠️ Athena requires a cloud route. "
    "Choose an available cloud provider or switch to Frigga for a local answer."
)


def is_auto_max_tokens(max_tokens: int) -> bool:
    """True when the caller wants the model's full context (auto), not a hard cap."""
    return not max_tokens or max_tokens <= 0


def cloud_cap(max_tokens: int) -> int:
    """Concrete output ceiling for cloud backends (auto -> CLOUD_AUTO_MAX_TOKENS)."""
    return max_tokens if (max_tokens and max_tokens > 0) else CLOUD_AUTO_MAX_TOKENS


# ── Graceful local-LLM-down (H23.12) ──────────────────────────────────────────
# A short *connect* budget makes a down/unreachable local server fail fast (~5s)
# instead of blocking on the long *read* budget that real generation needs — so
# the hub never hangs for minutes when LM Studio / Ollama is off. Mirrors the
# connect=5s default in core/http_client.py.
LOCAL_CONNECT_TIMEOUT = 5.0


def local_read_timeout(read: float) -> httpx.Timeout:
    """httpx timeout for a local backend: short connect, long read for generation."""
    return httpx.Timeout(connect=LOCAL_CONNECT_TIMEOUT, read=read, write=read, pool=10.0)


def turn_wait(client: httpx.AsyncClient) -> dict:
    """The ``timeout`` for one request of a turn that may last longer than *client* waits.

    H415 — a thinking model can be silent for minutes, and the turn's own limit
    (``agents.reasoning_timeout_seconds``) allows for that. A client that stops waiting sooner
    would end the answer before that limit, so the longer of the two applies. Empty when the
    client already waits long enough, and outside a turn."""
    from .turn_retry import turn_seconds_left

    remaining = turn_seconds_left()
    if remaining is None:
        return {}
    timeout = httpx.Timeout(client.timeout)
    if timeout.read is None or remaining <= timeout.read:
        return {}
    timeout.read = remaining       # this request only: the client serves other turns as well
    return {"timeout": timeout}


#: The provider ids a local backend's failure is noted under (the ids of their declarations).
_LOCAL_PROVIDER_IDS = {"LM Studio": "lm-studio", "Ollama": "ollama"}


def local_backend_degraded_reply(backend_name: str, server_hint: str, exc: Exception,
                                 model: str | None = None, *, response_started: bool = False) -> str:
    """Map a local-backend failure to a clean, user-facing degraded reply (H23.12).

    Never raises and never leaks the raw exception — which used to land verbatim in
    the chat bubble (``[LM Studio error: ...]``) and get persisted into conversation
    memory. The detail is logged for operators instead, and noted for the request
    (H681: provider, the model asked for, status and kind — never the server's text).
    """
    kind = classify_failure(exc)[1]
    retryable = not response_started and (
        isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout))
        or (isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code in (429, 500, 502, 503, 504))
    )
    note_provider_failure(_LOCAL_PROVIDER_IDS.get(backend_name, backend_name.lower()), model, exc,
                          retryable_local=retryable)
    if kind == "idle_timeout":
        logger.warning("%s stopped answering before it finished (%s)", backend_name, type(exc).__name__)
        return local_idle_reply(backend_name)
    if kind == "unreachable":
        logger.warning("%s unreachable — serving a degraded reply: %s", backend_name, exc)
        return (
            f"⚠️ I can't reach the local {backend_name} model right now. "
            f"Start {server_hint} and try again — Jarvis runs local-first, so it "
            "needs a local model server running."
        )
    detail = _server_error_detail(exc)
    logger.error(
        "%s request failed — serving a degraded reply: %s%s",
        backend_name, exc, f" | server said: {detail}" if detail else "",
    )
    if kind == "context_overflow":
        return (f"⚠️ The local {backend_name} model cannot read this much: the conversation is longer than its "
                f"context window. Try, in this order: {steps(LOCAL_OVERFLOW_STEPS)}")
    if backend_name == "Ollama" and is_tools_unsupported_error(exc):
        return OLLAMA_TOOLS_UNSUPPORTED_REPLY
    return (
        f"⚠️ The local {backend_name} model hit an error and couldn't answer. "
        f"Check the {backend_name} server and try again."
    )


#: H415 — a full context window, and what helps, the best first.
LOCAL_OVERFLOW_STEPS = (*OVERFLOW_STEPS[:2], "load the model with a larger context length")


def local_idle_reply(backend_name: str) -> str:
    """H415 — the server was reached and then went silent, or the connection ended, before the
    answer did. It is not a server that is down, and not a full context window."""
    return (f"⚠️ The local {backend_name} model stopped answering before it finished. The server was reached and "
            f"the wait for it ended; its context window is not the problem. Try, in this order: {steps(IDLE_STEPS)}")


# H631: Ollama refuses a /api/chat request carrying ``tools`` for a model whose template
# has no tool support — HTTP 400 {"error": "<model> does not support tools"}. With
# llm.tool_loop_enabled on, every turn on such a model fails this way, so the owner is
# told the cause and the two fixes instead of the generic "hit an error" bubble. Starts
# with "⚠️ The local " so it stays a degraded / backend-failure reply (H23.12, H681).
OLLAMA_TOOLS_UNSUPPORTED_REPLY = (
    "⚠️ The local Ollama model can't call tools. Pick a model whose `ollama show` "
    "lists tools, or turn the tool loop off: nerva config set llm.tool_loop_enabled false"
)
_TOOLS_UNSUPPORTED = re.compile(r"does\s+not\s+support\s+tools", re.IGNORECASE)


def is_tools_unsupported_error(exc: BaseException) -> bool:
    """True for Ollama's 400 "<model> does not support tools"."""
    response = getattr(exc, "response", None)
    if response is None or getattr(response, "status_code", None) != 400:
        return False
    try:
        return bool(_TOOLS_UNSUPPORTED.search(response.text or ""))
    except Exception:
        return False


def _server_error_detail(exc: Exception, limit: int = 300) -> str:
    """Best-effort extraction of a reachable-but-rejecting server's own error text.

    ``resp.raise_for_status()`` raises ``httpx.HTTPStatusError`` whose default
    str() is just "Client error '400 Bad Request' for url ..." — it drops the
    response body, which is usually the ONLY place a local model server explains
    *why* (bad sampler params, context overflow, template mismatch, ...). That
    detail is the server's own diagnostic text, not caller input — safe to log.
    Never raises; returns "" if there's nothing to extract.
    """
    response = getattr(exc, "response", None)
    if response is None:
        return ""
    try:
        body = response.text
    except Exception:
        return ""
    return body.strip()[:limit]


# LM Studio's reply when the requested model was unloaded out from under a
# request: HTTP 400 with {"error": "Model unloaded by user or API request."}.
_MODEL_UNLOADED = re.compile(r"model\s+unloaded", re.IGNORECASE)


def is_model_unloaded_error(exc: BaseException) -> bool:
    """True for LM Studio's "model unloaded" 400 — a recoverable condition.

    Unloading a model (from the LM Studio UI, or via its API) makes exactly one
    in-flight or next request fail; LM Studio then JIT-loads the model named in
    the following request. Observed in a real session: the owner sent a message
    seconds after a model swap, the 400 was swallowed by the blanket
    ``except Exception`` below, and a degraded "check the server" bubble was
    served for a condition that a single retry clears.
    """
    response = getattr(exc, "response", None)
    if response is None or getattr(response, "status_code", None) != 400:
        return False
    try:
        return bool(_MODEL_UNLOADED.search(response.text or ""))
    except Exception:
        # A streaming response whose body was never read cannot be inspected.
        return False


# Hermes absorption 5c: what the owner sees when a reasoning model hit
# max_tokens while still thinking and never wrote a visible answer. Starts with
# "⚠️" on purpose: that is the H23.12 degraded-reply contract, so the text is
# scored as a failed generation — no learning review is spawned, the living-
# memory reward is zero, the interaction counts as failed — and is never read
# back as an answer the model gave.
THINKING_EXHAUSTED_REPLY = (
    "⚠️ The model spent its whole answer budget thinking and produced no visible "
    "answer. Ask again more narrowly, or raise llm.max_tokens (or load a "
    "larger-context model)."
)
#: H394 — the answer to a message a cloud provider refused for what it says, when it wrote
#: nothing itself. The provider's reason is not repeated: it can quote the message.
CONTENT_REFUSED_REPLY = (
    "⚠️ The model's provider declined to answer this message because of its content rules. "
    "Say it another way, or choose another model."
)
#: How the dialects spell a reply that ended because of its content.
REFUSED_FINISHES = frozenset({"content_filter", "refusal", "SAFETY", "RECITATION", "BLOCKLIST",
                              "PROHIBITED_CONTENT", "SPII", "IMAGE_SAFETY"})
NO_VISIBLE_ANSWER_REPLY = (
    "⚠️ The model finished without a visible answer. Ask again more narrowly."
)
#: H392 — the output limit was reached and there is nothing to show: no words, no sign of
#: thinking either, or only a text that repeated itself. Sending the same message again would
#: spend the same budget on the same nothing.
OUTPUT_LIMIT_REPLY = (
    "⚠️ The model reached its output limit without an answer to show. Ask again more narrowly, "
    "or raise llm.max_tokens (or load a larger-context model)."
)


#: A compatible backend's failure marker: this, the profile id that was called, then ``]``.
ENDPOINT_FAILURE_PREFIX = "[Endpoint error: "

#: H076, H260 — how every refusal opens that is given instead of asking a model: the model set
#: for the turn cannot answer, or the agent it names is turned off.
NOTHING_SENT_PREFIX = "⚠️ Nothing was sent:"

#: H681 — the exact replies a backend answers a failed call with. ``is_degraded_reply``
#: reads any text opening with "[" or "⚠️" as degraded, which is right for scoring a
#: generation but wrong for a caller that must tell a failed call from an answer that
#: happens to be a JSON array or a "[1]" list: that caller asks here.
BACKEND_FAILURE_PREFIXES = (
    CLOUD_SELECTION_UNAVAILABLE_REPLY,
    NOTHING_SENT_PREFIX,
    *BANK_FIGURES_REPLIES,
    "⚠️ No local language model is available.",
    "⚠️ I can't reach the local ",
    "⚠️ The local ",
    "⚠️ The model spent its whole answer budget thinking",
    "⚠️ The model finished without a visible answer", CONTENT_REFUSED_REPLY, OUTPUT_LIMIT_REPLY,
    "⚠️ The committee moa:",                          # moa.UNANSWERED_PREFIX (H375)
    "[Claude API error", "[Claude API stream error", "[OpenRouter error]", "[Gemini error",
    "[OpenAI Responses error", "[xAI Responses error", "[VLM error]", ENDPOINT_FAILURE_PREFIX,
)
_NO_BACKEND_MARKER = re.compile(r"\[[^\]\n]{1,80} no LLM backend\]")


def is_backend_failure_reply(text: object) -> bool:
    """True only for the fixed replies a backend gives for a failed call (H681)."""
    return isinstance(text, str) and (text.startswith(BACKEND_FAILURE_PREFIXES)
                                      or _NO_BACKEND_MARKER.fullmatch(text.strip()) is not None)


def is_unreached_reply(text: str) -> bool:
    """Of the failure replies above, one that says that no model server was reached."""
    return (text.startswith((NOTHING_SENT_PREFIX, "⚠️ No local language model is available.", "⚠️ I can't reach the local "))
            or _NO_BACKEND_MARKER.fullmatch(text.strip()) is not None)


def is_worked_out_reply(text: str) -> bool:
    """Of the failure replies above, one that the same request would very likely get again: the model
    used its answer up, went silent, or cannot read this much. A server's error is not one."""
    return text in (THINKING_EXHAUSTED_REPLY, NO_VISIBLE_ANSWER_REPLY, OUTPUT_LIMIT_REPLY) or (
        text.startswith("⚠️ The local ") and ("stopped answering before it finished" in text or "cannot read this much" in text))


def is_degraded_reply(text: object) -> bool:
    """True if *text* is a backend failure/degraded reply, not a real answer.

    Covers the clean local degraded message (H23.12, ``⚠️`` prefix) and the legacy
    bracketed ``[backend error: …]`` strings still emitted by the cloud backends —
    so callers like ``warm_up`` detect a failed generation either way.
    """
    return isinstance(text, str) and text.startswith(("⚠️", "["))


# ── OpenAI-style chat message assembly ────────────────────────────────────────

def _chat_messages(system: str, prompt: str) -> list:
    """Build the OpenAI-style messages array, omitting an empty system turn.

    A ``{"role": "system", "content": ""}`` entry is not harmless: some models'
    chat templates reject an empty (or unexpected) system turn with a 400 while
    ``/v1/models`` stays reachable — real-world 2026-07-08, a minimax model on
    LM Studio 400'd chat completions, and the warm-up path always sends an empty
    system. Only include the system turn when it actually carries text.
    """
    messages = []
    if system and system.strip():
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})
    return messages


# ── Response filters ──────────────────────────────────────────────────────────

_THINKING_HEADING = re.compile(
    r"(?:Here['\u2019]s a thinking process[^\r\n]*|"
    r"\*{2}Thinking(?: process)?(?:\.{3}|…|[:.])?\*{2}|"
    r"Thinking(?: process)?(?:\.{3}|…|[:.])?)",
    re.IGNORECASE,
)
_THINKING_END = re.compile(r"\r?\n\r?\n(?=[A-Z\u0102\u00ce\u0218\u021a\u00c2])")


class _ThinkingProseFilter:
    """Withhold an explicit leading thinking section until its answer begins."""

    def __init__(self):
        self._state = "start"
        self._pending = ""

    def feed(self, chunk: str) -> str:
        if self._state == "done":
            return chunk
        self._pending += chunk
        if self._state == "start":
            line_start = len(self._pending) - len(self._pending.lstrip(" \t\r\n"))
            newline = self._pending.find("\n", line_start)
            if newline < 0:
                prefix = self._pending.lstrip().casefold()
                candidates = ("here's a thinking process", "here’s a thinking process",
                              "**thinking", "**thinking process", "thinking", "thinking process")
                if prefix and not any(
                    p.startswith(prefix) or (prefix.startswith(p)
                                             and (len(prefix) == len(p)
                                                  or p.startswith("here")
                                                  or prefix[len(p)] in ":.*…"))
                    for p in candidates
                ):
                    self._state = "done"
                    result, self._pending = self._pending, ""
                    return result
                return ""
            if not _THINKING_HEADING.fullmatch(self._pending[line_start:newline].strip()):
                self._state = "done"
                result, self._pending = self._pending, ""
                return result
            self._state = "hide"
            self._pending = "\n" + self._pending[newline + 1:]
        end = _THINKING_END.search(self._pending)
        if end:
            self._state = "done"
            result, self._pending = self._pending[end.end():], ""
            return result
        self._pending = self._pending[-4:]
        return ""

    def flush(self) -> str:
        if (self._state == "start"
                and (self._pending.strip().casefold() in {"thinking", "thinking process"}
                     or not _THINKING_HEADING.fullmatch(self._pending.strip()))):
            result, self._pending = self._pending, ""
            return result
        return ""


def strip_thinking(text: str) -> str:
    """Remove chain-of-thought reasoning from a complete LLM response.

    Handles formats emitted by thinking-capable models (qwen3, deepseek-r1,
    gemma, etc.):
      1a. <think>...</think> XML-style tags (closed)
      1b. <think> with no closing tag — reasoning that never reached an answer
          (e.g. generation truncated at max_tokens mid-thought). Drop to end.
      2. Explicit leading thinking-process prose blocks
      3. Leading numbered plans followed by an explicit final answer
    """
    if not text:
        return text

    # 1a. Closed <think>…</think> blocks
    cleaned = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL | re.IGNORECASE)

    # 1b. Unterminated <think> (no closing tag): the model was still reasoning
    # when the stream ended/was truncated, so everything from the tag onward is
    # chain-of-thought, not an answer. Without this, a truncated think block
    # leaks verbatim because the closed-tag regex above never matches it.
    cleaned = re.sub(r"<think>.*\Z", "", cleaned, flags=re.DOTALL | re.IGNORECASE)

    # 2. Explicit leading thinking-process narrative blocks
    prose = _ThinkingProseFilter()
    cleaned = prose.feed(cleaned) + prose.flush()

    # 3. Leading numbered plans with an explicit final-answer delimiter.
    # Each step line is newline-bounded ([ \t] then [^\n]*) so the pattern stays
    # linear — the old `\d+\.\s+.+` let `\s+` span newlines and overlap `.+`,
    # which CodeQL flagged as a super-linear (ReDoS-prone) regex (#1).
    cleaned = re.sub(
        r"\A(?:\d+\.[ \t][^\n]*\n)+\n(?=Final answer[:.])",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )

    return cleaned.strip()


# ── Real-time streaming filter ────────────────────────────────────────────────

class ThinkingStreamFilter:
    """Filters <think>...</think> blocks from a streamed sequence of chunks.

    Feed chunks one by one via .feed(chunk); each call returns the text that
    is safe to emit right now (may be empty if we are inside a think block).
    Call .flush() at the end of the stream to get any remaining buffered text.
    The tags count in capitals too, as in ``strip_thinking``.
    """

    _OPEN_TAG = "<think>"
    _CLOSE_TAG = "</think>"
    _OPEN = re.compile(_OPEN_TAG, re.IGNORECASE)
    _CLOSE = re.compile(_CLOSE_TAG, re.IGNORECASE)

    def __init__(self):
        self._in_think: bool = False
        self._buf: str = ""
        self._prose = _ThinkingProseFilter()

    def feed(self, chunk: str) -> str:
        self._buf += chunk
        out_parts = []

        while self._buf:
            if self._in_think:
                end = self._CLOSE.search(self._buf)
                if end:
                    self._in_think = False
                    self._buf = self._buf[end.end():]
                else:
                    # Still inside thinking — discard all but a tail guard
                    # (keep enough chars to detect a split </think> tag)
                    guard = len(self._CLOSE_TAG) - 1
                    self._buf = self._buf[-guard:] if len(self._buf) > guard else self._buf
                    break
            else:
                start = self._OPEN.search(self._buf)
                if start:
                    # Emit everything before <think>
                    if start.start() > 0:
                        out_parts.append(self._buf[:start.start()])
                    self._in_think = True
                    self._buf = self._buf[start.end():]
                else:
                    # No opening tag yet — emit safely (keep back an end that may
                    # be the first part of a <think> split across chunks, and only
                    # that: a stream that breaks off has shown what was written)
                    held = next((size for size in range(len(self._OPEN_TAG) - 1, 0, -1)
                                 if self._buf[-size:].lower() == self._OPEN_TAG[:size]), 0)
                    safe_len = len(self._buf) - held
                    if safe_len > 0:
                        out_parts.append(self._buf[:safe_len])
                        self._buf = self._buf[safe_len:]
                    break

        return self._prose.feed("".join(out_parts))

    def waiting(self) -> str:
        """What :meth:`flush` would return, left where it is: the end of a text that may still become a tag."""
        return copy.deepcopy(self).flush()

    def flush(self) -> str:
        """Return any remaining buffer after stream ends (skip if in think block)."""
        if self._in_think:
            return ""
        remainder = self._buf
        self._buf = ""
        return self._prose.feed(remainder) + self._prose.flush()


# ── Async-safe token emitter ──────────────────────────────────────────────────

async def _emit(on_token: Callable, text: str) -> None:
    """Call on_token whether it is a coroutine function or a plain callable."""
    if not text:
        return
    if inspect.iscoroutinefunction(on_token):
        await on_token(text)
    else:
        on_token(text)


# ── Abstract base ─────────────────────────────────────────────────────────────

#: H440 — a server that does not take a JSON schema says so: a malformed-request status
#: (never a transient or server error) whose body names the feature it rejects. The status
#: alone is not enough — LM Studio answers 400 "No models loaded" at boot, and taking that
#: for a refusal would switch strict titles off.
#:
#: Third review: the body must name the request *field* — ``response_format``,
#: ``json_schema`` (or "JSON schema"), or Ollama's ``format`` written as a field: quoted, or
#: the last step of a dotted path (``GenerateRequest.format``). The bare words "format" and
#: "schema" are everywhere in unrelated errors ("unsupported chat format", "GGUF format
#: v1", "Unsupported image format", "database schema migration in progress") and each of
#: those used to switch the schema off. When in doubt it is not a refusal: a refusal that
#: goes unrecognised costs that session its model title (it keeps its first words); a
#: false one costs every later session the constraint that stops a model answering the
#: message instead of naming it.
_SCHEMA_REFUSAL_STATUS = frozenset({400, 415, 422, 501})
_SCHEMA_REFUSAL_RE = re.compile(
    r"response_format"
    r"|json[ _-]?schema"
    r"|[\"'`]format\\?[\"'`]"                  # "format", 'format', `format` (also JSON-escaped)
    r"|\b[a-z_][a-z0-9_]*\.format\b(?![.(\w])",   # GenerateRequest.format — a field path
    re.IGNORECASE)
_SCHEMA_REFUSAL_BODY_CHARS = 4096
#: A remembered refusal is believed this long, then the schema is offered once more: a
#: misread heals by itself, and so does a server upgraded in place.
SCHEMA_REFUSAL_TTL_S = 3600.0
_SCHEMA_REFUSALS_KEPT = 64


def _schema_clock() -> float:
    return time.monotonic()


class JsonSchemaRejected(RuntimeError):
    """H440 — the local server refused a request because of its JSON schema (an older
    Ollama, an LM Studio engine without structured output). Nothing was generated. The
    backend remembers the refusal for that model on that server address
    (``json_schema_refused``); the caller may ask again in free text."""

    json_schema_unsupported = True


def _schema_refused(backend, model, json_schema, exc: Exception) -> bool:
    """Whether ``exc`` is the server refusing ``json_schema``; if so the backend remembers
    it for ``model``. Any other failure of a schema call is an ordinary failure."""
    if json_schema is None or not isinstance(exc, httpx.HTTPStatusError):
        return False
    if exc.response.status_code not in _SCHEMA_REFUSAL_STATUS:
        return False
    try:
        body = (exc.response.text or "")[:_SCHEMA_REFUSAL_BODY_CHARS].lower()
    except Exception:
        return False
    if not _SCHEMA_REFUSAL_RE.search(body):
        return False
    backend._note_schema_refusal(model)
    logger.info("%s refused a JSON schema for model %r (HTTP %s); asking it in free text from now on",
                type(backend).__name__, model, exc.response.status_code)
    return True


class LLMBackend(ABC):
    supports_tools = False
    #: H362 — whether ``generate_tool_turn`` takes ``on_token`` and hands it the visible words
    #: of the turn as the model writes them. The returned turn is the same either way.
    streams_tool_turns = False
    #: H297 — whether a tool message's ``images`` reach the model as images. Off by
    #: default: the tool loop strips them and the model reads their descriptors.
    #: Only the Anthropic backend declares it today; the OpenAI-compatible routes
    #: (local models, OpenRouter, DeepInfra) and Gemini read descriptors. A backend
    #: that declares it marks a request the provider refused as invalid (HTTP 400/413,
    #: never a transient 429/5xx/timeout) with ``PROVIDER_REJECTED_FINISH`` so the loop
    #: can detach the images and resend once.
    supports_tool_result_images = False
    #: H440 — whether ``generate(json_schema=…)`` constrains the answer to that JSON
    #: schema. Only the local backends declare it (LM Studio ``response_format``, Ollama
    #: ``format``); a caller passes ``json_schema`` only to a backend that does.
    supports_json_schema = False
    #: H440 review — each (model, server address) this backend saw refuse a schema, and
    #: when. Third review: one entry per pair (a single slot made two refusing models
    #: push each other out and probe the server on every title), each forgotten after
    #: ``SCHEMA_REFUSAL_TTL_S``.
    _schema_refusals: dict[tuple[str, str], float] | None = None

    def _schema_refusal_key(self, model: str) -> tuple[str, str]:
        return (str(model), str(getattr(self, "base_url", "")))

    def _note_schema_refusal(self, model: str) -> None:
        noted = dict(self._schema_refusals or {})
        noted.pop(self._schema_refusal_key(model), None)
        noted[self._schema_refusal_key(model)] = _schema_clock()
        while len(noted) > _SCHEMA_REFUSALS_KEPT:
            noted.pop(next(iter(noted)))            # the oldest note
        self._schema_refusals = noted

    def json_schema_refused(self, model: str) -> bool:
        """Whether this server refused a JSON schema for ``model`` within the last
        ``SCHEMA_REFUSAL_TTL_S``. Keyed by the model and the server address, so the schema
        is tried again once either changes (another model loaded, the backend pointed
        elsewhere) — and once the note is an hour old, whatever it was."""
        noted = (self._schema_refusals or {}).get(self._schema_refusal_key(model))
        return noted is not None and 0 <= _schema_clock() - noted < SCHEMA_REFUSAL_TTL_S

    @abstractmethod
    async def generate(
        self, model: str, prompt: str, system: str = "",
        max_tokens: int = 1024, temperature: float = 0.7
    ) -> str:
        ...

    async def generate_tool_turn(
        self,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[ToolSpec],
        max_tokens: int = 1024,
        temperature: float = 0.7,
    ) -> ToolTurn:
        """Fall back to text generation for backends without tool support."""
        system = "\n\n".join(
            message["content"]
            for message in messages
            if message.get("role") == "system"
            and isinstance(message.get("content"), str)
        )
        prompt = next(
            (
                message["content"]
                for message in reversed(messages)
                if message.get("role") in {"user", "tool"}
                and isinstance(message.get("content"), str)
            ),
            "",
        )
        content = await self.generate(
            model=model,
            prompt=prompt,
            system=system,
            max_tokens=max_tokens,
            temperature=temperature,
        )
        return ToolTurn(content=content)

    async def warm_up(self, model: str) -> bool:
        """Preload *model* with a minimal generation so the first real request
        doesn't pay the cold-load cost (model weights swapped into VRAM).

        Best-effort: returns True on a clean response, False on any failure, and
        never raises — warm-up must not break startup. Backends with a native
        preload path (e.g. Ollama) override this."""
        try:
            out = await self.generate(model, ".", max_tokens=1, temperature=0.0)
            # generate() reports failures as a degraded reply string, not an
            # exception (H23.12 ``⚠️ …`` or a legacy ``[backend error: …]``) —
            # treat those as a failed warm-up. One exception: a thinking model spends
            # the single token on reasoning and answers THINKING_EXHAUSTED_REPLY,
            # which proves the weights are resident — the whole point of the call.
            return out == THINKING_EXHAUSTED_REPLY or not is_degraded_reply(out)
        except Exception:
            return False

    @staticmethod
    def _finalize_stream(emitted: str, reasoning_full: str, finish, model: str) -> str:
        """Decide the value a streamed generation returns.

        `emitted` is the already-filtered text the user saw. Prefer it. If it is
        empty, the answer was either (a) placed entirely in reasoning_content by
        the model — surface it only when generation finished cleanly — or (b)
        truncated at max_tokens mid-thought (finish == "length"), in which case
        there is no answer, only chain-of-thought, and we must not leak it.

        Hermes absorption 5c: case (b) used to return "" whether or not the model
        had reasoned at all, and a blank bubble is indistinguishable from "the
        model said nothing". When there *is* reasoning behind the blank, the
        owner now gets ``THINKING_EXHAUSTED_REPLY`` — a degraded reply by the
        "⚠️" contract, so it is scored as a failed generation and never read
        back as an answer the model gave — and the reasoning
        itself still never leaves this function. A length finish with no
        reasoning at all still returns "" (nothing happened worth naming).
        """
        note_finish(finish)
        answer = strip_thinking(emitted)
        if answer:
            if finish == "length" and is_repetition_dominated(answer):
                # Degenerate repetition loop spent the whole output budget
                # echoing one fragment — delivering it floods the channel.
                logger.warning(
                    "Stream truncated at max_tokens with repetition-dominated "
                    "output (model=%s); dropping the fragment instead of "
                    "delivering the flood",
                    model,
                )
                return ""
            return answer
        if finish == "length":
            # FP: "max_tokens" is a context-size note; only the model name is logged, no secret.
            # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure
            logger.warning(
                "Stream truncated at max_tokens before an answer (model=%s); "
                "the model filled its context before answering — load a larger-context "
                "model in LM Studio (or, if llm.max_tokens is set to a manual cap, raise it)",
                model,
            )
            if strip_thinking(reasoning_full or "").strip():
                return THINKING_EXHAUSTED_REPLY
            return ""
        return strip_thinking(reasoning_full)

    @staticmethod
    def _finalize_cloud(text: str, finish: object = None, model: str = "", *, calls: bool = False) -> str:
        """Strip chain-of-thought from a cloud backend's final answer.

        Cloud APIs surface reasoning as structured fields this client never
        reads (Gemini ``thought`` parts, Claude ``thinking`` blocks), so inline
        ``<think>`` tags are not expected in the text field — this is
        defense-in-depth so a reasoning block that *does* land there can never
        leak. A no-op on error sentinels (``[… error: …]``) and plain answers.

        H393: when ``finish`` says the output cap was hit (any dialect's
        spelling — ``length`` / ``max_tokens`` / ``MAX_TOKENS``) and the text is
        repetition-dominated, the model spent its budget in a loop; drop the
        fragment like ``_finalize_stream`` does instead of delivering the flood.

        H392: when the cap was hit and no word was written, the budget went to reasoning the
        provider keeps to itself (or to an inline ``<think>`` block), and the reply says so as on
        the local wires. Not with ``calls``: a turn that asks for a tool needs no words. Text that
        is only white space is not reasoning; it stays blank and the turn names the limit.
        """
        note_finish(finish)
        answer = strip_thinking(text or "")
        if not answer and not calls and is_truncated_finish(finish) and (not text or text.strip()):
            logger.warning("Reply cut at the output limit before a visible answer (model=%s)", model)
            return THINKING_EXHAUSTED_REPLY
        return LLMBackend._drop_truncated_loop(answer, finish, model)

    @staticmethod
    def _shown(answer: str) -> str:
        """*answer* as the stream guard is told of it: with a fixed reply in its place, none of
        what the model wrote was kept."""
        return "" if answer in (THINKING_EXHAUSTED_REPLY, NO_VISIBLE_ANSWER_REPLY) else answer

    @staticmethod
    def _or_refused(answer: str, finish: object, provider: str, model: str, *, refused: object = None) -> str:
        """H394: *answer*, or the fixed reply when the provider declined the message for its
        content and wrote nothing. ``refused``: a dialect's own sign of it, next to *finish*."""
        if answer.strip() or not (refused or finish in REFUSED_FINISHES):
            return answer
        note_provider_failure(provider, model, kind="content_policy")
        return CONTENT_REFUSED_REPLY

    @staticmethod
    def _drop_truncated_loop(answer: str, finish: object = None, model: str = "") -> str:
        """H393: ``""`` when ``answer`` is a truncated repetition loop, else ``answer``.

        Shared by ``_finalize_cloud`` and every backend's tool turn: a reply cut
        at the output cap (``is_truncated_finish``) whose text is
        repetition-dominated is the model's loop, not an answer. A complete reply
        (any other finish, or none reported) is never touched.
        """
        if answer and is_truncated_finish(finish) and is_repetition_dominated(answer):
            logger.warning(
                "Reply truncated at max_tokens with repetition-dominated "
                "output (model=%s); dropping the fragment instead of "
                "delivering the flood",
                model,
            )
            return ""
        return answer

    async def generate_stream(
        self, model: str, prompt: str, system: str = "",
        max_tokens: int = 1024, temperature: float = 0.7,
        on_token: Callable[[str], None] = None,
        on_activity: Callable[[], None] | None = None,
    ) -> str:
        # Not streamed, so there is nothing to report as activity (``on_activity``,
        # H674) until the whole answer is in.
        full = await self.generate(model, prompt, system, max_tokens, temperature)
        if on_token:
            await _emit(on_token, full)
        return full


_INLINE_THINKING = re.compile(r"<think(?:ing)?>(.*?)(?:</think(?:ing)?>|\Z)", re.DOTALL | re.IGNORECASE)


def _note_thinking(reasoning: Any, content: Any = "") -> None:
    """H076: hand the model's reasoning to a turn whose owner asked to see it. It still
    never joins the reply, and any other turn drops it here."""
    from ..session_runtime import note_thinking

    inline = _INLINE_THINKING.findall(content) if isinstance(content, str) and "<think" in content.lower() else []
    note_thinking(reasoning if isinstance(reasoning, str) and reasoning.strip() else "\n".join(inline))


# ── LM Studio ─────────────────────────────────────────────────────────────────

def _finalize_lmstudio_message(
    message: dict[str, Any],
    finish_reason: Any,
    model: str,
) -> str:
    """Prefer visible content, then a cleanly finished reasoning-only answer.

    Hermes absorption 5c: a length finish with reasoning but no visible content
    returns ``THINKING_EXHAUSTED_REPLY`` instead of "" — a blank bubble cannot
    be told apart from "the model said nothing", while the named reply is a
    degraded reply by the "⚠️" contract and so is scored as a failed generation
    rather than read back as an answer the model gave.
    The reasoning text itself is still never returned on a length finish.
    """
    note_finish(finish_reason)
    answer = strip_thinking(message.get("content", "") or "")
    if answer:
        if finish_reason == "length" and is_repetition_dominated(answer):
            logger.warning(
                "LM Studio truncated at max_tokens with repetition-dominated "
                "output (model=%s); dropping the fragment instead of "
                "delivering the flood",
                model,
            )
            return ""
        return answer
    if finish_reason == "length":
        # FP: "max_tokens" is a context-size note; only the model name is logged, no secret.
        # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure
        logger.warning(
            "LM Studio truncated at max_tokens before an answer (model=%s); "
            "the model filled its context before answering — load a larger-context "
            "model in LM Studio (or, if llm.max_tokens is set to a manual cap, raise it)",
            model,
        )
        if strip_thinking(message.get("reasoning_content", "") or "").strip():
            return THINKING_EXHAUSTED_REPLY
        return ""
    return strip_thinking(message.get("reasoning_content", "") or "")


class LMStudioBackend(LLMBackend):
    """LM Studio local server (GPU-accelerated on Windows)."""

    supports_tools = True
    reasoning_effort = ""

    def __init__(self, base_url: str = "http://localhost:1234", *, trust_env: bool = True,
                 reasoning_effort: str = ""):
        self.base_url = base_url
        self.reasoning_effort = str(reasoning_effort or "")   # the owner's setting, for every request
        # H23.12: short connect / long read so a down server fails fast (no hang).
        self.client = llm_async_client("lm-studio", base_url=base_url, timeout=local_read_timeout(300.0),
                                       trust_env=trust_env)

    async def aclose(self):
        """Close the HTTP client's connection pool (BUG-7)."""
        await self.client.aclose()

    def _effort(self, model: str) -> dict:
        """H415 — the request's reasoning field, in the model's own words, or nothing.

        A scheduled job's pin is kept to or refused. So is an effort chosen for the message or
        the conversation, once the server has said what the model accepts. The owner's general
        setting is a wish: a model that cannot follow it is asked as before."""
        pinned = required_job_reasoning()
        chosen = selected_reasoning(None)
        value, reason = lmstudio_effort(self.base_url, model, pinned or chosen or self.reasoning_effort)
        if value is None and (pinned is not None or (chosen is not None and reason in ("below-minimum", "unsupported"))):
            raise ReasoningEffortRefused()
        return {LMSTUDIO_EFFORT_FIELD: value} if value is not None else {}

    def _without_refused_effort(self, payload: dict, exc: BaseException) -> dict | None:
        """The request without its effort when the server refused exactly that, else None. An
        effort that somebody chose is not dropped in silence."""
        if (LMSTUDIO_EFFORT_FIELD not in payload or not isinstance(exc, httpx.HTTPStatusError)
                or exc.response.status_code not in (400, 422)
                or LMSTUDIO_EFFORT_FIELD not in _server_error_detail(exc, 4096)):
            return None
        forget_lmstudio_options(self.base_url, payload.get("model"))   # until the list is read again
        if required_job_reasoning() is not None or selected_reasoning(None) is not None:
            raise ReasoningEffortRefused() from None
        return {key: value for key, value in payload.items() if key != LMSTUDIO_EFFORT_FIELD}

    async def _post_chat(self, payload: dict) -> httpx.Response:
        """POST with one unload and independent scoped temperature/cap rungs."""
        current = payload
        model = payload.get("model")
        if ("temperature" in payload and "tools" not in payload
                and payload.get("stream") is False
                and omit_rejected_temperature(self, model)):
            current = {key: value for key, value in payload.items() if key != "temperature"}
        auxiliary_recovery = may_repair_temperature(self, model)
        cap_recovery = may_repair_output_cap(self, model)
        unloaded_retried = False
        temperature_retried = False
        output_cap_retried = False
        for _ in range(2 + int(auxiliary_recovery) + int(cap_recovery and "max_tokens" in current)
                       + int(LMSTUDIO_EFFORT_FIELD in current)):
            required_job_reasoning()      # refuses once the job's scope has ended
            resp = await self.client.post("/v1/chat/completions", json=current, **turn_wait(self.client))
            try:
                resp.raise_for_status()
                if temperature_retried:
                    remember_temperature_rejection(self, model)
                return resp
            except httpx.HTTPStatusError as exc:
                if not unloaded_retried and is_model_unloaded_error(exc):
                    unloaded_retried = True
                    logger.info(
                        "LM Studio reported model %r unloaded — retrying once so it can "
                        "JIT-load rather than serving a degraded reply",
                        payload.get("model"),
                    )
                    current = dict(current)
                    continue
                if (not temperature_retried and "temperature" in current
                        and "tools" not in current
                        and may_repair_temperature(self, current.get("model"))
                        and rejects_temperature(exc)):
                    temperature_retried = True
                    current = {key: value for key, value in current.items() if key != "temperature"}
                    continue
                if (not output_cap_retried and "max_tokens" in current
                        and "tools" not in current
                        and note_output_cap_rejection(self, current.get("model"), exc)):
                    output_cap_retried = True
                    current = {key: value for key, value in current.items() if key != "max_tokens"}
                    continue
                if (plainer := self._without_refused_effort(current, exc)) is not None:
                    current = plainer
                    continue
                raise
        raise RuntimeError("local completion retry limit exceeded")

    supports_json_schema = True

    async def generate(
        self, model: str, prompt: str, system: str = "",
        max_tokens: int = 1024, temperature: float = 0.7,
        json_schema: dict | None = None,
    ) -> str:
        payload = {
            "model": model,
            "messages": _chat_messages(system, prompt),
            "temperature": temperature,
            "stream": False,
            **self._effort(model),
        }
        if json_schema is not None:     # H440: the answer is this JSON object, nothing else
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "response", "strict": True, "schema": json_schema}}
        # Auto (max_tokens <= 0): omit the cap so LM Studio answers up to the
        # loaded model's full context — the single dial sized in LM Studio.
        if not is_auto_max_tokens(max_tokens):
            payload["max_tokens"] = max_tokens
        try:
            resp = await self._post_chat(payload)
            data = resp.json()
            choice = first_choice(data)
            msg = choice.get("message", {})
            finish = choice.get("finish_reason")
            answer = _finalize_lmstudio_message(msg, finish, model)
            if answer != strip_thinking(msg.get("reasoning_content") or ""):   # not already the answer
                _note_thinking(msg.get("reasoning_content"), msg.get("content"))
            report_text_usage(lmstudio_usage(data))
            return answer
        except ReasoningEffortRefused:
            raise
        except Exception as e:
            if _schema_refused(self, model, json_schema, e):
                raise JsonSchemaRejected("LM Studio refused the JSON schema") from e
            return local_backend_degraded_reply("LM Studio", f"LM Studio ({self.base_url})", e, model=model)

    async def generate_tool_turn(
        self,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[ToolSpec],
        max_tokens: int = 1024,
        temperature: float = 0.7,
    ) -> ToolTurn:
        payload = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "stream": False,
            **self._effort(model),
        }
        if tools:       # H416: the last request of a stopped loop has none, and an empty list is refused by some
            payload["tools"] = [tool.as_openai() for tool in tools]
            payload["tool_choice"] = "auto"
        if not is_auto_max_tokens(max_tokens):
            payload["max_tokens"] = max_tokens
        try:
            with no_parameter_repair():        # H277: without its tool list this looks like a plain generation
                resp = await self._post_chat(payload)
            data = resp.json()
            choice = first_choice(data)
            message = choice.get("message", {})
            finish = choice.get("finish_reason")
            tool_calls = parse_openai_tool_calls(message.get("tool_calls", []) or [])
            _note_thinking(message.get("reasoning_content") if tool_calls or message.get("content") else "",
                           message.get("content"))
            content = (
                self._drop_truncated_loop(
                    strip_thinking(message.get("content", "") or ""), finish, model
                )
                if tool_calls
                else _finalize_lmstudio_message(message, finish, model)
            )
            return ToolTurn(
                content=content,
                tool_calls=tool_calls,
                finish_reason=finish,
                usage=lmstudio_usage(data),
            )
        except ReasoningEffortRefused:
            raise
        except Exception as e:
            return ToolTurn(
                content=local_backend_degraded_reply(
                    "LM Studio", f"LM Studio ({self.base_url})", e, model=model
                )
            )

    async def generate_stream(
        self, model: str, prompt: str, system: str = "",
        max_tokens: int = 1024, temperature: float = 0.7,
        on_token: Callable[[str], None] = None,
        on_activity: Callable[[], None] | None = None,
    ) -> str:
        payload = {
            "model": model,
            "messages": _chat_messages(system, prompt),
            "temperature": temperature,
            "stream": True,
            "stream_options": {"include_usage": True},
            **self._effort(model),
        }
        # Auto (max_tokens <= 0): omit the cap so LM Studio answers up to the
        # loaded model's full context — the single dial sized in LM Studio.
        if not is_auto_max_tokens(max_tokens):
            payload["max_tokens"] = max_tokens
        # Auxiliary parameter repair is permitted only for this exact task, backend
        # and model. All streams can recover from an unsupported usage request.
        auxiliary_recovery = may_repair_temperature(self, model)
        cap_recovery = may_repair_output_cap(self, model)
        if auxiliary_recovery and omit_rejected_temperature(self, model):
            payload = {key: value for key, value in payload.items() if key != "temperature"}
        unloaded_retried = False
        temperature_retried = False
        output_cap_retried = False
        for _ in range(3 + int(auxiliary_recovery) + int(cap_recovery and "max_tokens" in payload)
                       + int(LMSTUDIO_EFFORT_FIELD in payload)):
            required_job_reasoning()      # refuses once the job's scope has ended
            emitted = ""          # filtered text actually streamed to the user
            response_started = False
            reasoning_full = ""   # accumulated reasoning_content (never emitted live)
            content_full = ""     # unfiltered content, for the thinking inside it (H076)
            finish = None
            usage = None
            completed = False
            usage_failed = False
            stream_activity = False
            refused = False
            pending_status_error = None
            status_body_too_large = False
            response_cleanup_ok = False
            sf = ThinkingStreamFilter()
            rg = RepetitionStreamGuard()   # H393: never paint a loop live
            try:
                async with self.client.stream(
                    "POST", "/v1/chat/completions", json=payload, **turn_wait(self.client)
                ) as resp:
                    if resp.status_code >= 400:
                        # A streaming response arrives with its body unread, so the
                        # server's own explanation is invisible to both the unload
                        # check and `_server_error_detail`. Auxiliary classification
                        # only needs a small structured body; never buffer more.
                        if auxiliary_recovery:
                            body = bytearray()
                            async for chunk in resp.aiter_bytes(chunk_size=4097):
                                body.extend(chunk)
                                if len(body) > 4096:
                                    status_body_too_large = True
                                    break
                            if not status_body_too_large:
                                resp._content = bytes(body)
                        else:
                            await resp.aread()
                    if auxiliary_recovery and resp.status_code >= 400:
                        try:
                            resp.raise_for_status()
                        except httpx.HTTPStatusError as exc:
                            pending_status_error = exc
                    else:
                        resp.raise_for_status()
                    if pending_status_error is None:
                        response_started = True
                        async for line in resp.aiter_lines():
                            if auxiliary_recovery:
                                stream_activity = True
                            if line and on_activity is not None:
                                on_activity()     # H674: any chunk, reasoning included, is life
                            if line.startswith("data: "):
                                chunk = line[6:]
                                if chunk.strip() == "[DONE]":
                                    completed = True
                                    break
                                try:
                                    data = json.loads(chunk)
                                    if "error" in data or data.get("type") == "error":
                                        usage_failed = True
                                        if not emitted:
                                            raise_if_reported(data)
                                    if data.get("refusal"):
                                        refused = True
                                    if "usage" in data:
                                        usage = lmstudio_usage(data)
                                    choices = data.get("choices") or []
                                    if not choices:
                                        continue
                                    choice = choices[0]
                                    if choice.get("finish_reason"):
                                        finish = choice["finish_reason"]
                                    delta = choice.get("delta", {})
                                    if choice.get("refusal") or delta.get("refusal"):
                                        refused = True
                                    content = delta.get("content", "")
                                    reasoning = delta.get("reasoning_content", "")
                                    if content:
                                        content_full += content
                                        safe = sf.feed(content)
                                        if safe:
                                            emitted += safe
                                            if on_token:
                                                await _emit(on_token, rg.feed(safe))
                                    if reasoning:
                                        reasoning_full += reasoning
                                except json.JSONDecodeError:
                                    usage_failed = True
                                    continue
                response_cleanup_ok = True
                if pending_status_error is not None:
                    raise pending_status_error
                if (not (completed or finish) and not (emitted + sf.waiting()).strip()
                        and (reasoning_full + content_full).strip()):
                    # H415: the stream ended while the model was still thinking (a proxy closes
                    # a quiet connection this way), in a field of its own or inside its text.
                    raise ProviderSaidNo(kind="idle_timeout")
            except Exception as e:
                # Scoped auxiliary streams cannot replay any received frame,
                # including reasoning and malformed frames with no visible text.
                can_retry = not (stream_activity if auxiliary_recovery else emitted)
                if auxiliary_recovery:
                    can_retry = (can_retry and response_cleanup_ok
                                 and not status_body_too_large
                                 and may_repair_temperature(self, model))
                # Older compatible servers reject this optional field before generation.
                if (can_retry and "stream_options" in payload and isinstance(e, httpx.HTTPStatusError)
                        and e.response.status_code in (400, 422)
                        and re.search(r"\b(?:stream_options|include_usage)\b", _server_error_detail(e))):
                    payload = {k: v for k, v in payload.items() if k != "stream_options"}
                    continue
                if can_retry and not unloaded_retried and is_model_unloaded_error(e):
                    unloaded_retried = True
                    logger.info(
                        "LM Studio reported model %r unloaded before the stream "
                        "started — retrying once so it can JIT-load",
                        model,
                    )
                    continue
                if (auxiliary_recovery and can_retry and not temperature_retried
                        and "temperature" in payload
                        and may_repair_temperature(self, model)
                        and rejects_temperature(e)):
                    temperature_retried = True
                    payload = {key: value for key, value in payload.items()
                               if key != "temperature"}
                    continue
                if can_retry and (plainer := self._without_refused_effort(payload, e)) is not None:
                    payload = plainer
                    continue
                if (cap_recovery and can_retry and not output_cap_retried
                        and "max_tokens" in payload
                        and note_output_cap_rejection(self, model, e)):
                    output_cap_retried = True
                    payload = {key: value for key, value in payload.items()
                               if key != "max_tokens"}
                    continue
                err = local_backend_degraded_reply(
                    "LM Studio", f"LM Studio ({self.base_url})", e, model=model,
                    response_started=response_started,
                )
                if on_token:
                    await _emit(on_token, err)
                return err
            break

        # Flush any remaining buffered text (drops an unterminated think block)
        remainder = sf.flush()
        if remainder:
            emitted += remainder
            if on_token:
                await _emit(on_token, rg.feed(remainder))

        # Return what was actually streamed, not the raw buffer — otherwise a
        # truncated <think> / reasoning_content trace would overwrite the clean
        # bubble and poison conversation memory.
        answer = self._finalize_stream(emitted, reasoning_full, finish, model)
        _note_thinking(reasoning_full if emitted.strip() or finish == "length" else "", content_full)
        if on_token:   # H393: withheld text reaches the bubble iff the answer is kept
            await _emit(on_token, rg.release(self._shown(answer)))
        if (temperature_retried and completed and not usage_failed and not refused
                and finish == "stop" and answer.strip() and not is_degraded_reply(answer)):
            remember_temperature_rejection(self, model)
        if completed and not usage_failed:
            report_text_usage(usage if usage is not None else lmstudio_usage({}))
        return answer


# ── Ollama ────────────────────────────────────────────────────────────────────

class _OllamaReasoningExhausted(Exception):
    """A completed primary text request spent its budget before emitting an answer."""


class OllamaBackend(LLMBackend):
    """Ollama local server."""

    # Ollama calls tools over /api/chat with object arguments and no ids; the
    # translation lives in tool_dialects (Hermes absorption, wave 0.1).
    supports_tools = True

    @staticmethod
    def supports_no_think(metadata: object) -> bool:
        if not isinstance(metadata, dict):
            return False
        thinking = metadata.get("thinking")
        values = thinking.get("values") if isinstance(thinking, dict) else None
        return isinstance(values, list) and any(value is False for value in values)

    def _apply_no_think(self, payload: dict, model: str) -> None:
        from .request_context import ollama_no_think_bound

        if ollama_no_think_bound(self, ollama_wire_model(model)):
            payload["think"] = False

    def _primary_wait(self, model: str) -> dict:
        from .request_context import primary_ollama_deadline, primary_ollama_wall_seconds

        deadline = primary_ollama_deadline(self, model)
        if deadline is None:
            return turn_wait(self.client)
        remaining = deadline - asyncio.get_running_loop().time()
        wall_cap = primary_ollama_wall_seconds(self, model)
        if wall_cap is not None:
            remaining = min(remaining, float(wall_cap))
        timeout = httpx.Timeout(self.client.timeout)
        if timeout.read is None or remaining <= timeout.read:
            return {}
        # Only this request gets the longer read. The client also serves other turns.
        timeout.read = remaining
        return {"timeout": timeout}

    async def verified_no_think(self, wire_model, check, *, recovery=False):
        from .vision_capability import read_local_model_metadata

        client, endpoint, client_url = self.client, self.base_url, str(self.client.base_url)
        check()
        metadata = await read_local_model_metadata(self, wire_model, check=check)
        return (self.client is client and self.base_url == endpoint and str(client.base_url) == client_url
                and self.supports_no_think(metadata)
                and (not recovery or not (metadata.get("remote_model") or metadata.get("remote_host"))))

    async def recover_primary_text(self, wire_model, send, check, deadline, *, wall_seconds=None):
        from .data_handling import DataHandlingRefused
        from .direct_transport import require_direct_async_transport
        from .request_context import primary_ollama_bound, primary_ollama_request

        with primary_ollama_request(self, wire_model, no_think=False, deadline=deadline,
                                    wall_seconds=wall_seconds):
            try:
                return await send()
            except _OllamaReasoningExhausted:
                pass
            loop = asyncio.get_running_loop()
            if (deadline is not None and loop.time() >= deadline) or wire_model.endswith(":cloud"):
                return THINKING_EXHAUSTED_REPLY
            async with asyncio.timeout_at(deadline):
                if not await self.verified_no_think(wire_model, check, recovery=True):
                    return THINKING_EXHAUSTED_REPLY
                if not primary_ollama_bound(self, wire_model, no_think=False):
                    return THINKING_EXHAUSTED_REPLY
                client = self.client
                expected = client.build_request("POST", "/api/generate").url

                def same_request(request):
                    if (not primary_ollama_bound(self, wire_model, no_think=True)
                            or request.method != "POST" or request.url != expected):
                        raise DataHandlingRefused("Ollama recovery route changed")
                    require_direct_async_transport(client, request.url)
                    body = json.loads(request.content)
                    if body.get("model") != wire_model or body.get("think") is not False:
                        raise DataHandlingRefused("Ollama recovery request changed")

                with primary_ollama_request(self, wire_model, no_think=True, deadline=deadline,
                                            wall_seconds=wall_seconds):
                    return await send(request_check=same_request)

    def __init__(self, base_url: str = "http://localhost:11434", num_ctx: int = 0, *,
                 trust_env: bool = True):
        self.num_ctx = max(0, int(num_ctx or 0))
        self.reasoning_models: set[str] = set()
        self._context_windows: dict[str, int] = {}
        self.base_url = base_url
        # H23.12: short connect / long read so a down server fails fast (no hang).
        self.client = llm_async_client("ollama", base_url=base_url, timeout=local_read_timeout(120.0),
                                       trust_env=trust_env)

    def context_window(self, model: str) -> int | None:
        return self.num_ctx or self._context_windows.get(model)

    async def resolve_context_window(self, model: str) -> int | None:
        """Resolve num_ctx, never the model's architectural maximum."""
        if self.context_window(model):
            return self.context_window(model)
        try:
            response = await self.client.post("/api/show", json={"model": model})
            response.raise_for_status()
            parameters = response.json().get("parameters", "")
            for line in str(parameters).splitlines():
                parts = line.split()
                if len(parts) == 2 and parts[0] == "num_ctx":
                    size = int(parts[1])
                    if size > 0:
                        self._context_windows[model] = size
        except (ValueError, TypeError, AttributeError, httpx.HTTPError):
            pass
        except HostProtocolRefused as exc:
            # H368 — an ollama_url on a vendor host that mandates another protocol:
            # nothing left (the egress ledger holds the refusal); degrade like any
            # failed probe so compaction / route planning see "unknown", not a raise.
            logger.warning("Ollama context probe refused: %s", exc)
        return self.context_window(model)

    def _context_options(self, model: str) -> dict:
        size = self.context_window(model)
        return {"num_ctx": size} if size else {}

    async def aclose(self):
        """Close the HTTP client's connection pool (BUG-7)."""
        await self.client.aclose()

    @physical_local_ollama
    async def warm_up(self, model: str) -> bool:
        """Preload via Ollama's load path (empty prompt loads weights without
        generating) and pin the model resident with keep_alive=-1 so it doesn't
        unload between turns. Best-effort, never raises."""
        try:
            resp = await self.client.post("/api/generate", json={
                "model": ollama_wire_model(model),
                "prompt": "",
                "keep_alive": -1,
                "stream": False,
            })
            resp.raise_for_status()
            return True
        except Exception:
            return False

    supports_json_schema = True

    @physical_local_ollama
    async def generate(
        self, model: str, prompt: str, system: str = "",
        max_tokens: int = 1024, temperature: float = 0.7,
        json_schema: dict | None = None,
    ) -> str:
        _require_no_job_reasoning()
        payload = {
            "model": ollama_wire_model(model),
            "prompt": prompt,
            "system": system,
            "stream": False,
            "options": {
                **self._context_options(model),
                # Auto (max_tokens <= 0) -> -1: generate until the loaded model's
                # context is full (Ollama's "infinite"), matching the single dial.
                "num_predict": max_tokens if not is_auto_max_tokens(max_tokens) else -1,
                "temperature": temperature,
            },
        }
        if json_schema is not None:     # H440: Ollama's structured output
            payload["format"] = json_schema
        self._apply_no_think(payload, model)
        try:
            resp = await self.client.post("/api/generate", json=payload, **self._primary_wait(payload["model"]))
            resp.raise_for_status()
            data = resp.json()
            raw_answer = strip_thinking(data.get("response", "") or "")
            note_finish(data.get("done_reason"))
            _note_thinking(data.get("thinking"), data.get("response"))
            # H393: a truncated repetition loop degrades to no answer (like the
            # stream finalizer), not to the "context exhausted" reply below.
            answer = self._drop_truncated_loop(raw_answer, data.get("done_reason"), model)
            if not raw_answer and data.get("done_reason") == "length":
                logger.warning(
                    "Ollama truncated at num_predict before an answer (model=%s); "
                    "the model filled its context before answering — load a larger-context "
                "model in LM Studio (or, if llm.max_tokens is set to a manual cap, raise it)",
                    model,
                )
                # Match the stream's native/proxy fields without exposing reasoning
                # on a clean stop: Ollama's non-stream path never returned it.
                reasoning = data.get("thinking") or data.get("reasoning_content") or ""
                if isinstance(reasoning, str) and reasoning.strip():
                    report_text_usage(ollama_usage(data))
                    from .request_context import primary_ollama_bound
                    if (data.get("done") is True and "error" not in data and data.get("type") != "error"
                            and primary_ollama_bound(self, payload["model"], no_think=False)):
                        raise _OllamaReasoningExhausted()
                    return THINKING_EXHAUSTED_REPLY
            if (not raw_answer.strip() and data.get("done") is True
                    and data.get("done_reason") == "stop"
                    and isinstance(data.get("thinking"), str) and data["thinking"].strip()):
                answer = NO_VISIBLE_ANSWER_REPLY
            report_text_usage(ollama_usage(data))
            return answer
        except _OllamaReasoningExhausted:
            raise
        except Exception as e:
            if _schema_refused(self, model, json_schema, e):
                raise JsonSchemaRejected("Ollama refused the JSON schema") from e
            return local_backend_degraded_reply("Ollama", f"Ollama ({self.base_url})", e, model=model)

    @physical_local_ollama
    async def generate_tool_turn(
        self,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[ToolSpec],
        max_tokens: int = 1024,
        temperature: float = 0.7,
    ) -> ToolTurn:
        """One tool-enabled turn over /api/chat; calls cross `parse_openai_tool_calls`."""
        _require_no_job_reasoning()
        payload: dict[str, Any] = {
            "model": ollama_wire_model(model),
            "messages": ollama_messages(messages),
            "stream": False,
            "options": {
                **self._context_options(model),
                "num_predict": max_tokens if not is_auto_max_tokens(max_tokens) else -1,
                "temperature": temperature,
            },
        }
        if tools:
            payload["tools"] = [tool.as_openai() for tool in tools]
        self._apply_no_think(payload, model)
        try:
            resp = await self.client.post("/api/chat", json=payload, **turn_wait(self.client))
            resp.raise_for_status()
            data = resp.json()
            message = data.get("message") or {}
            raw_calls = message.get("tool_calls")
            tool_calls = (
                parse_openai_tool_calls(ollama_tool_calls(raw_calls)) if raw_calls else ()
            )
            finish = data.get("done_reason")
            raw_content = strip_thinking(message.get("content", "") or "")
            _note_thinking(message.get("thinking"), message.get("content"))
            content = self._drop_truncated_loop(raw_content, finish, model)   # H393
            if not raw_content and not tool_calls and finish == "length":
                logger.warning(
                    "Ollama truncated at num_predict before an answer (model=%s)", model
                )
                reasoning = message.get("thinking") or message.get("reasoning_content") or ""
                if strip_thinking(reasoning).strip():
                    content = THINKING_EXHAUSTED_REPLY
            if (not raw_content.strip() and not tool_calls and finish == "stop"
                    and data.get("done") is True
                    and isinstance(message.get("thinking"), str) and message["thinking"].strip()):
                content = NO_VISIBLE_ANSWER_REPLY
            return ToolTurn(content=content, tool_calls=tool_calls, finish_reason=finish,
                            usage=ollama_usage(data))
        except Exception as e:
            return ToolTurn(
                content=local_backend_degraded_reply("Ollama", f"Ollama ({self.base_url})", e, model=model)
            )

    @physical_local_ollama
    async def generate_stream(
        self, model: str, prompt: str, system: str = "",
        max_tokens: int = 1024, temperature: float = 0.7,
        on_token: Callable[[str], None] = None,
        on_activity: Callable[[], None] | None = None,
    ) -> str:
        _require_no_job_reasoning()
        payload = {
            "model": ollama_wire_model(model),
            "prompt": prompt,
            "system": system,
            "stream": True,
            "options": {
                **self._context_options(model),
                # Auto (max_tokens <= 0) -> -1: generate until the loaded model's
                # context is full (Ollama's "infinite"), matching the single dial.
                "num_predict": max_tokens if not is_auto_max_tokens(max_tokens) else -1,
                "temperature": temperature,
            },
        }
        self._apply_no_think(payload, model)
        emitted = ""
        reasoning_full = ""
        thinking_full = content_full = ""   # for a turn whose owner asked to see it (H076)
        finish = None
        usage = None
        usage_failed = False
        sf = ThinkingStreamFilter()
        rg = RepetitionStreamGuard()   # H393: never paint a loop live
        saw_native_thinking = False
        response_started = False
        try:
            async with self.client.stream(
                "POST", "/api/generate", json=payload, **self._primary_wait(payload["model"])
            ) as resp:
                resp.raise_for_status()
                response_started = True
                async for line in resp.aiter_lines():
                    if line.strip():
                        if on_activity is not None:
                            on_activity()     # H674: any chunk, thinking included, is life
                        try:
                            data = json.loads(line)
                            if "error" in data or data.get("type") == "error":
                                usage_failed = True
                                if not emitted:
                                    raise_if_reported(data)
                            content = data.get("response", "")
                            # Ollama's native field for chain-of-thought is "thinking";
                            # reasoning_content is the OpenAI-style spelling some
                            # proxies use. Reading both is what lets the exhausted-
                            # thinking guard fire on a real Ollama stream (5c).
                            native_thinking = data.get("thinking")
                            if isinstance(native_thinking, str) and native_thinking.strip():
                                saw_native_thinking = True
                                thinking_full += native_thinking
                            elif not saw_native_thinking:
                                reasoning_full += data.get("reasoning_content") or ""
                            if content:
                                content_full += content
                                safe = sf.feed(content)
                                if safe:
                                    emitted += safe
                                    if on_token:
                                        await _emit(on_token, rg.feed(safe))
                            if data.get("done") is True:
                                usage = ollama_usage(data)
                                finish = data.get("done_reason") or finish
                                break
                        except json.JSONDecodeError:
                            usage_failed = True
                            continue
            if (usage is None and not (emitted + sf.waiting()).strip()
                    and (thinking_full + reasoning_full + content_full).strip()):
                raise ProviderSaidNo(kind="idle_timeout")      # H415, as for LM Studio
        except Exception as e:
            err = local_backend_degraded_reply("Ollama", f"Ollama ({self.base_url})", e, model=model,
                                               response_started=response_started)
            if on_token:
                await _emit(on_token, err)
            return err

        remainder = sf.flush()
        if remainder:
            emitted += remainder
            if on_token:
                await _emit(on_token, rg.feed(remainder))

        # Ollama's native thinking is private. Some compatible proxies put
        # their completed answer in reasoning_content, which has a separate contract.
        _note_thinking(thinking_full, content_full)
        exhausted = finish == "length" and not emitted.strip() and (saw_native_thinking or bool(reasoning_full.strip()))
        note_finish(finish)
        no_visible = finish == "stop" and not emitted.strip() and saw_native_thinking and not usage_failed
        proxy_fallback = (not saw_native_thinking and finish == "stop" and not usage_failed
                          and payload.get("think") is not False)
        answer = (THINKING_EXHAUSTED_REPLY if exhausted else
                  NO_VISIBLE_ANSWER_REPLY if no_visible else
                  self._finalize_stream(emitted, reasoning_full if proxy_fallback else "", finish, model))
        if on_token:   # H393: withheld text reaches the bubble iff the answer is kept
            await _emit(on_token, rg.release(self._shown(answer)))
        if usage is not None and not usage_failed:
            report_text_usage(usage)
        from .request_context import primary_ollama_bound
        if exhausted and not usage_failed and primary_ollama_bound(self, payload["model"], no_think=False):
            raise _OllamaReasoningExhausted()
        return answer
