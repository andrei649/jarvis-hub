"""``nerva mcp inbound`` — other programs that ask this hub's agents over MCP (H651).

* ``nerva mcp inbound`` says whether they may, what they are offered and who holds a token.
* ``… on [--agents A,B | --all-agents]`` and ``… off`` open and close the door.
* ``… token NAME [--days N] [--may ask|read|events]`` makes a token for one program and prints what
  to type into it. The hub keeps no copy, so the token is shown this once. ``--may read`` and
  ``--may events`` make a narrow one: it can ask no agent.
* ``… revoke ID`` takes a token back; it is refused from that program's next request on.

The settings are the ones the MCP page writes (``mcp.server_enabled``, ``mcp.exposed_agents``).
"""
from __future__ import annotations

import argparse
import json
from urllib.parse import quote

from . import owner_time

INBOUND = "/api/admin/mcp/inbound"
SETTINGS = "/api/admin/settings/mcp"
TOKENS = "/api/mcp/tokens"
MAX_DAYS = 90
#: ``--may`` → the scope asked for (``agents/core/mcp/scopes.py``) and the words for it.
MAY = {"ask": ("mcp", "ask the agents"), "read": ("mcp:read", "only read status, dashboard, memory search and code index"),
       "events": ("mcp:events", "only hear that a card waits or a conversation went on")}
EVENT_DAYS = 30


def register(parser) -> None:
    parser.add_argument("what", nargs="?", choices=("status", "on", "off", "token", "revoke"), default="status")
    parser.add_argument("name", nargs="?", metavar="NAME|ID",
                        help="token: a name for the program; revoke: the id of its token")
    who = parser.add_mutually_exclusive_group()
    who.add_argument("--agents", metavar="A,B", help="on: offer only these agents")
    who.add_argument("--all-agents", action="store_true",
                     help="on: offer every agent except the ones that stay on this machine")
    parser.add_argument("--days", type=int, default=30, help=f"token: how long it lasts (1-{MAX_DAYS}, default 30)")
    parser.add_argument("--may", choices=tuple(MAY), help="token: what it is for (default: ask the agents); read and "
                        "events work while the hub runs with JARVIS_MCP_ROUTE_TOOLS=1")


def _clean(text, limit: int = 200) -> str:
    from .mcp_catalog import _clean as clean

    return clean(text, limit)


def _write(ctx, values: dict) -> dict:
    """Write the settings, as the MCP page does."""
    from .client import HubError

    reply = ctx.client().request("PUT", SETTINGS, {"values": values})
    if refused := reply.get("skipped"):
        raise HubError(409, f"the hub did not take {', '.join(f'mcp.{key}' for key in refused)}: is it an older version?")
    return ctx.client().get(INBOUND)


def _turn_on(ns, ctx) -> dict:
    values: dict = {"server_enabled": True}
    if ns.all_agents:
        values["exposed_agents"] = None
    elif ns.agents is not None:
        named = [name.strip().lower() for name in ns.agents.split(",") if name.strip()]
        if not named:
            raise argparse.ArgumentTypeError("--agents needs at least one agent; to shut everybody out use `off`")
        known = [row["id"] for row in ctx.client().get(INBOUND).get("agents") or []]
        if odd := [name for name in named if name not in known]:
            raise argparse.ArgumentTypeError(f"no agent {', '.join(map(_clean, odd))}; there are: {', '.join(known)}")
        values["exposed_agents"] = named
    return _write(ctx, values)


def _make_token(ns, ctx) -> dict:
    if not ns.name:
        raise argparse.ArgumentTypeError("give a name for the program: nerva mcp inbound token NAME")
    if not 1 <= ns.days <= MAX_DAYS:
        raise argparse.ArgumentTypeError(f"--days takes 1 to {MAX_DAYS}")
    if ns.may == "events" and ns.days > EVENT_DAYS:
        raise argparse.ArgumentTypeError(f"--days takes 1 to {EVENT_DAYS} with --may events")
    made = ctx.client().post("/api/mcp/token", {"subject": ns.name, "ttl": ns.days * 86400,
                                                **({"scopes": [MAY[ns.may][0]]} if ns.may else {})})
    return {**ctx.client().get(INBOUND), "name": ns.name, "token": made["token"], "token_id": made["token_id"],
            "scopes": made.get("scopes") or ["mcp"], "expires_in": made["expires_in"]}


