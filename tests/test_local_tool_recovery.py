"""Local model recovery resumes a tool conversation without replaying ToolRPC effects."""

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from agents.core import settings_db
from agents.core.agent import Agent
from agents.core.agent_runtime import AgentToolRuntime
from agents.core.llm.base import LMStudioBackend, OllamaBackend, is_backend_failure_reply
from agents.core.llm.egress import llm_async_client
from agents.core.llm.provider_errors import provider_failure_scope
from agents.core.tool_rpc import ToolRPCServer
from agents.core.turn_notices import open_turn_notices, reset_turn_notices
from agents.core.turn_usage import model_calls_from_snapshot, turn_usage_scope

ORIGIN = "http://127.0.0.1:1234"


@pytest.fixture
def choices(tmp_path, monkeypatch):
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    settings_db.init_db(force=True)

    def save(*models, provider="lm-studio"):
        settings_db.put_category("llm", {"local_fallbacks": [
            {"provider": provider, "origin": ORIGIN, "model": model} for model in models
        ]})

    return save


def _reply(content="done", *, calls=(), input_tokens=7, output_tokens=3):
    return httpx.Response(200, json={
        "choices": [{"message": {"role": "assistant", "content": content,
                                 "tool_calls": list(calls)},
                     "finish_reason": "tool_calls" if calls else "stop"}],
        "usage": {"prompt_tokens": input_tokens, "completion_tokens": output_tokens,
                  "total_tokens": input_tokens + output_tokens},
    })


def _call(call_id, value, *, raw=None):
    return {"id": call_id, "type": "function", "function": {
        "name": "echo", "arguments": raw or json.dumps({"value": value})}}


async def _exercise(answer, *, ollama=False, on_token=None, after_tool=None, setup_backend=None,
                    usage_sink=None, **limits):
    provider = "ollama" if ollama else "lm-studio"
    backend = (OllamaBackend if ollama else LMStudioBackend)(ORIGIN, trust_env=False)
    await backend.client.aclose()
    requests, effects, events, usage_reports = [], [], [], []

    def serve(request):
        body = json.loads(request.content)
        requests.append((request.url.path, body))
        return answer(request, body, len(requests))

    backend.client = llm_async_client(provider, base_url=ORIGIN, trust_env=False,
                                      transport=httpx.MockTransport(serve))
    if setup_backend:
        setup_backend(backend)
    server = ToolRPCServer()

    async def echo(args):
        effects.append(args["value"])
        if after_tool:
            after_tool()
        return {"value": args["value"]}

    server.register_tool("echo", echo, description="Echo a value", input_schema={
        "type": "object", "properties": {"value": {"type": "string"}},
        "required": ["value"], "additionalProperties": False,
    })
    agent = object.__new__(Agent)
    agent.id = "friday"
    agent.tool_event_sink = events.append
    agent.tool_runtime = AgentToolRuntime(server, enabled=lambda: True, **limits)
    agent._checkpoint_manager = None
    agent.llm_router = SimpleNamespace(
        _backend=backend, _local_model="first", model_manager=None,
        is_model_approved=lambda agent_id, model: True,
        check_data_handling=lambda backend, model: None,
    )
    notices, token = open_turn_notices()
    try:
        with provider_failure_scope() as failures, turn_usage_scope() as usage:
            reply = await agent._generate_response(
                backend, "first", "private question", "instructions", 64, 0,
                on_token=on_token, usage_sink=usage_sink or usage_reports.append,
            )
        return SimpleNamespace(reply=reply, requests=requests, effects=effects,
                               events=events, failures=failures, notices=notices,
                               usage_reports=usage_reports,
                               usage=usage.snapshot(), calls=model_calls_from_snapshot(usage.snapshot()),
                               selected=agent.llm_router._local_model)
    finally:
        reset_turn_notices(token)
        await backend.aclose()


