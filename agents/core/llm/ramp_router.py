"""Ramp Router (router.com): one Responses endpoint in front of many vendors' models (H680).

It speaks Responses natively and only imitates chat completions, so this adapter sends Responses
to the declared address and nothing else. What it shares with the xAI adapter (encrypted
reasoning that goes back inside one tool loop, bounded parsing, the key pool) is that class.
What differs:

* any model ID may be asked for: which ones there are depends on the account;
* no temperature is sent, because the reasoning models behind it refuse one;
* the effort a model takes is read from the account's own model list (``live_models``). Until
  that list has been read the effort is left out and the list is fetched beside the message,
  never before it: asking for an effort a model does not take is an error there;
* a model of a vendor without encrypted reasoning answers without it, which is accepted.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import replace

from . import live_models
from .provider_request import compatible_parameters
from .providers import DEFAULT_REGISTRY
from .reasoning_effort import _model_key
from .request_context import selected_reasoning
from .responses_dialect import ResponsesRefused, encoded
from .xai import XAIBackend

logger = logging.getLogger("jarvis.llm.ramp_router")
_warming: set[asyncio.Task] = set()


class RampRouterBackend(XAIBackend):
    provider = "router"
    kind = "ramp-router"
    requires_ciphertext = False
    error = "[Endpoint error: router]"

    def __init__(self, api_key, *, reasoning_effort="", effort_declarations=None, auth_pool=None,
                 transport=None, profile=None):
        profile = profile or DEFAULT_REGISTRY.get("router")
        self.endpoint = str(profile.default_base_url).rstrip("/") + "/responses"
        super().__init__(api_key, reasoning_effort=reasoning_effort, effort_declarations=effort_declarations or "",
                         auth_pool=auth_pool, transport=transport, profile=profile)

    def _admits(self, profile, model):
        return isinstance(model, str) and 0 < len(model) <= 256 and model.isprintable()

    def context_window(self, model):
        return None

    def _key(self) -> str:
        return (self.auth_pool.current_key() if self.auth_pool is not None else self.api_key) or ""

    def _described(self, model):
        """The profile with what the account's list says of *model*; an owner's own word wins."""
        if _model_key(model) in (self.profile.reasoning_declarations or {}):
            return self.profile
        key = self._key()
        listing = live_models.listing(self.provider, key)
        known = dict(listing.efforts).get(model)
        if selected_reasoning(self.reasoning_effort) and key and not (listing.fresh and model in listing.models):
            self._read_list(key)
        if known is None:
            return self.profile
        return replace(self.profile, reasoning_declarations={
            **(self.profile.reasoning_declarations or {}), model: known})

    def _read_list(self, key: str) -> None:
        """Read the account's list beside this message. The key check does it: it asks once for
        all callers, waits between two attempts, and keeps what it reads."""
        from .provider_probe import probe

        async def read():
            try:
                await probe(self.provider, key=key)
            except Exception as exc:  # noqa: BLE001 - the next message tries again
                logger.info("the model list of %s was not read (%s)", self.provider, type(exc).__name__)

        if not _warming:
            task = asyncio.get_running_loop().create_task(read())
            _warming.add(task)
            task.add_done_callback(_warming.discard)

    async def _prepared_payload(self, model, messages, max_tokens, temperature, tools=()):
        if not self._admits(self.profile, model):
            raise ResponsesRefused()
        profile = self._described(model)
        payload = self._payload(model, messages, max_tokens, temperature, tools, profile=profile)
        payload.update(compatible_parameters(profile, model, None))
        encoded(payload)
        return payload, profile
