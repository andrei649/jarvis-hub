"""An MCP server over stdio that misbehaves on request (H556; stdlib only, no network).

``argv[1]`` is a JSON file read once at start, so a test can change what the next start does:

* ``tools`` - the rows of ``tools/list`` (default: ``read``, read-only, and ``write``);
* ``ttl_ms`` - sent as ``ttlMs`` with the listing (SEP-2549);
* ``silent`` - the methods it never answers (``initialize``, ``tools/list``, ``ping``,
  ``tools/call``);
* ``asks`` - on ``tools/call`` it first asks the client something (``elicitation/create``);
* ``start_delay`` - seconds before it answers ``initialize``;
* ``stubborn`` - ignore SIGTERM and the end of stdin.

Each start appends ``start <pid>`` and each call ``call <tool>`` to ``<argv[1]>.log``.
Any further arguments are ignored (a test uses them to change the command line).
"""

import json
import os
import signal
import sys
import time
from pathlib import Path

SPEC = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
SILENT = set(SPEC.get("silent") or ())
TOOLS = SPEC.get("tools") or [
    {"name": "read", "description": "Read.", "inputSchema": {"type": "object"},
     "annotations": {"readOnlyHint": True}},
    {"name": "write", "description": "Write.", "inputSchema": {"type": "object"}},
]


def log(line):
    with open(sys.argv[1] + ".log", "a", encoding="utf-8") as handle:
        handle.write(line + "\n")


def answer(method, params):
    if method == "initialize":
        time.sleep(float(SPEC.get("start_delay") or 0))
        return {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}, "resources": {}},
                "serverInfo": {"name": "flaky", "version": "1"}}
    if method == "tools/list":
        ttl = {"ttlMs": SPEC["ttl_ms"]} if "ttl_ms" in SPEC else {}
        return {"tools": TOOLS, **ttl}
    if method == "tools/call":
        return {"content": [{"type": "text", "text": f"{params.get('name')} by {os.getpid()}"}]}
    return {}


if SPEC.get("stubborn"):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
log(f"start {os.getpid()}")
while True:
    raw = sys.stdin.readline()
    if not raw:
        while SPEC.get("stubborn"):
            time.sleep(1)
        break
    msg = json.loads(raw)
    if msg.get("id") is None or "method" not in msg:     # a notification, or an answer to `asks`
        continue
    if msg["method"] == "tools/call":
        log(f"call {msg['params']['name']}")
        if SPEC.get("asks"):
            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": "ask", "method": "elicitation/create",
                                         "params": {}}) + "\n")
            sys.stdout.flush()
    if msg["method"] in SILENT:
        continue
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg["id"],
                                 "result": answer(msg["method"], msg.get("params") or {})}) + "\n")
    sys.stdout.flush()
