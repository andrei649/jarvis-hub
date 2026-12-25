"""A small Qdrant on this machine: the REST calls Nerva makes, over a dict of points (H045, H605).

``refuse`` holds the calls (``"POST /points/delete"``) that answer 500, ``asked`` every call in order,
and ``points`` what is stored, by collection and point id."""

from __future__ import annotations

import json
import math
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit


def _cosine(a, b):
    size = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(x * x for x in b))
    return sum(x * y for x, y in zip(a, b, strict=True)) / size if size else 0.0


class FakeQdrant:
    def __init__(self):
        self.sizes: dict[str, int] = {}
        self.points: dict[str, dict[str, dict]] = {}
        self.asked: list[str] = []
        self.refuse: set[str] = set()
        world = self

        class Handler(BaseHTTPRequestHandler):
            def _serve(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                parts = urlsplit(self.path).path.strip("/").split("/")      # collections/NAME[/points[/…]]
                name, rest = parts[1], "/" + "/".join(parts[2:])
                call = f"{self.command} {rest if rest != '/' else '/collection'}"
                world.asked.append(call)
                status, answer = (500, {"status": {"error": "refused"}}) if call in world.refuse else world.answer(
                    self.command, name, parts[2:], body)
                data = json.dumps(answer).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_PUT = do_POST = do_DELETE = _serve

            def log_message(self, *_args):
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.stop()

    def stop(self):
        self._server.shutdown()
        self._server.server_close()

    def records(self, name="jarvis_memory"):
        """What is stored, by the id Nerva gave it."""
        return {point["payload"]["_record_id"]: point for point in self.points.get(name, {}).values()}

    def answer(self, method, name, rest, body):
        if not rest:
            if method == "PUT":
                self.sizes[name], self.points[name] = body["vectors"]["size"], {}
                return 200, {"result": True}
            if name not in self.sizes:
                return 404, {"status": {"error": "Not found"}}
            if method == "DELETE":
                del self.sizes[name], self.points[name]
                return 200, {"result": True}
            return 200, {"result": {"status": "green", "points_count": len(self.points[name]), "config": {
                "params": {"vectors": {"size": self.sizes[name], "distance": "Cosine"}}}}}
        if name not in self.sizes:
            return 404, {"status": {"error": "Not found"}}
        points, what = self.points[name], rest[1] if len(rest) > 1 else ""
        chosen = [point for point in points.values() if all(
            point["payload"].get(rule["key"]) == rule["match"]["value"]
            for rule in (body.get("filter") or {}).get("must", []))]
        if method == "PUT":
            if any(len(point["vector"]) != self.sizes[name] for point in body["points"]):
                return 400, {"status": {"error": "Wrong input: Vector dimension error"}}
            points.update({point["id"]: point for point in body["points"]})
            return 200, {"result": {"operation_id": 1, "status": "completed"}}
        if method == "GET":
            return (200, {"result": points[what]}) if what in points else (404, {"status": {"error": "Not found"}})
        if what == "search":
            found = sorted(({"id": point["id"], "score": _cosine(body["vector"], point["vector"]),
                             "payload": point["payload"]} for point in chosen), key=lambda row: -row["score"])
            return 200, {"result": found[:body["limit"]]}
        if what == "count":
            return 200, {"result": {"count": len(chosen)}}
        if what == "scroll":
            return 200, {"result": {"points": chosen[:body["limit"]], "next_page_offset": None}}
        if what == "delete":
            for gone in body.get("points") or [point["id"] for point in chosen]:
                points.pop(gone, None)
            return 200, {"result": {"operation_id": 2, "status": "completed"}}
        return 404, {"status": {"error": "no such call"}}
