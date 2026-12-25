"""MCP (Model Context Protocol) endpoints — extracted from web.py (CLN-3).

Two surfaces:
- **Admin client management** (`/api/admin/mcp*`): list/add/remove/connect/disconnect the
  MCP *client* servers Jarvis talks out to (over `orch.mcp`).
- **Catalog and sign-in** (G9: H549, H550, H692): browse the vendored Hermes MCP catalog,
  preview exactly what an install would run, install it through the same add path (managed
  gate, safe mode, load set) only with the owner's confirmation of that plan, and sign in to
  an OAuth-protected HTTP server (``agents/core/mcp/oauth_client.py``); the browser's
  callback lands on ``/api/oauth/mcp/callback`` (``routers/oauth.py``) or is relayed here.
- **Server mode** (H10.5) + **OAuth resource server** (H16.1): `/api/mcp/server` status,
  `/.well-known/oauth-protected-resource`, `/api/mcp/token`, `/api/mcp/tokens` (the issued
  tokens, and taking them back: H618), and `/api/mcp/server/rpc` (the
  JSON-RPC HTTP transport — disabled by default, with the #294 HF-1 transport-auth gate).

The stateful / app-coupled machinery STAYS in web.py and is reached at request time via
`sys.modules` (no import cycle, monkeypatch-observable):
- the route-tool builders (`_build_mcp_server` / `_build_mcp_route_tools`) — they introspect
  `app.routes`, so they're tied to the web module;
- the OAuth resource-server singleton (`_mcp_rs` / `_get_mcp_rs`) — `test_h16_1_mcp_oauth`
  rebinds `web._mcp_rs`;
- the MCP config persistence pair (`_save_mcp_config` / `_load_mcp_config`, lifespan-coupled);
- the user-auth layer the RPC gate consults (`USER_TOKEN`, `_request_is_authed`,
  `_real_client_host`, `_LOCALHOSTS`).
The orchestrator is reached via `get_orch()`.
"""

import asyncio
import logging
import sys
from contextlib import asynccontextmanager, nullcontext, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field

from agents.core.app_state import get_orch
from agents.core.autonomy.decision_reasons import Responder, responder_scope
from agents.core.env_config import names_secret
from agents.core.mcp import scopes as token_scopes
from agents.core.routers._deps import admin_guard, audit_client, audit_door
from agents.core.secret_refs import HOLDS_THE_VALUE
from agents.core.security.auth_audit import AUDIT_SURFACE_KEY, claim_failure_row, submit_auth_event
from agents.core.security.browser_session import AUDIT_REASONS
from agents.core.web_helpers import SendableJSONResponse as JSONResponse
from agents.core.web_helpers import nocache_json

logger = logging.getLogger("jarvis.web")

# Tool names, descriptions and output here are written by other programs.
router = APIRouter(tags=["mcp"], default_response_class=JSONResponse)


def _web():
    # MCP server builders, the OAuth RS singleton (test-rebound), config persistence and
    # the user-auth layer stay in web.py; resolve them at request time, not import time.
    return sys.modules.get("agents.web")


#: The variable a client's own settings hand its token to the stdio bridge in.
CLIENT_TOKEN_ENV = "MCP_CLIENT_TOKEN"  # nosec B105 - a variable's name


def _mcp_resource(request: Request) -> str:
    return str(request.base_url).rstrip("/") + "/api/mcp/server"


def _audit_mcp_auth(request: Request, *, success: bool, reason: str) -> None:
    """Record the transport decision without retaining credential or RPC values."""
    if not success and reason not in {"missing", "network_disabled"}:
        claim_failure_row(request)   # the rate limiter compares the same headers and cookie
    # An unavailable audit queue cannot change the transport decision.
    with suppress(Exception):
        submit_auth_event(
            "auth_success" if success else "auth_failure",
            tier="user", reason=reason,
            client=audit_client(request), surface="mcp",
        )


# ── MCP admin (client servers) ───────────────────────────────────

@router.get("/api/admin/mcp", dependencies=[Depends(admin_guard)])
async def admin_mcp_list():
    """List all configured MCP servers with their status."""
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    from agents.core.mcp.client import TRANSPORT_STDIO, stdio_env_baseline_enabled
    # H502 — the live FLAG, read per request. Stated precisely, because the first
    # wording ("so the admin panel can never claim a hardening the running process is
    # not applying") claimed more than this is: `_merged_env()` runs once, at connect
    # time, while this row is evaluated per request. Clear the flag after a server
    # connected under it and the row reports the new value for a child that was
    # spawned under the old one. Nothing in production mutates `os.environ` after
    # boot except one diagnostic harness, so the divergence is not reachable today —
    # but the field describes the host's posture for the NEXT spawn, not the
    # environment the running child actually holds, and saying otherwise is the kind
    # of claim this slice exists to stop making.
    env_baseline = stdio_env_baseline_enabled()
    servers = []
    for name, srv in orch.mcp.servers.items():
        servers.append({
            "name": name,
            "transport": srv.transport,
            "command": srv.command,
            "url": srv.url,
            "connected": _safe_call(getattr(srv, "is_connected", None)) is True,
            # H547 — the owner's ``protocol`` setting and what was agreed with the server.
            "protocol": _protocol_of(srv),
            # True → the next spawn of this server gets the allow-listed env baseline
            # plus its own `env` only; False → it inherits the hub's whole
            # environment; None → the field does not apply, because this row spawns no
            # subprocess at all. Stamping True there would show a containment badge
            # for an HTTP server whose credentials live in `headers`, which the
            # baseline never touches.
            #
            # Three ways a row spawns nothing, not two. The first cut enumerated a
            # non-stdio server (persisted before DRA-25 refused them) and a stdio row
            # with no `command` — and missed the one an owner can create today:
            # `POST /api/admin/mcp` does no command validation, so a row with a
            # whitespace-only command or a shell metacharacter in it persists, and
            # `connect()` answers `unsafe_command` from `_command_argv()` BEFORE
            # `create_subprocess_exec`. Such a row reported `env_baseline: true` for a
            # child that never existed. `_command_argv()` is the same check `connect`
            # makes, so the row and the spawn cannot disagree.
            "env_baseline": (
                env_baseline
                if (srv.transport == TRANSPORT_STDIO and srv.command
                    and srv._command_argv())
                else None
            ),
            # Hermes absorption 4b — the owner's trust tier for this server and, per tool,
            # whether the server itself declared it read-only (the only claim a read-only
            # tier honours).
            "trust": _trust_of(srv),
            "conversation_only": bool(getattr(srv, "session_scope", None)),
            # SW-02 — the assistant it was imported from, until the owner connects it.
            "imported": imported if isinstance(imported := getattr(srv, "imported", ""), str) else "",
            "tools_allow": _patterns_of(srv, "tools_allow"),
            "tools_deny": _patterns_of(srv, "tools_deny"),
            # H548 — the exact tools the owner chose from the server's list; None: a server
            # saved without that review.
            "tools_selected": _patterns_of(srv, "tools_selected"),
            # H547 — tools the server offers that are not in the list: hidden by those two
            # filters, or marked in a way a stateless HTTP client may not call.
            "tools_hidden": getattr(srv, "tools_hidden", 0),
            "tools_unusable": getattr(srv, "tools_unusable", 0),
            "tools_count": len(srv.tools),
            "tools": [
                {
                    "name": t.name,
                    "description": t.description,
                    "definition_digest": getattr(t, "definition_digest", None),
                    **({"input_schema": getattr(t, "input_schema", None)}
                       if getattr(srv, "require_tool_consent", False) and not getattr(t, "read_only", False) else {}),
                    "read_only": getattr(t, "read_only", None) is True,
                    **(p if (p := _tool_price_fields(srv, t))["cost_usd"] is not None else {}),
                }
                for t in srv.tools
            ],
            "tool_prices": {
                t.name: _tool_price_fields(srv, t)
                for t in srv.tools
                if isinstance(getattr(t, "name", None), str)
            },
            # H552 — the resource/prompt tools this server's capabilities admit.
            "resource_tools": [t.name for t in getattr(srv, "utility_tools", [])],
            # H555 — tools withheld because their definition matched the scan (name,
            # findings, and the digest an owner names to release that exact definition),
            # and the launch shapes that refuse this server's spawn.
            "quarantined_tools": _safe_call(getattr(srv, "quarantined_tools", None)) or [],
            "config_findings": _safe_call(getattr(srv, "config_findings", None)) or [],
            # H502 — variables the saved entry declares in the clear that keep it from starting:
            # the name and why, never the value.
            "undelivered_env": _safe_call(lambda s=srv: _undelivered(s)) or [],
            # H547 / H556 — the operational keys in force (timeouts, keepalive, recycling,
            # parallel calls, CA bundle and client-certificate paths; never a secret).
            "options": _safe_call(lambda s=srv: dict(s.options)) or {},
            "require_tool_consent": bool(getattr(srv, "require_tool_consent", False)),
            "consent_grants": _consent_summary(srv),
            # H556 — connection health (state, retries, last error, next retry) and the
            # H553 sampling/elicitation counters; H553 — the owner's settings for both.
            "health": _health_of(srv),
            # H029 — what keeps it down, told apart (auth, configuration, outage …), and the
            # revision an edit names so it cannot overwrite a newer one.
            "failure": _safe_call(lambda s=srv: _failure_row(s)),
            # D08 — the newest failure with its time, also when the server works again.
            "last_failure": _safe_call(lambda s=srv: _last_failure_row(s)),
            "revision": _safe_call(lambda s=srv: _revision(s)),
            "key_header": _safe_call(lambda s=srv: _key_header(s)),
            # H556 — where the tool list above came from (``live`` or ``saved``) and how
            # long it still stands; None before the first listing.
            "tool_list": _safe_call(getattr(srv, "listing_status", None)),
            "sampling": _config_of(srv, "sampling"),
            "elicitation": _config_of(srv, "elicitation"),
            # G9 — how it signs in, where it came from, and which of its secrets are set
            # (names only; a value never leaves the store).
            **_g9_row(srv),
        })
    from agents.core import load_set

    host = getattr(orch.mcp, "host", None)
    budget = getattr(host, "budget", None)
    # H285: the saved servers the load set switched off, and what it names that is not saved.
    return {"servers": servers, "total": len(servers), "load_set": load_set.status("mcp"),
            "sampling_budget": _safe_call(getattr(budget, "status", None)),
            "pending_elicitations": _safe_call(getattr(host, "pending_elicitations", None)) or [],
            "elicitation_cards": _safe_call(getattr(host, "pending_elicitation_cards", None)) or []}


def _safe_call(fn):
    try:
        return fn() if callable(fn) else None
    except Exception:
        return None


def _consent_summary(srv) -> dict:
    lock = getattr(srv, "_consent_lock", None)
    try:
        if lock is not None:
            with lock:
                once = dict(getattr(srv, "_once_grants", {}) or {})
                sess = set(getattr(srv, "_session_grants", set()) or set())
        else:
            once = dict(getattr(srv, "_once_grants", {}) or {})
            sess = set(getattr(srv, "_session_grants", set()) or set())
        tools = sorted(
            {str(k[2]) for k in once if isinstance(k, tuple) and len(k) >= 3}
            | {str(k[2]) for k in sess if isinstance(k, tuple) and len(k) >= 3}
        )
        return {
            "once_total": int(sum(int(v) for v in once.values() if isinstance(v, int) and v > 0)),
            "session_total": len(sess),
            "tools": tools,
        }
    except Exception:
        return {"once_total": 0, "session_total": 0, "tools": []}


def _protocol_of(srv) -> Optional[dict]:
    status = _safe_call(getattr(srv, "protocol_status", None))
    return status if isinstance(status, dict) else None


def _health_of(srv) -> Optional[dict]:
    health = getattr(srv, "health", None)
    status = _safe_call(getattr(health, "status", None))
    if isinstance(status, dict):
        status["connected"] = bool(_safe_call(getattr(srv, "is_connected", None)))
    return status


def _config_of(srv, attr: str) -> Optional[dict]:
    return _safe_call(getattr(getattr(srv, attr, None), "to_config", None))


def _trust_of(srv) -> Optional[str]:
    trust = getattr(srv, "trust", None)
    return trust if isinstance(trust, str) else None


def _patterns_of(srv, attr: str) -> Optional[list]:
    value = getattr(srv, attr, None)
    return list(value) if isinstance(value, (list, tuple)) else None


