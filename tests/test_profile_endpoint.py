"""One named CLI process must reach the same local hub for checks, writes and streams."""
from __future__ import annotations

import asyncio
import io
import json
import shutil
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from agents.cli.client import HubClient, HubError


def selected(tmp_path, name="studio"):
    return {"JARVIS_HOME": str(tmp_path / "home"), "JARVIS_PROFILE": name}


def test_missing_profile_never_falls_back_to_the_default_hub(tmp_path):
    with pytest.raises(HubError, match="profile"):
        HubClient.from_env(selected(tmp_path), opener=lambda *a, **kw: pytest.fail("contacted default")).get("/status")


def test_two_profiles_discover_only_their_own_live_port_and_restart(tmp_path):
    from agents.core import profile_endpoint as endpoint
    from agents.core.paths import data_root

    first, second = selected(tmp_path), selected(tmp_path, "writing")
    a, b = SimpleNamespace(), SimpleNamespace()
    for env in (first, second):
        data_root(env).mkdir(parents=True)
    with endpoint.publish(a, first, 18041), endpoint.publish(b, second, 18042):
        old = a.profile_run
        assert old != b.profile_run
        assert HubClient.from_env(first).base_url == "http://127.0.0.1:18041"
        assert HubClient.from_env(second).base_url == "http://127.0.0.1:18042"
        assert set(json.loads((data_root(first) / endpoint.FILE).read_text())) == {"port", "run"}
    assert not (data_root(first) / endpoint.FILE).exists()
    with endpoint.publish(a, first, 18042):
        assert a.profile_run != old
        assert HubClient.from_env(first).base_url.endswith(":18042")


def test_wrong_or_legacy_hub_receives_only_a_content_free_probe(tmp_path):
    from agents.core import profile_endpoint as endpoint
    from agents.core.paths import data_root

    env = selected(tmp_path)
    env.update(NERVA_HUB_URL="http://127.0.0.1:18043", JARVIS_ADMIN_TOKEN="synthetic")
    data_root(env).mkdir(parents=True)
    state = SimpleNamespace()
    seen = []

    def respond(request, timeout):
        seen.append(request)
        reply = io.BytesIO(b"{}")
        reply.headers = headers
        return reply

    with endpoint.publish(state, env, 18041):
        client = HubClient.from_env(env, opener=respond)
        for reply_headers in ({}, {endpoint.HEADER: "different"}, {endpoint.HEADER: "default"}):
            headers = reply_headers
            with pytest.raises(HubError, match="profile"):
                client.request("POST", "/chat", {"message": "private text"})
            with pytest.raises(HubError, match="profile"):
                list(client.stream("/chat/stream", {"message": "private text"}))
        assert len(seen) == 6
        for request in seen:
            assert request.full_url == "http://127.0.0.1:18043/healthz"
            assert request.get_method() == "GET" and request.data is None
            assert "synthetic" not in str(request.header_items())
        headers = {endpoint.HEADER: state.profile_run}
        assert client.request("POST", "/chat", {}, headers={endpoint.HEADER: "wrong"}) == {}
        assert dict(seen[-1].header_items())[endpoint.HEADER.capitalize()] == state.profile_run
        assert urlsplit(seen[-1].full_url).path == "/chat"


