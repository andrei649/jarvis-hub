"""scopes.py — which of this hub's MCP tools a client token opens (H558).

``POST /api/mcp/token`` signs a token for one or more of :data:`SCOPES`:

* ``mcp`` — ask the agents, and the read and write route tools the hub offers;
* ``mcp:read`` — the read route tools and nothing else: it can ask no agent and save nothing;
* ``mcp:events`` — ``events_poll`` and ``events_wait``: that a card waits or was answered, and
  that a conversation went on, by number and id; no title, text or decision;
* ``mcp:owner`` — the owner's conversations, approval cards and events, beside all of ``mcp``.

:data:`OPENS` is the one table: ``tools/list`` shows what it opens and ``tools/call`` refuses the
rest. A caller without a token of its own (``mcp.oauth_required`` off) has no scopes; for it the
owner's verdict of the transport decides, as before.
"""

from __future__ import annotations

from collections.abc import Iterable

MCP, READ, EVENTS, OWNER = "mcp", "mcp:read", "mcp:events", "mcp:owner"
SCOPES = (MCP, OWNER, READ, EVENTS)

#: Kind of tool → the scopes that open it.
OPENS: dict[str, frozenset[str]] = {
    "agent": frozenset({MCP}),
    "read_route": frozenset({MCP, READ}),
    "write_route": frozenset({MCP}),
    "owner": frozenset({OWNER}),
    "event": frozenset({OWNER, EVENTS}),
}


def of_token(claims: object) -> tuple[str, ...]:
    """The scopes of a validated token that this hub knows; none of them opens nothing."""
    said = claims.get("scope") if isinstance(claims, dict) else None
    return tuple(scope for scope in SCOPES if scope in said.split()) if isinstance(said, str) else ()


def to_mint(asked: Iterable[str]) -> list[str]:
    """The scopes a new token gets for the ones *asked* for. The owner's scope has always come
    with ``mcp``; the two narrow ones stand alone, or they would not be narrow."""
    wanted = set(asked)
    if OWNER in wanted:
        wanted.add(MCP)
    return [scope for scope in (MCP, *sorted(set(SCOPES) - {MCP})) if scope in wanted]


def opens(kind: str, scopes: Iterable[str]) -> bool:
    return not OPENS[kind].isdisjoint(scopes)
