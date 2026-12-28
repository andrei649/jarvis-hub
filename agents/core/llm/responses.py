"""Opt-in API-key Responses backend, fixed to non-reasoning GPT-4.1 models."""

import asyncio
import json
from dataclasses import replace

import httpx

from . import cloud_ledger
from .base import LLMBackend, ThinkingStreamFilter, _emit, cloud_cap
from .egress import llm_async_client
from .provider_errors import ProviderSaidNo, note_provider_failure, read_error_head
from .provider_request import (
    apply_profile_request,
    compatible_parameters,
    prepare_profile_messages,
    profile_headers,
    profile_reasoning_config,
    require_profile_base,
    require_profile_kind,
)
from .providers import DEFAULT_REGISTRY
from .providers.admitted_profiles import (
    AdmittedProviderProfile,
    _PreparedProfile,
    prepare_admitted_profile,
)
from .providers.native_transport import AdmittedClientMixin, native_admitted_client, native_stream
from .repetition_guard import RepetitionStreamGuard
from .request_context import current_session, ensure_reasoning_active
from .responses_dialect import (
    MAX_BYTES,
    MAX_TEXT,
    ResponsesRefused,
    cut_short,
    encoded,
    input_items,
    parse_response,
    raise_reported,
)
from .responses_dialect import usage as responses_usage
from .tool_protocol import ToolTurn
from .tool_stream import LiveText, StreamBroken
from .usage_context import report_text_usage

ENDPOINT = "https://api.openai.com/v1/responses"
MODELS = frozenset(DEFAULT_REGISTRY.get("openai-responses").closed_models)
ERROR = "[OpenAI Responses error: request could not be completed]"
MAX_STREAM = 8 * 1024 * 1024
MAX_EVENT = 1024 * 1024
MAX_EVENTS = 10000
# A tool turn may be as large as in one piece (MAX_BYTES), and its arguments come a token per event.
MAX_TOOL_STREAM = 32 * 1024 * 1024
MAX_TOOL_EVENTS = 200_000
TIMEOUT = 120
#: H374: the HTTP status an error inside a stream stands for, by its code; any other is a broken answer.
STREAM_ERROR_STATUS = {"rate_limit_exceeded": 429, "insufficient_quota": 429, "server_error": 500,
                       "server_is_overloaded": 503, "overloaded": 503}


def _stream_error(event):
    """The provider's own error event as an exception, named as far as the event names it (H394)."""
    response = event.get("response")
    try:
        raise_reported(response)
        raise_reported({"error": event.get("error") or event} if event.get("type") == "error" else None)
        said = ResponsesRefused()
    except ProviderSaidNo as exc:
        said = exc
        if exc.kind:
            return exc
    for error in (event.get("error"), response.get("error") if isinstance(response, dict) else None, event):
        code = error.get("code") if isinstance(error, dict) else None
        if isinstance(code, str) and code in STREAM_ERROR_STATUS:
            return StreamBroken("the provider ended its answer with an error", status=STREAM_ERROR_STATUS[code],
                                text=getattr(said, "text", ""))
    return said


def _bill(response) -> None:
    """H370: a response is paid for also when this adapter then refuses to use it."""
    if isinstance(response, dict):
        cloud_ledger.settle(responses_usage(response.get("usage")))


