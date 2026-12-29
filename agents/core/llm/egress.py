"""egress.py — DRA-23: record model-backend HTTP traffic in the H23.16 egress ledger.

The plugin choke point (`core/http_client.py`) feeds `EGRESS_MONITOR` for every plugin
request, and the HUD network panel plus the support bundle present that ledger's
``external_egress_total`` / ``clean`` as proof this install is local-first. Every LLM
backend, though, dialled its own bare ``httpx.AsyncClient``, so a turn answered by
Anthropic or Gemini left the machine without the ledger seeing a thing: the panel could
read "0 external — local-only ✓" while a cloud model answered every question.

`llm_async_client` is the one constructor those backends use instead. It verifies
against the one TLS trust anchor (H504, ``agents/core/tls_trust.verify_for``) and hangs an
httpx request event hook on the client, so the recorded host is the host actually dialled
rather than a guess made from config, and the hook fires for streaming and non-streaming
requests alike.

Scope is deliberate: **anything that carries a prompt, an image, or a model credential**.
The localhost control-plane pollers — router health checks, `ollama_control`,
`lmstudio_control`, `local_model_inventory` — are left out on purpose. They carry no
prompt content and run on a timer, so recording them would flood the 1000-entry ring
buffer and evict the events that matter.

Rows are namespaced ``llm:<provider id>``. LLM backends have no plugin manifest, so the
only thing that gates them here is H368's host-mandated protocol (``host_protocol``): a
host that accepts one protocol only (``api.anthropic.com``, the ``api.openai.com``
family, ``bedrock-runtime.<region>.amazonaws.com``) is never sent another one. That check
runs in the same hook, before the transport, and a refusal is recorded as a row with
``allowed=False`` and the reason — the request, and the credential in its auth header,
never left. Every other row is ``allowed=True`` for an outbound attempt; an
admitted transport failure after entry carries a ``possibly sent`` reason
because a response timeout cannot prove zero bytes left. `EgressMonitor._local_only_violations` looks each row up in
``BUILTIN_PLUGINS``, misses on the ``llm:`` prefix, and therefore cannot turn a
legitimate cloud call into a fabricated plugin violation.
"""

from __future__ import annotations

import logging

import httpx

from agents.core import subagent_budget
from agents.core.observability.egress_monitor import EGRESS_MONITOR, request_port
from agents.core.outbound import client_options, sync_client_options

from . import cloud_ledger, committee_budget
from .gpu_handoff import attend
from .host_protocol import HostProtocolRefused, protocol_refusal
from .local_keys import KEYS as LOCAL_KEYS
from .local_keys import authorize, authorize_sync
from .request_events import watch_requests
from .wire_witness import show_wire_request

logger = logging.getLogger("jarvis.llm.egress")

_ADMITTED_REQUEST = object()
_CUSTOM_REQUEST = object()


def mark_admitted_request(request: httpx.Request) -> None:
    request.extensions["nerva.admitted"] = _ADMITTED_REQUEST


def is_admitted_request(request: httpx.Request) -> bool:
    return request.extensions.get("nerva.admitted") is _ADMITTED_REQUEST


def mark_custom_request(request: httpx.Request) -> None:
    request.extensions["nerva.custom"] = _CUSTOM_REQUEST


def is_custom_request(request: httpx.Request) -> bool:
    return request.extensions.get("nerva.custom") is _CUSTOM_REQUEST


def _record(backend: str, request: httpx.Request, *, allowed: bool, reason: str = "") -> None:
    # Observability must never break generation — mirrors `_record_egress`.
    try:
        from agents.core.http_client import host_is_local

        from .data_handling import current_auxiliary_task

        host = (request.url.host or "").lower().rstrip(".")
        task = current_auxiliary_task()
        EGRESS_MONITOR.record(
            f"llm:{backend}",
            host,
            request.method,
            allowed=allowed,
            local=host_is_local(host),
            port=request_port(request.url.scheme, request.url.port),
            reason=reason,
            **({"task": task} if task else {}),
        )
    except Exception:
        logger.debug("a model request was not listed (backend=%s)", backend, exc_info=True)


