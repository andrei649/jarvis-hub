"""transport.py — how a messaging channel reaches its platform: the owner's proxy, or not (H101).

A channel's connection goes one of three ways, and :func:`route` says which:

* ``proxy`` — the owner named one for this channel (``TELEGRAM_PROXY``: the Channels panel,
  ``nerva channels setup telegram`` or ``.env``). It is the only way then: the environment's
  ``HTTPS_PROXY`` and ``NO_PROXY`` do not apply, and an address that cannot be used stops the
  channel. Nothing falls back to a direct connection.
* ``environment`` — no proxy for the channel, and the host's own ``HTTPS_PROXY`` applies.
* ``direct`` — neither.

An ``http://`` proxy is asked to open a tunnel (CONNECT) to the platform's host; TLS runs inside
it, so the proxy learns the host and not the bot's address or the messages. A proxy address can
hold a user name and a password, so it is stored like the bot token and appears in no answer, log
line or error text of this module.
"""

from __future__ import annotations

import ssl
from typing import Any
from urllib.parse import urlsplit

import httpx

from agents.core.env_config import env_str

from .reconnect import Failure, classify_exception

#: channel id -> the variable that names its proxy.
PROXY_NAMES = {"telegram": "TELEGRAM_PROXY"}
#: channel id -> the one host its Bot API client may dial.
HOSTS = {"telegram": "api.telegram.org"}
MAX_PROXY = 1024

PROXY = "proxy"
ENVIRONMENT = "environment"
DIRECT = "direct"


class InvalidProxy(ValueError):
    """The proxy address cannot be used. The text says why and holds no part of the address."""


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


def chosen_proxy(channel: str) -> str | None:
    """The owner's proxy for *channel*, None without one; :class:`InvalidProxy` when unusable."""
    name = PROXY_NAMES.get(channel)
    value = env_str(name).strip() if name else ""
    return check_proxy(value) if value else None


class _Refused(httpx.AsyncBaseTransport):
    """What a client gets when the owner's proxy cannot be used: no request leaves."""

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        raise httpx.ProxyError("the proxy address set for this channel cannot be used", request=request)


def client_options(channel: str, *, proxy: str | None = None) -> dict[str, Any]:
    """The arguments of ``httpx.AsyncClient`` for *channel*'s connection. *proxy* is a
    candidate that is only being tried: ``""`` is none, None is what is set now."""
    try:
        address = chosen_proxy(channel) if proxy is None else (check_proxy(proxy) if proxy.strip() else None)
    except InvalidProxy:
        return {"transport": _Refused(), "trust_env": False}
    from agents.core.tls_trust import tls_verify, trust_context

    if address is None:
        # httpx reads SSL_CERT_FILE and SSL_CERT_DIR on its own, but not the owner's NERVA_CA_BUNDLE.
        anchor = tls_verify()
        return {"verify": anchor} if isinstance(anchor, ssl.SSLContext) else {}
    trust = trust_context()
    return {"proxy": httpx.Proxy(address, ssl_context=trust if address.lower().startswith("https:") else None),
            "trust_env": False, "verify": trust}


def problem(channel: str) -> str | None:
    """Why the proxy set for *channel* cannot be used, or None."""
    try:
        chosen_proxy(channel)
    except InvalidProxy as exc:
        return str(exc)
    return None


def route(channel: str, *, proxy: str | None = None) -> str:
    """Which way *channel*'s connection goes (the module's three words)."""
    if (proxy or "").strip() or (proxy is None and env_str(PROXY_NAMES.get(channel, "")).strip()):
        return PROXY
    from urllib.request import getproxies, proxy_bypass

    found = getproxies()
    host = HOSTS.get(channel, "")
    if (found.get("https") or found.get("all")) and not proxy_bypass(host):
        return ENVIRONMENT
    return DIRECT


def classify(exc: BaseException, *, via: str = DIRECT) -> Failure:
    """``reconnect.classify_exception``, which cannot know the way a connection went: with a
    proxy the only address dialled is the proxy's, so a refused connection is the proxy's."""
    failure = classify_exception(exc)
    if failure.kind != "network":
        return failure
    cause: BaseException | None = exc
    for _ in range(8):
        if cause is None:
            break
        if isinstance(cause, ssl.SSLError):
            return Failure("tls_error")
        cause = cause.__cause__ or cause.__context__
    return Failure("proxy_error") if via == PROXY and isinstance(exc, httpx.ConnectError) else failure


__all__ = ["DIRECT", "ENVIRONMENT", "HOSTS", "InvalidProxy", "PROXY", "PROXY_NAMES", "check_proxy", "chosen_proxy",
           "classify", "client_options", "problem", "route"]
