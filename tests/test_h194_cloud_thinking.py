"""H194: what a cloud model says it thought is a step of the turn too, in its place before the
tool it led to, and never a word of the reply."""
import json

import httpx
import pytest

from agents.core import turn_events
from agents.core.session_runtime import answering
from tests.test_h361_admitted_native_bridge import CASES, setup_backend
from tests.test_h362_stream_tool_turns import (  # noqa: F401
    ANSWER,
    FINAL,
    NARRATION,
    active,
    booted,
    chat,
    chat_frames,
    claude_frames,
    hub,
    order,
    own_server,
    service_fixture,
    sse,
)


@pytest.mark.parametrize("wire", ["anthropic", "openrouter"])
async def test_a_cloud_models_thinking_comes_before_the_tool_it_led_to(chat, wire):  # noqa: F811
    call = [("call-1", "stamp", '{"note": "x"}')]
    first = ((lambda _request: sse(claude_frames(NARRATION, call, thinking="private plan"))) if wire == "anthropic"
             else (NARRATION, call))
    chat.on(wire, first, (ANSWER,), waits=False)
    end = await chat.ask(turn_events=True)
    assert end["text"] == FINAL and "private plan" not in chat.text()
    rows = [event["event"] for event in chat.events if event["type"] == "turn_event"]
    assert [(row["seq"], row["kind"]) for row in rows][:2] == [(1, "thought"), (2, "tool")]
    assert rows[0]["text"] == "private plan" and rows[-1]["kind"] == ("tool" if wire == "anthropic" else "thought")


def whole(message):
    return httpx.Response(200, json={"choices": [{"message": message, "finish_reason": "stop"}],
                                     "usage": {"prompt_tokens": 11, "completion_tokens": 7}})


def thoughts(chat):  # noqa: F811
    return [event["event"].get("text") for event in chat.events if event["type"] == "turn_event"]


@pytest.mark.parametrize("wire", ["anthropic", "openrouter", "deepinfra"])
async def test_a_reply_written_without_tools_says_what_the_model_thought(chat, wire):  # noqa: F811
    """The tool loop is off until the owner turns it on, so this is the way most replies go."""
    answer = {"anthropic": lambda _request: sse(claude_frames(ANSWER, thinking="private plan")),
              "openrouter": lambda _request: whole({"content": FINAL, "reasoning": "private plan"}),
              "deepinfra": lambda _request: sse(chat_frames(ANSWER))}[wire]
    chat.on(wire, answer, waits=False)
    end = await chat.ask(turn_events=True, tools=False)
    assert end["text"] == FINAL and "private plan" not in chat.text()
    assert thoughts(chat) == ["private plan"]


async def test_deepinfra_says_what_it_thought_before_a_tool(chat):  # noqa: F811
    chat.on("deepinfra", (NARRATION, [("call-1", "stamp", '{"note": "x"}')]), (ANSWER,), waits=False)
    assert (await chat.ask(turn_events=True))["text"] == FINAL
    assert [text for text in thoughts(chat) if text] == ["private plan", "private plan"]


async def test_the_owners_own_server_says_what_it_thought(active):  # noqa: F811
    router = await own_server(active, lambda _request: whole({"content": FINAL, "reasoning_content": "private plan"}))
    try:
        with turn_events.listening(None), answering():
            assert await router._compatible_backend.generate_stream("m", "synthetic prompt", on_token=lambda _t: None) == FINAL
            assert [row["text"] for row in turn_events._log.get().rows] == ["private plan"]
    finally:
        await router.aclose()


async def test_an_approved_provider_that_streams_says_what_it_thought(tmp_path, monkeypatch):
    backend, model, *_ = setup_backend(tmp_path, monkeypatch, CASES[-1], "stream")
    backend.client._transport.inner = httpx.MockTransport(lambda _request: sse(chat_frames(ANSWER)))
    try:
        with turn_events.listening(None), answering():
            assert await backend.generate_stream(model, "synthetic prompt") == FINAL
            assert [row["text"] for row in turn_events._log.get().rows] == ["private plan"]
    finally:
        await backend.aclose()


async def test_thinking_in_a_shape_nobody_knows_does_not_cost_the_reply(chat):  # noqa: F811
    odd = [json.loads(json.dumps(frame).replace('"private plan"', '{"steps": 3}')) for frame in chat_frames(ANSWER)]
    chat.on("openrouter", lambda _request: sse(odd), waits=False)
    assert (await chat.ask(turn_events=True))["text"] == FINAL and thoughts(chat) == []