def _refuse_ended_key(backend: str, request: httpx.Request) -> None:
    """H254 — stop a request that carries a key its external secret source has ended. A
    backend holds the key it was built with, so a rotation or a revocation is enforced
    here, not only at the next detect(). The key of a model request is in its address or a
    header; the body is the conversation, and is not searched."""
    from agents.core.security.secret_sources.leases import WithdrawnCredential, refuse_withdrawn

    try:
        refuse_withdrawn(request.url, request.headers.items())
    except WithdrawnCredential as exc:
        _record(backend, request, allowed=False, reason=str(exc))
        raise


def _over_limit(backend: str, request: httpx.Request, exc: Exception) -> Exception:
    """H370 — the request does not fit in what is left of the daily limit, so it stays here."""
    from agents.core.turn_notices import record_turn_notice

    from .data_handling import DailyLimitRefused, TurnCostRefused, remember_refusal

    for_turn = isinstance(exc, cloud_ledger.OverTurnLimit)                  # H286
    refused = (TurnCostRefused if for_turn else DailyLimitRefused)(str(exc))
    _record(backend, request, allowed=False, reason="cloud limit for one answer" if for_turn else "daily cloud limit")
    record_turn_notice("turn_cloud_spend" if for_turn else "daily_cloud_spend", str(exc))
    remember_refusal(refused)
    return refused


def _over_child_limit(backend: str, request: httpx.Request, why: str) -> Exception:
    """H608 — a sub-agent's own cost limit. The amount the daily ledger set aside is given back."""
    from .data_handling import ChildBudgetRefused, remember_refusal

    refused = ChildBudgetRefused(f"the sub-agent's cost limit: {why}")
    cloud_ledger.never_sent(request)
    _record(backend, request, allowed=False, reason="sub-agent cost limit")
    remember_refusal(refused)
    return refused


def _over_committee_budget(backend: str, request: httpx.Request, why: str) -> Exception:
    """H419 — one member of a committee does not fit in its preset's budget. The amount the daily
    ledger set aside is given back. The scope does not remember this one: another member may fit."""
    from .data_handling import CommitteeBudgetRefused

    cloud_ledger.never_sent(request)
    _record(backend, request, allowed=False, reason="committee budget")
    return CommitteeBudgetRefused(why)


async def _answered(response: httpx.Response) -> None:
    cloud_ledger.answered(response)


def _key_watch(backend: str):
    """H290: what a provider's answer says about the key that was sent."""
    async def _hook(response: httpx.Response) -> None:
        from agents.core.credential_states import watch

        await watch(backend, response, model=True)

    return _hook


def _recorder(backend: str, protocol_backend: str | None = None, client_ref=None):
    """Build the async httpx request hook: refuse a protocol/host mismatch, then record.

    httpx runs request hooks before each dispatch — including every hop of a followed
    redirect — so a raise here means the transport never sees the request.
    """

    async def _hook(request: httpx.Request) -> None:
        # H513: context-local guard rechecks each physical send, including retries.
        # Direct clients without a routed scope retain their existing contract.
        from .data_handling import check_physical_request
        try:
            from .physical_local import check_physical_local_request
            check_physical_local_request(request, client_ref[0] if client_ref else None, backend)
            await check_physical_request(request)
        except Exception:
            _record(backend, request, allowed=False, reason="routed data-handling gate refused")
            raise
        _refuse_ended_key(backend, request)
        reason = protocol_refusal(protocol_backend or backend, request.url)
        if reason:
            _record(backend, request, allowed=False, reason=reason)
            raise HostProtocolRefused(reason)
        marked = is_admitted_request(request) or is_custom_request(request)
        try:
            await cloud_ledger.admit(request, backend, trace=not marked)
        except cloud_ledger.OverLimit as exc:
            raise _over_limit(backend, request, exc) from None
        if why := await subagent_budget.admit(request, backend):
            raise _over_child_limit(backend, request, why)
        if why := committee_budget.admit(request, backend):
            raise _over_committee_budget(backend, request, why)
        # Admitted sends account at their leased transport. Ambiguous failures
        # after transport entry count as possible egress; this hook still
        # enforces data and host protocol before transport entry.
        if not marked:
            _record(backend, request, allowed=True)
            from agents.core.turn_usage import record_dispatch
            show_wire_request(request)
            record_dispatch(backend, request)

    _hook._nerva_egress_recorder = True
    return _hook


