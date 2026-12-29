"""
gemini.py — Google Gemini API backend with streaming and thinking mode.
Uses direct httpx calls (no SDK dependency). Supports Flash (fast/cheap)
and Pro (heavy) model families.
"""

from __future__ import annotations

import json
import logging
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import replace
from typing import Any, Awaitable, Callable, Iterator

import httpx

from . import cloud_ledger
from .reasoning_effort import ReasoningEffortRefused, clamp_vocabulary
from .auth_rotation import AuthLease
from .base import LLMBackend, ThinkingStreamFilter, _emit, cloud_cap
from .egress import llm_async_client
from .gemini_context import CachedContentRejected, GeminiRequestBinding
from .model_config import DEFAULT_GEMINI_FLASH_MODEL
from .provider_errors import (
    GEMINI_DEGRADED_REPLY,
    ProviderSaidNo,
    log_provider_failure,
    raise_if_reported,
    read_error_head,
)

from .provider_request import (
    GEMINI_BUDGET_FLOORS,
    ProfileRequestRefused,
    prepare_profile_messages,
    profile_headers,
    profile_request_defaults,
    profile_reasoning_config,
    require_profile_base,
    require_profile_kind,
)
from .providers.admitted_profiles import AdmittedProviderProfile, prepare_admitted_profile
from .providers.native_transport import AdmittedClientMixin, native_admitted_client, native_post, native_stream

from .quota import ProviderRateLimited
from .repetition_guard import RepetitionStreamGuard
from .request_context import current_session
from .tool_dialects import (
    gemini_usage,
    GEMINI_FINISH_REASONS,
    gemini_contents,
    gemini_needs_signature,
    gemini_function_declarations,
    gemini_text,
    gemini_tool_calls,
    normalize_finish_reason,
    remember_thought_signatures,
)
from .tool_protocol import TokenUsage, ToolSpec, ToolTurn, parse_openai_tool_calls
from .tool_stream import GeminiTurn, LiveText, read_turn
from .usage_context import report_text_usage


GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta"

logger = logging.getLogger("jarvis.llm.gemini")


def _stream_terminal_usage(data: Any) -> TokenUsage | None:
    """Validate terminal eligibility and core counters before mapping usage."""
    if not isinstance(data, dict) or "error" in data:
        return None
    candidates = data.get("candidates")
    feedback = data.get("promptFeedback")
    block = feedback.get("blockReason") if isinstance(feedback, dict) else None
    blocked = block in {"SAFETY", "OTHER", "BLOCKLIST", "PROHIBITED_CONTENT", "IMAGE_SAFETY"} if isinstance(block, str) else False
    if block is not None:
        if not blocked or candidates not in (None, []):
            return None
    elif not (isinstance(candidates, list) and len(candidates) == 1
              and isinstance(candidates[0], dict)
              and isinstance(candidates[0].get("finishReason"), str)
              and candidates[0]["finishReason"] in GEMINI_FINISH_REASONS):
        return None
    usage = data.get("usageMetadata")
    if not isinstance(usage, dict):
        return None
    for key in ("promptTokenCount", "candidatesTokenCount"):
        if type(usage.get(key)) is not int or usage[key] < 0:
            return None
    thoughts = usage.get("thoughtsTokenCount", 0)
    if type(thoughts) is not int or thoughts < 0:
        return None
    if blocked and (usage["candidatesTokenCount"] or thoughts):
        return None
    return gemini_usage(data)


