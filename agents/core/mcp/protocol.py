"""protocol.py — which MCP protocol is spoken with a server (H547).

MCP has two eras:

* **handshake** (``2024-11-05`` … ``2025-11-25``): ``initialize`` opens the connection and
  settles one version for it.
* **stateless** (``2026-07-28``): there is no handshake. ``server/discover`` says what the
  server supports, and every request names its version, client and capabilities in ``_meta``
  (over HTTP also in headers).

:func:`negotiate` settles the era with ``initialize`` and ``server/discover`` only. Neither has
an effect, so finding out what a server speaks never sends, or sends again, a tool call.

A server entry's ``protocol`` key picks the order: ``auto`` (default) tries the handshake first
and discovery when the server answers it with an error, because most servers in use still have
the handshake; ``stateless`` tries discovery first; ``legacy`` is the handshake alone.

The rest of this module is what a stateless request and result carry: the reserved ``_meta``
fields, the mirrored HTTP headers, and the filter that keeps the protocol's own ``_meta`` keys
out of what the model reads while a vendor's keys pass (H618).
"""

from __future__ import annotations

import asyncio
import base64
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

ERA_HANDSHAKE = "handshake"
ERA_STATELESS = "stateless"

#: Oldest first.
HANDSHAKE_VERSIONS = ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25")
STATELESS_VERSIONS = ("2026-07-28",)
#: Handshake versions that do not define ``elicitation/create``.
NO_ELICITATION_VERSIONS = frozenset({"2024-11-05", "2025-03-26"})

MODE_AUTO, MODE_STATELESS, MODE_LEGACY = "auto", "stateless", "legacy"
_MODE_NAMES = {
    "auto": MODE_AUTO,
    "stateless": MODE_STATELESS, "modern": MODE_STATELESS, "2026-07-28": MODE_STATELESS,
    "legacy": MODE_LEGACY, "handshake": MODE_LEGACY,
}

HEADER_MISMATCH = -32020
UNSUPPORTED_PROTOCOL_VERSION = -32022
_INVALID_REQUEST = -32600
_UNKNOWN_METHOD = -32601
#: What a server that still keeps the agreement answers a request it cannot serve: unknown
#: method, bad parameters, internal error, no such resource, a page the owner must open first,
#: a client capability it needs.
_SERVED_ERRORS = frozenset({_UNKNOWN_METHOD, -32602, -32603, -32002, -32042, -32021})
#: HTTP refusals that can mean "not here, or not like this". The others are about sign-in (401,
#: 403), size or load.
_REFUSED_STATUSES = frozenset({400, 404, 405, 410, 426})


def agreement_in_doubt(status: int | None, error: object) -> bool:
    """Can this HTTP answer mean that the endpoint no longer speaks what was agreed: it was
    replaced, upgraded, downgraded or restarted? A server that expects the handshake first
    refuses the whole request (``-32600``), or with HTTP 400 and a code of its own. A server
    that is well can use the same answers for one bad argument: :func:`harmless` tells."""
    code = error.get("code") if isinstance(error, dict) else None
    if code in (HEADER_MISMATCH, UNSUPPORTED_PROTOCOL_VERSION, _INVALID_REQUEST):
        return True
    return status in _REFUSED_STATUSES and code not in _SERVED_ERRORS


def harmless(params: object) -> tuple[str, dict]:
    """The request without an effect that a server of the era of *params* must answer."""
    if request_version(params) is None:
        return "ping", {}
    return "server/discover", {"_meta": params["_meta"]}


def still_agreed(method: str, status: int | None, reply: dict) -> bool:
    """Does this answer to a :func:`harmless` request keep the agreement? A handshake server
    that never learned ``ping`` says so with HTTP 200."""
    error = reply.get("error")
    unknown = isinstance(error, dict) and error.get("code") == _UNKNOWN_METHOD
    return "result" in reply or (method == "ping" and status == 200 and unknown)


#: A server that answers ``server/discover`` or ``ping`` with silence is given this long
#: (never longer than its own request timeout).
PROBE_SECONDS = 5.0

RESULT_COMPLETE = "complete"
RESULT_INPUT_REQUIRED = "input_required"
#: The only requests a stateless server may answer with ``input_required``.
INPUT_METHODS = frozenset({"tools/call", "resources/read", "prompts/get"})

_NS = "io.modelcontextprotocol/"


def normalize_mode(raw: object) -> str | None:
    """The canonical ``protocol`` setting, or None when *raw* names none."""
    return _MODE_NAMES.get(raw.strip().lower()) if isinstance(raw, str) else None


