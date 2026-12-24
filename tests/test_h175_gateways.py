"""H175 — add, test and switch local, remote and SSH gateways from the desktop settings.

The far hubs are real HTTP servers on loopback (one over TLS), and the SSH case runs a stand-in
``ssh`` program that makes the forward it was asked for. Every step goes through the hub's own
routes, as the desktop does.
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import stat
import sys
import textwrap
import threading
import time
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
import uvicorn
from fastapi.testclient import TestClient
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import (
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from starlette.routing import Route

from tests.platform_marks import ssh_forward_posix

OWNER = {"X-Admin-Token": "synthetic-this-hub-owner"}
FAR_KEY = "synthetic-far-hub-owner"
GW = "/api/gateways"


class FarHub:
    """What the desktop needs from another Nerva hub, and a record of what reached it."""

    def __init__(self) -> None:
        self.key, self.user_off, self.seen = FAR_KEY, False, []
        self.release = threading.Event()
        self.app = Starlette(routes=[
            Route("/healthz", lambda r: JSONResponse({"status": "ok"})),
            Route("/{path:path}", self.answer, methods=["GET", "POST", "PUT", "PATCH", "DELETE"])])

    async def answer(self, request: Request) -> Response:
        body = await request.body()
        self.seen.append((request.method, request.scope["raw_path"].decode() + (
            "?" + request.url.query if request.url.query else ""), dict(request.headers), body))
        if request.headers.get("x-admin-token") != self.key:
            return JSONResponse({"detail": "admin token required"}, 401)
        path = request.url.path
        if path == "/api/nodes" and self.user_off:
            return JSONResponse({"detail": "user routes disabled from network"}, 403)
        if path == "/chat/stream":
            async def events():
                yield b"data: first\n\n"
                import anyio
                while not self.release.is_set():
                    await anyio.sleep(0.01)
                yield b"data: last\n\n"
            return StreamingResponse(events(), media_type="text/event-stream")
        if path == "/api/page":
            page = HTMLResponse("<script>steal()</script>")
            page.set_cookie("nerva_owner", "far")
            return page
        if path == "/api/script":
            return Response("steal()", media_type="text/javascript")
        if path == "/api/moved":
            return RedirectResponse("https://elsewhere.invalid/")
        return JSONResponse({"hub": "far", "path": path, "body": body.decode() or None})


@contextmanager
def serving(app, **options):
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(app, log_level="error", lifespan="off",
                                          timeout_graceful_shutdown=1, **options))
    thread = threading.Thread(target=server.run, args=([sock],), daemon=True)
    thread.start()
    until = time.monotonic() + 10
    while not server.started and time.monotonic() < until:
        time.sleep(0.01)
    assert server.started
    try:
        yield sock.getsockname()[1]
    finally:
        server.should_exit = True
        thread.join(10)
        sock.close()


@pytest.fixture
def far():
    hub = FarHub()
    with serving(hub.app) as port:
        hub.port, hub.url = port, f"http://127.0.0.1:{port}"
        yield hub
        hub.release.set()


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("JARVIS_KEY_DIR", str(tmp_path / "keys"))
    from agents.core.paths import data_path

    assert str(tmp_path) in str(data_path("gateways"))
    return data_path("gateways")


@pytest.fixture
def controls(home, tmp_path, monkeypatch):
    """This hub's own safety state: a real kill switch, nothing stopped, the Action Kernel off
    (its default)."""
    from agents import web
    from agents.core import estop
    from agents.core.security.capability import KillSwitch

    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "0")
    monkeypatch.setenv("NERVA_ACTION_KERNEL", "0")
    monkeypatch.setattr(web, "orch", SimpleNamespace(kill_switch=KillSwitch(tmp_path / "kill.json")))
    assert str(tmp_path) in str(estop.sentinel_path())
    return web.orch


@pytest.fixture
def hub(controls, monkeypatch):
    """This hub's own app with an owner key set, its loop kept for the whole test.

    The hub's own start (models, channels) has nothing to do with gateways, so only the gateway
    router's part of the lifespan runs: that is what must close the links."""
    from agents import web
    from agents.core.routers import gateways

    monkeypatch.setattr(web, "_admin_configured", lambda: True)
    monkeypatch.setattr(web, "_admin_credential_ok", lambda key: key == OWNER["X-Admin-Token"])
    monkeypatch.setattr(web.app.router, "lifespan_context", gateways._lifespan)
    with TestClient(web.app, headers=OWNER, base_url="http://127.0.0.1:8080") as client:
        yield client


def add(hub, **fields):
    body = {"kind": "local", "label": "Second hub", "token": FAR_KEY, **fields}
    answer = hub.post(GW, json=body)
    assert answer.status_code == 201, answer.text
    return answer.json()["gateway"]


def passing(hub, **fields):
    row = add(hub, **fields)
    result = hub.post(f"{GW}/{row['id']}/test").json()
    assert result["ok"], result
    return result["gateway"]


