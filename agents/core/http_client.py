"""
http_client.py — Centralized HTTP client for all plugins.

Provides a single PluginHTTPClient class that wraps httpx.AsyncClient with:
- Consistent default timeouts (connect=5s, read=30s, total=60s)
- Per-plugin CircuitBreaker from the resilience module
- Integration with @resilient_call for retry + exponential backoff
- Async context manager support

Usage:
    async with PluginHTTPClient.for_plugin("weather") as client:
        resp = await client.get("https://wttr.in/London")

    # Or reuse a cached instance:
    client = PluginHTTPClient.for_plugin("weather")
    resp = await client.get("https://wttr.in/London")
"""

import asyncio
import logging
import ssl
import time
from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Optional
from urllib.parse import urljoin, urlparse

import httpx

from . import outbound
from .observability.egress_monitor import EGRESS_MONITOR, request_port
from .resilience import CircuitBreaker, get_circuit_breaker

logger = logging.getLogger("jarvis.http_client")

_CROSS_ORIGIN_SAFE_HEADERS = frozenset({"accept", "user-agent", "host"})
_CROSS_ORIGIN_EXTENSION = "nerva_cross_origin_redirect"

# B3 — durable audit of a strict-egress *downgrade* (JARVIS_STRICT_EGRESS=0 allowing a
# policy violation). The orchestrator installs an AuditLogger adapter at boot; None = no-op
# (the egress monitor still records the call live either way). Decoupled by design — this
# low-level module never imports the security event types.
_EGRESS_AUDIT_SINK = None


def set_egress_audit_sink(sink) -> None:
    """Install the durable audit sink for strict-egress downgrades. ``sink(plugin, violation)``."""
    global _EGRESS_AUDIT_SINK
    _EGRESS_AUDIT_SINK = sink


# ORIZONT-24 K1 wave-2 — route policy-passing egress through the Action Kernel. The
# orchestrator installs a hook ``(plugin, method, url, host) -> reason|None`` bound to
# kernel.authorize; a non-empty reason BLOCKS the call (kill-switch engaged / over-budget /
# runaway loop). None = no kernel (default). Decoupled by design — this low-level module
# never imports the kernel; the hook itself no-ops unless JARVIS_ACTION_KERNEL is set.
_EGRESS_KERNEL_HOOK = None


def set_egress_kernel_hook(hook) -> None:
    """Install the wave-2 egress→kernel authorization hook, or ``None`` to remove it.

    ``hook(plugin, method, url, host)`` returns a deny-reason ``str`` (block) or a falsy
    value (allow)."""
    global _EGRESS_KERNEL_HOOK
    _EGRESS_KERNEL_HOOK = hook


# H610: the permission gate of the running hub. It holds what is in force of each manifest: whether the
# plugin is on, and nothing that an update added and the owner has not reviewed. None: the manifests as shipped.
_PLUGIN_GATE = None


def set_plugin_gate(gate) -> None:
    """Install the running hub's ``PermissionGate``, or ``None`` to remove it."""
    global _PLUGIN_GATE
    _PLUGIN_GATE = gate


def plugin_refusal(plugin_name: str) -> str:
    """Why the running hub lets nothing of *plugin_name* onto the network; "" when it may."""
    return "" if _PLUGIN_GATE is None else _PLUGIN_GATE.refusal(plugin_name)


# Default timeouts applied to all plugin HTTP calls
DEFAULT_CONNECT_TIMEOUT = 5.0
DEFAULT_READ_TIMEOUT = 30.0
DEFAULT_TOTAL_TIMEOUT = 60.0

# Registry of per-plugin clients (cached for reuse)
_clients: dict[str, "PluginHTTPClient"] = {}


class PluginEgressError(PermissionError):
    """A plugin HTTP request violated its manifest's network policy (F-07)."""


class EndedKeyRefused(PluginEgressError):
    """The request carried a key that has ended (H254). The service did not fail, so the
    circuit breaker does not count it: the next key must not find the breaker open."""


def name_lookup_failed(exc: BaseException) -> bool:
    """Whether a refusal only says that the name could not be looked up: a network fault."""
    said = str(exc)
    return "DNS resolution failed" in said or "empty DNS answer" in said


def _stopped_here(exc: Exception) -> bool:
    """A rule of this hub, or an ended key, stopped the request: the service did not fail. Counted
    by the breaker, it would make later requests look like a busy service (D24)."""
    if isinstance(exc, EndedKeyRefused):
        return True
    return (isinstance(exc, PluginEgressError) and not name_lookup_failed(exc)
            and "redirect cap" not in str(exc))