def _tool_price_fields(srv, tool) -> dict:
    cost_fn = getattr(srv, "tool_cost", None)
    if callable(cost_fn):
        with suppress(Exception):
            res = cost_fn(tool)
            if isinstance(res, tuple) and len(res) == 2:
                cost_usd, price_status = res
                if isinstance(price_status, str) and (
                    cost_usd is None
                    or (isinstance(cost_usd, (int, float)) and not isinstance(cost_usd, bool))
                ):
                    return {"cost_usd": cost_usd, "price_status": price_status}
    return {"cost_usd": None, "price_status": "unknown"}


class MCPServerConfig(BaseModel):
    name: str
    transport: str = "stdio"
    command: Optional[str] = None
    url: Optional[str] = None
    #: Trust tier: ``read-only`` (default — only tools the server marks ``readOnlyHint``
    #: may be called) or ``full``.
    trust: str = "read-only"
    #: Glob patterns on tool names: ``tools_allow`` (None = every tool) and ``tools_deny``
    #: (a deny always wins). Attaching a server is not attaching every one of its tools.
    tools_allow: Optional[list[str]] = None
    tools_deny: Optional[list[str]] = None
    #: H553 — may this server ask Nerva for a model completion: ``off`` (default), ``ask``
    #: (an approval card per request) or ``auto`` (inside the budget and rate limit).
    sampling: Optional[str] = None
    #: H553 — may this server ask the owner for input (always as an approval card).
    elicitation: Optional[bool] = None
    #: G9 — ``oauth``: an HTTP server that needs a sign-in before it connects; ``api_key``:
    #: one that takes a key in a header (``key_header``, default ``Authorization: Bearer``).
    auth: Optional[str] = None
    key_header: Optional[str] = Field(default=None, max_length=64)
    #: H029 — secrets by name, for the encrypted store (never the config): a local server
    #: gets each in its environment, a remote one with ``api_key`` takes ``API_KEY``. In an
    #: edit, null removes one.
    secrets: Optional[dict[str, Optional[str]]] = None
    #: H270 — not a way in: a variable for the server is one of ``secrets``, whose names are
    #: checked. Sent anyway it is refused, not dropped in silence (``env_not_accepted``).
    env: Optional[Any] = None
    #: G9 / H550 — a pre-registered OAuth client for a server without dynamic registration:
    #: ``client_id``, ``scope`` and ``client_secret`` only. The secret goes to the encrypted
    #: store (``mcp.secret.<name>.OAUTH_CLIENT_SECRET``); the config keeps a reference.
    oauth: Optional[dict[str, str]] = None
    #: H547 / H556 — operational keys (``core.mcp.client.operational_options``): seconds
    #: per request and for the connect, the stdio keepalive (floored at 5), stdio idle and
    #: lifetime recycling, and whether the server takes concurrent calls.
    timeout: Optional[float] = None
    connect_timeout: Optional[float] = None
    keepalive_interval: Optional[float] = None
    idle_timeout_seconds: Optional[float] = None
    max_lifetime_seconds: Optional[float] = None
    #: H556 — ``false``: with servers connected at boot, start this one at boot instead of
    #: at its first use.
    lazy_connect: Optional[bool] = None
    supports_parallel_tool_calls: Optional[bool] = None
    #: H547 — which MCP protocol is tried first: ``auto`` (default, the handshake),
    #: ``stateless`` (2026-07-28 discovery) or ``legacy`` (the handshake alone).
    protocol: Optional[str] = None
    #: WP-18 — runtime consent and per-chat spend ceiling validated strictly by
    #: ``operational_options`` (typed as ``Any`` so ``bool``/out-of-range values return
    #: ``400 invalid_option`` rather than Pydantic coercion).
    require_tool_consent: Optional[Any] = None
    max_chat_spend_usd: Optional[Any] = None
    tool_costs: Optional[Any] = None
    #: H547 — HTTP only: ``true`` or a CA bundle path (``false`` is refused: verification
    #: is never turned off), and a client certificate for mTLS (a path or a list of one or
    #: two paths; ``client_key`` with a string ``client_cert``).
    ssl_verify: Optional[bool | str] = None
    client_cert: Optional[str | list[str]] = None
    client_key: Optional[str] = None
    #: H548 — save it without looking at it first (a server that is not running yet). Without
    #: this, ``POST /api/admin/mcp`` saves nothing: look at it at ``/api/admin/mcp/reviews``.
    unchecked: bool = False


class MCPServerEdit(MCPServerConfig):
    """An edit: only the fields sent change. ``name`` is the path's and cannot change."""

    model_config = ConfigDict(extra="forbid")
    name: Optional[str] = None
    trust: Optional[str] = None
    transport: Optional[str] = None
    #: The ``revision`` the owner's screen showed; a server changed since is not overwritten.
    revision: Optional[str] = Field(default=None, max_length=64)
    #: The program or the web address changed: hand it the stored secrets anyway. Off by
    #: default, and never for an OAuth sign-in.
    keep_secrets: bool = False


class ElicitationAnswer(BaseModel):
    content: dict


def _held_refusal(name: str):
    """H285: a saved server the load set switched off is not in the manager. Adding one
    of that name would duplicate it, and removing it would do nothing the owner can see:
    both refuse and name the list."""
    held = getattr(_web(), "mcp_held_names", None)
    if held is None or name not in held():
        return None
    return JSONResponse(
        {"error": "switched_off",
         "message": f"MCP server '{name}' is saved but switched off by the load set "
                    "(loadset.mcp_disabled / loadset.mcp_only); change the list and restart"},
        status_code=409,
    )


async def _managed_refusal():
    """G1 — the saved MCP server list is configuration: when the administrator pinned
    ``mcp.servers`` (or managed mode is on, or the managed configuration cannot be read),
    an add or a remove is refused before the live manager changes. 409, audited."""
    import asyncio

    from agents.core.managed_scope import ANY, ManagedRefused, audit_refusal, check_setting_write

    try:
        check_setting_write("mcp", "servers", ANY)
    except ManagedRefused as exc:
        await asyncio.to_thread(audit_refusal, exc, "mcp servers")
        return JSONResponse(exc.payload(), status_code=409)
    return None


def _safe_mode_refusal():
    """H275: in safe mode the saved servers are not loaded, so an add or a remove would
    rewrite the saved list from an empty manager. Both refuse until a normal boot."""
    from agents.core import safe_mode

    if not safe_mode.enabled():
        return None
    return JSONResponse(
        {"error": safe_mode.REASON,
         "message": "MCP servers cannot be added or removed in safe mode; restart normally first"},
        status_code=409,
    )


@router.post("/api/admin/mcp", dependencies=[Depends(admin_guard)])
async def admin_mcp_add(req: MCPServerConfig):
    """Save a new MCP server without looking at it first, when ``unchecked`` says so.

    Without it nothing is saved (428): ``POST /api/admin/mcp/reviews`` starts the server, shows
    its tools and what the scan found, and the owner installs the ones they choose (H548)."""
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    refusal = _safe_mode_refusal() or _held_refusal(req.name) or await _managed_refusal()
    if refusal is not None:
        return refusal
    if req.name in orch.mcp.servers:
        return JSONResponse({"error": f"MCP server '{req.name}' already exists"}, status_code=409)
    try:
        srv, values, _dropped = _checked_server(req)
    except _ConfigRefused as exc:
        return exc.response
    if getattr(req, "unchecked", False) is not True:
        return JSONResponse({"error": "review_required",
                             "message": "nothing was saved: look at the server first (POST /api/admin/mcp/reviews, "
                                        "or `nerva mcp add`), then choose its tools. To save it without "
                                        "looking, send unchecked: true"}, status_code=428)
    from agents.core.mcp.catalog import staging
    if staging(srv.name) is not None:
        return JSONResponse({"error": "under_review",
                             "message": f"'{srv.name}' is being checked; install it or cancel that first"},
                            status_code=409)
    if values:
        import asyncio

        from agents.core.mcp.catalog import store_secrets
        try:
            await asyncio.to_thread(store_secrets, req.name, values)
        except Exception:
            return JSONResponse({"error": "secret_store_unavailable"}, status_code=503)
    _register_server(orch, srv)
    _audit(orch, "mcp.add", f"the owner added the MCP server {req.name} without looking at it first",
           {"server": req.name, "transport": srv.transport, "command": srv.command, "url": srv.url,
            "trust": srv.trust, "secret_names": sorted(values)})
    return {"ok": True, "server": req.name, "message": f"MCP server '{req.name}' added"}


class _ConfigRefused(Exception):
    """A server configuration that is not taken, as the answer the caller gives."""

    def __init__(self, error: str, message: str = "", *, status: int = 400, **more):
        super().__init__(error)
        self.response = JSONResponse({"error": error, **more, **({"message": message} if message else {})},
                                     status_code=status)


def _checked_server(req, held=None):
    """The one check of a server the owner typed, for an add, an edit and a test connection:
    ``(server, secret values to store, secret names to delete)``, or :class:`_ConfigRefused`.
    *held* is the server an edit starts from. Nothing is saved, stored or started here."""
    from core.mcp.client import (
        OPTION_KEYS,
        TRUST_TIERS,
        MCPServer,
        normalize_trust,
        operational_options,
        tls_options_refusal,
        tool_patterns_over_bounds,
    )
    from core.mcp.host_requests import SAMPLING_MODES, normalize_sampling_mode
    from core.mcp.http_transport import normalize_transport, validate_mcp_url

    from agents.core.mcp import declared_env, manage
    from agents.core.mcp.catalog import NAME_RE, secret_refs

    if getattr(req, "env", None):
        raise _ConfigRefused("env_not_accepted", "a variable for the server goes under secrets, by name; "
                                                 "the names there are checked")
    # Accepting an "sse" config used to register + persist a server that could never
    # connect, so the admin list showed a permanently dead row. Reject it here,
    # before anything is written (DRA-25).
    transport = normalize_transport((req.transport or "stdio").strip().lower())
    if transport not in ("stdio", "streamable-http"):
        raise _ConfigRefused("unsupported_transport", transport=req.transport,
                             supported=["stdio", "streamable-http"])
    if transport == "streamable-http":
        # G9: the client speaks Streamable HTTP (still armed by JARVIS_MCP_HTTP_CLIENT at
        # connect). The URL is checked here so a bad one is never saved.
        problem = validate_mcp_url(req.url)
        if problem:
            raise _ConfigRefused("invalid_url", reason=problem)
    trust = normalize_trust(getattr(req, "trust", "read-only"))
    if trust is None:
        raise _ConfigRefused("invalid_trust", trust=req.trust, supported=list(TRUST_TIERS))
    for field in ("tools_allow", "tools_deny"):
        patterns = getattr(req, field, None)
        # Over the 64-pattern / 128-char bounds is refused, not trimmed: a trimmed
        # filter differs from what was sent, and a trimmed deny shows the tool it named.
        if patterns is not None and (
            not isinstance(patterns, list)
            or not all(isinstance(p, str) and p.strip() for p in patterns)
            or tool_patterns_over_bounds(patterns)
        ):
            raise _ConfigRefused("invalid_tool_filter", field=field)
    sampling = normalize_sampling_mode(getattr(req, "sampling", None))
    if sampling is None:
        raise _ConfigRefused("invalid_sampling", sampling=req.sampling, supported=list(SAMPLING_MODES))
    if not isinstance(req.name, str) or not NAME_RE.match(req.name):
        raise _ConfigRefused("invalid_name", "a server name is letters, digits, - and _ (at most 64)")
    auth = getattr(req, "auth", None)
    if auth not in (None, "none", "oauth", "api_key") or (auth == "api_key" and transport != "streamable-http"
                                                          and held is None):
        raise _ConfigRefused("invalid_auth", supported=["none", "oauth", "api_key"])
    oauth_pins, oauth_secret = _oauth_overrides(getattr(req, "oauth", None))
    if oauth_pins is None or (oauth_pins and transport != "streamable-http"):
        raise _ConfigRefused("invalid_oauth",
                             "oauth takes client_id, scope and client_secret, for an HTTP server")
    raw_options = {key: getattr(req, key, None) for key in sorted(OPTION_KEYS)}
    options, bad_option = operational_options(raw_options, strict=True)
    bad_option = bad_option or tls_options_refusal(transport, raw_options)
    if bad_option:
        raise _ConfigRefused("invalid_option", option=bad_option.split(":", 1)[-1])
    same_kind = held is not None and held.transport == transport
    # H502: a variable the saved entry declares in the clear is answered by typing it as a key
    # or removing it, under the same name; what is not answered keeps the server down, also
    # when the edit makes a remote server a local one or the other way round.
    declared = getattr(held, "declared_env", None)
    secrets = dict(getattr(req, "secrets", None) or {})
    if declared is not None:
        waiting = set(declared_env.names(declared))
        declared = declared_env.without(declared, waiting.intersection(secrets))
        known = {*held.secret_env, *secret_refs(held.secret_headers), *secret_refs(held.oauth)} if same_kind else set()
        secrets = {n: v for n, v in secrets.items() if v is not None or n not in waiting - known}
    # The client of a sign-in the server no longer uses goes with it.
    keeps_pins = same_kind and getattr(req, "oauth", None) is None and (auth or "none") in (held.auth, "oauth")
    pins = oauth_pins or (dict(held.oauth) if keeps_pins else {})
    try:
        secret_env, secret_headers, values, dropped = manage.secret_plan(
            transport, auth, secrets, getattr(req, "key_header", None),
            env_names=held.secret_env if same_kind else None,
            headers=held.secret_headers if same_kind else None, oauth=pins)
    except manage.SecretPlanError as exc:
        raise _ConfigRefused("invalid_secret", str(exc)) from None
    if names_secret(oauth_secret):                               # H272
        raise _ConfigRefused("invalid_secret", f"client_secret: {HOLDS_THE_VALUE}")
    if secret_headers and manage.sends_in_clear(req.url):
        raise _ConfigRefused("insecure_url", "a key is sent over https only, except to an address on your own network")
    if oauth_secret:
        values["OAUTH_CLIENT_SECRET"] = oauth_secret
    srv = MCPServer(
        name=req.name,
        options=options,
        # Persist the NORMALISED value, not req.transport. The gate above lower-cases
        # and strips only for its own comparison, so "  STDIO  " passed it and then
        # stored a spelling connect() does not dispatch on — re-creating the
        # permanently-dead admin row this row exists to remove, one case further in.
        transport=transport,
        command=req.command,
        url=req.url,
        trust=trust,
        tools_allow=getattr(req, "tools_allow", None),
        tools_deny=getattr(req, "tools_deny", None),
        sampling={**(held.sampling.to_config() if held is not None else {}), "mode": sampling},
        elicitation=_elicitation(req, held),
        auth=auth if transport == "streamable-http" else None,
        oauth=pins or None,
        secret_env=secret_env,
        secret_headers=secret_headers,
        # What the owner's edit does not type but the server keeps.
        cwd=held.cwd if same_kind else None,
        env=dict(held.env) if same_kind else None,
        origin=dict(held.origin) if held is not None else None,
        accepted_definitions=dict(held.accepted_definitions) if held is not None else None,
        tools_selected=held.tools_selected if held is not None else None,
        imported=getattr(held, "imported", "") if held is not None else "",
        declared=declared,
    )
    if declared is not None:
        srv.declared_why = dict(getattr(held, "declared_why", None) or {})
    refused = srv.config_findings()
    if refused:
        # H555: a launch shape the validator refuses is never saved (and never spawned).
        raise _ConfigRefused("config_refused", "this server configuration matches a refused shape",
                             findings=refused)
    return srv, values, dropped