@pytest.mark.parametrize("stream", [False, True])
async def test_failed_followup_resumes_with_exact_tool_history_once(choices, stream):
    choices("second")
    tokens = []

    def answer(request, body, number):
        if number == 1:
            return _reply(calls=[_call("one", "alpha")])
        if number == 2:
            return httpx.Response(503)
        assert body["model"] == "second"
        assert body["tools"] and body["tool_choice"] == "auto"
        assert body["messages"][-2]["tool_calls"] == [_call("one", "alpha")]
        assert body["messages"][-1]["tool_call_id"] == "one"
        assert json.loads(body["messages"][-1]["content"]) == {
            "ok": True, "tool": "echo", "result": {"value": "alpha"}}
        return _reply("alternate answer", input_tokens=11, output_tokens=4)

    result = await _exercise(answer, on_token=tokens.append if stream else None)
    assert [body["model"] for _, body in result.requests] == ["first", "first", "second"]
    assert result.effects == ["alpha"]
    assert result.reply == "alternate answer"
    assert tokens == (["alternate answer"] if stream else [])
    assert result.selected == "first"
    assert not result.failures
    assert result.calls == [{"provider": "lm-studio", "model": "first"},
                            {"provider": "lm-studio", "model": "second"}]
    assert result.usage["api_calls"] == 3
    assert result.usage["input_tokens"] is None
    assert [usage.counts_complete for usage in result.usage_reports] == [True, False, True]
    assert any(n["code"].startswith("local_model_fallback_") and "second" in n["text"]
               and "HTTP 503" in n["text"] for n in result.notices)


async def test_alternate_stays_selected_for_distinct_next_tool(choices):
    choices("second", "third")

    def answer(request, body, number):
        if number == 1:
            return _reply(calls=[_call("one", "alpha")])
        if number == 2:
            return httpx.Response(503)
        if number == 3:
            assert body["model"] == "second"
            return _reply(calls=[_call("two", "beta")])
        assert body["model"] == "second"
        assert [row["tool_call_id"] for row in body["messages"] if row["role"] == "tool"] == ["one", "two"]
        return _reply("both done")

    result = await _exercise(answer)
    assert [body["model"] for _, body in result.requests] == ["first", "first", "second", "second"]
    assert result.effects == ["alpha", "beta"]
    assert result.reply == "both done" and result.selected == "first"


async def test_alternate_cannot_repeat_an_effect_with_new_call_id(choices):
    choices("second")

    def answer(request, body, number):
        if number == 1:
            return _reply(calls=[_call("one", "alpha")])
        if number == 2:
            return httpx.Response(503)
        return _reply(calls=[_call("different-id", "alpha", raw='{"value": "alpha"}')])

    result = await _exercise(answer)
    assert result.effects == ["alpha"]
    assert "repeat" in result.reply.lower()


@pytest.mark.parametrize("failure", ["auth", "ambiguous", "cancel"])
async def test_non_retryable_followup_does_not_dispatch_alternate(choices, failure):
    choices("second")

    def answer(request, body, number):
        if number == 1:
            return _reply(calls=[_call("one", "alpha")])
        if failure == "auth":
            return httpx.Response(401)
        if failure == "ambiguous":
            raise httpx.ReadTimeout("uncertain", request=request)
        raise asyncio.CancelledError

    if failure == "cancel":
        with pytest.raises(asyncio.CancelledError):
            await _exercise(answer)
        return
    result = await _exercise(answer)
    assert [body["model"] for _, body in result.requests] == ["first", "first"]
    assert result.effects == ["alpha"]
    assert is_backend_failure_reply(result.reply)
    assert result.failures[-1].status == (401 if failure == "auth" else None)


async def test_revoked_choice_after_tool_never_reaches_alternate(choices):
    choices("second")

    def answer(request, body, number):
        if number == 1:
            return _reply(calls=[_call("one", "alpha")])
        return httpx.Response(503)

    result = await _exercise(answer, after_tool=lambda: choices())
    assert [body["model"] for _, body in result.requests] == ["first", "first"]
    assert result.effects == ["alpha"] and is_backend_failure_reply(result.reply)


async def test_ordered_exhaustion_preserves_only_last_failure(choices):
    choices("second", "third")

    def answer(request, body, number):
        if number == 1:
            return _reply(calls=[_call("one", "alpha")])
        return httpx.Response(503)

    result = await _exercise(answer)
    assert [body["model"] for _, body in result.requests] == ["first", "first", "second", "third"]
    assert result.effects == ["alpha"] and is_backend_failure_reply(result.reply)
    assert [failure.model for failure in result.failures] == ["third"]


