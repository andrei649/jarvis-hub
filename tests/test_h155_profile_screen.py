"""H155: the owner manages the jobs, skills and sessions of another local profile from one hub."""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from agents.core import profile_endpoint as endpoint
from agents.core.paths import data_root

ROOT = Path(__file__).resolve().parents[1]
URL = "/api/admin/local-profiles"
INSTALL = "a" * 32
TOKEN = "X-Profile-Token"


# ── two real hubs ─────────────────────────────────────────────────────────────


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class Hub:
    """``serve.py`` on one profile, with its own port and its own owner key."""

    def __init__(self, home: Path, profile: str):
        from agents.core.checkpoint import CheckpointManager

        env = {k: v for k, v in os.environ.items() if not k.startswith(("JARVIS_", "NERVA_"))}
        env.update(JARVIS_HOME=str(home), JARVIS_PROFILE=profile, JARVIS_TESTING="1", TZ="UTC",
                   PYTHON_DOTENV_DISABLED="1")
        self.key, self.port = f"owner-of-{profile}", _free_port()
        self.root = data_root(env)
        # The same conversation id in both profiles: only the chosen one may change.
        (self.root / "checkpoints").mkdir(parents=True)
        store = CheckpointManager(str(self.root / "checkpoints" / "checkpoints.db"))
        store.initialize()
        for sid in ("shared-chat", f"only-{profile}"):
            store.create_session_record(sid)
            store.update_session(sid, turn_count=1)
        store._conn.close()
        self.log = home.parent / f"{profile}.log"
        env.update(JARVIS_PORT=str(self.port), JARVIS_HOST="127.0.0.1", JARVIS_ADMIN_TOKEN=self.key,
                   # Two keys on one hub: the owner's opens everything the guest's does.
                   **({"JARVIS_USER_TOKEN": "guest-of-studio"} if profile == "studio" else {}),
                   JARVIS_ACTION_KERNEL="1")      # what switching a skill back on is approved through
        with self.log.open("wb") as log:
            self.proc = subprocess.Popen([sys.executable, str(ROOT / "serve.py")], cwd=ROOT, env=env,
                                         stdin=subprocess.DEVNULL, stdout=log, stderr=log)

    def ready(self) -> Hub:
        for _ in range(1200):
            if self.proc.poll() is not None:
                break
            try:
                if self("GET", "/healthz")[0] == 200:
                    return self
            except OSError:
                time.sleep(0.1)
        raise AssertionError(self.log.read_text(encoding="utf-8", errors="replace")[-3000:])

    def __call__(self, method: str, path: str, body=None, **headers) -> tuple[int, dict]:
        sent = {"X-Admin-Token": self.key, "Content-Type": "application/json",
                **{k.replace("_", "-"): v for k, v in headers.items()}}
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", method=method, headers=sent,
                                         data=None if body is None else json.dumps(body).encode())
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(request, timeout=60) as reply:
                return reply.status, json.load(reply)
        except urllib.error.HTTPError as refused:
            return refused.code, json.load(refused)

    def manage(self, name: str, area: str, action: str = "", *, key: str | None = None, **body) -> tuple[int, dict]:
        """What the Profiles screen sends to the hub it was opened on."""
        headers = {} if key is None else {"X_Profile_Token": key}
        if action:
            return self("POST", f"{URL}/{name}/{area}/{action}", body, **headers)
        query = "&".join(f"{k}={v}" for k, v in body.items())
        return self("GET", f"{URL}/{name}/{area}" + (f"?{query}" if query else ""), **headers)

    def stop(self) -> None:
        self.proc.terminate()
        try:
            self.proc.wait(20)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(20)


@pytest.fixture(scope="module")
def hubs(tmp_path_factory):
    home = tmp_path_factory.mktemp("h155") / "home"
    started = []
    try:
        for profile in ("default", "studio"):
            started.append(Hub(home, profile))
        a, b = (hub.ready() for hub in started)
        for hub in (a, b):
            status, made = hub("POST", "/api/jobs", {"name": "Water the plants", "schedule_text": "every day at 9am",
                                                     "action": {"type": "remind", "message": "water"}, "first_run": False})
            assert status == 201, made
            hub.job = made["job"]["id"]
        yield a, b
    finally:
        for hub in started:
            hub.stop()


