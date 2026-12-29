"""A small Nous Portal on loopback: device sign-in, renewal, an account's model list, chat completions
(whole or streamed, with cached tokens) and the end of a sign-in. It keeps every request it got.

``portal.busy`` answers 503 to renewals, ``portal.revoked`` refuses them, ``portal.names_revocation`` is
whether its metadata names a way to end a sign-in, ``portal.hold`` is waited for in the middle of the
next streamed answer (``portal.held`` keeps whether it came), and ``portal.together`` makes the requests that are
turned down wait for each other. ``/v2/search`` and ``/v2/scrape`` are its tool gateway, which answers with
``portal.tool`` (a status, or the body of a 200); ``/search`` is a search service of the owner's own, beside it.
``portal.refuses`` is the status and message of the next completion, in which {access} stands for the sign-in sent.
"""
from __future__ import annotations

import base64
import json
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs

CLIENT_ID = "client-of-this-test"
MODEL = "vendor/careful-1"
FREE = "vendor/small:free"
DEAR = "vendor/huge-9"
UNPRICED = "vendor/claude-sonnet-4-5-odd"      #: its family has a price at another provider
USAGE = {"prompt_tokens": 1000, "completion_tokens": 10, "total_tokens": 1010,
         "prompt_tokens_details": {"cached_tokens": 600}}
#: 400 fresh and 600 repeated tokens in, 10 out, at the prices below.
COST = (400 * 2.0 + 600 * 0.2 + 10 * 8.0) / 1e6


def jwt(serial: int, *, lifetime: float = 3600.0, subject: str = "account-one") -> str:
    def part(value: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(value).encode()).rstrip(b"=").decode()

    return ".".join((part({"alg": "RS256", "typ": "JWT"}),
                     part({"sub": subject, "scope": "inference:invoke", "exp": int(time.time() + lifetime), "n": serial}),
                     "c2lnbmF0dXJl"))


def _model(name: str, paid_in: str, paid_out: str, cached: str | None = None, **more: Any) -> dict:
    pricing = {"prompt": paid_in, "completion": paid_out, **({"input_cache_read": cached} if cached else {})}
    return {"id": name, "name": name.title(), "context_length": 128_000, "pricing": pricing,
            "architecture": {"output_modalities": ["text"]}, **more}


@dataclass
class Seen:
    method: str
    path: str
    headers: dict[str, str]
    body: Any


@dataclass
class FakeNousPortal:
    seen: list[Seen] = field(default_factory=list)
    lifetime: float = 3600.0
    subject: str = "account-one"
    approved: bool = True
    busy: bool = False
    revoked: bool = False
    names_revocation: bool = True
    refuse_answers: int = 0          #: how many completions are turned down with 401
    says: str = "the answer of the portal"
    call: tuple[str, dict] | None = None      #: the next answer asks for this tool instead
    after_call: Any = None                    #: run before that answer ends
    hold: threading.Event | None = None
    held: list[bool] = field(default_factory=list)
    together: threading.Barrier | None = None
    tool: int | dict | None = None
    refuses: tuple[int, str] | None = None
    ended: list[str] = field(default_factory=list)
    live: set[str] = field(default_factory=set)
    serial: int = 0

    def __enter__(self) -> FakeNousPortal:
        portal = self

        class Handler(_Handler):
            fake = portal

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self._server.server_port}"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc: object) -> None:
        if self.hold is not None:
            self.hold.set()
        self._server.shutdown()
        self._server.server_close()

    def tokens(self) -> dict[str, Any]:
        self.serial += 1
        access = jwt(self.serial, lifetime=self.lifetime, subject=self.subject)
        self.live.add(access)
        return {"access_token": access, "refresh_token": f"renew-{self.serial}", "token_type": "Bearer",
                "expires_in": int(self.lifetime), "scope": "inference:invoke"}

    def asked(self, path: str) -> list[Seen]:
        return [row for row in self.seen if row.path == path]

    @property
    def answers(self) -> list[Seen]:
        return self.asked("/v1/chat/completions")

    @property
    def renewals(self) -> list[Seen]:
        return [row for row in self.asked("/api/oauth/token") if row.body.get("grant_type") == ["refresh_token"]]