async def test_an_alternate_with_a_tiny_window_is_skipped_and_the_failure_is_reported(choices):
    choices("second")

    def answer(request, body, number):
        if number == 1:
            return _reply(calls=[_call("one", "alpha")])
        return httpx.Response(503)

    result = await _exercise(
        answer, setup_backend=lambda backend: setattr(
            backend, "context_window", lambda model: 80 if model == "second" else None))
    assert [body["model"] for _, body in result.requests] == ["first", "first"]
    assert result.effects == ["alpha"]
    assert is_backend_failure_reply(result.reply) and [f.model for f in result.failures] == ["first"]


async def test_revocation_after_alternate_tool_reply_prevents_effect(choices):
    from agents.core.llm.data_handling import DataHandlingRefused

    choices("second")
    seen, effects = [], []

    def answer(request, body, number):
        seen.append(body["model"])
        if number == 1:
            return _reply(calls=[_call("one", "alpha")])
        if number == 2:
            return httpx.Response(503)
        choices()
        return _reply(calls=[_call("two", "beta")])

    with pytest.raises(DataHandlingRefused):
        await _exercise(answer, after_tool=lambda: effects.append("first tool ran"))
    assert seen == ["first", "first", "second"]
    assert effects == ["first tool ran"]


async def test_repeat_in_alternate_batch_refuses_entire_batch(choices):
    choices("second")

    def answer(request, body, number):
        if number == 1:
            return _reply(calls=[_call("one", "alpha")])
        if number == 2:
            return httpx.Response(503)
        return _reply(calls=[_call("two", "beta"), _call("three", "alpha")])

    result = await _exercise(answer)
    assert [body["model"] for _, body in result.requests] == ["first", "first", "second"]
    assert result.effects == ["alpha"]
    assert "repeat" in result.reply.lower()


@pytest.mark.parametrize("same_batch", [True, False])
async def test_replacement_cannot_repeat_its_own_new_action(choices, same_batch):
    choices("second")

    def answer(request, body, number):
        if number == 1:
            return httpx.Response(503)
        first, repeat = _call("one", "alpha"), _call("two", "alpha")
        if number == 2:
            return _reply(calls=[first, repeat] if same_batch else [first])
        return _reply(calls=[repeat]) if number == 3 else _reply()

    result = await _exercise(answer)
    assert result.effects == ([] if same_batch else ["alpha"])
    assert "repeat" in result.reply.lower()


@pytest.mark.parametrize("sender", ["first", "replacement"])
async def test_a_call_sent_twice_under_one_id_never_runs_twice(choices, sender):
    """H411: the same call twice in one response (same id) is one call. From the first
    model it runs once and is answered once; a replacement model's batch that repeats an
    action is still refused whole, so nothing in it runs."""
    choices("second")
    twice = [_call("same", "alpha"), _call("same", "alpha")]

    def answer(request, body, number):
        if sender == "first":
            return _reply(calls=twice) if number == 1 else _reply()
        if number == 1:
            return httpx.Response(503)
        return _reply(calls=twice) if number == 2 else _reply()

    result = await _exercise(answer)
    if sender == "first":
        assert result.effects == ["alpha"] and result.reply == "done"
        final = result.requests[-1][1]["messages"]
        assert [call["id"] for row in final if row["role"] == "assistant"
                for call in row.get("tool_calls") or ()] == ["same"]
        assert [row["tool_call_id"] for row in final if row["role"] == "tool"] == ["same"]
    else:
        assert result.effects == []
        assert "repeat" in result.reply.lower()


@pytest.mark.parametrize("fallbacks", [(), ("second",)])
async def test_a_413_after_a_tool_never_runs_the_tool_again(choices, fallbacks):
    """H411: the request after a tool step is refused as too large. It is not resent, not
    even to a configured replacement model: the turn ends with the provider's error and
    the tool that ran is never run again."""
    choices(*fallbacks)

    def answer(request, body, number):
        if number == 1:
            return _reply(calls=[_call("one", "alpha")])
        if number == 2:
            return httpx.Response(413, json={"error": {"message": "request too large"}})
        return _reply(calls=[_call("again", "alpha")])

    result = await _exercise(answer)
    assert [body["model"] for _, body in result.requests] == ["first", "first"]
    assert result.effects == ["alpha"]
    assert is_backend_failure_reply(result.reply)
    assert result.failures[-1].status == 413


async def test_broken_usage_sink_does_not_abort_recovery(choices):
    choices("second")

    def broken(usage):
        raise RuntimeError("meter unavailable")

    def answer(request, body, number):
        return httpx.Response(503) if number == 1 else _reply()

    result = await _exercise(answer, usage_sink=broken)
    assert result.reply == "done"


