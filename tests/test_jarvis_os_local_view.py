"""The private Galaxy is a local viewer, separate from the assistant vault."""
import pytest
from fastapi.testclient import TestClient

import agents.web as web
from agents.core.routers import jarvis_os as os_ui

URL = "/api/os/local-map"
HEADERS = {"Sec-Fetch-Site": "same-origin", "Origin": "http://localhost"}


@pytest.fixture
def local(tmp_path, monkeypatch):
    settings = tmp_path / "settings"
    monkeypatch.setenv("LOCALAPPDATA", str(settings))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(settings))
    monkeypatch.setattr(os_ui, "data_root", lambda: tmp_path / "profile")
    config = os_ui._map_config()
    assert config.is_relative_to(settings)
    monkeypatch.setattr(web, "_admin_configured", lambda: False)
    monkeypatch.setattr(web, "_real_client_host", lambda request: request.client.host)
    vault = tmp_path / "My vault"
    (vault / ".obsidian").mkdir(parents=True)
    (vault / "Private.md").write_text("---\nprivacy: private\n---\nNEVER_INCLUDE_BODY [[Home]]", encoding="utf8")
    (vault / "Home.md").write_text("# Home", encoding="utf8")
    client = TestClient(web.app, base_url="http://localhost", client=("127.0.0.1", 32000), headers=HEADERS)
    return client, vault, config


def test_private_map_connect_refresh_and_disconnect(local, monkeypatch):
    client, vault, config = local
    assert "?view=local" in client.get("/os/").text
    assert not client.get(URL).json()["connected"]
    assert client.post(URL, json={"folder": str(vault)}).status_code == 400
    assert client.post(URL, json={"folder": str(vault), "includePrivate": True}).status_code == 200
    assert config.exists()
    with monkeypatch.context() as fresh:
        fresh.setattr(os_ui, "data_root", lambda: vault.parent / "another-profile")
        assert not client.get(URL).json()["connected"]
        assert "local-map.js" not in client.get("/os/").text
    assert "local-map.js" in client.get("/os/").text
    assert "local-map.js" not in client.get("/os/?view=assistant").text
    response = client.get(URL)
    assert "no-store" in response.headers["cache-control"]
    assert "NEVER_INCLUDE_BODY" not in response.text and str(vault.parent) not in response.text
    graph = response.json()
    assert set(graph["notes"]) == {"Private.md", "Home.md"}
    assert len(graph["edges"]) == 1
    assert client.get(URL, params={"since": graph["revision"]}).json()["unchanged"]
    (vault / "Private.md").rename(vault / "Moved.md")
    changed = client.get(URL, params={"since": graph["revision"]}).json()
    assert "Moved.md" in changed["notes"] and "Private.md" not in changed["notes"]
    assert client.post(URL, json={"disconnect": True}).status_code == 200
    assert not config.exists() and not client.get(URL).json()["connected"]
    assert (vault / "Moved.md").exists()


def test_private_map_refuses_non_owner_and_cross_site(local, monkeypatch):
    client, vault, config = local
    body = {"folder": str(vault), "includePrivate": True}
    for headers in ({"X-Forwarded-For": "127.0.0.1"}, {"Sec-Fetch-Site": "cross-site"},
                    {"Origin": "https://example.org"}):
        assert client.post(URL, json=body, headers=headers).status_code == 403
        assert client.get(URL, headers=headers).status_code == 403
    monkeypatch.setattr(web, "_admin_configured", lambda: True)
    assert client.get(URL).status_code in (401, 403)
    assert client.post(URL, json=body).status_code in (401, 403)
    assert not config.exists()


def test_private_map_requires_obsidian_and_keeps_assistant_scope(local, monkeypatch):
    client, vault, config = local
    other = vault.parent / "Public"
    other.mkdir()
    monkeypatch.setenv(os_ui.VAULT_ENV, str(other))
    monkeypatch.setenv("NERVA_OS_REPOSITORY_DOCS", "0")
    monkeypatch.setenv("NERVA_OS_INDEX_DB", str(vault.parent / "assistant.sqlite"))
    assert client.post(URL, json={"folder": str(other), "includePrivate": True}).status_code == 400
    assert not config.exists()
    assert client.post(URL, json={"folder": str(vault), "includePrivate": True}).status_code == 200
    assert os_ui._config(os_ui._engine())["vaultPath"] == str(other)
    assert "Private.md" not in client.get("/api/os/brain").text
    assert not client.get("/api/os/brain/retrieve", params={"q": "NEVER_INCLUDE_BODY"}).json()["attachments"]
    vault.rename(vault.with_name("gone"))
    assert client.get(URL).status_code == 409
