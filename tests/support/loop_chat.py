"""A messenger on loopback for the channel package in ``tests/fixtures/extensions/loopchat`` (H091).

Nothing of the hub is replaced to reach it: the test names this server as the hub's HTTPS proxy and
trusts the certificate it shows for :data:`HOST`, as ``telegram_sink`` does for Telegram.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl

from tests.support import telegram_sink

HOST = "api.loopchat.test"
KEY = "loop-key-" + "4471-walnut-harbour"
OTHER_KEY = "loop-key-" + "9902-copper-lantern"


class _Handler(telegram_sink._Handler):
    def do_GET(self) -> None:
        path, _, query = self.path.partition("?")
        self._loop("GET", path, dict(parse_qsl(query)))

    def do_POST(self) -> None:
        self._loop("POST", self.path, json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}"))

    def _loop(self, method: str, path: str, body: dict) -> None:
        chat = self.server.sink
        chat.requests.append((self.host, method, path, body, self.headers.get("Authorization")))
        if self.host != HOST:
            self.send_error(404)
        elif self.headers.get("Authorization") != f"Bearer {chat.key}":
            self._answer(401, {"ok": False})
        elif chat.broken and path in chat.broken:
            self._answer(chat.broken[path], {"ok": False})
        elif path == "/v1/updates":
            if chat.moves_to:
                self.send_response(302)
                self.send_header("Location", chat.moves_to)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            after = int(body.get("after") or 0)
            self._answer(200, {"updates": [row for row in list(chat.said) if row["n"] > after][:20], **chat.padding})
        elif path == "/v1/messages":
            if body["chat"] in chat.gone:
                self._answer(200, {"ok": False})
                return
            if len(body["text"]) > chat.longest:
                self._answer(413, {"ok": False})
                return
            chat.received.append((body["chat"], body["text"]))
            self._answer(200, {"ok": True})
        else:
            self.send_error(404)


class LoopChat(telegram_sink.TelegramSink):
    def __init__(self, folder: Path) -> None:
        super().__init__(folder, also=HOST)
        self._server.RequestHandlerClass = _Handler
        self.key = KEY
        #: ``(host, method, path, body or query, Authorization)`` of every request that arrived.
        self.requests: list[tuple[str, str, str, dict, str | None]] = []
        self.said: list[dict[str, Any]] = []
        #: ``(chat, text)`` of every message the hub sent and this server took.
        self.received: list[tuple[str, str]] = []
        self.gone: set[str] = set()
        self.broken: dict[str, int] = {}
        self.longest = 10_000
        self.moves_to = ""
        self.padding: dict[str, str] = {}

    @property
    def proxy(self) -> str:
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    @property
    def certificate(self) -> str:
        return str(self._certificate)

    def write(self, person: str, text: str, *, chat: str | None = None, private: bool = True) -> None:
        self.said.append({"n": len(self.said) + 1, "chat": chat or f"chat-{person}", "from": person, "text": text,
                          "private": private})

    def to(self, person: str) -> list[str]:
        return [text for chat, text in list(self.received) if chat == f"chat-{person}"]

    def polls(self) -> int:
        return sum(1 for row in list(self.requests) if row[2] == "/v1/updates")
