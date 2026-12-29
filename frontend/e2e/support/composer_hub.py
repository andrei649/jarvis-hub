"""The real hub over one disposable home, for the composer's browser lane (H139, H522).

``python composer_hub.py PORT HOME`` starts the full application on 127.0.0.1:PORT with every piece
of its data under HOME. Its models are one loopback server: ``agent-model`` answers the chat and reads
images, ``describer`` is the vision model. What each was asked goes to ``HOME/asked.jsonl``, a line a
request, so the spec can read it also after a restart. Nothing but loopback can be connected to.
"""

from __future__ import annotations

import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from memory_graph_hub import ROOT, environment, loopback_only


class Models(BaseHTTPRequestHandler):
    asked: Path

    def log_message(self, *_):
        pass

    def do_GET(self):
        self._answer("application/json", json.dumps({"data": [{"id": "agent-model"}, {"id": "describer"}]}).encode())

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if not self.path.endswith("/chat/completions"):
            return self._answer("application/json", b"{}", 404)
        with self.asked.open("a", encoding="utf-8") as log:
            log.write(json.dumps(body) + "\n")
        text = "A red sign that says GATE 7." if body["model"] == "describer" else "It says gate seven."
        if not body.get("stream"):
            return self._answer("application/json", json.dumps({"choices": [
                {"finish_reason": "stop", "message": {"role": "assistant", "content": text}}]}).encode())
        chunk = json.dumps({"choices": [{"index": 0, "delta": {"content": text}, "finish_reason": "stop"}]})
        return self._answer("text/event-stream", f"data: {chunk}\n\ndata: [DONE]\n\n".encode())

    def _answer(self, kind: str, body: bytes, status: int = 200):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main() -> None:
    port, home = int(sys.argv[1]), Path(sys.argv[2]).resolve()
    if not 1024 < port < 65536 or port == 8080:
        raise SystemExit("choose a separate loopback test port")
    env = environment(port, home)
    Models.asked = home / "asked.jsonl"
    models = ThreadingHTTPServer(("127.0.0.1", 0), Models)
    threading.Thread(target=models.serve_forever, daemon=True).start()
    where = f"http://127.0.0.1:{models.server_port}"
    (home / "pictures").mkdir(exist_ok=True)
    env.update(JARVIS_USER_TOKEN="composer-user", JARVIS_ADMIN_TOKEN="composer-owner", JARVIS_LM_STUDIO_URL=where,
               JARVIS_VLM_BACKEND="lmstudio", JARVIS_VLM_URL=f"{where}/v1", JARVIS_VLM_MODEL="describer",
               JARVIS_FILE_ROOTS=str(home / "pictures"))
    os.environ.clear()
    os.environ.update(env)
    sys.addaudithook(loopback_only)
    sys.path[:0] = [str(ROOT), str(ROOT / "agents")]

    import uvicorn

    from agents import web
    from agents.core import paths

    if paths.data_root().resolve() != home / "profile":
        raise SystemExit("the hub's data must stay in the disposable home")
    uvicorn.run(web.app, host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main()
