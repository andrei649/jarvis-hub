"""A loopback service that wants a key, and a hub boundary in front of it (H035 / H493)."""

from __future__ import annotations

import base64
import json
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

from agents.core.autonomy import AutonomyPolicy
from agents.core.kernel.binding import make_action_kernel
from agents.core.security.credential_boundary import (
    RAW_SERVERS_SETTING,
    SETTING,
    STRICT_SETTING,
    CredentialBoundary,
)

#: No vendor's shape: only the hub knows this is a key.
REAL = "plain-service-value-93517"
NAME = "WEATHER_API_KEY"


class Service:
    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.redirect_to = ""
        self.echo = False


@contextmanager
def service():
    """The service: records each request, answers 200 only for the real key."""
    state = Service()

    class Handler(BaseHTTPRequestHandler):
        def _answer(self):
            length = int(self.headers.get("Content-Length") or 0)
            headers = {name.lower(): value for name, value in self.headers.items()}
            state.requests.append({"method": self.command, "path": self.path, "headers": headers,
                                   "body": self.rfile.read(length)})
            if state.redirect_to:
                self.send_response(302)
                self.send_header("Location", state.redirect_to)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            sent = headers.get("authorization", "")
            if sent.startswith("Basic "):
                sent = base64.b64decode(sent[6:]).decode()
            known = REAL in headers.get("x-api-key", "") or REAL in sent
            body = json.dumps({"known": known, **({"you_sent": headers} if state.echo else {})}).encode()
            self.send_response(200 if known else 401)
            self.send_header("Content-Type", "application/json")
            self.send_header("Set-Cookie", "session=abc")
            if state.echo:
                self.send_header("X-Echo", headers.get("x-api-key", ""))
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_POST = do_DELETE = _answer

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    state.url = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        yield state
    finally:
        server.shutdown()
        server.server_close()


def hub(**parts):
    """What the Action Kernel needs of the hub: its real default policy."""
    return SimpleNamespace(autonomy_policy=AutonomyPolicy(), **parts)


def boundary(bindings, *, values=None, strict=None, raw_servers=(), orch=None, clock=None, **kwargs):
    """The shipped boundary over the real kernel. *bindings* is read live, like the setting.
    *strict* None leaves the setting unset, so the shipped default answers."""
    values = {NAME: REAL} if values is None else values
    orch = orch if orch is not None else hub()
    settings = {SETTING: bindings, RAW_SERVERS_SETTING: list(raw_servers),
                **({} if strict is None else {STRICT_SETTING: strict})}
    if clock is not None:
        kwargs["clock"] = clock
    return CredentialBoundary(settings=lambda key, default: settings.get(key, default),
                              authorizer=lambda: make_action_kernel(orch),
                              environment=values.get, **kwargs)
