"""The Bot API on loopback, with a file of its own for each chat it is asked to send to.

The hub's Telegram channel speaks only to ``https://api.telegram.org``, and nothing in it is replaced:
its profile names this server as the HTTPS proxy and trusts the certificate this server shows for
that one host. What arrives is what the hub really puts on the wire. A tunnel to any other host is
refused and written down in ``refused_hosts``, except for the word list that counts tokens: a hub whose
machine has none yet asks for it once, and counts in another way without it.

::

    with TelegramSink(tmp_path) as sink:
        gone = sink.chat(1002, answer="refuse")
        env_file.write_text(sink.settings(token="1:rehearsal"))   # and start the hub
        assert gone.lines() == ["refuse Hello"]

Each chat answers one of three ways, after it has written the text down: ``accept`` (a message
number), ``refuse`` (403, the bot was blocked) or ``drop`` (the connection ends without an answer).
With ``hold`` set it waits for :meth:`Chat.release` between the two: the hub is then in the middle
of that send. :meth:`TelegramSink.say` is a person writing to the bot from a chat of their own.

A second host can be answered beside it (``also="openrouter.ai"``): every request to it is written down in
``others`` with its path and its ``Authorization``, and answered with an empty list.
"""

from __future__ import annotations

import datetime
import json
import ssl
import threading
from contextlib import suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

HOST = "api.telegram.org"
#: A send that is held ends by itself after this long, so a test that fails does not hang.
HOLD_SECONDS = 120.0


class Chat:
    """One destination: how it answers, and the file of what it was sent."""

    def __init__(self, file: Path, answer: str) -> None:
        self.file = file
        self.answer = answer
        self.hold = False
        self._written = threading.Event()
        self._released = threading.Event()
        file.touch()

    def lines(self) -> list[str]:
        """``<answer> <text>`` for every message, in the order they came."""
        return self.file.read_text(encoding="utf-8").splitlines()

    def wait(self, seconds: float) -> bool:
        """Whether a text was written down within *seconds*."""
        return self._written.wait(seconds)

    def release(self) -> None:
        self._released.set()

    def take(self, text: str) -> str:
        answer = self.answer
        with self.file.open("a", encoding="utf-8", newline="\n") as file:
            file.write(f"{answer} {text!r}\n" if "\n" in text else f"{answer} {text}\n")
        self._written.set()
        if self.hold:
            self._released.wait(HOLD_SECONDS)
        return answer


WORD_LIST = "openaipublic.blob.core.windows.net"


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: _Server

    def log_message(self, fmt: str, *args: Any) -> None:
        """Silent."""

    def do_CONNECT(self) -> None:
        sink = self.server.sink
        self.host = self.path.removesuffix(":443")
        if self.host not in sink.hosts:
            if self.host != WORD_LIST:
                sink.refused_hosts.append(self.path)
            self.send_error(403)
            return
        self.send_response(200)
        self.end_headers()
        self.connection = sink.tls.wrap_socket(self.connection, server_side=True)
        self.rfile = self.connection.makefile("rb", self.rbufsize)
        self.wfile = self.connection.makefile("wb", 0)
        self.close_connection = False

    def do_POST(self) -> None:
        data = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        method = self.path.split("?", 1)[0].rsplit("/", 1)[-1]
        self._method(method, json.loads(data) if data else {})

    def do_GET(self) -> None:
        path, _, query = self.path.partition("?")
        if self.host != HOST:
            self.server.sink.others.append((path, self.headers.get("Authorization")))
            self._answer(200, {"data": []})
            return
        self._method(path.rsplit("/", 1)[-1], dict(parse_qsl(query)))

    def _method(self, method: str, body: dict) -> None:
        sink = self.server.sink
        if method == "getUpdates":
            self._answer(200, {"ok": True, "result": sink.updates(int(body.get("offset") or 0))})
        elif method == "getMe":
            self._answer(200, {"ok": True, "result": {"id": 1, "is_bot": True, "username": "rehearsal_bot"}})
        elif method == "sendMessage":
            chat = sink.chats.get(int(body["chat_id"]))
            answer = chat.take(str(body["text"])) if chat else "refuse"
            if chat is None:
                sink.strays.append(body)
            if answer == "drop":
                self.close_connection = True
            elif answer == "refuse":
                self._answer(403, {"ok": False, "error_code": 403, "description": "Forbidden: bot was blocked by the user"})
            else:
                self._answer(200, {"ok": True, "result": {"message_id": sink.next_number()}})
        else:
            self._answer(200, {"ok": True, "result": True})

    def _answer(self, status: int, data: dict) -> None:
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        self.wfile.flush()

    def handle(self) -> None:
        with suppress(OSError):   # the hub was killed, or closed the connection
            super().handle()

    def finish(self) -> None:
        with suppress(OSError):
            super().finish()
        with suppress(OSError):   # after the tunnel opened this is the TLS socket, not the server's
            self.connection.close()


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False
    request_queue_size = 64

    def __init__(self, sink: TelegramSink) -> None:
        self.sink = sink
        super().__init__(("127.0.0.1", 0), _Handler)


