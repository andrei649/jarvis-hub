"""A model that looks at pictures, played on a loopback address, and the outside world its addresses live in
(H311, H519)."""
from __future__ import annotations

import base64
import functools
import io
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
from PIL import Image

MODEL = "played-looking-model"


def saved(image, kind="PNG", **options) -> bytes:
    out = io.BytesIO()
    image.save(out, format=kind, **options)
    return out.getvalue()


def opened(raw: bytes):
    image = Image.open(io.BytesIO(raw))
    image.load()
    return image


def data_uri(raw: bytes) -> str:
    return "data:image/png;base64," + base64.b64encode(raw).decode()


class LookingModel:
    """Keeps every request it gets and answers *says*."""

    def __init__(self):
        self.says, self.status, self.requests = "A red corner.", 200, []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                outer.requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                raw = json.dumps({"choices": [{"index": 0, "finish_reason": "stop", "message": {
                    "role": "assistant", "content": outer.says}}]}).encode()
                self.send_response(outer.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/v1"
        threading.Thread(target=self.httpd.serve_forever, args=(0.02,), daemon=True).start()

    def environment(self) -> dict[str, str]:
        return {"JARVIS_VLM_BACKEND": "custom", "JARVIS_VLM_URL": self.url, "JARVIS_VLM_MODEL": MODEL,
                "JARVIS_VLM_KEY": "", "JARVIS_VLM_PRESET": "", "JARVIS_ROLE_VISION_PROVIDER": "",
                "JARVIS_ROLE_VISION_MODEL": "", "JARVIS_ROLE_VISION_BASE_URL": ""}

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def asked(body: dict) -> tuple[list[str], list[bytes]]:
    """The words and the pictures of the person's part of one request."""
    parts = body["messages"][-1]["content"]
    return ([part["text"] for part in parts if part["type"] == "text"],
            [base64.b64decode(part["image_url"]["url"].partition(",")[2]) for part in parts if part["type"] == "image_url"])


def outside_world(monkeypatch, pages: dict[str, httpx.Response]) -> list[str]:
    """``https://pictures.example/...`` answers from *pages*; every other name keeps its real check. Returns
    what was read there."""
    from agents.core import http_client
    from agents.core.security.ssrf import resolve_and_validate

    read: list[str] = []

    def serve(request):
        read.append(request.url.path)
        return pages[request.url.path]

    def resolver(host, *, mode):
        return (["93.184.216.34"], None) if host == "pictures.example" else resolve_and_validate(host, mode=mode)

    monkeypatch.setattr(http_client, "PluginHTTPClient", functools.partial(
        http_client.PluginHTTPClient, resolver=resolver, transport_factory=lambda target: httpx.MockTransport(serve)))
    return read