async def test_ollama_retry_uses_native_tool_history_and_strict_local_wire(choices):
    choices("second", provider="ollama")

    def answer(request, body, number):
        assert request.url.path == "/api/chat"
        if number == 1:
            return httpx.Response(200, json={"message": {"role": "assistant", "content": "",
                "tool_calls": [{"id": "one", "function": {"name": "echo", "arguments": {"value": "alpha"}}}]},
                "done": True})
        if number == 2:
            return httpx.Response(503)
        assert body["model"] == "second:latest:local"
        assert body["tools"]
        assert body["messages"][-2]["tool_calls"] == [{"id": "one", "function": {
            "name": "echo", "arguments": {"value": "alpha"}}}]
        assert body["messages"][-1]["tool_call_id"] == "one"
        assert body["messages"][-1]["tool_name"] == "echo"
        return httpx.Response(200, json={"message": {"role": "assistant", "content": "done"},
                                         "done": True})

    result = await _exercise(answer, ollama=True)
    assert [body["model"] for _, body in result.requests] == ["first", "first", "second:latest:local"]
    assert result.effects == ["alpha"] and result.reply == "done"
    assert result.calls[-1] == {"provider": "ollama", "model": "second:latest:local"}


@pytest.mark.parametrize("cap", [0, 1])
async def test_switch_keeps_tool_cap_and_iteration_budget(choices, cap):
    choices("second")

    def answer(request, body, number):
        if number == 1:
            return _reply(calls=[_call("one", "alpha")])
        if number == 2:
            return httpx.Response(503)
        return _reply(calls=[_call("two", "beta")])

    result = await _exercise(answer, max_iterations=lambda: 2, per_tool_limit=cap)
    # H416: with its two turns used and tools run, the model gets one last request without tools.
    assert [body["model"] for _, body in result.requests] == ["first", "first", "second"] + ([] if cap else ["second"])
    if not cap:
        assert not result.requests[-1][1].get("tools")
    if cap:
        assert result.effects == ["alpha"]
    else:
        assert result.effects == ["alpha", "beta"]
        assert result.reply.startswith("done") and "model turns (2)" in result.reply


@pytest.mark.parametrize("extra", [
    {"content": [{"type": "image_url", "image_url": {"url": "synthetic"}}]},
    {"_provider_replay": "opaque"},
    {"content": "text " * 12000},
], ids=["image", "opaque", "oversize"])
async def test_final_wire_check_refuses_late_nonportable_content(choices, extra):
    choices("second")
    seen = []

    def setup(backend):
        backend.context_window = lambda model: 4096
        send = backend._post_chat

        async def changed(payload):
            if payload["model"] == "second":
                payload["messages"].append({"role": "user", **extra})
            return await send(payload)

        backend._post_chat = changed

    def answer(request, body, number):
        seen.append(body["model"])
        return httpx.Response(503)

    from agents.core.llm.data_handling import DataHandlingRefused

    with pytest.raises(DataHandlingRefused, match="cannot carry"):
        await _exercise(answer, setup_backend=setup)
    assert seen == ["first"]


async def test_cancelled_turn_cannot_execute_late_replacement_tools(choices):
    choices("second")
    waiting, release = asyncio.Event(), asyncio.Event()
    children, effects = [], []

    def setup(backend):
        generate = backend.generate_tool_turn

        async def late(**kwargs):
            turn = await generate(**kwargs)
            if kwargs["model"] == "second":
                child = asyncio.current_task()
                children.append(child)
                waiting.set()
                try:
                    await release.wait()
                except asyncio.CancelledError:
                    child.uncancel()
                    await release.wait()
            return turn

        backend.generate_tool_turn = late

    def answer(request, body, number):
        return httpx.Response(503) if number == 1 else _reply(calls=[_call("late", "alpha")])

    parent = asyncio.create_task(_exercise(answer, setup_backend=setup, after_tool=lambda: effects.append(1)))
    try:
        await asyncio.wait_for(waiting.wait(), 10)
        parent.cancel()
        with pytest.raises(asyncio.CancelledError):
            await parent
    finally:
        release.set()
        parent.cancel()
        outcomes = await asyncio.gather(parent, *children, return_exceptions=True)
    from agents.core.llm.data_handling import DataHandlingRefused

    assert isinstance(outcomes[1], DataHandlingRefused)
    assert not effects
