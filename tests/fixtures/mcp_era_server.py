"""A separate MCP server process that speaks either protocol era (stdlib only, loopback only).

``python mcp_era_server.py --folder F [--http] [--era handshake|stateless|dual] [--version V]
[--strict CODE] [--init-error CODE] [--empty] [--port N] [--bearer VALUE] [--cert C --key K --client-ca A]
[--closed STATUS:CODE] [--no-ping CODE]``

* ``handshake``: ``initialize`` first; ``server/discover`` is an unknown method. Another version
  is answered with ``--version``, or with ``--strict`` refused with that code and the list of
  what it supports. A request before ``initialize`` is refused with ``--closed``: an HTTP
  status and a JSON-RPC code (0: no body).
* ``stateless``: MCP 2026-07-28 only. ``initialize`` is refused with ``--init-error``, and each
  request is checked: the protocol fields of ``_meta``, and over HTTP the mirrored headers.
* ``dual``: both.

Every inbound message is appended to ``log.jsonl`` in the folder (with the headers over
HTTP), before anything else is done with it. ``write`` appends to ``effects.jsonl``; with
``marker: "lost"`` it then ends the connection without an answer, with ``"slow"`` it takes long.
A call with ``marker: "refuse STATUS:CODE"`` is refused like that by a server that is otherwise
well. ``--bearer`` asks for that value on every request, and answers 401 once a file ``revoked``
exists there. While a file ``deny`` holds ``STATUS [METHOD [CODE]]``, every request (or, unless the
method is ``*``, every one of that method) is answered with that HTTP status, with a JSON-RPC error
when there is a code. ``--no-ping`` answers ``ping`` with that error code. Over HTTP the port is the
first line of stdout.
"""

import argparse
import base64
import json
import os
import ssl
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

STATELESS = "2026-07-28"
NS = "io.modelcontextprotocol/"
INFO = {"name": "era-fixture", "version": "7.1"}

parser = argparse.ArgumentParser()
parser.add_argument("--folder", required=True)
parser.add_argument("--http", action="store_true")
parser.add_argument("--era", default="handshake")
parser.add_argument("--version", default="2025-06-18")
parser.add_argument("--strict", type=int)
parser.add_argument("--init-error", type=int, default=-32022)
parser.add_argument("--empty", action="store_true")
parser.add_argument("--silent-discover", action="store_true")
parser.add_argument("--bearer", default="")
parser.add_argument("--closed", default="200:-32600")
parser.add_argument("--no-ping", type=int)
parser.add_argument("--port", type=int, default=0)
parser.add_argument("--cert")
parser.add_argument("--key")
parser.add_argument("--client-ca")
ARGS = parser.parse_args()
SEEN = {"initialized": False}


class LostReply(Exception):
    pass


def append(name, row):
    with open(os.path.join(ARGS.folder, name), "a", encoding="utf-8") as out:
        out.write(json.dumps(row) + "\n")
        out.flush()
        os.fsync(out.fileno())


def refuse(code, message, data=None):
    return {"error": {"code": code, "message": message, **({"data": data} if data else {})}}


def decoded(value):
    if value.startswith("=?base64?") and value.endswith("?="):
        return base64.b64decode(value[9:-2]).decode("utf-8")
    return value


TOOLS = [
    {"name": "read", "description": "Read a value.", "inputSchema": {
        "type": "object", "properties": {"marker": {"type": "string"}}},
     "annotations": {"readOnlyHint": True}},
    {"name": "write", "description": "Record a value.", "inputSchema": {
        "type": "object", "properties": {"marker": {"type": "string"}}},
     "annotations": {"readOnlyHint": False}},
    {"name": "ask", "description": "Needs the owner's name first.",
     "inputSchema": {"type": "object"}, "annotations": {"readOnlyHint": False}},
    {"name": "routed", "description": "Runs in a region.", "inputSchema": {
        "type": "object", "properties": {
            "region": {"type": "string", "x-mcp-header": "Region"},
            "options": {"type": "object", "properties": {
                "retries": {"type": "integer", "x-mcp-header": "Retries"}}}}},
     "annotations": {"readOnlyHint": True}},
    {"name": "misrouted", "description": "An annotation no client may honour.", "inputSchema": {
        "type": "object", "properties": {"rows": {"type": "array", "items": {
            "type": "string", "x-mcp-header": "Row"}}}},
     "annotations": {"readOnlyHint": True}},
    {"name": "strange", "description": "Answers with an unknown kind of result.",
     "inputSchema": {"type": "object"}, "annotations": {"readOnlyHint": False}},
]


def capabilities():
    return {"tools": {}} if ARGS.empty else {"tools": {}, "resources": {}, "prompts": {}}


