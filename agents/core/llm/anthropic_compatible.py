"""Another vendor's endpoint that speaks Anthropic Messages (H680): Tencent TokenPlan.

The wire is :class:`~.anthropic.ClaudeBackend`'s. The address, the way the key travels and the name
in the egress ledger, the quota guard and the error reports are the declaration's, so the vendor's
key goes to the vendor and nothing here is counted as Anthropic's. Claude's thinking controls are
sent only for a model whose family Nerva knows.
"""

from __future__ import annotations

import httpx

from .anthropic import ClaudeBackend
from .provider_request import require_profile_kind


class AnthropicCompatibleBackend(ClaudeBackend):
    #: Whether these endpoints read an image inside a tool result has not been verified.
    supports_tool_result_images = False

    def __init__(self, api_key: str, *, profile, model: str = "", auth_pool=None, reasoning_effort: str = "",
                 effort_overrides=None, transport: httpx.AsyncBaseTransport | None = None):
        require_profile_kind(profile, "anthropic-compatible", "anthropic_messages")
        super().__init__(api_key, model=model, auth_pool=auth_pool, reasoning_effort=reasoning_effort,
                         effort_overrides=effort_overrides, profile=profile, provider=profile.id,
                         base_url=str(profile.default_base_url).rstrip("/"), transport=transport)

    def _credential(self, key: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {key}"} if self.profile.auth_type == "bearer" else {"x-api-key": key}

    def _marker(self, exc: BaseException | None, *, stream: bool = False, exhausted: bool = False) -> str:
        return f"[Endpoint error: {self.provider}]"

    def _stream_marker(self, status: int) -> str:
        return self._marker(None)