class TelegramSink:
    def __init__(self, folder: Path, *, also: str = "") -> None:
        self.folder = folder
        self.hosts = [HOST, also] if also else [HOST]
        #: ``(path, Authorization)`` of every request to the second host.
        self.others: list[tuple[str, str | None]] = []
        self.chats: dict[int, Chat] = {}
        #: Messages to a chat this rehearsal does not know.
        self.strays: list[dict] = []
        self.refused_hosts: list[str] = []
        self.stopping = threading.Event()
        self._numbers = 0
        self._lock = threading.Lock()
        self._said: list[dict] = []
        self._news = threading.Condition()
        self._certificate = folder / "bot-api.pem"
        self._key = folder / "bot-api.key"
        self._make_certificate()
        self.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.tls.load_cert_chain(self._certificate, self._key)
        self._server = _Server(self)
        self._thread = threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.05},
                                        name="telegram-sink", daemon=True)

    def _make_certificate(self) -> None:
        key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, HOST)])
        now = datetime.datetime.now(datetime.UTC)
        certificate = (
            x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1)).not_valid_after(now + datetime.timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(host) for host in self.hosts]), critical=False)
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .sign(key, hashes.SHA256()))
        self._certificate.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
        self._key.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                serialization.NoEncryption()))

    def chat(self, number: int, *, answer: str = "accept") -> Chat:
        self.chats[number] = Chat(self.folder / f"chat-{number}.txt", answer)
        return self.chats[number]

    def settings(self, *, token: str) -> str:
        """The lines a profile's ``.env`` needs for its bot to be this one."""
        return (f"TELEGRAM_BOT_TOKEN={token}\nSSL_CERT_FILE={self._certificate}\n"
                f"HTTPS_PROXY=http://127.0.0.1:{self._server.server_address[1]}\n")

    def say(self, person: int, text: str) -> None:
        """*person* writes *text* to the bot, in the chat that has their number."""
        with self._news:
            number = len(self._said) + 1
            self._said.append({"update_id": number, "message": {
                "message_id": 10_000 + number, "date": int(datetime.datetime.now(datetime.UTC).timestamp()), "text": text,
                "from": {"id": person, "is_bot": False, "first_name": "Ana"}, "chat": {"id": person, "type": "private"}}})
            self._news.notify_all()

    def updates(self, offset: int, seconds: float = 5.0) -> list[dict]:
        """What was said from *offset* on, as Telegram's long poll answers it. A negative offset is counted from the end."""
        def new() -> list[dict]:
            return self._said[offset:] if offset < 0 else [said for said in self._said if said["update_id"] >= offset]

        with self._news:
            self._news.wait_for(lambda: new() or self.stopping.is_set(), seconds)
            return new()

    def next_number(self) -> int:
        with self._lock:
            self._numbers += 1
            return self._numbers

    def __enter__(self) -> TelegramSink:
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.stopping.set()
        with self._news:
            self._news.notify_all()
        for chat in self.chats.values():
            chat.release()
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(5)
