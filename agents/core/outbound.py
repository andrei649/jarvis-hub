"""outbound.py: the way out of this computer, declared once (H281).

Some networks let nothing out except through a proxy, and some proxies open the encrypted traffic and sign it
again with a certificate of their own. The owner says both once, and each connection the hub opens asks here.

* **The proxy.** ``NERVA_PROXY``, an ``http://`` or ``https://`` address. Without it, what this computer declares
  for every program applies: ``HTTPS_PROXY``, ``HTTP_PROXY`` and ``ALL_PROXY``, or the system's own settings on
  macOS and Windows. ``NERVA_PROXY=direct`` is no proxy, whatever the computer declares.
* **What goes straight.** This computer and the home network, always, and no setting changes that: the local model
  reads whole conversations, over plain HTTP. ``NERVA_NO_PROXY`` and ``NO_PROXY`` add to it.
* **The trust.** Every connection verifies against the anchor of ``tls_trust.py`` (``NERVA_CA_BUNDLE``), the one to
  an ``https://`` proxy too.

A declared proxy that cannot be used stops what would go through it; nothing falls back to a straight connection.
Its address can hold a user name and a password. They go to the proxy, and into no log line, error, answer,
network row or program.

A name is looked up here before the proxy hears of it, and refused when it leads into the home network, as without
a proxy. The proxy is then given the name, not the address, and looks it up again: what it can reach inside your
network is for its own rules. On a network whose names only the proxy can look up, ``NERVA_PROXY_RESOLVES=1`` lets a
name through that this computer does not know.
"""
from __future__ import annotations

import base64
import hashlib
import ipaddress
import logging
import socket
import ssl
import threading
import time
from collections.abc import Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache
from typing import Any
from urllib.parse import unquote, urlsplit

import httpx

from .env_config import env_flag, env_str, other_spelling

logger = logging.getLogger("jarvis.outbound")

PROXY_ENV = "JARVIS_PROXY"
STRAIGHT_ENV = "JARVIS_NO_PROXY"
RESOLVES_ENV = "JARVIS_PROXY_RESOLVES"
#: How the owner reads the variable's name, in every text.
SHOWN = other_spelling(PROXY_ENV)
MACHINE = "this computer's own proxy setting (HTTPS_PROXY)"
DIRECT = "direct"
MAX_PROXY = 1024
MAX_STRAIGHT = 256
#: Endings of names that belong to a home or company network and mean nothing on the internet.
_HOME = ("local", "localhost", "localdomain", "lan", "home", "home.arpa", "internal", "intranet", "private")
_LOOKUP_KEPT = 60.0
_LOOKUP_SECONDS = 3.0
_MAX_SEEN = 64


class InvalidProxy(ValueError):
    """The proxy address cannot be used. The text says why and holds no part of the address."""


class ProxyProblem(httpx.ProxyError, httpx.ConnectError):
    """The request did not reach its target, because of the proxy. As with any failed connection, nothing was sent."""


def check_proxy(value: str) -> str:
    """*value* as a proxy address, or :class:`InvalidProxy`."""
    text = str(value or "").strip()
    if not text or len(text) > MAX_PROXY or not all(32 < ord(ch) < 127 for ch in text):
        raise InvalidProxy("a proxy is one address such as http://proxy.example:3128, without spaces")
    scheme, _, rest = text.partition("://")
    if scheme.lower().startswith("socks"):
        raise InvalidProxy("a SOCKS proxy needs a package Nerva does not ship; use an http:// or https:// proxy")
    if scheme.lower() not in ("http", "https"):
        raise InvalidProxy("a proxy address starts with http:// or https://")
    if any(mark in rest.removesuffix("/") for mark in "/?#"):
        raise InvalidProxy("a proxy address ends after the port; write /, ?, # and @ in its password "
                           "as %2F, %3F, %23 and %40")
    try:
        parts = urlsplit(text)
        host, port = parts.hostname, parts.port
    except ValueError:
        raise InvalidProxy("the proxy address has no usable host and port") from None
    if not host or not port:
        raise InvalidProxy("a proxy address needs a host and a port, such as http://proxy.example:3128")
    try:
        httpx.URL(text)
    except (httpx.InvalidURL, ValueError):
        raise InvalidProxy("the proxy address has no usable host and port") from None
    return text