@dataclass(frozen=True, slots=True)
class PinnedTarget:
    """A logical URL and the one resolver-validated IP that may receive its bytes."""

    logical_url: str
    dial_url: str
    host_header: str
    sni_hostname: str
    pool_key: tuple[str, str, int, str]


def _host_is_local(host: str) -> bool:
    """True if *host* is loopback / private / link-local / mDNS (.local) — i.e. LAN."""
    if not host:
        return False
    host = host.lower().rstrip(".")
    if host == "localhost" or host.endswith(".local"):
        return True
    import ipaddress
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_private or ip.is_loopback or ip.is_link_local
    except ValueError:
        pass
    # Hostname (not a literal IP): resolve best-effort; all addresses must be local.
    import socket
    try:
        ips = {info[4][0] for info in socket.getaddrinfo(host, None)}
    except Exception:
        return False
    if not ips:
        return False
    for ip in ips:
        try:
            a = ipaddress.ip_address(ip)
        except ValueError:
            return False
        if not (a.is_private or a.is_loopback or a.is_link_local):
            return False
    return True


_local_flag_cache: dict[str, tuple[float, bool]] = {}
_LOCAL_FLAG_TTL = 300.0


def _host_is_local_cached(host: str) -> bool:
    """TTL-cached wrapper for the network-monitor's ``local`` flag.

    ``_host_is_local`` does a blocking, uncached ``getaddrinfo`` for any
    non-literal hostname; that ran on the event loop for *every* outbound plugin
    request. This flag only annotates the egress ledger (not egress enforcement,
    which keeps calling ``_host_is_local`` directly), so a bounded-stale answer
    is fine.
    """
    if not host:
        return False
    now = time.monotonic()
    hit = _local_flag_cache.get(host)
    if hit is not None and now - hit[0] < _LOCAL_FLAG_TTL:
        return hit[1]
    val = _host_is_local(host)
    _local_flag_cache[host] = (now, val)
    return val


def host_is_local(host: str) -> bool:
    """Public name for the ledger's local/LAN classifier (DRA-23).

    `agents/core/llm/egress.py` annotates model-backend traffic with the same TTL-cached,
    non-blocking answer the plugin choke point uses, rather than duplicating
    `getaddrinfo` in a second place where the two could disagree.
    """
    return _host_is_local_cached(host)


def _host_of(url: str) -> str:
    """Best-effort hostname from a URL, lower-cased and trailing-dot-stripped."""
    from urllib.parse import urlparse
    try:
        return (urlparse(url).hostname or "").lower().rstrip(".")
    except Exception:
        return ""


def _record_egress(plugin: str, host: str, method: str, *, allowed: bool, local: bool,
                   reason: str = "", url: str | None = None) -> None:
    """Feed the H23.16 network monitor. Never raises — observability must not break egress."""
    try:
        parsed = urlparse(url) if url else None
        port = request_port(parsed.scheme, parsed.port) if parsed else None
    except ValueError:
        port = None  # A blocked malformed URL still gets its host-only row.
    try:
        EGRESS_MONITOR.record(plugin, host, method, allowed=allowed, local=local,
                              port=port, reason=reason)
    except Exception as exc:  # pragma: no cover - defensive: monitoring is never load-bearing
        logger.debug(
            "egress monitor record failed (type=%s)",
            type(exc).__name__,
        )


#: The owner's extra TLS trust anchor. Every client below is built ``trust_env=False``
#: (httpx reads no proxy and no certificate file on its own; the way out is ``outbound.py``'s,
#: H281), and therefore verifies against certifi alone — which means that behind a
#: TLS-inspecting proxy or a private CA every outbound call fails, the search backend
#: swallows the error, and ``web_search`` answers ``count: 0``: indistinguishable from
#: "nothing found". ``tls_verify`` names the missing root instead; it lives in
#: ``agents/core/tls_trust.py`` (H504), with the boot validation and the per-target
#: resolver the model backends use, and is re-exported here for its callers.
from agents.core.tls_trust import CA_BUNDLE_ENV, _CA_BUNDLE_FALLBACK_ENV, tls_verify  # noqa: E402,F401


def strict_egress_enabled() -> bool:
    """SEC-5: egress is strict by default; opt out only with an explicit falsy
    ``JARVIS_STRICT_EGRESS``. CDX-12: the hardened profile forces strict and
    ignores the downgrade — that layering stays here, not in env_config."""
    from agents.core.env_config import env_flag
    from .security import hardened
    return hardened.strict_egress_forced() or env_flag("JARVIS_STRICT_EGRESS", True)