def far_path(row, path):
    return f"{GW}/{row['id']}/hub{path}"


def test_a_gateway_on_this_computer_is_local_in_the_network_monitor(hub, far):
    from agents.core.observability.egress_monitor import EGRESS_MONITOR

    row = passing(hub, url=far.url)
    hub.get(far_path(row, "/api/nodes"))
    calls = [c for c in EGRESS_MONITOR.snapshot(limit=200)["recent"] if c["plugin"] == f"gateway:{row['id']}"]
    assert calls and all(c["local"] is True and c["allowed"] is True for c in calls), calls


# ── add, test, switch ────────────────────────────────────────────────

def walk_through(hub, far, row):
    """The acceptance sentence, once per kind: test, make primary, open, read and write there."""
    untouched = len(far.seen)
    assert hub.post(f"{GW}/{row['id']}/primary").json()["error"] == "test_required"
    assert hub.post(f"{GW}/{row['id']}/use").json()["error"] == "test_required"
    assert hub.get(far_path(row, "/api/nodes")).json()["error"] == "test_required"
    assert len(far.seen) == untouched, "a gateway was contacted before the owner tested it"

    result = hub.post(f"{GW}/{row['id']}/test").json()
    assert [(leg["name"], leg["ok"]) for leg in result["legs"]] == [("reach", True), ("sign_in", True)]
    assert result["gateway"]["can_be_primary"] is True
    assert hub.post(f"{GW}/{row['id']}/primary").json()["primary"] == row["id"]
    assert hub.get(f"{GW}/launch").json()["gateway"] == {"id": row["id"], "label": row["label"]}
    assert hub.post(f"{GW}/{row['id']}/use").json()["gateway"]["id"] == row["id"]

    there = hub.post(far_path(row, "/sessions/a%2Fb/rename?q=1%202"), json={"title": "Bună"})
    assert there.status_code == 200 and there.json()["hub"] == "far"
    method, target, headers, body = far.seen[-1]
    assert (method, target) == ("POST", "/sessions/a%2Fb/rename?q=1%202")
    assert json.loads(body) == {"title": "Bună"}
    assert headers["x-admin-token"] == FAR_KEY and OWNER["X-Admin-Token"] not in str(headers)

    assert hub.post(f"{GW}/local/primary").json()["primary"] == "local"
    assert hub.post(f"{GW}/local/use").json()["gateway"]["id"] == "local"
    assert hub.get(f"{GW}/launch").json() == {"gateway": None}


def test_another_hub_on_this_computer_is_added_tested_and_switched_to(hub, far):
    walk_through(hub, far, add(hub, url=far.url))


def test_a_remote_hub_over_https_is_added_tested_and_switched_to(hub, tmp_path, monkeypatch):
    from tests.test_h504_tls_trust import _make_ca, _make_leaf

    ca, key, cert = _make_ca(tmp_path)
    leaf, leaf_key = _make_leaf(tmp_path, key, cert)
    remote = FarHub()
    with serving(remote.app, ssl_certfile=str(leaf), ssl_keyfile=str(leaf_key)) as port:
        row = add(hub, kind="remote", label="Homelab", url=f"https://127.0.0.1:{port}")
        refused = hub.post(f"{GW}/{row['id']}/test").json()
        assert refused["legs"][0]["code"] == "certificate_refused" and not remote.seen
        monkeypatch.setenv("JARVIS_CA_BUNDLE", str(ca))
        walk_through(hub, remote, row)


FAKE_SSH = """\
#!{python}
import json, os, socket, sys, threading
argv = sys.argv[1:]
with open({log!r}, "a", encoding="utf-8") as out:
    out.write(json.dumps(argv) + "\\n")
if os.path.exists({refuse!r}):
    sys.stderr.write(open({refuse!r}, encoding="utf-8").read()); sys.exit(255)
if os.path.exists({hang!r}):
    import time; time.sleep(60)
local, _, rest = argv[argv.index("-L") + 1].partition(":")
host, _, port = rest.partition(":")
server = socket.socket(socket.AF_UNIX); server.bind(local); server.listen()
def pump(a, b):
    try:
        while data := a.recv(65536): b.sendall(data)
    except OSError: pass
    for s in (a, b):
        try: s.shutdown(socket.SHUT_RDWR)
        except OSError: pass
while True:
    near, _ = server.accept()
    far = socket.create_connection((host, int(port)))
    for pair in ((near, far), (far, near)): threading.Thread(target=pump, args=pair, daemon=True).start()
"""


