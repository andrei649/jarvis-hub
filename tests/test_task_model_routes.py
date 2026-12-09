"""Desktop task choices use the running profile and the ordinary settings write lock."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

from agents.core import managed_scope, settings_db
from agents.core.llm.auxiliary_text import resolve_auxiliary_model
from agents.core.routers import admin

URL = "/api/admin/task-models"


@pytest.fixture
def client(tmp_path, monkeypatch):
    from agents.core.llm import auxiliary_text

    for name, _, _ in auxiliary_text._TASKS.values():
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    monkeypatch.setattr(settings_db, "_wal_set", False)
    settings_db.init_db(force=True)
    orch = SimpleNamespace(llm_router=SimpleNamespace(active_model="running-local"))
    monkeypatch.setattr(admin, "get_orch", lambda: orch)
    app = FastAPI()
    app.state.runtime_profile = ("studio", "named")

    def guard(request: Request):
        if request.headers.get("x-test-role") != "owner":
            raise HTTPException(403)

    app.dependency_overrides[admin.admin_guard] = guard
    app.include_router(admin.router)
    with TestClient(app, headers={"x-test-role": "owner"}) as c:
        yield c


def edit(client, view, task, model):
    return client.put(URL, json={"revision": view["revision"], "task": task, "model": model})


def row(view, task):
    return next(t for t in view["tasks"] if t["task"] == task)


def test_admin_only_and_uncached(client):
    assert client.get(URL, headers={"x-test-role": "user"}).status_code == 403
    assert client.put(URL, headers={"x-test-role": "user"}, json={}).status_code == 403
    result = client.get(URL)
    assert result.status_code == 200 and "no-store" in result.headers["cache-control"]
    assert str(settings_db.DB_PATH) not in result.text
    view = result.json()
    assert (view["profile"], view["scope"], view["active_model"]) == ("studio", "named", "running-local")
    assert len(view["tasks"]) == 8 and len(view["revision"]) == 64
    assert row(view, "review")["source"] == "active model"


def test_edit_clear_and_audit_without_model_values(client, monkeypatch):
    audit = []
    async def record(*args):
        audit.append(args)
    monkeypatch.setattr(admin, "_audit_row", record)
    first = client.get(URL).json()
    response = edit(client, first, "review", "vendor/only-for-review:q4")
    assert response.status_code == 200 and "no-store" in response.headers["cache-control"]
    second = response.json()
    assert row(second, "review")["source"] == "profile"
    assert resolve_auxiliary_model("review", "chat") == "vendor/only-for-review:q4"
    assert resolve_auxiliary_model("compression", "chat") == "chat"
    assert second["revision"] != first["revision"]
    assert "auxiliary_models" in str(audit) and "only-for-review" not in str(audit)
    cleared = edit(client, second, "review", None).json()
    assert row(cleared, "review")["source"] == "active model"
    assert resolve_auxiliary_model("review", "chat") == "chat"


def test_refuse_stale_cli_change_and_other_profile(client, monkeypatch, tmp_path):
    first = client.get(URL).json()
    settings_db.put_category("llm", {"auxiliary_models": {"review": "newer"}})
    assert edit(client, first, "compression", "old").status_code == 409
    assert resolve_auxiliary_model("review", "chat") == "newer"
    settings_db.put_category("llm", {"auxiliary_models": {}})
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "other" / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    settings_db.init_db(force=True)
    assert edit(client, first, "compression", "wrong-profile").status_code == 409
    assert resolve_auxiliary_model("compression", "chat") == "chat"


def test_two_windows_cannot_overwrite_each_other(client):
    view = client.get(URL).json()
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda name: edit(client, view, "review", name), ["one", "two"]))
    assert sorted(r.status_code for r in results) == [200, 409]
    winner = next(r.json() for r in results if r.status_code == 200)
    assert resolve_auxiliary_model("review", "chat") == row(winner, "review")["model"]


@pytest.mark.asyncio
async def test_local_server_is_identified_without_paths_and_changes_invalidate_edit(client):
    from agents.core.llm.base import LMStudioBackend

    router = admin.get_orch().llm_router
    router.local_backend = LMStudioBackend("http://127.0.0.1:1234/private-path", trust_env=False)
    result = client.get(URL)
    assert "private-path" not in result.text
    view = result.json()
    assert (view["provider"], view["origin"]) == ("lm-studio", "http://127.0.0.1:1234")
    await router.local_backend.aclose()
    router.local_backend = LMStudioBackend("http://127.0.0.1:1235", trust_env=False)
    assert edit(client, view, "review", "first-server-model").status_code == 409
    await router.local_backend.aclose()


def test_overrides_are_read_only_and_sibling_edits_keep_underlying_values(client, monkeypatch):
    saved = {"review": "saved-review", "compression": "saved-summary"}
    settings_db.put_category("llm", {"auxiliary_models": saved})
    monkeypatch.setenv("JARVIS_AUX_COMPRESSION_MODEL", "launch-summary")
    original = managed_scope.setting_pin
    monkeypatch.setattr(managed_scope, "setting_pin", lambda cat, key, current=None:
                        ({"review": "managed-review"}, "policy") if (cat, key) ==
                        ("llm", "auxiliary_models") else original(cat, key, current))
    view = client.get(URL).json()
    assert row(view, "review")["source"] == "managed setting"
    assert row(view, "compression")["model"] == "launch-summary"
    for task in saved:
        assert edit(client, view, task, None).status_code == 409
    assert edit(client, view, "session_title", "title").status_code == 200
    assert settings_db.read_raw_setting("llm", "auxiliary_models") == (True, {**saved, "session_title": "title"})


def test_invalid_or_unreviewed_input_never_saved_or_reflected(client):
    view = client.get(URL).json()
    for change in ({"model": ""}, {"model": "line\nbreak"}, {"model": 3}, {"model": "x" * 257},
                   {"model": "https://example.invalid/private"}, {"model": "sk-" + "a" * 40},
                   {"task": "unknown"}, {"revision": None}, {"profile": "other"}):
        body = {"task": "review", "model": "valid", "revision": view["revision"], **change}
        response = client.put(URL, json=body)
        assert response.status_code == 422 and "private" not in response.text and "sk-" not in response.text
    assert client.put(URL, content=b"x" * 5000, headers={"content-type": "application/json"}).status_code == 413
    assert client.put(URL, content=b"{}", headers={"content-type": "text/plain"}).status_code == 415
    assert client.get(URL).json() == view


def test_credential_like_environment_override_is_never_displayed(client, monkeypatch):
    monkeypatch.setenv("JARVIS_AUX_REVIEW_MODEL", "https://private.invalid/model")
    response = client.get(URL)
    assert response.status_code == 503 and "private.invalid" not in response.text


def test_unavailable_profile_or_invalid_store_fails_closed(client):
    view = client.get(URL).json()
    client.app.state.runtime_profile = (None, None)
    assert client.get(URL).status_code == 503
    assert edit(client, view, "review", "local").status_code == 503
    client.app.state.runtime_profile = ("studio", "named")
    with sqlite3.connect(settings_db.DB_PATH) as conn:
        conn.execute("UPDATE settings SET value='[]' WHERE category='llm' AND key='auxiliary_models'")
    assert client.get(URL).status_code == 503
    assert edit(client, view, "review", "local").status_code == 503