def label(address: str) -> str:
    """``host:port`` of a proxy address, without the user name and password it can hold."""
    parts = urlsplit(address)
    host = parts.hostname or ""
    return f"[{host}]:{parts.port}" if ":" in host else f"{host}:{parts.port}"


def at_home(host: str) -> bool:
    """*host* is this computer or the home network by its name or number alone: nothing is looked up."""
    name = (host or "").strip().lower().strip("[]").rstrip(".").partition("%")[0]
    try:
        address = ipaddress.ip_address(name)
    except ValueError:
        try:
            address = ipaddress.ip_address(socket.inet_aton(name))       # 127.1, 0x7f.1
        except (OSError, UnicodeError, ValueError):
            return "." not in name or name.endswith(tuple(f".{ending}" for ending in _HOME))
    address = getattr(address, "ipv4_mapped", None) or address
    # Not on the internet: this computer, the home network, and a private overlay (100.64.0.0/10).
    return not address.is_global


_lookups: dict[str, tuple[float, bool]] = {}
_asking = ThreadPoolExecutor(4, "nerva-home-names")


def _leads_home(host: str) -> bool:
    """Every address this computer finds for *host* is at home. Waits for the lookup, for a while: where names of
    the internet cannot be looked up, a lookup can take longer than the request."""
    kept = _lookups.get(host)
    if kept is not None and time.monotonic() < kept[0]:
        return kept[1]
    try:
        return _asking.submit(_look_up, host).result(_LOOKUP_SECONDS)
    except TimeoutError:
        _lookups[host] = (time.monotonic() + _LOOKUP_KEPT, False)
        return False


def _look_up(host: str) -> bool:
    try:
        found = {entry[4][0] for entry in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)}
    except (OSError, UnicodeError):
        found = set()
    home = bool(found) and all(at_home(str(address)) for address in found)
    if len(_lookups) > 512:
        _lookups.clear()
    _lookups[host] = (time.monotonic() + _LOOKUP_KEPT, home)
    return home


def _matches(host: str, port: int | None, entry: str) -> bool:
    """As ``curl`` reads ``NO_PROXY``: a name is itself and what is below it, a number an address or a network."""
    if entry == "*":
        return True
    try:
        network = ipaddress.ip_network(entry.strip("[]"), strict=False)
    except ValueError:
        name, _, wanted = entry.rpartition(":")
        if name and wanted.isdigit():
            if port is None or int(wanted) != port:
                return False
            entry = name.strip("[]")
        entry = entry.removeprefix("*").strip(".")
        return bool(entry) and (host == entry or host.endswith(f".{entry}"))
    try:
        return ipaddress.ip_address(host) in network
    except ValueError:
        return False


@dataclass(frozen=True, repr=False)
class Policy:
    """What is declared now: the proxy for ``http`` and for ``https`` addresses ("" for none), where that comes
    from, what goes straight, and why the declared address cannot be used."""

    http: str = ""
    https: str = ""
    source: str = ""
    straight: tuple[str, ...] = ()
    problem: str = ""

    def __repr__(self) -> str:
        return f"Policy(source={self.source!r}, usable={not self.problem})"

    @property
    def declared(self) -> bool:
        return bool(self.http or self.https or self.problem)

    def way(self, host: str, port: int | None = None, *, scheme: str = "https", look_up: bool = True) -> str:
        """The proxy that a connection to *host* goes through, "" for none. :class:`InvalidProxy` when one is
        declared and cannot be used. With *look_up* a name is looked up here, which can take a while."""
        address = self.http if scheme in ("http", "ws") else self.https
        if not address and not self.problem:
            return ""
        name = (host or "").strip().lower().strip("[]").rstrip(".")
        if at_home(name) or any(_matches(name, port, entry) for entry in self.straight):
            return ""
        if look_up and _leads_home(name):
            return ""
        if self.problem:
            raise InvalidProxy(self.problem)
        return address