@dataclass
class PluginTimeouts:
    """Timeout configuration for a PluginHTTPClient."""
    connect: float = DEFAULT_CONNECT_TIMEOUT
    read: float = DEFAULT_READ_TIMEOUT
    total: float = DEFAULT_TOTAL_TIMEOUT

    def to_httpx_timeout(self) -> httpx.Timeout:
        return httpx.Timeout(
            connect=self.connect,
            read=self.read,
            write=self.total,
            pool=self.total,
        )


def _address_mode(host: str) -> str:
    """Pick the SSRF address class for a host the egress policy already cleared.

    Self-hosted integrations (n8n, SearXNG) are configured with a
    loopback / RFC1918 *literal* — or the reserved name ``localhost`` — and must
    validate in ``lan`` mode, or local-first deployments cannot reach their own
    services (MOONSHOT §5.1). Every other name stays in ``public`` mode on
    purpose: letting an ordinary DNS name opt into ``lan`` merely because it
    currently resolves somewhere private is precisely the rebinding hole the
    SSRF guard exists to close.
    """
    from .security.ssrf import is_private_ip

    if host in {"localhost", "localhost.localdomain", "ip6-localhost", "ip6-loopback"}:
        return "lan"
    return "lan" if is_private_ip(host) else "public"


class PluginHTTPClient:
    """
    Centralized async HTTP client for plugins.

    Wraps httpx.AsyncClient with consistent default timeouts and a per-plugin
    CircuitBreaker.  The @resilient_call decorator (used by plugin methods)
    handles retry + backoff — this class provides the underlying HTTP transport.

    Thread/task safety: each plugin keeps its own httpx.AsyncClient (not shared
    across plugins) so connection pools stay bounded.
    """

    def __init__(
        self,
        plugin_name: str,
        timeouts: Optional[PluginTimeouts] = None,
        circuit_breaker: Optional[CircuitBreaker] = None,
        *,
        resolver: Callable[..., tuple[list[str], Optional[str]]] | None = None,
        transport_factory: Callable[[PinnedTarget], httpx.AsyncBaseTransport] | None = None,
        verify: Optional[ssl.SSLContext] = None,
    ):
        self.plugin_name = plugin_name
        #: An ``ssl.SSLContext`` that replaces the default trust store for this client's
        #: pinned dials (H547: a per-server CA bundle or client certificate). Only a
        #: context is accepted, never ``False``: the caller builds it from the default
        #: store, so it verifies.
        if verify is not None and not isinstance(verify, ssl.SSLContext):
            raise TypeError("verify must be an ssl.SSLContext")
        self._verify_override = verify
        self.timeouts = timeouts or PluginTimeouts()
        self.circuit_breaker = circuit_breaker or get_circuit_breaker(
            f"http_client:{plugin_name}"
        )
        self._client: Optional[httpx.AsyncClient] = None
        self._resolver = resolver
        self._transport_factory = transport_factory
        self._pinned_clients: dict[tuple[str, str, int, str], httpx.AsyncClient] = {}
        self._pinned_targets: list[PinnedTarget] = []

    # ── Factory ────────────────────────────────────────────────────

    @classmethod
    def for_plugin(
        cls,
        plugin_name: str,
        timeouts: Optional[PluginTimeouts] = None,
        circuit_breaker: Optional[CircuitBreaker] = None,
    ) -> "PluginHTTPClient":
        """
        Return (or create and cache) a PluginHTTPClient for *plugin_name*.

        The same CircuitBreaker instance is reused across calls so the breaker
        state persists between requests.
        """
        if plugin_name not in _clients:
            _clients[plugin_name] = cls(
                plugin_name=plugin_name,
                timeouts=timeouts,
                circuit_breaker=circuit_breaker,
            )
        return _clients[plugin_name]

    def use_transport(self, factory: Callable[[PinnedTarget], httpx.AsyncBaseTransport]) -> None:
        """Dial through *factory* from the next connection on (H101: the owner's proxy for one
        plugin). The egress policy, the address check and the ledger stay in front of it."""
        self._transport_factory = factory

    # ── Underlying httpx client ────────────────────────────────────

    def _get_client(self) -> httpx.AsyncClient:
        """Return the legacy client for lifecycle compatibility, never for egress I/O."""
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                timeout=self.timeouts.to_httpx_timeout(),
                trust_env=False,
                verify=tls_verify(),
            )
        return self._client

    async def _refuse_removed_key(self, request: httpx.Request) -> None:
        """H372: a model provider's key that the owner removed leaves with no plugin either
        (cloud images and video, the cloud-LLM fallback), whatever still names it."""
        from agents.core.llm.key_pools import refuse_removed_key

        refuse_removed_key(self.plugin_name, request)

    async def _note_key_outcome(self, response: httpx.Response) -> None:
        """H372: a provider that refuses a model key refused it for every feature, so the key
        rests in its pool and the next request takes another one."""
        from agents.core.llm.key_pools import note_outcome, read_refusal

        try:
            await read_refusal(response)
            note_outcome(self.plugin_name, response)
        except Exception as exc:  # noqa: BLE001 — the plugin still gets its answer
            logger.warning("a provider's answer could not be noted in its pool (type=%s)", type(exc).__name__)

    async def _note_credential(self, response: httpx.Response) -> None:
        """H290: what this answer says about the key or sign-in the request carried."""
        from .credential_states import watch

        await watch(self.plugin_name, response)

    # ── Egress policy (F-07) ───────────────────────────────────────
    def _running_gate(self):
        """H610: the gate whose manifests are in force. A probe that judges the shipped manifests has none."""
        return _PLUGIN_GATE

    def _manifest_mode(self, url: str) -> str:
        """Enforce the plugin manifest's network policy on an outbound URL.

        Looks up the plugin's manifest (by exact id). Plugins with no manifest
        (internal/ad-hoc clients) are unaffected. ``NONE`` always blocks — a
        no-network plugin making an HTTP call is unambiguously wrong. For ``LAN``
        and ``RESTRICTED`` a host outside the policy is **blocked by default**
        (SEC-5); set ``JARVIS_STRICT_EGRESS=0`` to downgrade to a warning (escape
        hatch if a new host needs allowlisting). ``FULL`` is unrestricted by
        declaration.
        """
        try:
            from agents.core.plugin_gate import (
                BUILTIN_PLUGINS, NetworkAccess, host_in_allowlist, dynamic_domains,
            )
        except Exception:
            return "public"
        gate = self._running_gate()
        manifest = (gate.plugins if gate is not None else {}).get(self.plugin_name) or BUILTIN_PLUGINS.get(self.plugin_name)
        if manifest is None:
            return "public"
        if gate is not None and (refused := gate.refusal(self.plugin_name)):
            raise PluginEgressError(f"egress blocked: {refused}")
        note = gate.waits_note(self.plugin_name) if gate is not None else ""
        na = manifest.network_access
        if na == NetworkAccess.FULL:
            return "public"
        from urllib.parse import urlparse
        host = (urlparse(url).hostname or "").lower().rstrip(".")
        if na == NetworkAccess.NONE:
            raise PluginEgressError(
                f"egress blocked: plugin '{self.plugin_name}' has no network access (tried {host or url}){note}"
            )
        if na == NetworkAccess.LAN:
            return "lan"
        elif na == NetworkAccess.RESTRICTED:
            # SEC-5b: static allowlist ∪ hosts registered at init for config/env-
            # driven plugins (n8n, SearXNG).
            allowed = manifest.allowed_domains + dynamic_domains(self.plugin_name)
            if host and host_in_allowlist(host, allowed):
                return _address_mode(host)
            violation = (f"plugin '{self.plugin_name}' may not reach '{host}' "
                         f"(allowed: {allowed}){note}")
        else:
            return "public"
        strict = strict_egress_enabled()
        if strict:
            raise PluginEgressError(f"egress blocked: {violation}")
        logger.warning("egress policy violation (JARVIS_STRICT_EGRESS=0, allowing): %s", violation)
        # B3: the downgrade is no longer silent — record a durable, alertable audit event.
        if _EGRESS_AUDIT_SINK is not None:
            try:
                _EGRESS_AUDIT_SINK(self.plugin_name, violation)
            except Exception as exc:  # pragma: no cover - audit must never break egress
                logger.debug(
                    "egress downgrade audit failed (type=%s)",
                    type(exc).__name__,
                )
        return _address_mode(host)

    def _enforce_egress(self, url: str) -> None:
        """Legacy synchronous policy probe; request paths use ``_prepare_target``."""
        mode = self._manifest_mode(url)
        if mode == "lan":
            from .security.ssrf import resolve_and_validate

            host = _host_of(url)
            _ips, error = resolve_and_validate(host, mode="lan")
            if error:
                raise PluginEgressError(f"egress blocked: {error}")

    def _enforce_kernel(self, method: str, url: str, host: str) -> None:
        """ORIZONT-24 K1 wave-2: mediate policy-passing egress through the Action Kernel.

        The manifest policy (``_enforce_egress``) decides *where* a plugin may reach;
        the kernel adds an orthogonal gate that can DENY otherwise-allowed egress
        (kill-switch engaged → no outbound calls, over-budget, runaway loop). Default-off:
        no hook installed → no-op; the hook itself no-ops unless ``JARVIS_ACTION_KERNEL``.

        The experimental kernel gate must never *brick* egress on a bug — the manifest
        policy already ran — so a hook that raises degrades to allow + a visible warning;
        only an explicit deny-reason blocks.
        """
        hook = _EGRESS_KERNEL_HOOK
        if hook is None:
            return
        try:
            reason = hook(self.plugin_name, method, url, host)
        except Exception as exc:  # pragma: no cover - defensive; a kernel bug can't break egress
            logger.warning(
                "egress kernel hook failed (type=%s); allowing (manifest policy already enforced)",
                type(exc).__name__,
            )
            return
        if reason:
            raise PluginEgressError(f"egress blocked by kernel: {reason}")

    def _guard(self, method: str, url: str) -> None:
        """Enforce egress policy AND record the attempt for the network monitor (H23.16).

        Every verb funnels through here so blocked *and* allowed calls land in the
        ledger — that's what lets the HUD prove a local-only plugin made zero outbound
        calls. A blocked call is recorded before re-raising so the attempt is visible.
        """
        host = _host_of(url)
        local = _host_is_local_cached(host)
        try:
            self._enforce_egress(url)
            self._enforce_kernel(method, url, host)   # wave-2: kernel mediation (default-off)
        except PluginEgressError as e:
            _record_egress(self.plugin_name, host, method, allowed=False, local=local,
                           reason=str(e), url=url)
            raise
        _record_egress(self.plugin_name, host, method, allowed=True, local=local, url=url)

    async def _prepare_target(self, method: str, url: str) -> PinnedTarget:
        """Resolve and validate off-loop, then construct the only allowed dial target."""
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower().rstrip(".")
        if parsed.scheme not in {"http", "https"} or not host:
            raise PluginEgressError("egress blocked: unsupported URL")
        try:
            # Owner website refusals are independent of manifest/kernel choices and
            # happen before even the first DNS lookup, including on redirect hops.
            try:
                from .security.website_policy import website_refusal

                website_reason = await asyncio.to_thread(website_refusal, url)
            except Exception:
                website_reason = "website_policy_unavailable"
            if website_reason is not None:
                if type(website_reason) is not str or website_reason not in (
                    "website_blocked", "website_policy_unavailable"
                ):
                    website_reason = "website_policy_unavailable"
                raise PluginEgressError(f"egress blocked: {website_reason}")
            mode = self._manifest_mode(url)
            from .security.ssrf import resolve_and_validate

            resolver = self._resolver or resolve_and_validate
            ips, error = await asyncio.to_thread(resolver, host, mode=mode)
            port = parsed.port or (443 if parsed.scheme == "https" else 80)
            if error and mode == "public" and name_lookup_failed(PluginEgressError(error)) and outbound.takes_unknown(
                    host, port, parsed.scheme):
                # H281: only the owner's proxy knows this name, and it is what connects to it.
                self._enforce_kernel(method, url, host)
                _record_egress(self.plugin_name, host, method, allowed=True, local=False, url=url)
                return PinnedTarget(logical_url=url, dial_url=url, host_header=parsed.netloc.rpartition("@")[2],
                                    sni_hostname=host, pool_key=(parsed.scheme, "", port, host))
            if error or not ips:
                raise PluginEgressError(f"egress blocked: {error or 'empty DNS answer'}")
            normalized_ips = []
            for address in ips:
                validated, literal_error = resolve_and_validate(address, mode=mode)
                if literal_error or not validated:
                    raise PluginEgressError(
                        f"egress blocked: {literal_error or 'empty DNS answer'}"
                    )
                normalized_ips.append(validated[0])
            literal_ip = normalized_ips[0]
            ip_host = f"[{literal_ip}]" if ":" in literal_ip else literal_ip
            netloc = f"{ip_host}:{port}" if parsed.port else ip_host
            dial_url = parsed._replace(netloc=netloc).geturl()
            host_header = host
            if parsed.port and parsed.port not in {80, 443}:
                host_header = f"{host}:{parsed.port}"
            target = PinnedTarget(
                logical_url=url,
                dial_url=dial_url,
                host_header=host_header,
                sni_hostname=host,
                pool_key=(parsed.scheme, literal_ip, port, host),
            )
            self._enforce_kernel(method, url, host)
        except PluginEgressError as exc:
            _record_egress(self.plugin_name, host, method, allowed=False,
                           local=await self._is_local(mode, host) if 'mode' in locals() else False,
                           reason=str(exc), url=url)
            raise
        _record_egress(self.plugin_name, host, method, allowed=True, local=await self._is_local(mode, host), url=url)
        return target

    @staticmethod
    async def _is_local(mode: str, host: str) -> bool:
        """Whether the ledger counts this request as staying here. An address the owner typed
        (``owner``) can be this computer, the network or the internet, so the host decides."""
        if mode == "owner":
            return await asyncio.to_thread(_host_is_local_cached, host)
        return mode == "lan"

    def _pinned_client(self, target: PinnedTarget) -> httpx.AsyncClient:
        client = self._pinned_clients.get(target.pool_key)
        if client is None or client.is_closed:
            transport = self._transport_factory(target) if self._transport_factory else None
            trust = self._verify_override
            if transport is None and outbound.policy().declared:
                transport = outbound.transport(verify=trust)
            client = httpx.AsyncClient(
                timeout=self.timeouts.to_httpx_timeout(),
                follow_redirects=False,
                trust_env=False,
                # Request hooks run after httpx auth/cookie processors and immediately
                # before the pinned transport. A caller or pooled jar cannot reattach
                # credentials after a cross-origin redirect is sanitized here.
                event_hooks={"request": [self._sanitize_cross_origin_request, self._refuse_ended_key,
                                         self._refuse_removed_key],
                             "response": [self._note_key_outcome, self._note_credential]},
                # An injected transport decides its own TLS (that is what makes the
                # SSRF tests hermetic); only a real dial consults the trust store.
                **({} if transport is not None else {"verify": tls_verify() if trust is None else trust}),
                transport=transport,
            )
            self._pinned_clients[target.pool_key] = client
            self._pinned_targets.append(target)
        return client

    @staticmethod
    async def _sanitize_cross_origin_request(request: httpx.Request) -> None:
        if request.extensions.get(_CROSS_ORIGIN_EXTENSION):
            for name in list(request.headers):
                if name.lower() not in _CROSS_ORIGIN_SAFE_HEADERS:
                    del request.headers[name]

    @staticmethod
    def _restrict_cross_origin(headers: dict[str, str], kwargs: dict) -> tuple[dict[str, str], dict]:
        return (
            {name: value for name, value in headers.items()
             if name.lower() in {"accept", "user-agent"}},
            {name: value for name, value in kwargs.items()
             if name not in {"auth", "cookies", "params", "content", "data", "json", "files"}},
        )

    @staticmethod
    def _without_headers(headers: dict[str, str], names: set[str]) -> dict[str, str]:
        return {key: value for key, value in headers.items() if key.lower() not in names}

    @staticmethod
    def _cross_origin(left: str, right: str) -> bool:
        a, b = urlparse(left), urlparse(right)
        return (a.scheme, a.hostname, a.port) != (b.scheme, b.hostname, b.port)

    async def _refuse_ended_key(self, request: httpx.Request) -> None:
        """H254 — a key its external secret source has ended does not leave, even from a
        plugin that was built while it was still good. A request hook of every pinned client,
        so it sees the request as it was built: address, headers and body, and each
        redirect's own."""
        from .security.secret_sources import leases

        def stop(name: str) -> None:
            # _prepare_target recorded the attempt; this row says that it was stopped.
            reason = leases.refusal(name)
            _record_egress(self.plugin_name, str(request.extensions.get("sni_hostname") or request.url.host),
                           request.method, allowed=False, local=_host_is_local(request.url.host),
                           reason=reason, url=str(request.url))
            raise EndedKeyRefused(f"egress blocked: {reason}")

        await leases.check_request(request, stop)

    async def _request_pinned(self, method: str, url: str, **kwargs) -> httpx.Response:
        follow_redirects = bool(kwargs.pop("follow_redirects", False))
        headers = dict(kwargs.pop("headers", {}) or {})
        current_method, current_url = method.upper(), url
        restricted = False
        for hop in range(21):
            target = await self._prepare_target(current_method, current_url)
            request_headers = {**headers, "Host": target.host_header}
            extensions = {**dict(kwargs.pop("extensions", {}) or {}),
                          "sni_hostname": target.sni_hostname,
                          _CROSS_ORIGIN_EXTENSION: restricted}
            response = await self._pinned_client(target).request(
                current_method,
                target.dial_url,
                headers=request_headers,
                extensions=extensions,
                follow_redirects=False,
                **kwargs,
            )
            if not follow_redirects or response.status_code not in {301, 302, 303, 307, 308}:
                return response
            location = response.headers.get("location")
            await response.aclose()
            if not location or hop == 20:
                return response
            next_url = urljoin(current_url, location)
            cross_origin = self._cross_origin(current_url, next_url)
            if cross_origin:
                restricted = True
                headers, kwargs = self._restrict_cross_origin(headers, kwargs)
            if current_method == "POST" and response.status_code in {301, 302, 303}:
                current_method = "GET"
                kwargs = {key: value for key, value in kwargs.items() if key not in {"content", "data", "json", "files"}}
                headers = self._without_headers(headers, {"content-length", "content-type", "transfer-encoding", "expect"})
            elif cross_origin and response.status_code in {307, 308}:
                # Preserve the redirect method but never replay an entity cross-origin.
                kwargs = {key: value for key, value in kwargs.items() if key not in {"content", "data", "json", "files"}}
                headers = self._without_headers(headers, {"content-length", "content-type", "transfer-encoding", "expect"})
            current_url = next_url
        raise PluginEgressError("egress blocked: redirect cap exceeded")

    # ── HTTP methods ───────────────────────────────────────────────

    async def _send(self, method: str, url: str, **kwargs) -> httpx.Response:
        """Shared verb path: breaker check → egress guard → timeout → record.

        Invokes the verb-specific httpx method (``client.get``/``post``/…) so the
        mocked surface in tests is unchanged. The URL is deliberately never logged.
        """
        if self.circuit_breaker.is_open():
            logger.debug(
                "Circuit breaker open for plugin '%s', refusing %s",
                self.plugin_name, method,
            )
            raise RuntimeError(f"Circuit breaker open: plugin={self.plugin_name}")
        kwargs.setdefault("timeout", self.timeouts.to_httpx_timeout())
        try:
            resp = await self._request_pinned(method, url, **kwargs)
            self.circuit_breaker.record_success()
            return resp
        except Exception as exc:
            if not _stopped_here(exc):
                self.circuit_breaker.record_failure()
            raise

    async def get(self, url: str, **kwargs) -> httpx.Response:
        """Perform a GET request with plugin timeouts applied."""
        return await self._send("GET", url, **kwargs)

    async def post(self, url: str, **kwargs) -> httpx.Response:
        """Perform a POST request with plugin timeouts applied."""
        return await self._send("POST", url, **kwargs)

    async def put(self, url: str, **kwargs) -> httpx.Response:
        """Perform a PUT request with plugin timeouts applied."""
        return await self._send("PUT", url, **kwargs)

    async def patch(self, url: str, **kwargs) -> httpx.Response:
        """Perform a PATCH request with plugin timeouts applied."""
        return await self._send("PATCH", url, **kwargs)

    async def delete(self, url: str, **kwargs) -> httpx.Response:
        """Perform a DELETE request with plugin timeouts applied."""
        return await self._send("DELETE", url, **kwargs)

    async def request(self, method: str, url: str, **kwargs) -> httpx.Response:
        """Perform a generic HTTP request with plugin timeouts applied."""
        if self.circuit_breaker.is_open():
            raise RuntimeError(
                f"Circuit breaker open: plugin={self.plugin_name}"
            )
        kwargs.setdefault("timeout", self.timeouts.to_httpx_timeout())
        try:
            resp = await self._request_pinned(method, url, **kwargs)
            self.circuit_breaker.record_success()
            return resp
        except Exception as exc:
            if not _stopped_here(exc):
                self.circuit_breaker.record_failure()
            raise

    @asynccontextmanager
    async def stream(self, method: str, url: str, **kwargs):
        """Open a pinned stream; redirects are opt-in and revalidated per hop."""
        if self.circuit_breaker.is_open():
            raise RuntimeError(f"Circuit breaker open: plugin={self.plugin_name}")
        follow_redirects = bool(kwargs.pop("follow_redirects", False))
        headers = dict(kwargs.pop("headers", {}) or {})
        current_method, current_url = method.upper(), url
        restricted = False
        for hop in range(21):
            target = await self._prepare_target(current_method, current_url)
            context = self._pinned_client(target).stream(
                current_method,
                target.dial_url,
                headers={**headers, "Host": target.host_header},
                extensions={**dict(kwargs.pop("extensions", {}) or {}),
                            "sni_hostname": target.sni_hostname,
                            _CROSS_ORIGIN_EXTENSION: restricted},
                follow_redirects=False,
                **kwargs,
            )
            response = await context.__aenter__()
            if not follow_redirects or response.status_code not in {301, 302, 303, 307, 308}:
                try:
                    self.circuit_breaker.record_success()
                    yield response
                except Exception:
                    self.circuit_breaker.record_failure()
                    raise
                finally:
                    await context.__aexit__(None, None, None)
                return
            location = response.headers.get("location")
            await context.__aexit__(None, None, None)
            if not location or hop == 20:
                self.circuit_breaker.record_success()
                return
            next_url = urljoin(current_url, location)
            cross_origin = self._cross_origin(current_url, next_url)
            if cross_origin:
                restricted = True
                headers, kwargs = self._restrict_cross_origin(headers, kwargs)
            if current_method == "POST" and response.status_code in {301, 302, 303}:
                current_method = "GET"
                kwargs = {key: value for key, value in kwargs.items() if key not in {"content", "data", "json", "files"}}
                headers = self._without_headers(headers, {"content-length", "content-type", "transfer-encoding", "expect"})
            elif cross_origin and response.status_code in {307, 308}:
                kwargs = {key: value for key, value in kwargs.items() if key not in {"content", "data", "json", "files"}}
                headers = self._without_headers(headers, {"content-length", "content-type", "transfer-encoding", "expect"})
            current_url = next_url
        raise PluginEgressError("egress blocked: redirect cap exceeded")

    # ── Lifecycle ──────────────────────────────────────────────────

    async def close(self):
        """Close the underlying httpx client and remove from registry.

        Gracefully ignores RuntimeError raised when the event loop is already
        shutting down (e.g. during test teardown).
        """
        if self._client and not self._client.is_closed:
            try:
                await self._client.aclose()
            except RuntimeError:
                # Event loop may already be closed during teardown — ignore.
                pass
        for client in list(self._pinned_clients.values()):
            if not client.is_closed:
                try:
                    await client.aclose()
                except RuntimeError:
                    pass
        self._pinned_clients.clear()
        self._pinned_targets.clear()
        # Only the registered instance leaves the registry: a temporary client built
        # under the same name (a test transport) must not evict the shared one.
        if _clients.get(self.plugin_name) is self:
            _clients.pop(self.plugin_name, None)

    async def __aenter__(self) -> "PluginHTTPClient":
        return self

    async def __aexit__(self, *args):
        await self.close()

    def __repr__(self) -> str:
        cb_state = self.circuit_breaker.state
        return (
            f"PluginHTTPClient(plugin={self.plugin_name!r}, "
            f"timeouts={self.timeouts}, cb_state={cb_state!r})"
        )


