"""A small Neo4j on this machine: ``POST /db/neo4j/tx/commit`` over two dicts (H432).

It understands the statements ``agents/core/memory/graph.py`` writes and refuses any other, as the
server refuses what it cannot parse. The statements of one request are one transaction: when one is
refused, none of them counts. ``off`` makes every request fail; ``written`` counts the statements that
changed something."""

from __future__ import annotations

import copy
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

_SETS = re.compile(r"(\w+): \$(\w+)")


class FakeNeo4j:
    def __init__(self):
        self.nodes: dict[str, dict] = {}                   # name -> {"labels": [...], "props": {...}}
        self.lines: dict[tuple[str, str, str], dict] = {}   # (source, relation, target) -> properties
        self.off = False
        self.written = 0
        self.requests = 0
        world = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
                world.requests += 1
                if world.off or self.path != "/db/neo4j/tx/commit":
                    self.send_error(503)
                    return
                data = json.dumps(world.commit(body["statements"])).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *_args):
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self._server.shutdown()
        self._server.server_close()

    def commit(self, statements):
        before = copy.deepcopy((self.nodes, self.lines, self.written))
        try:
            return {"results": [self.run(s["statement"], s.get("parameters") or {}) for s in statements], "errors": []}
        except ValueError as exc:
            self.nodes, self.lines, self.written = before
            return {"results": [], "errors": [{"code": "Neo.ClientError.Statement.SyntaxError", "message": str(exc)}]}

    def _node(self, name, label=None):
        if name not in self.nodes:
            self.nodes[name] = {"labels": [label] if label else [], "props": {"name": name}}
        return self.nodes[name]

    @staticmethod
    def _table(columns, rows):
        return {"columns": columns, "data": [{"row": row} for row in rows]}

    def _nodes(self, names):
        return self._table(["n", "labels"], [[self.nodes[n]["props"], self.nodes[n]["labels"]] for n in names])

    def run(self, said, p):
        if said == "RETURN 1":
            return self._table(["1"], [[1]])
        if said == "MATCH (n) DETACH DELETE n":
            self.nodes, self.lines, self.written = {}, {}, self.written + 1
            return self._table([], [])
        if said.startswith("MATCH (n) WHERE toLower("):
            word = p["keyword"].lower()
            return self._nodes([n for n, node in self.nodes.items()
                                if any(word in str(v).lower() for v in node["props"].values())][:50])
        if said == "MATCH (n) RETURN n, labels(n) AS labels LIMIT $limit":
            return self._nodes(list(self.nodes)[:p["limit"]])
        if said.startswith("MATCH (a)-[r]->(b) "):
            wanted = p.get("names")
            return self._table(["source", "relation", "target"], [
                list(line) for line in self.lines
                if wanted is None or (line[0] in wanted and line[2] in wanted)][:p["limit"]])
        if said.startswith("MATCH (n {name: $name}) RETURN n, labels(n)"):
            return self._nodes([p["name"]] if p["name"] in self.nodes else [])
        if said.startswith("MATCH (n {name: $name}) RETURN labels(n)"):
            node = self.nodes.get(p["name"])
            return self._table(["labels", "keys"], [[node["labels"], list(node["props"])]] if node else [])
        if found := re.match(r"MATCH \(n\)(-|<-)\[r\](->|-)\(m\) WHERE n\.name = \$name", said):
            out, back = found[2] == "->", found[1] == "<-"
            return self._table(["source", "relation", "target", "properties"], [
                [p["name"], relation, other, props]
                for (a, relation, b), props in self.lines.items()
                for near, other, ok in ((a, b, not back), (b, a, not out)) if ok and near == p["name"]])
        if found := re.match(r"MERGE \(n \{name: \$name\}\) ON CREATE SET n:(\w+) RETURN n$", said):
            self.written += p["name"] not in self.nodes
            return self._table(["n"], [[self._node(p["name"], found[1])["props"]]])
        if found := re.match(r"MERGE \(n:(\w+) \{name: \$name\}\) SET n \+= \{(.*)\} RETURN n$", said):
            node = self._node(p["name"], found[1])
            node["props"].update({key: p[value] for key, value in _SETS.findall(found[2])})
            self.written += 1
            return self._table(["n"], [[node["props"]]])
        if found := re.match(r"MATCH \(n \{name: \$name\}\) (.*)SET n \+= \{(.*)\} RETURN n$", said):
            node = self.nodes[p["name"]]
            for gone in re.findall(r"n\.`(\w+)`", found[1]):
                node["props"].pop(gone, None)
            for label in re.findall(r"SET n:`(\w+)`", found[1]):
                node["labels"] = [label]
            node["props"].update({key: p[value] for key, value in _SETS.findall(found[2])})
            self.written += 1
            return self._table(["n"], [[node["props"]]])
        if found := re.match(r"MERGE \(a \{name: \$source\}\) MERGE \(b \{name: \$target\}\) "
                             r"MERGE \(a\)-\[r:(\w+) \{\}\]->\(b\)(?: SET r \+= \{(.*)\})? RETURN a, r, b$", said):
            self._node(p["source"])
            self._node(p["target"])
            line = self.lines.setdefault((p["source"], found[1], p["target"]), {})
            line.update({key: p[value] for key, value in _SETS.findall(found[2] or "")})
            self.written += 1
            return self._table(["r"], [[line]])
        if found := re.match(r"MATCH \(a \{name: \$source\}\)-\[r:(\w+)\]->\(b \{name: \$target\}\) DELETE r", said):
            gone = self.lines.pop((p["source"], found[1], p["target"]), None) is not None
            self.written += gone
            return self._table(["deleted"], [[int(gone)]])
        if said.startswith("MATCH (n {name: $name}) DETACH DELETE n"):
            gone = self.nodes.pop(p["name"], None) is not None
            self.lines = {line: props for line, props in self.lines.items() if p["name"] not in (line[0], line[2])}
            self.written += gone
            return self._table(["deleted"], [[int(gone)]])
        raise ValueError(f"this stand-in does not know: {said}")