def policy(env: Mapping[str, str] | None = None) -> Policy:
    """What the owner, or else this computer, declares at this moment. *env*: ask these variables instead."""
    if env is None:
        from urllib.request import getproxies

        machine, own, named = getproxies(), env_str(PROXY_ENV).strip(), env_str(STRAIGHT_ENV)
    else:
        machine = {name.lower().removesuffix("_proxy"): value for name, value in env.items() if name.lower().endswith("_proxy")}
        own, named = str(env.get(PROXY_ENV) or "").strip(), str(env.get(STRAIGHT_ENV) or "")
    straight = [item for text in (named, machine.get("no") or "")
                for item in text.lower().replace(",", " ").split()][:MAX_STRAIGHT]
    if own.lower() == DIRECT:
        return Policy()
    if own:
        http = https = own
        source = SHOWN
    else:
        every = machine.get("all") or ""
        http, https, source = machine.get("http") or every, machine.get("https") or every, MACHINE
        # Windows can hold an address without a scheme.
        http, https = (f"http://{value}" if value and "://" not in value else value for value in (http, https))
    if not http and not https:
        return Policy()
    try:
        http, https = (check_proxy(value) if value else "" for value in (http, https))
    except InvalidProxy as exc:
        return Policy(source=source, straight=tuple(straight), problem=str(exc))
    return Policy(http, https, source, tuple(straight))


def proxy_resolves() -> bool:
    """The owner lets a name through that this computer cannot look up: only the proxy can."""
    return env_flag(RESOLVES_ENV, False)


def via(host: str, port: int | None = None, *, scheme: str = "https") -> str:
    """Which proxy a request to *host* goes through, as the network monitor shows it. Never waits, never raises."""
    try:
        address = policy().way(host, port, scheme=scheme, look_up=False)
        return label(address) if address else ""
    except Exception:
        return ""


# ── the hub's own clients ────────────────────────────────────────────────────


def _plain(base_url: object) -> bool:
    """Nothing is declared, or the client's one address is at home: an ordinary client goes straight."""
    if not policy().declared:
        return True
    try:
        return bool(base_url) and at_home(urlsplit(str(base_url)).hostname or "")
    except ValueError:
        return False


def client_options(*, verify: Any = None, base_url: object = None, public: bool = False) -> dict[str, Any]:
    """What an ``httpx`` client is built with to take the owner's way. *verify*: this client's own anchor.
    *base_url*: the one address it is for, when it has one. *public*: that is a service of the internet which
    Nerva names itself, so nobody looks up here whether it is at home."""
    from .tls_trust import tls_verify

    trust = tls_verify() if verify is None else verify
    if _plain(base_url):
        return {"trust_env": False, "verify": trust}
    return {"trust_env": False, "transport": _Async(trust, look_up=not public)}


def sync_client_options(*, verify: Any = None, base_url: object = None, public: bool = False) -> dict[str, Any]:
    from .tls_trust import tls_verify

    trust = tls_verify() if verify is None else verify
    if _plain(base_url):
        return {"trust_env": False, "verify": trust}
    return {"trust_env": False, "transport": _Sync(trust, look_up=not public)}


def transport(*, verify: Any = None, retries: int = 0, public: bool = False) -> httpx.AsyncBaseTransport:
    """For a client that is built on a transport of its own."""
    from .tls_trust import tls_verify

    trust = tls_verify() if verify is None else verify
    if not policy().declared:
        return httpx.AsyncHTTPTransport(verify=trust, trust_env=False, retries=retries)
    return _Async(trust, retries, look_up=not public)


def is_the_owners_way(candidate: object) -> bool:
    """*candidate* is a transport of this module: straight for what is at home, else the declared proxy."""
    return type(candidate) in (_Async, _Sync)


def takes_unknown(host: str, port: int | None, scheme: str) -> bool:
    """A name that this computer cannot look up may go to the proxy, which can: the owner says so."""
    try:
        return proxy_resolves() and bool(policy().way(host, port, scheme=scheme, look_up=False))
    except InvalidProxy:
        return False


def by_name(url: str, error: str) -> bool:
    """*url*'s host could not be looked up here (*error* of ``ssrf.resolve_and_validate``) and goes to the proxy by name."""
    if not error.startswith("DNS resolution failed"):
        return False
    try:
        parts = urlsplit(url)
        return takes_unknown(parts.hostname or "", parts.port, parts.scheme)
    except ValueError:
        return False


