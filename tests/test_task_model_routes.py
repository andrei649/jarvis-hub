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
    assert response.status_code == 200 and "private.invalid" not in response.text
    got = row(response.json(), "review")
    assert (got["task"], got["model"], got["source"], got["env_name"], got["withheld"], got["label"]) == (
        "review", None, "environment", "JARVIS_AUX_REVIEW_MODEL", True, "model")


@pytest.mark.parametrize("active", ["/models/private-dir/qwen3-8b-q4.gguf", "C:\\private-dir\\qwen3-8b-q4.gguf"],
                         ids=["posix", "windows"])
def test_a_path_like_active_model_does_not_take_the_view_down(client, active):
    from agents.core.llm.base import LMStudioBackend

    router = admin.get_orch().llm_router
    router.active_model = router._local_model = active
    router.local_backend = object.__new__(LMStudioBackend)
    router.local_backend.base_url = "http://127.0.0.1:1234"
    response = client.get(URL)
    assert response.status_code == 200 and "private-dir" not in response.text
    view = response.json()
    assert (view["active_model"], view["active_model_withheld"], view["active_model_label"]) == (
        None, True, "qwen3-8b-q4.gguf")
    assert len(view["tasks"]) == 8 and row(view, "review")["source"] == "active model"
    assert edit(client, view, "review", "spare").status_code == 200
    fallbacks = client.get(FALLBACKS)
    assert fallbacks.status_code == 200 and "private-dir" not in fallbacks.text
    shown = fallbacks.json()
    assert (shown["primary"], shown["primary_withheld"], shown["primary_label"]) == (None, True, "qwen3-8b-q4.gguf")


def test_clearing_an_override_recovers_from_an_undisplayable_saved_id(client):
    # Saved before the write rule existed (or by an older CLI): the store keeps both.
    settings_db.put_category("llm", {"auxiliary_models": {"review": "./private-dir/local.gguf",
                                                          "compression": "~private/model"}})
    response = client.get(URL)
    assert response.status_code == 200 and "private" not in response.text
    view = response.json()
    assert (row(view, "review")["model"], row(view, "review")["withheld"], row(view, "review")["label"]) == (
        None, True, "local.gguf")
    assert row(view, "compression")["withheld"] is True
    assert resolve_auxiliary_model("review", "chat") == "./private-dir/local.gguf"
    assert edit(client, view, "session_title", "new-local").status_code == 422
    cleared = edit(client, view, "review", None)
    assert cleared.status_code == 200
    assert resolve_auxiliary_model("review", "chat") == "chat"
    final = edit(client, cleared.json(), "compression", None).json()
    assert all("withheld" not in task for task in final["tasks"])
    assert edit(client, final, "session_title", "new-local").status_code == 200


def test_the_settings_validator_refuses_ids_the_view_cannot_show():
    # `nerva config set` and the managed layer use this validator; the route adds nothing.
    for model in ("./local.gguf", "~me/model", "C:\\m\\x.gguf", "hf.co:/x", "sk-" + "a" * 48):
        assert settings_db.validate_category("llm", {"auxiliary_models": {"review": model}})
        rows = [{"provider": "lm-studio", "origin": "http://127.0.0.1:1234", "model": model}]
        assert settings_db.validate_category("llm", {"local_fallbacks": rows})
    assert not settings_db.validate_category("llm", {"auxiliary_models": {"review": "vendor/model:q4"}})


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


FALLBACKS = "/api/admin/local-fallbacks"


@pytest.fixture
async def local_router(client):
    from agents.core.llm.base import LMStudioBackend

    router = admin.get_orch().llm_router
    backend = LMStudioBackend("http://127.0.0.1:1234/private-path", trust_env=False)
    router.local_backend = backend
    router._local_model = "primary"
    router.active_model = "primary"
    try:
        yield router
    finally:
        await backend.client.aclose()


def alternative(name, origin="http://127.0.0.1:1234"):
    return {"provider": "lm-studio", "origin": origin, "model": name}


