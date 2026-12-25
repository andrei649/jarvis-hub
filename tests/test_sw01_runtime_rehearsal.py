"""SW-01: the first half of its pass sentence, on the hub a person runs.

"Pass when a deliberate mismatch is visible and a clean restart preserves the selected profile."
A clone of this checkout is started with ``scripts/start_profile.py`` on a throwaway named profile,
and really changes on disk under the running hub. The texts the HUD's footer shows for each case
are in ``frontend/src/frame/RuntimeDetails.test.tsx``.
"""

from __future__ import annotations

import json
import os
import re

import pytest

from agents.core.install_identity import HUB_LOCK_FILE, hub_lock_taken
from scripts import doctor
from tests.support.fake_openai_server import FakeOpenAIServer
from tests.support.rehearsal_hub import rehearsal

pytestmark = pytest.mark.timeout(240)   # up to three starts of a real hub, the first without compiled files

#: The tokenizer library fetches its word list when it is imported and is not in its cache.
TOKENIZER_WORDS = "openaipublic.blob.core.windows.net"
#: On Windows asyncio connects to a number without the ``socket`` module, so there it gets a name.
ASYNCIO_HOST = "loop.example.invalid" if os.name == "nt" else "192.0.2.8"


@pytest.fixture(scope="module")
def place(tmp_path_factory):
    with FakeOpenAIServer() as model, rehearsal(tmp_path_factory.mktemp("sw01"), model=model) as hub:
        yield hub, model


def test_two_checkouts_report_their_own_build_and_data_and_the_doctor_tells_them_apart(place, tmp_path):
    """page-worktree-ui-dev and D13: two checkouts with a hub each, started the way a person does."""
    first, model = place
    with rehearsal(tmp_path, profile="preview", model=model, seconds=170) as second:
        built = second.checkout / "agents/web/v2"
        (built / "assets/index-PreviewBuild.js").write_text("export {}\n", encoding="utf-8")
        page = (built / "index.html").read_text(encoding="utf-8")
        (built / "index.html").write_text(
            re.sub(r"assets/index-[\w-]+\.js", "assets/index-PreviewBuild.js", page), encoding="utf-8")
        second.git("add", "-A")
        second.commit("another interface build")
        first.start()
        second.start()
        said = [hub.json("GET", "/api/status/runtime") for hub in (first, second)]
        for hub, runtime in zip((first, second), said, strict=True):
            revision = hub.git("rev-parse", "HEAD")[:12]
            assert runtime["startup_revision"] == runtime["checkout_revision"] == revision
            assert (runtime["profile"], runtime["scope"]) == (hub.profile, "named")
            assert runtime["port"] == hub.port
            assert runtime["pid"] == int((hub.data / HUB_LOCK_FILE).read_text(encoding="ascii")), "it owns that folder"
            started = hub.log.read_text(encoding="utf-8", errors="replace")
            assert f"Checkout: {hub.checkout}" in started and f"Profile:  {hub.data}" in started
        assert said[1]["hud_entry"] == "index-PreviewBuild.js" != said[0]["hud_entry"] is not None
        assert said[0]["startup_revision"] != said[1]["startup_revision"]
        assert first.data != second.data

        def doctor_row(checkout, hub):
            """``nerva doctor`` of *checkout* and its profile, with *hub*'s address."""
            env = {**checkout._environment(), "NERVA_HUB_URL": f"http://127.0.0.1:{hub.port}",
                   "JARVIS_ADMIN_TOKEN": hub._token}
            row = doctor.check_running_hub(checkout.checkout, env=env, readyz=doctor.check_readyz(env=env))
            return row.status, row.reason, row.detail

        for own in (first, second):
            status, reason, detail = doctor_row(own, own)
            assert (status, reason) == ("ok", "this_checkout"), detail
            assert f"port {own.port}, profile {own.profile}" in detail
        status, reason, detail = doctor_row(first, second)
        assert (status, reason) == ("warn", "wrong_build:other_checkout,other_profile")
        assert said[1]["startup_revision"] in detail and f"process {said[1]['pid']}" in detail
    # the first hub goes on running: the next test uses it, a start costs too much to repeat


def test_a_changed_checkout_is_reported_until_restart_and_the_profile_survives(place):
    hub, model = place
    before = hub.git("rev-parse", "HEAD")[:12]
    seen = len(hub.outgoing())
    if not hub.running:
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
    again = hub.json("GET", "/api/status/runtime")
    assert again == {**running, "startup_revision": after, "checkout_revision": after,
                     "port": hub.port, "pid": again["pid"]}
    assert again["pid"] != running["pid"], "another process answers after the restart"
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