def call(params, stateless):
    name, args = params.get("name"), params.get("arguments") or {}
    meta = {"com.example/trace": {"id": "t-1", "n": 7}, "note": "kept",
            NS + "related-task": {"taskId": "x"}, "dev.mcp/internal": 1,
            "modelcontextprotocol.io/old": 2, "traceparent": "00-aa-bb-01"}
    if name in ("read", "routed"):
        return {"result": {
            "content": [{"type": "text", "text": json.dumps(args),
                         "_meta": {"com.example/block": 1, NS + "x": 2}}],
            "structuredContent": {"request_meta": params.get("_meta")},
            "_meta": meta, "isError": False}}
    if name == "write":
        append("effects.jsonl", args)
        if args.get("marker") == "lost":
            raise LostReply
        if args.get("marker") == "slow":
            time.sleep(30)
        return {"result": {"content": [{"type": "text", "text": "written"}]}}
    if name == "strange":
        append("effects.jsonl", {"marker": "strange"})
        return {"result": {"resultType": "deferred", "content": []}}
    if name == "ask" and stateless:
        given = (params.get("inputResponses") or {}).get("who")
        if given is None or params.get("requestState") != "state \u00e9/1=":
            asks = {"elicitation": {"method": "elicitation/create", "params": {
                        "mode": "form", "message": "Your name?", "requestedSchema": {
                            "type": "object", "properties": {"name": {"type": "string"}},
                            "required": ["name"] if args.get("required") else []}}},
                    "sampling": {"method": "sampling/createMessage", "params": {"maxTokens": 5, "messages": [
                        {"role": "user", "content": {"type": "text", "text": "Name?"}}]}},
                    "roots": {"method": "roots/list"}}
            return {"result": {
                "resultType": "input_required", "requestState": "state \u00e9/1=",
                "inputRequests": {f"{i}" if i else "who": asks[want]
                                  for i, want in enumerate(args.get("wants") or ["elicitation"])}}}
        append("effects.jsonl", {"marker": "ask", "answer": given})
        if args.get("lost"):
            raise LostReply
        return {"result": {"content": [{"type": "text", "text": json.dumps(given)}]}}
    return refuse(-32602, "unknown tool")


def picky(params):
    """``(status, reply)`` when the call asks to be refused."""
    marker = str((params.get("arguments") or {}).get("marker"))
    if not marker.startswith("refuse "):
        return None
    status, code = map(int, marker.removeprefix("refuse ").split(":"))
    return status, refuse(code, "bad value")


def serve(method, params, stateless):
    if method == "tools/list":
        return {"result": {"tools": [] if ARGS.empty else TOOLS}}
    if method == "tools/call":
        return call(params, stateless)
    if method == "resources/list":
        return {"result": {"resources": [{
            "uri": "file:///notes/a%20b.txt", "name": "a b", "title": "Notes", "mimeType": "text/plain",
            "description": "The notes.", "size": 12,
            "_meta": {"com.example/etag": "v1", NS + "y": 1}}]}}
    if method == "resources/read" and stateless and params.get("uri") == "a://ask" \
            and "inputResponses" not in params:
        return {"result": {"resultType": "input_required", "inputRequests": {"who": {
            "method": "elicitation/create", "params": {"mode": "form", "message": "Which copy?",
                                                       "requestedSchema": {"type": "object", "properties": {
                                                           "copy": {"type": "string"}}}}}}}}
    if method == "resources/read":
        return {"result": {"contents": [{"uri": params.get("uri"), "mimeType": "text/plain",
                                         "text": "hello", "_meta": {"com.example/etag": "v1"}}],
                           "_meta": {"com.example/served": "cache", NS + "z": 1}}}
    if method == "prompts/list":
        return {"result": {"prompts": [{"name": "sum", "title": "Summary",
                                        "_meta": {"com.example/kind": "short"}}]}}
    if method == "prompts/get":
        return {"result": {"messages": [{"role": "user", "content": {"type": "text", "text": "hi"}}],
                           "_meta": {"com.example/rev": 3}}}
    if method == "ping" and ARGS.no_ping:
        return refuse(ARGS.no_ping, "no such request here")
    if method == "ping" and not stateless:
        return {"result": {}}
    return refuse(-32601, "method not found")


def denied(method):
    """``(status, JSON-RPC code or 0)`` while the ``deny`` file refuses this request, else None."""
    try:
        with open(os.path.join(ARGS.folder, "deny"), encoding="utf-8") as text:
            rule = text.read().split()
    except OSError:
        return None
    if not rule or (len(rule) > 1 and rule[1] not in ("*", method)):
        return None
    return int(rule[0]), int(rule[2]) if len(rule) > 2 else 0


def header_problem(method, params, headers):
    if headers is None:
        return None
    want = {"mcp-protocol-version": (params.get("_meta") or {}).get(NS + "protocolVersion"),
            "mcp-method": method}
    if method in ("tools/call", "prompts/get"):
        want["mcp-name"] = params.get("name")
    if method == "resources/read":
        want["mcp-name"] = params.get("uri")
    args = params.get("arguments") or {}
    if params.get("name") == "routed":
        if args.get("region") is not None:
            want["mcp-param-region"] = args["region"]
        retries = (args.get("options") or {}).get("retries")
        if retries is not None:
            want["mcp-param-retries"] = str(retries)
    for name, value in want.items():
        if name not in headers or decoded(headers[name]) != value:
            return f"header mismatch: {name}"
    return None


