"""Only verified local profile origins appear in the owner's desktop picker."""
from __future__ import annotations

import re
from types import SimpleNamespace

from fastapi.testclient import TestClient

from agents.core import profile_endpoint as endpoint
from agents.core.paths import data_root

URL = "/api/admin/local-profiles"
INSTALL = "a" * 32


def test_origins_separate_directories_and_installations_but_survive_restart(tmp_path):
    home = {"JARVIS_HOME": str(tmp_path / "home")}
    named = {**home, "JARVIS_PROFILE": "studio"}
    state = SimpleNamespace()
    with endpoint.publish(state, home, 8001, installation=INSTALL):
        first = state.profile_host
        assert re.fullmatch(r"nerva-[0-9a-f]{32}\.localhost", first)
        assert endpoint.read(home)[0] == 8001
        assert state.profile_run == "default"
    assert state.profile_host is None
    assert not (data_root(home) / endpoint.FILE).exists()
    with endpoint.publish(state, home, 8001, installation=INSTALL):
        assert state.profile_host == first
    with endpoint.publish(state, named, 8001, installation=INSTALL):
        assert state.profile_host != first
        named["JARVIS_PROFILE"] = "elsewhere"
        assert state.profile_inventory[0]["JARVIS_PROFILE"] == "studio"
    assert state.profile_inventory is None
    with endpoint.publish(state, home, 8001, installation="b" * 32):
        assert state.profile_host != first


def test_picker_checks_each_live_hub_and_never_advertises_stale_or_missing_records(tmp_path, monkeypatch):
    from agents.core import local_profiles

    env = {"JARVIS_HOME": str(tmp_path / "home"), "JARVIS_PROFILE": "notes"}
    home = {**env, "JARVIS_PROFILE": "default"}
    stale = {**env, "JARVIS_PROFILE": "stale"}
    data_root({**env, "JARVIS_PROFILE": "stopped"}).mkdir(parents=True)
    calls = []

    class Probe:
        def __init__(self, host, port, timeout):
            assert host == "127.0.0.1" and 0 < timeout <= 1
            self.port, self.sock = port, None

        def connect(self):
            self.sock = SimpleNamespace(shutdown=lambda how: None)

        def request(self, method, path, *, headers):
            assert (method, path) == ("GET", "/healthz")
            assert headers == {"Host": hosts[self.port] + f":{self.port}", endpoint.HEADER: "probe"}
            calls.append(self.port)

        def getresponse(self):
            return SimpleNamespace(status=200, getheader=lambda key: runs[self.port])

        def close(self):
            pass

    monkeypatch.setattr(endpoint, "HTTPConnection", Probe)
    a, b, c = SimpleNamespace(), SimpleNamespace(), SimpleNamespace()
    with (endpoint.publish(a, home, 8001, installation=INSTALL),
          endpoint.publish(b, env, 8002, installation=INSTALL),
          endpoint.publish(c, stale, 8003, installation=INSTALL)):
        hosts = {8001: a.profile_host, 8002: b.profile_host, 8003: c.profile_host}
        runs = {8001: "default", 8002: b.profile_run, 8003: b.profile_run}
        result = local_profiles.discover(env, INSTALL)
        assert sorted(calls) == [8001, 8002, 8003]
        assert result["active"] == "notes" and not result["truncated"]
        assert {p["name"]: p["origin"] for p in result["profiles"]} == {
            "default": f"http://{a.profile_host}:8001",
            "notes": f"http://{b.profile_host}:8002", "stale": None, "stopped": None,
        }
        assert str(tmp_path) not in str(result) and b.profile_run not in str(result)
        runs[8002] = None
        assert next(p for p in local_profiles.discover(env, INSTALL)["profiles"]
                    if p["name"] == "notes")["origin"] is None


def test_only_the_direct_local_owner_can_list_profiles(monkeypatch):
    from agents import web
    from agents.core import local_profiles

    host = "nerva-" + "c" * 32 + ".localhost"
    monkeypatch.setattr(web.app.state, "profile_host", host, raising=False)
    monkeypatch.setattr(web.app.state, "profile_inventory", ({}, INSTALL), raising=False)
    monkeypatch.setattr(web, "ADMIN_TOKEN", "synthetic-owner")
    seen = []

    def discover(*args):
        seen.append(True)
        return {"active": "default", "profiles": [], "truncated": False}

    monkeypatch.setattr(local_profiles, "discover", discover)
    local = TestClient(web.app, base_url="http://" + host, client=("127.0.0.1", 50000))
    assert local.get(URL).status_code in (401, 403)
    local.headers["X-Admin-Token"] = "synthetic-owner"
    response = local.get(URL)
    assert response.status_code == 200 and response.json()["active"] == "default"
    assert "no-store" in response.headers["cache-control"]
    assert local.get(URL, headers={"Origin": "http://localhost:9001"}).status_code == 403
    assert local.get(URL, headers={"X-Forwarded-For": "127.0.0.1"}).status_code in (400, 403)
    other = "nerva-" + "d" * 32 + ".localhost"
    assert local.get("/v2/", headers={"Host": other}).status_code == 400
    remote = TestClient(web.app, base_url="http://" + host, client=("192.0.2.1", 50000))
    remote.headers["X-Admin-Token"] = "synthetic-owner"
    assert remote.get("/v2/").status_code == 400
    assert remote.get(URL, headers={"Host": "127.0.0.1"}).status_code == 403
    assert len(seen) == 1


def test_picker_bounds_work_and_prioritizes_active_then_default(tmp_path):
    from agents.core import local_profiles

    env = {"JARVIS_HOME": str(tmp_path / "home"), "JARVIS_PROFILE": "z"}
    for name in ["z", *(f"p{i}" for i in range(35))]:
        data_root({**env, "JARVIS_PROFILE": name}).mkdir(parents=True)
    result = local_profiles.discover(env, INSTALL)
    assert result["truncated"] and len(result["profiles"]) == 32
    assert [row["name"] for row in result["profiles"][:2]] == ["z", "default"]
    assert all(row["origin"] is None for row in result["profiles"])


def test_stale_browser_origin_is_refused_on_websocket_upgrade(monkeypatch):
    from starlette.websockets import WebSocket

    from agents import web
    from agents.core.host_policy import connection_host_accepted

    host = "nerva-" + "e" * 32 + ".localhost"
    monkeypatch.setattr(web.app.state, "profile_host", host, raising=False)
    scope = {"type": "websocket", "app": web.app, "client": ("127.0.0.1", 50000),
             "headers": [(b"host", host.encode())]}
    socket = WebSocket(scope, receive=None, send=None)
    assert connection_host_accepted(socket)
    web.app.state.profile_host = "nerva-" + "f" * 32 + ".localhost"
    assert not connection_host_accepted(socket)