def _elicitation(req, held):
    wanted = getattr(req, "elicitation", None)
    if held is None:
        return wanted
    kept = held.elicitation.to_config()
    return kept if wanted is None else {**kept, "enabled": wanted}


def _oauth_overrides(raw) -> tuple[Optional[dict], Optional[str]]:
    """``(pins, client_secret)`` from the owner's ``oauth`` block; ``(None, None)`` when it is
    malformed. The secret is replaced by a reference to the server's stored secret."""
    if raw is None:
        return {}, None
    if not isinstance(raw, dict) or set(raw) - {"client_id", "client_secret", "scope"} or not all(
            isinstance(v, str) and v.strip() and len(v) <= 2048 and not any(c in v for c in "\r\n\x00")
            for v in raw.values()):
        return None, None
    pins = {k: raw[k].strip() for k in ("client_id", "scope") if k in raw}
    secret = raw.get("client_secret")
    if secret:
        if "client_id" not in pins:
            return None, None
        pins["client_secret"] = "${OAUTH_CLIENT_SECRET}"  # nosec B105 - a reference to a stored secret, not a secret
    return pins, secret


def _register_server(orch, srv) -> None:
    """The one place a new server joins the live manager and the saved list."""
    from agents.core.mcp.client import new_grant_id

    # H150: a name used before starts clean, whatever was approved for its predecessor.
    srv.grant_id = new_grant_id()
    if callable(getattr(type(orch.mcp), "register", None)):
        orch.mcp.register(srv)          # host services + reconnect policy (H553/H556)
    else:
        orch.mcp.servers[srv.name] = srv
    # Persist to settings DB
    _web()._save_mcp_config()


@router.delete("/api/admin/mcp/{name}", dependencies=[Depends(admin_guard)])
async def admin_mcp_remove(name: str):
    """Remove an MCP server configuration."""
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    refusal = _safe_mode_refusal() or _held_refusal(name) or await _managed_refusal()
    if refusal is not None:
        return refusal
    if name not in orch.mcp.servers:
        return JSONResponse({"error": f"MCP server '{name}' not found"}, status_code=404)
    if name in _CHANGING:
        return _busy(name)
    _CHANGING.add(name)
    try:
        srv = orch.mcp.servers[name]
        await srv.close()
        # G9: its stored secrets go, and its OAuth tokens are revoked and deleted. Before the
        # server does: what could not be deleted would wait for the next server of this name,
        # and nothing in the list would be left to try again with.
        cleanup = await _forget_credentials(name)
        cleanup["shares_withdrawn"] = await _withdraw_shares(orch, name)
        incomplete = _incomplete(cleanup)
        removed = not incomplete
        if not removed:
            srv.new_grant()
        elif callable(getattr(type(orch.mcp), "remove_server", None)):
            # Closed in every state — connected, connecting, waiting to reconnect — so no
            # child is left running outside the manager (H556).
            await orch.mcp.remove_server(name)
        else:
            orch.mcp.servers.pop(name, None)
        if not _save_config():
            incomplete.append("settings")
    finally:
        _CHANGING.discard(name)
    _audit(orch, "mcp.remove", f"the owner removed the MCP server {name}" if removed else
           f"the owner asked to remove the MCP server {name}; it was kept", {"server": name, **cleanup,
                                                                              "incomplete": incomplete})
    if not incomplete:
        message = f"MCP server '{name}' removed" + _vendor_note(cleanup)
    elif removed:
        message = f"MCP server '{name}' removed, but {_left(cleanup, incomplete)}"
    else:
        message = (f"MCP server '{name}' disconnected but not removed: {_left(cleanup, incomplete)}. "
                   "Check that the hub can write its data folder, then remove it again")
    return {"ok": not incomplete, "server": name, "message": message, "removed": removed,
            "incomplete": incomplete, **cleanup}


@router.post("/api/admin/mcp/{name}/connect", dependencies=[Depends(admin_guard)])
async def admin_mcp_connect(name: str):
    """Connect to an MCP server and discover tools."""
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    if name not in orch.mcp.servers:
        return JSONResponse({"error": f"MCP server '{name}' not found"}, status_code=404)
    srv = orch.mcp.servers[name]
    was_imported = bool(getattr(srv, "imported", ""))
    try:
        # connect() returns False for a failed handshake (and for any non-stdio
        # transport). Reporting a hardcoded connected:true made every dead server
        # look healthy in the admin panel. Through the manager when it can (H556): the
        # server gets the host services and the reconnect policy before it connects.
        if callable(getattr(type(orch.mcp), "connect_server", None)):
            connected = bool(await orch.mcp.connect_server(name))
        else:
            connected = bool(await srv.connect())
        if was_imported and not srv.imported:
            _save_config()                  # SW-02: from now on it is like any other server
        body = {
            "ok": connected,
            "server": name,
            "connected": connected,
            "tools_count": len(srv.tools),
            "tools": [{"name": t.name, "description": t.description} for t in srv.tools],
        }
        if not connected:
            body["error"] = "connect_failed"
            body["reason"] = getattr(srv, "last_error", None)
            body["failure"] = _safe_call(lambda: _connect_failure(srv))
        return body
    except Exception:
        from core.log_safe import log_safe
        logger.exception("MCP server probe failed: %s", log_safe(name))
        return JSONResponse({"error": "internal error", "server": name, "code": 500}, status_code=500)


@router.post("/api/admin/mcp/{name}/disconnect", dependencies=[Depends(admin_guard)])
async def admin_mcp_disconnect(name: str):
    """Disconnect from an MCP server."""
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    if name not in orch.mcp.servers:
        return JSONResponse({"error": f"MCP server '{name}' not found"}, status_code=404)
    srv = orch.mcp.servers[name]
    was_up = bool(srv._proc or getattr(srv, "_http", None) is not None)
    # Always: a server waiting to reconnect, or mid-connect, is stopped too (H556).
    await srv.close()
    if was_up:
        return {"ok": True, "server": name, "message": f"MCP server '{name}' disconnected"}
    return {"ok": True, "server": name, "message": f"MCP server '{name}' was not connected"}


@router.post("/api/admin/mcp/elicitations/{card_id}/answer", dependencies=[Depends(admin_guard)])
async def admin_mcp_elicitation_answer(card_id: str, body: ElicitationAnswer):
    """H553 — the owner's typed answer to an MCP server's request for input.

    The card stays in the ordinary approval queue; this fills its fields (checked against
    the schema the server sent) and approves it in one step. Rejecting the card there
    declines; a card nobody answers is cancelled when it times out."""
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    host = getattr(orch.mcp, "host", None)
    if host is None:
        return JSONResponse({"error": "elicitation_unavailable"}, status_code=503)
    with responder_scope(Responder.owner_web()):
        result = host.answer_elicitation(card_id, body.content)
    if not result.get("ok"):
        # too_late: the call that asked ended before the answer; the card was withdrawn.
        status = {"unknown_elicitation": 404, "too_late": 410,
                  "already_answered": 409}.get(result.get("error"), 400)
        return JSONResponse(result, status_code=status)
    return result


async def _same_origin(request: Request) -> None:
    """A catalog install or a sign-in starts a third-party program or mints a credential.
    The admin guard trusts loopback on a default install, so a page the owner visits could
    otherwise post here: a write must be JSON (which forces the browser's pre-check the CORS
    allow-list decides) and a request the browser marks cross-site is refused."""
    if request.headers.get("sec-fetch-site", "").lower() == "cross-site":
        raise HTTPException(status_code=403, detail="this change must come from Nerva's own page")
    if request.method in ("POST", "PATCH"):
        kind = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if kind != "application/json":
            raise HTTPException(status_code=415, detail="expected application/json")


_WRITE = [Depends(admin_guard), Depends(_same_origin)]


# ── H029 / H150 / H205: test, edit, refresh, read failures, revoke ─────────────

#: Names an edit or a revoke is changing now. A second one is refused, not queued: it was
#: decided on what the first is replacing.
_CHANGING: set[str] = set()


def _busy(name: str) -> JSONResponse:
    return JSONResponse({"error": "busy", "message": f"MCP server '{name}' is being changed; try again"},
                        status_code=409)


def _save_config() -> bool | None:
    """Save the server list; False when it could not be written, so the next hub start would
    bring back what is saved now, an ended grant included. None: the administrator holds the
    list (G1), and the hub never writes it."""
    from agents.core.managed_scope import ManagedRefused

    try:
        _web()._save_mcp_config()
        return True
    except ManagedRefused:
        return None
    except Exception:
        logger.warning("MCP: the server list could not be saved", exc_info=True)
        return False


def _incomplete(done: dict) -> list[str]:
    """What an end of access did not end: a part that failed is None (or, signed_out, False)."""
    return [k for k in ("shares_withdrawn", "secrets_removed", "signed_out")
            if k in done and (done[k] is None or done[k] is False)]


def _left(done: dict, incomplete: list[str]) -> str:
    signed = ("its sign-in could not be deleted here, though its server has ended it"
              if done.get("oauth_revoked") is True else
              "its sign-in could not be deleted and can still be used")
    words = {"shares_withdrawn": "the guests' use of it could not be ended",
             "secrets_removed": "its stored secrets could not be deleted", "signed_out": signed,
             "settings": "the change could not be saved, so the next start of the hub undoes it"}
    return "; ".join(words[k] for k in incomplete)


def _vendor_note(done: dict) -> str:
    """What the owner has to know after a sign-out the authorization server did not confirm."""
    if not done.get("oauth_held") or done.get("oauth_revoked") is True:
        return ""
    return (". Its sign-in is deleted here, but the server that issued it did not confirm that it "
            "ended it: end the access in your account there too")


