"""A real hub app, a real loopback MCP endpoint and the CLI over both, for H029/H150/H205.

``HttpMCP`` listens on 127.0.0.1; ``mode`` picks how it answers. ``Hub`` drives the real
routes of ``agents.web`` on one event loop (a stdio child must outlive its request) without
starting the hub's own services. ``cli`` runs ``nerva`` against those routes.
"""
from __future__ import annotations

import contextlib
import io
import json
import shlex
import sys
import threading
import time
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

FAKE_STDIO = Path(__file__).resolve().parent / "fixtures" / "mcp_fake_server.py"
TOKEN = "mcp-manage-admin"
HDR = {"X-Admin-Token": TOKEN}

READ = {"name": "look", "description": "reads one row", "inputSchema": {"type": "object"},
        "annotations": {"readOnlyHint": True}}
SEND = {"name": "send", "description": "sends one line",
        "inputSchema": {"type": "object", "properties": {"line": {"type": "string"}}}}


class HttpMCP:
    """``mode``: ok | http:<status> | html | refuse | list_error | old_version. ``need`` is the
    exact Authorization value it accepts; every value it was sent is in ``auths``."""

    def __init__(self, mode: str = "ok", need: str | None = None, tools=None, port: int = 0):
        self.mode, self.need = mode, need
        self.tools = list(tools if tools is not None else [READ, SEND])
        self.calls: list[dict] = []
        self.auths: list[str] = []
        self.headers: list[dict] = []
        self.initialized = 0
        self.refusal = ""
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                return

            def _reply(self, status, body=b"", kind="application/json", **headers):
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(body)))
                for key, value in headers.items():
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(body)

            def do_DELETE(self):  # noqa: N802
                self._reply(200)

            def do_POST(self):  # noqa: N802
                raw = self.rfile.read(int(self.headers.get("content-length") or 0))
                auth = self.headers.get("authorization") or ""
                outer.auths.append(auth)
                outer.headers.append({k.lower(): v for k, v in self.headers.items()})
                if outer.need is not None and auth != outer.need:
                    return self._reply(401)
                if outer.mode.startswith("http:"):
                    return self._reply(int(outer.mode[5:]), Location="http://127.0.0.1:9/elsewhere")
                if outer.mode == "html":
                    return self._reply(200, b"<html>hello</html>", "text/html")
                msg = json.loads(raw or b"{}")
                if "id" not in msg:
                    return self._reply(202)
                out = outer.answer(msg)
                return self._reply(200, json.dumps({"jsonrpc": "2.0", "id": msg["id"], **out}).encode())

        self._httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self._httpd.daemon_threads = True
        self.port = self._httpd.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}/mcp"
        self._thread = threading.Thread(target=self._httpd.serve_forever, args=(0.05,), daemon=True)
        self._thread.start()

    def answer(self, msg: dict) -> dict:
        method = msg.get("method")
        if method == "initialize":
            if self.mode == "refuse":
                return {"error": {"code": -32000, "message": self.refusal or f"bad key {self.need or ''}".strip()}}
            self.initialized += 1
            version = "1999-01-01" if self.mode == "old_version" else "2025-06-18"
            return {"result": {"protocolVersion": version, "capabilities": {"tools": {}},
                               "serverInfo": {"name": "loop", "version": "1"}}}
        if method == "tools/list":
            if self.mode == "list_error":
                return {"error": {"code": -32603, "message": "no list"}}
            return {"result": {"tools": self.tools}}
        if method == "tools/call":
            self.calls.append(msg["params"])
            return {"result": {"content": [{"type": "text", "text": "done"}]}}
        return {"result": {}}

    def close(self):
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(5)


class Intents:
    def __init__(self):
        self.rows: list[dict] = []

    def record(self, **kw):
        self.rows.append(kw)