class RequiredEgressHTTPClient(PluginHTTPClient):
    """Pinned transport with mandatory, request-scoped authorization.

    Privileged remote reads supply a live kernel callback instead of relying on
    the optional process-wide hook. Only an explicit ``None`` result permits a
    request; failures remain visible in the shared egress ledger. Manifest,
    DNS/IP, TLS and redirect checks all remain in the base transport.
    """

    def __init__(
        self,
        *args,
        authorize_egress: Callable[[str, str, str, str], str | None],
        **kwargs,
    ):
        if not callable(authorize_egress):
            raise ValueError("required authorization must be callable")
        self._authorize_egress = authorize_egress
        super().__init__(*args, **kwargs)

    def _enforce_kernel(self, method: str, url: str, host: str) -> None:
        try:
            result = self._authorize_egress(self.plugin_name, method, url, host)
        except Exception:
            raise PluginEgressError("egress blocked: required authorization failed") from None
        if result is not None:
            raise PluginEgressError("egress blocked: required authorization refused")


async def close_all() -> None:
    """Close every registered per-plugin HTTP client (AUD-18 leak closure).

    Each pooled :class:`PluginHTTPClient` holds a long-lived ``httpx.AsyncClient``;
    on graceful shutdown the orchestrator calls this to drain them all. Best-effort
    and order-independent: iterate a snapshot (each ``close()`` mutates ``_clients``)
    and swallow per-client errors so shutdown never raises.
    """
    for client in list(_clients.values()):
        try:
            await client.close()
        except Exception as exc:
            logger.debug(
                "plugin http client close failed (type=%s)",
                type(exc).__name__,
            )
