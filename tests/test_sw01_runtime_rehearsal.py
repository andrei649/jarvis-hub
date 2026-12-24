"""SW-01: the first half of its pass sentence, on the hub a person runs.

"Pass when a deliberate mismatch is visible and a clean restart preserves the selected profile."
A clone of this checkout is started with ``scripts/start_profile.py`` on a throwaway named profile,
and really changes on disk under the running hub. The texts the HUD's footer shows for each case
are in ``frontend/src/frame/RuntimeDetails.test.tsx``.
"""

from __future__ import annotations

import json
import os

import pytest

from agents.core.install_identity import hub_lock_taken
from tests.support.fake_openai_server import FakeOpenAIServer
from tests.support.rehearsal_hub import rehearsal

pytestmark = pytest.mark.timeout(240)   # three starts of a real hub, the first without compiled files

#: The tokenizer library fetches its word list when it is imported and is not in its cache.
TOKENIZER_WORDS = "openaipublic.blob.core.windows.net"
#: On Windows asyncio connects to a number without the ``socket`` module, so there it gets a name.
ASYNCIO_HOST = "loop.example.invalid" if os.name == "nt" else "192.0.2.8"


@pytest.fixture(scope="module")
def place(tmp_path_factory):
    with FakeOpenAIServer() as model, rehearsal(tmp_path_factory.mktemp("sw01"), model=model) as hub:
        yield hub, model


def test_a_changed_checkout_is_reported_until_restart_and_the_profile_survives(place):
    hub, model = place
    before = hub.git("rev-parse", "HEAD")[:12]
    seen = len(hub.outgoing())
    hub.start()
    running = hub.json("GET", "/api/status/runtime")
    assert running["startup_revision"] == running["checkout_revision"] == before
    assert (running["profile"], running["scope"]) == ("studio", "named")
    said = hub.json("POST", "/chat", {"message": "Which plan did we choose?"})
    assert said["model_calls"] == [{"provider": "lm-studio", "model": model.model}]
    assert any("Which plan did we choose?" in json.dumps(sent["body"]) for sent in model.requests)

    # the checkout changes under the running hub
    after = hub.commit("an empty change")
    assert after != before
    for _ in range(2):   # until a restart, not only once
        assert hub.json("GET", "/api/status/runtime") == {**running, "checkout_revision": after}

    # a second hub on the same data is refused, and changes nothing for the first
    second = hub.start_beside()
    assert second.returncode == 1, second.stderr[-3000:]
    assert "Nerva is already running on this data root" in second.stderr
    assert hub.json("GET", "/api/status/runtime") == {**running, "checkout_revision": after}

    hub.stop()
    assert "Application shutdown complete." in hub.last_lines(), "the hub was cut off"
    assert not hub_lock_taken(hub.data)

    hub.start()
    assert hub.json("GET", "/api/status/runtime") == {
        **running, "startup_revision": after, "checkout_revision": after}
    kept = hub.json("GET", "/sessions")["sessions"]
    assert [row["id"] for row in kept if row["turn_count"]] == [said["session_id"]], "the profile's own data"

    hub.kill()
    with pytest.raises(OSError):
        hub.request("GET", "/healthz")
    assert not hub_lock_taken(hub.data)
    assert {row["host"] for row in hub.outgoing()[seen:]} <= {TOKENIZER_WORDS}


def test_what_would_leave_the_machine_is_written_down_and_refused(place):
    hub, model = place
    seen = len(hub.outgoing())
    tried = hub.run("-c", f"""
import asyncio, socket, subprocess, sys, urllib.request
class Address(tuple):   # as a named tuple is
    def __new__(cls, *parts):
        return super().__new__(cls, parts)
def attempt(what):
    try:
        what()
    except OSError as refused:
        print(type(refused).__name__)
    else:
        print("went through")
def datagram(address):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.sendto(b"x", address)
opener = urllib.request.build_opener(urllib.request.ProxyHandler({{}}))
attempt(lambda: opener.open("{model.url}/v1/models", timeout=5).read())
attempt(lambda: socket.create_connection(("localhost", {model.port}), 5).close())
attempt(lambda: socket.create_connection(("192.0.2.7", 443), 1))
attempt(lambda: opener.open("http://hub.example.invalid/", timeout=1))
attempt(lambda: asyncio.run(asyncio.open_connection("{ASYNCIO_HOST}", 80)))
attempt(lambda: datagram(("192.0.2.9", 53)))
attempt(lambda: datagram(Address("192.0.2.10", 53)))
attempt(lambda: socket.getnameinfo(("192.0.2.11", 53), 0))
attempt(lambda: socket.getnameinfo(("127.0.0.1", {model.port}), 0))
attempt(lambda: socket.getaddrinfo("LocalHost", {model.port}))
subprocess.run([sys.executable, "-c", "import socket; socket.gethostbyname('child.example.invalid')"],
               stderr=subprocess.DEVNULL)
""", seconds=30)
    assert tried.stdout.splitlines() == [
        "went through", "went through", "ConnectionRefusedError", "URLError",
        "gaierror" if os.name == "nt" else "ConnectionRefusedError", "ConnectionRefusedError",
        "ConnectionRefusedError", "gaierror", "went through", "went through"], tried.stdout + tried.stderr
    assert [(row["event"], row["host"], row["port"]) for row in hub.outgoing()[seen:]] == [
        ("socket.connect", "192.0.2.7", 443), ("socket.getaddrinfo", "hub.example.invalid", 80),
        ("socket.getaddrinfo" if os.name == "nt" else "socket.connect", ASYNCIO_HOST, 80), ("socket.sendto", "192.0.2.9", 53),
        ("socket.sendto", "192.0.2.10", 53), ("socket.getnameinfo", "192.0.2.11", 53),
        ("socket.gethostbyname", "child.example.invalid", None)]