class Hub:
    def __init__(self, client, orch, saved, web):
        self.client, self.orch, self.saved, self.web = client, orch, saved, web

    @property
    def mcp(self):
        return self.orch.mcp

    def call(self, method: str, path: str = "", body=None, *, status: int | None = 200, headers=None):
        if (method, path) == ("POST", "") and body:
            # These tests are about a saved server; test_h549_mcp_reviewed_install.py saves one
            # the way the owner does.
            body = {"unchecked": True, **body}
        r = self.client.request(method, "/api/admin/mcp" + path, json=body,
                                headers=HDR if headers is None else headers)
        assert status is None or r.status_code == status, (r.status_code, r.text)
        return r.json()

    def row(self, name: str) -> dict:
        return next(r for r in self.call("GET")["servers"] if r["name"] == name)

    def run(self, fn, *args):
        """Run an async callable on the hub's own loop."""
        return self.client.portal.call(fn, *args)

    def restart(self):
        """The saved list read back into a new manager, as the next boot does."""
        from agents.core.mcp.client import MCPManager

        self.run(self.orch.mcp.close_all)
        self.orch.mcp = MCPManager()
        self.orch.mcp.load_from_config(json.loads(json.dumps(self.saved[-1])))


@contextlib.contextmanager
def hub_app(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient

    from agents import web
    from agents.core.mcp import oauth_client
    from agents.core.mcp.client import MCPManager
    from agents.core.resilience import _circuit_breakers

    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("JARVIS_MCP_HTTP_CLIENT", "1")
    monkeypatch.setattr("agents.core.estop.is_engaged", lambda: False)
    orch = SimpleNamespace(mcp=MCPManager(), intent_log=Intents(), audit=None)
    saved: list = []
    monkeypatch.setattr(web, "ADMIN_TOKEN", TOKEN)
    monkeypatch.setattr(web, "orch", orch)
    monkeypatch.setattr(web, "_save_mcp_config", lambda: saved.append(orch.mcp.to_config()))

    @contextlib.asynccontextmanager
    async def quiet(_app):
        yield

    monkeypatch.setattr(web.app.router, "lifespan_context", quiet)
    oauth_client.reset_for_tests()
    before = set(_circuit_breakers)
    with TestClient(web.app) as client:
        hub = Hub(client, orch, saved, web)
        try:
            yield hub
        finally:
            client.portal.call(orch.mcp.close_all)
    for key in set(_circuit_breakers) - before:
        _circuit_breakers.pop(key, None)
    oauth_client.reset_for_tests()


def store_refuses(monkeypatch, *, after: int = 0):
    """Every write of the hub's secret store fails (after the first *after*), as on a full disk."""
    from agents.core.secrets import SecretStore

    real, writes = SecretStore._flush, []

    def flush(self):
        writes.append(1)
        if len(writes) > after:
            raise OSError(28, "No space left on device")
        real(self)

    monkeypatch.setattr(SecretStore, "_flush", flush)


def reopen_store():
    """The next hub start: the secrets come from the file, not from this process's memory."""
    from agents.core.mcp import catalog

    catalog._STORES.clear()


def stdio(*args: str, code: str | None = None) -> str:
    """A command line for the stdio fake, or for a one-line Python program."""
    if code is not None:
        return shlex.join([sys.executable, "-c", code])
    return shlex.join([sys.executable, str(FAKE_STDIO), *(args or ("tools",))])


def script(tmp_path, name: str, text: str) -> str:
    """A command line for a small server written for one test."""
    path = tmp_path / name
    path.write_text(text, encoding="utf-8", newline="")
    return shlex.join([sys.executable, str(path)])


def wait_for(check, seconds: float = 5.0):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        if check():
            return True
        time.sleep(0.02)
    return False


class _Forward:
    """The CLI's hub client, answered by the real routes."""

    def __init__(self, hub):
        self.hub, self.sent = hub, []

    def request(self, method, path, body=None, **kw):
        from agents.cli.client import HubError, _error_details

        self.sent.append((method, path, body))
        r = self.hub.client.request(method, path, json=body, headers=HDR)
        if r.status_code >= 400:
            # Read as the real client reads an error reply.
            reason, _, _, code, message, _ = _error_details(
                urllib.error.HTTPError(path, r.status_code, "error", None, io.BytesIO(r.content)))
            raise HubError(r.status_code, reason, code=code, message=message)
        return r.json()

    def get(self, path, **kw):
        return self.request("GET", path)

    def post(self, path, body=None, **kw):
        return self.request("POST", path, body if body is not None else {})


def cli(hub, *argv: str, stdin: str = ""):
    """``(exit code, output, errors)`` of ``nerva mcp <argv>``."""
    from agents.cli.nerva import Context, main

    out, err = io.StringIO(), io.StringIO()
    ctx = Context(environ={}, out=out, err=err, inp=io.StringIO(stdin), client_factory=lambda env: _Forward(hub))
    return main(["mcp", *argv], context=ctx), out.getvalue(), err.getvalue()
