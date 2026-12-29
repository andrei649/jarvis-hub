"""POST /api/llm/moa/run records cloud and local committee calls in the daily spend meter."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from agents.core import after_turn, cost_tracker, http_client, settings_db
from agents.core.llm import hybrid_router as hybrid
from agents.core.llm.anthropic import ClaudeBackend
from agents.core.llm.base import LMStudioBackend
from agents.core.llm.egress import llm_async_client
from agents.core.llm.gemini import GeminiBackend
from agents.core.llm.moa import clear_recent_runs, save_preset, validate_preset
from agents.core.routers._deps import admin_guard
from agents.core.routers.moa import router as moa_router

_CLAUDE = "claude-sonnet-4-5"
_PROMPT = "Compare two backup verification strategies."
# 50k in and 5k out on Sonnet 4.5 is 0.225 USD per member call.
_CERTIFIED = {
    "input_tokens": 50_000,
    "output_tokens": 5_000,
    "cache_read_input_tokens": 0,
    "cache_creation_input_tokens": 0,
}


def _claude(respond) -> ClaudeBackend:
    backend = ClaudeBackend("fixture-key", model=_CLAUDE)
    backend.client = llm_async_client(
        "anthropic", transport=httpx.MockTransport(respond), trust_env=False
    )
    return backend


def _local(sent: list, usage: dict | None = None) -> LMStudioBackend:
    def respond(request):
        sent.append(request)
        body = {"choices": [{"message": {"content": "local advice"}, "finish_reason": "stop"}]}
        return httpx.Response(200, json={**body, "usage": usage} if usage else body)

    backend = LMStudioBackend()
    backend.client = llm_async_client(
        "lm-studio",
        base_url="http://127.0.0.1:1234",
        transport=httpx.MockTransport(respond),
        trust_env=False,
    )
    return backend


@pytest.fixture
def moa_env(tmp_path, monkeypatch):
    from agents import web

    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    monkeypatch.delenv("JARVIS_STRICT_LOCAL", raising=False)
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    settings_db.init_db(force=True)
    monkeypatch.setattr(cost_tracker, "_store_path", lambda: tmp_path / "cost_usage.json")
    monkeypatch.setattr(cost_tracker, "_today", lambda: "2030-02-01")
    cost_tracker.reset()
    clear_recent_runs()

    monkeypatch.setitem(http_client._local_flag_cache, "api.anthropic.com", (time.monotonic(), False))
    monkeypatch.setitem(
        http_client._local_flag_cache, "generativelanguage.googleapis.com", (time.monotonic(), False)
    )
    monkeypatch.setitem(http_client._local_flag_cache, "127.0.0.1", (time.monotonic(), True))

    router = hybrid.HybridRouter()
    router._cloud_available = True
    router._claude_available = True
    router._local_available = True
    router._claude_model = _CLAUDE
    router._local_model = "local-fast"
    router._deep_model = "local-deep"
    router._backend_name = "lm-studio"
    monkeypatch.setattr(router, "get_agent_policy", lambda _agent: hybrid.POLICY_CLAUDE)

    # Deliberately use a plain SimpleNamespace without Orchestrator._own_bill bound on the instance
    # so the route's fallback billing path is exercised directly.
    orch = SimpleNamespace(llm_router=router)
    monkeypatch.setattr(web, "orch", orch)

    app = FastAPI()
    app.include_router(moa_router)
    app.dependency_overrides[admin_guard] = lambda: None
    yield app, orch, router
    clear_recent_runs()
    cost_tracker.reset()


async def _post_run(app: FastAPI, orch: object, preset: str = "council", prompt: str = _PROMPT) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post("/api/llm/moa/run", json={"preset": preset, "prompt": prompt})
    await after_turn.bills_of(orch).settled(timeout=5.0)
    return resp


@pytest.mark.asyncio
async def test_repeated_cloud_moa_runs_accumulate_and_enforce_daily_spend_cap(moa_env):
    app, orch, router = moa_env
    cloud_calls: list[httpx.Request] = []
    local_calls: list[httpx.Request] = []

    def respond(request):
        cloud_calls.append(request)
        return httpx.Response(
            200,
            json={
                "content": [{"type": "text", "text": "cloud synthesis answer"}],
                "stop_reason": "end_turn",
                "usage": dict(_CERTIFIED),
            },
        )

    router._claude_backend = _claude(respond)
    router._backend = _local(local_calls, {"prompt_tokens": 40, "completion_tokens": 8})
    router.set_daily_cost_cap(0.80)

    # 1 cloud proposer + 1 local proposer + 1 cloud aggregator = 2 * $0.225 = $0.45 per run;
    # two runs reach $0.90 >= $0.80 cap so the third run is refused upfront with 409.
    save_preset(
        validate_preset(
            "council",
            proposers=["claude", "local"],
            aggregator="claude",
        )
    )

    first = await _post_run(app, orch)
    assert first.status_code == 200, first.text
    assert len(cloud_calls) == 2 and len(local_calls) == 1
    assert cost_tracker.daily_report()["today_usd"] == 0.45

    second = await _post_run(app, orch)
    assert second.status_code == 200, second.text
    assert len(cloud_calls) == 4 and len(local_calls) == 2
    assert cost_tracker.daily_report()["today_usd"] == 0.90

    # Third run is blocked before any cloud or local request leaves because $0.90 >= $0.80 cap.
    third = await _post_run(app, orch)
    assert third.status_code == 503, third.text
    assert third.json()["error"] == "moa_backend_unavailable"
    assert "daily cloud limit" in third.json()["detail"].lower()
    assert len(cloud_calls) == 4 and len(local_calls) == 2

    report = cost_tracker.daily_report()
    assert report["today_unpriced_calls"] == 0 and report["unmeasured_calls"] == 0
    rows = {
        (row["route"], row["model"], row["locality"]): (
            row["calls"],
            row["provider_usage_calls"],
            row["cost_usd"],
        )
        for row in report["rows"]
    }
    assert rows[("claude", _CLAUDE, "cloud")] == (4, 4, 0.90)
    assert rows[("local", "local-fast", "local")] == (2, 2, 0.0)


@pytest.mark.asyncio
async def test_uncounted_and_partial_cloud_moa_runs_are_billed_on_estimates_and_floors(
    moa_env, monkeypatch
):
    app, orch, router = moa_env

    # 1. Cloud proposers and aggregator omit usage counts completely -> estimated input & output billed.
    def uncounted_claude(_request):
        return httpx.Response(
            200,
            json={
                "content": [{"type": "text", "text": "detailed proposal text " * 25}],
                "stop_reason": "end_turn",
            },
        )

    router._claude_backend = _claude(uncounted_claude)
    router._backend = _local([])
    save_preset(validate_preset("uncounted", proposers=["claude", "local"], aggregator="claude"))

    res = await _post_run(app, orch, preset="uncounted")
    assert res.status_code == 200, res.text
    report = cost_tracker.daily_report()
    assert report["today_usd"] > 0 and report["today_unpriced_calls"] == 0
    assert report["unmeasured_calls"] == 1  # the uncounted local proposer
    (claude_row,) = report["rows"]
    assert (claude_row["route"], claude_row["calls"], claude_row["estimated_calls"]) == ("claude", 2, 2)
    assert claude_row["input_tokens"] > 100 and claude_row["output_tokens"] > 50

    # 2. Gemini partial counts (thoughtsTokenCount present without tool-use counter) act as a billing floor.
    cost_tracker.reset()

    def gemini_partial(_request):
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {"content": {"parts": [{"text": "gemini synthesis"}]}, "finishReason": "STOP"}
                ],
                "usageMetadata": {
                    "promptTokenCount": 60_000,
                    "candidatesTokenCount": 10,
                    "thoughtsTokenCount": 900,
                    "totalTokenCount": 60_910,
                },
            },
        )

    gem = GeminiBackend("fixture-key", model="gemini-2.5-flash")
    gem.client = llm_async_client(
        "gemini", transport=httpx.MockTransport(gemini_partial), trust_env=False
    )
    router._gemini_backend = gem
    router._gemini_model = "gemini-2.5-flash"
    monkeypatch.setattr(router, "check_data_handling", lambda *_a, **_kw: None)
    save_preset(validate_preset("gem-floor", proposers=["local", "local-deep"], aggregator="gemini"))

    res_gem = await _post_run(app, orch, preset="gem-floor")
    assert res_gem.status_code == 200, res_gem.text
    (gem_row,) = cost_tracker.daily_report()["rows"]
    assert (gem_row["model"], gem_row["calls"], gem_row["estimated_calls"]) == (
        "gemini-2.5-flash",
        1,
        1,
    )
    assert (gem_row["input_tokens"], gem_row["output_tokens"]) == (60_000, 910)


@pytest.mark.asyncio
async def test_dispatched_cloud_moa_member_that_fails_or_cancels_in_flight_is_billed(moa_env):
    app, orch, router = moa_env

    # 1. Cloud proposer fails with HTTP 500 after leaving this machine (quorum met by 2 local proposers).
    sent_500: list[httpx.Request] = []

    def fail_500(request):
        sent_500.append(request)
        return httpx.Response(500, json={"type": "error", "error": {"type": "api_error"}})

    router._claude_backend = _claude(fail_500)
    router._backend = _local([])
    save_preset(
        validate_preset(
            "quorum-survives-500",
            proposers=["claude", "local", "local-deep"],
            aggregator="local",
            min_quorum=2,
        )
    )

    res = await _post_run(app, orch, preset="quorum-survives-500")
    assert res.status_code == 200, res.text
    assert len(sent_500) >= 1
    (row_500,) = cost_tracker.daily_report()["rows"]
    assert (row_500["route"], row_500["locality"], row_500["calls"], row_500["estimated_calls"]) == (
        "claude",
        "cloud",
        1,
        1,
    )
    assert row_500["input_tokens"] > 0 and row_500["output_tokens"] == 0 and row_500["cost_usd"] > 0

    # 2. Cloud run cancelled while both cloud proposers are in flight still bills sent tokens.
    cost_tracker.reset()
    in_flight: list[httpx.Request] = []
    both_dispatched = asyncio.Event()
    never = asyncio.Event()

    async def hang_after_dispatch(request):
        in_flight.append(request)
        if len(in_flight) == 2:
            both_dispatched.set()
        await never.wait()

    router._claude_backend = _claude(hang_after_dispatch)
    save_preset(
        validate_preset(
            "cancel-flight",
            proposers=["claude", f"claude:{_CLAUDE}"],
            aggregator="local",
        )
    )

    task = asyncio.create_task(_post_run(app, orch, preset="cancel-flight"))
    await asyncio.wait_for(both_dispatched.wait(), 10.0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await after_turn.bills_of(orch).settled(timeout=5.0)

    (row_cancel,) = cost_tracker.daily_report()["rows"]
    assert (row_cancel["route"], row_cancel["calls"], row_cancel["estimated_calls"]) == ("claude", 2, 2)
    assert row_cancel["input_tokens"] > 0 and row_cancel["output_tokens"] == 0 and row_cancel["cost_usd"] > 0
