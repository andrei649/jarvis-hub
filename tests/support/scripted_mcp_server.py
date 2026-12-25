"""A small stdio MCP server whose tool list is a file, for tests that change a server's tools.

``python scripted_mcp_server.py <tools.json> <receipts.jsonl>``: the tools it lists are read
when it starts, and every ``tools/call`` it receives is one line in the receipts file.
Standard library only; it runs in the reduced environment Nerva gives a stdio server. It
answers a ping, so a running hub's supervisor leaves it connected.
"""

import json
import sys
from pathlib import Path


def main() -> None:
    tools = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    receipts = Path(sys.argv[2])
    for line in sys.stdin.buffer:
        message = json.loads(line)
        method, ident = message.get("method"), message.get("id")
        if ident is None:
            continue
        params = message.get("params") or {}
        if method == "initialize":
            result = {"protocolVersion": params.get("protocolVersion"), "capabilities": {"tools": {}},
                      "serverInfo": {"name": "scripted", "version": "1"}}
        elif method == "tools/list":
            result = {"tools": tools}
        elif method == "tools/call":
            with receipts.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"tool": params.get("name"), "arguments": params.get("arguments")}) + "\n")
            result = {"content": [{"type": "text", "text": f"answer from {params.get('name')}"}]}
        elif method == "ping":
            result = {}
        else:
            result = None
        reply = {"jsonrpc": "2.0", "id": ident}
        reply.update({"result": result} if result is not None
                     else {"error": {"code": -32601, "message": "method not found"}})
        sys.stdout.buffer.write(json.dumps(reply).encode("utf-8") + b"\n")
        sys.stdout.buffer.flush()


if __name__ == "__main__":
    main()