def test_replaced_process_refuses_the_actual_write_before_dispatch(monkeypatch):
    from fastapi.testclient import TestClient

    from agents import web
    from agents.core import profile_endpoint as endpoint

    client = TestClient(web.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    monkeypatch.setattr(web.app.state, "profile_run", "first", raising=False)
    probe = client.get("/healthz", headers={endpoint.HEADER: "probe"})
    assert probe.status_code == 200 and probe.headers[endpoint.HEADER] == "first"
    assert "no-store" in probe.headers["cache-control"]
    assert endpoint.HEADER not in client.get("/healthz").headers
    remote = TestClient(web.app, base_url="http://127.0.0.1", client=("192.0.2.1", 50000))
    assert endpoint.HEADER not in remote.get("/healthz", headers={endpoint.HEADER: "probe"}).headers
    assert endpoint.HEADER not in client.get("/healthz", headers={
        endpoint.HEADER: "probe", "Host": "other.invalid",
    }).headers
    web.app.state.profile_run = "second"
    for path in ("/chat", "/chat/stream", "/sessions/resume"):
        refused = client.post(path, headers={endpoint.HEADER: "first"}, json={})
        assert refused.status_code == 409 and refused.json()["error"] == "profile_changed"
    assert client.get("/healthz", headers={endpoint.HEADER: "second"}).status_code == 200
    assert client.get("/healthz", headers=[(endpoint.HEADER, "second")] * 2).status_code == 409
    assert client.post("/chat", headers={endpoint.HEADER: "probe"}, json={}).status_code == 409


def test_bad_record_cannot_supply_a_host_or_arbitrary_headers(tmp_path):
    from agents.core import profile_endpoint as endpoint
    from agents.core.paths import data_root

    env = selected(tmp_path)
    root = data_root(env)
    root.mkdir(parents=True)
    for port, run in ((True, "a"*32), (0, "a"*32), (65536, "a"*32),
                      ("example.invalid", "a"*32), (8000, "a\r\nb")):
        (root / endpoint.FILE).write_text(json.dumps({"port": port, "run": run}))
        with pytest.raises(HubError, match="profile"):
            HubClient.from_env(env)


def test_copying_a_live_profile_cannot_route_back_to_the_original(tmp_path):
    from agents.core import profile_endpoint as endpoint
    from agents.core.paths import data_root

    original, copied = selected(tmp_path / "one"), selected(tmp_path / "two")
    data_root(original).mkdir(parents=True)
    state = SimpleNamespace()
    seen = []

    def respond(request, timeout):
        seen.append(request.full_url)
        reply = io.BytesIO(b"{}")
        reply.headers = {endpoint.HEADER: state.profile_run}
        return reply

    with endpoint.publish(state, original, 18041):
        shutil.copytree(data_root(original), data_root(copied))
        with pytest.raises(HubError, match="profile"):
            HubClient.from_env(copied, opener=respond).post("/chat", {"message": "keep local"})
        assert seen == ["http://127.0.0.1:18041/healthz"]


def test_preferred_spelling_stream_and_editor_check_the_live_run(tmp_path):
    from agents.cli.acp_hub import BackendRefused, HubBackend
    from agents.core import profile_endpoint as endpoint
    from agents.core.paths import data_root

    env = selected(tmp_path)
    data_root(env).mkdir(parents=True)
    state = SimpleNamespace()
    seen = []

    def respond(request, timeout):
        seen.append(request)
        reply = io.BytesIO(b'data: {"type":"end"}\n\n')
        reply.headers = {endpoint.HEADER: state.profile_run}
        return reply

    with endpoint.publish(state, env, 18041):
        client = HubClient.from_env({"NERVA_HOME": env["JARVIS_HOME"], "NERVA_PROFILE": "studio"},
                                    opener=respond)
        assert list(client.stream("/chat/stream", {})) == [{"type": "end"}]
        assert dict(seen[-1].header_items())[endpoint.HEADER.capitalize()] == state.profile_run
        state.profile_run = "replacement"
        editor = HubBackend(client, opener=respond)

        async def send():
            with pytest.raises(BackendRefused):
                await editor.stream_turn("session", "private", None, asyncio.Event())

        asyncio.run(send())
        assert [urlsplit(r.full_url).path for r in seen] == ["/healthz", "/chat/stream", "/healthz"]


def test_explicit_default_refuses_named_and_unselected_clients_stay_compatible():
    from agents.core import profile_endpoint as endpoint
    seen = []

    def respond(request, timeout):
        seen.append(request.full_url)
        reply = io.BytesIO(b"{}")
        reply.headers = {endpoint.HEADER: "named"}
        return reply

    with pytest.raises(HubError, match="profile"):
        HubClient.from_env({"JARVIS_PROFILE": "default"}, opener=respond).get("/status")
    assert HubClient.from_env({}, opener=respond).get("/status") == {}
    assert [urlsplit(url).path for url in seen] == ["/healthz", "/status"]
