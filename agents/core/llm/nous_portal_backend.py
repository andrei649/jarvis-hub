"""H385: chat with the owner's Nous Portal account, over the governed compatible wire.

The request is built, checked and counted like that of any other cloud provider; it holds no
credential. This module's transport adds it last, after the permission, the turn's own rules and
the exact request were checked again, and to a request made here: what the portal gets is the
address, the JSON body and four plain headers.
"""
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass

import httpx

from agents.core import outbound
from agents.core.tls_trust import verify_for
from agents.core.turn_usage import physical_transport_entry, record_dispatch

from . import cloud_ledger, data_handling, nous_portal
from .base import _emit, is_backend_failure_reply
from .data_handling import DataHandlingRefused, PortalRefused
from .egress import _record, llm_async_client, mark_custom_request
from .openrouter import OpenRouterBackend
from .providers import ProviderProfile
from .usage_context import report_text_usage
from .wire_witness import show_wire_request

PROVIDER = nous_portal.PROVIDER
_TIMEOUT = 120.0


@dataclass(frozen=True)
class _WireProfile(ProviderProfile):
    """The declared provider, speaking the compatible wire and saying which product asks."""

    def build_extra_body(self, *, session_id=None, **context) -> dict:
        return {"tags": list(nous_portal.TAGS)}


def _wire_profile() -> _WireProfile:
    from .providers import get_profile

    declared = get_profile(PROVIDER)
    return _WireProfile(id=declared.id, display_name=declared.display_name, backend_kind="openai-compatible",
                        auth_type=declared.auth_type, default_base_url=declared.default_base_url,
                        base_url_env=declared.base_url_env, capabilities=declared.capabilities,
                        data_policy=declared.data_policy, data_policy_note=declared.data_policy_note,
                        hidden=True, stands_alone=True)


class _PortalTransport(httpx.AsyncBaseTransport):
    """The last check, and the only place that holds the credential."""

    def __init__(self, backend: NousPortalBackend, inner: httpx.AsyncBaseTransport):
        self.backend, self.inner = backend, inner

    @property
    def _pool(self):
        """The connections, for ``auxiliary_routes._busy``: a replaced adapter closes when they are idle."""
        return getattr(self.inner, "_pool", None)

    async def _authorized(self, request: httpx.Request) -> str:
        backend = self.backend
        if not data_handling.physical_request_guard_active():
            raise DataHandlingRefused("Nous Portal answers governed turns only")
        try:
            body = json.loads(request.content)
        except ValueError:
            body = None
        if (request.method != "POST" or str(request.url) != backend.base_url + "/chat/completions"
                or not isinstance(body, dict) or body.get("model") != backend.model
                or body.get("tags") != list(nous_portal.TAGS) or "user" in body or "metadata" in body
                or any(name in request.headers for name in ("authorization", "cookie", "proxy-authorization"))):
            raise DataHandlingRefused("the Nous Portal request changed before it was sent")
        try:
            access, stale = await asyncio.to_thread(nous_portal.present, backend.model, backend.generation)
            if stale:
                await nous_portal.renew()
                await data_handling.check_physical_request(request)      # the turn may have ended meanwhile
                access, stale = await asyncio.to_thread(nous_portal.present, backend.model, backend.generation)
                if stale:
                    raise nous_portal.SignInEnded()
        except nous_portal.PortalError as exc:
            raise PortalRefused(exc) from None
        return access

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        try:
            access = await self._authorized(request)
            wire = httpx.Request("POST", request.url, content=request.content, headers={
                "Authorization": f"Bearer {access}", "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream", "Accept-Encoding": "identity",
            }, extensions={"timeout": request.extensions["timeout"]} if "timeout" in request.extensions else {})
            cloud_ledger.follow(request, wire)
        except BaseException as exc:
            cloud_ledger.never_sent(request)
            _record(PROVIDER, request, allowed=False, reason="refused before it was sent")
            if isinstance(exc, DataHandlingRefused):
                data_handling.remember_refusal(exc)     # the turn says this, not "the call failed"
            raise
        entry = physical_transport_entry(request)
        show_wire_request(wire)
        try:
            response = await self.inner.handle_async_request(wire)
        finally:
            wire.headers.pop("authorization", None)     # out of response hooks and diagnostics
            _record(PROVIDER, request, allowed=True)
            record_dispatch(PROVIDER, request, entry=entry)
        if response.status_code == 401:
            await asyncio.to_thread(nous_portal.refused, access)
        elif response.status_code < 400:
            await asyncio.to_thread(nous_portal.accepted, access)
        return response

    async def aclose(self) -> None:
        await self.inner.aclose()


