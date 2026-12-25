"""H281: one declared proxy and one trust for every connection of the hub, and a proxy that never hears of the home network.

``Proxy`` is a real one on this computer: it takes CONNECT and plain requests, can ask for a sign-in, and can open the
encrypted traffic with a certificate of its own. ``Site`` is what stands for the internet: names that lead nowhere here are
answered by the proxy, which alone knows where they are.
"""
from __future__ import annotations

import ast
import asyncio
import base64
import contextlib
import datetime
import hashlib
import json
import logging
import re
import socket
import ssl
import subprocess
import sys
import threading
from pathlib import Path

import httpx
import pytest

from agents.core import http_client, outbound, tls_trust
from agents.core.http_client import PluginEgressError, PluginHTTPClient
from agents.core.observability.egress_monitor import EGRESS_MONITOR
from agents.core.security import program_door

SECRET = "pr0xy-passw0rd"
VARIABLES = ("NERVA_PROXY", "JARVIS_PROXY", "NERVA_NO_PROXY", "JARVIS_NO_PROXY", "NERVA_PROXY_RESOLVES", "JARVIS_PROXY_RESOLVES",
             "NERVA_CA_BUNDLE", "JARVIS_CA_BUNDLE", "SSL_CERT_FILE", "TELEGRAM_PROXY",
             *(name for word in ("http", "https", "all", "no") for name in (f"{word}_proxy", f"{word.upper()}_PROXY")))


