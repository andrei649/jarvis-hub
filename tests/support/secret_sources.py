"""Loopback stand-ins for the H254/H271/H494 tests: a KV version 2 vault, an
OpenAI-compatible model provider and Telegram's Bot API. Nothing here leaves the machine."""

from __future__ import annotations

import io
import json
import threading
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VAULT_TOKEN = "hvs.synthetic-vault-token-0001"


class FakeVault:
    """``/v1/<mount>/data/<path>`` as Vault answers it: values by version, deletions that
    answer 404 with metadata, a token that can be refused, an outage."""

    def __init__(self):
        self.docs: dict[str, dict] = {}
        self.token = VAULT_TOKEN
        self.down = False
        self.open = threading.Event()        # cleared: every request hangs until it is set
        self.open.set()
        self.asked: list[str] = []

    def put(self, path: str, **fields) -> None:
        old = self.docs.get(path, {"version": 0})
        self.docs[path] = {"version": old["version"] + 1, "data": fields, "deletion_time": "", "destroyed": False}

    def end(self, path: str, at: float) -> None:
        """The version is deleted at *at* (epoch), as ``delete_version_after`` does it."""
        self.docs[path]["deletion_time"] = datetime.fromtimestamp(at, UTC).isoformat().replace("+00:00", "Z")

    def answer(self, path: str, headers) -> tuple[int, dict]:
        self.asked.append(path)
        self.open.wait(30)
        if self.down:
            return 503, {"errors": ["sealed"]}
        if headers.get("X-Vault-Token") != self.token:
            return 403, {"errors": ["permission denied"]}
        doc = self.docs.get(path.removeprefix("/v1/").replace("/data/", "/", 1))
        if doc is None:
            return 404, {"errors": []}
        meta = {key: doc[key] for key in ("version", "deletion_time", "destroyed")}
        ended = doc["destroyed"] or (doc["deletion_time"] and datetime.fromisoformat(
            doc["deletion_time"].replace("Z", "+00:00")).timestamp() <= time.time())
        return (404 if ended else 200), {"data": {"data": None if ended else doc["data"], "metadata": meta}}


class FakeProvider:
    """Accepts one bearer key at a time and records every key that reached it."""

    def __init__(self, key: str):
        self.key = key
        self.seen: list[str] = []

    def answer(self, path: str, headers) -> tuple[int, dict]:
        given = headers.get("Authorization", "").removeprefix("Bearer ")
        if given:                            # the key probe also asks once without one
            self.seen.append(given)
        if given != self.key:
            return 401, {"error": {"message": "bad key"}}
        if path.endswith("/chat/completions"):
            return 200, {"choices": [{"message": {"content": "hello"}, "finish_reason": "stop"}]}
        return 200, {"data": [{"id": "synthetic/model"}]}


@contextmanager
def served(peer):
    """*peer* on a loopback port; yields its base URL."""
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            status, body = peer.answer(self.path, self.headers)
            raw = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        do_POST = do_GET

        def log_message(self, *_args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            worker.join()


class TelegramApi:
    """The Bot API behind the channel's own client: its request hook still runs, only the
    connection is replaced. ``seen`` holds the token of every request that got through."""

    def __init__(self, monkeypatch, *tokens: str):
        import httpx

        from agents.core.channels import telegram

        self.good, self.seen = set(tokens), []
        self.slow = 0.0                      # how long getMe takes to answer
        api = self

        class Client(httpx.AsyncClient):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **{**kwargs, "transport": httpx.MockTransport(api._answer)})

        class Httpx:
            AsyncClient = Client

            def __getattr__(self, name):
                return getattr(httpx, name)

        monkeypatch.setattr(telegram, "httpx", Httpx())

    async def _answer(self, request):
        import asyncio

        import httpx

        token, _, method = request.url.path.removeprefix("/bot").partition("/")
        self.seen.append(token)
        if token not in self.good:
            return httpx.Response(401, json={"ok": False, "error_code": 401, "description": "Unauthorized"})
        if method == "getMe" and self.slow:
            await asyncio.sleep(self.slow)
        if method == "getMe":
            return httpx.Response(200, json={"ok": True, "result": {"id": 1, "is_bot": True, "username": "synthetic_bot"}})
        if method == "getUpdates":
            await asyncio.sleep(0.05)
        return httpx.Response(200, json={"ok": True, "result": [] if method == "getUpdates" else True})


_PARSER: list = []


def nerva(*argv: str, typed: str = "") -> tuple[int, str]:
    """Run ``nerva secrets …`` as the owner types it; the exit code and everything shown. The
    command line's parser (every ``nerva`` verb) is built once per process: it holds no state."""
    import os
    from unittest import mock

    from agents.cli import nerva as cli

    if not _PARSER:
        _PARSER.append(cli.build_parser())
    out = io.StringIO()
    with mock.patch.object(cli, "build_parser", lambda: _PARSER[0]):
        code = cli.main(["secrets", *argv],
                        context=cli.Context(environ=dict(os.environ), out=out, err=out, inp=io.StringIO(typed)))
    return code, out.getvalue()


def until(check, seconds: float = 20.0):
    """The first true answer of *check*; the last one when time is up."""
    end = time.monotonic() + seconds
    while not (answer := check()) and time.monotonic() < end:
        time.sleep(0.05)
    return answer
