"""Explicit DeepInfra chat-completions backend for the selected main route."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from contextvars import ContextVar
from typing import Any
from urllib.parse import urlsplit

import httpx

from ..log_safe import log_safe
from .base import (
    CONTENT_REFUSED_REPLY,
    LLMBackend,
    ThinkingStreamFilter,
    _emit,
    _note_thinking,
    cloud_cap,
)
from .data_handling import DataHandlingRefused
from .direct_transport import require_direct_async_transport
from .egress import llm_async_client
from .provider_errors import (
    ProviderSaidNo,
    declined,
    note_provider_failure,
    raise_for_stream_end,
    raise_if_reported,
    read_error_head,
)
from .provider_request import (
    apply_profile_request,
    compatible_parameters,
    prepare_profile_messages,
    profile_headers,
    profile_reasoning_config,
    profile_with_declarations,
    require_profile_kind,
)
from .providers import DEFAULT_REGISTRY
from .providers.admitted_profiles import AdmittedProviderProfile, prepare_admitted_profile
from .providers.native_transport import (
    AdmittedClientMixin,
    native_admitted_client,
    native_post,
    native_stream,
)
from .repetition_guard import RepetitionStreamGuard
from .request_context import (
    current_session,
    merge_extra_body,
    reconcile_payload,
)
from .tool_dialects import compatible_usage
from .tool_protocol import ToolSpec, ToolTurn, parse_openai_tool_calls
from .tool_stream import ChatTurn, LiveText, read_turn, reasoning_of
from .usage_context import report_text_usage
from .vision_deepinfra import DEEPINFRA_VISION_BASE
from .vision_openrouter import _validated_base

logger = logging.getLogger("jarvis.llm.deepinfra")
# Existing generic backend-failure marker; never return a vendor error body to chat.
_FAILURE = "[VLM error]"
_expected_request: ContextVar[dict | None] = ContextVar("deepinfra_main_request", default=None)


def validated_main_base(raw: str) -> str:
    """Accept only DeepInfra's known compatible chat base, then canonicalize it."""
    if not isinstance(raw, str):
        raise ValueError("invalid DeepInfra main destination")
    try:
        _base, local, origin = _validated_base(raw)
        parts = urlsplit(raw)
        if (local or origin != ("https", "api.deepinfra.com", 443)
                or parts.netloc.lower() not in {"api.deepinfra.com", "api.deepinfra.com:443"}
                or parts.path not in {"/v1/openai", "/v1/openai/"}):
            raise ValueError
    except ValueError:
        raise ValueError("invalid DeepInfra main destination") from None
    return DEEPINFRA_VISION_BASE