class NegotiationError(RuntimeError):
    """No protocol was agreed; ``reason`` is a stable code."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Agreement:
    era: str
    version: str
    #: The ``initialize`` or ``server/discover`` result.
    result: dict


Reply = Awaitable[dict]


async def negotiate(mode: str, *, handshake: Callable[[str], Reply],
                    discover: Callable[[str], Reply]) -> Agreement:
    """Settle the era and version. *handshake* and *discover* each send one request that
    offers the version they are given, and return the JSON-RPC reply (``{}`` when there was
    none)."""
    if mode == MODE_STATELESS:
        agreed = await _by_discovery(discover)
        if agreed is not None:
            return agreed
    asked = HANDSHAKE_VERSIONS[-1]
    reply = await handshake(asked)
    offered = _refused_for(reply)
    older = [v for v in HANDSHAKE_VERSIONS if v in offered and v != asked]
    if older:
        # Most servers answer with the version they do speak. This one refused, and listed them.
        reply = await handshake(older[-1])
    result = reply.get("result")
    if isinstance(result, dict):
        version = result.get("protocolVersion")
        if not isinstance(version, str) or version not in HANDSHAKE_VERSIONS:
            raise NegotiationError("unsupported_protocol_version")
        return Agreement(ERA_HANDSHAKE, version, result)
    error = reply.get("error")
    unsupported = isinstance(error, dict) and (
        error.get("code") == UNSUPPORTED_PROTOCOL_VERSION or bool(_refused_for(reply)))
    # An error is an answer: the server is there and refuses the handshake. Which code a
    # stateless server uses for that is its own choice, so every code is followed by one
    # discovery. Silence is not an answer and is not followed by anything.
    if mode == MODE_AUTO and isinstance(error, dict):
        agreed = await _by_discovery(discover)
        if agreed is not None:
            return agreed
    raise NegotiationError("unsupported_protocol_version" if unsupported else "handshake_failed")


async def probe(reply: Reply) -> dict:
    """A discovery reply, or ``{}`` when the server let :data:`PROBE_SECONDS` pass."""
    try:
        return await asyncio.wait_for(reply, PROBE_SECONDS)
    except TimeoutError:
        return {}


async def _by_discovery(discover: Callable[[str], Reply]) -> Agreement | None:
    """An agreement; None when the server is not known to be stateless-only; an error when it
    is and shares no version with this client."""
    asked = STATELESS_VERSIONS[-1]
    reply = await discover(asked)
    result, error = reply.get("result"), reply.get("error")
    if isinstance(result, dict):
        offered = _versions(result.get("supportedVersions"))
        shared = [v for v in STATELESS_VERSIONS if v in offered]
        if shared:
            return Agreement(ERA_STATELESS, shared[-1], result)
    elif isinstance(error, dict) and error.get("code") == UNSUPPORTED_PROTOCOL_VERSION:
        offered = _refused_for(reply)
    else:
        return None
    if offered and not any(v in HANDSHAKE_VERSIONS for v in offered):
        raise NegotiationError("unsupported_protocol_version")
    return None


def _refused_for(reply: dict) -> list[str]:
    """The versions an error lists as the ones the server supports. Servers from before
    :data:`UNSUPPORTED_PROTOCOL_VERSION` used codes of their own, so the list is what counts."""
    error = reply.get("error")
    data = error.get("data") if isinstance(error, dict) else None
    return _versions(data.get("supported") if isinstance(data, dict) else None)


def _versions(raw: object) -> list[str]:
    return [v for v in raw[:64] if isinstance(v, str)] if isinstance(raw, list) else []


def server_info(agreement: Agreement) -> dict | None:
    """The name and version the server gives itself. Self-reported: shown, never trusted."""
    from agents.core.mcp.resources import clean_text

    raw = agreement.result.get("serverInfo")
    if agreement.era == ERA_STATELESS:
        meta = agreement.result.get("_meta")
        raw = meta.get(_NS + "serverInfo") if isinstance(meta, dict) else None
    if not isinstance(raw, dict):
        return None
    out = {key: clean_text(raw[key])[:120] for key in ("name", "version")
           if isinstance(raw.get(key), str) and raw[key]}
    return out or None


# ── what a stateless request carries ────────────────────────────────────────


def request_meta(version: str, client_info: dict, capabilities: dict) -> dict:
    return {_NS + "protocolVersion": version, _NS + "clientInfo": dict(client_info),
            _NS + "clientCapabilities": dict(capabilities)}


def request_version(params: object) -> str | None:
    """The version a stateless request names; None for a handshake-era request."""
    meta = params.get("_meta") if isinstance(params, dict) else None
    version = meta.get(_NS + "protocolVersion") if isinstance(meta, dict) else None
    return version if isinstance(version, str) else None


def with_meta(params: dict | None, meta: dict | None) -> dict:
    """*params* carrying *meta*; unchanged when there is none (the handshake era)."""
    out = dict(params or {})
    if meta:
        own = out.get("_meta")
        out["_meta"] = {**(own if isinstance(own, dict) else {}), **meta}
    return out


_PLAIN_VALUE = re.compile(r"[\x21-\x7e](?:[\x20-\x7e\t]*[\x21-\x7e])?")
_FIELD_NAME = re.compile(r"[!#$%&'*+\-.^_`|~0-9A-Za-z]{1,100}")
_SAFE_INTEGER = 2 ** 53 - 1


def header_value(text: str) -> str:
    """*text* as an HTTP field value: itself, or the spec's Base64 form when it holds anything
    a header cannot carry (or already looks like that form)."""
    if _PLAIN_VALUE.fullmatch(text) and not (text.startswith("=?base64?") and text.endswith("?=")):
        return text
    return "=?base64?" + base64.b64encode(text.encode("utf-8", "replace")).decode("ascii") + "?="


def request_headers(method: str, params: dict) -> dict[str, str]:
    """The headers that repeat the request's method and target for a stateless server."""
    out = {"Mcp-Method": header_value(method)}
    target = params.get("uri") if method == "resources/read" else (
        params.get("name") if method in ("tools/call", "prompts/get") else None)
    if isinstance(target, str):
        out["Mcp-Name"] = header_value(target)
    return out