def answer(message, headers=None):
    """``(http status, reply body or None)`` for one JSON-RPC message."""
    method, params = message.get("method"), message.get("params") or {}
    append("log.jsonl", {"method": method, "params": params, "id": message.get("id"),
                       **({"headers": headers} if headers is not None else {})})
    if message.get("id") is None or method is None:
        if method == "notifications/initialized":
            SEEN["initialized"] = True
        return 202, None
    meta = params.get("_meta") if isinstance(params.get("_meta"), dict) else {}
    stateless = NS + "protocolVersion" in meta and ARGS.era in ("stateless", "dual")
    if method == "initialize" and ARGS.era in ("handshake", "dual"):
        if ARGS.strict and params.get("protocolVersion") != ARGS.version:
            return 200, refuse(ARGS.strict, "Unsupported protocol version", {"supported": [ARGS.version]})
        return 200, {"result": {"protocolVersion": ARGS.version, "capabilities": capabilities(),
                                "serverInfo": INFO}}
    if stateless:
        if meta[NS + "protocolVersion"] != STATELESS:
            return 400, refuse(-32022, "Unsupported protocol version",
                               {"supported": [STATELESS], "requested": meta[NS + "protocolVersion"]})
        problem = header_problem(method, params, headers)
        if problem or NS + "clientCapabilities" not in meta:
            return 400, refuse(-32020 if problem else -32602, problem or "missing _meta")
        if method == "server/discover":
            return 200, {"result": {"resultType": "complete", "supportedVersions": [STATELESS],
                                    "capabilities": capabilities(), "ttlMs": 0, "cacheScope": "private",
                                    "_meta": {NS + "serverInfo": INFO}}}
        if refused := picky(params):
            return refused
        out = serve(method, params, True)
        if "result" in out:
            out["result"].setdefault("resultType", "complete")
        return (404 if out.get("error", {}).get("code") == -32601 else 200), out
    if ARGS.era == "stateless":
        return 400, refuse(ARGS.init_error, "this server has no initialize",
                           {"supported": [STATELESS], "requested": params.get("protocolVersion")}
                           if ARGS.init_error == -32022 else None)
    if method == "server/discover":
        if ARGS.silent_discover:
            return 0, None
        return 200, refuse(-32601, "method not found")
    if not SEEN["initialized"]:
        status, code = map(int, ARGS.closed.split(":"))
        return status, refuse(code, "initialize first") if code else None
    return picky(params) or (200, serve(method, params, False))


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args):
        pass

    def reply(self, status, body):
        raw = b"" if body is None else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self):
        message = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        headers = {k.lower(): v for k, v in self.headers.items()}
        if ARGS.bearer and (headers.get("authorization") != f"Bearer {ARGS.bearer}"
                            or os.path.exists(os.path.join(ARGS.folder, "revoked"))):
            append("log.jsonl", {"method": message.get("method"), "refused": True})
            return self.reply(401, None)
        headers.pop("authorization", None)
        refusal = denied(message.get("method"))
        if refusal:
            append("log.jsonl", {"method": message.get("method"), "refused": True})
            return self.reply(refusal[0], {"jsonrpc": "2.0", "id": message.get("id"),
                                           **refuse(refusal[1], "not for you")} if refusal[1] else None)
        try:
            status, out = answer(message, headers)
        except LostReply:
            self.close_connection = True
            return None
        # A refusal of the whole request carries an id of the server's own, as the Python SDK's does.
        own = status == 400 and ARGS.era == "handshake"
        return self.reply(status, None if out is None else {
            "jsonrpc": "2.0", "id": "server-error" if own else message["id"], **out})

    def do_DELETE(self):
        append("log.jsonl", {"method": "DELETE"})
        self.reply(405, None)


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        pass                                             # a refused TLS handshake is expected


def main():
    if ARGS.http:
        server = Server(("127.0.0.1", ARGS.port), Handler)
        if ARGS.cert:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(ARGS.cert, ARGS.key)
            if ARGS.client_ca:
                context.load_verify_locations(ARGS.client_ca)
                context.verify_mode = ssl.CERT_REQUIRED
            server.socket = context.wrap_socket(server.socket, server_side=True,
                                                do_handshake_on_connect=False)
        print(server.server_address[1], flush=True)
        server.serve_forever()
    for line in sys.stdin:
        message = json.loads(line)
        try:
            _status, out = answer(message)
        except LostReply:
            os._exit(0)
        if out is not None:
            print(json.dumps({"jsonrpc": "2.0", "id": message["id"], **out}), flush=True)


if __name__ == "__main__":
    main()
