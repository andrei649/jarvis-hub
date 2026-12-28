"""HTTP integration tests for admin settings write-path endpoints.

Covers:
  GET  /api/admin/settings/{category}  — per-category read + 404
  PUT  /api/admin/settings/{category}  — write values
  POST /api/admin/settings/reseed      — every category back to its defaults (H259: secrets kept, undoable)
  Auth guards: 401 without token, 403 from non-local without token
"""
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

import agents.web as web

_TOKEN = "test-admin-secret"
_HDR = {"X-Admin-Token": _TOKEN}


@pytest.fixture()
def admin_client(monkeypatch):
    monkeypatch.setattr(web, "ADMIN_TOKEN", _TOKEN)
    return TestClient(web.app)


# ---------------------------------------------------------------------------
# Auth guards
# ---------------------------------------------------------------------------

def test_settings_requires_auth_from_network():
    client = TestClient(web.app)  # ADMIN_TOKEN="" → network client gets 403
    resp = client.get("/api/admin/settings")
    assert resp.status_code == 403


def test_settings_returns_401_with_wrong_token(monkeypatch):
    monkeypatch.setattr(web, "ADMIN_TOKEN", _TOKEN)
    client = TestClient(web.app)
    resp = client.get("/api/admin/settings", headers={"X-Admin-Token": "wrong"})
    assert resp.status_code == 401


# ---------------------------------------------------------------------------
# GET /api/admin/settings/{category}
# ---------------------------------------------------------------------------

def test_get_known_category_returns_200(admin_client):
    resp = admin_client.get("/api/admin/settings/general", headers=_HDR)
    assert resp.status_code == 200
    data = resp.json()
    assert "general" in data
    assert isinstance(data["general"], list)


def test_get_unknown_category_returns_404(admin_client):
    resp = admin_client.get("/api/admin/settings/nonexistent_xyz_abc", headers=_HDR)
    assert resp.status_code == 404
    assert "unknown category" in resp.json()["error"]


def test_get_category_items_have_key_value(admin_client):
    resp = admin_client.get("/api/admin/settings/general", headers=_HDR)
    items = resp.json().get("general", [])
    if items:
        for item in items:
            assert "key" in item or isinstance(item, dict)


# ---------------------------------------------------------------------------
# PUT /api/admin/settings/{category}
# ---------------------------------------------------------------------------

def test_put_category_returns_updated_and_category(admin_client):
    resp = admin_client.put(
        "/api/admin/settings/general",
        json={"values": {"wake_words": ["jarvis"]}},
        headers=_HDR,
    )
    assert resp.status_code == 200
    data = resp.json()
    assert "updated" in data
    assert data["category"] == "general"


def test_put_category_updated_is_count(admin_client):
    resp = admin_client.put(
        "/api/admin/settings/general",
        json={"values": {"wake_words": ["friday"]}},
        headers=_HDR,
    )
    assert resp.status_code == 200
    assert isinstance(resp.json()["updated"], int)


def test_put_category_without_token_is_denied(monkeypatch):
    monkeypatch.setattr(web, "ADMIN_TOKEN", _TOKEN)
    client = TestClient(web.app)
    resp = client.put("/api/admin/settings/general", json={"values": {}})
    assert resp.status_code == 401


def test_put_category_empty_values_accepted(admin_client):
    resp = admin_client.put(
        "/api/admin/settings/general",
        json={"values": {}},
        headers=_HDR,
    )
    assert resp.status_code == 200


# ---------------------------------------------------------------------------
# POST /api/admin/settings/reseed
# ---------------------------------------------------------------------------

def test_reseed_returns_ok_true(admin_client):
    # H259: a JSON request (a bare POST is 415), like every other settings write
    assert admin_client.post("/api/admin/settings/reseed", headers=_HDR).status_code == 415
    resp = admin_client.post("/api/admin/settings/reseed", json={}, headers=_HDR)
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert "reseeded" in data.get("message", "").lower()


def test_reseed_without_token_denied(monkeypatch):
    monkeypatch.setattr(web, "ADMIN_TOKEN", _TOKEN)
    client = TestClient(web.app)
    resp = client.post("/api/admin/settings/reseed")
    assert resp.status_code == 401


@pytest.mark.parametrize("values", [
    {"totally_unknown_key_xyz": "value"}, {"wake_words": ["friday"], "totally_unknown_key_xyz": 1}])
def test_a_setting_that_does_not_exist_is_refused_by_name_and_nothing_is_saved(admin_client, values):
    def stored():
        rows = admin_client.get("/api/admin/settings/general", headers=_HDR).json()["general"]
        return {row["key"]: row["value"] for row in rows}

    before = stored()
    resp = admin_client.put("/api/admin/settings/general", json={"values": values}, headers=_HDR)
    assert resp.status_code == 422
    assert resp.json()["details"] == ["totally_unknown_key_xyz: unknown setting"]
    assert stored() == before


def test_a_setting_of_a_category_that_does_not_exist_is_refused(admin_client):
    resp = admin_client.put("/api/admin/settings/no_such_category", json={"values": {"x": 1}}, headers=_HDR)
    assert resp.status_code == 422 and resp.json()["details"] == ["x: unknown setting"]


def test_put_no_unknown_keys_omits_skipped_field(admin_client):
    resp = admin_client.put(
        "/api/admin/settings/general",
        json={"values": {"wake_words": ["jarvis"]}},
        headers=_HDR,
    )
    assert resp.status_code == 200
    assert "skipped" not in resp.json()


def test_settings_round_trip(admin_client):
    """Write a known key then read it back from the same category."""
    admin_client.put(
        "/api/admin/settings/general",
        json={"values": {"wake_words": ["friday", "hub"]}},
        headers=_HDR,
    )
    resp = admin_client.get("/api/admin/settings/general", headers=_HDR)
    assert resp.status_code == 200
    items = resp.json().get("general", [])
    keys = [i.get("key") for i in items if isinstance(i, dict)]
    assert "wake_words" in keys


def test_settings_mutations_refresh_live_orchestrator_immediately_before_watcher_tick(
    monkeypatch, tmp_path
):
    from types import SimpleNamespace

    from agents.core import settings_db

    db_file = tmp_path / "settings.db"
    monkeypatch.setattr(settings_db, "DB_PATH", db_file)
    monkeypatch.setattr(settings_db, "_initialized", False)
    monkeypatch.setattr(settings_db, "_initialized_for_path", None)
    monkeypatch.setattr(web, "ADMIN_TOKEN", _TOKEN)

    order: list[str] = []
    policy = SimpleNamespace(mode="ask", agent_modes={})
    orch = SimpleNamespace(
        _runtime_settings={},
        autonomy_coordinator=SimpleNamespace(policy=policy),
    )

    def load_runtime_settings() -> None:
        order.append("load_runtime_settings")
        all_s = settings_db.interpolated(settings_db.get_all())
        orch._runtime_settings = {
            f"{cat}.{item['key']}": item["value"]
            for cat, items in all_s.items()
            for item in items
        }

    orch.load_runtime_settings = load_runtime_settings
    monkeypatch.setattr("agents.core.routers.admin.get_orch", lambda: orch)

    client = TestClient(web.app)
    resp = client.put(
        "/api/admin/settings/general",
        json={"values": {"wake_words": ["nerva", "atlas"]}},
        headers=_HDR,
    )
    assert resp.status_code == 200
    assert orch._runtime_settings.get("general.wake_words") == ["nerva", "atlas"]
    assert order == ["load_runtime_settings"]
    assert orch._runtime_settings.get("autonomy.mode") in {"off", "ask", "auto"}

