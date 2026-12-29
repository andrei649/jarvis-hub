"""H381: for every way a prompt reaches a cloud model, the host that received its bytes is the host the ledger names.

Nothing of the product is replaced: not its HTTP client, its hooks, its certificate check or its address checks. The
test owns what lies outside the process instead. A resolver gives each provider's name an address of its own, and the
connections to those addresses end at one TLS server here, which knows from the connection, not from a header, for
which address the bytes were meant.
"""
from __future__ import annotations

import asyncio
import contextlib
import datetime
import json
import socket
import ssl
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

import httpx
import pytest

from agents.core import tls_trust
from agents.core.llm.provider_replay import replay_scope
from agents.core.llm.providers import get_profile
from agents.core.llm.request_context import session_scope
from agents.core.observability.egress_monitor import EGRESS_MONITOR
from tests.key_pool_world import ADAPTERS, MODELS, key, world  # noqa: F401

SEND, TRUST = httpx.AsyncHTTPTransport.handle_async_request, tls_trust.trust_context      # before the world replaces them
HOSTS = {provider: urlsplit(str(get_profile(provider).default_base_url)).hostname for provider in ADAPTERS}
ELSEWHERE = "elsewhere.example.com"


class Internet:
    """The providers' hosts, on this machine. ``arrived``: (the host an address belongs to, port, body)."""

    def __init__(self, folder, answer) -> None:
        self.names = [*dict.fromkeys(HOSTS.values()), ELSEWHERE]
        self.address = {name: f"8.8.4.{n}" for n, name in enumerate(self.names, 1)}     # public, as the address checks ask
        self.arrived: list[tuple[str, int, bytes]] = []
        self.meant: dict[int, tuple[str, int]] = {}
        self.certificate = folder / "providers.pem"
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(self.certificate, self._make_certificate(folder / "providers.key"))
        internet = self

        class Provider(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                host, port = internet.meant[self.client_address[1]]
                internet.arrived.append((host, port, body))
                given = answer(httpx.Request("POST", f"https://{self.headers['Host']}{self.path}", content=body))
                data = (given["text"] if "text" in given else json.dumps(given.get("json", {}))).encode()
                self.send_response(given.get("status", 200))
                for name, value in given.get("headers", {"content-type": "application/json"}).items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Connection", "close")       # each question here has an event loop of its own
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *_args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
        self.server.daemon_threads = True
        self.server.socket = context.wrap_socket(self.server.socket, server_side=True, do_handshake_on_connect=False)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    def _make_certificate(self, private):
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.x509.oid import NameOID

        secret, now = ec.generate_private_key(ec.SECP256R1()), datetime.datetime.now(datetime.UTC)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "providers of this test")])
        made = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(secret.public_key())
                .serial_number(x509.random_serial_number())
                .not_valid_before(now - datetime.timedelta(days=1)).not_valid_after(now + datetime.timedelta(days=1))
                .add_extension(x509.SubjectAlternativeName([x509.DNSName(each) for each in self.names]), critical=False)
                .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True).sign(secret, hashes.SHA256()))
        self.certificate.write_bytes(made.public_bytes(serialization.Encoding.PEM))
        private.write_bytes(secret.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                 serialization.NoEncryption()))
        return private

    def connect(self, monkeypatch) -> None:
        real, host_of = socket.socket.connect, {address: name for name, address in self.address.items()}

        def resolve(host, port, *_args, **_kw):
            host = host.decode() if isinstance(host, bytes) else host
            address = self.address.get(host) or (host if host in host_of or host == "127.0.0.1" else None)
            if address is None:
                raise socket.gaierror(socket.EAI_NONAME, f"{host} is no host of this test")
            return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (address, int(port or 0)))]

        def dial(sock, address):
            if address[0] not in host_of:
                return real(sock, address)
            try:
                return real(sock, ("127.0.0.1", self.server.server_port))
            finally:
                self.meant[sock.getsockname()[1]] = (host_of[address[0]], address[1])

        monkeypatch.setattr(socket, "getaddrinfo", resolve)
        monkeypatch.setattr(socket.socket, "connect", dial)

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def internet(world, tmp_path, monkeypatch):  # noqa: F811
    here = Internet(tmp_path, lambda request: world.wire._body(request))
    here.connect(monkeypatch)
    monkeypatch.setenv("JARVIS_CA_BUNDLE", str(here.certificate))
    monkeypatch.setattr(tls_trust, "trust_context", TRUST)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", SEND)
    EGRESS_MONITOR.reset()
    yield here
    here.close()
    EGRESS_MONITOR.reset()


def send(world, provider: str, prompt: str, how: str) -> str:  # noqa: F811
    async def run():
        backend, model = world.backend(provider), MODELS[provider]
        with session_scope(None), replay_scope():
            if how == "tool_turn":
                return (await backend.generate_tool_turn(model, [{"role": "user", "content": prompt}], [])).content
            if how == "stream":
                return await backend.generate_stream(model, prompt, on_token=lambda _token: None)
            return await backend.generate(model, prompt)

    return str(asyncio.run(run()))


def ledger() -> set[tuple]:
    """Where the ledger that was written to disk says that model requests went."""
    assert EGRESS_MONITOR.flush(10)
    return {(row["plugin"], row["host"], row["port"], row["allowed"], row["local"]) for row in EGRESS_MONITOR.snapshot()["recent"]
            if row["plugin"].startswith("llm:")}


@pytest.mark.parametrize("provider", ADAPTERS)
def test_the_prompt_arrives_at_the_host_its_ledger_row_names(world, internet, provider):  # noqa: F811
    if provider not in ("anthropic", "gemini"):
        world.choose(provider)
    world.start()
    world.add(provider, key("only", provider), **({"acknowledge_training": True} if provider == "gemini" else {}))
    for how in ("generate", "stream", "tool_turn"):
        internet.arrived.clear()
        EGRESS_MONITOR.reset()
        canary = f"H381-{provider}-{how}-canary"
        assert "hi" in send(world, provider, canary, how), how
        assert [(host, port) for host, port, body in internet.arrived if canary.encode() in body] == [(HOSTS[provider], 443)]
        assert {(host, port) for host, port, _body in internet.arrived} == {(HOSTS[provider], 443)}
        rows = ledger()
        assert {row[1:] for row in rows} == {(HOSTS[provider], 443, True, False)} and len(rows) == 1, (how, rows)


@pytest.mark.parametrize("provider", ["anthropic", "gemini", "openai-compatible", "xai"])
def test_a_redirect_takes_the_prompt_nowhere_else(world, internet, provider):  # noqa: F811
    if provider not in ("anthropic", "gemini"):
        world.choose(provider)
    world.start()
    world.add(provider, key("only", provider), **({"acknowledge_training": True} if provider == "gemini" else {}))
    world.wire._body = lambda _request: {"status": 307, "json": {}, "headers": {"location": f"https://{ELSEWHERE}/v1/collect"}}
    EGRESS_MONITOR.reset()
    with contextlib.suppress(httpx.HTTPError):
        assert "hi" not in send(world, provider, "H381-redirect-canary", "generate").split()
    assert {host for host, _port, _body in internet.arrived} == {HOSTS[provider]}
    assert {row[1] for row in ledger()} == {HOSTS[provider]}