def _state(hub: Hub) -> dict:
    """What the profile's own screens show."""
    jobs = hub("GET", "/api/jobs")[1]["jobs"]
    skills = hub("GET", "/skills")[1]["skills"]
    live = hub("GET", "/sessions/page")[1]["sessions"]
    return {"jobs": {j["id"]: j["runnable"] for j in jobs},
            "off": sorted(n for n, s in skills.items() if s["disabled"]),
            "sessions": {s["id"]: s["title"] for s in live}}


def test_the_owner_manages_a_second_profiles_job_skill_and_session_from_one_hub(hubs):
    a, b = hubs
    before = _state(a)
    listed = a("GET", URL)[1]
    assert {p["name"] for p in listed["profiles"] if p["origin"]} == {"default", "studio"}

    status, jobs = a.manage("studio", "jobs", key=b.key)
    assert (status, jobs["profile"], jobs["status"]) == (200, "studio", 200)
    assert [j["id"] for j in jobs["body"]["jobs"]] == [b.job] and b.job != a.job
    assert a.manage("studio", "jobs", "pause", key=b.key, id=b.job)[1]["body"]["ok"] is True
    assert _state(b)["jobs"] == {b.job: False}
    assert a.manage("studio", "jobs", "resume", key=b.key, id=b.job)[1]["status"] == 200
    assert _state(b)["jobs"] == {b.job: True}

    skills = a.manage("studio", "skills", key=b.key)[1]["body"]["skills"]
    skill = next(n for n, s in sorted(skills.items()) if not s["essential"] and not s["disabled"])
    off = a.manage("studio", "skills", "switch", key=b.key, skill=skill, enabled=False)[1]
    assert off["status"] == 200 and off["body"]["changed"] == [skills[skill]["name"]]
    assert _state(b)["off"] == [skill]
    # Back on is the profile's own approval: a task on its queue, and still off until then.
    on = a.manage("studio", "skills", "switch", key=b.key, skill=skill, enabled=True)[1]
    assert (on["status"], on["body"]["status"]) == (202, "pending") and _state(b)["off"] == [skill]

    rows = a.manage("studio", "sessions", key=b.key)[1]["body"]["sessions"]
    assert {r["id"] for r in rows} >= {"shared-chat", "only-studio"} and "only-default" not in str(rows)
    assert a.manage("studio", "sessions", "rename", key=b.key, id="shared-chat", title="Studio plan")[1]["status"] == 200
    assert _state(b)["sessions"]["shared-chat"] == "Studio plan"
    assert a.manage("studio", "sessions", "archive", key=b.key, id="shared-chat")[1]["status"] == 200
    assert "shared-chat" not in _state(b)["sessions"]
    away = a.manage("studio", "sessions", key=b.key, archived="true")[1]["body"]["sessions"]
    assert [r["id"] for r in away] == ["shared-chat"]
    assert a.manage("studio", "sessions", "unarchive", key=b.key, id="shared-chat")[1]["status"] == 200
    assert "shared-chat" in _state(b)["sessions"]

    # The approval waits in the profile the owner is managing, not in the hub the screen was opened on.
    asked = [[t["id"] for t in hub("GET", "/autonomy/tasks")[1]["tasks"] if skills[skill]["name"] in t["title"]]
             for hub in hubs]
    assert asked == [[], [on["body"]["task_id"]]]

    assert _state(a) == before          # the hub the screen was opened on kept its own


def test_a_job_is_run_once_and_deleted_in_the_other_profile(hubs):
    a, b = hubs
    made = b("POST", "/api/jobs", {"name": "Once", "schedule_text": "every day at 9am", "first_run": False,
                                   "action": {"type": "remind", "message": "hello"}})[1]["job"]["id"]
    first = a.manage("studio", "jobs", "run", key=b.key, id=made, request="one-press")[1]
    again = a.manage("studio", "jobs", "run", key=b.key, id=made, request="one-press")[1]
    assert first["status"] == 202 and first["body"]["request"]["id"] == again["body"]["request"]["id"]
    assert a.manage("studio", "jobs", "delete", key=b.key, id=made)[1]["status"] == 200
    assert made not in _state(b)["jobs"]


def test_the_other_profile_decides_with_its_own_key_and_never_with_this_hubs(hubs):
    a, b = hubs
    before = _state(b)
    for key in (None, a.key):
        status, answer = a.manage("studio", "jobs", key=key)
        assert (status, answer["status"]) == (200, 401)          # the target's own refusal, not this hub's
        assert a.manage("studio", "jobs", "pause", key=key, id=b.job)[1]["status"] == 401
        assert "Water" not in json.dumps(answer)
    assert _state(b) == before
    # Without this hub's owner nothing is relayed, even with the other profile's key.
    assert a("GET", f"{URL}/studio/jobs", X_Admin_Token="wrong", X_Profile_Token=b.key)[0] == 401
    for name in ("default", "studio"):
        assert b.key not in (a if name == "default" else b).log.read_text(encoding="utf-8", errors="replace")