class ResponsesBackend(AdmittedClientMixin, LLMBackend):
    supports_tools = True
    streams_tool_turns = True
    endpoint = ENDPOINT
    error = ERROR

    def _accept_completion(self):
        """Provider-specific lifetime check after transport close."""

    def _parse_response(self, value, model):
        return parse_response(value)

    def __init__(self, api_key, *, retention="in_memory", transport=None, profile=None, model=None,
                 auth_pool=None):
        if not isinstance(retention, str) or retention not in {"in_memory", "24h"}:
            raise ResponsesRefused()
        self.api_key = api_key
        self.auth_pool = auth_pool          # H372: a key OpenAI refuses is followed by the next
        self.retention = retention
        self.profile = profile or DEFAULT_REGISTRY.get("openai-responses")
        require_profile_kind(self.profile, "openai-responses", "responses")
        from .providers.selected_runtime import current_construction
        selected = current_construction()
        if selected is None:
            require_profile_base(self.profile, ENDPOINT.rsplit("/", 1)[0])
        self.endpoint = (str(self.profile.default_base_url).rstrip('/') + '/responses'
                         if selected is not None else ENDPOINT)
        if isinstance(self.profile, AdmittedProviderProfile):
            if (model not in (self.profile.fallback_models if selected is not None else MODELS)
                    or transport is not None and type(transport) is not httpx.MockTransport):
                raise ResponsesRefused()
            self.client = native_admitted_client(
                self.profile, api_key, model or self.profile.fallback_models[0],
                timeout=TIMEOUT, inner=transport)
        else:
            self.client = llm_async_client(
                "openai-responses", timeout=TIMEOUT, transport=transport,
                follow_redirects=False, trust_env=False)

    def context_window(self, model):
        return 1047576 if model in MODELS else None

    def _payload(self, model, messages, max_tokens, temperature, tools=(), *, profile=None):
        from .provider_replay import KEY

        profile = profile or self.profile
        allowed = self.profile.fallback_models if isinstance(self.profile, AdmittedProviderProfile) else MODELS
        if not isinstance(model, str) or model not in allowed:
            raise ResponsesRefused()
        if any(type(row) is dict and KEY in row for row in messages):
            raise ResponsesRefused()
        payload = {
            "model": model,

            "input": input_items(prepare_profile_messages(profile, messages)),

            "store": False,
            "max_output_tokens": min(cloud_cap(max_tokens), 32768),
            "temperature": temperature,
            "prompt_cache_retention": self.retention,
        }

        apply_profile_request(
            profile, payload, cap_key="max_output_tokens",
            context={"reasoning_config": profile_reasoning_config(profile, model)},
        )
        payload.update(compatible_parameters(profile, model, None))

        if tools:
            payload["tools"] = [
                {
                    "type": "function",
                    "name": t.name,
                    "description": t.description,
                    "parameters": t.input_schema,
                    "strict": False,
                }
                for t in tools
            ]
            payload["tool_choice"] = "auto"
        encoded(payload)
        return payload


    async def _prepared_payload(self, model, messages, max_tokens, temperature, tools=()):
        allowed = self.profile.fallback_models if isinstance(self.profile, AdmittedProviderProfile) else MODELS
        if not isinstance(model, str) or model not in allowed:
            raise ResponsesRefused()
        profile = await prepare_admitted_profile(
            self.profile, model=model, messages=messages,
            reasoning_config=profile_reasoning_config(self.profile, model),
            session_id=current_session() or None,
        )
        return self._payload(model, messages, max_tokens, temperature, tools,
                             profile=profile), profile

    def _headers(self, profile=None):
        return profile_headers(profile or self.profile, {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "Accept-Encoding": "identity",
        })

    def _pooled(self, payload):
        """The pool's keys for one request (``httpx`` auth), or None without a pool."""
        if self.auth_pool is None:
            return None
        from .key_pools import PoolAuth

        return PoolAuth(self.auth_pool, self.profile.id, affinity=current_session())

    async def _request(self, payload, *, profile=None):
        if isinstance(self.profile, AdmittedProviderProfile) and not isinstance(
                profile, _PreparedProfile):
            raise ResponsesRefused()
        async with asyncio.timeout(TIMEOUT):
            ensure_reasoning_active()
            async with native_stream(self.profile, profile, self.client,
                "POST", self.endpoint, headers=self._headers(profile), content=encoded(payload),
                auth=self._pooled(payload),
            ) as response:
                await read_error_head(response)
                response.raise_for_status()
                if response.headers.get("content-encoding", "identity") != "identity":
                    raise ResponsesRefused()
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(data) + len(chunk) > MAX_BYTES:
                        raise ResponsesRefused()
                    data.extend(chunk)
                answer = json.loads(data)
                _bill(answer)
                return self._parse_response(answer, payload["model"])

    async def generate(self, model, prompt, system="", max_tokens=1024, temperature=0.7):
        payload, profile = await self._prepared_payload(
            model,
            [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
            max_tokens,
            temperature,
        )
        try:
            turn = await self._request(payload, profile=profile)
            if turn.tool_calls:
                raise ResponsesRefused()
        except Exception as exc:
            note_provider_failure(self.profile.id, model, exc)
            return self.error
        report_text_usage(turn.usage)
        return self._finalize_cloud(turn.content, turn.finish_reason, model)

    async def generate_tool_turn(self, model, messages, tools, max_tokens=1024, temperature=0.7,
                                 on_token=None):
        payload, profile = await self._prepared_payload(
            model, messages, max_tokens, temperature, tools)
        live = LiveText(on_token) if on_token is not None else None
        try:
            if live is None:
                return self._worded(await self._request(payload, profile=profile), model)
            if isinstance(self.profile, AdmittedProviderProfile) and not isinstance(
                    profile, _PreparedProfile):
                raise ResponsesRefused()
            payload["stream"] = True
            _, turn, rest = await self._read_stream(
                payload, profile, live.feed, max_stream=MAX_TOOL_STREAM, max_event=MAX_BYTES,
                max_events=MAX_TOOL_EVENTS)
            self._accept_completion()
            if turn is None:
                raise ProviderSaidNo(kind="idle_timeout")      # it ended without its end
            if rest:
                raise ResponsesRefused()
        except Exception as exc:
            note_provider_failure(self.profile.id, model, exc)
            return ToolTurn(content=self.error)
        turn = self._worded(turn, model)
        await live.settle(turn.content)
        return turn

    def _worded(self, turn, model):
        """*turn* without inline reasoning, and with the fixed reply in place of a blank one that the
        output limit ended (H392)."""
        return replace(turn, content=self._finalize_cloud(
            turn.content, turn.finish_reason, model, calls=bool(turn.tool_calls)))

    async def _read_stream(self, payload, profile, say, *, max_stream, max_event, max_events):
        """One streamed answer: ``(its text, the completed turn or None, unread bytes)``. Each
        piece of text goes to *say* as it arrives. Raises on anything outside the dialect."""
        model = payload["model"]
        full, size, total, events = [], 0, 0, 0
        buffer = bytearray()
        terminal = None
        async with asyncio.timeout(TIMEOUT):
            ensure_reasoning_active()
            async with native_stream(self.profile, profile, self.client,
                "POST", self.endpoint, headers=self._headers(profile), content=encoded(payload),
                auth=self._pooled(payload),
            ) as response:
                if response.is_error:
                    await read_error_head(response)
                response.raise_for_status()
                if response.headers.get("content-encoding", "identity") != "identity":
                    raise ResponsesRefused()
                async for chunk in response.aiter_bytes():
                    total += len(chunk)
                    if total > max_stream:
                        raise ResponsesRefused()
                    buffer.extend(chunk)
                    # SSE permits CRLF; normalize only complete line endings.
                    while b"\n\n" in buffer or b"\r\n\r\n" in buffer:
                        candidates = [
                            (buffer.find(sep), sep)
                            for sep in (b"\n\n", b"\r\n\r\n")
                            if sep in buffer
                        ]
                        end, separator = min(candidates)
                        block = bytes(buffer[:end])
                        del buffer[: end + len(separator)]
                        events += 1
                        if len(block) > max_event or events > max_events:
                            raise ResponsesRefused()
                        lines = [
                            line[5:].lstrip(b" ")
                            for line in block.splitlines()
                            if line.startswith(b"data:")
                        ]
                        if not lines:
                            continue
                        event = json.loads(b"\n".join(lines))
                        if not isinstance(event, dict) or terminal is not None:
                            raise ResponsesRefused()
                        kind = event.get("type")
                        if kind in {"response.completed", "response.failed", "response.incomplete"}:
                            _bill(event.get("response"))
                        if kind in {"response.output_text.delta", "response.refusal.delta"}:
                            delta = event.get("delta")
                            if not isinstance(delta, str):
                                raise ResponsesRefused()
                            size += len(delta.encode("utf-8"))
                            if size > MAX_TEXT:
                                raise ResponsesRefused()
                            full.append(delta)
                            if say is not None:
                                await say(delta)
                        elif kind == "response.completed" or (
                                kind == "response.incomplete" and cut_short(event.get("response")) is not None):
                            terminal = self._parse_response(event.get("response"), model)
                            if terminal.content != "".join(full):
                                raise ResponsesRefused()
                        elif kind in {"error", "response.failed", "response.incomplete"}:
                            raise _stream_error(event)
                    if len(buffer) > max_event:
                        raise ResponsesRefused()
        return "".join(full), terminal, bool(buffer.strip())

    async def generate_stream(
        self, model, prompt, system="", max_tokens=1024, temperature=0.7, on_token=None
    ):
        payload, profile = await self._prepared_payload(
            model,
            [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
            max_tokens,
            temperature,
        )
        payload["stream"] = True
        visible = ThinkingStreamFilter()
        guard = RepetitionStreamGuard()   # H393: never paint a loop live

        async def say(delta):
            await _emit(on_token, guard.feed(visible.feed(delta)))

        try:
            full, terminal, rest = await self._read_stream(
                payload, profile, say if on_token else None, max_stream=MAX_STREAM, max_event=MAX_EVENT,
                max_events=MAX_EVENTS)
            if terminal is not None and terminal.tool_calls:
                raise ResponsesRefused()
            self._accept_completion()
        except Exception as exc:
            note_provider_failure(self.profile.id, model, exc)
            return self.error
        if terminal is None or rest:
            note_provider_failure(self.profile.id, model, kind="idle_timeout" if terminal is None else "error")
            return self.error
        # Accept only a bounded, fully closed stream; contradictory trailers and
        # close failures cannot publish usage for a rejected attempt.
        report_text_usage(terminal.usage)
        answer = self._finalize_cloud(full, terminal.finish_reason, model)
        if on_token:   # H393: withheld text reaches the bubble iff the answer is kept
            await _emit(on_token, guard.feed(visible.flush()))
            await _emit(on_token, guard.release(self._shown(answer)))
        return answer

    async def aclose(self):
        await self.client.aclose()
