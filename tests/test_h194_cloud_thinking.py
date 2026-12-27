"""H194: what a cloud model says it thought is a step of the turn too, in its place before the
tool it led to, and never a word of the reply."""
import pytest

from tests.test_h362_stream_tool_turns import (  # noqa: F401
    ANSWER,
    FINAL,
    NARRATION,
    active,
    booted,
    chat,
    claude_frames,
    hub,
    order,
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
