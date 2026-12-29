"""H144 - the hub answers the model panel reads and writes: what the panel shows of the main
model, background tasks and ensembles is what the hub uses, and the CLI's edits appear in it.
The panel itself is proved in frontend/src/panels/model-panel.test.tsx."""
from __future__ import annotations

import io

import pytest

from agents.cli import nerva
from agents.core.llm import moa
from agents.core.routers import admin
from agents.core.routers import moa as moa_routes
from tests.test_h379_background_routes import desk, hub, store  # noqa: F401


def _serve(hub, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(moa, "_store_path", lambda: tmp_path / "moa_presets.json")
    monkeypatch.setattr(moa_routes, "get_orch", lambda: hub.orch)
    app = hub.http.app
    app.dependency_overrides[moa_routes.admin_guard] = app.dependency_overrides[admin.admin_guard]
    app.include_router(moa_routes.router)
    return hub


@pytest.fixture
def panel(desk, tmp_path, monkeypatch):  # noqa: F811
    return _serve(desk, tmp_path, monkeypatch)


@pytest.fixture
def busy_panel(hub, tmp_path, monkeypatch):  # noqa: F811
    return _serve(hub, tmp_path, monkeypatch)


def llm(panel):
    rows = panel.http.get("/api/admin/settings/llm").json()["llm"]
    return {row["key"]: row["value"] for row in rows}


async def test_background_use_appears_on_the_card_of_the_model_that_did_it(busy_panel):
    busy_panel.choose("session_title")
    await busy_panel.turn("Plan the Brasov trip")
    cards = {row["model"]: row for row in busy_panel.http.get("/api/admin/apm").json()["by_model"]}
    card = cards["claude-haiku-4-5"]
    assert (card["runs"], card["input_tokens"], card["output_tokens"]) == (1, 40, 5)
    assert card["cost_usd"] == pytest.approx(65 / 1_000_000)


async def test_an_expensive_main_model_is_refused_until_the_owner_confirms(panel):
    values = {"values": {"claude_model": "claude-opus-4-1-20250805"}}
    before = llm(panel)["claude_model"]
    refused = panel.http.put("/api/admin/settings/llm", json=values)
    assert refused.status_code == 409 and refused.json()["error"] == "selection_guard"
    assert "confirm_expensive" in refused.json()["needs"]
    assert llm(panel)["claude_model"] == before
    assert panel.http.put("/api/admin/settings/llm", json={**values, "confirm_expensive": True}).status_code == 200
    assert llm(panel)["claude_model"] == "claude-opus-4-1-20250805"


async def test_a_choice_made_in_the_terminal_is_what_the_panel_reads_next(panel):
    assert panel.row("session_title")["local"]["source"] != "profile"
    terminal = nerva.Context(environ={}, out=io.StringIO(), err=io.StringIO(), inp=io.StringIO(""))
    assert nerva.main(["config", "set", "llm.auxiliary_models.session_title", "tiny-local"], context=terminal) == 0
    row = panel.row("session_title")
    assert row["model"] == "tiny-local" and row["egress"] is False


async def test_an_ensemble_keeps_every_field_the_editor_saves_and_says_when_it_leaves(panel):
    body = {"proposers": ["local", "gemini:gemini-2.5-flash"], "aggregator": "local", "description": "two views",
            "min_quorum": 1, "timeout_s": 30, "temperature": 0.9}
    assert panel.http.put("/api/llm/moa/presets/council", json=body).status_code == 200
    saved = next(p for p in panel.http.get("/api/llm/moa/presets").json()["presets"] if p["name"] == "council")
    assert {key: saved[key] for key in body} == body
    assert saved["pure_local"] is False


async def test_only_the_owner_reads_or_changes_model_roles(panel):
    stranger = {"x-test-role": "guest"}
    for method, path in (("GET", "/api/model/auxiliary"), ("PUT", "/api/model/auxiliary"),
                         ("GET", "/api/llm/moa/presets"), ("PUT", "/api/admin/settings/llm")):
        assert panel.http.request(method, path, json={}, headers=stranger).status_code == 403
