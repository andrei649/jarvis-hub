"""Two opinions on a cloud route are written into the daily spend meter. No live providers."""
import asyncio
import time

import httpx
import pytest

from agents.core import cost_tracker, http_client, settings_db
from agents.core.agent_opinions import run_opinions
from agents.core.llm import data_handling
from agents.core.llm import hybrid_router as hybrid
from agents.core.llm.anthropic import ClaudeBackend
from agents.core.llm.base import LMStudioBackend
from agents.core.llm.egress import llm_async_client
from agents.core.llm.gemini import GeminiBackend

_CLAUDE = "claude-sonnet-4-5"
_QUESTION = "Which of two invented plans is safer?"
# 50k in and 5k out on Sonnet 4.5 is 0.225 USD for each opinion.
_CERTIFIED = {"input_tokens": 50_000, "output_tokens": 5_000,
              "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}


def _claude(respond):
    backend = ClaudeBackend("fixture-key", model=_CLAUDE)
    backend.client = llm_async_client("anthropic", transport=httpx.MockTransport(respond), trust_env=False)
    return backend


def _local(sent, usage=None):
    def respond(request):
        sent.append(request)
        body = {"choices": [{"message": {"content": "local answer"}, "finish_reason": "stop"}]}
        return httpx.Response(200, json={**body, "usage": usage} if usage else body)

    backend = LMStudioBackend()
    backend.client = llm_async_client("lm-studio", base_url="http://localhost:1234",
                                      transport=httpx.MockTransport(respond), trust_env=False)
    return backend


@pytest.fixture
def router(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    monkeypatch.delenv("JARVIS_STRICT_LOCAL", raising=False)
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    settings_db.init_db(force=True)
    monkeypatch.setattr(cost_tracker, "_store_path", lambda: tmp_path / "cost_usage.json")
    monkeypatch.setattr(cost_tracker, "_today", lambda: "2030-02-01")
    cost_tracker.reset()
    # The quota hook classifies a provider host by resolving it: answer from its cache, off DNS.
    monkeypatch.setitem(http_client._local_flag_cache, "api.anthropic.com", (time.monotonic(), False))
    instance = hybrid.HybridRouter()
    instance._cloud_available = instance._claude_available = instance._local_available = True
    instance._claude_model, instance._local_model = _CLAUDE, "local-test"
    instance._backend_name = "lm-studio"
    monkeypatch.setattr(instance, "get_agent_policy", lambda _agent: hybrid.POLICY_CLAUDE)
    yield instance
    cost_tracker.reset()


async def _ask(router, *, allow_cloud=True):
    return await run_opinions(router, _QUESTION, ["alpha", "beta"], allow_cloud=allow_cloud)


@pytest.mark.asyncio
async def test_repeated_cloud_opinions_reach_the_daily_limit(router):
    """Each comparison is billed, so the one after the limit is no longer sent to the cloud."""
    cloud, local, both_sent = [], [], []

    async def respond(request):
        # Both members are in flight before either is answered, as on a real network.
        cloud.append(request)
        if len(cloud) % 2 == 0:
            both_sent[-1].set()
        await asyncio.wait_for(both_sent[-1].wait(), 10)
        return httpx.Response(200, json={"content": [{"type": "text", "text": "cloud answer"}],
                                         "stop_reason": "end_turn", "usage": dict(_CERTIFIED)})

    router._claude_backend = _claude(respond)
    router._backend = _local(local, {"prompt_tokens": 40, "completion_tokens": 4})
    router.set_daily_cost_cap(0.5)

    rounds = []
    for _ in range(3):
        both_sent.append(asyncio.Event())
        opinions = await _ask(router)
        assert all(row["ok"] for row in opinions)
        rounds.append(([row["route"] for row in opinions], cost_tracker.daily_report()["today_usd"]))

    assert rounds == [
        (["claude", "claude"], 0.45),
        (["claude", "claude"], 0.9),
        (["local-fallback", "local-fallback"], 0.9),
    ]
    assert len(cloud) == 4 and len(local) == 2
    report = cost_tracker.daily_report()
    assert report["today_unpriced_calls"] == 0 and report["unmeasured_calls"] == 0
    assert [(row["route"], row["model"], row["locality"], row["calls"], row["provider_usage_calls"],
             row["cost_usd"]) for row in report["rows"]] == [
        ("claude", _CLAUDE, "cloud", 4, 4, 0.9),
        ("local-fallback", "local-test", "local", 2, 2, 0.0),
    ]
    by_agent = cost_tracker.get_summary()["agents"]
    assert {name: (row["calls"], row["cost_usd"]) for name, row in by_agent.items()} == {
        "alpha": (3, 0.45), "beta": (3, 0.45)}


@pytest.mark.asyncio
async def test_a_cloud_opinion_without_certified_counts_is_still_billed(router):
    """A reply the provider did not count is priced on an estimate, never left out."""
    def respond(_request):
        return httpx.Response(200, json={"content": [{"type": "text", "text": "cloud answer " * 40}],
                                         "stop_reason": "end_turn"})

    router._claude_backend, router._backend = _claude(respond), _local([])
    opinions = await _ask(router)
    assert [row["ok"] for row in opinions] == [True, True]

    report = cost_tracker.daily_report()
    assert report["today_usd"] > 0 and report["today_unpriced_calls"] == 0
    (row,) = report["rows"]
    assert (row["route"], row["model"], row["locality"]) == ("claude", _CLAUDE, "cloud")
    assert (row["calls"], row["estimated_calls"], row["provider_usage_calls"]) == (2, 2, 0)
    assert row["input_tokens"] > 0 and row["output_tokens"] > 0


@pytest.mark.asyncio
async def test_gemini_thinking_is_billed_when_a_counter_is_missing(router, monkeypatch):
    """Without the tool-use counter the counts are not certified, but the thinking was billed."""
    def respond(_request):
        return httpx.Response(200, json={
            "candidates": [{"content": {"parts": [{"text": "cloud answer"}]}, "finishReason": "STOP"}],
            "usageMetadata": {"promptTokenCount": 60_000, "candidatesTokenCount": 10,
                              "thoughtsTokenCount": 900, "totalTokenCount": 60_910}})

    backend = GeminiBackend("fixture-key", model="gemini-2.5-flash")
    backend.client = llm_async_client("gemini", transport=httpx.MockTransport(respond), trust_env=False)
    monkeypatch.setitem(http_client._local_flag_cache, "generativelanguage.googleapis.com",
                        (time.monotonic(), False))
    monkeypatch.setattr(router, "get_agent_policy", lambda _agent: hybrid.POLICY_CLOUD)
    # The shipped gate asks for the owner's consent to this provider; that is not under test.
    monkeypatch.setattr(router, "check_data_handling", lambda *_args, **_kwargs: None)
    router._gemini_backend, router._backend = backend, _local([])

    opinions = await _ask(router)
    assert [(row["ok"], row["route"]) for row in opinions] == [(True, "cloud"), (True, "cloud")]

    (row,) = cost_tracker.daily_report()["rows"]
    assert (row["route"], row["model"], row["locality"]) == ("cloud", "gemini-2.5-flash", "cloud")
    assert (row["calls"], row["estimated_calls"], row["provider_usage_calls"]) == (2, 2, 0)
    assert (row["input_tokens"], row["output_tokens"]) == (120_000, 1820)


@pytest.mark.asyncio
async def test_claude_counts_without_every_cache_field_are_a_floor(router):
    """A partial count is never priced below what it states, cached input included."""
    usage = {"input_tokens": 50_000, "output_tokens": 5_000, "cache_read_input_tokens": 10_000}

    def respond(_request):
        return httpx.Response(200, json={"content": [{"type": "text", "text": "cloud answer"}],
                                         "stop_reason": "end_turn", "usage": usage})

    router._claude_backend, router._backend = _claude(respond), _local([])
    assert all(row["ok"] for row in await _ask(router))

    (row,) = cost_tracker.daily_report()["rows"]
    assert (row["calls"], row["estimated_calls"], row["provider_usage_calls"]) == (2, 2, 0)
    assert (row["input_tokens"], row["output_tokens"]) == (120_000, 10_000)


@pytest.mark.asyncio
async def test_a_bracketed_answer_without_counts_is_billed_for_its_text(router):
    """Text that opens with "[" came back from the provider; only a failure marker did not."""
    def respond(_request):
        return httpx.Response(200, json={"content": [{"type": "text", "text": "[1] cloud answer " * 40}],
                                         "stop_reason": "end_turn"})

    router._claude_backend, router._backend = _claude(respond), _local([])
    await _ask(router)

    (row,) = cost_tracker.daily_report()["rows"]
    assert (row["calls"], row["estimated_calls"]) == (2, 2) and row["output_tokens"] > 0


@pytest.mark.asyncio
async def test_a_connection_that_fails_after_dispatch_is_an_estimated_call(router):
    """The meter cannot tell how much left before the failure, so it counts the question."""
    def respond(request):
        raise httpx.ConnectError("synthetic refusal", request=request)

    router._claude_backend, router._backend = _claude(respond), _local([])
    opinions = await _ask(router)
    assert [row.get("reason") for row in opinions] == ["generation_failed", "generation_failed"]

    (row,) = cost_tracker.daily_report()["rows"]
    assert (row["calls"], row["estimated_calls"]) == (2, 2)
    assert row["input_tokens"] > 0 and row["output_tokens"] == 0


@pytest.mark.asyncio
async def test_a_cloud_opinion_that_failed_after_it_was_sent_is_still_billed(router):
    """The request left this machine, so the question it carried counts toward the limit."""
    sent = []

    def respond(request):
        sent.append(request)
        return httpx.Response(500, json={"type": "error", "error": {"type": "api_error"}})

    router._claude_backend, router._backend = _claude(respond), _local([])
    opinions = await _ask(router)
    assert [row.get("reason") for row in opinions] == ["generation_failed", "generation_failed"]
    assert len(sent) == 2

    (row,) = cost_tracker.daily_report()["rows"]
    assert (row["route"], row["locality"], row["calls"], row["estimated_calls"]) == ("claude", "cloud", 2, 2)
    assert row["input_tokens"] > 0 and row["output_tokens"] == 0 and row["cost_usd"] > 0


@pytest.mark.asyncio
async def test_a_cloud_opinion_cancelled_in_flight_is_still_billed(router):
    """A closed browser tab cancels the wait, not what the provider already received."""
    sent, both_sent, never = [], asyncio.Event(), asyncio.Event()

    async def respond(request):
        sent.append(request)
        if len(sent) == 2:
            both_sent.set()
        await never.wait()

    router._claude_backend, router._backend = _claude(respond), _local([])
    work = asyncio.create_task(_ask(router))
    await asyncio.wait_for(both_sent.wait(), 10)
    work.cancel()
    with pytest.raises(asyncio.CancelledError):
        await work

    (row,) = cost_tracker.daily_report()["rows"]
    assert (row["route"], row["locality"], row["calls"], row["estimated_calls"]) == ("claude", "cloud", 2, 2)
    assert row["input_tokens"] > 0 and row["output_tokens"] == 0 and row["cost_usd"] > 0


@pytest.mark.asyncio
async def test_a_local_opinion_without_counts_is_unmeasured_and_holds_no_cloud(router, monkeypatch):
    """A local call bills nothing: without counts it is a counted call, not an unknown price."""
    sent = []
    monkeypatch.setattr(router, "get_agent_policy", lambda _agent: hybrid.POLICY_LOCAL)
    router._claude_backend, router._backend = _claude(lambda _request: httpx.Response(500)), _local(sent)
    router.set_daily_cost_cap(0.5)

    opinions = await _ask(router, allow_cloud=False)
    assert [(row["ok"], row["route"]) for row in opinions] == [(True, "local"), (True, "local")]
    assert len(sent) == 2

    report = cost_tracker.daily_report()
    assert report["rows"] == [] and report["unmeasured_calls"] == 2
    assert report["today_usd"] == 0 and report["today_unpriced_calls"] == 0
    assert router._cloud_permitted()


@pytest.mark.asyncio
async def test_an_opinion_that_was_never_sent_records_nothing(router):
    """A refusal before the request leaves is not usage."""
    sent = []

    def respond(request):
        sent.append(request)
        return httpx.Response(200, json={"content": [{"type": "text", "text": "cloud answer"}],
                                         "usage": dict(_CERTIFIED)})

    router._claude_backend, router._backend = _claude(respond), _local(sent)
    opinions = await _ask(router, allow_cloud=False)
    assert [row["reason"] for row in opinions] == ["cloud_disabled", "cloud_disabled"]

    def refuse(*_args, **_kwargs):
        raise data_handling.DataHandlingRefused("synthetic refusal")

    router.check_data_handling = refuse
    opinions = await _ask(router)
    assert [row["reason"] for row in opinions] == ["generation_failed", "generation_failed"]
    assert not sent
    report = cost_tracker.daily_report()
    assert report["rows"] == [] and report["unmeasured_calls"] == 0 and report["recorded"] is False