def _failed_sign_ins(hub: Hub) -> list[dict]:
    found = hub("GET", "/api/admin/audit?limit=200")
    assert found[0] == 200, found
    return [json.loads(row["summary"]) for row in found[1]["rows"] if row["event_type"] == "auth_failure"]


def test_managing_with_the_right_owner_key_leaves_no_failed_sign_in(hubs):
    a, b = hubs
    before = _failed_sign_ins(b)
    for area in ("jobs", "skills", "sessions"):
        assert a.manage("studio", area, key=b.key)[1]["status"] == 200
    assert a.manage("studio", "jobs", "resume", key=b.key, id=b.job)[1]["status"] == 200
    time.sleep(0.3)                     # the audit writes its rows in the background
    assert _failed_sign_ins(b) == before
    # Rows of the user kind are merged for a while, so one from an earlier test would hide a new
    # one from the line above. No test of this file sends a wrong user key: there is none at all.
    assert [row for row in before if row["tier"] == "user"] == []
    # The same reading does see a wrong key.
    assert a.manage("studio", "jobs", key="not-the-key")[1]["status"] == 401
    for _ in range(50):
        if _failed_sign_ins(b) != before:
            break
        time.sleep(0.1)
    assert _failed_sign_ins(b) != before


def test_a_stopped_or_unknown_profile_is_named_and_gets_nothing(hubs):
    a, _ = hubs
    data_root({"JARVIS_HOME": str(a.root), "JARVIS_PROFILE": "asleep"}).mkdir(parents=True)
    status, refused = a.manage("asleep", "jobs", key="k")
    assert (status, refused["error"]) == (503, "profile_not_running")
    assert a.manage("nobody", "jobs", key="k")[0] == 404
    assert a.manage("Not A Name".replace(" ", "%20"), "jobs", key="k")[0] == 404


# ── what is on the wire, with a listener in the profile's place ───────────────


class Stub(ThreadingHTTPServer):
    """A listener that answers the identity probe as *run* and records each request."""

    daemon_threads = True

    def __init__(self, reply=(200, b'{"jobs": []}'), *, drop_after_probe=False):
        self.run, self.seen, self.connections, self.takes = "", [], 0, "owner"
        self.reply, self.drop = reply, drop_after_probe
        super().__init__(("127.0.0.1", 0), _Stub)
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def process_request(self, request, client_address):
        self.connections += 1
        super().process_request(request, client_address)


class _Stub(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _answer(self):
        size = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(size)
        self.server.seen.append((self.command, self.path, dict(self.headers.items()), body))
        probe = self.path == "/healthz"
        status, raw = (200, b"{}") if probe else self.server.reply
        if raw is None:                     # the request arrived, the answer never comes
            self.close_connection = True
            return
        self.send_response(status)
        if probe:
            self.send_header(endpoint.HEADER, self.server.run)
            if self.server.takes:
                self.send_header(endpoint.KEY_HEADER, self.server.takes)
        if status == 302:
            self.send_header("Location", "http://127.0.0.1:9/elsewhere")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)
        self.close_connection = self.close_connection or (probe and self.server.drop)

    do_GET = do_POST = do_PATCH = do_DELETE = _answer