def save_order(client, view, rows, ack=True):
    return client.put(FALLBACKS, json={"revision": view["revision"], "rows": rows, "acknowledge_context": ack})


def test_fallback_review_and_clear_are_owner_only_and_audited_by_key(client, local_router, monkeypatch):
    from agents.core.llm.fallback_settings import read_local_fallbacks

    audit = []

    async def record(*args):
        audit.append(args)

    monkeypatch.setattr(admin, "_audit_row", record)
    for method in ("get", "put"):
        response = client.request(method, FALLBACKS, headers={"x-test-role": "user"})
        assert response.status_code == 403
    response = client.get(FALLBACKS)
    assert response.status_code == 200 and "no-store" in response.headers["cache-control"]
    assert "private-path" not in response.text and str(settings_db.DB_PATH) not in response.text
    view = response.json()
    assert view == {"profile": "studio", "scope": "named", "provider": "lm-studio",
                    "origin": "http://127.0.0.1:1234", "primary": "primary", "managed": False,
                    "blocked": None, "primary_row": None, "rows": [], "notes": [], "resting": [], "revision": view["revision"]}
    rows = [alternative("private-small"), alternative("private-large")]
    assert save_order(client, view, rows, False).status_code == 422
    assert read_local_fallbacks() == []
    second = save_order(client, view, rows).json()
    assert second["rows"] == read_local_fallbacks() == rows
    assert "local_fallbacks" in str(audit) and "private-small" not in str(audit)
    assert save_order(client, view, [], False).status_code == 409
    third = save_order(client, second, rows[::-1]).json()
    assert third["rows"] == read_local_fallbacks() == rows[::-1]
    assert save_order(client, third, [], False).json()["rows"] == read_local_fallbacks() == []


def test_fallback_catalog_uses_the_same_eligibility_and_aliases_as_save(client, local_router, monkeypatch):
    from agents.core.llm import local_model_inventory
    from agents.core.llm.base import OllamaBackend

    calls = []

    async def inventory():
        calls.append(True)
        return {"models": [
            *({"provider": "ollama", "available": True, "id": name} for name in
              ("primary:latest", "saved:latest:local", "other", "other:latest", "x" * 114, "bad:cloud")),
            {"provider": "ollama", "available": False, "id": "offline"},
            {"provider": "lm-studio", "available": True, "id": "wrong-server"},
        ]}

    monkeypatch.setattr(local_model_inventory, "get_local_model_inventory", inventory)
    native = object.__new__(OllamaBackend)
    native.base_url = "http://localhost:11434"
    local_router.local_backend = native
    view = client.get(FALLBACKS).json()
    row = {"provider": "ollama", "origin": native.base_url, "model": "saved"}
    saved = save_order(client, view, [row]).json()
    assert not calls
    catalog = client.get(FALLBACKS, params={"include_models": True}).json()
    assert calls == [True] and catalog["revision"] == saved["revision"]
    assert catalog["models"] == ["saved", "other"]
    local_router._local_model = "saved:latest"
    assert client.get(FALLBACKS).json()["primary_row"] == "saved"


def test_fallback_review_binds_profile_primary_server_and_concurrent_writes(client, local_router):
    first = client.get(FALLBACKS).json()
    rows = [alternative("small")]
    client.app.state.runtime_profile = ("other", "named")
    assert save_order(client, first, rows).status_code == 409
    client.app.state.runtime_profile = ("studio", "named")
    local_router._local_model = local_router.active_model = "other"
    assert save_order(client, first, rows).status_code == 409
    local_router._local_model = local_router.active_model = "primary"
    original = local_router.local_backend.base_url
    local_router.local_backend.base_url = "http://127.0.0.1:1234/changed"
    assert save_order(client, first, rows).status_code == 409
    local_router.local_backend.base_url = original
    settings_db.put_category("llm", {"local_fallbacks": [alternative("cli")]})
    assert save_order(client, first, rows).status_code == 409
    view = client.get(FALLBACKS).json()
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda name: save_order(client, view, [alternative(name)]), ("one", "two")))
    assert sorted(result.status_code for result in results) == [200, 409]