async def _counted_at_the_transport(request: httpx.Request) -> None:
    mark_custom_request(request)


class NousPortalBackend(OpenRouterBackend):
    """One consent, one account, one model."""

    def __init__(self, model: str, generation: str, base_url: str, *, transport: httpx.AsyncBaseTransport | None = None):
        base_url = base_url.rstrip("/")
        profile = _wire_profile()
        if transport is None:
            trust = verify_for(PROVIDER, base_url)
            if trust is False and httpx.URL(base_url).scheme == "https":
                raise nous_portal.PortalError("unverified_tls", "TLS verification is off for it, and it is used only with it")
            transport = outbound.transport(verify=trust, public=base_url == profile.default_base_url)
        self.model, self.generation = model, generation
        client = llm_async_client(
            PROVIDER, base_url=base_url, transport=_PortalTransport(self, transport), timeout=_TIMEOUT,
            follow_redirects=False, trust_env=False, event_hooks={"request": [_counted_at_the_transport]})
        super().__init__("", base_url=base_url, client=client, profile=profile)

    def context_window(self, model: str) -> int | None:
        row = nous_portal.chosen()
        return row["context"] if row is not None and row["id"] == model else None

    def _shape(self, payload: dict, block: dict | None, *, profile=None) -> dict:
        shaped = super()._shape(payload, block, profile=profile)
        shaped.pop("user", None)                # a sub-agent's own request may carry one
        return shaped

    async def generate_stream(self, model, prompt, system="", max_tokens=1024, temperature=0.7,
                              on_token=None, on_activity=None) -> str:
        """Written as it arrives, over the same wire as a turn with tools."""
        async def seen(piece):
            if on_activity is not None:
                on_activity()
            if on_token is not None:
                await _emit(on_token, piece)

        turn = await self.generate_tool_turn(
            model, [{"role": "system", "content": system}, {"role": "user", "content": prompt}], [],
            max_tokens, temperature, on_token=seen)
        if not is_backend_failure_reply(turn.content):
            report_text_usage(turn.usage)
        return turn.content


def on_portal(backend: object) -> NousPortalBackend | None:
    """The portal's adapter behind *backend* (the guardrails wrap one), or None."""
    native = getattr(backend, "_backend", None) or backend
    return native if isinstance(native, NousPortalBackend) else None


def backend_for(router: object, model: str) -> NousPortalBackend:
    """The router's adapter for *model*, built again when the consent, the account, the model or the
    address changed. Raises ``PortalError`` with the reason when it may not be used."""
    from .auxiliary_routes import retire

    identity = (model, *nous_portal.binding(model))
    cache = getattr(router, "_auxiliary_backends", None)
    if cache is None:
        cache = router._auxiliary_backends = {}     # the router closes what is in here
    held = cache.get(PROVIDER)
    if held is not None and held[0] == identity:
        return held[1]
    backend = NousPortalBackend(*identity)
    cache[PROVIDER] = (identity, backend)
    if held is not None:
        retire(router, held[1])
    return backend


def require_current(backend: NousPortalBackend, model: str) -> None:
    """The consent, account and model *backend* was built for are still the owner's choice."""
    try:
        nous_portal.binding(model, backend.generation)
    except nous_portal.PortalError as exc:
        raise PortalRefused(exc) from None


__all__ = ["NousPortalBackend", "backend_for", "on_portal", "require_current"]