@pytest.fixture
def ssh(tmp_path, monkeypatch):
    from agents.core.security import ssrf

    def resolve(name, *rest, **options):
        if name == "nowhere.example":
            raise socket.gaierror("no such name")
        address = {"box.example": "10.9.8.7", "metadata.example": "169.254.169.254"}.get(name, name)
        return look_up(address, *rest, **options)

    look_up = ssrf.socket.getaddrinfo
    monkeypatch.setattr(ssrf.socket, "getaddrinfo", resolve)
    folder = tmp_path / "bin"
    folder.mkdir()
    log, refuse, hang = folder / "log", folder / "refuse", folder / "hang"
    program = folder / "ssh"
    program.write_text(textwrap.dedent(FAKE_SSH).format(python=sys.executable, log=str(log),
                                                        refuse=str(refuse), hang=str(hang)),
                       encoding="utf-8")
    program.chmod(program.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")
    return type("Ssh", (), {
        "calls": staticmethod(lambda: [json.loads(x) for x in log.read_text().splitlines()]
                              if log.exists() else []),
        "hang": staticmethod(hang.touch),
        "refuse": staticmethod(lambda text: refuse.write_text(text, encoding="utf-8"))})


HOST_KEY = "ssh-ed25519 " + "A" * 68


@ssh_forward_posix
@pytest.mark.enable_socket   # the near end of the forward is a Unix socket, which the guard also blocks
def test_a_hub_behind_ssh_is_added_tested_and_switched_to(hub, far, ssh):
    row = add(hub, kind="ssh", label="Workstation",
              ssh={"host": "box.example", "user": "nerva", "port": 2222, "hub_port": far.port,
                   "host_key": f"[box.example]:2222 {HOST_KEY} owner"})
    assert ssh.calls() == [], "saving a gateway must not connect"
    walk_through(hub, far, row)
    assert len(ssh.calls()) == 2, "one forward for the test, one shared by every later request"
    argv = ssh.calls()[-1]
    options = {argv[i + 1].partition("=")[0]: argv[i + 1].partition("=")[2]
               for i, word in enumerate(argv) if word == "-o"}
    assert argv[:4] == ["-F", os.devnull, "-N", "-T"] and argv[-1] == "box.example"
    assert options["StrictHostKeyChecking"] == "yes" and options["BatchMode"] == "yes"
    assert options["ProxyCommand"] == "none" and options["ForwardAgent"] == "no"
    assert far.seen[-1][2]["host"] == f"127.0.0.1:{far.port}"

    socket_path = argv[argv.index("-L") + 1].partition(":")[0]
    folder = os.path.dirname(socket_path)
    assert stat.S_IMODE(os.stat(folder).st_mode) == 0o700
    hub.delete(f"{GW}/{row['id']}")
    assert not os.path.exists(folder), "removing the gateway must end its SSH forward"


@ssh_forward_posix
@pytest.mark.parametrize("said, code", [
    ("No ED25519 host key is known.\nHost key verification failed.\n", "ssh_host_key"),
    ("nerva@box.example: Permission denied (publickey).\n", "ssh_refused"),
    ("ssh: connect to host box.example port 22: Connection timed out\n", "ssh_unreachable")])
def test_an_ssh_failure_is_named_and_keeps_the_gateway_from_becoming_primary(hub, ssh, said, code):
    ssh.refuse(said)
    row = add(hub, kind="ssh", ssh={"host": "box.example", "user": "nerva"})
    result = hub.post(f"{GW}/{row['id']}/test")
    assert result.json()["ok"] is False and result.json()["legs"][0]["code"] == code
    assert "publickey" not in result.text and "port 22" not in result.text
    assert hub.post(f"{GW}/{row['id']}/primary").json()["error"] == "test_required"


def test_this_hub_is_always_listed_tested_and_never_removed(hub):
    rows = hub.get(GW).json()
    assert [r["id"] for r in rows["gateways"]] == ["local"] and rows["primary"] == "local"
    assert hub.post(f"{GW}/local/test").json()["ok"] is True
    assert hub.delete(f"{GW}/local").json()["error"] == "local_is_permanent"
    assert hub.put(f"{GW}/local", json={"expected_revision": 1, "label": "x"}).status_code == 404
    own = {"kind": "local", "label": "Me again", "url": "http://localhost:8080/"}
    assert hub.post(GW, json=own).json()["error"] == "this_hub"


# ── the test is the gate ─────────────────────────────────────────────

@pytest.mark.parametrize("break_it, code", [
    (lambda far: setattr(far, "key", "rotated"), "access_refused"),
    (lambda far: setattr(far, "user_off", True), "access_off")])
def test_a_hub_that_answers_but_refuses_the_owner_fails_the_second_step(hub, far, break_it, code):
    row = passing(hub, url=far.url)
    hub.post(f"{GW}/{row['id']}/primary")
    break_it(far)
    result = hub.post(f"{GW}/{row['id']}/test").json()
    assert [leg["ok"] for leg in result["legs"]] == [True, False]
    assert result["legs"][1]["code"] == code
    # A primary that fails its test is not opened by the next window, but it stays the owner's
    # choice: an outage while they pressed Test must not lose it.
    assert hub.get(f"{GW}/launch").json() == {"gateway": None}
    assert hub.get(GW).json()["primary"] == row["id"]
    far.key, far.user_off = FAR_KEY, False
    assert hub.post(f"{GW}/{row['id']}/test").json()["ok"] is True
    assert hub.get(f"{GW}/launch").json()["gateway"]["id"] == row["id"]


def test_something_that_is_not_a_hub_or_does_not_answer_fails_the_first_step(hub):
    other = Starlette(routes=[Route("/healthz", lambda r: Response("hello"))])
    with serving(other) as port:
        row = add(hub, url=f"http://127.0.0.1:{port}")
        assert hub.post(f"{GW}/{row['id']}/test").json()["legs"][0]["code"] == "not_a_hub"
    assert hub.post(f"{GW}/{row['id']}/test").json()["legs"][0]["code"] == "gateway_unreachable"


def test_a_passed_test_expires_for_making_primary(hub, far, monkeypatch):
    from agents.core import hub_gateways

    row = passing(hub, url=far.url)
    later = time.time() + hub_gateways.TEST_VALID_SECONDS + 5
    monkeypatch.setattr(hub_gateways.time, "time", lambda: later)
    assert hub.post(f"{GW}/{row['id']}/primary").json()["error"] == "test_required"
    assert hub.post(f"{GW}/{row['id']}/use").status_code == 200


def test_a_changed_address_or_key_is_untested_and_gives_the_primary_role_back(hub, far):
    row = passing(hub, url=far.url)
    hub.post(f"{GW}/{row['id']}/primary")
    named = hub.put(f"{GW}/{row['id']}", json={"expected_revision": 1, "label": "Renamed",
                                               "url": far.url, "headers": []}).json()
    assert named["gateway"]["tested"] and hub.get(GW).json()["primary"] == row["id"]

    moved = hub.put(f"{GW}/{row['id']}",
                    json={"expected_revision": 1, "url": "http://127.0.0.1:1"}).json()["gateway"]
    assert moved["tested"] is False and moved["revision"] == 2
    assert moved["token_set"] is False, "one hub's key must not follow to another address"
    assert hub.get(GW).json()["primary"] == "local"
    stale = hub.put(f"{GW}/{row['id']}", json={"expected_revision": 1, "token": "x"})
    assert stale.status_code == 409 and stale.json()["error"] == "gateway_changed"


def test_new_windows_open_on_the_primary_or_on_the_last_used_gateway(hub, far):
    row = passing(hub, url=far.url)
    hub.post(f"{GW}/{row['id']}/use")
    assert hub.get(f"{GW}/launch").json() == {"gateway": None}
    assert "__NERVA_ASK_GATEWAY__" not in hub.get("/v2/").text
    assert hub.put(f"{GW}/launch", json={"launch_mode": "last_used"}).json()["launch_mode"] == "last_used"
    assert hub.get(f"{GW}/launch").json()["gateway"]["id"] == row["id"]
    page = hub.get("/v2/").text
    assert "__NERVA_ASK_GATEWAY__=true" in page and row["id"] not in page
    hub.post(f"{GW}/local/use")
    assert hub.get(f"{GW}/launch").json() == {"gateway": None}


# ── what is refused ──────────────────────────────────────────────────

@pytest.mark.parametrize("fields, code", [
    ({"kind": "remote", "url": "http://nerva.example.net"}, "https_required"),
    ({"kind": "local", "url": "http://192.168.1.9:8080"}, "not_this_computer"),
    ({"kind": "remote", "url": "https://owner:key@nerva.example.net"}, "invalid_address"),
    ({"kind": "remote", "url": "file:///etc/passwd"}, "invalid_address"),
    ({"kind": "remote", "url": "https://nerva.example.net/a/../b"}, "invalid_address"),
    ({"kind": "cloud", "url": "https://nerva.example.net"}, "invalid_gateway"),
    ({"kind": "ssh", "ssh": {"host": "-oProxyCommand=x", "user": "nerva"}}, "invalid_address"),
    ({"kind": "ssh", "ssh": {"host": "box", "user": "-l"}}, "invalid_gateway"),
    ({"kind": "ssh", "ssh": {"host": "box", "user": "a", "host_key": "trust me"}}, "invalid_gateway"),
    ({"url": "http://127.0.0.1:9", "headers": [{"name": "Cookie", "value": "a"}]}, "invalid_header"),
    ({"url": "http://127.0.0.1:9", "headers": [{"name": "X-A", "value": "a\r\nb"}]}, "invalid_gateway"),
    ({"url": "http://127.0.0.1:9", "label": " "}, "invalid_gateway")])
def test_a_gateway_that_could_leak_a_key_or_run_something_is_refused(hub, fields, code):
    answer = hub.post(GW, json={"kind": "local", "label": "Bad", "token": FAR_KEY, **fields})
    assert answer.status_code == 422 and answer.json()["error"] == code
    assert FAR_KEY not in answer.text and len(hub.get(GW).json()["gateways"]) == 1


def test_a_second_gateway_with_the_same_name_or_address_is_refused(hub):
    add(hub, kind="remote", label="Homelab", url="https://nerva.example.net")
    for label, url, code in (("hOMELAB", "https://other.example.net", "duplicate_label"),
                             ("Other", "https://NERVA.example.net:443/", "duplicate_address"),
                             ("this HUB", "https://other.example.net", "duplicate_label")):
        answer = hub.post(GW, json={"kind": "remote", "label": label, "url": url})
        assert answer.status_code == 409 and answer.json()["error"] == code


def test_only_the_owner_from_this_hubs_own_page_may_use_gateways(hub, far):
    row = passing(hub, url=far.url)
    before = len(far.seen)
    for headers, status in (({"X-Admin-Token": "guest"}, 401),
                            ({"X-Admin-Token": "", "X-User-Token": "guest"}, 401),
                            ({"Origin": "https://evil.example"}, 403),
                            ({"Sec-Fetch-Site": "cross-site"}, 403)):
        for method, path in (("GET", GW), ("POST", GW), ("GET", f"{GW}/launch"),
                             ("POST", f"{GW}/{row['id']}/test"), ("POST", f"{GW}/{row['id']}/use"),
                             ("GET", far_path(row, "/api/nodes")), ("POST", far_path(row, "/chat"))):
            assert hub.request(method, path, headers=headers).status_code == status, (path, headers)
    assert len(far.seen) == before


def test_the_access_key_is_encrypted_at_rest_and_never_sent_to_the_browser(hub, far, home):
    row = passing(hub, url=far.url, headers=[{"name": "CF-Access-Client-Secret", "value": "edge-key"}])
    answers = [hub.get(GW).text, hub.get(f"{GW}/launch").text, json.dumps(row),
               hub.post(f"{GW}/{row['id']}/test").text,
               hub.post(GW, json={"kind": "local", "label": 5, "token": FAR_KEY}).text]
    on_disk = "".join(p.read_text(encoding="utf-8", errors="replace")
                      for p in home.rglob("*") if p.is_file())
    for secret in (FAR_KEY, "edge-key"):
        assert not any(secret in answer for answer in answers) and secret not in on_disk
    assert row["token_set"] is True and row["header_names"] == ["CF-Access-Client-Secret"]
    hub.get(far_path(row, "/api/nodes"))
    assert far.seen[-1][2]["cf-access-client-secret"] == "edge-key"
    # An edit that lists the header without a value keeps it; one that does not drops it.
    kept = hub.put(f"{GW}/{row['id']}", json={"expected_revision": 1, "headers": [
        {"name": "CF-Access-Client-Secret"}, {"name": "X-Edge", "value": "two"}]}).json()["gateway"]
    assert kept["header_names"] == ["CF-Access-Client-Secret", "X-Edge"] and kept["token_set"]


# ── the wire ─────────────────────────────────────────────────────────

def test_nothing_the_far_hub_sends_can_act_as_this_hub(hub, far):
    row = passing(hub, url=far.url)
    page = hub.get(far_path(row, "/api/page"))
    assert "set-cookie" not in page.headers
    assert page.headers["content-security-policy"].startswith("sandbox;")
    assert page.headers["x-content-type-options"] == "nosniff"
    assert hub.get(far_path(row, "/api/script")).headers["content-type"] == "application/octet-stream"
    assert hub.get(far_path(row, "/api/moved")).json()["error"] == "gateway_redirects"
    before = len(far.seen)
    for path in ("/os/", "/v2/chat", "/api/gateways", "/api/auth/session", "/map"):
        assert hub.get(far_path(row, path)).json()["error"] == "page_stays_there", path
    link = hub.get(far_path(row, "/os/"), headers={"Accept": "text/html,*/*"})
    assert link.headers["content-type"].startswith("text/plain") and "own address" in link.text
    for path in ("/api/%2e%2e/admin", "/api/x%5cy"):
        assert hub.get(far_path(row, path)).status_code in (400, 404), path
    assert len(far.seen) == before


def test_this_hubs_credentials_stay_here_and_a_refused_key_is_not_a_sign_in_prompt(hub, far):
    row = passing(hub, url=far.url)
    hub.get(far_path(row, "/api/nodes"), headers={
        "Cookie": "nerva_owner=here", "Authorization": "Bearer here", "X-User-Token": "here",
        "X-CSRF-Token": "here", "X-Forwarded-For": "10.0.0.1", "X-Nerva-Turn-Id": "t1"})
    sent = far.seen[-1][2]
    assert "here" not in str(sent) and "x-forwarded-for" not in sent and sent["x-nerva-turn-id"] == "t1"
    far.key = "rotated"
    refused = hub.get(far_path(row, "/api/nodes"))
    assert refused.status_code == 502 and refused.json()["error"] == "access_refused"
    assert refused.headers["x-nerva-gateway"] == "access_refused"


@pytest.fixture
def live(controls, monkeypatch):
    """This hub on a real socket, for what only a real stream shows."""
    from agents import web

    monkeypatch.setattr(web, "_admin_configured", lambda: True)
    monkeypatch.setattr(web, "_admin_credential_ok", lambda key: key == OWNER["X-Admin-Token"])
    import httpx

    with serving(web.app) as port, httpx.Client(base_url=f"http://127.0.0.1:{port}",
                                                headers=OWNER, timeout=10) as client:
        yield client


@pytest.mark.parametrize("end", ["remove", "edit"])
def test_a_reply_streams_as_it_is_written_and_removing_or_editing_the_gateway_ends_it(live, far, end):
    row = passing(live, url=far.url)
    with live.stream("POST", far_path(row, "/chat/stream"), json={"message": "hi"}) as reply:
        parts = reply.iter_raw()
        assert next(parts) == b"data: first\n\n", "the far hub is still writing the rest"
        if end == "remove":
            assert live.delete(f"{GW}/{row['id']}").status_code == 200
        else:
            live.put(f"{GW}/{row['id']}", json={"expected_revision": 1, "token": "other"})
        assert b"last" not in b"".join(parts)
    gone = live.get(far_path(row, "/api/nodes")).json()["error"]
    assert gone == ("gateway_not_found" if end == "remove" else "test_required")


KILL, PAUSE = "/api/security/kill-switch", "/api/ops/estop"
STOPS = pytest.mark.parametrize("stop, resume", [
    ((KILL, {"engage": True}), (KILL, {"engage": False})),
    ((f"{PAUSE}/engage", {}), (f"{PAUSE}/resume", {}))], ids=["kill-switch", "pause"])


@STOPS
def test_the_emergency_stop_refuses_every_gateway_action_with_the_action_kernel_off(
        hub, far, stop, resume):
    row = passing(hub, url=far.url)
    hub.post(f"{GW}/{row['id']}/primary")
    before = len(far.seen)
    assert hub.post(stop[0], json=stop[1]).status_code == 200

    for method, path, body in (
            ("GET", far_path(row, "/api/nodes"), None), ("POST", far_path(row, "/chat"), {"q": 1}),
            ("POST", f"{GW}/{row['id']}/test", None),
            ("POST", GW, {"kind": "remote", "label": "New", "url": "https://nerva.example.net"}),
            ("PUT", f"{GW}/{row['id']}", {"expected_revision": 1, "token": "other"})):
        answer = hub.request(method, path, json=body)
        assert (answer.status_code, answer.json()["error"]) == (409, "gateway_stopped"), (method, path)
    assert len(far.seen) == before
    blocked = hub.get(f"/api/admin/network/calls?plugin=gateway:{row['id']}").json()["recent"][0]
    assert blocked["allowed"] is False and "stop" in blocked["reason"]
    # The stop is not a failed test, and nothing was saved under it.
    listing = hub.get(GW).json()
    assert [(r["label"], r["tested"]) for r in listing["gateways"]][1:] == [("Second hub", True)]
    assert hub.post(f"{GW}/local/use").status_code == 200, "the way back to this hub stays open"

    assert hub.post(resume[0], json=resume[1]).status_code == 200
    assert hub.get(far_path(row, "/api/nodes")).json()["hub"] == "far"


@STOPS
def test_the_emergency_stop_cuts_a_reply_that_is_still_being_written(live, far, stop, resume):
    row = passing(live, url=far.url)
    with live.stream("POST", far_path(row, "/chat/stream"), json={"message": "hi"}) as reply:
        parts = reply.iter_raw()
        assert next(parts) == b"data: first\n\n"
        assert live.post(stop[0], json=stop[1]).status_code == 200
        assert b"".join(parts) == b""     # it ends while the far hub is still writing
    assert not far.release.is_set()
    assert live.get(far_path(row, "/api/nodes")).json()["error"] == "gateway_stopped"


def test_a_test_that_the_emergency_stop_cut_short_is_not_a_failed_test(live, far):
    row = passing(live, url=far.url)
    asked = threading.Event()

    async def half(request):
        async def body():
            import anyio

            yield b'{"status":'
            asked.set()
            while not far.release.is_set():
                await anyio.sleep(0.01)
        return StreamingResponse(body(), media_type="application/json")

    far.app.router.routes.insert(0, Route("/healthz", half))
    said = []
    waiting = threading.Thread(target=lambda: said.append(live.post(f"{GW}/{row['id']}/test")))
    waiting.start()
    assert asked.wait(10)
    live.post(KILL, json={"engage": True})
    waiting.join(20)
    assert said[0].json()["error"] == "gateway_stopped"
    assert live.get(GW).json()["gateways"][1]["tested"] is True


@pytest.mark.parametrize("broken", ["missing", "unreadable"])
def test_a_hub_that_cannot_read_its_emergency_stop_contacts_no_gateway(hub, far, controls, broken):
    row = passing(hub, url=far.url)
    before = len(far.seen)
    if broken == "missing":
        controls.kill_switch = None
    else:
        controls.kill_switch = SimpleNamespace(is_halted=lambda scope: 1 / 0)
    assert hub.get(far_path(row, "/api/nodes")).json()["error"] == "gateway_stopped"
    assert len(far.seen) == before


def test_a_refusal_of_the_action_kernel_reaches_gateways_too(hub, far, monkeypatch):
    from agents.core import http_client

    row = passing(hub, url=far.url)
    before = len(far.seen)
    monkeypatch.setattr(http_client, "_EGRESS_KERNEL_HOOK", lambda *a: "over budget")
    assert hub.get(far_path(row, "/api/nodes")).json()["error"] == "gateway_blocked"
    assert hub.post(f"{GW}/{row['id']}/test").json()["ok"] is False
    assert len(far.seen) == before


def test_saving_a_gateway_asks_the_action_kernel_for_new_access(hub, monkeypatch):
    from agents.core.routers import security

    asked = []
    monkeypatch.setattr(security, "_admin_kernel_denial",
                        lambda orch, kind, *rest: asked.append(kind) or "no")
    row = {"kind": "remote", "label": "New", "url": "https://nerva.example.net"}
    answer = hub.post(GW, json=row)
    assert (answer.status_code, answer.json()["error"]) == (403, "kernel_denied")
    assert asked == ["admin.capability_issue"] and len(hub.get(GW).json()["gateways"]) == 1


# ── the SSH connection is a connection too ───────────────────────────

@ssh_forward_posix
@pytest.mark.parametrize("refuse, host, code", [
    ("stop", "box.example", "gateway_stopped"), ("kernel", "box.example", "gateway_blocked"),
    ("websites", "box.example", "gateway_blocked"), ("", "metadata.example", "gateway_blocked"),
    ("", "169.254.169.254", "gateway_blocked"), ("", "nowhere.example", "ssh_unreachable")])
def test_ssh_is_not_started_for_a_host_this_hub_refuses(hub, ssh, monkeypatch, refuse, host, code):
    from agents.core import http_client

    row = add(hub, kind="ssh", ssh={"host": host, "user": "nerva", "port": 2222})
    if refuse == "stop":
        hub.post(KILL, json={"engage": True})
    elif refuse == "kernel":
        monkeypatch.setattr(http_client, "_EGRESS_KERNEL_HOOK",
                            lambda plugin, method, url, asked: asked == host and "over budget")
    elif refuse == "websites":
        monkeypatch.setenv("JARVIS_WEB_BLOCKED_DOMAINS", host)
    answer = hub.post(f"{GW}/{row['id']}/test").json()
    assert (answer.get("error") or answer["legs"][0]["code"]) == code
    assert ssh.calls() == []
    ledger = hub.get(f"/api/admin/network/calls?plugin=gateway:{row['id']}").json()["recent"]
    assert [(e["host"], e["port"], e["method"], e["allowed"]) for e in ledger] == [
        (host, 2222, "SSH", False)]


@ssh_forward_posix
@pytest.mark.enable_socket
def test_the_network_monitor_names_the_machine_that_ssh_contacts(hub, far, ssh):
    row = passing(hub, kind="ssh", ssh={"host": "box.example", "user": "nerva", "port": 2222,
                                        "hub_port": far.port})
    ledger = hub.get(f"/api/admin/network/calls?plugin=gateway:{row['id']}").json()["recent"]
    assert [(e["host"], e["port"], e["allowed"]) for e in ledger if e["method"] == "SSH"] == [
        ("box.example", 2222, True)]


@ssh_forward_posix
@pytest.mark.enable_socket
@pytest.mark.parametrize("asked", ["a test", "a window's request"])
@pytest.mark.parametrize("end", ["remove", "edit", "stop"])
def test_an_ssh_host_that_does_not_answer_does_not_hold_up_the_owner(live, far, ssh, asked, end):
    row = passing(live, kind="ssh", ssh={"host": "box.example", "user": "nerva", "hub_port": far.port})
    if asked == "a window's request":     # the forward is gone, so the next request starts it again
        assert live.get(far_path(row, "/api/nodes")).status_code == 200
        live.put(f"{GW}/{row['id']}", json={"expected_revision": 1, "token": FAR_KEY,
                                            "headers": [{"name": "X-Edge", "value": "1"}]})
        assert live.post(f"{GW}/{row['id']}/test").json()["ok"]
    started = len(ssh.calls())
    ssh.hang()
    said = {}

    def ask():
        import httpx

        method, path = (("POST", f"{GW}/{row['id']}/test") if asked == "a test"
                        else ("GET", far_path(row, "/api/nodes")))
        said["answer"] = httpx.request(method, f"{live.base_url}{path}", headers=OWNER, timeout=30)

    waiting = threading.Thread(target=ask)
    waiting.start()
    until = time.monotonic() + 10
    while len(ssh.calls()) == started and time.monotonic() < until:
        time.sleep(0.01)
    assert len(ssh.calls()) == started + 1
    began = time.monotonic()
    if end == "remove":
        assert live.delete(f"{GW}/{row['id']}").status_code == 200
    elif end == "edit":
        revision = live.get(GW).json()["gateways"][1]["revision"]
        assert live.put(f"{GW}/{row['id']}", json={"expected_revision": revision, "token": "x"}
                        ).status_code == 200
    else:
        live.post(KILL, json={"engage": True})
    waiting.join(30)
    assert time.monotonic() - began < 5, "it waited for the SSH host"
    assert said["answer"].json()["error"] == ("gateway_stopped" if end == "stop" else "gateway_closed")


# ── restart and damage ───────────────────────────────────────────────

def test_saved_gateways_survive_a_restart_and_a_damaged_entry_is_set_aside(hub, far, home):
    from agents.core import hub_gateways

    row = passing(hub, url=far.url)
    hub.post(f"{GW}/{row['id']}/primary")
    path = home / "gateways.json"
    saved = json.loads(path.read_text(encoding="utf-8"))
    broken = {"id": "gw_0123456789abcdef", "kind": "teleport", "label": "Old\u202ebox", "revision": 1}
    twin = {**saved["gateways"][0], "id": "gw_ffffffffffffffff"}
    saved["gateways"] += [broken, twin, "nonsense"]
    path.write_text(json.dumps(saved), encoding="utf-8")
    hub_gateways._registries.clear()          # a new process

    listing = hub.get(GW).json()
    assert [r["id"] for r in listing["gateways"]] == ["local", row["id"]]
    assert listing["primary"] == row["id"]
    assert [q["label"] for q in listing["quarantined"]] == ["Oldbox", "Second hub", ""]
    assert hub.get(far_path(row, "/api/nodes")).status_code == 200
    hub.put(f"{GW}/launch", json={"launch_mode": "last_used"})      # a later save keeps them
    assert broken in [q["entry"] for q in json.loads(path.read_text(encoding="utf-8"))["quarantined"]]

    path.write_text("{ not json", encoding="utf-8")
    listing = hub.get(GW).json()
    assert listing["damaged"] is True and listing["primary"] == "local"
    assert (home / "gateways.json.corrupt").read_text(encoding="utf-8") == "{ not json"


def test_a_key_is_sent_only_to_the_address_it_was_saved_for(hub, far, home):
    row = passing(hub, url=far.url)
    other = FarHub()
    with serving(other.app) as port:
        path = home / "gateways.json"
        path.write_text(path.read_text(encoding="utf-8").replace(far.url, f"http://127.0.0.1:{port}"),
                        encoding="utf-8")
        refused = hub.get(far_path(row, "/api/nodes"))
        assert refused.json()["error"] == "access_unreadable"
        assert hub.post(f"{GW}/{row['id']}/test").json()["ok"] is False
        assert other.seen == []


def test_a_primary_written_into_the_file_without_a_test_is_not_opened(hub, home):
    row = add(hub, kind="remote", url="https://nerva.example.net")
    path = home / "gateways.json"
    saved = json.loads(path.read_text(encoding="utf-8"))
    saved["primary"] = row["id"]
    path.write_text(json.dumps(saved), encoding="utf-8")
    assert hub.get(GW).json()["primary"] == "local"
    assert hub.get(f"{GW}/launch").json() == {"gateway": None}


def test_the_addresses_an_owner_types_reach_private_networks_but_never_cloud_metadata():
    from agents.core.security.ssrf import resolve_and_validate

    for host in ("192.168.1.9", "100.101.102.103", "fd12::1", "127.0.0.1", "93.184.216.34"):
        assert resolve_and_validate(host, mode="owner")[1] is None, host
    for host in ("169.254.169.254", "100.100.100.200", "fd00:ec2::254", "fe80::1", "224.0.0.1",
                 "0.0.0.0"):
        assert resolve_and_validate(host, mode="owner")[1], host


@pytest.mark.parametrize("address", ["100.100.100.200", "fd00:ec2::254", "169.254.169.254",
                                     "::ffff:100.100.100.200"])
def test_a_name_that_leads_to_cloud_metadata_is_refused_like_its_address(monkeypatch, address):
    from agents.core.security import ssrf

    family = socket.AF_INET6 if ":" in address else socket.AF_INET
    monkeypatch.setattr(ssrf.socket, "getaddrinfo",
                        lambda *a, **k: [(family, socket.SOCK_STREAM, 6, "", (address, 0))])
    assert ssrf.resolve_and_validate("hub.example.net", mode="owner")[1]


def test_ssh_is_reported_missing_when_this_hub_has_none(hub, monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name: None)
    row = add(hub, kind="ssh", ssh={"host": "127.0.0.1", "user": "nerva"})
    assert hub.post(f"{GW}/{row['id']}/test").json()["legs"][0]["code"] == "ssh_missing"
