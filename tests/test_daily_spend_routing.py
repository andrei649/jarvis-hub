"""Daily limits at selection, dispatch and in the owner's report. No live providers."""
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from agents.core import cost_tracker, settings_db
from agents.core.llm import data_handling
from agents.core.llm.hybrid_router import HybridRouter
from agents.core.routers import models_llm


@pytest.fixture
def router(tmp_path, monkeypatch):
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    settings_db.init_db(force=True)
    monkeypatch.setattr(cost_tracker, "_store_path", lambda: tmp_path / "cost_usage.json")
    cost_tracker.reset()
    instance = HybridRouter()
    instance._cloud_available = True
    monkeypatch.setattr(models_llm, "get_orch", lambda: SimpleNamespace(llm_router=instance))
    yield instance
    cost_tracker.reset()


def test_fresh_limit_at_dispatch_and_utc_rollover(router, monkeypatch):
    day = "2030-02-01"
    monkeypatch.setattr(cost_tracker, "_today", lambda: day)
    cost_tracker.record("writer", 1_000_000, 0, "claude-sonnet", route="claude")
    assert router._cloud_permitted()
    settings_db.put_category("llm", {"daily_cost_cap_usd": 1.5})
    assert not router._cloud_permitted()
    monkeypatch.setattr(data_handling, "resolve", lambda *args: data_handling.Resolved("test", "no-training", "", ""))
    with pytest.raises(data_handling.DataHandlingRefused, match="daily cloud"):
        data_handling.authorize(router, object(), "synthetic", "cloud")
    monkeypatch.setattr(data_handling, "resolve", lambda *args: data_handling.Resolved("test", "local", "", ""))
    assert data_handling.authorize(router, object(), "synthetic", "local")
    day = "2030-02-02"
    assert router._cloud_permitted()


def test_claude_preference_obeys_limit_without_sending_elsewhere(router, monkeypatch):
    from agents.core.llm import hybrid_router as hybrid

    monkeypatch.setattr(router, "get_agent_policy", lambda _agent: hybrid.POLICY_CLAUDE)
    router._claude_available = router._local_available = True
    router._backend, router._local_model = object(), "local-test"
    router._claude_backend, router._claude_model = object(), "claude-sonnet"
    router.set_daily_cost_cap(0.5)
    assert router._select_backend_inner("synthetic", "hello")[2] == "claude"
    cost_tracker.record("writer", 1_000_000, 0, "claude-sonnet", route="claude")
    backend, _, route = router._select_backend_inner("synthetic", "hello")
    assert backend is router._backend and route.startswith("local")


def test_negative_limit_cannot_silently_remove_budget():
    assert settings_db.validate_category("llm", {"daily_cost_cap_usd": -0.5})
    assert not settings_db.validate_category("llm", {"daily_cost_cap_usd": 0.25})


def test_unknown_cloud_price_holds_only_capped_cloud_until_next_day(router, monkeypatch):
    day = "2030-02-01"
    monkeypatch.setattr(cost_tracker, "_today", lambda: day)
    cost_tracker.record("writer", 12, 4, "no-published-price", route="cloud-compatible")
    assert router._cloud_permitted()
    router.set_daily_cost_cap(5)
    assert not router._cloud_permitted()
    assert cost_tracker.daily_report("2030-01-31")["today_unpriced_calls"] == 1
    day = "2030-02-02"
    assert router._cloud_permitted()


@pytest.mark.asyncio
async def test_report_uses_current_cap_even_for_previous_day_and_checks_admin(router, monkeypatch):
    app = FastAPI()
    app.include_router(models_llm.router)
    from fastapi import HTTPException

    def denied():
        raise HTTPException(403)

    app.dependency_overrides[models_llm.admin_guard] = denied
    path = "/api/llm/daily-spend"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get(path)).status_code == 403
        app.dependency_overrides[models_llm.admin_guard] = lambda: None
        for day in ("2030-02-29", "20300101", "yesterday", ""):
            assert (await client.get(path, params={"day": day})).status_code == 422
        settings_db.put_category("llm", {"daily_cost_cap_usd": 0.5})
        cost_tracker.record("writer", 1_000_000, 0, "claude-sonnet", route="claude")
        response = await client.get(path, params={"day": "2030-01-01"})
        assert response.status_code == 200 and "no-store" in response.headers["cache-control"]
        row = response.json()
        assert row["day"] == "2030-01-01" and not row["recorded"]
        assert row["today_usd"] > row["cap_usd"] == 0.5 and row["cap_reached"]
        monkeypatch.setattr(cost_tracker, "daily_report", lambda *_: (_ for _ in ()).throw(OSError("private path")))
        failed = await client.get(path)
        assert failed.status_code == 503 and "private path" not in failed.text
        assert "no-store" in failed.headers["cache-control"]
