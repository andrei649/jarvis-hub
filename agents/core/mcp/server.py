"""
server.py — H10.5 MCP Server Mode.

Exposes Jarvis agents as **governed** Model Context Protocol tools so any MCP
client (Claude Desktop, Cursor, another Jarvis) can call a Jarvis agent as a
tool. This is the inverse of ``client.py`` (which consumes external MCP tools).

Design goals:
  * **Transport-agnostic core** — ``handle()`` dispatches a JSON-RPC 2.0 message
    (initialize / tools/list / tools/call). The HTTP route in ``routers/mcp.py``
    and the stdio loop below (``serve_stdio`` / ``run_stdio_loop``) just feed
    messages in and write results out. ``scripts/nerva_mcp_stdio.py`` is the
    stdio bridge a desktop MCP client launches to reach a running hub.
  * **Governed** — only allow-listed agents are exposed; calls route through the
    orchestrator (so guardrails + permission gate still apply). LAN-only by
    default (a deployment/bind concern surfaced in ``status()``).
  * **Offline-testable** — the runner is injected, so tests need no orchestrator.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING, Awaitable, Callable, Optional

from agents.core.mcp import scopes as token_scopes
from agents.core.mcp.protocol import HANDSHAKE_VERSIONS
from agents.core.mcp.route_tools import (
    ROUTE_TOOL_PREFIX,
    MutatingIdentityError,
    MutatingRouteTool,
    RouteTool,
    normalize_result,
)

if TYPE_CHECKING:
    from agents.core.mcp.inbox_tools import InboxTools, RefusalLog

PROTOCOL_VERSION = HANDSHAKE_VERSIONS[-1]
SERVER_NAME = "jarvis-hub"
SERVER_VERSION = "1.0"

# JSON-RPC error codes
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603

#: One newline-delimited JSON-RPC frame may not exceed this (stdio transport).
MAX_STDIO_LINE_BYTES = 4 * 1024 * 1024

logger = logging.getLogger("jarvis.mcp.server")

# Agent runner: ``async (agent_id, text) -> str``
AgentRunner = Callable[[str, str], Awaitable[str]]
AgentRequestGuard = Callable[[str, str, object | None], Optional[str]]


@dataclass(frozen=True)
class VerifiedMCPIdentity:
    """Transport-verified MCP identity, constructed only after OAuth validation.

    A distinct type avoids treating an attacker-controlled header string such as
    ``"oauth:anyone"`` as proof that the resource-server signature, audience and
    scope checks succeeded.
    """

    subject: str
    mechanism: str = "oauth2.1"
    #: What the token may do (``scopes.py``): from its signed claims, never from a header.
    scopes: tuple[str, ...] = (token_scopes.MCP,)


_agent_request_authorized: ContextVar[bool] = ContextVar(
    "jarvis_mcp_agent_request_authorized", default=False
)


def current_mcp_agent_request_authorized() -> bool:
    """Whether the current MCP ``ask_*`` call passed its production guard."""

    return bool(_agent_request_authorized.get())


def _caller_key(identity: object | None) -> str:
    """An opaque grouping key for the presented credential (refusal audit coalescing).
    A token is hashed, never kept; an OAuth identity keys on its subject."""
    import hashlib

    if isinstance(identity, VerifiedMCPIdentity):
        raw = "oauth:" + identity.subject
    elif isinstance(identity, str) and identity:
        raw = "token:" + identity
    else:
        return "anonymous"
    return hashlib.sha256(raw.encode("utf-8", "replace")).hexdigest()[:16]


def _rate_limited(wait: float, what: str = "writes", done: str = "nothing was written") -> str:
    import math

    return (f"rate limited: too many MCP {what} from this client; {done}. "
            f"Retry in {max(1, math.ceil(wait))} s")


def _tool_name(agent_id: str) -> str:
    return f"ask_{agent_id}"


class JarvisMCPServer:
    def __init__(
        self,
        runner: AgentRunner,
        agents: dict[str, str],
        allowed_agents: Optional[list[str]] = None,
        lan_only: bool = True,
        route_tools: Optional[list[RouteTool]] = None,
        mutating_route_tools: Optional[list[MutatingRouteTool]] = None,
        agent_request_guard: Optional[AgentRequestGuard] = None,
        inbox_tools: Optional[InboxTools] = None,
        write_quota: object | None = None,
        ask_quota: object | None = None,
        refusals: RefusalLog | None = None,
    ) -> None:
        """
        Parameters
        ----------
        runner: ``async (agent_id, text) -> str`` — routes through the orchestrator.
        agents: ``{agent_id: human-description}`` of all known agents.
        allowed_agents: subset exposed as tools (None → all).
        lan_only: advisory flag surfaced in status (binding is enforced elsewhere).
        route_tools: H22.9 — allow-listed READ-ONLY route tools (``route_<name>``)
            exposed alongside the agent tools. ``None``/empty → today's behaviour
            (agent tools only). The caller gates this on the
            ``JARVIS_MCP_ROUTE_TOOLS`` kill-switch.
        mutating_route_tools: H22.9 (mutating scope) — allow-listed MUTATING
            (write) route tools (``route_<name>``, marked ``"mutating": True``).
            ``None``/empty → no write tools. The caller gates these on BOTH the
            ``JARVIS_MCP_ROUTE_TOOLS`` AND ``JARVIS_MCP_MUTATING_TOOLS`` switches
            (see ``build_mutating_route_tools``). Every adapter invocation requires
            a successful durable audit authorization row first.
        inbox_tools: G10 / H559 — the owner's conversations and approval cards
            (``agents/core/mcp/inbox_tools.py``). Every one of them needs the
            transport's owner verdict; ``None`` → not offered.
        refusals: where a call outside a token's scopes is written down (H558).
        """
        self.refusals = refusals
        self.runner = runner
        self.agents = agents
        self.allowed = set(allowed_agents if allowed_agents is not None else agents.keys())
        self.lan_only = lan_only
        self.agent_request_guard = agent_request_guard
        # Map ``route_<name>`` → RouteTool. Only allow-listed, read-only routes
        # ever land here (the allow-list IS the gate — see route_tools.py).
        self.route_tools: dict[str, RouteTool] = {
            rt.tool_name: rt for rt in (route_tools or [])
        }
        # Map ``route_<name>`` → MutatingRouteTool. Only allow-listed WRITE routes,
        # and only when BOTH kill-switches were on at build time (the caller
        # enforces that via build_mutating_route_tools). Disjoint from read tools.
        self.mutating_route_tools: dict[str, MutatingRouteTool] = {
            rt.tool_name: rt for rt in (mutating_route_tools or [])
        }
        # SEC (review F4): a name in BOTH sets would let the read path (no identity,
        # no audit) shadow the mutating path in call_tool — refuse to build rather
        # than silently bypass the write gate.
        _collision = set(self.route_tools) & set(self.mutating_route_tools)
        if _collision:
            raise ValueError(
                f"route tool name(s) in both read-only and mutating sets: {sorted(_collision)}")
        self.inbox_tools = inbox_tools
        #: H558 — per-client rate limits on every write this server exposes.
        from agents.core.mcp.write_quota import WriteQuota

        # The hub passes the process-wide quotas (write_quota.shared_quota): this server is
        # rebuilt per HTTP request, so an instance-owned quota would never accumulate.
        self.write_quota = write_quota if write_quota is not None else WriteQuota()
        self.ask_quota = ask_quota if ask_quota is not None else WriteQuota(
            per_minute=20, per_hour=200, global_per_minute=60)
        if inbox_tools is not None:
            from agents.core.mcp.inbox_tools import INBOX_TOOL_NAMES

            clash = [n for n in INBOX_TOOL_NAMES
                     if n.startswith((ROUTE_TOOL_PREFIX, "ask_"))]
            if clash:  # a name the agent or route dispatch would claim first
                raise ValueError(f"inbox tool name(s) shadowed: {clash}")

    # ── tools ────────────────────────────────────────────────────────────────

    def _exposed(self) -> list[str]:
        return [a for a in self.agents if a in self.allowed]

    def _kind(self, name: str) -> str | None:
        """The row of ``scopes.OPENS`` a tool belongs to; None for a name this server has not."""
        from agents.core.mcp.inbox_tools import EVENT_TOOL_NAMES

        if self.inbox_tools is not None and self.inbox_tools.handles(name):
            return "event" if name in EVENT_TOOL_NAMES else "owner"
        if name.startswith(ROUTE_TOOL_PREFIX):
            return ("read_route" if name in self.route_tools
                    else "write_route" if name in self.mutating_route_tools else None)
        return "agent" if name.startswith("ask_") and name[len("ask_"):] in self.agents else None

    def _opens(self, name: str, identity: object | None, owner: bool) -> bool:
        """Whether this caller may use the tool. ``tools/list`` and ``tools/call`` both ask here."""
        kind = self._kind(name)
        if kind in ("owner", "event") and owner:
            return True
        if isinstance(identity, VerifiedMCPIdentity):
            return kind is not None and token_scopes.opens(kind, identity.scopes)
        return kind in ("agent", "read_route", "write_route")     # no token of its own: no scopes

    def list_tools(self, *, owner_tools: bool = True, identity: object | None = None) -> list[dict]:
        """MCP tool descriptors: one per exposed agent, plus allow-listed routes, as far as
        the caller may use them (:meth:`_opens`).

        Route tools are appended only when this server was built with them (the
        ``JARVIS_MCP_ROUTE_TOOLS`` kill-switch is owned by the caller). With the
        switch off, ``self.route_tools`` is empty and the output is unchanged.
        """
        tools = []
        for agent_id in self._exposed():
            tools.append({
                "name": _tool_name(agent_id),
                "description": self.agents.get(agent_id) or f"Ask the {agent_id} agent.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "text": {"type": "string", "description": "The request for the agent."}
                    },
                    "required": ["text"],
                },
            })
        for rt in self.route_tools.values():
            tools.append(rt.descriptor())
        # Mutating (write) tools — present only when BOTH kill-switches were on
        # at build time; each descriptor is marked ``"mutating": True``.
        for mt in self.mutating_route_tools.values():
            tools.append(mt.descriptor())
        if self.inbox_tools is not None:
            tools.extend(self.inbox_tools.descriptors())
        # G10 review nit: a caller who is not the owner is not shown the owner tools.
        return [tool for tool in tools if self._opens(tool["name"], identity, owner_tools)]

    async def call_tool(
        self,
        name: str,
        arguments: Optional[dict] = None,
        identity: object | None = None,
        *,
        owner: bool = False,
    ) -> dict:
        """Run a tool; return an MCP tool-result ({content, isError}).

        ``identity`` is the caller's presented credential (e.g. ``JARVIS_USER_TOKEN``)
        or a :class:`VerifiedMCPIdentity` produced by the OAuth transport. It is
        threaded into mutating route gates and the agent-request guard. Agent
        conversation remains identity-optional, but any lifecycle mutation
        hidden in an ``ask_*`` request can therefore require verified authority.

        ``owner`` (or the transport's ``inbox_tools.transport_owner`` scope, which
        ``routers/mcp.py`` sets) says the caller proved it is the owner; the
        inbox/approval tools refuse every other caller.
        """
        arguments = arguments or {}
        if (isinstance(identity, VerifiedMCPIdentity) and self._kind(name) in ("agent", "read_route", "write_route")
                and not self._opens(name, identity, False)):
            if self.refusals is not None:
                self.refusals.refused(_caller_key(identity), name, "refused-scope")
            return self._tool_error(f"{name} is outside what this token was made for "
                                    f"({', '.join(identity.scopes) or 'nothing'}); nothing was run")
        if self.inbox_tools is not None and self.inbox_tools.handles(name):
            from agents.core.mcp.inbox_tools import APPROVAL_RESPOND, current_transport_owner

            is_owner = owner is True or current_transport_owner()
            if name == APPROVAL_RESPOND and is_owner:
                # Charged only once the transport vouched for the owner: one principal,
                # one bucket. A non-owner is refused by the tool without spending anything.
                wait = self.write_quota.admit("owner")
                if wait is not None:
                    self.inbox_tools._refused(_caller_key(identity), name, "refused-rate")
                    return self._tool_error(_rate_limited(wait))
            return await self._call_inbox_tool(
                name, arguments, owner=self._opens(name, identity, is_owner),
                caller=_caller_key(identity))
        if name.startswith(ROUTE_TOOL_PREFIX):
            return await self._call_route_tool(name, arguments, identity)
        agent_id = name[len("ask_"):] if name.startswith("ask_") else ""
        if not agent_id or agent_id not in self.agents:
            return self._tool_error(f"unknown tool: {name}")
        if agent_id not in self.allowed:
            return self._tool_error(f"agent '{agent_id}' is not exposed over MCP")
        text = arguments.get("text")
        if not isinstance(text, str) or not text.strip():
            return self._tool_error("missing required string argument: text")
        if self.agent_request_guard is not None:
            try:
                refusal = self.agent_request_guard(agent_id, text, identity)
            except Exception:
                return self._tool_error("agent request guard unavailable")
            if refusal:
                return self._tool_error(str(refusal))
        # H558 (review m4): an ask_* call runs a whole orchestrator turn, so it is limited
        # too, on its own quota. Keyed on a verified OAuth subject only: a bare header is
        # not verified on this path, so every other caller shares one bucket.
        ask_key = (_caller_key(identity) if isinstance(identity, VerifiedMCPIdentity)
                   else "anonymous")
        wait = self.ask_quota.admit(ask_key)
        if wait is not None:
            return self._tool_error(_rate_limited(wait, "agent requests", "nothing was run"))
        # The marker is scoped to this awaited runner call and cannot be forged by
        # calling Orchestrator.handle_input(channel="mcp") directly. Lifecycle
        # control checks it again immediately before kernel authorization.
        authority_token = _agent_request_authorized.set(
            self.agent_request_guard is not None
        )
        try:
            reply = await self.runner(agent_id, text)
        except Exception as exc:  # never leak a stack trace to an external client
            return self._tool_error(f"agent error: {exc}")
        finally:
            _agent_request_authorized.reset(authority_token)
        return {"content": [{"type": "text", "text": str(reply)}], "isError": False}

    async def _call_route_tool(
        self, name: str, arguments: dict, identity: object | None = None
    ) -> dict:
        """Dispatch an allow-listed route tool IN-PROCESS (read or write).

        The allow-list is the gate: a ``route_<name>`` that is not in
        ``self.route_tools`` (read) or ``self.mutating_route_tools`` (write) is
        refused, so a non-allow-listed route name can never reach a handler. The
        handler is called directly (no loopback HTTP), and its JSON payload is
        returned as text content.

        Read-only tools need no identity. Mutating tools enforce ``identity``
        with the same rule as the HTTP ``user_guard`` (and audit every call,
        including a refusal); an invalid identity is refused without writing.
        """
        rt = self.route_tools.get(name)
        if rt is not None:
            kwargs = rt.filtered_kwargs(arguments)
            try:
                raw = await rt.handler(**kwargs)
                payload = normalize_result(raw)
            except Exception as exc:  # never leak a stack trace to an external client
                return self._tool_error(f"route error: {exc}")
            return {
                "content": [{"type": "text", "text": json.dumps(payload, default=str)}],
                "isError": False,
            }

        mt = self.mutating_route_tools.get(name)
        if mt is not None:
            # H558: charged only after the identity gate accepts the caller (a refused
            # identity is refused inside call() and spends nothing). When the gate needs
            # no credential, every caller is one principal: one bucket, so rotating a
            # header cannot mint budgets.
            if mt._identity_ok(identity):
                key = "anonymous" if mt._identity_ok(None) else _caller_key(identity)
                wait = self.write_quota.admit(key)
                if wait is not None:
                    # Nothing is written; the refusal is audited like the others.
                    mt._audit(arguments, outcome="refused-rate")
                    return self._tool_error(_rate_limited(wait))
            try:
                # Per-identity gate runs inside call(); audits the refusal too.
                raw = await mt.call(arguments, token=identity)
                payload = normalize_result(raw)
            except MutatingIdentityError as exc:
                # A write refused for want of a valid identity — clear error,
                # no stack trace, no write performed (audited as refused).
                return self._tool_error(f"identity required: {exc}")
            except Exception as exc:  # never leak a stack trace to an external client
                return self._tool_error(f"route error: {exc}")
            return {
                "content": [{"type": "text", "text": json.dumps(payload, default=str)}],
                "isError": False,
            }

        return self._tool_error(f"route '{name}' is not exposed over MCP")

    async def _call_inbox_tool(self, name: str, arguments: dict, *, owner: bool,
                               caller: str = "unknown") -> dict:
        from agents.core.mcp.inbox_tools import InboxRefusal

        try:
            payload = await self.inbox_tools.call(name, arguments, owner=owner is True,
                                                  caller=caller)
        except InboxRefusal as exc:
            return self._tool_error(str(exc))
        except Exception as exc:  # never leak a stack trace to an external client
            logger.warning("MCP owner tool %s failed (type=%s)", name, type(exc).__name__)
            return self._tool_error(f"{name} failed")
        return {
            "content": [{"type": "text", "text": json.dumps(payload, default=str)}],
            "isError": False,
        }

    @staticmethod
    def _tool_error(message: str) -> dict:
        return {"content": [{"type": "text", "text": message}], "isError": True}

    # ── JSON-RPC dispatch ────────────────────────────────────────────────────

    async def handle(
        self, message: dict, identity: object | None = None, *, owner: bool = False,
    ) -> Optional[dict]:
        """Dispatch one JSON-RPC 2.0 message; return the response (or None for a notification).

        ``identity`` is the caller's credential, supplied by the transport (the
        HTTP/SSE route in web.py reads the ``X-User-Token``/``X-Admin-Token``
        header; a stdio loop may pass it explicitly). It is forwarded to
        ``call_tool`` and enforced by mutating route tools and any hidden
        lifecycle intent inside an agent request. ``owner`` is the transport's
        verdict that the caller is the owner (G10 inbox/approval tools).

        H435: the caller is bound around all of it, so whatever a tool reaches (an agent's
        turn, a route's handler) is asked for by the same person.
        """
        from agents.core.mcp.inbox_tools import MCP_CALLER

        caller = MCP_CALLER.set(_caller_key(identity))
        try:
            return await self._dispatch(message, identity, owner)
        finally:
            MCP_CALLER.reset(caller)

    async def _dispatch(self, message: dict, identity: object | None, owner: bool) -> Optional[dict]:
        msg_id = message.get("id")
        method = message.get("method", "")
        params = message.get("params") or {}

        if method == "initialize":
            return self._ok(msg_id, {
                # H618: the revision the client asked for when this server speaks it.
                "protocolVersion": asked if (asked := params.get("protocolVersion")) in HANDSHAKE_VERSIONS
                else PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            })
        if method in ("notifications/initialized", "initialized"):
            return None  # notification — no response
        if method == "tools/list":
            from agents.core.mcp.inbox_tools import current_transport_owner

            return self._ok(msg_id, {"tools": self.list_tools(
                owner_tools=owner is True or current_transport_owner(), identity=identity)})
        if method == "tools/call":
            name = params.get("name", "")
            result = await self.call_tool(name, params.get("arguments"), identity=identity,
                                          owner=owner)
            return self._ok(msg_id, result)
        if method == "ping":
            return self._ok(msg_id, {})
        if "id" not in message and str(method).startswith("notifications/"):
            return None                     # one this server has no use for is still no question
        return self._err(msg_id, METHOD_NOT_FOUND, f"method not found: {method}")

    @staticmethod
    def _ok(msg_id, result: dict) -> dict:
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    @staticmethod
    def _err(msg_id, code: int, message: str) -> dict:
        return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}

    # ── stdio transport (H10.5) ──────────────────────────────────────────────

    async def serve_stdio(
        self,
        reader: object | None = None,
        writer: object | None = None,
        *,
        identity: object | None = None,
        max_line_bytes: int = MAX_STDIO_LINE_BYTES,
    ) -> int:
        """Serve newline-delimited JSON-RPC over stdio until EOF; return frames handled.

        ``reader``/``writer`` default to this process's stdin/stdout (see
        ``open_stdio_streams``); tests pass an ``asyncio.StreamReader`` and any
        object with ``write(bytes)`` + ``async drain()``. ``identity`` is the
        transport-level credential handed to every ``tools/call`` — a stdio peer
        is the local user who launched the process, so the caller decides what,
        if anything, that is worth (``None`` = no verified identity: mutating
        route tools refuse, agent lifecycle control refuses).
        """
        if reader is None or writer is None:
            reader, writer = await open_stdio_streams(max_line_bytes=max_line_bytes)

        async def _handle(message: dict) -> Optional[dict]:
            return await self.handle(message, identity=identity)

        return await run_stdio_loop(_handle, reader, writer, max_line_bytes=max_line_bytes)

    # ── introspection ────────────────────────────────────────────────────────

    def status(self) -> dict:
        return {
            "server": SERVER_NAME,
            "version": SERVER_VERSION,
            "protocol": PROTOCOL_VERSION,
            "lan_only": self.lan_only,
            "exposed_agents": self._exposed(),
            "exposed_routes": [rt.spec.name for rt in self.route_tools.values()],
            "exposed_mutating_routes": [
                mt.spec.name for mt in self.mutating_route_tools.values()
            ],
            "exposed_owner_tools": (
                list(self.inbox_tools.names()) if self.inbox_tools is not None else []
            ),
            "tools": [t["name"] for t in self.list_tools()],
            "tool_inventory": self.tool_inventory(),
        }

    def tool_inventory(self) -> list[dict]:
        """Complete state-effect inventory for the exposed MCP tool surface.

        ``direct_route_mutation`` is deliberately narrower than
        ``persistent_state``: agent calls do not invoke a route adapter directly,
        but the production orchestrator persists conversation turns and may
        dispatch separately governed downstream actions.
        """
        inventory = []
        for agent_id in self._exposed():
            controls = ["agent_allowlist", "orchestrator_runner"]
            governed = self.agent_request_guard is not None
            if governed:
                controls.extend([
                    "direct_skill_commands_refused",
                    "local_model_lifecycle_identity_required",
                    "local_model_lifecycle_kernel_grant_only",
                    "local_model_lifecycle_audit_preflight",
                ])
            inventory.append({
                "name": _tool_name(agent_id),
                "tool_class": "agent",
                "persistent_state": True,
                "direct_route_mutation": False,
                "state_effects": [
                    "conversation_user_turn",
                    "conversation_assistant_turn",
                    "possible_downstream_governed_actions",
                    "local_model_lifecycle_when_explicitly_requested",
                ],
                "authority_boundary": (
                    "conversation persistence uses the orchestrator retention boundary; "
                    "local-model lifecycle additionally requires verified MCP owner "
                    "identity, system-control permission, host contract, Action Kernel "
                    "GRANT and durable audit preflight; other downstream actions retain "
                    "their own authority gates"
                ),
                "identity_posture": (
                    "conversation uses MCP transport policy; local-model lifecycle "
                    "requires the per-call owner identity gate"
                ),
                "audit_posture": (
                    "conversation turns have no audit precondition; local-model lifecycle "
                    "requires a durable authorization row before effect"
                ),
                "retention_posture": "conversation transcript retention settings",
                "kernel_posture": (
                    "conversation persistence is outside Action Kernel; local-model "
                    "lifecycle requires enabled/bound host.control GRANT; other downstream "
                    "actions keep action-specific kernel/authority gates"
                ),
                "governance": "governed" if governed else "runner_defined",
                "controls": controls,
            })
        for tool in self.route_tools.values():
            inventory.append({
                "name": tool.tool_name,
                "tool_class": "route",
                "persistent_state": False,
                "direct_route_mutation": False,
                "state_effects": [],
                "authority_boundary": "read-only allow-listed route",
                "identity_posture": f"route guard: {tool.spec.guard}",
                "audit_posture": "no mutation audit",
                "retention_posture": "no state written",
                "kernel_posture": "not applicable to read-only dispatch",
                "governance": "governed",
                "controls": ["read_only_allowlist", "schema_reflection"],
            })
        for tool in self.mutating_route_tools.values():
            controls = [
                "mutating_allowlist",
                "contract_required",
                "identity_required",
                "audit_preflight_required",
                "action_kernel_required",
            ]
            controls.append(
                "identity_policy_bound" if callable(tool.identity_check)
                else "identity_unavailable_fail_closed"
            )
            controls.append(
                "audit_sink_bound" if callable(getattr(tool.auditor, "log", None))
                else "audit_sink_unavailable_fail_closed"
            )
            controls.append(
                "kernel_bound_grant_only" if callable(tool.kernel)
                else "kernel_unavailable_fail_closed"
            )
            inventory.append({
                "name": tool.tool_name,
                "tool_class": "route",
                "persistent_state": True,
                "direct_route_mutation": True,
                "state_effects": ["long_term_memory"],
                "authority_boundary": (
                    "identity, contract, durable audit preflight, and explicit "
                    "Action Kernel GRANT are required before adapter execution"
                ),
                "identity_posture": f"route guard: {tool.spec.guard}; per-tool gate required",
                "audit_posture": "durable authorization row required before mutation",
                "retention_posture": "target-store retention policy",
                "kernel_posture": "enabled, bound, explicit GRANT required",
                "governance": "governed",
                "controls": controls,
            })
        if self.inbox_tools is not None:
            inventory.extend(self.inbox_tools.inventory())
        return inventory


# ── stdio transport plumbing ─────────────────────────────────────────────────
#
# Newline-delimited JSON-RPC (the MCP stdio framing): one message — or one
# batch array — per line, no embedded newlines, stdout carries nothing else.
# Logging goes to stderr (the launcher script configures that), so a stray
# log line can never corrupt the protocol stream.

MessageHandler = Callable[[dict], Awaitable[Optional[dict]]]


def _rpc_error(msg_id, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def encode_stdio_frame(message: object) -> bytes:
    """Serialise one response (or batch) as a single line — never multi-line."""
    return (json.dumps(message, separators=(",", ":"), ensure_ascii=False, default=str) + "\n").encode("utf-8")


async def _write_frame(writer, message: object) -> None:
    writer.write(encode_stdio_frame(message))
    drain = getattr(writer, "drain", None)
    if drain is not None:
        await drain()


async def run_stdio_loop(
    handler: MessageHandler,
    reader,
    writer,
    *,
    max_line_bytes: int = MAX_STDIO_LINE_BYTES,
) -> int:
    """Pump frames from *reader* through *handler* to *writer* until EOF.

    * malformed JSON → ``-32700`` parse error (id ``null``), loop continues;
    * a frame that is neither object nor array → ``-32600`` invalid request;
    * a batch (JSON array) is dispatched item by item and answered as one array
      (or nothing, when every item was a notification);
    * a handler exception → ``-32603`` with the exception *type* only — never a
      stack trace to an external client;
    * an over-long line (beyond the reader limit / *max_line_bytes*) is refused
      with ``-32600`` and the loop ends, because the framing cannot be resynced;
    * a frame with an ``events_wait`` call (H559) is answered when it is ready, beside the frames
      after it, up to :data:`MAX_STDIO_WAITS` at once. ``notifications/cancelled`` ends one, and
      so does the end of the input. Every other frame is answered in its turn.

    Returns the number of JSON-RPC messages dispatched to *handler*.
    """
    waits: dict[asyncio.Task, set] = {}
    try:
        return await _pump(handler, reader, _OneFrameAtATime(writer), max_line_bytes, waits)
    finally:
        for task in waits:
            task.cancel()
        await asyncio.gather(*waits, return_exceptions=True)


#: Frames with a waiting call that one stdio client may have open. More than the hub leaves
#: open for one client (``event_waits.PER_CALLER``), so that it is the hub that ends the oldest.
MAX_STDIO_WAITS = 8


def is_wait(message: object) -> bool:
    """Whether *message* is a call that is meant to take long: ``events_wait``."""
    from agents.core.mcp.inbox_tools import EVENTS_WAIT

    params = message.get("params") if isinstance(message, dict) and message.get("method") == "tools/call" else None
    return isinstance(params, dict) and params.get("name") == EVENTS_WAIT


class _OneFrameAtATime:
    """Two answers that are ready together are written one after the other, whole."""

    def __init__(self, writer) -> None:
        self._writer, self._lock = writer, asyncio.Lock()

    async def frame(self, message: object) -> None:
        async with self._lock:
            await _write_frame(self._writer, message)


def _wait_over(waits: dict[asyncio.Task, set], task: asyncio.Task) -> None:
    waits.pop(task, None)
    if not task.cancelled() and task.exception() is not None:       # the client's end of the pipe is gone
        logger.warning("MCP stdio answer not written (type=%s)", type(task.exception()).__name__)


def _cancel_wait(message: dict, waits: dict[asyncio.Task, set]) -> None:
    if message.get("method") != "notifications/cancelled":
        return
    params = message.get("params")
    asked = params.get("requestId") if isinstance(params, dict) else None
    for task, ids in waits.items():
        if isinstance(asked, (str, int)) and asked in ids:
            task.cancel()


async def _answer_frame(handler: MessageHandler, items: list, writer: _OneFrameAtATime, *, is_batch: bool) -> None:
    responses: list[dict] = []
    for item in items:
        if not isinstance(item, dict):
            responses.append(_rpc_error(None, INVALID_REQUEST, "expected a JSON-RPC object"))
            continue
        try:
            response = await handler(item)
        except Exception as exc:  # never leak a stack trace to an external client
            logger.warning("MCP stdio handler failed (type=%s)", type(exc).__name__)
            response = _rpc_error(item.get("id"), INTERNAL_ERROR, f"internal error: {type(exc).__name__}")
        if response is not None:
            responses.append(response)
    if is_batch:
        if responses:
            await writer.frame(responses)
    else:
        for response in responses:
            await writer.frame(response)


async def _pump(handler: MessageHandler, reader, writer: _OneFrameAtATime, max_line_bytes: int,
                waits: dict[asyncio.Task, set]) -> int:
    handled = 0
    while True:
        try:
            raw = await reader.readline()
        except (asyncio.LimitOverrunError, ValueError):
            await writer.frame(_rpc_error(None, INVALID_REQUEST, "frame too long"))
            return handled
        if not raw:
            return handled
        if len(raw) > max_line_bytes:
            await writer.frame(_rpc_error(None, INVALID_REQUEST, "frame too long"))
            return handled
        line = raw.strip()
        if not line:
            continue
        try:
            parsed = json.loads(line)
        except (UnicodeDecodeError, json.JSONDecodeError):
            await writer.frame(_rpc_error(None, PARSE_ERROR, "parse error"))
            continue
        is_batch = isinstance(parsed, list)
        items = parsed if is_batch else [parsed]
        if is_batch and not items:
            await writer.frame(_rpc_error(None, INVALID_REQUEST, "empty batch"))
            continue
        messages = [item for item in items if isinstance(item, dict)]
        handled += len(messages)
        for message in messages:
            _cancel_wait(message, waits)
        if any(map(is_wait, messages)):
            ids = {message["id"] for message in messages if isinstance(message.get("id"), (str, int))}
            if len(waits) >= MAX_STDIO_WAITS:
                for one in ids:
                    await writer.frame(_rpc_error(one, INVALID_REQUEST, "too many calls wait already"))
                continue
            task = asyncio.create_task(_answer_frame(handler, items, writer, is_batch=is_batch), name="mcp-stdio-wait")
            waits[task] = ids
            task.add_done_callback(lambda done: _wait_over(waits, done))
            continue
        await _answer_frame(handler, items, writer, is_batch=is_batch)


class _ThreadLineReader:
    """``readline()`` off the event loop for a blocking binary stream (Windows console fallback)."""

    def __init__(self, stream) -> None:
        self._stream = stream

    async def readline(self) -> bytes:
        return await asyncio.to_thread(self._stream.readline)


class _BlockingWriter:
    """``write``/``drain`` over a blocking binary stream; ``drain`` flushes off-loop."""

    def __init__(self, stream) -> None:
        self._stream = stream

    def write(self, data: bytes) -> None:
        self._stream.write(data)

    async def drain(self) -> None:
        await asyncio.to_thread(self._stream.flush)


async def open_stdio_streams(
    *, max_line_bytes: int = MAX_STDIO_LINE_BYTES, stdin=None, stdout=None,
) -> tuple[object, object]:
    """Wrap this process's stdin/stdout as an async reader and writer.

    Prefers the event loop's pipe transports (no threads); where the loop cannot
    attach to the handle (Windows console, some launchers) it degrades to a
    thread-backed reader and a blocking writer whose ``drain`` flushes off-loop,
    so the protocol still works — just without loop-native backpressure.
    """
    stdin = sys.stdin.buffer if stdin is None else stdin
    stdout = sys.stdout.buffer if stdout is None else stdout
    loop = asyncio.get_running_loop()
    try:
        reader = asyncio.StreamReader(limit=max_line_bytes)
        protocol = asyncio.StreamReaderProtocol(reader)
        await loop.connect_read_pipe(lambda: protocol, stdin)
        w_transport, w_protocol = await loop.connect_write_pipe(
            asyncio.streams.FlowControlMixin, stdout,
        )
        writer = asyncio.StreamWriter(w_transport, w_protocol, None, loop)
        return reader, writer
    except (NotImplementedError, OSError, ValueError, AttributeError) as exc:
        logger.info("stdio pipe transport unavailable (%s); using thread fallback", type(exc).__name__)
        return _ThreadLineReader(stdin), _BlockingWriter(stdout)