class _Handler(BaseHTTPRequestHandler):
    fake: FakeNousPortal
    protocol_version = "HTTP/1.1"

    def log_message(self, *args: object) -> None:
        pass

    def _send(self, status: int, value: Any) -> None:
        body = json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _known(self) -> bool:
        return self.headers.get("Authorization", "").removeprefix("Bearer ") in self.fake.live

    def do_GET(self) -> None:
        fake = self.fake
        fake.seen.append(Seen("GET", self.path, dict(self.headers), None))
        if self.path == "/.well-known/oauth-authorization-server":
            self._send(200, {"issuer": fake.url, "token_endpoint": fake.url + "/api/oauth/token",
                             **({"revocation_endpoint": fake.url + "/api/oauth/revoke"} if fake.names_revocation else {})})
        elif self.path.startswith("/search?"):
            self._send(200, {"results": [{"title": "own", "url": "https://own.example/", "content": "of the owner's service"}]})
        elif not self._known():
            self._send(401, {"error": "invalid_token"})
        elif self.path == "/v1/models":
            self._send(200, {"data": [
                _model(MODEL, "0.000002", "0.000008", "0.0000002"), _model(FREE, "0", "0"),
                _model(DEAR, "0.00005", "0.0004"), _model(UNPRICED, "0", "0"),
                _model("vendor/painter", "0.000001", "0.000001", architecture={"output_modalities": ["image"]}),
                {"id": "bad name\u001b[31m"}, "nonsense"]})
        else:
            self._send(200, {"paid_service_access": {"allowed": True}})

    def do_POST(self) -> None:
        fake = self.fake
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        form = self.headers.get("Content-Type", "").startswith("application/x-www-form-urlencoded")
        body = parse_qs(raw.decode()) if form else json.loads(raw)
        fake.seen.append(Seen("POST", self.path, dict(self.headers), body))
        if self.path == "/api/oauth/device/code":
            page = fake.url + "/device"
            self._send(200, {"device_code": "private-device-code", "user_code": "WXYZ-1234", "verification_uri": page,
                             "verification_uri_complete": page + "?user_code=WXYZ-1234", "expires_in": 600, "interval": 1})
        elif self.path == "/api/oauth/token":
            self._token(body)
        elif self.path == "/api/oauth/revoke":
            fake.ended += body["token"]
            fake.live.clear()
            self._send(200, {})
        elif self.path in ("/v2/search", "/v2/scrape"):
            self._tool(body)
        else:
            self._answer(body)

    def _tool(self, body: dict) -> None:
        said = self.fake.tool
        if not self._known():
            self._send(401, {"error": "invalid_token"})
        elif isinstance(said, int):
            self._send(said, {"error": f"no, {self.headers['Authorization']}"})
        elif said is not None:
            self._send(200, said)
        elif self.path == "/v2/search":
            self._send(200, {"success": True, "data": {"web": [
                {"url": "https://found.example/a", "title": "found", "description": f"about {body['query']}"},
                {"url": "javascript:alert(1)", "title": "no address"}, "nonsense"]}})
        else:
            self._send(200, {"success": True, "data": {"markdown": "# The page\n\nIts text.", "metadata": {
                "title": "The page", "sourceURL": body["url"], "statusCode": 200, "publishedTime": "2026-03-14"}}})

    def _token(self, body: dict) -> None:
        fake = self.fake
        if body["grant_type"] != ["refresh_token"]:
            self._send(*((200, fake.tokens()) if fake.approved else (400, {"error": "authorization_pending"})))
        elif fake.busy:
            self._send(503, {})
        elif fake.revoked or self.headers.get("x-nous-refresh-token") != f"renew-{fake.serial}":
            self._send(400, {"error": "invalid_grant"})
        else:
            self._send(200, fake.tokens())

    def _answer(self, body: dict) -> None:
        fake = self.fake
        if fake.refuses is not None:
            (status, words), fake.refuses = fake.refuses, None
            self._send(status, {"error": {"message": words.format(access=self.headers["Authorization"])}})
            return
        if fake.refuse_answers or not self._known():
            fake.refuse_answers = max(0, fake.refuse_answers - 1)
            if fake.together is not None:
                fake.together.wait(10)
            self._send(401, {"error": {"message": "expired"}})
            return
        if fake.call is not None:
            (name, arguments), fake.call = fake.call, None
            message = {"role": "assistant", "content": "", "tool_calls": [{"id": "call-1", "type": "function", "index": 0,
                       "function": {"name": name, "arguments": json.dumps(arguments)}}]}
            fake.after_call()
            if body.get("stream"):
                self._begin()
                self._event({"choices": [{"index": 0, "delta": message, "finish_reason": "tool_calls"}]})
                self._end()
            else:
                self._send(200, {"model": body["model"], "usage": USAGE,
                                 "choices": [{"finish_reason": "tool_calls", "message": message}]})
            return
        if not body.get("stream"):
            self._send(200, {"model": body["model"], "usage": USAGE, "choices": [
                {"finish_reason": "stop", "message": {"role": "assistant", "content": fake.says}}]})
            return
        self._begin()
        words = fake.says.split(" ")
        for number, word in enumerate(words):
            piece = word if number == 0 else " " + word
            self._event({"choices": [{"index": 0, "delta": {"content": piece}, "finish_reason": None}]})
            # Nerva keeps back the last few characters it got, so the wait comes some words later.
            if number == len(words) // 2 and fake.hold is not None:
                hold, fake.hold = fake.hold, None
                fake.held.append(hold.wait(10))
        self._event({"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]})
        self._end()

    def _begin(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()

    def _end(self) -> None:
        self._event({"choices": [], "usage": USAGE})
        self.wfile.write(b"data: [DONE]\n\n")
        self.close_connection = True

    def _event(self, value: dict) -> None:
        self.wfile.write(f"data: {json.dumps(value)}\n\n".encode())
        self.wfile.flush()
