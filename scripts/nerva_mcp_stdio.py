#!/usr/bin/env python3
"""nerva_mcp_stdio.py — stdio bridge from a desktop MCP client to a running Nerva hub (H10.5).

Claude Desktop, Cursor and most editor MCP clients launch a *stdio* server: a
process that reads newline-delimited JSON-RPC on stdin and answers on stdout.
The Nerva hub exposes its governed MCP server over HTTP (``POST
/api/mcp/server/rpc``, off by default behind ``mcp.server_enabled``). This
script is the adapter between the two: every frame the client writes is
forwarded to the hub through the same SSRF-guarded Streamable HTTP transport
the hub's own MCP client uses (``agents/core/mcp/http_transport.py``), and
the hub's answer is written back with the client's original request id.

    {
      "mcpServers": {
        "nerva": {
          "command": "python",
          "args": ["/path/to/jarvis-hub/scripts/nerva_mcp_stdio.py", "--client-token"],
          "env": {"MCP_CLIENT_TOKEN": "..."}
        }
      }
    }

``nerva mcp inbound token NAME`` makes the token and prints this block with the paths of the
machine it runs on. Without ``--client-token`` the hub's own user token is sent instead, for a hub
whose owner turned ``mcp.oauth_required`` off.

Governance — nothing is widened here:

* the bridge does not build an orchestrator and cannot answer a tool call by
  itself; the hub's route keeps every gate (``mcp.server_enabled``, the
  user-token / localhost posture, OAuth when ``mcp.oauth_required``, the
  mutating-tool identity + Action Kernel gates);
* the credential is read from an **environment variable** (default ``MCP_CLIENT_TOKEN`` with
  ``--client-token``, else ``JARVIS_USER_TOKEN``), never from argv — argv is visible to every process;
* logging goes to stderr only, so stdout carries nothing but protocol frames;
* the hub URL defaults to loopback; a remote hub must be given explicitly and
  still passes the SSRF guard (metadata hosts refused, DNS pinned).

Exit codes: 0 clean EOF from the client; 2 bad arguments / unusable URL.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from agents.core.mcp.event_waits import DEFAULT_WAIT_S, MAX_WAIT_S  # noqa: E402
from agents.core.mcp.http_transport import (  # noqa: E402
    MCPTransportError,
    StreamableHttpTransport,
    validate_mcp_url,
)
from agents.core.mcp.server import is_wait, open_stdio_streams, run_stdio_loop  # noqa: E402

DEFAULT_HUB_URL = "http://127.0.0.1:8080"
DEFAULT_RPC_PATH = "/api/mcp/server/rpc"
DEFAULT_TOKEN_ENV = "JARVIS_USER_TOKEN"  # nosec B105 - the NAME of the env var to read, never a token value
CLIENT_TOKEN_ENV = "MCP_CLIENT_TOKEN"  # nosec B105 - likewise a name
HUB_URL_ENV = "NERVA_HUB_URL"

logger = logging.getLogger("nerva.mcp.stdio")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="nerva_mcp_stdio",
        description="Bridge a stdio MCP client to a running Nerva hub over HTTP.",
    )
    parser.add_argument(
        "--hub-url",
        default=os.environ.get(HUB_URL_ENV) or DEFAULT_HUB_URL,
        help=f"Hub base URL (env {HUB_URL_ENV}; default {DEFAULT_HUB_URL}).",
    )
    parser.add_argument(
        "--rpc-path", default=DEFAULT_RPC_PATH,
        help=f"MCP JSON-RPC route on the hub (default {DEFAULT_RPC_PATH}).",
    )
    parser.add_argument(
        "--token-env", default=DEFAULT_TOKEN_ENV,
        help=f"Name of the env var holding the token (default {DEFAULT_TOKEN_ENV}, "
             f"or {CLIENT_TOKEN_ENV} with --client-token). "
             "Never pass the token itself on the command line.",
    )
    parser.add_argument(
        "--admin", action="store_true",
        help="Send the token as X-Admin-Token instead of X-User-Token.",
    )
    parser.add_argument(
        "--client-token", action="store_true",
        help="The variable holds a token made for this client (nerva mcp inbound token NAME): "
             "send it as Authorization: Bearer.",
    )
    parser.add_argument("--timeout", type=float, default=30.0, help="Per-request timeout in seconds.")
    parser.add_argument("-v", "--verbose", action="store_true", help="Debug logging on stderr.")
    return parser


def rpc_url(hub_url: str, rpc_path: str) -> str:
    return hub_url.strip().rstrip("/") + "/" + rpc_path.strip().lstrip("/")


def auth_headers(token: str, *, admin: bool = False, client: bool = False) -> dict[str, str]:
    token = (token or "").strip()
    if not token:
        return {}
    if client:
        return {"Authorization": f"Bearer {token}"}
    return {"X-Admin-Token" if admin else "X-User-Token": token}


def why_not(failure: str | None) -> str:
    """What the person using the client reads when the hub gave no answer to a request."""
    if failure == "http_status:401":
        return ("Nerva refused this program's token: it is missing, was taken back, ran out, or was made for "
                "another address of the hub. Make a new one with `nerva mcp inbound token NAME`")
    if failure == "http_status:403":
        return ("Nerva does not answer other programs, or not from this computer. Its owner can turn that on "
                "with `nerva mcp inbound on`")
    return f"Nerva gave no usable answer ({failure or 'no reply'}). Is the hub running at this address?"


def wait_seconds(params: dict) -> float:
    """How long the hub may take over this ``events_wait``: its own limit and some time to answer."""
    asked = (params.get("arguments") or {}).get("timeout_s") if isinstance(params.get("arguments"), dict) else None
    known = isinstance(asked, (int, float)) and not isinstance(asked, bool) and 0 < asked <= MAX_WAIT_S
    return (float(asked) if known else DEFAULT_WAIT_S) + 10.0


def make_forwarder(transport: StreamableHttpTransport, beside=None):
    """Build the ``run_stdio_loop`` handler that proxies one frame to the hub.

    The transport numbers its own requests; the hub's reply comes back carrying
    the transport id, so it is re-stamped with the client's original ``id``
    before it is written to stdout. Notifications (no ``id``) are forwarded and
    produce no frame. A transport refusal (egress guard, oversized reply) is
    surfaced as a JSON-RPC error rather than a dead pipe.

    *transport* sends one request after the other. ``beside(seconds)`` makes another one for a call
    that waits (``events_wait``), so that it holds up no other call and may take that long.
    """

    async def _forward(message: dict) -> dict | None:
        method = str(message.get("method") or "")
        params = message.get("params")
        params = params if isinstance(params, dict) else {}
        if "id" not in message:
            try:
                await transport.notify(method, params)
            except MCPTransportError as exc:
                logger.warning("notification refused: %s", exc.reason)
            return None
        client_id = message.get("id")
        way = beside(wait_seconds(params)) if beside is not None and is_wait(message) else transport
        try:
            response = await way.request(method, params)
        except MCPTransportError as exc:
            said = why_not("http_status:401") if exc.reason == "unauthorized" else f"transport: {exc.reason}"
            return {"jsonrpc": "2.0", "id": client_id, "error": {"code": -32000, "message": said}}
        finally:
            if way is not transport:
                await way.close()
        if not isinstance(response, dict) or not response:
            return {"jsonrpc": "2.0", "id": client_id,
                    "error": {"code": -32000, "message": why_not(getattr(way, "last_failure", None))}}
        return {**response, "id": client_id}

    return _forward


async def serve(transport: StreamableHttpTransport, reader=None, writer=None, beside=None) -> int:
    if reader is None or writer is None:
        reader, writer = await open_stdio_streams()
    try:
        return await run_stdio_loop(make_forwarder(transport, beside), reader, writer)
    finally:
        await transport.close()


def configure_logging(verbose: bool) -> None:
    """stderr only (stdout is the protocol channel), through both log redactors
    (H410): the bridge carries the hub's token and every tool call's arguments."""
    logging.basicConfig(
        stream=sys.stderr,
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )
    from agents.core.log import install_redaction

    install_redaction()


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    configure_logging(args.verbose)
    url = rpc_url(args.hub_url, args.rpc_path)
    reason = validate_mcp_url(url)
    if reason:
        logger.error("unusable hub URL (%s)", reason)
        return 2
    # RB-2: NERVA_<X> is the preferred spelling of JARVIS_<X>. One variable set under both,
    # differently, is refused here as everywhere; and the variable --token-env names is
    # read under either spelling (the fold has moved it to its JARVIS_ name).
    from agents.core import env_alias
    from agents.core.env_config import in_use

    disagreeing = env_alias.conflicts()
    if disagreeing:
        logger.error("%s", env_alias.conflict_message(disagreeing))
        return 2
    if args.client_token and args.token_env == DEFAULT_TOKEN_ENV:
        args.token_env = CLIENT_TOKEN_ENV
    # H272: a token written as {{secret:NAME}} is read from this machine's hub store; never sent as text.
    token = in_use(args.token_env, env_alias.lookup(os.environ, args.token_env)) or ""
    if not token:
        logger.warning(
            "no token in $%s — the hub accepts unauthenticated MCP only from localhost "
            "with JARVIS_USER_TOKEN unset", args.token_env,
        )
    headers = auth_headers(token, admin=args.admin, client=args.client_token)

    def connect(seconds: float) -> StreamableHttpTransport:
        return StreamableHttpTransport(url, headers, name="stdio-bridge", timeout=seconds)

    try:
        transport = connect(args.timeout)
    except MCPTransportError as exc:
        logger.error("cannot build transport (%s)", exc.reason)
        return 2
    logger.info("bridging stdio ⇄ %s", url)
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(serve(transport, beside=connect))
    return 0


if __name__ == "__main__":
    sys.exit(main())