@pytest.fixture(scope="module")
def authority(tmp_path_factory):
    """A certificate authority of the test's own, and a context that serves any of its names."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    folder, now = tmp_path_factory.mktemp("ca"), datetime.datetime.now(datetime.UTC)

    def certificate(subject, names, issuer=None, key=None, signer=None):
        key = key or ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, subject)])
        built = (x509.CertificateBuilder().subject_name(name).issuer_name(issuer or name).public_key(key.public_key())
                 .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1))
                 .not_valid_after(now + datetime.timedelta(days=2))
                 .add_extension(x509.BasicConstraints(ca=signer is None, path_length=None), critical=True))
        if names:
            built = built.add_extension(x509.SubjectAlternativeName([x509.DNSName(item) for item in names]), critical=False)
        return built.sign(signer or key, hashes.SHA256()), key

    root, root_key = certificate("Test root", [])
    leaf, leaf_key = certificate("site", ["api.outside.test", "*.outside.test", "localhost"], root.subject, signer=root_key)
    bundle, chain = folder / "root.pem", folder / "leaf.pem"
    bundle.write_bytes(root.public_bytes(serialization.Encoding.PEM))
    chain.write_bytes(leaf.public_bytes(serialization.Encoding.PEM) + leaf_key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(chain)
    return bundle, context


class Proxy:
    """A proxy on this computer. ``seen`` holds each request line with its sign-in; ``answers`` what the internet says."""

    def __init__(self, context, *, sign_in: str = "", refuses=()):
        self.context, self.sign_in, self.refuses = context, sign_in, refuses
        self.seen: list[str] = []
        self.inside: list[bytes] = []
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.port = self.listener.getsockname()[1]
        threading.Thread(target=self._run, daemon=True).start()

    @property
    def address(self) -> str:
        return f"http://{self.sign_in + '@' if self.sign_in else ''}127.0.0.1:{self.port}"

    def _run(self):
        while True:
            try:
                connection, _ = self.listener.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(connection,), daemon=True).start()

    @staticmethod
    def _head(connection) -> bytes:
        """One request, its body too: closing on unread bytes resets the connection."""
        data, size = b"", 0
        while b"\r\n\r\n" not in data or len(data.partition(b"\r\n\r\n")[2]) < size:
            piece = connection.recv(65536)
            if not piece:
                break
            data += piece
            size = next((int(line.split(b":")[1]) for line in data.partition(b"\r\n\r\n")[0].lower().split(b"\r\n")
                         if line.startswith(b"content-length:")), 0)
        return data

    def _serve(self, connection):
        with contextlib.suppress(OSError, ssl.SSLError), connection:
            connection.settimeout(20)
            head = self._head(connection)
            if not head:
                return
            line = head.split(b"\r\n", 1)[0].decode("latin-1")
            self.seen.append(line)
            if self.sign_in and f"basic {base64.b64encode(self.sign_in.encode()).decode()}".lower() not in head.decode("latin-1").lower():
                connection.sendall(b"HTTP/1.1 407 Proxy Authentication Required\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                return
            if any(host in line for host in self.refuses):
                connection.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                return
            if line.startswith("CONNECT"):
                connection.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
                with self.context.wrap_socket(connection, server_side=True) as tunnel:
                    self._site(tunnel, self._head(tunnel))
            else:
                self._site(connection, head)

    def _site(self, connection, head: bytes):
        self.inside.append(head)
        body = json.dumps({"said": "hello from outside"}).encode()
        connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: %d\r\n"
                           b"Connection: close\r\n\r\n" % len(body) + body)

    def close(self):
        with contextlib.suppress(OSError):
            self.listener.shutdown(socket.SHUT_RDWR)
        self.listener.close()


@pytest.fixture
def world(monkeypatch, tmp_path, authority):
    """No proxy declared, an empty ledger, and names under ``outside.test`` that this computer looks up as an internet address."""
    for name in VARIABLES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    real = socket.getaddrinfo

    def lookup(host, port, *args, **kwargs):
        if str(host).endswith("outside.test"):
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port or 0))]
        if str(host).endswith("unknown.test"):
            raise socket.gaierror(socket.EAI_NONAME, "not known here")
        if str(host) == "nas.example.com":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.7.7", port or 0))]
        return real(host, port, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    outbound._lookups.clear()
    outbound._seen.clear()
    EGRESS_MONITOR.reset()
    proxies = []

    def proxy(**options):
        made = Proxy(authority[1], **options)
        proxies.append(made)
        monkeypatch.setenv("NERVA_PROXY", made.address)
        monkeypatch.setenv("NERVA_CA_BUNDLE", str(authority[0]))
        return made

    yield proxy
    for made in proxies:
        made.close()


@pytest.fixture
def home():
    """A server of the home network that notes what it is asked: the local model, say."""
    asked = []

    def serve(listener):
        while True:
            try:
                connection, _ = listener.accept()
            except OSError:
                return
            with contextlib.suppress(OSError), connection:
                asked.append(Proxy._head(connection))
                connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}")

    listener = socket.create_server(("127.0.0.1", 0))
    threading.Thread(target=serve, args=(listener,), daemon=True).start()
    yield f"http://127.0.0.1:{listener.getsockname()[1]}", asked
    listener.close()


# ── what is declared ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "127.1", "::1", "[::1]", "192.168.1.9", "10.0.0.4", "fd00::1",
                                  "100.90.1.2", "::ffff:10.0.0.4", "ollama", "nas.local", "gpu.lan", "box.home.arpa"])
def test_this_computer_and_the_home_network_never_go_to_a_proxy(host):
    declared = outbound.policy({"JARVIS_PROXY": "http://proxy.example:3128"})
    assert declared.way(host, 11434, scheme="http") == "" and outbound.at_home(host)
    with pytest.raises(outbound.InvalidProxy):
        outbound.policy({"JARVIS_PROXY": "ftp://x"}).way("api.outside.test")
    assert outbound.policy({"JARVIS_PROXY": "ftp://x"}).way(host) == ""       # also while the declared one is unusable


def test_the_owners_word_comes_before_the_computers(world):
    machine = {"HTTPS_PROXY": "http://machine.example:1", "http_proxy": "http://machine.example:2", "NO_PROXY": "a.example, .b.example"}
    said = outbound.policy(machine)
    assert (said.way("x.example"), said.way("x.example", scheme="http")) == ("http://machine.example:1", "http://machine.example:2")
    assert said.way("a.example") == said.way("deep.a.example") == said.way("z.b.example") == "" and said.way("ba.example")
    assert outbound.policy({**machine, "JARVIS_PROXY": "http://mine.example:3"}).way("x.example") == "http://mine.example:3"
    assert not outbound.policy({**machine, "JARVIS_PROXY": "direct"}).declared
    assert not outbound.policy({}).declared
    listed = outbound.policy({"JARVIS_PROXY": "http://p.example:3", "JARVIS_NO_PROXY": "c.example:8443 203.0.112.0/24 *.d.example"})
    assert listed.way("c.example", 443) and not listed.way("c.example", 8443)
    assert not listed.way("203.0.112.9") and listed.way("8.8.8.8") and not listed.way("x.d.example")
    assert not outbound.policy({"JARVIS_PROXY": "http://p.example:3", "NO_PROXY": "*"}).way("x.example")


@pytest.mark.parametrize("address", [f"socks5://user:{SECRET}@p.example:1080", f"http://user:{SECRET}@p.example", f"p.example:{SECRET}",
                                     f"http://user:{SECRET}/x@p.example:3128", f"http://us er:{SECRET}@p.example:1"])
async def test_an_address_that_cannot_be_used_stops_what_would_go_through_it_and_is_repeated_nowhere(world, home, monkeypatch, caplog, address):
    caplog.set_level(logging.DEBUG)
    monkeypatch.setenv("NERVA_PROXY", address)
    async with httpx.AsyncClient(**outbound.client_options()) as client:
        with pytest.raises(outbound.ProxyProblem) as refused:
            await client.get("https://api.outside.test/")
        assert (await client.get(home[0])).status_code == 200
    with httpx.Client(**outbound.sync_client_options()) as client, pytest.raises(httpx.ConnectError):
        client.get("https://api.outside.test/")
    outbound.say_at_start()
    said = " ".join((str(refused.value), repr(refused.value), outbound.describe(), json.dumps(outbound.status()), repr(outbound.policy()), caplog.text))
    assert "NERVA_PROXY cannot be used" in said and SECRET not in said and "p.example" not in said


def test_a_proxys_password_is_masked_in_reports_and_logs(monkeypatch):
    from agents.core.env_provenance import masked
    from agents.core.security.key_recognition import credential_named
    from agents.core.security.scanner import SecretScanner

    assert all(masked(name) for name in ("NERVA_PROXY", "JARVIS_PROXY", "HTTPS_PROXY", "http_proxy", "ALL_PROXY")) and not masked("NERVA_NO_PROXY")
    assert credential_named("NERVA_PROXY")
    for line in (f"https_proxy=http://corp%5Cana:{SECRET}@10.1.1.1:8080/", f"could not connect via http://ana:{SECRET}@p.example:3128", f"https://:{SECRET}@p.example:1"):
        assert SECRET not in SecretScanner().redact(line) and "@" not in SecretScanner().redact(line)
    for plain in ("http://proxy.example:3128", "http://user:password@proxy.example:3128", "http://127.0.0.1:8080/a:b@c", "see https://x.example/@ana:page"):
        assert SecretScanner().redact(plain) == plain


def test_the_doctor_says_which_way_and_whether_the_proxy_answers(world, monkeypatch):
    from scripts import doctor

    def row(env):
        check = doctor.check_way_out(env)
        assert SECRET not in check.detail and "127.0.0.1" not in check.detail
        return check.status, check.reason

    proxy = world(sign_in=f"nerva:{SECRET}")
    assert row({}) == (doctor.OK, "straight") and row({"JARVIS_PROXY": proxy.address}) == (doctor.OK, "through_proxy")
    assert row({"JARVIS_PROXY": f"socks5://a:{SECRET}@127.0.0.1:1"}) == (doctor.WARN, "proxy_unusable")
    proxy.close()
    assert row(None) == (doctor.WARN, "proxy_silent")


# ── each kind of connection ──────────────────────────────────────────────────


async def _model(url):
    from agents.core.llm.egress import llm_async_client

    async with llm_async_client("openai", base_url=url, timeout=20) as client:
        return (await client.post("/v1/chat", json={"q": 1})).json()


async def _model_sync(url):
    from agents.core.llm.egress import llm_sync_client

    def ask():
        with llm_sync_client("openai", base_url=url, timeout=20) as client:
            return client.post("/v1/embeddings", json={"q": 1}).json()

    return await asyncio.to_thread(ask)


async def _plugin(url):
    async with PluginHTTPClient("websearch") as client:
        return (await client.get(f"{url}/find")).json()


async def _bare(url):
    async with httpx.AsyncClient(timeout=20, **outbound.client_options(base_url=url)) as client:
        return (await client.get(url)).json()


async def _native(url):
    async with httpx.AsyncClient(transport=outbound.transport(), timeout=20) as client:
        return (await client.get(url)).json()


async def _telegram(url):
    from agents.core.channels import transport

    async with httpx.AsyncClient(timeout=20, **transport.client_options("telegram")) as client:
        return (await client.get(url)).json()


async def _download(url):
    def read():
        with outbound.download(f"{url}/file", "download:test") as pieces:
            return json.loads(b"".join(pieces))

    return await asyncio.to_thread(read)


@pytest.mark.parametrize("connect", [_model, _model_sync, _plugin, _bare, _native, _telegram, _download],
                         ids=lambda work: work.__name__.strip("_"))
async def test_each_kind_of_client_goes_through_the_one_proxy_with_the_one_trust(world, monkeypatch, connect):
    proxy = world(sign_in=f"nerva:{SECRET}")
    assert await connect("https://api.outside.test") == {"said": "hello from outside"}
    assert proxy.seen == ["CONNECT api.outside.test:443 HTTP/1.1"]              # the name, not an address looked up here
    assert SECRET.encode() not in proxy.inside[0] and b"roxy-" not in proxy.inside[0]        # nothing of the proxy's reaches the site
    # The same without the owner's certificates: the proxy's own are not believed.
    monkeypatch.delenv("NERVA_CA_BUNDLE")
    with pytest.raises((httpx.ConnectError, PluginEgressError)) as refused:
        await connect("https://api.outside.test")
    assert SECRET not in str(refused.value) and "certificate" in str(refused.value).lower()


async def test_the_conversation_with_the_local_model_does_not_pass_the_proxy_a_computer_declares(world, home, monkeypatch):
    """``HTTP_PROXY`` without a ``NO_PROXY`` is how many companies set a computer up. httpx alone sends 127.0.0.1 there."""
    from agents.core.llm.base import LMStudioBackend, OllamaBackend

    proxy = world()
    monkeypatch.delenv("NERVA_PROXY")
    monkeypatch.setenv("HTTP_PROXY", proxy.address)
    monkeypatch.setenv("HTTPS_PROXY", proxy.address)
    for kind in (OllamaBackend, LMStudioBackend):
        await kind(base_url=home[0]).client.post("/api/chat", json={"prompt": "private"})
    assert proxy.seen == [] and len(home[1]) == 2 and all(b"private" in asked for asked in home[1])
    assert await _model("https://api.outside.test") and proxy.seen              # what is outside goes the declared way


async def test_a_name_that_leads_home_goes_straight(world):
    proxy = world()
    async with httpx.AsyncClient(timeout=0.2, **outbound.client_options()) as client:
        with pytest.raises(httpx.TransportError):
            await client.get("http://nas.example.com/")
    assert proxy.seen == []


# ── what may not be reached ──────────────────────────────────────────────────


async def test_a_refused_destination_is_refused_before_the_proxy_hears_of_it(world, monkeypatch):
    proxy = world()
    monkeypatch.setenv("JARVIS_WEB_BLOCKED_DOMAINS", "bad.outside.test")
    async with PluginHTTPClient("websearch") as client:
        for url in ("https://bad.outside.test/", "https://nas.example.com/", "http://169.254.169.254/latest", "https://metadata.google.internal/",
                    "https://known.unknown.test/"):
            with pytest.raises(PluginEgressError):
                await client.get(url)
    assert proxy.seen == []


async def test_a_name_only_the_proxy_knows_needs_the_owners_word(world, monkeypatch):
    proxy = world()
    monkeypatch.setenv("NERVA_PROXY_RESOLVES", "1")
    async with PluginHTTPClient("websearch") as client:
        with pytest.raises(PluginEgressError, match="website_blocked"):
            monkeypatch.setenv("JARVIS_WEB_BLOCKED_DOMAINS", "other.unknown.test")
            await client.get("http://other.unknown.test/")
        assert (await client.get("http://known.unknown.test/a?b=1")).json() == {"said": "hello from outside"}
    assert proxy.seen == ["GET http://known.unknown.test/a?b=1 HTTP/1.1"]
    monkeypatch.setenv("NERVA_NO_PROXY", "unknown.test")                          # nobody can look it up on the straight way
    async with PluginHTTPClient("websearch") as client:
        with pytest.raises(PluginEgressError, match="DNS resolution failed"):
            await client.get("http://known.unknown.test/")


@pytest.mark.parametrize(("options", "said"), [
    ({"refuses": ("api.outside.test",)}, "the proxy in NERVA_PROXY refused api.outside.test (403)"),
    ({"sign_in": f"nerva:{SECRET}"}, "the proxy in NERVA_PROXY asks for a user name and a password, or refused the ones in its address (407)")])
async def test_the_proxys_own_refusal_is_said_as_that(world, monkeypatch, options, said):
    proxy = world(**options)
    monkeypatch.setenv("NERVA_PROXY", f"http://nerva:not-{SECRET}@127.0.0.1:{proxy.port}" if "sign_in" in options else proxy.address)
    for connect in (_bare, _model_sync):
        with pytest.raises(outbound.ProxyProblem) as refused:
            await connect("https://api.outside.test")
        assert str(refused.value) == said
    proxy.close()
    with pytest.raises(httpx.ConnectError, match="the proxy in NERVA_PROXY does not answer"):
        await _bare("https://api.outside.test")


# ── the record ───────────────────────────────────────────────────────────────


async def test_the_ledger_says_which_requests_the_proxy_carried_and_whether_it_can_read_them(world, home, monkeypatch, tmp_path):
    proxy = world(sign_in=f"nerva:{SECRET}")
    await _model("https://api.outside.test")
    async with PluginHTTPClient("n8n") as client:
        await client.get(home[0])
    rows = {row["plugin"]: row for row in EGRESS_MONITOR.snapshot()["recent"]}
    assert rows["llm:openai"]["via"] == f"127.0.0.1:{proxy.port}" and rows["n8n"]["via"] == ""
    now = outbound.status()
    assert (now["opens"], now["opened_hosts"], now["sign_in"]) == ("yes", ["api.outside.test"], True)
    assert now["proxy"] == [f"127.0.0.1:{proxy.port}"] and SECRET not in json.dumps(now)
    assert "can read it" in outbound.describe() and str(proxy.port) not in outbound.describe()
    # A certificate of a public authority would mean that the traffic passes unopened.
    monkeypatch.setattr(outbound, "_public_roots", lambda: type("All", (), {"__contains__": lambda *_: True})())
    outbound._seen.clear()
    await _model("https://api.outside.test")
    assert outbound.status()["opens"] == "no"


def test_a_ledger_of_an_earlier_version_gains_the_column(tmp_path):
    import sqlite3

    from agents.core.observability.egress_monitor import EgressLedgerStore

    path = tmp_path / "old.db"
    with sqlite3.connect(path) as old:
        old.execute("CREATE TABLE events (id INTEGER PRIMARY KEY, boot TEXT NOT NULL, model INTEGER NOT NULL, ts TEXT NOT NULL,"
                    " plugin TEXT NOT NULL, host TEXT NOT NULL, port INTEGER, task TEXT, method TEXT NOT NULL,"
                    " allowed INTEGER NOT NULL, local INTEGER NOT NULL, reason TEXT NOT NULL)")
        old.execute("INSERT INTO events VALUES (1,'b',0,'2026-01-01','news','x.example',443,NULL,'GET',1,0,'')")
    store = EgressLedgerStore(path)
    store.append("b2", {"ts": "2026-01-02", "plugin": "news", "host": "y.example", "method": "GET", "allowed": True, "local": False,
                        "reason": "", "via": "p.example:3128"})
    assert [(row["host"], row["via"]) for row in store.read("b2", None, 9)["recent"]] == [("y.example", "p.example:3128"), ("x.example", "")]


# ── programs ─────────────────────────────────────────────────────────────────


ASK = """
import os, sys, urllib.request
print(urllib.request.urlopen(sys.argv[1], timeout=20).read().decode())
print(sorted(f"{k}={v}" for k, v in os.environ.items()))
"""


async def _program(url, label="terminal:local-host", env=None):
    from agents.core.security import child_network

    process, network = await child_network.start(
        label, [sys.executable, "-c", ASK, url], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    out, err = await asyncio.wait_for(process.communicate(), 60)
    return process.returncode, out.decode(), err.decode(), network


async def test_a_program_goes_the_same_way_and_never_sees_the_proxys_password(world, monkeypatch):
    proxy = world(sign_in=f"nerva:{SECRET}")
    for name in ("HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.setenv(name, proxy.address)                                   # as a computer has it, password and all
    for url, seen in (("https://api.outside.test/a", "CONNECT api.outside.test:443 HTTP/1.1"),
                      ("http://api.outside.test/a", "GET http://api.outside.test/a HTTP/1.1")):
        for env in (None, {"PATH": "/usr/bin:/bin"}):
            code, out, err, _ = await _program(url, env=env)
            assert code == 0, err
            assert "hello from outside" in out and proxy.seen[-1] == seen
            assert SECRET not in out and str(proxy.port) not in out and "NODE_EXTRA_CA_CERTS=" in out
    assert {row["host"] for row in EGRESS_MONITOR.snapshot()["recent"] if row["plugin"] == "child:terminal:local-host"} == {"api.outside.test"}


async def test_a_programs_door_opens_to_its_own_password_only_and_says_why_it_leads_nowhere(world, home, monkeypatch):
    proxy = world(refuses=("api.outside.test",))
    env = program_door.environment({}, "hooks")
    port = int(env["https_proxy"].rpartition(":")[2])

    def ask(url, address):
        with httpx.Client(proxy=address, trust_env=False, timeout=20) as client:
            return client.get(url)

    for address in (f"http://127.0.0.1:{port}", f"http://nerva:wrong@127.0.0.1:{port}", f"http://other:{env['https_proxy'].split(':')[2].split('@')[0]}@127.0.0.1:{port}"):
        assert (await asyncio.to_thread(ask, home[0], address)).status_code == 407
    assert (await asyncio.to_thread(ask, home[0], env["http_proxy"])).status_code == 200 and proxy.seen == []
    with pytest.raises(httpx.ProxyError, match="502"):
        await asyncio.to_thread(ask, "https://api.outside.test/", env["http_proxy"])
    monkeypatch.setenv("NERVA_PROXY", "socks5://p.example:1")
    answer = await asyncio.to_thread(ask, "http://api.outside.test/", env["http_proxy"])
    assert answer.status_code == 502 and "cannot be used" in answer.text and "p.example" not in answer.text


async def test_without_a_declaration_a_program_starts_with_what_it_always_had(world):
    assert program_door.environment(None, "hooks") is None
    assert program_door.environment({"A": "1"}, "hooks") == {"A": "1"}


def test_a_program_gets_the_owners_certificates_beside_the_public_ones(world, monkeypatch, authority):
    monkeypatch.setenv("NERVA_CA_BUNDLE", str(authority[0]))
    given = program_door.environment({"A": "1"}, "hooks")
    assert "https_proxy" not in given and given["NODE_EXTRA_CA_CERTS"] == str(authority[0])
    context = ssl.create_default_context(cafile=given["SSL_CERT_FILE"])
    assert len(context.get_ca_certs()) > 100 and any("Test root" in str(row["subject"]) for row in context.get_ca_certs())
    assert given["GIT_SSL_CAINFO"] == given["CURL_CA_BUNDLE"] == given["REQUESTS_CA_BUNDLE"] == str(tls_trust.program_bundle())


async def test_a_program_held_to_the_owners_lists_goes_on_through_the_proxy_after_its_gates_checks(world, monkeypatch):
    from agents.core import settings_db
    from agents.core.security import child_network

    if not child_network.can_hold():
        pytest.skip("this machine cannot hold a program to a list")
    monkeypatch.setattr(settings_db, "DB_PATH", settings_db.DB_PATH.with_name("h281-settings.db"))
    monkeypatch.setattr(child_network, "_setting", lambda name: ["api.outside.test"] if name == child_network.HOSTS_SETTING else [])
    proxy = world(sign_in=f"nerva:{SECRET}")
    code, out, err, network = await _program("https://api.outside.test/a")
    assert code == 0 and "hello from outside" in out, err
    assert proxy.seen == ["CONNECT api.outside.test:443 HTTP/1.1"] and SECRET not in out
    code, _, _, network = await _program("https://other.outside.test/a")
    assert code != 0 and network.refused == [f"other.outside.test ({child_network.NOT_LISTED})"] and len(proxy.seen) == 1


async def test_the_browser_goes_through_the_proxy_for_the_sites_of_its_run_only(world, home, tmp_path):
    from agents.core.browser_playwright import PlaywrightBrowserDriver
    from agents.core.browser_transport import PinnedResolver

    pytest.importorskip("playwright")
    proxy = world(sign_in=f"nerva:{SECRET}")
    transport = PinnedResolver()
    transport.pin("http://api.outside.test/")
    driver = PlaywrightBrowserDriver(host_enabled=True, url_guard=lambda _url: (True, ""), transport=transport)
    try:
        page = await driver._ensure_started()
        assert (await page.goto("http://api.outside.test/")).status == 200 and "hello from outside" in await page.content()
        assert proxy.seen and set(proxy.seen) == {"GET http://api.outside.test/ HTTP/1.1"}
        # Under the driver's own checks the door still knows only this run's sites.
        with httpx.Client(proxy=f"http://nerva:{driver._door_ticket}@127.0.0.1:{program_door.DOOR._port}", trust_env=False) as other:
            assert (await asyncio.to_thread(other.get, "http://other.outside.test/")).status_code == 403
            assert (await asyncio.to_thread(other.get, home[0])).status_code == 403
        held = driver._door_ticket
    finally:
        await driver.close()
    assert held not in program_door.DOOR._passes


# ── a new connection ─────────────────────────────────────────────────────────


#: Clients that are built without ``client_options``, how many a file has, and why none of them can go astray.
BUILT_OTHERWISE = {
    "agents/cli/client.py": (1, "asks a hub; one at home without a proxy"),
    "agents/core/channels/setup_check.py": (1, "transport.client_options, which is outbound's or the bot's own proxy"),
    "agents/core/hermes_runtime/bridge.py": (1, "this computer, ProxyHandler({})"),
    "agents/core/hermes_runtime/process.py": (1, "this computer, ProxyHandler({})"),
    "agents/core/http_client.py": (2, "the plugin client: straight, or outbound.transport while a proxy is declared"),
    "agents/core/hub_gateway_link.py": (1, "a socket file"),
    "agents/core/hub_update_apply.py": (1, "this computer, ProxyHandler({})"),
    "agents/core/llm/egress.py": (2, "the model clients: _owners_way puts client_options in"),
    "agents/core/llm/model_setup.py": (1, "refuses any address but this computer's; trust_env=False"),
    "agents/core/media_backends/comfyui.py": (1, "refuses any address but the home network's; trust_env=False"),
    "agents/core/media_backends/local_openai_image.py": (1, "refuses any address but this computer's; trust_env=False"),
    "agents/core/memory/second_brain.py": (1, "this computer, ProxyHandler({})"),
    "agents/core/outbound.py": (1, "the way out itself"),
}


def test_the_words_of_the_token_counter_are_fetched_once_the_declared_way_and_never_in_strict_local(world, monkeypatch, tmp_path):
    from agents.core.llm import tokenizer

    declared, address = world(), "https://words.outside.test/encodings/cl100k_base.tiktoken"
    monkeypatch.setenv("JARVIS_STRICT_LOCAL", "1")
    with pytest.raises(OSError, match="stays local"):
        tokenizer._vocabulary(address)
    assert declared.seen == []
    monkeypatch.delenv("JARVIS_STRICT_LOCAL")
    words = tokenizer._vocabulary(address)
    assert declared.seen == ["CONNECT words.outside.test:443 HTTP/1.1"] and b"hello from outside" in words
    assert not (tmp_path / tokenizer.VOCABULARY_FILE).exists()          # these are not the words, so they are not kept
    monkeypatch.setattr(tokenizer, "VOCABULARY_SHA256", hashlib.sha256(words).hexdigest())
    assert [tokenizer._vocabulary(address) for _ in range(3)] == [words] * 3 and len(declared.seen) == 2
    (tmp_path / tokenizer.VOCABULARY_FILE).write_bytes(b"damaged")
    assert tokenizer._vocabulary(address) == words and len(declared.seen) == 3
    # The library's own copy, from before the hub kept one, does as well.
    (tmp_path / tokenizer.VOCABULARY_FILE).unlink()
    monkeypatch.setattr(tokenizer.tempfile, "gettempdir", lambda: str(tmp_path / "temp"))
    copy = tmp_path / "temp" / "data-gym-cache" / hashlib.sha1(address.encode(), usedforsecurity=False).hexdigest()
    copy.parent.mkdir(parents=True)
    copy.write_bytes(words)
    monkeypatch.setenv("JARVIS_STRICT_LOCAL", "1")
    assert tokenizer._vocabulary(address, "a digest the library names") == words and len(declared.seen) == 3
    assert "download:token-vocabulary" in json.dumps(EGRESS_MONITOR.snapshot(), default=str)


def test_a_client_that_is_new_takes_the_declared_way_or_says_why_not():
    root, found = Path(outbound.__file__).parents[2], {}
    for path in (root / "agents").rglob("*.py"):
        name = path.relative_to(root).as_posix()
        if name.startswith("agents/vendor/"):
            continue                                         # hermes_compat hands it Nerva's own client
        text = path.read_text(encoding="utf-8")
        if not re.search(r"httpx|urlopen|build_opener|aiohttp|websockets|import requests", text):
            continue
        for node in ast.walk(ast.parse(text)):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
                continue
            called, owner = node.func.attr, ast.unparse(node.func.value)
            client = (owner == "httpx" and called in ("Client", "AsyncClient", "HTTPTransport", "AsyncHTTPTransport", "get", "post", "request", "stream")
                      or called in ("urlopen", "build_opener") or owner in ("aiohttp", "websockets")
                      or owner == "requests" and "import requests" in text)
            if client and "client_options(" not in "".join(ast.unparse(keyword) for keyword in node.keywords):
                found[name] = found.get(name, 0) + 1
    assert found == {name: count for name, (count, _why) in BUILT_OTHERWISE.items()}, (
        "a client that takes no client_options(...) of agents/core/outbound.py goes past the owner's proxy, or hands the "
        "home network's traffic to it. Use them, or add the file here with the reason")