def llm_async_client(backend: str, *, own_pool: bool = False, **kwargs) -> httpx.AsyncClient:
    """An ``httpx.AsyncClient`` whose requests land in the egress ledger.

    All other kwargs (``base_url``, ``timeout``, …) pass straight through, so callers
    keep the timeouts they already tuned. The ledger hook is appended last, so it sees
    the request exactly as it is about to be dispatched. *own_pool* is for an adapter that
    reports each key's outcome to its key pool itself.
    """
    from .quota import request_hook, response_hook

    event_hooks = dict(kwargs.pop("event_hooks", None) or {})
    client_ref = [None]
    # H373: the shared 429 guard refuses first (a refused request never left, so it is not
    # an egress row); every cloud response's quota headers are then recorded.
    keyed = [authorize] if backend in LOCAL_KEYS else []        # H382: before every check, so they see it
    event_hooks["request"] = [*keyed, *event_hooks.get("request", []), request_hook(backend),
                              _recorder(backend, client_ref=client_ref)]
    event_hooks["response"] = [*event_hooks.get("response", []), _answered,
                               response_hook(backend, own_pool=own_pool), _key_watch(backend)]
    # H504, H281: every model client verifies against the one trust anchor and takes the
    # owner's way out. httpx reads neither a proxy nor SSL_CERT_FILE on its own: with
    # HTTP_PROXY set and no NO_PROXY it would send the local model's prompts to the proxy.
    # A test's own transport, or a caller's own verify, is left alone.
    if kwargs.get("transport") is None:
        _owners_way(backend, kwargs, client_options)
    client = httpx.AsyncClient(event_hooks=event_hooks, **kwargs)
    client_ref[0] = client
    attend(client)                          # H515: an answer waits while a picture has the graphics card
    watch_requests(client, backend)         # H567: model.requested, model.completed, model.failed
    return client


def llm_sync_request_hook(backend):
    """Sync embedding SDK/client hook: policy and host protocol before transport."""
    def hook(request):
        from .data_handling import check_physical_request_sync

        if backend in LOCAL_KEYS:
            authorize_sync(request)             # H382
        try:
            check_physical_request_sync(request)
        except Exception:
            _record(backend, request, allowed=False, reason="routed data-handling gate refused")
            raise
        _refuse_ended_key(backend, request)
        reason = protocol_refusal(backend, request.url)
        if reason:
            _record(backend, request, allowed=False, reason=reason)
            raise HostProtocolRefused(reason)
        try:
            cloud_ledger.admit_sync(request, backend)
        except cloud_ledger.OverLimit as exc:
            raise _over_limit(backend, request, exc) from None
        if why := subagent_budget.admit_sync(request, backend):
            raise _over_child_limit(backend, request, why)
        if why := committee_budget.admit(request, backend):
            raise _over_committee_budget(backend, request, why)
        _record(backend, request, allowed=True)
        from agents.core.turn_usage import record_dispatch
        record_dispatch(backend, request)
    hook._nerva_sync_provider = backend
    return hook


def llm_sync_client(backend, **kwargs):
    """Owned synchronous model client with the same trust anchor and egress ledger."""
    hooks = dict(kwargs.pop("event_hooks", None) or {})
    hooks["request"] = [*hooks.get("request", []), llm_sync_request_hook(backend)]
    if kwargs.get("transport") is None:
        _owners_way(backend, kwargs, sync_client_options)
    return httpx.Client(event_hooks=hooks, **kwargs)


def _owners_way(backend, kwargs, options) -> None:
    from agents.core.tls_trust import verify_for

    base_url = kwargs.get("base_url")
    trust = kwargs.pop("verify") if "verify" in kwargs else verify_for(backend, base_url)
    kwargs.update(options(verify=trust, base_url=base_url, public=not base_url or _its_own_address(backend, base_url)))


def _its_own_address(backend: str, base_url: object) -> bool:
    """The address of this provider that Nerva ships, not one the owner wrote."""
    from .providers import get_profile

    try:
        shipped = get_profile(backend).default_base_url or ""
    except KeyError:
        return False
    return str(base_url).rstrip("/") == shipped.rstrip("/") != ""
