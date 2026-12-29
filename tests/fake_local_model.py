"""A loopback model server, LM Studio's dialect or Ollama's, for the local live contracts."""
from __future__ import annotations

import contextlib
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace


@contextlib.contextmanager
def fake_local_model(*, model: str = "synthetic-model", reply: str = "ready", status: int = 200,
                     ollama: bool = False, others: tuple[str, ...] = ()):
    """Yield ``url`` and the ``requests`` the server saw, as ``(path, body)`` pairs. *reply* may be
    a function of the request's body. In LM Studio's dialect it may also be a whole choice (a dict)
    or an HTTP status (an int). *others* are models that Ollama lists before *model*."""
    seen: list[tuple[str, dict]] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            return

        def _answer(self, code, body, kind="application/json"):
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            seen.append((self.path, {}))
            if ollama and self.path == "/api/tags":
                return self._answer(200, json.dumps({"models": [{"name": name} for name in (*others, model)]}).encode())
            if ollama or self.path != "/v1/models":
                return self._answer(404, b"{}")
            return self._answer(200, json.dumps({"data": [{"id": model}] if model else []}).encode())

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            seen.append((self.path, body))
            if status != 200:
                return self._answer(status, b'{"error": "synthetic failure"}')
            said_now = reply(body) if callable(reply) else reply
            if isinstance(said_now, int):
                return self._answer(said_now, b'{"error": "synthetic failure"}')
            if ollama:
                said = {"message": {"content": said_now}} if self.path == "/api/chat" else {"response": said_now}
                return self._answer(200, json.dumps({
                    **said, "done": True, "prompt_eval_count": 7, "eval_count": 2}).encode())
            usage = {"prompt_tokens": 7, "completion_tokens": 2, "total_tokens": 9}
            if body.get("stream"):
                parts = [{"choices": [{"index": 0, "delta": {"content": said_now}, "finish_reason": None}]},
                         {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}], "usage": usage}]
                lines = "".join(f"data: {json.dumps(part)}\n\n" for part in parts) + "data: [DONE]\n\n"
                return self._answer(200, lines.encode(), "text/event-stream")
            return self._answer(200, json.dumps({
                "model": model, "usage": usage,
                "choices": [said_now if isinstance(said_now, dict) else
                            {"index": 0, "finish_reason": "stop",
                             "message": {"role": "assistant", "content": said_now}}]}).encode())

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield SimpleNamespace(url=f"http://127.0.0.1:{server.server_port}", requests=seen)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def closed_local_url() -> str:
    """A loopback address nothing listens on."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return f"http://127.0.0.1:{probe.getsockname()[1]}"