def run(ns, ctx) -> int:
    from .nerva import EXIT_OK

    if ns.what in ("status", "on", "off") and ns.name:
        raise argparse.ArgumentTypeError(f"`{ns.what}` takes no name")
    if ns.what != "on" and (ns.agents is not None or ns.all_agents):
        raise argparse.ArgumentTypeError("--agents and --all-agents go with `on`")
    if ns.what != "token" and ns.may:
        raise argparse.ArgumentTypeError("--may goes with `token`")
    if ns.what == "revoke":
        if not ns.name:
            raise argparse.ArgumentTypeError("give the token's id: `nerva mcp inbound` lists them")
        reply = ctx.client().request("DELETE", f"{TOKENS}/{quote(ns.name, safe='')}")
        if ns.json:
            ctx.dump(reply)
        else:
            ctx.say("revoked: it is refused from that program's next request on")
        return EXIT_OK
    if ns.what == "token":
        reply = _make_token(ns, ctx)
    elif ns.what == "status":
        reply = {**ctx.client().get(INBOUND), "clients": ctx.client().get(TOKENS).get("tokens") or []}
    else:
        reply = _turn_on(ns, ctx) if ns.what == "on" else _write(ctx, {"server_enabled": False})
    if ns.json:
        ctx.dump(reply)
    elif ns.what == "token":
        _show_token(ctx, reply)
    else:
        _show(ctx, reply)
    return EXIT_OK


def _show(ctx, reply: dict) -> None:
    if not reply["enabled"]:
        ctx.say("off: no other program can ask Nerva over MCP. Turn it on with `nerva mcp inbound on`")
    else:
        ctx.say(f"on: programs may ask {', '.join(row['id'] for row in reply['agents'] if row['offered']) or 'no agent'}")
        ctx.say("  each needs a token of its own: `nerva mcp inbound token NAME`" if reply["token_required"]
                else "  no token of its own is asked for (mcp.oauth_required is off)")
        ctx.say(f"  address: {_clean(reply['url'])}")
        kept = [row["id"] for row in reply["agents"] if row["local_only"] and row["offered"]]
        if kept:
            ctx.say(f"  answers of {', '.join(kept)} go to the program that asks, which may send them to a cloud model")
    for row in reply.get("clients") or []:
        until = owner_time.shown(row["expires_at"], "%Y-%m-%d")
        ctx.say(f"  {_clean(row['id'], 32):<18} {_clean(row['subject'], 40)}, until {until}{_may(row.get('scopes'))}")


def _may(scopes) -> str:
    """What a token is for, said when it is not the ordinary one."""
    narrow = [words for scope, words in MAY.values() if scope in (scopes or []) and scope != "mcp"]
    owner = ["read your conversations and answer cards"] if "mcp:owner" in (scopes or []) else []
    return f"; may {' and '.join(owner or narrow)}" if owner or narrow else ""


def _show_token(ctx, reply: dict) -> None:
    ctx.say(f"token {reply['token_id']} for {_clean(reply['name'], 128)}. It is shown this once.")
    if said := _may(reply["scopes"]):
        ctx.say(f"  {said[2:]}")
        if reply.get("route_tools") is False:
            ctx.say("  Not yet: start the hub with JARVIS_MCP_ROUTE_TOOLS=1. Until then it opens nothing")
        if not reply["token_required"]:
            ctx.say("  The limit counts only while each program needs a token of its own (mcp.oauth_required is off)")
    ctx.say("\nA program that takes an address (Streamable HTTP):")
    ctx.say(json.dumps({"mcpServers": {"nerva": {
        "type": "http", "url": reply["url"], "headers": {"Authorization": f"Bearer {reply['token']}"}}}}, indent=2))
    bridge = reply.get("bridge")
    if bridge:
        ctx.say("\nA program on the hub's own computer that starts a command (stdio), such as Claude Desktop:")
        ctx.say(json.dumps({"mcpServers": {"nerva": {
            "command": bridge["command"], "args": bridge["args"],
            "env": {bridge["token_env"]: reply["token"]}}}}, indent=2, ensure_ascii=False))
    if not reply["enabled"]:
        ctx.say("\nNobody gets in yet: `nerva mcp inbound on`")
