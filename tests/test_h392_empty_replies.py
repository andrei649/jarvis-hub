"""H392: a model that answers with nothing is asked again a bounded number of times, and a reply
that the output limit ended before a visible word says so on every wire.

Every case goes through the real chat routes (or the owner's Telegram turn) of one booted hub:
its router, its adapters, the tool loop, ToolRPC, the data-handling gate and the meter. Only the
provider's end of the connection is a fake.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import pytest

from agents.core.channels.outbound_safety import EMPTY_TURN_REPLY
from agents.core.llm import empty_replies
from agents.core.llm.base import (
    NO_VISIBLE_ANSWER_REPLY,
    OUTPUT_LIMIT_REPLY,
    THINKING_EXHAUSTED_REPLY,
)
from agents.core.llm.empty_replies import NUDGE
from agents.core.llm.turn_retry import TurnRetryState
from tests.test_h362_stream_tool_turns import WIRES
from tests.test_h374_provider_chain import (  # noqa: F401 - the booted hub and its providers
    CLAUDE,
    GEMINI,
    booted,
    claude_reply,
    claude_row,
    gemini_call,
    gemini_reply,
    gemini_row,
    hub,
    local_call,
    local_reply,
    local_row,
    order,
)
from tests.test_xai_responses import completed

SECRET = "PRIVATE-THOUGHT"
LOCAL_WIRES = ("lm-studio", "ollama")
CLOUD_WIRES = tuple(WIRES)
CHAT_WIRES = ("openrouter", "deepinfra")
USAGE = {"input_tokens": 11, "input_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 0}, "output_tokens": 64}


# ── one reply in every dialect ───────────────────────────────────────────────

def frames(*rows, done=False):
    text = "".join(f"data: {json.dumps(row)}\n\n" for row in rows) + ("data: [DONE]\n\n" if done else "")
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=text)


def reply(name, *, words="", cut=False, thought=True, stream=False, path="", out=64):
    """What the server of *name* sends for *words*, its output limit reached (*cut*) or not."""
    if name in ("anthropic", "anthropic-compatible"):
        stop = "max_tokens" if cut else "end_turn"
        blocks = ([{"type": "thinking", "thinking": SECRET, "signature": "signed"}] if thought else []) + (
            [{"type": "text", "text": words}] if words else [])
        if not stream:
            return httpx.Response(200, json={"content": blocks, "stop_reason": stop,
                                             "usage": {"input_tokens": 11, "output_tokens": out}})
        rows = [{"type": "message_start", "message": {"usage": {"input_tokens": 11, "output_tokens": 1}}}]
        for at, block in enumerate(blocks):
            rows += [{"type": "content_block_start", "index": at, "content_block": block | (
                         {"text": ""} if "text" in block else {"thinking": ""})},
                     {"type": "content_block_delta", "index": at, "delta": (
                         {"type": "text_delta", "text": words} if "text" in block else
                         {"type": "thinking_delta", "thinking": SECRET})},
                     {"type": "content_block_stop", "index": at}]
        return frames(*rows, {"type": "message_delta", "delta": {"stop_reason": stop}, "usage": {"output_tokens": out}},
                      {"type": "message_stop"})
    if name == "gemini":
        parts = ([{"text": SECRET, "thought": True}] if thought else []) + ([{"text": words}] if words else [])
        body = {"candidates": [{"content": {"role": "model", "parts": parts},
                                "finishReason": "MAX_TOKENS" if cut else "STOP"}],
                "usageMetadata": {"promptTokenCount": 11, "candidatesTokenCount": 0, "thoughtsTokenCount": out,
                                  "totalTokenCount": 11 + out}}
        return frames(body) if stream else httpx.Response(200, json=body)
    if name in ("openai-responses", "xai", "router"):
        output = [{"type": "reasoning", "id": "r1", "status": "completed", "summary": [],
                   "encrypted_content": "sealed"}] if thought and name != "openai-responses" else []
        if words:
            output.append({"type": "message", "id": "m1", "status": "completed" if not cut else "incomplete",
                           "role": "assistant", "content": [{"type": "output_text", "text": words}]})
        body = {"status": "incomplete" if cut else "completed", "output": output, "usage": {**USAGE, "output_tokens": out}}
        if cut:
            body["incomplete_details"] = {"reason": "max_output_tokens"}
        if not stream:
            return httpx.Response(200, json=body)
        said = [{"type": "response.output_text.delta", "delta": words}] if words else []
        return frames(*said, {"type": f"response.{body['status']}", "response": body})
    if name == "ollama":
        reason = "length" if cut else "stop"
        thinking = {"thinking": SECRET} if thought else {}
        body = {"done": True, "done_reason": reason, "prompt_eval_count": 11, "eval_count": out}
        if path.endswith("/api/chat"):
            return httpx.Response(200, json={**body, "message": {"role": "assistant", "content": words, **thinking}})
        return httpx.Response(200, text=json.dumps({**body, "response": words, **thinking}) + "\n")
    finish, hidden = "length" if cut else "stop", {"reasoning_content": SECRET, "reasoning": SECRET} if thought else {}
    usage = {"prompt_tokens": 11, "completion_tokens": out, "total_tokens": 11 + out}
    if stream:
        return frames({"choices": [{"index": 0, "delta": {"content": words, **hidden}, "finish_reason": finish}]},
                      {"choices": [], "usage": usage}, done=True)
    return httpx.Response(200, json={"usage": usage, "choices": [
        {"message": {"role": "assistant", "content": words, **hidden}, "finish_reason": finish}]})


@pytest.fixture
async def rig(hub):  # noqa: F811
    """``rig.on(wire, *steps)``: that server answers the hub, one step per request and the last one
    from then on. ``rig.agent`` is an agent whose turns go to it."""
    router = hub.orch.llm_router
    built, steps = [], []
    order()

    def answer(name, body, path):
        if name in built_names:
            hub.sent.append(SimpleNamespace(provider=name, model=body.get("model"), body=body))
        step = steps.pop(0) if len(steps) > 1 else steps[0]
        stream = body.get("stream") is True or ":stream" in path
        return step if isinstance(step, httpx.Response) else reply(name, **{"stream": stream, "path": path, **step})

    built_names = set()

    def on(name, *plan):
        steps[:] = plan
        hub.sent.clear()
        hub.agent = "ultron" if name in LOCAL_WIRES else "steve"
        router._claude_available = name == "anthropic"
        router._compatible_backend = None
        make = WIRES[name][0] if name in WIRES else None
        if name in LOCAL_WIRES:
            backend = router._ollama_backend if name == "ollama" else hub.clients[2]
            router._backend, router._backend_name = backend, name
        if make is not None:
            built_names.add(name)
            backend, model = make(httpx.MockTransport(
                lambda request: answer(name, json.loads(request.content), request.url.path)))
            built.append(backend)
            backend.supports_tools = hub.clients[0].supports_tools
            router._compatible_backend, router._compatible_provider_id = backend, name
            router._compatible_model = model
        else:
            path = "/api/chat" if hub.clients[0].supports_tools else "/api/generate"
            hub.answers[name] = lambda sent: answer(name, {**sent.body, "stream": sent.stream}, path)

    hub.on = on
    yield hub
    for backend in built:
        await backend.aclose()


def asked(rig):
    """The requests for an answer that were sent (Ollama is also asked what its model can do)."""
    return [row for row in rig.sent if {"prompt", "messages", "contents", "input"} & set(row.body)]


def nudges(rig):
    """Whether each request for an answer carried the nudge."""
    return [json.dumps(NUDGE)[1:-1] in json.dumps(row.body) for row in asked(rig)]


# ── the output limit, on every wire ──────────────────────────────────────────

@pytest.mark.parametrize("tools", [False, True], ids=["text", "tools"])
@pytest.mark.parametrize("wire", [*LOCAL_WIRES, *CLOUD_WIRES])
async def test_every_wire_names_a_budget_spent_on_thinking_and_the_request_is_sent_once(rig, wire, tools):
    if tools:
        rig.tools([])
    rig.on(wire, {"cut": True})
    if wire == "openai-responses":        # its models do not reason; the limit is all there is to tell
        rig.on(wire, {"cut": True, "thought": False})
    for path in ("/chat", "/chat/stream"):
        rig.sent.clear()
        got = await rig.ask(agent=rig.agent, path=path)
        assert got["said"] == THINKING_EXHAUSTED_REPLY, (wire, path)
        assert SECRET not in json.dumps(got)
        assert [row.provider for row in asked(rig)] == [wire], "the same request would end the same way"
        assert got["outcome"]["completion"]["kind"] == "failed"
        assert "thinking_exhausted" in got["runtime_stops"]


async def test_words_the_output_limit_cut_are_kept_on_the_responses_wire(rig):
    """They were paid for; the wire used to throw them away and report a failed call."""
    rig.on("openai-responses", {"cut": True, "words": "Two plus two is", "thought": False})
    for path in ("/chat", "/chat/stream"):
        assert (await rig.ask(path=path))["said"] == "Two plus two is"
    assert len(rig.sent) == 2


@pytest.mark.parametrize("tools", [False, True], ids=["text", "tools"])
async def test_an_answer_that_the_limit_cut_says_that_it_may_stop_early(rig, tools):
    if tools:
        rig.tools([])
    for cut in (True, False):
        rig.on("anthropic", {"cut": cut, "words": "Two plus two is"})
        got = await rig.ask(path="/chat/stream")
        assert got["said"] == "Two plus two is"
        assert ("reply_cut_off" in [row["code"] for row in got["notices"]]) is cut


async def test_a_response_cut_inside_a_tool_call_is_refused_and_runs_nothing(rig):
    effect = []
    rig.tools(effect)
    call = {"type": "function_call", "id": "i", "status": "incomplete", "call_id": "c", "name": "stamp", "arguments": "{}"}
    body = {"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}, "output": [call], "usage": USAGE}
    rig.on("openai-responses", httpx.Response(200, json=body))
    got = await rig.ask()
    assert effect == [] and len(rig.sent) == 1 and got["outcome"]["completion"]["kind"] == "failed"


@pytest.mark.parametrize(("tools", "words"), [
    (False, ""), (True, ""), (False, "Say it again and again, the same sixty characters of nothing new. " * 40),
], ids=["text", "tools", "loop"])
async def test_a_limit_reached_without_a_sign_of_thinking_is_named_too(rig, tools, words):
    if tools:
        rig.tools([])
    rig.on("lm-studio", {"cut": True, "thought": False, "words": words})
    for path in ("/chat", "/chat/stream") if tools else ("/chat/stream",):
        rig.sent.clear()
        got = await rig.ask(agent=rig.agent, path=path)
        assert got["said"] == OUTPUT_LIMIT_REPLY and len(rig.sent) == 1
        assert got["outcome"]["completion"]["kind"] == "failed"


async def test_a_streaming_reader_is_shown_the_named_reply_once(rig):
    rig.on("anthropic", {"cut": True})
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=rig.web.app), base_url="http://testserver") as http:
        got = await http.post("/chat/stream", headers={"X-Admin-Token": "owner-value"},
                              json={"message": "Count.", "session_id": rig.sid, "agent": "steve"})
    events = [json.loads(line[6:]) for line in got.text.splitlines() if line.startswith("data: ")]
    assert "".join(event["text"] for event in events if event["type"] == "token") == THINKING_EXHAUSTED_REPLY


# ── a model that says nothing ────────────────────────────────────────────────

NOTHING = {"thought": False}


def tool_call(wire):
    if wire == "anthropic":
        return claude_reply(call=("call-1", "stamp"))
    if wire == "gemini":
        return gemini_call()
    if wire == "xai":
        return httpx.Response(200, json=completed("", reasoning=True, calls=[{
            "type": "function_call", "id": "item-1", "status": "completed", "call_id": "call-1",
            "name": "stamp", "arguments": "{}"}]))
    return local_call()


@pytest.mark.parametrize("wire", ["anthropic", "gemini", "xai", "openrouter", "lm-studio"])
async def test_after_a_tool_a_silent_model_gets_one_nudge_and_the_tool_is_not_run_again(rig, wire):
    effect = []
    rig.tools(effect)
    rig.on(wire, tool_call(wire), NOTHING)
    got = await rig.ask(agent=rig.agent)
    assert got["said"] == EMPTY_TURN_REPLY and got["outcome"]["completion"]["kind"] == "failed"
    assert effect == ["stamp"]
    assert nudges(rig) == [False, False, True], "asked, silent, nudged; the same nothing twice ends it"
    assert "one-stamp" in json.dumps(rig.sent[-1].body), "the nudged request has the tool's result"
    assert got["usage"]["api_calls"] == 3, "every call is counted"


@pytest.mark.parametrize(("tools", "path"), [(False, "/chat/stream"), (True, "/chat")], ids=["text", "tools"])
@pytest.mark.parametrize("wire", ["anthropic", "gemini", "openrouter", "xai", "lm-studio", "ollama"])
async def test_the_nudge_gets_the_answer(rig, wire, tools, path):
    if tools:
        rig.tools([])
    # LM Studio's models put a whole answer in the reasoning field, so that one says nothing at all.
    silent = NOTHING if wire == "lm-studio" else {}
    rig.on(wire, silent, {"words": "Four."})
    got = await rig.ask(agent=rig.agent, path=path)
    assert got["said"] == "Four." and SECRET not in json.dumps(got)
    assert nudges(rig) == [False, True]
    assert got["outcome"]["completion"]["kind"] == "answered" and got["usage"]["api_calls"] == 2


@pytest.mark.parametrize(("tools", "counts", "calls"), [
    (False, [1, 2, 3, 4, 5], 3),               # never the same nothing: two more calls, then the end
    (True, [1, 2, 3, 4, 5], 3),
    (False, [1, 1, 3, 4, 5], 2),               # the same nothing twice: it is deterministic
    (False, [60_000, 2, 3, 4, 5], 2),          # one expensive call halves the retries
    (True, [60_000, 2, 3, 4, 5], 2),
], ids=["text", "tools", "deterministic", "expensive-text", "expensive-tools"])
async def test_repeated_empty_calls_are_bounded(rig, tools, counts, calls):
    if tools:
        rig.tools([])
    rig.on("anthropic", *({**NOTHING, "out": count} for count in counts))
    got = await rig.ask()
    assert got["said"] == EMPTY_TURN_REPLY and len(rig.sent) == calls
    assert got["usage"]["api_calls"] == calls


@pytest.mark.parametrize("why", ["committee", "no time left"])
async def test_a_silent_model_is_not_asked_again_when(rig, monkeypatch, why):
    if why == "committee":
        monkeypatch.setattr(rig.clients[0], "asks_many", True, raising=False)
    else:
        monkeypatch.setattr(TurnRetryState, "remaining", lambda _state: 0.0)
    rig.on("anthropic", NOTHING)
    assert (await rig.ask())["said"] == EMPTY_TURN_REPLY and len(rig.sent) == 1


async def test_a_caller_that_keeps_asking_pays_one_call_each_time_until_the_model_answers(rig):
    """A goal, a loop or a job sends turn after turn; Telegram stands for the ones without a page."""
    rig.on("anthropic", NOTHING)
    sent = []
    for turn in (rig.ask, rig.telegram, rig.telegram, rig.ask):
        rig.sent.clear()
        assert (await turn())["said"] == EMPTY_TURN_REPLY
        sent.append(len(rig.sent))
    assert sent == [2, 1, 1, 1]
    rig.on("anthropic", {"words": "Four."})
    assert (await rig.ask())["said"] == "Four."
    rig.on("anthropic", NOTHING, {"words": "Five."})
    assert (await rig.ask())["said"] == "Five.", "it answered since, so silence is worth a nudge again"


async def test_a_model_is_asked_once_more_when_its_silence_was_a_while_ago(rig, monkeypatch):
    rig.on("anthropic", NOTHING)
    await rig.ask()
    monkeypatch.setattr(empty_replies, "REMEMBER_SECONDS", 0.0)
    rig.on("anthropic", NOTHING, {"words": "Four."})
    assert (await rig.ask())["said"] == "Four."


@pytest.mark.parametrize(("tools", "path"), [(False, "/chat/stream"), (True, "/chat")], ids=["text", "tools"])
async def test_the_owners_list_is_tried_before_the_same_model_is_asked_again(rig, tools, path):
    effect = []
    if tools:
        rig.tools(effect)
    rig.on("anthropic", *([tool_call("anthropic")] if tools else []), NOTHING)
    order(claude_row(), gemini_row())
    rig.answers["gemini"] = lambda row: gemini_reply("Four.", stream=row.stream)
    got = await rig.ask(path=path)
    assert got["said"] == "Four." and not any(nudges(rig))
    models = [row.model for row in rig.sent]
    assert models[-3:] == [CLAUDE, claude_row()["model"], GEMINI] and effect == ["stamp"] * (len(models) - 3)
    assert "empty reply" in json.dumps(got["notices"])
    # Neither model failed, so neither rests: the next message starts at the chosen one.
    rig.on("anthropic", {"words": "Five."})
    assert (await rig.ask(path=path))["said"] == "Five." and [row.model for row in rig.sent] == [CLAUDE]


@pytest.mark.parametrize("tools", [False, True], ids=["text", "tools"])
async def test_when_the_whole_list_is_silent_the_calls_are_still_bounded(rig, tools):
    if tools:
        rig.tools([])
    rig.on("anthropic", NOTHING)
    order(claude_row(), gemini_row())
    rig.answers["gemini"] = lambda row: gemini_reply("", stream=row.stream)
    got = await rig.ask()
    assert got["said"] == EMPTY_TURN_REPLY
    assert [row.model for row in rig.sent] == [CLAUDE, claude_row()["model"], GEMINI, GEMINI]
    assert nudges(rig) == [False, False, False, True]


@pytest.mark.parametrize("tools", [False, True], ids=["text", "tools"])
async def test_a_silent_local_only_agent_never_reaches_the_clouds_of_the_list(rig, tools):
    if tools:
        rig.tools([])
    rig.on("lm-studio", NOTHING)
    order(claude_row(), gemini_row(), local_row())
    got = await rig.ask(agent="ultron")
    assert got["said"] == EMPTY_TURN_REPLY
    assert [(row.provider, row.model) for row in rig.sent] == [("lm-studio", name) for name in ("first", "backup", "backup")]


@pytest.mark.parametrize("tools", [False, True], ids=["text", "tools"])
async def test_ollamas_own_words_for_a_silent_model_are_kept_when_the_nudge_does_not_help(rig, tools):
    if tools:
        rig.tools([])
    rig.on("ollama", {})
    got = await rig.ask(agent="ultron")
    assert got["said"] == NO_VISIBLE_ANSWER_REPLY and nudges(rig) == [False, True]


@pytest.mark.parametrize("after", [NOTHING, {"cut": True}], ids=["silent", "exhausted"])
async def test_a_finished_answer_is_not_lost_when_the_check_after_it_says_nothing(rig, monkeypatch, after):
    from agents.core import agent_runtime

    async def nudge(_turn_end, _offered):
        return "Check what you changed."

    monkeypatch.setattr(agent_runtime, "_verify_on_stop_nudge", nudge)
    rig.tools([])
    rig.on("anthropic", {"words": "The change is made."}, after)
    got = await rig.ask()
    assert got["said"] == "The change is made." and len(rig.sent) == 2
    assert got["outcome"]["completion"]["kind"] == "answered"


async def test_a_message_sent_into_the_turn_is_read_once_across_the_nudge(rig, monkeypatch):
    """It stays in the inbox until the model says something, and is not put in twice."""
    from agents.core import steering

    read = []
    batch = SimpleNamespace(rows=[{"role": "user", "content": "STEER-ONCE", "display_kind": "steer"}],
                            acknowledge=lambda: read.append("read"))
    empty = SimpleNamespace(rows=[], acknowledge=lambda: None)
    monkeypatch.setattr(steering, "prepare_steering_rows", lambda _agent: empty if read else batch)
    rig.tools([])
    rig.on("openrouter", NOTHING, {"words": "Four."})
    assert (await rig.ask())["said"] == "Four." and read == ["read"]
    assert [json.dumps(row.body).count("STEER-ONCE") for row in rig.sent] == [1, 1]


def test_a_script_does_not_take_a_reply_without_an_answer_for_one():
    from agents.cli.nerva import _not_an_answer

    for text in (EMPTY_TURN_REPLY, NO_VISIBLE_ANSWER_REPLY, OUTPUT_LIMIT_REPLY, THINKING_EXHAUSTED_REPLY):
        assert _not_an_answer(text)