def _connect_failure(srv) -> Optional[dict]:
    from agents.core.mcp import manage

    unset = manage.unset_secrets(srv)
    return manage.explain(srv.last_error or "connect_failed", srv.failure_detail, unset=unset,
                          held=manage.why_held(srv))


def _failure_row(srv) -> Optional[dict]:
    from agents.core.mcp import manage

    return manage.failure_of(srv)


def _last_failure_row(srv) -> Optional[dict]:
    from agents.core.mcp import manage

    return manage.last_failure(srv)


def _undelivered(srv) -> list[dict]:
    from agents.core.mcp.declared_env import why_held

    return why_held(srv)


def _key_header(srv) -> Optional[str]:
    from agents.core.mcp import manage

    return manage.key_header(srv)


def _revision(srv) -> str:
    from agents.core.mcp.client import _saved_row
    from agents.core.mcp.saved_reload import config_digest

    return config_digest(_saved_row(srv))[:16]


def _owned_server(name: str):
    """``(orch, server, None)`` for a saved server of the owner's, or ``(orch, None, refusal)``."""
    orch = get_orch()
    if not orch:
        return None, None, JSONResponse({"error": "not initialized"}, status_code=503)
    srv = orch.mcp.servers.get(name)
    if srv is None:
        return orch, None, JSONResponse({"error": f"MCP server '{name}' not found"}, status_code=404)
    if getattr(srv, "session_scope", None):
        return orch, None, JSONResponse(
            {"error": "session_server",
             "message": "an editor handed this server over for one conversation; change it there"},
            status_code=409)
    return orch, srv, None


def _edited(srv, body: MCPServerEdit):
    """``(config, new server, values, dropped)``: the saved server with the edit's fields over it."""
    from agents.core.mcp.client import OPTION_KEYS
    from agents.core.mcp.http_transport import normalize_transport

    sent = {f: getattr(body, f) for f in body.model_fields_set
            if f not in ("name", "revision", "keep_secrets")}
    if body.name not in (None, srv.name):
        raise _ConfigRefused("name_fixed", "a server's name cannot change; add it again under the new name")
    base = {"name": srv.name, "transport": srv.transport, "command": srv.command, "url": srv.url,
            "trust": srv.trust, "tools_allow": srv.tools_allow, "tools_deny": srv.tools_deny or None,
            "sampling": srv.sampling.mode, "auth": srv.auth,
            **{k: v for k, v in srv.options.items() if k in OPTION_KEYS}}
    for field in ("trust", "transport"):
        if field in sent and sent[field] is None:
            sent.pop(field)
    if "client_cert" in sent:
        base.pop("client_key", None)
    if normalize_transport(sent.get("transport", srv.transport)) != srv.transport:
        # The other transport's fields mean nothing here.
        for field in ("command", "url", "auth", "ssl_verify", "client_cert", "client_key"):
            base.pop(field, None)
    config = MCPServerConfig(**{**base, **sent})
    new, values, dropped = _checked_server(config, held=srv)
    if not (new.command or new.url):
        raise _ConfigRefused("missing_target", "a local server needs a command, a remote one an address")
    if new.tools_selected and any(getattr(new, k) != getattr(srv, k) for k in ("transport", "command", "url", "cwd")):
        # H548: the tools were chosen from another program's (or address's) list.
        new.tools_selected = []
    return new, values, dropped


def _changed_fields(old, new) -> list[str]:
    from agents.core.mcp.client import _saved_row

    before, after = _saved_row(old), _saved_row(new)
    return sorted(k for k in {*before, *after} - {"grant_id"} if before.get(k) != after.get(k))


async def _withdraw_shares(orch, name: str) -> Optional[int]:
    """End the guests' use of a server; None when the ledger could not be changed."""
    import asyncio

    from agents.core.mcp import manage

    try:
        return await asyncio.to_thread(manage.withdraw_shares, name, audit=getattr(orch, "audit", None))
    except Exception:
        logger.warning("MCP: guest shares of a server could not be withdrawn", exc_info=True)
        return None


class MCPProbe(MCPServerConfig):
    model_config = ConfigDict(extra="forbid")


async def _probe(orch, srv, source) -> JSONResponse:
    from agents.core.mcp import manage

    srv.secret_source = source
    stop = _safe_call(lambda: orch.mcp._halted(srv.name))
    watched = getattr(orch.mcp, "under_review", [])    # the credential boundary knows its typed keys from here
    watched.append(srv)
    try:
        result = await manage.probe(srv, stop=stop if isinstance(stop, str) else None, host=orch.mcp.host)
    finally:
        watched.remove(srv)
    if result is None:
        return JSONResponse({"error": "busy", "message": "two tests are running; try again in a moment"},
                            status_code=429)
    _audit(orch, "mcp.probe", f"the owner tested a connection to the MCP server {srv.name}",
           {"server": srv.name, "transport": srv.transport, "command": srv.command, "url": srv.url,
            "ok": result["ok"], "class": (result["failure"] or {}).get("class")})
    return nocache_json(result)


@router.post("/api/admin/mcp/probe", dependencies=_WRITE)
async def admin_mcp_probe(body: MCPProbe):
    """Test a server before adding it: connect, list its tools, close. Nothing is saved, no
    tool is called, and typed secrets stay in memory. A local server's program does run."""
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    refusal = _safe_mode_refusal() or _held_refusal(body.name) or await _managed_refusal()
    if refusal is not None:
        return refusal
    if body.name in orch.mcp.servers:
        return JSONResponse({"error": f"MCP server '{body.name}' already exists",
                             "message": "test the saved server, or an edit of it"}, status_code=409)
    try:
        srv, values, _dropped = _checked_server(body)
    except _ConfigRefused as exc:
        return exc.response
    srv.stored_sign_in = False
    return await _probe(orch, srv, values.get)


@router.post("/api/admin/mcp/{name}/probe", dependencies=_WRITE)
async def admin_mcp_probe_saved(name: str, body: MCPServerEdit):
    """Test a saved server beside its live connection, or an edit of it before it is saved.
    An edit that points elsewhere is tested without the stored secrets and sign-in, and one
    that changes how the server signs in without the old sign-in: as it would be saved."""
    from agents.core.mcp import manage
    from agents.core.mcp.catalog import read_secret

    orch, saved, refusal = _owned_server(name)
    refusal = refusal or _safe_mode_refusal() or await _managed_refusal()
    if refusal is not None:
        return refusal
    try:
        srv, values, dropped = _edited(saved, body)
    except _ConfigRefused as exc:
        return exc.response
    moved = manage.target_of(saved) != manage.target_of(srv)
    stored = body.keep_secrets or not moved
    srv.stored_sign_in = not moved and not manage.leaves_sign_in(saved, srv)

    def source(secret: str) -> Optional[str]:
        if secret in values:
            return values[secret]
        return read_secret(name, secret) if stored and secret not in dropped else None

    return await _probe(orch, srv, source)


@router.patch("/api/admin/mcp/{name}", dependencies=_WRITE)
async def admin_mcp_edit(name: str, body: MCPServerEdit):
    """Change a saved server. Every edit ends the runtime consents and the approval cards
    given before it. When the program or the web origin changes, the released definitions,
    the OAuth sign-in and the guests' shares end too, and the stored secrets are deleted
    (unless ``keep_secrets``). On the same origin the sign-in ends when ``auth`` changes to
    something else. A server that was wanted up is connected again."""
    import asyncio

    from agents.core.mcp import manage
    from agents.core.mcp.catalog import delete_secrets, secret_refs
    from agents.core.mcp.client import new_grant_id

    orch, old, refusal = _owned_server(name)
    refusal = refusal or _safe_mode_refusal() or _held_refusal(name) or await _managed_refusal()
    if refusal is not None:
        return refusal
    if name in _CHANGING:
        return _busy(name)
    if body.revision is not None and body.revision != _revision(old):
        return JSONResponse({"error": "changed_elsewhere", "revision": _revision(old),
                             "message": "this server changed since you opened it; read it again"},
                            status_code=409)
    try:
        new, values, dropped = _edited(old, body)
    except _ConfigRefused as exc:
        return exc.response
    moved = manage.target_of(old) != manage.target_of(new)
    if moved:
        # A release names a definition of the peer that was there before, and the catalog
        # vouched for that peer only.
        new.accepted_definitions = {}
        if new.origin:
            new.origin = {"kind": "edited", "catalog": None, "from": old.origin.get("catalog")}
    changed = _changed_fields(old, new)
    if not changed and not values and not dropped:
        return {"ok": True, "server": name, "changed": [], "message": "nothing changed", "revision": _revision(old)}
    new.grant_id = new_grant_id()
    _CHANGING.add(name)
    try:
        ended: dict = {}
        if not _save_config():
            # Tried before anything is stored: a new key saved beside the old address would be
            # sent there after the next start.
            return JSONResponse({"error": "not_saved", "message":
                                 "not saved: the hub's settings cannot be written; nothing changed"}, status_code=503)
        if moved:
            ended["shares_withdrawn"] = await _withdraw_shares(orch, name)
            if ended["shares_withdrawn"] is None:
                return JSONResponse({"error": "shares_unavailable", "message":
                                     "not saved: the guests' use of this server could not be ended"},
                                    status_code=503)
        held = {*new.secret_env, *secret_refs(new.secret_headers), *secret_refs(new.oauth)}
        orphans = [n for n in {*old.secret_env, *secret_refs(old.secret_headers), *secret_refs(old.oauth),
                               *dropped} if n not in held or n in dropped]
        try:
            ended.update(await _swap_access(old, new, values, moved=moved,
                                            drop=None if moved and not body.keep_secrets else orphans))
        except Exception as exc:
            logger.warning("MCP edit: the store refused a change (type=%s)", type(exc).__name__)
            return JSONResponse({"error": "secret_store_unavailable", "message":
                                 "not saved: the hub's secret store could not be changed. The stored secrets and "
                                 "the sign-in are as they were" + ("; the guests' use of this server has ended"
                                                                   if ended.get("shares_withdrawn") else "")},
                                status_code=503)
        was_wanted = bool(old.wanted)
        if not await orch.mcp.replace_server(old, new):
            if name not in orch.mcp.servers:
                await asyncio.to_thread(delete_secrets, name)
            return JSONResponse({"error": "changed_elsewhere",
                                 "message": "this server changed while the edit was applied; its stored secrets "
                                            "or sign-in may have changed already; read it again"},
                                status_code=409)
        saved = bool(_save_config())
    finally:
        _CHANGING.discard(name)
    audited = _audit(orch, "mcp.edit", f"the owner edited the MCP server {name}",
                     {"server": name, "changed": changed, "moved": moved, "transport": new.transport,
                      "command": new.command, "url": new.url, "secret_names": sorted(values), "saved": saved, **ended})
    connected = bool(await orch.mcp.connect_server(name)) if was_wanted else None
    return nocache_json({
        "ok": saved, "server": name, "changed": changed, "moved": moved, "secrets_stored": sorted(values),
        "secrets_removed": sorted(dropped), **ended, "audited": audited, "revision": _revision(new),
        "connected": connected, "tools_count": len(new.tools),
        "failure": _connect_failure(new) if connected is False else None,
        "message": (f"'{name}' " + ("saved" if saved else "changed, but " + _left(ended, ["settings"]))
                    + ("" if connected is None else " and connected again" if connected and saved
                       else "; it connected again" if connected else "; it did not connect") + _vendor_note(ended)
                    + ("; none of its tools is offered until you choose them again"
                       if old.tools_selected and new.tools_selected == [] else "")),
    })


async def _swap_access(old, new, values: dict, *, moved: bool, drop: Optional[list]) -> dict:
    """What an edit does to the store, in one write: the old secrets in *drop* (None: all) go,
    *values* are stored, and the sign-in goes when it no longer belongs to the server. When
    the write fails this raises, and the store and the sign-in are what they were."""
    import asyncio

    from agents.core.mcp import manage, oauth_client
    from agents.core.mcp.catalog import change_secrets

    def change(records=()) -> int:
        return change_secrets(old.name, values, drop=drop, also=records)

    out: dict = {}
    if (oauth_client.can_sign_in(old) and (moved or manage.leaves_sign_in(old, new))):
        # On the same address the issuer pin stays: it is the same server.
        done = await oauth_client.sign_out(old.name, forget=moved, change=change)
        out = {"oauth_revoked": done.get("revoked"), "oauth_held": done.get("held")}
        removed = done.get("removed")
    else:
        removed = await asyncio.to_thread(change)
    if moved:
        out["old_secrets_removed"] = removed
    return out