class _Way:
    """Sends each request the way that is declared at that moment."""

    _inner: Any = None

    def __init__(self, trust: Any, retries: int = 0, *, look_up: bool = True) -> None:
        self._trust, self._retries, self._look_up = trust, retries, look_up
        self._open: dict[str, Any] = {}

    def _through(self, address: str) -> Any:
        inner = self._open.get(address)
        if inner is None:
            options: dict[str, Any] = {"verify": self._trust, "trust_env": False, "retries": self._retries}
            if address:
                trust = self._trust if isinstance(self._trust, ssl.SSLContext) else _context()
                options["proxy"] = httpx.Proxy(address, ssl_context=trust if address.lower().startswith("https:") else None)
            inner = self._open[address] = self._inner(**options)
        return inner

    @staticmethod
    def _target(request: httpx.Request) -> tuple[str, int | None]:
        """The host the request is for: its name, also when it is written with a checked address (``PinnedTarget``)."""
        name = request.extensions.get("sni_hostname") or request.url.host
        return (name.decode("ascii") if isinstance(name, bytes) else str(name)), request.url.port

    @staticmethod
    def _by_name(request: httpx.Request, host: str) -> httpx.Request:
        """A tunnel verifies the certificate against the host of its address, so that has to be the name."""
        if request.url.host == host:
            return request
        return httpx.Request(request.method, request.url.copy_with(host=host), headers=request.headers,
                             stream=request.stream, extensions=request.extensions)

    def _way(self, host: str, port: int | None, request: httpx.Request) -> str:
        try:
            return policy().way(host, port, scheme=request.url.scheme, look_up=self._look_up)
        except InvalidProxy as exc:
            raise ProxyProblem(f"{_source()} cannot be used: {exc}", request=request) from None

    @staticmethod
    def _answered(response: httpx.Response, host: str, request: httpx.Request) -> httpx.Response:
        if response.status_code == 407:
            raise ProxyProblem(_refused(host, "407"), request=request)
        _note_root(host, response)
        return response

    @staticmethod
    def _failed(exc: httpx.TransportError, host: str, request: httpx.Request) -> httpx.TransportError:
        """*exc* of a request that went through the proxy, with the proxy named as what failed."""
        cause: BaseException | None = exc
        for _ in range(8):
            if isinstance(cause, ssl.SSLError):
                return exc                      # the certificate's trouble, which says what it is itself
            cause = cause.__cause__ or cause.__context__ if cause is not None else None
        if isinstance(exc, httpx.ProxyError):
            return ProxyProblem(_refused(host, str(exc).strip()[:3]), request=request)
        return ProxyProblem(f"{_source()} does not answer", request=request)


class _Async(_Way, httpx.AsyncBaseTransport):
    _inner = httpx.AsyncHTTPTransport

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        import asyncio

        host, port = self._target(request)
        address = "" if at_home(host) else await asyncio.to_thread(self._way, host, port, request)
        if not address:
            return await self._through("").handle_async_request(request)
        try:
            response = await self._through(address).handle_async_request(self._by_name(request, host))
        except (httpx.ProxyError, httpx.ConnectError, httpx.ConnectTimeout) as exc:
            failed = self._failed(exc, host, request)
            if failed is exc:
                raise
            raise failed from None
        if response.status_code == 407:
            await response.aclose()
        return self._answered(response, host, request)

    async def aclose(self) -> None:
        for inner in self._open.values():
            await inner.aclose()


class _Sync(_Way, httpx.BaseTransport):
    _inner = httpx.HTTPTransport

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        host, port = self._target(request)
        address = "" if at_home(host) else self._way(host, port, request)
        if not address:
            return self._through("").handle_request(request)
        try:
            response = self._through(address).handle_request(self._by_name(request, host))
        except (httpx.ProxyError, httpx.ConnectError, httpx.ConnectTimeout) as exc:
            failed = self._failed(exc, host, request)
            if failed is exc:
                raise
            raise failed from None
        if response.status_code == 407:
            response.close()
        return self._answered(response, host, request)

    def close(self) -> None:
        for inner in self._open.values():
            inner.close()


def _context() -> ssl.SSLContext:
    from .tls_trust import trust_context

    return trust_context()


def _source(source: str = "") -> str:
    source = source or policy().source or SHOWN
    return f"the proxy in {source}" if source == SHOWN else source


def _refused(host: str, status: str) -> str:
    if status == "407":
        return f"{_source()} asks for a user name and a password, or refused the ones in its address (407)"
    if status in ("502", "503", "504"):
        return f"{_source()} could not reach {host} ({status})"
    return f"{_source()} refused {host}" + (f" ({status})" if status.isdigit() else "")


