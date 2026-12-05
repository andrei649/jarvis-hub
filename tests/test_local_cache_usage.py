"""WP-18 (HX-05 / HX-07 / HX-08): local LM Studio and Ollama cache-hit reporting + backend switch reset."""

from __future__ import annotations

import itertools

import httpx

from agents.core import turn_usage
from agents.core.llm.tool_dialects import lmstudio_usage, ollama_usage
from agents.core.status_cache_epoch import EPOCHS
from agents.core.turn_usage import (
    model_usage_scope,
    record_dispatch,
    record_usage,
    turn_usage_scope,
)


def _lmstudio_req(model: str = "qwen-local") -> httpx.Request:
    return httpx.Request("POST", "http://127.0.0.1:1234/v1/chat/completions", json={"model": model})


def _ollama_req(model: str = "qwen-local") -> httpx.Request:
    return httpx.Request("POST", "http://127.0.0.1:11434/api/chat", json={"model": model})


def test_local_providers_report_cache_hit_when_cached_tokens_supplied_and_reset_on_backend_switch(monkeypatch):
    EPOCHS.invalidate_selection()
    ticks = itertools.count(1.0)
    monkeypatch.setattr(turn_usage.time, "monotonic", lambda: next(ticks))
    scope = ("web:owner", "session-local", "instance-1")

    try:
        # Turn 1: LM Studio supplies OpenAI-compatible prompt_tokens_details.cached_tokens.
        with turn_usage_scope() as collector:
            assert collector.claim_session("session-local")
            assert collector.bind_status_scope(scope)
            with model_usage_scope(model="qwen-local", route="local", agent_id="frigga"):
                record_dispatch("lm-studio", _lmstudio_req())
                record_usage(lmstudio_usage({
                    "usage": {
                        "prompt_tokens": 500,
                        "completion_tokens": 40,
                        "prompt_tokens_details": {"cached_tokens": 300},
                    }
                }))
            status = collector.status_snapshot()
            snap = collector.snapshot()
            assert collector.commit_reply("session-local") == [{"provider": "lm-studio", "model": "qwen-local"}]
            reply_usage = collector.reply_usage("session-local")

        assert status["model"] == "qwen-local"
        assert status["cache_hit"] == 60.0
        assert snap["input_tokens"] == 500
        assert snap["output_tokens"] == 40
        assert snap["cost_basis"] == "local_zero"
        assert snap["estimated_cost_usd"] == 0.0
        assert reply_usage is not None and reply_usage["cache_read_tokens"] == 300

        # Turn 2: Switch backend to Ollama in the same conversation; active provider's cache ratio applies.
        with turn_usage_scope() as collector:
            assert collector.claim_session("session-local")
            assert collector.bind_status_scope(scope)
            with model_usage_scope(model="qwen-local", route="local", agent_id="frigga"):
                record_dispatch("ollama", _ollama_req())
                record_usage(ollama_usage({
                    "prompt_eval_count": 400,
                    "eval_count": 25,
                    "prompt_cache_tokens": 200,
                }))
            status2 = collector.status_snapshot()
            snap2 = collector.snapshot()
            assert collector.commit_reply("session-local") == [{"provider": "ollama", "model": "qwen-local"}]
            reply_usage2 = collector.reply_usage("session-local")

        assert status2["model"] == "qwen-local"
        assert status2["cache_hit"] == 50.0
        assert snap2["input_tokens"] == 400
        assert snap2["cost_basis"] == "local_zero"
        assert reply_usage2 is not None and reply_usage2["cache_read_tokens"] == 200

        # Turn 3: Local response omitting cached breakdown hides cache_hit rather than guessing.
        with turn_usage_scope() as collector:
            assert collector.bind_status_scope(scope)
            with model_usage_scope(model="qwen-local", route="local", agent_id="frigga"):
                record_dispatch("ollama", _ollama_req())
                record_usage(ollama_usage({
                    "prompt_eval_count": 400,
                    "eval_count": 25,
                }))
            status3 = collector.status_snapshot()

        assert "cache_hit" not in status3
    finally:
        EPOCHS.invalidate_selection()