class GeminiBackend(AdmittedClientMixin, LLMBackend):
    # Tool calls travel as functionCall / functionResponse parts; the translation lives
    # in tool_dialects (Hermes absorption, wave 0.1).
    supports_tools = True
    streams_tool_turns = True

    def __init__(self, api_key: str, model: str = DEFAULT_GEMINI_FLASH_MODEL, auth_pool=None,
                 reasoning_effort="", effort_declarations=None, *, profile=None):
        from .providers import DEFAULT_REGISTRY
        from .provider_request import GEMINI_LEVELS, profile_with_declarations
        self.profile = (profile if isinstance(profile, AdmittedProviderProfile) else
                        profile_with_declarations(
                            profile or DEFAULT_REGISTRY.get("gemini"),
                            effort_declarations, defaults=GEMINI_LEVELS))
        if isinstance(self.profile, AdmittedProviderProfile):
            require_profile_kind(self.profile, "gemini", "gemini_generate_content")
            from .providers.selected_runtime import current_construction
            if current_construction() is None:
                require_profile_base(self.profile, GEMINI_API_BASE)
            if auth_pool is not None:
                raise ValueError("admitted Gemini auth pool is unavailable")
        self.reasoning_effort = reasoning_effort
        self._signed_base = (str(self.profile.default_base_url).rstrip('/')
                             if isinstance(self.profile, AdmittedProviderProfile) else GEMINI_API_BASE)
        self.api_key = api_key
        self.model = model
        self.auth_pool = auth_pool
        self.client = (native_admitted_client(self.profile, api_key, model)
                       if isinstance(self.profile, AdmittedProviderProfile)
                       else llm_async_client("gemini", timeout=120.0, own_pool=True))
        self._request_binding: ContextVar[GeminiRequestBinding | None] = ContextVar(
            f"gemini_request_binding_{id(self)}",
            default=None,
        )
        # Thinking models sign the function calls they make and refuse a replayed call
        # without its signature. The runtime's OpenAI-shaped history has nowhere to carry
        # it, so it is kept here, keyed by call id, bounded, for the life of the backend.
        # Per model: a signature one Gemini model made is not valid for another.
        self._thought_signatures: dict[str, dict[str, str]] = {}

    def acquire_lease(self, session_id: str | None = None) -> AuthLease:
        """Capture the credential used by one request attempt. The conversation (the caller's,
        else the running turn's) keeps its key while the key is usable: a context cache
        belongs to the account that made it."""
        if self.auth_pool is not None:
            lease = self.auth_pool.lease(session_id or current_session())
            if lease is not None:
                return lease
        if self.api_key:
            return AuthLease(profile_id="gemini-single", api_key=self.api_key)
        raise RuntimeError("Gemini provider unavailable")

    @contextmanager
    def request_scope(
        self,
        binding: GeminiRequestBinding,
    ) -> Iterator[GeminiRequestBinding]:
        if isinstance(getattr(self, 'profile', None), AdmittedProviderProfile) and binding.cache_name:
            raise ProfileRequestRefused("admitted Gemini cache client is unavailable")
        token = self._request_binding.set(binding)
        try:
            yield binding
        finally:
            self._request_binding.reset(token)

    def current_binding(self) -> GeminiRequestBinding | None:
        return self._request_binding.get()

    def _capture_binding(self) -> GeminiRequestBinding:
        binding = self.current_binding()
        if binding is not None:
            return binding
        return GeminiRequestBinding(lease=self.acquire_lease())

    def _build_url(self, model: str, *, streaming: bool = False) -> str:
        action = "streamGenerateContent" if streaming else "generateContent"
        suffix = "?alt=sse" if streaming else ""
        return f"{self._signed_base}/models/{model}:{action}{suffix}"


    async def _request_profile(self, model, messages):
        profile = self.profile
        if not isinstance(profile, AdmittedProviderProfile):
            return profile
        reasoning = profile_reasoning_config(profile, model, self.reasoning_effort)
        return await prepare_admitted_profile(
            profile, model=model, messages=messages, reasoning_config=reasoning)

    def _fit_effort(self, payload, model, *, profile=None):
        from .request_context import selected_reasoning
        profile = profile or self.profile
        defaults = profile_request_defaults(profile, model, context={
            "reasoning_config": profile_reasoning_config(
                profile, model, self.reasoning_effort)})
        config = payload["generationConfig"]
        if defaults["max_tokens"] is not None:
            config["maxOutputTokens"] = min(config["maxOutputTokens"], defaults["max_tokens"])
        if defaults["omit_temperature"]:
            config.pop("temperature", None)
        elif defaults["fixed_temperature"] is not None:
            config["temperature"] = defaults["fixed_temperature"]
        level, reason = clamp_vocabulary(
            profile.supported_reasoning_efforts(model),
            selected_reasoning(self.reasoning_effort))

        if reason == "below-minimum":
            raise ReasoningEffortRefused()
        if level is not None:
            config = payload["generationConfig"]
            if model in GEMINI_BUDGET_FLOORS:
                # Product effort targets inside Google's documented budget ranges.
                budget = min({"low": 1024, "medium": 4096, "high": 8192}.get(level, 1024),
                             config["maxOutputTokens"] - 1)
                if budget >= GEMINI_BUDGET_FLOORS[model]:
                    config["thinkingConfig"] = {"thinkingBudget": budget}
                else:
                    raise ReasoningEffortRefused()
            elif level in {"minimal", "low", "medium", "high"}:
                config["thinkingConfig"] = {"thinkingLevel": level}
        return payload

    def _build_payload(
        self,
        prompt: str,
        system: str = "",
        max_tokens: int = 1024,
        temperature: float = 0.7,
        model: str | None = None,
        profile=None,
    ) -> dict:

        profile = profile or self.profile
        original = ([{"role": "system", "content": system}] if system else []) + [
            {"role": "user", "content": prompt}]
        prepared = prepare_profile_messages(profile, original)
        if system:
            system, prompt = prepared[0]["content"], prepared[1]["content"]
        else:
            prompt = prepared[0]["content"]
        if type(prompt) is not str or type(system) is not str:
            raise ProfileRequestRefused("Gemini text message preparation is invalid")

        contents = [{"role": "user", "parts": [{"text": prompt}]}]
        payload = {
            "contents": contents,
            "generationConfig": {
                "maxOutputTokens": cloud_cap(max_tokens),
                "temperature": temperature,
            },
        }
        binding = self.current_binding()
        if binding is not None and binding.cache_name:
            payload["cachedContent"] = binding.cache_name
        elif system:
            payload["systemInstruction"] = {"parts": [{"text": system}]}
        return self._fit_effort(payload, model or self.model, profile=profile)

    def _extract_text(self, data: dict) -> str:
        candidates = data.get("candidates", [])
        if not candidates:
            return ""
        content = candidates[0].get("content", {})
        return gemini_text(content.get("parts", []))      # without the parts that are its thinking

    @staticmethod
    def _finish_reason(data: Any) -> str | None:
        """Candidate zero's ``finishReason`` (``MAX_TOKENS`` on a truncation), if any."""
        candidates = data.get("candidates") if isinstance(data, dict) else None
        if isinstance(candidates, list) and candidates and isinstance(candidates[0], dict):
            reason = candidates[0].get("finishReason")
            return reason if isinstance(reason, str) else None
        feedback = data.get("promptFeedback") if isinstance(data, dict) else None
        blocked = feedback.get("blockReason") if isinstance(feedback, dict) else None
        return "PROHIBITED_CONTENT" if blocked else None       # the message itself was refused

    def _next_auth_binding(self, binding: GeminiRequestBinding, tried: dict) -> GeminiRequestBinding | None:
        """The same request under the next usable key that is not *tried*, without the cache that
        was made under the old one; None when no such key is left."""
        lease = self.auth_pool.lease(binding.session_id or current_session(), exclude=tried,
                                     last_resort=not any(tried.values()))
        return None if lease is None else binding.without_cache(lease=lease)

    def _report_success(self, binding: GeminiRequestBinding) -> None:
        if self.auth_pool is not None:
            self.auth_pool.report_success(binding.lease.profile_id)

    def _rotate_after_failure(
        self,
        binding: GeminiRequestBinding,
        exc: httpx.HTTPStatusError | ProviderRateLimited,
        tried: dict,          # profile id -> whether the provider was asked under it
    ) -> GeminiRequestBinding | None:
        from .key_pools import refused

        if self.auth_pool is None:
            return None
        if isinstance(exc, ProviderRateLimited):
            # H373 — the shared 429 guard held this key and sent nothing: cool it for the
            # whole hold and fail over, as on a 429.
            self.auth_pool.report_failure(
                binding.lease.profile_id, cooldown=exc.retry_in, status=429)
        elif (what := refused(exc.response)) == "key":
            # H596 — the status sets the rest: a billing refusal rests an hour.
            self.auth_pool.report_failure(
                binding.lease.profile_id, status=exc.response.status_code)
        elif what != "model":        # an account that may not use one model does not rest for it
            return None
        tried[binding.lease.profile_id] = not isinstance(exc, ProviderRateLimited)
        return self._next_auth_binding(binding, tried)

    async def _generate_once(
        self,
        *,
        binding: GeminiRequestBinding,
        model: str,
        prompt: str,
        system: str,
        max_tokens: int,
        temperature: float,
    ) -> str:
        with self.request_scope(binding):
            rows = ([{"role": "system", "content": system}] if system else []) + [
                {"role": "user", "content": prompt}]
            profile = await self._request_profile(model, rows)
            payload = self._build_payload(
                prompt, system, max_tokens, temperature, model=model, profile=profile)
            response = await native_post(self.profile, profile, self.client,
                self._build_url(model),

                headers=profile_headers(profile, {"x-goog-api-key": binding.lease.api_key}),

                json=payload,
            )
            try:
                response.raise_for_status()
            except httpx.HTTPStatusError as exc:
                if self._cache_rejected(binding, exc.response):
                    raise CachedContentRejected(exc.response.status_code) from None
                raise
            data = response.json()
            cloud_ledger.settle(gemini_usage(data))
            # H393: the finish reason never leaves this function, so a truncated
            # repetition loop is judged here, by the same cloud finalizer.
            finish = self._finish_reason(data)
            text = self._finalize_cloud(self._extract_text(data), finish, model)
            report_text_usage(gemini_usage(data))
            return self._or_refused(text, finish, "gemini", model)

    @staticmethod
    def _cache_rejected(binding: GeminiRequestBinding, response: httpx.Response) -> bool:
        """Whether a 400 or 404 may be about the cache, so that the request is worth another try
        without it: not when it says that the key is bad."""
        from .key_pools import refused

        return bool(binding.cache_name) and response.status_code in {400, 404} and not refused(response)

    async def _request_with_cache_retry(
        self,
        *,
        binding: GeminiRequestBinding,
        operation: Callable[[GeminiRequestBinding], Awaitable[str]],
    ) -> str:
        """Retry a provider-rejected cached request once without cached content."""
        try:
            return await operation(binding)
        except CachedContentRejected:
            if binding.invalidate_cache is not None:
                try:
                    await binding.invalidate_cache()
                except Exception as exc:
                    log_provider_failure(
                        logger,
                        provider="Gemini",
                        operation="cache invalidation",
                        exc=exc,
                    )
            return await operation(binding.without_cache())

    async def generate(
        self,
        model: str,
        prompt: str,
        system: str = "",
        max_tokens: int = 1024,
        temperature: float = 0.7,
    ) -> str:
        actual_model = model if model and "/" not in model else self.model
        try:
            binding = self._capture_binding()
        except Exception as exc:
            log_provider_failure(
                logger,
                provider="Gemini",
                operation="generate",
                exc=exc,
                model=actual_model,
            )
            return GEMINI_DEGRADED_REPLY

        tried: dict[str, bool] = {}
        while True:
            try:
                text = await self._request_with_cache_retry(
                    binding=binding,
                    operation=lambda request_binding: self._generate_once(
                        binding=request_binding,
                        model=actual_model,
                        prompt=prompt,
                        system=system,
                        max_tokens=max_tokens,
                        temperature=temperature,
                    ),
                )
                self._report_success(binding)
                return self._finalize_cloud(text)
            except ReasoningEffortRefused:
                raise
            except (httpx.HTTPStatusError, ProviderRateLimited) as exc:
                log_provider_failure(
                    logger,
                    provider="Gemini",
                    operation="generate",
                    exc=exc,
                    model=actual_model,
                )
                next_binding = self._rotate_after_failure(binding, exc, tried)
                if next_binding is None:
                    return GEMINI_DEGRADED_REPLY
                binding = next_binding
            except Exception as exc:
                log_provider_failure(
                    logger,
                    provider="Gemini",
                    operation="generate",
                    exc=exc,
                    model=actual_model,
                )
                return GEMINI_DEGRADED_REPLY

    def _build_tool_payload(
        self,
        messages: list[dict[str, Any]],
        tools: list[ToolSpec],
        max_tokens: int,
        temperature: float,
        model: str | None = None,
        profile=None,
    ) -> dict[str, Any]:

        profile = profile or self.profile
        actual_model = model or self.model
        system, contents = gemini_contents(
            prepare_profile_messages(profile, messages),
            thought_signatures=self._thought_signatures.get(actual_model),
            signature_required=gemini_needs_signature(actual_model))

        payload: dict[str, Any] = {
            "contents": contents,
            "generationConfig": {
                "maxOutputTokens": cloud_cap(max_tokens),
                "temperature": temperature,
            },
        }
        if system:
            payload["systemInstruction"] = {"parts": [{"text": system}]}
        declarations = gemini_function_declarations(tools)
        if declarations:
            payload["tools"] = [{"functionDeclarations": declarations}]
            payload["toolConfig"] = {"functionCallingConfig": {"mode": "AUTO"}}
        return self._fit_effort(payload, model or self.model, profile=profile)

    def _tool_turn_from_response(self, data: Any, model: str = "") -> ToolTurn:
        usage = gemini_usage(data)
        candidates = data.get("candidates") if isinstance(data, dict) else None
        if not isinstance(candidates, list) or not candidates or not isinstance(candidates[0], dict):
            feedback = data.get("promptFeedback") if isinstance(data, dict) else None
            blocked = isinstance(feedback, dict) and bool(feedback.get("blockReason"))
            return ToolTurn(content="", finish_reason="content_filter" if blocked else None, usage=usage)
        candidate = candidates[0]
        content = candidate.get("content")
        parts = content.get("parts") if isinstance(content, dict) else None
        raw_calls, signatures = gemini_tool_calls(parts)
        if signatures:
            remember_thought_signatures(
                self._thought_signatures.setdefault(model or self.model, {}), signatures)
        calls = parse_openai_tool_calls(raw_calls)
        return ToolTurn(
            content=self._finalize_cloud(
                gemini_text(parts), candidate.get("finishReason"), model, calls=bool(calls)),
            usage=usage,
            tool_calls=calls,
            finish_reason=normalize_finish_reason(
                GEMINI_FINISH_REASONS, candidate.get("finishReason")
            ),
        )

    async def generate_tool_turn(
        self,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[ToolSpec],
        max_tokens: int = 1024,
        temperature: float = 0.7,
        on_token: Callable[[str], None] | None = None,
    ) -> ToolTurn:
        """One tool-enabled turn; every functionCall part crosses `parse_openai_tool_calls`.

        A tool turn never binds cached content: the API refuses `tools` and
        `systemInstruction` next to `cachedContent`, so the bound cache (if any) is dropped
        for this request only and the auth lease is kept.
        """
        actual_model = model if model and "/" not in model else self.model
        try:
            binding = self._capture_binding().without_cache()
        except Exception as exc:
            log_provider_failure(logger, provider="Gemini", operation="tool turn", exc=exc, model=actual_model)
            return ToolTurn(content=GEMINI_DEGRADED_REPLY)
        live = LiveText(on_token) if on_token is not None else None
        payload = None
        if not isinstance(self.profile, AdmittedProviderProfile):
            payload = self._build_tool_payload(
                messages, tools, max_tokens, temperature, model=actual_model)

        tried: dict[str, bool] = {}
        while True:
            profile = self.profile
            if isinstance(profile, AdmittedProviderProfile):
                profile = await self._request_profile(actual_model, messages)
                payload = self._build_tool_payload(
                    messages, tools, max_tokens, temperature,
                    model=actual_model, profile=profile)
            try:
                from .request_context import ensure_reasoning_active
                ensure_reasoning_active()
                headers = profile_headers(profile, {"x-goog-api-key": binding.lease.api_key})
                if live is None:
                    response = await native_post(self.profile, profile, self.client,
                                                 self._build_url(actual_model), headers=headers, json=payload)
                    response.raise_for_status()
                    data = response.json()
                else:
                    async with native_stream(self.profile, profile, self.client, "POST",
                                             self._build_url(actual_model, streaming=True),
                                             headers=headers, json=payload) as response:
                        data = await read_turn(response, GeminiTurn(), live.feed)
                cloud_ledger.settle(gemini_usage(data))
                turn = self._tool_turn_from_response(data, actual_model)
                self._report_success(binding)
                if live is not None:
                    await live.settle(turn.content)
                if not turn.tool_calls:
                    turn = replace(turn, content=self._or_refused(
                        turn.content, turn.finish_reason, "gemini", actual_model))
                return turn
            except ReasoningEffortRefused:
                raise
            except (httpx.HTTPStatusError, ProviderRateLimited) as exc:
                log_provider_failure(logger, provider="Gemini", operation="tool turn", exc=exc, model=actual_model)
                next_binding = self._rotate_after_failure(binding, exc, tried)
                if next_binding is None:
                    return ToolTurn(content=GEMINI_DEGRADED_REPLY)
                binding = next_binding
            except Exception as exc:
                log_provider_failure(logger, provider="Gemini", operation="tool turn", exc=exc, model=actual_model)
                return ToolTurn(content=GEMINI_DEGRADED_REPLY)

    async def _stream_once(
        self,
        *,
        binding: GeminiRequestBinding,
        model: str,
        prompt: str,
        system: str,
        max_tokens: int,
        temperature: float,
        on_token: Callable[[str], None] | None,
    ) -> str:
        full = ""
        finish = None
        visible = ThinkingStreamFilter()
        rg = RepetitionStreamGuard()   # H393: never paint a loop live
        pending_usage = None
        invalid_usage = False
        exhausted = False
        response_id = None
        with self.request_scope(binding):
            rows = ([{"role": "system", "content": system}] if system else []) + [
                {"role": "user", "content": prompt}]
            profile = await self._request_profile(model, rows)
            payload = self._build_payload(
                prompt, system, max_tokens, temperature, model=model, profile=profile)
            async with native_stream(self.profile, profile, self.client,
                "POST",
                self._build_url(model, streaming=True),

                headers=profile_headers(profile, {"x-goog-api-key": binding.lease.api_key}),

                json=payload,
            ) as response:
                await read_error_head(response)
                try:
                    response.raise_for_status()
                except httpx.HTTPStatusError as exc:
                    if self._cache_rejected(binding, exc.response):
                        raise CachedContentRejected(exc.response.status_code) from None
                    raise
                async for line in response.aiter_lines():
                    if not line.startswith("data: "):
                        if line.strip() and (not line.startswith((":", "event:", "id:", "retry:"))
                                             or (line.startswith("event:") and line[6:].strip() == "error")):
                            invalid_usage = True
                        continue
                    chunk = line[6:].strip()
                    if chunk == "[DONE]":
                        break
                    try:
                        data = json.loads(chunk)
                    except json.JSONDecodeError:
                        invalid_usage = True
                        continue
                    if not full:
                        raise_if_reported(data)
                    pending_usage = _stream_terminal_usage(data)
                    if not isinstance(data, dict) or "error" in data:
                        invalid_usage = True
                    candidates = data.get("candidates") if isinstance(data, dict) else None
                    if isinstance(candidates, list):
                        if len(candidates) > 1:
                            invalid_usage = True
                        # Candidate identity can span separate singleton frames.
                        # This request supports only the default candidate zero.
                        for candidate in candidates:
                            if isinstance(candidate, dict) and "index" in candidate:
                                index = candidate["index"]
                                if type(index) is not int or index != 0:
                                    invalid_usage = True
                    if isinstance(data, dict) and "responseId" in data:
                        current_id = data["responseId"]
                        if not isinstance(current_id, str) or not current_id or (response_id is not None and response_id != current_id):
                            invalid_usage = True
                        response_id = current_id
                    if isinstance(data, dict):
                        finish = self._finish_reason(data) or finish
                    text = self._extract_text(data)
                    if text:
                        full += text
                        if on_token:
                            await _emit(on_token, rg.feed(visible.feed(text)))
                else:
                    exhausted = True
        # EOF and successful context-manager close are both required. A later frame
        # replaces eligibility; an earlier snapshot is never a final-count fallback.
        if exhausted and not invalid_usage and pending_usage is not None:
            report_text_usage(pending_usage)
        if exhausted and not full and finish is None:
            raise ProviderSaidNo(kind="idle_timeout")       # closed before a word and without its end
        answer = self._finalize_cloud(full, finish, model)
        if on_token:   # H393: withheld text reaches the bubble iff the answer is kept
            await _emit(on_token, rg.feed(visible.flush()))
            await _emit(on_token, rg.release(self._shown(answer)))
        return self._or_refused(answer, finish, "gemini", model)

    async def generate_stream(
        self,
        model: str,
        prompt: str,
        system: str = "",
        max_tokens: int = 1024,
        temperature: float = 0.7,
        on_token: Callable[[str], None] | None = None,
    ) -> str:
        actual_model = model if model and "/" not in model else self.model
        try:
            binding = self._capture_binding()
        except Exception as exc:
            log_provider_failure(
                logger,
                provider="Gemini",
                operation="stream",
                exc=exc,
                model=actual_model,
            )
            return GEMINI_DEGRADED_REPLY

        tried: dict[str, bool] = {}
        while True:
            try:
                text = await self._request_with_cache_retry(
                    binding=binding,
                    operation=lambda request_binding: self._stream_once(
                        binding=request_binding,
                        model=actual_model,
                        prompt=prompt,
                        system=system,
                        max_tokens=max_tokens,
                        temperature=temperature,
                        on_token=on_token,
                    ),
                )
                self._report_success(binding)
                return self._finalize_cloud(text)
            except ReasoningEffortRefused:
                raise
            except (httpx.HTTPStatusError, ProviderRateLimited) as exc:
                log_provider_failure(
                    logger,
                    provider="Gemini",
                    operation="stream",
                    exc=exc,
                    model=actual_model,
                )
                next_binding = self._rotate_after_failure(binding, exc, tried)
                if next_binding is None:
                    return GEMINI_DEGRADED_REPLY
                binding = next_binding
            except Exception as exc:
                log_provider_failure(
                    logger,
                    provider="Gemini",
                    operation="stream",
                    exc=exc,
                    model=actual_model,
                )
                return GEMINI_DEGRADED_REPLY

    async def close(self) -> None:
        await self.client.aclose()