@router.post("/api/admin/mcp/{name}/refresh", dependencies=_WRITE)
async def admin_mcp_refresh(name: str):
    """Read a connected server's tool list again. Consent stays only for unchanged tools."""
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    if name not in orch.mcp.servers:
        return JSONResponse({"error": f"MCP server '{name}' not found"}, status_code=404)
    from agents.core.mcp import manage

    srv = orch.mcp.servers[name]
    done = await orch.mcp.refresh_tools(name)
    ok = done["status"] == "refreshed"
    failure = None
    if not ok:
        failure = (_connect_failure(srv) if done["status"] == "failed"
                   else manage.explain(done.get("reason") or done["status"]))
    return nocache_json({**done, "ok": ok, "server": name, "tools_count": len(srv.tools), "failure": failure})


@router.get("/api/admin/mcp/{name}/log", dependencies=[Depends(admin_guard)])
async def admin_mcp_log(name: str):
    """One server's failures: each with its class and what to do, the refused calls, and the
    end of a local server's own error output. Secrets are masked; the log is in memory only."""
    import asyncio

    from agents.core.mcp import manage

    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    srv = orch.mcp.servers.get(name)
    if srv is None:
        return JSONResponse({"error": f"MCP server '{name}' not found"}, status_code=404)
    return nocache_json(await asyncio.to_thread(manage.server_log, srv))


class MCPRevoke(BaseModel):
    model_config = ConfigDict(extra="forbid")
    #: Also delete its stored secrets and sign out (revoking the tokens at the server).
    credentials: bool = False


@router.post("/api/admin/mcp/{name}/revoke", dependencies=_WRITE)
async def admin_mcp_revoke(name: str, body: MCPRevoke):
    """End everything this server was given, and keep its settings: it is disconnected, its
    consents and released definitions are cleared, the guests' shares are withdrawn, and an
    approval card given before this cannot run after it, a reconnect included."""
    orch, srv, refusal = _owned_server(name)
    refusal = refusal or _safe_mode_refusal() or _held_refusal(name) or await _managed_refusal()
    if refusal is not None:
        return refusal
    if name in _CHANGING:
        return _busy(name)
    _CHANGING.add(name)
    try:
        await srv.close()
        srv.new_grant()
        saved = bool(_save_config())
        out: dict = {"shares_withdrawn": await _withdraw_shares(orch, name)}
        if body.credentials:
            out.update(await _forget_credentials(name))
    finally:
        _CHANGING.discard(name)
    incomplete = [*_incomplete(out), *([] if saved else ["settings"])]
    audited = _audit(orch, "mcp.revoke", f"the owner revoked the access of the MCP server {name}",
                     {"server": name, "credentials": body.credentials, **out, "incomplete": incomplete})
    return nocache_json({"ok": not incomplete, "server": name, **out, "incomplete": incomplete, "audited": audited,
                         "message": (f"'{name}' disconnected; its access is revoked{_vendor_note(out)}"
                                     if not incomplete else
                                     f"'{name}' disconnected, but not all of its access is revoked: "
                                     f"{_left(out, incomplete)}. Check that the hub can write its data folder, "
                                     "then revoke again")})


# ── G9: the MCP catalog, install, and sign-in (H549, H550, H692) ───────────────

class MCPConsentGrantBody(BaseModel):
    definition_digest: str = Field(..., pattern=r"^[a-f0-9]{64}$")
    tool: str = Field(..., min_length=1, max_length=200)
    duration: str = "once"
    session_id: Optional[str] = Field(None, max_length=200)
    session_instance: Optional[str] = Field(None, max_length=200)


@router.post("/api/admin/mcp/{name}/consent", dependencies=_WRITE)
async def admin_mcp_grant_consent(name: str, body: MCPConsentGrantBody):
    """WP-18 — grant one-use ('once') or conversation-bound ('session') MCP tool consent."""
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    if name not in orch.mcp.servers:
        return JSONResponse({"error": f"MCP server '{name}' not found"}, status_code=404)
    srv = orch.mcp.servers[name]
    instance = body.session_instance or None
    checkpoints = getattr(orch, "checkpoints", None)
    if not body.session_id:
        instance = None  # an instance of no conversation names nothing
    elif checkpoints is not None:
        # Tied to this conversation as it is now: one started later under the same id is another.
        from agents.core.session_continuation import current_instance

        current = current_instance(checkpoints, body.session_id)
        if current is None or instance not in (None, current):
            gone = (f"No conversation has the id '{body.session_id}'" if current is None else
                    f"The conversation '{body.session_id}' is not the one this request names")
            return JSONResponse(
                {"error": "session_not_found", "server": name,
                 "message": f"{gone}, so nothing was allowed."},
                status_code=404)
        instance = current
    try:
        return srv.grant_consent(
            body.tool.strip(),
            duration=body.duration,
            expected_definition_digest=body.definition_digest,
            session_id=body.session_id,
            session_instance=instance,
        )
    except ValueError as exc:
        status = 409 if str(exc) in {"definition_changed", "unlisted_tool"} else 400
        return JSONResponse({"error": str(exc), "server": name}, status_code=status)


@router.delete("/api/admin/mcp/{name}/consent", dependencies=_WRITE)
async def admin_mcp_revoke_consent(
    name: str,
    tool: Optional[str] = None,
    session_id: Optional[str] = None,
):
    """WP-18 — revoke matching or all runtime MCP tool consent grants without clearing spend tallies."""
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    if name not in orch.mcp.servers:
        return JSONResponse({"error": f"MCP server '{name}' not found"}, status_code=404)
    srv = orch.mcp.servers[name]
    removed = srv.revoke_consent(tool, session_id=session_id)
    return {"ok": True, "server": name, "removed": removed}