@contextmanager
def download(url: str, label: str, *, timeout: float = 30.0) -> Iterator[Iterator[bytes]]:
    """The body of one fixed ``https`` address, in pieces; redirects are followed and any status but success
    raises. *label* names it in the network monitor."""
    from .http_client import _host_of, _record_egress

    _record_egress(label, _host_of(url), "GET", allowed=True, local=False, url=url)
    with (httpx.Client(timeout=timeout, follow_redirects=True, **sync_client_options(public=True)) as client,
          client.stream("GET", url) as response):
        response.raise_for_status()
        yield response.iter_bytes(1 << 20)


def basic(address: str) -> str:
    """The ``Proxy-Authorization`` a proxy address asks for, "" when it holds no user name."""
    parts = urlsplit(address)
    if parts.username is None:
        return ""
    pair = f"{unquote(parts.username)}:{unquote(parts.password or '')}"
    return "Basic " + base64.b64encode(pair.encode("utf-8")).decode("ascii")


# ── what the proxy can read ──────────────────────────────────────────────────

_seen: dict[str, bool] = {}
_seen_lock = threading.Lock()


@lru_cache(maxsize=1)
def _public_roots() -> frozenset[str]:
    import certifi

    context = ssl.create_default_context(cafile=certifi.where())
    return frozenset(hashlib.sha256(der).hexdigest() for der in context.get_ca_certs(binary_form=True))


def _note_root(host: str, response: httpx.Response) -> None:
    """Whether *host*'s certificate, as it arrived through the proxy, ends at a public root or at the owner's
    own: then somebody on the way opens the encrypted traffic, and that is the proxy."""
    try:
        stream = response.extensions.get("network_stream")
        tls = stream.get_extra_info("ssl_object") if stream is not None else None
        if tls is None:
            return
        chain = getattr(tls, "get_verified_chain", None) or tls._sslobj.get_verified_chain
        root = chain()[-1]
        der = root if isinstance(root, bytes) else root.public_bytes(2)          # _ssl.ENCODING_DER
        opened = hashlib.sha256(der).hexdigest() not in _public_roots()
        with _seen_lock:
            _seen.pop(host, None)
            _seen[host] = opened
            while len(_seen) > _MAX_SEEN:
                _seen.pop(next(iter(_seen)))
    except Exception:
        logger.debug("the certificate chain of a proxied connection could not be read", exc_info=True)


def status(now: Policy | None = None) -> dict[str, Any]:
    """The way out for the owner's pages: no user name, no password."""
    now = policy() if now is None else now
    with _seen_lock:
        opened = sorted(host for host, open_ in _seen.items() if open_)
        sealed = sum(1 for open_ in _seen.values() if not open_)
    addresses = {label(address) for address in (now.http, now.https) if address}
    return {
        "declared": now.declared, "source": now.source, "proxy": sorted(addresses), "problem": now.problem,
        "sign_in": any(basic(address) for address in (now.http, now.https) if address),
        "straight": list(now.straight), "resolves": now.declared and proxy_resolves(),
        #: What the proxy was seen to do with the encryption since this hub started.
        "opens": "yes" if opened else "no" if sealed else "unknown", "opened_hosts": opened[:20],
    }


def describe(declared: Policy | None = None) -> str:
    """:func:`status` as a sentence for a chat, a log or a report: which setting, not which address."""
    now = status(declared)
    if now["problem"]:
        return f"{_source(now['source'])} cannot be used ({now['problem']}); nothing goes out until that is repaired"
    if not now["declared"]:
        return "straight; no proxy is declared"
    said = f"through {_source(now['source'])}; this computer and the home network go straight"
    if now["straight"]:
        said += f", and so do {len(now['straight'])} more you named"
    return said + {"yes": "; the proxy opens the encrypted traffic and can read it",
                   "no": "; the encrypted traffic passes it unopened", "unknown": ""}[now["opens"]]


def say_at_start() -> None:
    now = policy()
    if now.problem:
        logger.error("Way out: %s. The local model still answers. See docs/PROXY.md", describe())
    elif now.declared:
        logger.info("Way out: %s", describe())


__all__ = ["DIRECT", "InvalidProxy", "MACHINE", "PROXY_ENV", "Policy", "ProxyProblem", "RESOLVES_ENV", "SHOWN",
           "STRAIGHT_ENV", "at_home", "basic", "by_name", "check_proxy", "client_options", "describe", "download", "is_the_owners_way",
           "label", "policy", "proxy_resolves", "say_at_start", "status", "sync_client_options", "takes_unknown", "transport", "via"]