def test_fallback_editor_refuses_unreviewed_routes_and_malformed_input(client, local_router):
    view = client.get(FALLBACKS).json()
    for rows in ([alternative("primary")], [alternative("remote", "https://example.invalid")],
                 [alternative("other", "http://localhost:1234")], [alternative("private", "http://a:b@localhost")],
                 [alternative("one")] * 2, [alternative(str(i)) for i in range(5)],
                 [dict(alternative("one"), extra="private")], [alternative("openrouter/cloud")]):
        refused = save_order(client, view, rows)
        assert refused.status_code == 422 and "private" not in refused.text
    assert save_order(client, view, [alternative("one")], 1).status_code == 422
    assert client.put(FALLBACKS, content="{}").status_code == 415
    assert client.put(FALLBACKS, json={"private": "x" * 5000}).status_code == 413
    assert client.get(FALLBACKS).json() == view


def test_fallback_editor_preserves_other_origins_and_allows_offline_removal(client, local_router):
    old = alternative("other", "http://localhost:1234")
    settings_db.put_category("llm", {"local_fallbacks": [old]})
    view = client.get(FALLBACKS).json()
    saved = save_order(client, view, [alternative("small"), old]).json()
    local_router.local_backend = None
    offline = client.get(FALLBACKS).json()
    assert offline["blocked"] == "no_local_route" and offline["origin"] is None
    assert save_order(client, saved, [], False).status_code == 409
    assert save_order(client, offline, [alternative("new")]).status_code == 422
    assert save_order(client, offline, [old]).json()["rows"] == [old]


def test_fallback_editor_reports_manager_and_policy_and_refuses_managed_mutation(client, local_router, monkeypatch):
    local_router.model_manager = SimpleNamespace(enabled=True)
    view = client.get(FALLBACKS).json()
    assert view["blocked"] == "residency_manager"
    assert save_order(client, view, [alternative("new")]).status_code == 422
    local_router.model_manager.enabled = False
    pins = {"default_model": "primary"}
    monkeypatch.setattr(managed_scope, "setting_pin", lambda cat, key, current=None:
                        (pins[key], "managed") if cat == "llm" and key in pins else None)
    assert client.get(FALLBACKS).json()["blocked"] == "pinned_primary"
    pins["local_fallbacks"] = [alternative("managed")]
    managed = client.get(FALLBACKS).json()
    assert managed["managed"] and managed["rows"] == pins["local_fallbacks"]
    assert save_order(client, managed, [], False).status_code == 409


def test_fallback_view_withholds_malformed_store_and_invalid_profile(client):
    settings_db.put_category("llm", {"local_fallbacks": [alternative("ok")]})
    with sqlite3.connect(settings_db.DB_PATH) as db:
        db.execute("UPDATE settings SET value = ? WHERE category = 'llm' AND key = 'local_fallbacks'",
                   ('[{"private":"not-for-display"}]',))
    response = client.get(FALLBACKS)
    assert response.status_code == 503 and "not-for-display" not in response.text
    client.app.state.runtime_profile = (None, None)
    assert client.get(FALLBACKS).status_code == 503


def test_an_undisplayable_saved_fallback_is_withheld_and_dropped_by_the_next_save(client, local_router):
    from agents.core.llm.fallback_settings import read_local_fallbacks

    hidden = alternative("sk-" + "a" * 48)
    settings_db.put_category("llm", {"local_fallbacks": [alternative("kept"), hidden]})
    response = client.get(FALLBACKS)
    assert response.status_code == 200 and "sk-" not in response.text
    view = response.json()
    assert (view["rows"], view["withheld_rows"]) == ([alternative("kept")], 1)
    saved = save_order(client, view, view["rows"]).json()
    assert read_local_fallbacks() == saved["rows"] == [alternative("kept")] and "withheld_rows" not in saved