def parameter_headers(schema: object) -> dict[str, tuple[str, ...]]:
    """``{header: path of the argument}`` for the ``x-mcp-header`` marks in a tool's input
    schema. :class:`ValueError` when one breaks the spec's rules: the tool must not be used."""
    found: dict[str, tuple[str, ...]] = {}

    def walk(node: Any, path: tuple[str, ...], reachable: bool, depth: int) -> None:
        if depth > 64:
            raise ValueError("schema too deep")
        if isinstance(node, list):
            for item in node:
                walk(item, path, False, depth + 1)
            return
        if not isinstance(node, dict):
            return
        if "x-mcp-header" in node:
            name = node["x-mcp-header"]
            if (not reachable or not path or node.get("type") not in ("string", "integer", "boolean")
                    or not isinstance(name, str) or not _FIELD_NAME.fullmatch(name)
                    or f"Mcp-Param-{name}".lower() in {k.lower() for k in found}):
                raise ValueError("invalid x-mcp-header")
            found[f"Mcp-Param-{name}"] = path
        for key, value in node.items():
            if key in ("x-mcp-header", "default", "const", "enum", "examples"):
                continue
            if key == "properties" and isinstance(value, dict):
                for prop, sub in value.items():
                    walk(sub, (*path, str(prop)), reachable, depth + 1)
            elif key in ("patternProperties", "$defs", "definitions", "dependentSchemas") \
                    and isinstance(value, dict):
                for sub in value.values():
                    walk(sub, path, False, depth + 1)
            else:
                walk(value, path, False, depth + 1)

    walk(schema, (), True, 0)
    return found


def argument_headers(schema: object, arguments: dict) -> dict[str, str]:
    """The ``Mcp-Param-*`` headers of one call; an absent or null argument sends none."""
    out: dict[str, str] = {}
    for header, path in parameter_headers(schema).items():
        value: Any = arguments
        for step in path:
            value = value.get(step) if isinstance(value, dict) else None
        if isinstance(value, bool):
            out[header] = "true" if value else "false"
        elif isinstance(value, int) and abs(value) <= _SAFE_INTEGER:
            out[header] = str(value)
        elif isinstance(value, str):
            out[header] = header_value(value)
    return out


# ── the server's own metadata ───────────────────────────────────────────────

_RESERVED_LABELS = frozenset({"modelcontextprotocol", "mcp"})
_RESERVED_NAMES = frozenset({"progresstoken", "traceparent", "tracestate", "baggage"})


def reserved_meta_key(key: object) -> bool:
    """Is this ``_meta`` key the protocol's own (``io.modelcontextprotocol/…``,
    ``dev.mcp/…``, ``modelcontextprotocol.io/…``, trace context) rather than a vendor's? Judged
    as it reads once cleaned: a hidden character does not make it another key."""
    from agents.core.mcp.resources import plain_key

    text = plain_key(key).lower()
    prefix, slash, _name = text.partition("/")
    if not slash:
        return text in _RESERVED_NAMES
    labels = prefix.split(".")
    return any(label in _RESERVED_LABELS for label in (*labels[:-1], *labels[1:2]))


def vendor_meta(meta: object) -> dict:
    """The keys of a ``_meta`` object that are the server vendor's; ``{}`` when none are."""
    return {k: v for k, v in meta.items() if not reserved_meta_key(k)} if isinstance(meta, dict) else {}
