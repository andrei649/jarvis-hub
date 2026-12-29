"""H382 — the key of the hub's own LM Studio or Ollama server, and the one address it is sent to.

A local model server can ask for a key: LM Studio with authentication on, vLLM and llama.cpp
started with ``--api-key``, Ollama behind a proxy. The key belongs to one server at one address
(scheme, host and port) and is never sent to another one:

* a key saved in the hub (Integrations, ``nerva config set``) belongs to the address that
  server had when the key was saved, which is stored beside it. When the address changes
  later, by whatever way, the key stays where it was given for and is not sent;
* a key set outside the hub's store (``.env``, an administrator, a password manager) belongs to
  the address the environment gives, ``JARVIS_LM_STUDIO_URL`` or ``JARVIS_OLLAMA_URL``, and
  without one to the server's usual address on this computer. A saved setting never moves it.

Plain ``http`` is accepted to this computer and the local network only.

:func:`authorize` is the request hook every client of these servers carries; it reads the key
at each request, so a new or a removed key holds from the next one. A request that carries a
key already, a role's own for instance, is left as it is.
"""
from __future__ import annotations

import logging

from agents.core.env_config import env_str
from agents.core.integrations_catalog import LOCAL_SERVER_KEYS as KEYS

logger = logging.getLogger("jarvis.llm.local_keys")

#: server -> (the variable of its address, the ``llm`` setting under it, the usual address).
ADDRESSES = {"lm-studio": ("JARVIS_LM_STUDIO_URL", "lm_studio_url", "http://localhost:1234"),
             "ollama": ("JARVIS_OLLAMA_URL", "ollama_url", "http://localhost:11434")}
LABELS = {"lm-studio": "LM Studio", "ollama": "Ollama"}
_THIS_COMPUTER = frozenset({"localhost", "127.0.0.1", "::1"})


def server_of(name: str) -> str:
    """The server whose key *name* is, or ""."""
    return next((server for server, key in KEYS.items() if key == name), "")


def origin_of(url: str) -> str:
    """``scheme://host:port`` of *url*, "" when it has none. The three names of this computer
    are one address; a user name, a path and a query are dropped."""
    from .model_roles import _origin

    parts = _origin(url)
    if parts is None or parts[0] not in ("http", "https") or not parts[2]:
        return ""
    host = "localhost" if parts[1] in _THIS_COMPUTER else parts[1]
    return f"{parts[0]}://{f'[{host}]' if ':' in host else host}:{parts[2]}"


def unsafe_reason(url: str) -> str:
    """Why a key may not travel to *url*, or ""."""
    from .custom_endpoints import CustomEndpointInvalid, classify_url

    origin = origin_of(url)
    if not origin:
        return "the address cannot be read"
    if origin.startswith("https:"):
        return ""
    try:
        kind = classify_url(origin + "/v1")
    except CustomEndpointInvalid:
        kind = "public"
    return "" if kind in ("loopback", "lan") else (
        "the address is outside your own network and not encrypted; use https")


def current_address(server: str) -> str:
    """Where *server* is looked for now: the environment's address, else the saved one."""
    from agents.core import settings_db

    variable, setting, usual = ADDRESSES[server]
    if set_there := env_str(variable, "").strip():
        return set_there
    try:
        return str(settings_db.get_value("llm", setting, usual) or usual)
    except Exception:  # noqa: BLE001 — an unreadable store: the address the router falls back to
        return usual


def given_for(server: str) -> str:
    """The origin the key in effect belongs to, "" when none is known (it is then sent nowhere)."""
    from agents.core import integration_keys

    name = KEYS[server]
    if integration_keys.status(name)["source"] == "hub":
        return integration_keys.given_for(name)
    variable, _setting, usual = ADDRESSES[server]
    return origin_of(env_str(variable, "").strip() or usual)


def _key(server: str) -> str:
    key = env_str(KEYS[server], "").strip()
    return key if all(32 < ord(ch) < 127 for ch in key) else ""


def key_for(url: str) -> str:
    """The key of the local server at *url*, "" when it has none or the key is another address's."""
    for server in KEYS:
        if (key := _key(server)) and (origin := origin_of(url)) and origin == given_for(server):
            return "" if unsafe_reason(url) else key
    return ""


def authorization(url: str) -> str:
    """The ``Authorization`` header a request to *url* carries, or ""."""
    key = key_for(url)
    return f"Bearer {key}" if key else ""


def _authorize(request) -> None:
    if "authorization" not in request.headers and (header := authorization(str(request.url))):
        request.headers["Authorization"] = header


async def authorize(request) -> None:
    """The httpx request hook of an asynchronous client. It runs before every send, so a
    redirect to another address is judged by that address."""
    _authorize(request)


def authorize_sync(request) -> None:
    """:func:`authorize` for a synchronous client."""
    _authorize(request)


def state(server: str) -> dict:
    """The key of *server* for the owner: whether it is set, from where, and whether the server
    in use gets it. Never the key; at most its last four characters."""
    from agents.core import integration_keys

    name = KEYS[server]
    held = integration_keys.status(name)
    if not held["set"]:
        return {"name": name, "set": False, "source": held["source"], "hint": None, "given_for": "", "sent": False,
                "why_not": ""}
    now, belongs = origin_of(current_address(server)), given_for(server)
    why = ("" if _key(server) else "it holds a character that no key has; enter it again") or unsafe_reason(now)
    if not why and now != belongs:
        variable = ADDRESSES[server][0]
        why = (f"it was given for {belongs or 'an address Nerva does not know'}; enter it again for {now}"
               if held["source"] == "hub" else
               f"it belongs to {belongs}, the address the environment gives. Set {variable} to {now} beside it, "
               "or remove it there and enter it here")
    return {"name": name, "set": True, "source": held["source"], "hint": held["hint"], "given_for": belongs,
            "sent": not why, "why_not": why}


__all__ = ["ADDRESSES", "KEYS", "LABELS", "authorization", "authorize", "authorize_sync", "current_address",
           "given_for", "key_for", "origin_of", "server_of", "state", "unsafe_reason"]
