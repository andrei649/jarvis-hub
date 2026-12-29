"""
cloud_llm.py — Cloud LLM fallback plugin.

Routes to Anthropic Claude or OpenAI GPT when local models
are insufficient for heavy reasoning tasks.
Only enabled for approved agents: jarvis, athena, stark, vision, veronica.
"""

import logging

import httpx

from ..http_client import PluginHTTPClient, PluginTimeouts
from ..llm.key_pools import refused
from ..llm.model_config import (
    DEFAULT_CLAUDE_MODEL,
    DEFAULT_GEMINI_FLASH_MODEL,
    DEFAULT_OPENAI_MODEL,
)
from ..llm.provider_errors import GEMINI_DEGRADED_REPLY, classify_failure, log_provider_failure
from ..llm.turn_retry import RETRIES
from ..resilience import resilient_call

logger = logging.getLogger("jarvis.plugins.cloud_llm")

APPROVED_AGENTS = ["jarvis", "athena", "stark", "vision", "veronica"]


class ProviderRefused(httpx.HTTPStatusError):
    """The provider refused the message, or every key it could be sent with."""


def _may_repeat(exc: Exception, *_args, **_kwargs) -> bool:
    """H394: only a failure that passes by itself is sent again, as for a chat. A rate limit is
    not: this plugin does not wait as long as the provider asks."""
    return classify_failure(exc)[1] in RETRIES.keys() - {"rate_limited"}