class DeepInfraBackend(AdmittedClientMixin, LLMBackend):
    """One physical DeepInfra identity; no OpenRouter routing object or key."""

    supports_tools = True
    streams_tool_turns = True

    def __init__(self, api_key: str, base_url: str = DEEPINFRA_VISION_BASE,
                 client=None, *, profile=None, model=None, reasoning_effort="", effort_declarations=None,
                 auth_pool=None) -> None:
        from .providers.selected_runtime import current_construction
        selected = current_construction()
        base = str(base_url).rstrip('/') if selected is not None else validated_main_base(base_url)
        if (not isinstance(api_key, str) or not api_key or len(api_key) > 4096
                or any(ord(char) < 33 or ord(char) > 126 for char in api_key)):
            raise ValueError("invalid DeepInfra main key")
        self.profile = (profile if isinstance(profile, AdmittedProviderProfile) else
                        profile_with_declarations(
                            profile or DEFAULT_REGISTRY.get("deepinfra"), effort_declarations))
        if isinstance(self.profile, AdmittedProviderProfile):
            require_profile_kind(self.profile, "deepinfra-chat", "chat_completions")
            if (str(self.profile.default_base_url).rstrip('/') if selected is not None
                    else validated_main_base(self.profile.default_base_url)) != base:
                raise ValueError("profile destination differs from DeepInfra adapter")
            if client is not None:
                raise ValueError("admitted DeepInfra client injection is unavailable")
        if auth_pool is not None and isinstance(self.profile, AdmittedProviderProfile):
            raise ValueError("a key pool is for a built-in provider only")
        self.api_key = api_key
        self.auth_pool = auth_pool          # H372: a key DeepInfra refuses is followed by the next
        self.base_url = base
        self.reasoning_effort = reasoning_effort
        self.client = (native_admitted_client(self.profile, api_key,
                       model or self.profile.fallback_models[0])
                       if isinstance(self.profile, AdmittedProviderProfile)
                       else client or llm_async_client(
                           "deepinfra", base_url=base, timeout=120.0, trust_env=False))
        if isinstance(self.client, httpx.AsyncClient):
            hooks = self.client.event_hooks["request"]
            if not hooks or not getattr(hooks[-1], "_nerva_egress_recorder", False):
                raise ValueError("DeepInfra main egress guard unavailable")
            hooks.insert(-1, self._check_request)
            if isinstance(self.profile, AdmittedProviderProfile):
                self._client._transport.seal_hooks()

    async def aclose(self) -> None:
        await self.client.aclose()

    async def _check_request(self, request: httpx.Request) -> None:
        expected = _expected_request.get()
        if expected is None:
            raise DataHandlingRefused("DeepInfra physical request is unbound")
        if not isinstance(self.profile, AdmittedProviderProfile):
            require_direct_async_transport(self.client, request.url)
        try:
            def unique_pairs(pairs):
                row = {}
                for key, value in pairs:
                    if key in row:
                        raise ValueError("duplicate DeepInfra request field")
                    row[key] = value
                return row

            body = json.loads(request.content, object_pairs_hook=unique_pairs)
        except (ValueError, httpx.RequestNotRead):
            body = None
        if (request.method != "POST" or str(request.url) != expected["url"]
                or request.headers.get("Authorization") != expected["authorization"]
                or request.headers.get("Cookie") or request.headers.get("Proxy-Authorization")
                or body != expected["body"] or not isinstance(body, dict)
                or "provider" in body):
            raise DataHandlingRefused("DeepInfra physical request changed")


    def _pooled(self, expected: dict):
        """The pool's keys for one request; the physical check expects each send's own key."""
        if self.auth_pool is None:
            return None
        from .key_pools import PoolAuth

        return PoolAuth(self.auth_pool, "deepinfra", affinity=current_session(),
                        on_key=lambda header: expected.update(authorization=header))

    def _shape(self, payload: dict, *, profile=None) -> dict:
        profile = profile or self.profile
        payload["messages"] = prepare_profile_messages(profile, payload["messages"])
        reasoning_config = profile_reasoning_config(
            profile, payload["model"], self.reasoning_effort,
            supports_wire="reasoning-effort" in profile.capabilities)
        apply_profile_request(profile, payload,
                              context={"reasoning_config": reasoning_config})
        payload.update(compatible_parameters(profile, payload["model"], self.reasoning_effort))

        merge_extra_body(payload)
        reconcile_payload(payload)
        # DeepInfra's compatible schema has no OpenRouter upstream-provider object.
        if "provider" in payload:
            raise ValueError("foreign provider routing is not supported")
        return payload

    async def _prepared_profile(self, payload: dict):
        config = profile_reasoning_config(
            self.profile, payload["model"], self.reasoning_effort,
            supports_wire="reasoning-effort" in self.profile.capabilities)
        return await prepare_admitted_profile(
            self.profile, model=payload["model"], messages=payload["messages"],
            reasoning_config=config, session_id=current_session() or None,
        )

    async def _send(self, payload: dict, live: LiveText | None = None) -> dict:
        url = (self.base_url if isinstance(self.profile, AdmittedProviderProfile)
               else validated_main_base(self.base_url)) + "/chat/completions"
        if not isinstance(self.profile, AdmittedProviderProfile):
            require_direct_async_transport(self.client, url)
        hooks = self.client.event_hooks["request"]
        if (len(hooks) < 2 or hooks[-2] != self._check_request
                or not getattr(hooks[-1], "_nerva_egress_recorder", False)):
            raise DataHandlingRefused("DeepInfra physical guard changed")
        profile = await self._prepared_profile(payload)
        shaped = self._shape(payload, profile=profile)
        expected = {"url": url, "authorization": f"Bearer {self.api_key}",
                    "body": json.loads(json.dumps(shaped))}
        headers = profile_headers(profile, {"Content-Type": "application/json",
                                            "Authorization": expected["authorization"]})
        token = _expected_request.set(expected)
        try:
            if live is not None:
                async with native_stream(self.profile, profile, self.client, "POST", "/chat/completions",
                                         json=shaped, headers=headers, auth=self._pooled(expected)) as response:
                    data = await read_turn(response, ChatTurn(), live.feed)
                size = len(json.dumps(data, ensure_ascii=False).encode("utf-8", "replace"))
            else:
                response = await native_post(self.profile, profile, self.client, "/chat/completions",
                                             json=shaped, headers=headers, auth=self._pooled(expected))
                response.raise_for_status()
                data, size = None, len(response.content)
        finally:
            _expected_request.reset(token)
        if size > 512_000:
            raise ValueError("DeepInfra response too large")
        if data is None:
            data = response.json()
        raise_if_reported(data)
        if type(data) is not dict or type(data.get("choices")) is not list or not data["choices"]:
            raise ValueError("invalid DeepInfra response")
        return data

    async def generate(self, model: str, prompt: str, system: str = "",
                       max_tokens: int = 1024, temperature: float = 0.7) -> str:
        payload: dict[str, Any] = {
            "model": model,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": prompt}],
            "max_tokens": cloud_cap(max_tokens), "temperature": temperature,
            "stream": False,
        }
        try:
            data = await self._send(payload)
            choice = data["choices"][0]
            content = choice["message"].get("content", "") or ""
            if not isinstance(content, str):
                raise ValueError("invalid DeepInfra answer")
            report_text_usage(compatible_usage(data))
            _note_thinking(reasoning_of(choice["message"]), content)
            # H393: a reply cut at the output cap that is a repetition loop is dropped.
            return self._or_refused(
                self._finalize_cloud(content, choice.get("finish_reason"), model), choice.get("finish_reason"),
                "deepinfra", model, refused=choice["message"].get("refusal"))
        except Exception as exc:
            logger.warning("DeepInfra main request failed: %s", log_safe(exc, 200))
            note_provider_failure("deepinfra", model, exc)
            return _FAILURE

    async def generate_stream(
        self, model: str, prompt: str, system: str = "",
        max_tokens: int = 1024, temperature: float = 0.7,
        on_token: Callable[[str], None] | None = None,
        on_activity: Callable[[], None] | None = None,
    ) -> str:
        """Consume one native SSE response under the same physical request guards."""
        payload: dict[str, Any] = {
            "model": model,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": prompt}],
            "max_tokens": cloud_cap(max_tokens), "temperature": temperature,
            "stream": True,
        }
        emitted = said = thinking = ""
        filter_ = ThinkingStreamFilter()
        rg = RepetitionStreamGuard()   # H393: never paint a loop live
        finish = None
        completed = False
        usage = None
        try:
            url = (self.base_url if isinstance(self.profile, AdmittedProviderProfile)
                   else validated_main_base(self.base_url)) + "/chat/completions"
            if not isinstance(self.profile, AdmittedProviderProfile):
                require_direct_async_transport(self.client, url)
            hooks = self.client.event_hooks["request"]
            if (len(hooks) < 2 or hooks[-2] != self._check_request
                    or not getattr(hooks[-1], "_nerva_egress_recorder", False)):
                raise DataHandlingRefused("DeepInfra physical guard changed")
            profile = await self._prepared_profile(payload)
            shaped = self._shape(payload, profile=profile)
            expected = {"url": url, "authorization": f"Bearer {self.api_key}",
                        "body": json.loads(json.dumps(shaped))}
            token = _expected_request.set(expected)
            try:
                async with asyncio.timeout(120):
                    async with native_stream(self.profile, profile, self.client,
                        "POST", "/chat/completions", json=shaped, auth=self._pooled(expected),

                        headers=profile_headers(profile, {"Content-Type": "application/json",
                                                              "Authorization": expected["authorization"]}),

                    ) as response:
                        await read_error_head(response)
                        response.raise_for_status()
                        if "text/event-stream" not in response.headers.get("content-type", ""):
                            raise ValueError("invalid DeepInfra stream type")
                        pending = b""
                        total = 0
                        async for chunk in response.aiter_bytes():
                            total += len(chunk)
                            if total > 512_000:
                                raise ValueError("DeepInfra stream too large")
                            pending += chunk
                            if len(pending) > 65_536 and b"\n" not in pending:
                                raise ValueError("DeepInfra stream frame too large")
                            while b"\n" in pending:
                                raw, pending = pending.split(b"\n", 1)
                                if len(raw) > 65_536:
                                    raise ValueError("DeepInfra stream frame too large")
                                line = raw.rstrip(b"\r")
                                if not line.startswith(b"data:"):
                                    continue
                                if on_activity is not None:
                                    on_activity()
                                content = line[5:].strip()
                                if content == b"[DONE]":
                                    completed = True
                                    break
                                frame = json.loads(content)
                                raise_if_reported(frame)
                                if not isinstance(frame, dict) or frame.get("error") or frame.get("refusal"):
                                    raise ValueError("invalid DeepInfra stream event")
                                if "usage" in frame:
                                    usage = compatible_usage(frame)
                                choices = frame.get("choices") or []
                                if not choices:
                                    continue
                                choice = choices[0]
                                if not isinstance(choice, dict) or choice.get("refusal"):
                                    raise ValueError("invalid DeepInfra stream choice")
                                if choice.get("finish_reason"):
                                    finish = choice["finish_reason"]
                                delta = choice.get("delta") or {}
                                if not isinstance(delta, dict):
                                    raise ValueError("invalid DeepInfra stream delta")
                                if delta.get("refusal"):
                                    raise ProviderSaidNo(kind="content_policy")
                                part = delta.get("content") or ""
                                if not isinstance(part, str):
                                    raise ValueError("invalid DeepInfra stream content")
                                said += part
                                thinking += reasoning_of(delta)
                                safe = filter_.feed(part)
                                if safe:
                                    emitted += safe
                                    if on_token is not None:
                                        await _emit(on_token, rg.feed(safe))
                            if completed:
                                break
                        raise_for_stream_end(completed, finish)
                        if not completed or finish not in {"stop", "length"}:
                            raise ValueError("incomplete DeepInfra stream")
            finally:
                _expected_request.reset(token)
            remainder = filter_.flush()
            if remainder:
                emitted += remainder
                if on_token is not None:
                    await _emit(on_token, rg.feed(remainder))
            if usage is not None:
                report_text_usage(usage)
            _note_thinking(thinking, said)
            answer = self._finalize_cloud(emitted, finish, model)
            if on_token is not None:   # H393: withheld text reaches the bubble iff kept
                await _emit(on_token, rg.release(self._shown(answer)))
            return answer
        except Exception as exc:
            logger.warning("DeepInfra stream failed: %s", log_safe(exc, 200))
            note_provider_failure("deepinfra", model, exc)
            return CONTENT_REFUSED_REPLY if declined(exc) and not emitted else _FAILURE

    async def generate_tool_turn(
        self, model: str, messages: list[dict[str, Any]], tools: list[ToolSpec],
        max_tokens: int = 1024, temperature: float = 0.7,
        on_token: Callable[[str], None] | None = None,
    ) -> ToolTurn:
        live = LiveText(on_token) if on_token is not None else None
        payload: dict[str, Any] = {
            "model": model, "messages": messages,
            "max_tokens": cloud_cap(max_tokens), "temperature": temperature,
            "stream": live is not None,
        }
        if live is not None:
            payload["stream_options"] = {"include_usage": True}
        if tools:
            payload["tools"] = [tool.as_openai() for tool in tools]
            payload["tool_choice"] = "auto"
        try:
            data = await self._send(payload, live)
            choice = data["choices"][0]
            message = choice.get("message") or {}
            content = message.get("content", "") or ""
            if not isinstance(content, str):
                raise ValueError("invalid DeepInfra answer")
            _note_thinking(reasoning_of(message), content)
            calls = parse_openai_tool_calls(message.get("tool_calls") or [])
            content = self._finalize_cloud(content, choice.get("finish_reason"), model, calls=bool(calls))
            if live is not None:
                await live.settle(content)
            return ToolTurn(
                content=content if calls else self._or_refused(
                    content, choice.get("finish_reason"), "deepinfra", model, refused=message.get("refusal")),
                tool_calls=calls,
                finish_reason=choice.get("finish_reason"),
                usage=compatible_usage(data),
            )
        except Exception as exc:
            logger.warning("DeepInfra tool request failed: %s", log_safe(exc, 200))
            note_provider_failure("deepinfra", model, exc)
            return ToolTurn(content=_FAILURE)
