"""transport.py — how a messaging channel reaches its platform: the owner's proxy, or not (H101).

A channel's connection goes one of three ways, and :func:`route` says which:

* ``proxy`` — the owner named one for this channel (``TELEGRAM_PROXY``: the Channels panel,
  ``nerva channels setup telegram`` or ``.env``). It is the only way then: the hub's own way out
  does not apply, and an address that cannot be used stops the channel. Nothing falls back to a
  direct connection.
* ``environment`` — no proxy for the channel: the hub's way out (``agents/core/outbound.py``,
  H281), which is ``NERVA_PROXY`` or what this computer declares.
* ``direct`` — neither.

An ``http://`` proxy is asked to open a tunnel (CONNECT) to the platform's host; TLS runs inside
it, so the proxy learns the host and not the bot's address or the messages. A proxy address can
hold a user name and a password, so it is stored like the bot token and appears in no answer, log
line or error text of this module.
"""

from __future__ import annotations

import ssl
from typing import Any

import httpx

from agents.core import outbound
from agents.core.env_config import env_str
from agents.core.outbound import MAX_PROXY, InvalidProxy, check_proxy

from .reconnect import Failure, classify_exception

#: channel id -> the variable that names its proxy.
PROXY_NAMES = {"telegram": "TELEGRAM_PROXY"}
#: channel id -> the one host its Bot API client may dial.
HOSTS = {"telegram": "api.telegram.org"}

PROXY = "proxy"
ENVIRONMENT = "environment"
DIRECT = "direct"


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
    from agents.core.tls_trust import trust_context

    if address is None:
        return outbound.client_options(public=True)
    trust = trust_context()
    return {"proxy": httpx.Proxy(address, ssl_context=trust if address.lower().startswith("https:") else None),
            "trust_env": False, "verify": trust}


async def note_token(response: httpx.Response) -> None:
    """H290: a response hook that notes what Telegram's answer says about the bot's token."""
    from agents.core.credential_states import watch

    await watch("telegram", response)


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
    try:
        return ENVIRONMENT if outbound.policy().way(HOSTS.get(channel, ""), 443, look_up=False) else DIRECT
    except InvalidProxy:
        return ENVIRONMENT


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
    proxied = via == PROXY and isinstance(exc, httpx.ConnectError)
    return Failure("proxy_error") if proxied or isinstance(exc, outbound.ProxyProblem) else failure


__all__ = ["DIRECT", "ENVIRONMENT", "HOSTS", "InvalidProxy", "MAX_PROXY", "PROXY", "PROXY_NAMES", "check_proxy",
           "chosen_proxy", "classify", "client_options", "problem", "route"]