class CloudLLMPlugin:
    def __init__(self, anthropic_key: str = "", openai_key: str = "", gemini_key: str = "", *,
                 key_for=None):
        """With *key_for* (``key_pools.ready_key``, H372) each request takes the provider's key of
        that moment; the fixed keys are for a caller that brings its own."""
        self._fixed = {"anthropic": anthropic_key, "gemini": gemini_key, "openai": openai_key}
        self._key_for = key_for
        # Cloud LLM calls can be slow — use extended read timeout
        self.client = PluginHTTPClient.for_plugin(
            "cloud-llm",
            timeouts=PluginTimeouts(connect=5.0, read=120.0, total=120.0),
        )

    def _key(self, provider: str, tried=()) -> str:
        """The provider's key for a request sent with none but the *tried* ones, or ``""``."""
        if self._key_for is None:
            return "" if tried else self._fixed[provider]
        return self._key_for({"openai": "openai-responses"}.get(provider, provider), exclude=tried)

    @property
    def _prefer(self) -> str | None:
        """The first provider that has a key now."""
        return next((name for name in self._fixed if self._key(name)), None)

    async def _post(self, provider: str, url: str, header, payload: dict):
        """Send one request, and again with the pool's next usable key when the provider refuses
        this one (``key_pools.refused``; the client rests it), until none is left. A message
        refused for what it says is not sent again."""
        key, tried = self._key(provider), []
        while True:
            tried.append(key)
            resp = await self.client.post(url, headers={**header(key), "content-type": "application/json"},
                                          json=payload)
            following = self._key(provider, tried) if refused(resp) in ("key", "model") else ""
            if not following:
                return resp
            key = following

    def _check(self, resp) -> None:
        """Raise for a failed answer; as :class:`ProviderRefused` when the provider refused every
        key there was to ask, so that the request is not sent again to the same keys."""
        try:
            resp.raise_for_status()
        except httpx.HTTPStatusError as exc:
            if self._key_for is None or not refused(resp):
                raise
            raise ProviderRefused(str(exc), request=exc.request, response=exc.response) from None

    async def generate(self, prompt: str, system: str = "",
                       model: str = "", agent_id: str = "",
                       max_tokens: int = 2048) -> str:
        if agent_id and agent_id not in APPROVED_AGENTS:
            logger.warning(f"Agent {agent_id} not approved for cloud LLM")
            return "[Cloud LLM denied: agent not approved]"

        prefer = None
        try:
            prefer = self._prefer
            if prefer == "anthropic":
                return await self._call_anthropic(
                    prompt, system, model or DEFAULT_CLAUDE_MODEL, max_tokens
                )
            elif prefer == "openai":
                return await self._call_openai(prompt, system, model or DEFAULT_OPENAI_MODEL, max_tokens)
            elif prefer == "gemini":
                return await self._call_gemini(prompt, system, model or DEFAULT_GEMINI_FLASH_MODEL, max_tokens)
            else:
                return "[Cloud LLM unavailable: no API key configured]"
        except Exception as exc:
            provider = prefer or "cloud"
            log_provider_failure(
                logger,
                provider=provider.capitalize(),
                operation="generate",
                exc=exc,
                level=logging.ERROR,
            )
            if provider == "gemini":
                return GEMINI_DEGRADED_REPLY
            return "[Cloud LLM error: provider request failed]"

    @resilient_call(
        final=(ProviderRefused,),
        may_repeat=_may_repeat,
        max_retries=2,
        # None: let the 120s httpx read/total timeout (above) govern — a 30s
        # asyncio.wait_for would clip a legitimate slow cloud-LLM response.
        timeout=None,
        backoff_base=1.0,
        backoff_max=5.0,
        circuit_breaker_key="plugin:anthropic",
        circuit_breaker_threshold=3,
        metrics_agent_id="cloud-llm",
        metrics_backend="anthropic",
    )
    async def _call_anthropic(self, prompt: str, system: str,
                              model: str, max_tokens: int) -> str:
        resp = await self._post(
            "anthropic", "https://api.anthropic.com/v1/messages",
            lambda key: {"x-api-key": key, "anthropic-version": "2023-06-01"},
            {
                "model": model,
                "max_tokens": max_tokens,
                "system": system,
                "messages": [{"role": "user", "content": prompt}],
            },
        )
        self._check(resp)
        data = resp.json()
        return data["content"][0]["text"]

    @resilient_call(
        final=(ProviderRefused,),
        may_repeat=_may_repeat,
        max_retries=2,
        # None: let the 120s httpx read/total timeout (above) govern — a 30s
        # asyncio.wait_for would clip a legitimate slow cloud-LLM response.
        timeout=None,
        backoff_base=1.0,
        backoff_max=5.0,
        circuit_breaker_key="plugin:gemini",
        circuit_breaker_threshold=3,
        metrics_agent_id="cloud-llm",
        metrics_backend="gemini",
    )
    async def _call_gemini(self, prompt: str, system: str,
                            model: str, max_tokens: int) -> str:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        payload = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "systemInstruction": {"parts": [{"text": system}]} if system else None,
            "generationConfig": {"maxOutputTokens": max_tokens},
        }
        if not payload["systemInstruction"]:
            del payload["systemInstruction"]
        resp = await self._post("gemini", url, lambda key: {"x-goog-api-key": key}, payload)
        self._check(resp)
        data = resp.json()
        candidates = data.get("candidates", [])
        if candidates:
            parts = candidates[0].get("content", {}).get("parts", [])
            return "".join(p.get("text", "") for p in parts)
        return ""

    @resilient_call(
        final=(ProviderRefused,),
        may_repeat=_may_repeat,
        max_retries=2,
        # None: let the 120s httpx read/total timeout (above) govern — a 30s
        # asyncio.wait_for would clip a legitimate slow cloud-LLM response.
        timeout=None,
        backoff_base=1.0,
        backoff_max=5.0,
        circuit_breaker_key="plugin:openai",
        circuit_breaker_threshold=3,
        metrics_agent_id="cloud-llm",
        metrics_backend="openai",
    )
    async def _call_openai(self, prompt: str, system: str,
                           model: str, max_tokens: int) -> str:
        resp = await self._post(
            "openai", "https://api.openai.com/v1/chat/completions",
            lambda key: {"Authorization": f"Bearer {key}"},
            {
                "model": model,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": prompt},
                ],
                "max_tokens": max_tokens,
            },
        )
        self._check(resp)
        data = resp.json()
        return data["choices"][0]["message"]["content"]

    @property
    def available(self) -> bool:
        return self._prefer is not None

    async def close(self):
        await self.client.close()