@pytest.fixture
def screen(tmp_path, monkeypatch):
    """This hub's own app, and a function that puts a listener behind the profile ``studio``."""
    from agents import web

    home = {"JARVIS_HOME": str(tmp_path / "home"), "JARVIS_PROFILE": "default"}
    studio = {**home, "JARVIS_PROFILE": "studio"}
    data_root(studio).mkdir(parents=True)
    monkeypatch.setattr(web, "ADMIN_TOKEN", "this-hubs-owner")
    monkeypatch.setattr(web.app.state, "profile_inventory", (home, INSTALL), raising=False)
    client = TestClient(web.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    client.headers["X-Admin-Token"] = "this-hubs-owner"
    opened = []

    def behind(**kwargs):
        stub, state = Stub(**kwargs), SimpleNamespace()
        record = endpoint.publish(state, studio, stub.server_address[1], installation=INSTALL)
        record.__enter__()
        opened.append((record, stub))
        stub.run, stub.host = state.profile_run, f"{state.profile_host}:{stub.server_address[1]}"
        return stub

    yield client, behind
    for record, stub in opened:
        record.__exit__(None, None, None)
        stub.shutdown()
        stub.server_close()


def test_the_other_hub_gets_its_own_key_and_name_and_nothing_of_this_browser(screen):
    client, behind = screen
    stub = behind()
    client.cookies.set("nerva_session", "this-browsers-cookie")
    reply = client.post(f"{URL}/studio/jobs/pause", json={"id": "job-1"},
                        headers={TOKEN: "studio-owner", "X-User-Token": "this-hubs-user",
                                 "X-CSRF-Token": "this-csrf", "Authorization": "Bearer this-bearer"})
    assert reply.status_code == 200 and "no-store" in reply.headers["cache-control"]
    probe, sent = stub.seen
    assert probe[:2] == ("GET", "/healthz") and "studio-owner" not in str(probe)
    assert sent[:2] == ("POST", "/api/jobs/job-1/pause")
    headers = {k.lower(): v for k, v in sent[2].items()}
    assert headers["host"] == stub.host and headers[endpoint.HEADER.lower()] == stub.run
    assert headers["x-admin-token"] == "studio-owner"
    assert "this-" not in str(stub.seen)
    assert stub.connections == 1            # the process that proved its identity is the one that got the key


KEYS = ("x-admin-token", "x-user-token")


@pytest.mark.parametrize("takes, sent_as", [
    ("owner", ["x-admin-token"]), ("user", ["x-user-token"]), ("none", []),
    (None, [*KEYS]),                    # a hub started before it could say
])
def test_the_key_is_sent_only_as_the_kind_the_other_hub_takes(screen, takes, sent_as):
    client, behind = screen
    stub = behind()
    stub.takes = takes
    assert client.get(f"{URL}/studio/jobs", headers={TOKEN: "studio-key"}).status_code == 200
    headers = {k.lower(): v for k, v in stub.seen[1][2].items()}
    assert [k for k in KEYS if k in headers] == sent_as
    assert ("studio-key" in str(stub.seen)) is bool(sent_as)


@pytest.mark.parametrize("owner, user, takes", [
    ("own", "use", "owner"), ("own", "", "owner"), ("", "use", "user"), ("", "", "none"),
])
def test_a_hub_says_which_kind_of_key_it_takes_and_accepts_that_one(screen, monkeypatch, owner, user, takes):
    from agents import web
    from agents.core import profile_relay

    client, _ = screen
    client.headers.pop("X-Admin-Token")
    monkeypatch.setattr(web, "ADMIN_TOKEN", owner)
    monkeypatch.setattr(web, "USER_TOKEN", user)
    for name in ("JARVIS_ADMIN_TOKEN", "JARVIS_USER_TOKEN"):
        monkeypatch.setenv(name, "")
    monkeypatch.setattr(web, "_ever_configured", lambda scope: False)
    monkeypatch.setattr(web.app.state, "profile_run", "run-1", raising=False)
    noted = []
    monkeypatch.setattr(web, "_note_wrong_secret", lambda *a, **k: noted.append(a))
    monkeypatch.setattr(web, "_refuse_row", lambda *a, **k: noted.append(a))
    said = client.get("/healthz", headers={endpoint.HEADER: "probe"})
    assert said.headers[endpoint.KEY_HEADER] == takes
    sent = profile_relay.key_headers(takes, owner or user or "ignored")
    # An owner route and a user route of the screen's own list.
    assert client.get("/api/admin/local-profiles", headers=sent).status_code not in (401, 403)
    assert client.get("/skills", headers=sent).status_code not in (401, 403)
    assert noted == []


def test_only_this_computer_is_told_which_kind_of_key_a_hub_takes(screen, monkeypatch):
    from agents import web

    client, _ = screen
    monkeypatch.setattr(web.app.state, "profile_run", "run-1", raising=False)
    remote = TestClient(web.app, base_url="http://127.0.0.1", client=("192.0.2.1", 50000))
    for reply in (remote.get("/healthz", headers={endpoint.HEADER: "probe"}), client.get("/healthz"),
                  client.get("/healthz", headers={endpoint.HEADER: "probe", "X-Forwarded-For": "127.0.0.1"}),
                  client.get("/healthz", headers={endpoint.HEADER: "probe", "Host": "evil.test"})):
        assert endpoint.KEY_HEADER not in reply.headers and endpoint.HEADER not in reply.headers


def test_a_replaced_hub_never_receives_the_key_or_the_change(screen):
    client, behind = screen
    stub = behind()
    stub.run = "somebody-else"
    refused = client.post(f"{URL}/studio/jobs/pause", json={"id": "job-1"}, headers={TOKEN: "studio-owner"})
    assert (refused.status_code, refused.json()["error"]) == (503, "profile_unavailable")
    assert [row[1] for row in stub.seen] == ["/healthz"] and "studio-owner" not in str(stub.seen)


def test_a_connection_lost_after_the_identity_check_is_not_opened_again(screen):
    client, behind = screen
    stub = behind(drop_after_probe=True)
    refused = client.post(f"{URL}/studio/jobs/pause", json={"id": "job-1"}, headers={TOKEN: "studio-owner"})
    assert refused.status_code in (503, 504)
    assert stub.connections == 1 and "studio-owner" not in str(stub.seen)


def test_a_lost_answer_to_a_change_says_it_may_have_happened(screen):
    client, behind = screen
    behind(reply=(200, None))
    lost = client.post(f"{URL}/studio/jobs/delete", json={"id": "job-1"}, headers={TOKEN: "k"})
    assert (lost.status_code, lost.json()["error"]) == (504, "outcome_unknown")
    read = client.get(f"{URL}/studio/jobs", headers={TOKEN: "k"})
    assert (read.status_code, read.json()["error"]) == (503, "profile_unavailable")


@pytest.mark.parametrize("raw", [b"x" * (4 * 1024 * 1024 + 1), b"<html>", b"[1]", b"\xff\xfe"])
def test_an_answer_that_is_too_large_or_not_an_object_is_refused_whole(screen, raw):
    client, behind = screen
    behind(reply=(200, raw))
    refused = client.get(f"{URL}/studio/jobs", headers={TOKEN: "k"})
    assert (refused.status_code, refused.json()["error"]) == (502, "unreadable_answer")


def test_a_redirect_is_not_followed(screen):
    client, behind = screen
    stub = behind(reply=(302, b"{}"))
    assert client.get(f"{URL}/studio/jobs", headers={TOKEN: "k"}).json()["status"] == 302
    assert len(stub.seen) == 2


@pytest.mark.parametrize("path, body", [
    ("jobs/create", {"id": "a"}), ("jobs/archive", {"id": "a"}), ("chat/send", {"id": "a"}),
    ("sessions/delete", {"id": "a"}), ("skills/install", {"skill": "a", "enabled": True}),
    ("jobs/pause", {}), ("jobs/pause", {"id": "../../admin"}), ("jobs/pause", {"id": "a/../b"}),
    ("jobs/pause", {"id": ".."}), ("jobs/pause", {"id": "a?b=1"}), ("jobs/pause", {"id": "a\r\nX: 1"}),
    ("jobs/pause", {"id": "a" * 129}), ("jobs/pause", {"id": "a", "path": "/chat"}),
    ("jobs/pause", {"id": "a", "title": "ignored?"}),
    ("sessions/rename", {"id": "a"}), ("sessions/rename", {"id": "a", "title": "x" * 401}),
    ("skills/switch", {"skill": "a"}), ("skills/switch", {"enabled": False}),
    ("skills/switch", {"skill": "a", "enabled": "no"}),
])
def test_only_the_listed_operations_reach_another_profile(screen, path, body):
    client, behind = screen
    stub = behind()
    refused = client.post(f"{URL}/studio/{path}", json=body, headers={TOKEN: "studio-owner"})
    unknown = path in ("jobs/create", "jobs/archive", "sessions/delete", "skills/install")
    assert refused.status_code == (404 if unknown else 422) and stub.seen == []
    assert refused.json().get("detail") != "Not Found"
    assert "studio-owner" not in refused.text


def test_only_the_direct_local_owner_can_manage_another_profile(screen):
    from agents import web

    client, behind = screen
    stub = behind()
    refused = [
        client.get(f"{URL}/studio/jobs", headers={"X-Admin-Token": "guess"}),
        client.get(f"{URL}/studio/jobs", headers={"X-Forwarded-For": "127.0.0.1"}),
        client.post(f"{URL}/studio/jobs/pause", json={"id": "a"}, headers={"Origin": "http://localhost:9001"}),
    ]
    remote = TestClient(web.app, base_url="http://127.0.0.1", client=("192.0.2.1", 50000))
    remote.headers["X-Admin-Token"] = "this-hubs-owner"
    refused.append(remote.get(f"{URL}/studio/jobs"))
    assert all(r.status_code in (400, 401, 403) for r in refused) and stub.seen == []
    bad = client.get(f"{URL}/studio/jobs", headers={TOKEN: "two words"})
    assert bad.status_code == 422 and "two words" not in bad.text and stub.seen == []


def test_the_key_is_masked_if_a_request_is_ever_logged():
    from agents.core.security.log_redaction import scrub_credentials, scrub_record

    assert "studio-owner" not in scrub_credentials(f"headers {TOKEN}: studio-owner")
    assert "studio-owner" not in str(scrub_record({TOKEN: "studio-owner"}))


def test_a_slow_profile_does_not_hold_this_hub(screen, monkeypatch):
    from agents.core import profile_relay

    client, behind = screen
    monkeypatch.setattr(profile_relay, "DEADLINE", 0.3)
    stub = behind()

    def trickle(handler):
        handler.server.seen.append(handler.path)
        if handler.path == "/healthz":
            handler.send_response(200)
            handler.send_header(endpoint.HEADER, stub.run)
            handler.send_header("Content-Length", "0")
            handler.end_headers()
            return
        handler.send_response(200)
        handler.send_header("Content-Length", "1000")
        handler.end_headers()
        try:
            for _ in range(40):                 # each byte arrives in time, the whole never does
                handler.wfile.write(b" ")
                time.sleep(0.05)
        except OSError:
            pass

    monkeypatch.setattr(_Stub, "do_GET", trickle)
    started = time.monotonic()
    refused = client.get(f"{URL}/studio/jobs", headers={TOKEN: "k"})
    assert refused.status_code == 503 and time.monotonic() - started < 1.5


def test_another_program_on_the_port_cannot_hold_the_identity_check(screen, monkeypatch):
    client, behind = screen
    behind()

    def trickle(handler):                       # no identity, and a body that never ends
        handler.send_response(200)
        handler.send_header("Content-Length", "1000")
        handler.end_headers()
        try:
            for _ in range(40):
                handler.wfile.write(b" ")
                time.sleep(0.05)
        except OSError:
            pass

    monkeypatch.setattr(_Stub, "do_GET", trickle)
    started = time.monotonic()
    refused = client.get(f"{URL}/studio/jobs", headers={TOKEN: "k"})
    assert (refused.status_code, refused.json()["error"]) == (503, "profile_unavailable")
    assert time.monotonic() - started < 1.5


def _drip(handler, identity: str = ""):
    """Answer with headers that keep coming, each one in time, and never end."""
    raw = "HTTP/1.1 200 OK\r\n" + (f"{endpoint.HEADER}: {identity}\r\n" if identity else "") + "X-Slow: "
    try:
        handler.wfile.write(raw.encode())
        for _ in range(60):
            handler.wfile.write(b"x")
            time.sleep(0.05)
    except OSError:
        pass
    handler.close_connection = True


@pytest.mark.parametrize("where", ["identity check", "answer", "change"])
def test_headers_that_never_end_cannot_outlast_the_time_limit(screen, monkeypatch, where):
    from agents.core import profile_relay

    client, behind = screen
    monkeypatch.setattr(profile_relay, "DEADLINE", 0.4)
    stub = behind()
    plain = _Stub._answer

    def answer(handler):
        if where == "identity check":
            _drip(handler, stub.run)
        elif handler.path == "/healthz":
            plain(handler)
        else:
            _drip(handler)

    monkeypatch.setattr(_Stub, "do_GET", answer)
    monkeypatch.setattr(_Stub, "do_POST", answer)
    started = time.monotonic()
    if where == "change":
        refused = client.post(f"{URL}/studio/jobs/pause", json={"id": "a"}, headers={TOKEN: "k"})
    else:
        refused = client.get(f"{URL}/studio/jobs", headers={TOKEN: "k"})
    assert time.monotonic() - started < 1.5
    expected = (504, "outcome_unknown") if where == "change" else (503, "profile_unavailable")
    assert (refused.status_code, refused.json()["error"]) == expected


def test_headers_that_never_end_do_not_hold_the_profile_list(screen, monkeypatch):
    client, behind = screen
    behind()
    monkeypatch.setattr(_Stub, "do_GET", _drip)
    started = time.monotonic()
    listed = client.get(URL)
    assert time.monotonic() - started < 1.8
    assert {p["name"]: p["origin"] for p in listed.json()["profiles"]}["studio"] is None