def _g9_row(srv) -> dict:
    from agents.core.mcp import oauth_client
    from agents.core.mcp.catalog import read_secret

    auth = getattr(srv, "auth", "none")
    auth = auth if isinstance(auth, str) else "none"
    names = getattr(srv, "secret_env", None) or []
    names = list(names) if isinstance(names, (list, tuple)) else []
    import re as _re

    for refs in (getattr(srv, "secret_headers", None), getattr(srv, "oauth", None)):
        if isinstance(refs, dict):
            names += [m for t in refs.values() for m in _re.findall(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", str(t))]
    origin = getattr(srv, "origin", None)
    name = getattr(srv, "name", "")
    transport = getattr(srv, "transport", "")
    oauth = None
    if transport == "streamable-http" and isinstance(name, str):
        oauth = _safe_call(lambda: oauth_client.status(name))
    return {
        "auth": auth,
        "origin": dict(origin) if isinstance(origin, dict) else None,
        "secrets": [{"name": n, "set": bool(_safe_call(lambda n=n: read_secret(name, n)))}
                    for n in dict.fromkeys(names)],
        "oauth": oauth,
    }


async def _forget_credentials(name: str) -> dict:
    """Delete everything stored for a server. A part that failed is None (``secrets_removed``)
    or False (``signed_out``); ``oauth_revoked`` is only what the authorization server said."""
    import asyncio

    from agents.core.mcp import oauth_client
    from agents.core.mcp.catalog import delete_secrets

    out: dict = {}
    try:
        out["secrets_removed"] = await asyncio.to_thread(delete_secrets, name)
    except Exception:
        logger.warning("MCP server secrets could not be removed (type=store)")
        out["secrets_removed"] = None
    if oauth_client._SERVER_RE.match(name or ""):
        try:
            result = await oauth_client.sign_out(name, forget=True)
            out.update(signed_out=True, oauth_revoked=result.get("revoked"), oauth_held=result.get("held"))
        except Exception as exc:
            # FP: logs the exception type only, no token material.
            # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure
            logger.warning("MCP OAuth sign-out failed (type=%s)", type(exc).__name__)
            out.update(signed_out=False, oauth_revoked=getattr(exc, "revoked", None))
    return out


_ADMIN_ACTIONS = frozenset({"mcp.add", "mcp.edit", "mcp.probe", "mcp.remove", "mcp.revoke"})


def _audit(orch, action: str, why: str, metadata: dict) -> bool:
    audit = getattr(orch, "intent_log", None)
    if not callable(getattr(audit, "record", None)):
        return False
    try:
        audit.record(actor="owner", action=action, why=why, cause="mcp.admin" if action in _ADMIN_ACTIONS else "mcp.catalog", metadata=metadata)
        return True
    except Exception:
        logger.warning("MCP %s intent projection failed", action, exc_info=True)
        return False


def _estop_refusal():
    from agents.core import estop

    if estop.is_engaged():
        return JSONResponse({"error": "estop_engaged",
                             "message": "the emergency stop is engaged; nothing is installed or signed in"},
                            status_code=409)
    return None


class CatalogRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    #: A catalog entry's name (``linear``), or, with ``link_config``, the link's server name.
    name: str = Field(min_length=1, max_length=64)
    #: Install under another server name (a second account, a name already taken).
    server_name: Optional[str] = Field(default=None, max_length=64)
    #: A deep link's ``config=`` payload (base64 JSON; 32 KB cap): not from the catalog.
    link_config: Optional[str] = Field(default=None, max_length=32 * 1024)
    #: Non-secret inputs the manifest declares (a server URL to type): part of the plan.
    inputs: Optional[dict[str, str]] = None


class CatalogInstall(CatalogRequest):
    #: The digest of the plan the owner saw and confirmed (``preview``'s ``digest``).
    confirm: Optional[str] = Field(default=None, max_length=128)
    #: The secret values the plan names, typed for the check. Held in memory until the install
    #: stores them encrypted; never echoed, never in the config.
    secrets: Optional[dict[str, str]] = None
    #: What the check answered and what the owner chose from it (:class:`ReviewChoice`).
    review: Optional[str] = Field(default=None, max_length=64)
    listing: Optional[str] = Field(default=None, max_length=128)
    tools: Optional[list[str]] = Field(default=None, max_length=4096)
    trust: Optional[str] = Field(default=None, max_length=32)


def _catalog_error(exc) -> JSONResponse:
    status = {"not_in_catalog": 404, "not_installable": 409, "catalog_unavailable": 503,
              "link_too_large": 413}.get(exc.reason, 400)
    return JSONResponse({"error": exc.reason, "message": exc.message}, status_code=status)


def _resolve(body: CatalogRequest):
    from agents.core.mcp.catalog import resolve_plan

    if body.link_config is not None:
        return resolve_plan(link_name=body.name, link_config=body.link_config,
                            server_name=body.server_name, values=body.inputs)
    return resolve_plan(catalog_name=body.name, server_name=body.server_name, values=body.inputs)


@router.get("/api/admin/mcp/catalog", dependencies=[Depends(admin_guard)])
async def admin_mcp_catalog(q: str = ""):
    """H549 — the reviewed MCP servers Nerva can install (vendored Hermes manifests, each
    re-checked against MANIFEST.json), next to the owner's own servers."""
    import asyncio

    from agents.core.mcp.catalog import CatalogError, load_catalog, search

    try:
        commit, entries = await asyncio.to_thread(load_catalog)
    except CatalogError as exc:
        return _catalog_error(exc)
    orch = get_orch()
    servers = getattr(getattr(orch, "mcp", None), "servers", None) or {}
    installed_urls = {getattr(s, "url", None) for s in servers.values() if getattr(s, "url", None)}
    rows = []
    for entry in search(entries, q[:200]):
        row = entry.summary()
        row["installed"] = entry.name in servers or (entry.url is not None and entry.url in installed_urls)
        rows.append(row)
    counts: dict[str, int] = {}
    for entry in entries:
        counts[entry.status] = counts.get(entry.status, 0) + 1
    return nocache_json({"commit": commit, "entries": rows, "total": len(entries), "counts": counts,
                         "http_client_enabled": _http_client_enabled()})


def _http_client_enabled() -> bool:
    from agents.core.mcp.http_transport import http_client_enabled

    return http_client_enabled()


@router.post("/api/admin/mcp/catalog/preview", dependencies=_WRITE)
async def admin_mcp_catalog_preview(body: CatalogRequest):
    """H549 — exactly what an install would write and run, with its digest. Writes nothing.
    A deep link opens this (``/v2/console/mcp?install=<name>`` or ``?link=…&config=…``)."""
    import asyncio

    from agents.core.mcp.catalog import CatalogError

    try:
        plan, _entry = await asyncio.to_thread(_resolve, body)
    except CatalogError as exc:
        return _catalog_error(exc)
    orch = get_orch()
    servers = getattr(getattr(orch, "mcp", None), "servers", None) or {}
    plan_out = dict(plan)
    plan_out["name_taken"] = plan["name"] in servers
    plan_out["http_client_enabled"] = _http_client_enabled()
    return nocache_json({"ok": True, "plan": plan_out})


async def _confirmed_plan(body: CatalogInstall, orch):
    """``(plan, server, secret values, None)`` for a plan the owner confirmed by its digest, or
    ``(None, None, None, refusal)``. Nothing is stored or started."""
    import asyncio
    import hmac

    from agents.core.mcp.catalog import CatalogError, validate_inputs

    def no(content: dict, status: int):
        return None, None, None, JSONResponse(content, status_code=status)

    try:
        plan, entry = await asyncio.to_thread(_resolve, body)
    except CatalogError as exc:
        return None, None, None, _catalog_error(exc)
    if not body.confirm:
        return no({"error": "confirmation_required",
                   "message": "show the plan to the owner and send its digest as confirm", "plan": plan}, 428)
    if not hmac.compare_digest(str(body.confirm).encode(), plan["digest"].encode()):
        return no({"error": "plan_changed",
                   "message": "what would be installed differs from what was confirmed", "plan": plan}, 409)
    if plan["needs"]:
        return no({"error": "missing_input", "needs": plan["needs"]}, 400)
    refusal = (_estop_refusal() or _safe_mode_refusal() or _held_refusal(plan["name"])
               or await _managed_refusal())
    if refusal is not None:
        return None, None, None, refusal
    if plan["name"] in orch.mcp.servers:
        return no({"error": "name_taken",
                   "message": f"an MCP server named '{plan['name']}' exists; it is never "
                              "overwritten — choose another server_name"}, 409)
    from core.mcp.client import MCPServer

    origin = {"kind": plan["origin"], "catalog": plan["catalog_name"], "commit": plan["commit"],
              "manifest_sha256": plan["manifest_sha256"]}
    srv = MCPServer(
        name=plan["name"], transport=plan["transport"], command=plan["command"], url=plan["url"],
        env=plan["env"], trust=plan["trust"], sampling={"mode": "off"}, elicitation=False,
        auth=plan["auth"], secret_env=plan["secret_env"], secret_headers=plan["secret_headers"],
        oauth=plan["oauth"], origin=origin,
    )
    refused = srv.config_findings()
    if refused:
        # H555: the same validator as the add path, before the server is started.
        return no({"error": "config_refused", "findings": refused,
                   "message": "this server configuration matches a refused shape"}, 400)
    try:
        values = validate_inputs(entry, body.secrets)
    except CatalogError as exc:
        return None, None, None, _catalog_error(exc)
    return plan, srv, values, None


@router.post("/api/admin/mcp/catalog/reviews", dependencies=_WRITE)
async def admin_mcp_catalog_review(body: CatalogInstall, request: Request):
    """H549 — start a confirmed catalog entry (or link) to see its tools. Saves nothing.

    Refused unless ``confirm`` is the digest of the plan as it is now (428 with the plan when
    missing, 409 ``plan_changed`` when it differs), under the e-stop, in safe mode, for a name
    the load set holds, when the managed configuration pins ``mcp.servers``, and for a name
    already taken. The keys typed here are held in memory. Answers the review: the tools, what
    the scan found, and the ``listing`` to install with."""
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    plan, srv, values, refusal = await _confirmed_plan(body, orch)
    if refusal is not None:
        return refusal
    return await _begin_review(request, orch, srv, kind=plan["origin"], values=values, plan=plan,
                               suggest=_suggestion(plan["tools_allow"], plan["tools_deny"]))


@router.post("/api/admin/mcp/catalog/install", dependencies=_WRITE)
async def admin_mcp_catalog_install(body: CatalogInstall):
    """H549 — install a catalog entry (or a deep link's server) with the tools the owner chose.

    The confirmation is checked as at ``…/catalog/reviews``. ``review``, ``listing`` and ``tools``
    name what that check showed and what was chosen; without them nothing is installed (428):
    a server is never saved before its tools were seen."""
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    if body.review is None:
        _plan, _srv, _values, refusal = await _confirmed_plan(body, orch)
        return refusal or JSONResponse(
            {"error": "review_required",
             "message": "nothing was installed: check the server first (POST /api/admin/mcp/catalog/reviews) "
                        "and send its review, listing and the chosen tools"}, status_code=428)
    import hmac

    from agents.core.mcp.review import ReviewError, desk_for

    try:
        plan = desk_for(orch.mcp).get(body.review).plan
    except ReviewError as exc:
        return _review_error(exc)
    if plan is None or not hmac.compare_digest(str(body.confirm or "").encode(), plan["digest"].encode()):
        return JSONResponse({"error": "plan_changed",
                             "message": "this review is of another plan than the one confirmed"}, status_code=409)
    return await _install_review(orch, body.review, body)


# ── H548 / H549: a server is looked at before it is saved (``mcp/review.py``) ──

class ReviewChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    #: The ``listing`` of the review the owner saw: another list of tools is not installed.
    listing: Optional[str] = Field(default=None, max_length=128)
    #: The exact names chosen from it.
    tools: Optional[list[str]] = Field(default=None, max_length=4096)
    #: ``read-only`` or ``full``; left out: as it was checked.
    trust: Optional[str] = Field(default=None, max_length=32)


class ReviewProbe(BaseModel):
    model_config = ConfigDict(extra="forbid")
    trust: Optional[str] = Field(default=None, max_length=32)


def _review_error(exc) -> JSONResponse:
    return JSONResponse({"error": exc.reason, "message": exc.message, **exc.extra}, status_code=exc.status)


def _suggestion(allow, deny, base=None):
    """Which tools start ticked: those a manifest's (or the typed) filter names, else all."""
    from core.mcp.client import MCPServer

    probe = base or MCPServer(name="suggestion", tools_allow=allow, tools_deny=deny)
    return probe.tool_visible


def _shown_command(srv) -> str:
    from agents.core.security.log_redaction import scrub_credentials

    return scrub_credentials(str(getattr(srv, "command", None) or getattr(srv, "url", None) or ""))


@asynccontextmanager
async def _while_asked_for(request: Request, desk, review_id: str):
    """End the review when the page or terminal that asked for it goes away before the answer:
    the answer carries its id, so nobody could install or cancel it any more."""
    from agents.core.mcp.review import ReviewError

    gone = False

    async def watch() -> None:
        nonlocal gone
        while (await request.receive())["type"] != "http.disconnect":
            pass
        gone = True
        with suppress(ReviewError):
            await desk.cancel(review_id)

    watcher = asyncio.create_task(watch(), name="mcp-review-disconnect")
    try:
        yield
    finally:
        if not gone:                             # else the cancel is under way: let it finish
            watcher.cancel()
        await asyncio.gather(watcher, return_exceptions=True)


async def _begin_review(request: Request, orch, srv, *, kind: str, suggest, values=None, target=None, plan=None):
    from core.mcp.client import _saved_row

    from agents.core.mcp.review import ReviewError, desk_for

    desk = desk_for(orch.mcp)
    try:
        review = await desk.begin(_saved_row(srv), kind=kind, values=values, suggest=suggest,
                                  target=target, plan=plan)
        _audit(orch, "mcp.check", f"the owner started the MCP server {srv.name} to look at its tools",
               {"server": srv.name, "origin": kind, "transport": srv.transport, "runs": _shown_command(srv)})
        async with _while_asked_for(request, desk, review.id):
            await desk.probe(review.id)
    except ReviewError as exc:
        return _review_error(exc)
    return nocache_json({"ok": review.state == "ready", "review": review.payload()})


async def _review_refusal(name: str):
    return (_estop_refusal() or _safe_mode_refusal() or _held_refusal(name) or await _managed_refusal())


@router.post("/api/admin/mcp/reviews", dependencies=_WRITE)
async def admin_mcp_review_new(req: MCPServerConfig, request: Request):
    """H548 — start a typed definition to see its tools and what the scan found. Saves nothing.

    The definition passes the checks of ``POST /api/admin/mcp`` first. The answer's ``review``
    is installed with ``POST /api/admin/mcp/reviews/{id}/install``."""
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    refusal = await _review_refusal(req.name)
    if refusal is not None:
        return refusal
    if req.name in orch.mcp.servers:
        return JSONResponse({"error": "name_taken",
                             "message": f"an MCP server named '{req.name}' exists; it is never overwritten"},
                            status_code=409)
    try:
        srv, values, _dropped = _checked_server(req)
    except _ConfigRefused as exc:
        return exc.response
    return await _begin_review(request, orch, srv, kind="typed", suggest=_suggestion(req.tools_allow, req.tools_deny),
                               values=values)


@router.post("/api/admin/mcp/{name}/review", dependencies=_WRITE)
async def admin_mcp_review(name: str, request: Request):
    """H548 — list every tool an installed server offers now, chosen or not. The review's
    install saves another choice; cancelling it changes nothing."""
    orch, srv, refusal = _owned_server(name)
    refusal = refusal or await _review_refusal(name)
    if refusal is not None:
        return refusal
    return await _begin_review(request, orch, srv, kind="installed", target=srv, suggest=_suggestion(None, None, srv))


@router.post("/api/admin/mcp/reviews/{review_id}/probe", dependencies=_WRITE)
async def admin_mcp_review_probe(review_id: str, body: ReviewProbe):
    """H549 — look again: after a sign-in, a key was bound, or the server came up."""
    from core.mcp.client import normalize_trust

    from agents.core.mcp.review import ReviewError, desk_for

    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    refusal = _estop_refusal()
    if refusal is not None:
        return refusal
    if body.trust is not None and normalize_trust(body.trust) is None:
        return JSONResponse({"error": "invalid_trust"}, status_code=400)
    try:
        review = await desk_for(orch.mcp).probe(review_id, trust=normalize_trust(body.trust))
    except ReviewError as exc:
        return _review_error(exc)
    return nocache_json({"ok": review.state == "ready", "review": review.payload()})


@router.post("/api/admin/mcp/reviews/{review_id}/install", dependencies=_WRITE)
async def admin_mcp_review_install(review_id: str, body: ReviewChoice):
    """H549 — save the reviewed server with exactly the chosen tools, or save nothing."""
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    return await _install_review(orch, review_id, body)


async def _install_review(orch, review_id: str, choice) -> JSONResponse | dict:
    from core.mcp.client import normalize_trust

    from agents.core.mcp.review import ReviewError, desk_for

    desk = desk_for(orch.mcp)
    trust = normalize_trust(choice.trust)
    if choice.trust is not None and trust is None:
        return JSONResponse({"error": "invalid_trust"}, status_code=400)
    try:
        review = desk.get(review_id)
        refusal = await _review_refusal(review.server)
        if refusal is not None:
            return refusal
        if review.server in _CHANGING:
            return _busy(review.server)
        web = _web()
        held = getattr(web, "mcp_held_names", None)
        _CHANGING.add(review.server)
        try:
            done = await desk.install(review_id, listing=choice.listing, tools=choice.tools, trust=trust,
                                      save=lambda: web._save_mcp_config(),
                                      held=lambda name: held is not None and name in held())
        finally:
            _CHANGING.discard(review.server)
    except ReviewError as exc:
        if exc.reason in ("install_failed", "tools_changed", "tool_set_differs", "not_saved",
                          "secret_store_unavailable"):
            _audit(orch, "mcp.install_undone", f"the MCP server {review.server} was not installed: {exc.reason}",
                   {"server": review.server, "origin": review.kind, "reason": exc.extra.get("detail", exc.reason)})
        return _review_error(exc)
    name, plan, row = review.server, review.plan or {}, review.row
    again = review.kind == "installed"
    srv = orch.mcp.servers[name]
    where = {"catalog": f"from the Hermes catalog @{(plan.get('commit') or '')[:8]}",
             "link": "from a link (not in the reviewed catalog)"}.get(review.kind, "as typed")
    audited = _audit(
        orch, "mcp.configure" if again else "mcp.install",
        f"the owner chose the tools of the MCP server {name}" if again
        else f"the owner installed the MCP server {name} {where}",
        {"server": name, "origin": review.kind, "catalog": plan.get("catalog_name"),
         "commit": plan.get("commit"), "transport": srv.transport,
         "command": _shown_command(srv) if srv.command else None,
         "url": _shown_command(srv) if srv.url and not srv.command else None,
         "env_names": sorted(row.get("env") or {}), "secret_names": done["secrets_stored"],
         "digest": plan.get("digest"), "listing": review.listing, "tools": done["tools"],
         "trust": done["trust"]})
    count = f"{done['tools_count']} of {done['tools_offered']} tools"
    return {"ok": True, **done, "audited": audited, "next": "ready",
            "message": (f"'{name}' now offers {count}." if again
                        else f"'{name}' installed and connected with {count}.")}


# ── OAuth sign-in for a remote server (H550) and its callback relay (H692) ────

class OAuthStart(BaseModel):
    model_config = ConfigDict(extra="forbid")
    #: ``hub``: the browser returns to this hub's ``/api/oauth/mcp/callback``. ``loopback``:
    #: it returns to ``redirect_uri`` on the owner's own machine (a CLI listener, or a
    #: page whose address the owner pastes back), which relays code and state here.
    redirect: str = Field(default="hub", pattern=r"^(hub|loopback)$")
    redirect_uri: Optional[str] = Field(default=None, max_length=200)


class OAuthRelay(BaseModel):
    model_config = ConfigDict(extra="forbid")
    state: str = Field(min_length=8, max_length=200)
    binding: str = Field(min_length=8, max_length=200)
    code: Optional[str] = Field(default=None, max_length=4096)
    error: Optional[str] = Field(default=None, max_length=200)
    #: RFC 9207: the issuer the authorization response named, when it named one.
    iss: Optional[str] = Field(default=None, max_length=2048)


def _oauth_error(exc) -> JSONResponse:
    return JSONResponse({"error": exc.reason, "message": exc.message}, status_code=exc.status)


def _http_server(orch, name: str):
    from agents.core.mcp.review import staged_server

    srv = (getattr(getattr(orch, "mcp", None), "servers", None) or {}).get(name)
    if srv is None:
        srv = staged_server(getattr(orch, "mcp", None), name)     # H549: signed in to before it is installed
    if srv is None:
        return None, JSONResponse({"error": f"MCP server '{name}' not found"}, status_code=404)
    if getattr(srv, "transport", "") != "streamable-http":
        return None, JSONResponse({"error": "not_http_server",
                                   "message": "sign-in is for a server reached over HTTP"}, status_code=400)
    return srv, None


def _cookie_name(state: str) -> str:
    import hashlib

    from agents.core.mcp.oauth_client import COOKIE_PREFIX

    return COOKIE_PREFIX + hashlib.sha256(state.encode()).hexdigest()[:16]


@router.get("/api/admin/mcp/{name}/oauth", dependencies=[Depends(admin_guard)])
async def admin_mcp_oauth_status(name: str):
    """H550 — whether this server holds a token (never the token), until when, from whom."""
    from agents.core.mcp import oauth_client

    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    _srv, refusal = _http_server(orch, name)
    if refusal is not None:
        return refusal
    return nocache_json({"server": name, **oauth_client.status(name),
                         "redirect_pin": oauth_client.redirect_pin(getattr(_srv, "oauth", None))})


@router.post("/api/admin/mcp/{name}/oauth/start", dependencies=_WRITE)
async def admin_mcp_oauth_start(name: str, body: OAuthStart, request: Request):
    """H550 — begin the sign-in: discovery, client registration, PKCE. Answers the address
    to open in the browser and a ``binding`` only this caller holds (also set as an
    HttpOnly cookie on the hub's callback path). Refused under the e-stop."""
    from agents.core.mcp import oauth_client

    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    srv, refusal = _http_server(orch, name)
    if refusal is not None:
        return refusal
    hub_base = str(request.base_url).rstrip("/")
    redirect_uri = (hub_base + oauth_client.HUB_CALLBACK_PATH if body.redirect == "hub"
                    else (body.redirect_uri or ""))
    try:
        started = await oauth_client.start(name, srv.url, redirect_uri=redirect_uri, hub_base=hub_base,
                                           pins=getattr(srv, "oauth", None) or {})
    except oauth_client.OAuthError as exc:
        return _oauth_error(exc)
    response = nocache_json({"ok": True, "server": name, **started})
    response.set_cookie(_cookie_name(started["state"]), started["binding"], max_age=oauth_client.FLOW_TTL,
                        path=oauth_client.HUB_CALLBACK_PATH, httponly=True, samesite="lax",
                        secure=request.url.scheme == "https")
    return response


@router.post("/api/admin/mcp/{name}/oauth/callback", dependencies=_WRITE)
async def admin_mcp_oauth_relay(name: str, body: OAuthRelay, request: Request):
    """H692 — the relay: code and state captured on the owner's machine (a loopback listener,
    or the address the browser ended on) handed back with the start's ``binding``. Only the
    hub redeems; state and binding are checked in constant time, once."""
    from agents.core.mcp import oauth_client

    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    _srv, refusal = _http_server(orch, name)
    if refusal is not None:
        return refusal
    try:
        result = await oauth_client.complete(body.state, body.code or "", body.binding, server=name,
                                             error=body.error, iss=body.iss)
    except oauth_client.OAuthError as exc:
        audit_state_refusal(request, exc)
        return _oauth_error(exc)
    audited = signed_in(orch, result, via="relay")
    return nocache_json({"ok": True, **result, "audited": audited})


def audit_state_refusal(request: Request, exc) -> None:
    """H512: a sign-in return whose state or binding this hub never gave out, or gave to
    another browser. Other refusals (the owner said no, the server failed) are not a guess."""
    if exc.reason in {"unknown_state", "binding_mismatch"}:
        audit_door(request, "oauth", ok=False)


def signed_in(orch, result: dict, *, via: str) -> bool:
    """After a sign-in: what was allowed under the account before it ends, and one intent row
    is written (never the token). False when the row was not."""
    from agents.core.mcp.client import new_grant_id

    srv = (getattr(getattr(orch, "mcp", None), "servers", None) or {}).get(result.get("server"))
    if srv is not None:
        srv.revoke_consent()
        srv.grant_id = new_grant_id()
        srv.health.owner_acted()
        with suppress(Exception):
            _web()._save_mcp_config()
    return _audit(orch, "mcp.oauth.sign_in",
                  f"the owner signed in to the MCP server {result.get('server')} "
                  f"({result.get('issuer')}) via the {via} callback",
                  {"server": result.get("server"), "issuer": result.get("issuer"),
                   "scope": result.get("scope"), "expires_at": result.get("expires_at"),
                   "refreshable": result.get("refreshable"), "via": via})


@router.delete("/api/admin/mcp/{name}/oauth", dependencies=_WRITE)
async def admin_mcp_oauth_sign_out(name: str):
    """H550 — sign out: revoke the tokens at the server (best effort) and delete them, and
    drop a waiting sign-in."""
    from agents.core.mcp import oauth_client

    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    srv, refusal = _http_server(orch, name)
    if refusal is not None:
        return refusal
    failed = None
    try:
        result = await oauth_client.sign_out(name)
    except oauth_client.SignOutFailed as exc:
        # Still disconnected below: the owner asked for this account's use to end.
        failed, result = exc, {"revoked": exc.revoked}
    except oauth_client.OAuthError as exc:
        return _oauth_error(exc)
    with suppress(Exception):
        await srv.close()
    # A card approved under this account must not run under the next one that signs in.
    from agents.core.mcp.client import new_grant_id

    srv.grant_id = new_grant_id()
    saved = _save_config()                       # None: a managed list, where signing out is allowed too
    if callable(getattr(srv, "record_audit_event", None)):
        with suppress(Exception):
            srv.record_audit_event("oauth", "account_revoked", f"revoked={bool(result.get('revoked'))}")
    audited = _audit(orch, "mcp.oauth.sign_out", f"the owner signed out of the MCP server {name}",
                     {"server": name, "revoked": result.get("revoked"), "signed_out": failed is None})
    done = {"signed_out": failed is None, "oauth_revoked": result.get("revoked"), "oauth_held": result.get("held")}
    incomplete = [*_incomplete(done), *(["settings"] if saved is False else [])]
    reply = {"ok": not incomplete, "server": name, **result, "signed_out": failed is None,
             "incomplete": incomplete, "audited": audited}
    if failed is not None:
        return JSONResponse({**reply, "error": failed.reason, "message":
                             f"'{name}' disconnected, but {_left(done, ['signed_out'])}. Check that the hub can "
                             "write its data folder, then sign out again"}, status_code=503)
    said = f"'{name}' signed out" + (_vendor_note(done) or "; its tokens are deleted")
    # Only the new grant is lost: the sign-in is gone from the store whatever the list says.
    back = "after the next start of the hub, approval cards from before this can run again"
    if saved is False:
        said += (f". The change could not be saved: {back}. Check that the hub can write its data folder, "
                 "then sign out again")
    elif saved is None:
        said += f". The server list is managed on this hub, so {back}: deny those that still wait"
    return nocache_json({**reply, "message": said})




# ── MCP server mode (H10.5) + OAuth resource server (H16.1) ───────

@router.get("/api/mcp/server")
async def mcp_server_status():
    """Status + governed tool list for Jarvis's MCP server mode (H10.5)."""
    orch = get_orch()
    if not orch:
        return nocache_json({"error": "not initialized"}, status_code=503)
    enabled = bool(orch.get_setting("mcp.server_enabled", False))
    status = _web()._build_mcp_server().status()
    status["enabled"] = enabled
    return nocache_json(status)


@router.get("/.well-known/oauth-protected-resource")
async def mcp_protected_resource_metadata(request: Request):
    """RFC 9728 — lets MCP clients discover the authorization server(s)."""
    from agents.core.mcp.oauth import protected_resource_metadata
    orch = get_orch()
    resource = _mcp_resource(request)
    auth_servers = []
    if orch:
        configured = orch.get_setting("mcp.authorization_servers", None)
        if isinstance(configured, list):
            auth_servers = configured
    return nocache_json(protected_resource_metadata(resource, auth_servers or [resource],
                                                     list(token_scopes.SCOPES)))


def _stdio_bridge(hub: str) -> dict | None:
    """The command a client that only starts programs (Claude Desktop) runs to reach *hub*.
    None where there is no Python to run it with (the packaged app) or no bridge to run."""
    from agents.core.paths import app_root, is_frozen

    script = app_root() / "scripts" / "nerva_mcp_stdio.py"
    if is_frozen() or not script.is_file():
        return None
    python = Path(sys.executable)
    if python.stem.lower() == "pythonw":          # it has no standard streams to speak over
        python = python.with_name("python" + python.suffix)
    return {"command": str(python), "args": [str(script), "--hub-url", hub, "--client-token"],
            "token_env": CLIENT_TOKEN_ENV}


@router.get("/api/admin/mcp/inbound", dependencies=[Depends(admin_guard)])
async def admin_mcp_inbound(request: Request):
    """H651 — whether other programs may ask this hub over MCP, what they are offered, and
    what to type into one so that it connects."""
    orch = get_orch()
    if not orch:
        return nocache_json({"error": "not initialized"}, status_code=503)
    from agents.core.llm.hybrid_router import LOCAL_ONLY_AGENTS
    from agents.core.mcp.route_tools import route_tools_enabled

    server = _web()._build_mcp_server()
    offered = set(server._exposed())
    return nocache_json({
        "enabled": bool(orch.get_setting("mcp.server_enabled", False)),
        "token_required": bool(orch.get_setting("mcp.oauth_required", False)),
        "url": _mcp_resource(request) + "/rpc",
        "agents": [{"id": aid, "offered": aid in offered, "local_only": aid in LOCAL_ONLY_AGENTS}
                   for aid in server.agents],
        "chosen": orch.get_setting("mcp.exposed_agents", None) is not None,
        "tools": [tool["name"] for tool in server.list_tools(owner_tools=False)],
        # H558: without these a token for reading or for events opens nothing.
        "route_tools": route_tools_enabled(),
        "bridge": await asyncio.to_thread(_stdio_bridge, str(request.base_url).rstrip("/")),
    })


#: The scopes ``POST /api/mcp/token`` may mint (G10 review m1); what each opens is in ``scopes.py``.
MCP_TOKEN_SCOPES = token_scopes.SCOPES
#: Lifetime caps: a token that tells of the owner's approvals or conversations 30 days, any other 90 days.
#: ``DELETE /api/mcp/tokens/{token_id}`` takes one back sooner.
MCP_OWNER_TOKEN_MAX_TTL = 30 * 24 * 3600
MCP_TOKEN_MAX_TTL = 90 * 24 * 3600


@router.post("/api/mcp/token", dependencies=[Depends(admin_guard)])
async def mcp_issue_token(req: Request):
    """Issue a local LAN-only bearer token bound to this MCP resource (admin)."""
    orch = get_orch()
    if not orch:
        return nocache_json({"error": "not initialized"}, status_code=503)
    try:
        body = await req.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}
    resource = _mcp_resource(req)
    # G10 review m1: only the scopes the hub reads may be minted.
    scopes = body.get("scopes") or ["mcp"]
    if (not isinstance(scopes, list) or len(scopes) > len(MCP_TOKEN_SCOPES)
            or any(not isinstance(s, str) or s not in MCP_TOKEN_SCOPES for s in scopes)):
        return JSONResponse({"error": "scopes must be a list drawn from "
                                      + ", ".join(MCP_TOKEN_SCOPES)}, status_code=400)
    scopes = token_scopes.to_mint(scopes)
    owner_token = not {token_scopes.OWNER, token_scopes.EVENTS}.isdisjoint(scopes)
    subject = body.get("subject", "local-client")
    if not isinstance(subject, str) or not subject.strip() or len(subject) > 128:
        return JSONResponse({"error": "subject must be a non-empty string of at most 128 characters"},
                            status_code=400)
    # A typo'd ttl is a client error, not a server error. Bare int() on request
    # data raised ValueError/TypeError straight out of the handler as a 500.
    try:
        ttl = int(body.get("ttl", 3600))
    except (TypeError, ValueError):
        return JSONResponse({"error": "ttl must be an integer number of seconds"},
                            status_code=400)
    if ttl <= 0:
        return JSONResponse({"error": "ttl must be positive"}, status_code=400)
    cap = MCP_OWNER_TOKEN_MAX_TTL if owner_token else MCP_TOKEN_MAX_TTL
    if ttl > cap:
        return JSONResponse({"error": f"ttl must be at most {cap} seconds"
                                      + (" for an mcp:owner or mcp:events token" if owner_token else "")},
                            status_code=400)
    from agents.core.mcp.token_registry import TokenRecordError

    rs = _web()._get_mcp_rs()
    try:
        token = rs.issue_token(subject=subject, resource=resource, scopes=scopes, ttl=ttl)
    except TokenRecordError as exc:
        return _token_record_refusal(exc)
    # Signing succeeded; audit delivery is best-effort and cannot hold the token. A token that
    # tells of the owner's approvals and conversations is recorded at the admin tier.
    with suppress(Exception):
        submit_auth_event(
            "token_issued", tier="admin" if owner_token else "user", reason="issue", count=1,
            revoke_env=False, surface="mcp",
        )
    return nocache_json({"ok": True, "token": token, "token_id": rs.token_id(token),
                         "resource": resource, "scopes": scopes, "expires_in": ttl})


def _token_record_refusal(exc) -> JSONResponse:
    return nocache_json({"error": exc.reason},
                        status_code=409 if exc.reason == "too_many_tokens" else 503)


def _audit_token_revocation(count: int) -> None:
    with suppress(Exception):
        submit_auth_event("token_revoked", tier="user", reason="revoke", count=count,
                          revoke_env=False, surface="mcp")


@router.get("/api/mcp/tokens", dependencies=[Depends(admin_guard)])
async def mcp_list_tokens():
    """H618 — the live tokens this hub issued to MCP clients: id, client, scopes and times,
    never the token."""
    from agents.core.mcp.token_registry import TokenRecordError

    if not get_orch():
        return nocache_json({"error": "not initialized"}, status_code=503)
    rs = _web()._get_mcp_rs()
    try:
        rows = rs.record.rows(key=rs.key_id) if rs.record is not None else []
    except TokenRecordError as exc:
        return _token_record_refusal(exc)
    return nocache_json({"tokens": rows})


@router.delete("/api/mcp/tokens", dependencies=_WRITE)
async def mcp_revoke_all_tokens():
    """H618 — refuse every token issued so far, from the next request on."""
    from agents.core.mcp.token_registry import TokenRecordError

    if not get_orch():
        return nocache_json({"error": "not initialized"}, status_code=503)
    rs = _web()._get_mcp_rs()
    try:
        count = rs.record.revoke_all(key=rs.key_id) if rs.record is not None else 0
    except TokenRecordError as exc:
        return _token_record_refusal(exc)
    _audit_token_revocation(count)
    return nocache_json({"ok": True, "revoked": count})


@router.delete("/api/mcp/tokens/{token_id}", dependencies=_WRITE)
async def mcp_revoke_token(token_id: str):
    """H618 — refuse one issued token, from its next request on."""
    from agents.core.mcp.token_registry import TokenRecordError

    if not get_orch():
        return nocache_json({"error": "not initialized"}, status_code=503)
    record = _web()._get_mcp_rs().record
    try:
        known = record is not None and record.revoke(token_id)
    except TokenRecordError as exc:
        return _token_record_refusal(exc)
    if not known:
        return nocache_json({"error": "unknown_token"}, status_code=404)
    _audit_token_revocation(1)
    return nocache_json({"ok": True, "revoked": 1})


@asynccontextmanager
async def _hang_up_ends_it(request: Request):
    """A call that waits is given up when its client goes away. Only those: an answer to an
    approval card that is under way finishes whether or not anybody still listens."""
    from agents.core.mcp.event_waits import CLIENT_GONE

    gone = False

    async def watch() -> None:
        nonlocal gone
        while (await request.receive())["type"] != "http.disconnect":
            pass
        gone = True

    before = CLIENT_GONE.set(lambda: gone)
    watcher = asyncio.create_task(watch(), name="mcp-wait-disconnect")
    try:
        yield
    finally:
        CLIENT_GONE.reset(before)
        watcher.cancel()
        await asyncio.gather(watcher, return_exceptions=True)


@router.post("/api/mcp/server/rpc")
async def mcp_server_rpc(message: dict, request: Request):
    """JSON-RPC 2.0 entry point (HTTP transport). Disabled by default; LAN-only."""
    orch = get_orch()
    if not orch:
        return nocache_json({"error": "not initialized"}, status_code=503)
    request.scope[AUDIT_SURFACE_KEY] = "mcp"   # the door of any row written about this request
    caller = _mcp_caller(request, orch)
    if isinstance(caller, Response):
        return caller
    _audit_mcp_auth(request, success=True, reason=caller.reason)
    from agents.core.mcp.protocol import HANDSHAKE_VERSIONS, UNSUPPORTED_PROTOCOL_VERSION
    version = request.headers.get("mcp-protocol-version")
    if version is not None and version not in HANDSHAKE_VERSIONS:
        # H618: said as the spec says it, so a newer client can choose a version of these.
        return nocache_json({"jsonrpc": "2.0", "id": message.get("id"), "error": {
            "code": UNSUPPORTED_PROTOCOL_VERSION, "message": "Unsupported protocol version",
            "data": {"supported": list(HANDSHAKE_VERSIONS), "requested": version[:64]}}}, status_code=400)
    from agents.core.kernel.unattended import through_door
    from agents.core.mcp.inbox_tools import transport_owner
    from agents.core.mcp.server import is_wait
    # H676: a program is on the line, not a person who could answer an approval card.
    waits = is_wait(message)
    with transport_owner(caller.owner), through_door("mcp-owner" if caller.owner else "mcp-guest"):
        async with _hang_up_ends_it(request) if waits else nullcontext():
            response = await _web()._build_mcp_server().handle(message, identity=caller.identity)
    if waits:
        # H559: minutes may have passed. Whoever was shut out meanwhile is told nothing more.
        now = _mcp_caller(request, orch)
        if isinstance(now, Response):
            return now
        if (now.identity, now.owner) != (caller.identity, caller.owner):
            return JSONResponse({"error": "unauthorized: this credential changed while the call waited"},
                                status_code=401)
    # JSON-RPC notifications produce no response body.
    return nocache_json(response) if response is not None else Response(status_code=202)


@dataclass(frozen=True)
class _MCPCaller:
    """Who the transport let in: what mutating tools check, and whether it is the owner."""

    identity: object | None
    owner: bool
    reason: str


def _mcp_caller(request: Request, orch) -> _MCPCaller | Response:
    """Who sends this request, or the answer that turns it away.

    When ``mcp.oauth_required`` is set, requires an OAuth 2.1 bearer token bound to
    this resource (RFC 8707) with a scope this hub knows (``agents/core/mcp/scopes.py``).
    """
    if not bool(orch.get_setting("mcp.server_enabled", False)):
        return nocache_json(
            {"error": "MCP server mode disabled (set mcp.server_enabled)",
             "message": "Nerva does not answer other programs. Its owner can turn that on under "
                        "MCP servers, or with `nerva mcp inbound on`."},
            status_code=403,
        )
    w = _web()
    verified_identity = None
    owner = False
    success_reason = "credential"
    if bool(orch.get_setting("mcp.oauth_required", False)):
        from agents.core.mcp.oauth import MCPResourceServer
        from agents.core.mcp.server import VerifiedMCPIdentity
        resource = _mcp_resource(request)
        result = w._get_mcp_rs().validate(request.headers.get("authorization", ""), resource)
        granted = token_scopes.of_token(result.get("claims"))
        if result["ok"] and not granted:
            result = {"ok": False, "error": "missing required scope 'mcp'"}
        if not result["ok"]:
            _audit_mcp_auth(
                request, success=False,
                reason="invalid" if request.headers.get("authorization") else "missing",
            )
            return JSONResponse(
                {"error": f"unauthorized: {result['error']}"}, status_code=401,
                headers={"WWW-Authenticate": MCPResourceServer.challenge(resource)})
        verified_identity = VerifiedMCPIdentity(
            subject=str((result.get("claims") or {}).get("sub") or "").strip(), scopes=granted)
        # G10: an OAuth token is the owner's only when the owner minted it with the
        # ``mcp:owner`` scope (``POST /api/mcp/token`` is itself admin-guarded).
        owner = token_scopes.OWNER in granted
        if not verified_identity.subject:
            _audit_mcp_auth(request, success=False, reason="invalid")
            return JSONResponse(
                {"error": "unauthorized: OAuth subject required"}, status_code=401,
                headers={"WWW-Authenticate": MCPResourceServer.challenge(resource)})
    else:
        # SEC (review F1/F2, #294): with OAuth off, the MCP transport must enforce the
        # SAME posture as every other user route (HF-1) — a matching user/admin token if
        # JARVIS_USER_TOKEN is set, else localhost-only (fail closed behind an untrusted
        # proxy, HF-7). Without this gate a REMOTE caller could reach the read tools
        # (dashboard/memory) over the MCP transport even though the HTTP routes are guarded.
        # The credential is required exactly when the guard requires it (H273, review-H273e
        # M1): one predicate, so a lapsed or revoked credential locks MCP as it locks HTTP.
        credential_required = w._user_credential_required()
        if credential_required:
            header = request.headers.get("x-user-token") or request.headers.get("x-admin-token")
            if not w._request_is_authed(request):
                reason = "invalid"
                if not header:   # an owner session cookie that did not count says why
                    look = getattr(w, "_owner_session", None)
                    reason = AUDIT_REASONS.get(look(request) if callable(look) else "", "missing")
                _audit_mcp_auth(request, success=False, reason=reason)
                return JSONResponse(
                    {"error": "unauthorized: user token required"}, status_code=401)
            if not header:
                success_reason = "session"
        elif w._real_client_host(request) not in w._LOCALHOSTS:
            _audit_mcp_auth(request, success=False, reason="network_disabled")
            return JSONResponse(
                {"error": "MCP server disabled from network — set JARVIS_USER_TOKEN to enable remote access"},
                status_code=403,
            )
        else:
            success_reason = "local_bypass"
        # G10: without OAuth the owner is decided exactly as ``admin_guard`` (and the
        # HUD's principal) decides it — an admin credential in X-Admin-Token, or the
        # fresh-box direct-localhost posture while no admin credential exists. Asked of an
        # admitted request only: it records a wrong owner secret beside a right guest one.
        principal = getattr(w, "_web_principal", None)
        owner = bool(principal(request).admin) if callable(principal) else False
        if request.headers.get("x-user-token") and request.headers.get("x-admin-token"):
            note = getattr(w, "_note_wrong_header", None)
            if callable(note):
                note(request)
    # Thread the caller's user identity (same header user_guard reads) into the server
    # so MUTATING route tools can enforce the per-identity gate. An admin token also
    # satisfies the user gate (admin ⊇ user).
    identity = verified_identity or (
        request.headers.get("x-user-token") or request.headers.get("x-admin-token")
    )
    return _MCPCaller(identity, owner, success_reason)


# After ``DELETE …/{name}/oauth``: that one is answered first for a server named "reviews".
@router.delete("/api/admin/mcp/reviews/{review_id}", dependencies=_WRITE)
async def admin_mcp_review_cancel(review_id: str):
    """H549 — drop a review: what the hub is asking the server for it is given up, the typed keys
    go, and a sign-in made for it is revoked."""
    from agents.core.mcp.review import ReviewError, desk_for

    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    try:
        await desk_for(orch.mcp).cancel(review_id)
    except ReviewError as exc:
        return _review_error(exc)
    return {"ok": True}
