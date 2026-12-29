"""H362: a governed tool turn is streamed through every cloud wire Nerva speaks.

The turns go through ``POST /chat/stream`` over the real app, orchestrator, tool loop and
ToolRPC. Only the provider's end of the connection is a fake, and it sends one frame at a
time: it waits in the middle of its answer until the browser's end has shown the words
sent so far, so a turn that is kept whole until it is complete never gets past the first one.
"""
import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from agents.core.agent_runtime import AgentToolRuntime
from agents.core.llm.anthropic import ClaudeBackend
from agents.core.llm.egress import llm_async_client
from agents.core.tool_rpc import ToolRPCServer
from tests.test_h367_custom_endpoint_runtime import active, service_fixture  # noqa: F401
from tests.test_h374_provider_chain import booted, hub, order  # noqa: F401

WAIT = 5.0
NOTE = 'pay "Ana" 3 \u2028 lei'
NARRATION = ("I will look at the ledger ", "before I answer you.")
ANSWER = ("The ledger holds one ", "stamp, and it is yours.")
SAID, FINAL = "".join(NARRATION), "".join(ANSWER)


# ── the providers' frames ────────────────────────────────────────────────────

def claude_frames(words, calls=(), thinking=""):
    yield {"type": "message_start", "message": {"usage": {
        "input_tokens": 11, "output_tokens": 1, "cache_read_input_tokens": 5, "cache_creation_input_tokens": 0}}}
    at = 0
    if thinking:
        yield {"type": "content_block_start", "index": at,
               "content_block": {"type": "thinking", "thinking": "", "signature": ""}}
        yield {"type": "content_block_delta", "index": at, "delta": {"type": "thinking_delta", "thinking": thinking}}
        yield {"type": "content_block_delta", "index": at,
               "delta": {"type": "signature_delta", "signature": "signed-" + thinking}}
        yield {"type": "content_block_stop", "index": at}
        at += 1
    if words:
        yield {"type": "content_block_start", "index": at, "content_block": {"type": "text", "text": ""}}
        for word in words:
            yield {"type": "content_block_delta", "index": at, "delta": {"type": "text_delta", "text": word}}
        yield {"type": "content_block_stop", "index": at}
        at += 1
    for call_id, name, arguments in calls:
        yield {"type": "content_block_start", "index": at,
               "content_block": {"type": "tool_use", "id": call_id, "name": name, "input": {}}}
        for part in halves(arguments):
            yield {"type": "content_block_delta", "index": at,
                   "delta": {"type": "input_json_delta", "partial_json": part}}
        yield {"type": "content_block_stop", "index": at}
        at += 1
    yield {"type": "message_delta", "delta": {"stop_reason": "tool_use" if calls else "end_turn"},
           "usage": {"output_tokens": 7}}
    yield {"type": "message_stop"}


def gemini_frames(words, calls=()):
    def frame(part, **extra):
        return {"candidates": [{"content": {"role": "model", "parts": [part]}, **extra}]}
    yield frame({"text": "private plan", "thought": True})
    for word in words:
        yield frame({"text": word})
    for _call_id, name, arguments in calls:
        yield frame({"functionCall": {"name": name, "args": json.loads(arguments)}, "thoughtSignature": "gemini-signed"})
    yield {**frame({"text": ""}, finishReason="STOP"),
           "usageMetadata": {"promptTokenCount": 11, "candidatesTokenCount": 7, "thoughtsTokenCount": 0,
                             "toolUsePromptTokenCount": 0, "totalTokenCount": 18}}


def chat_frames(words, calls=()):
    def frame(delta, finish=None):
        return {"choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
    yield frame({"role": "assistant", "content": "", "reasoning": "private plan"})
    for word in words:
        yield frame({"content": word})
    for at, (call_id, name, arguments) in enumerate(calls):
        first, second = halves(arguments)
        yield frame({"tool_calls": [{"index": at, "id": call_id, "type": "function",
                                     "function": {"name": name, "arguments": first}}]})
        yield frame({"tool_calls": [{"index": at, "function": {"arguments": second}}]})
    yield frame({}, "tool_calls" if calls else "stop")
    yield {"choices": [], "usage": {"prompt_tokens": 11, "completion_tokens": 7}}
    yield "[DONE]"


def responses_frames(words, calls=(), reasoning=False):
    for word in words:
        yield {"type": "response.output_text.delta", "delta": word}
    output = [{"type": "reasoning", "id": "reason-1", "status": "completed", "summary": [],
               "encrypted_content": "sealed-plan"}] if reasoning else []
    if words:
        output.append({"type": "message", "id": "message-1", "status": "completed", "role": "assistant",
                       "content": [{"type": "output_text", "text": "".join(words)}]})
    for call_id, name, arguments in calls:
        for part in halves(arguments):
            yield {"type": "response.function_call_arguments.delta", "delta": part}
        output.append({"type": "function_call", "id": "item-" + call_id, "status": "completed", "call_id": call_id,
                       "name": name, "arguments": arguments})
    yield {"type": "response.completed", "response": {
        "status": "completed", "output": output,
        "usage": {"input_tokens": 11, "input_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 0},
                  "output_tokens": 7}}}


def grok_frames(words, calls=()):
    return responses_frames(words, calls, reasoning=True)


def halves(text):
    return text[:len(text) // 2], text[len(text) // 2:]


def wire(frame):
    body = frame if isinstance(frame, str) else json.dumps(frame, ensure_ascii=False)
    return f"data: {body}\n\n".encode()


def sse(frames, *, after=None, wait=None):
    """The frames as one streamed answer; after each word it *wait*s for the browser."""
    async def body():
        for frame in frames:
            yield wire(frame)
            if wait is not None:
                await wait(frame)
        if after is not None:
            raise after
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body())


# ── the hub, with one provider behind it ─────────────────────────────────────

def _openrouter(transport):
    from agents.core.llm.openrouter import OpenRouterBackend
    return OpenRouterBackend("synthetic", client=llm_async_client(
        "openrouter", base_url="https://openrouter.ai/api/v1", transport=transport)), "synthetic/model"


def _deepinfra(transport):
    from agents.core.llm.deepinfra import DeepInfraBackend
    from agents.core.llm.vision_deepinfra import DEEPINFRA_VISION_BASE
    backend = DeepInfraBackend("synthetic", client=llm_async_client(
        "deepinfra", base_url=DEEPINFRA_VISION_BASE, transport=transport, trust_env=False))
    return backend, "synthetic/model"


def _responses(transport):
    from agents.core.llm.responses import ResponsesBackend
    return ResponsesBackend("synthetic", transport=transport), "gpt-4.1"


def _grok(transport):
    from agents.core.llm.xai import XAIBackend
    return XAIBackend("synthetic", transport=transport), "grok-4.6"


def _ramp(transport):
    from agents.core.llm.ramp_router import RampRouterBackend
    return RampRouterBackend("synthetic", transport=transport), "synthetic-model"


def _other_messages(transport):
    from agents.core.llm.anthropic_compatible import AnthropicCompatibleBackend
    from agents.core.llm.providers import DEFAULT_REGISTRY
    profile = next(row for row in DEFAULT_REGISTRY.list() if row.backend_kind == "anthropic-compatible")
    return AnthropicCompatibleBackend("synthetic", profile=profile, model="synthetic", transport=transport), "synthetic"


#: Every cloud wire Nerva speaks with tools: (the adapter, or None when the hub has it; its frames).
WIRES = {
    "anthropic": (None, claude_frames),
    "gemini": (None, gemini_frames),
    "openrouter": (_openrouter, chat_frames),
    "deepinfra": (_deepinfra, chat_frames),
    "openai-responses": (_responses, responses_frames),
    "xai": (_grok, grok_frames),
    "router": (_ramp, grok_frames),
    "anthropic-compatible": (_other_messages, claude_frames),
}


@pytest.fixture
async def chat(hub, monkeypatch):  # noqa: F811
    """``chat.on(wire, *rounds)`` puts one provider behind the hub; ``chat.ask()`` is one streamed turn."""
    router, seen = hub.orch.llm_router, asyncio.Condition()
    rig = SimpleNamespace(hub=hub, events=[], stamped=[], queued=[], sent=[], waited=[], built=[])
    rig.text = lambda: "".join(event["text"] for event in rig.events if event["type"] == "token")

    async def shown(frame):
        """Wait until the browser has what the provider has said so far (its last word may be held)."""
        part = _word(frame)
        if not part:
            return
        rig.waited.append(part)
        words = part.split()[:2]
        async with asyncio.timeout(WAIT), seen:
            await seen.wait_for(lambda: " ".join(words) in rig.text())

    def on(name, *rounds, waits=True):
        make, frames = WIRES[name]
        plan = iter(rounds)

        def answer(request):
            rig.sent.append(json.loads(request.content))
            step = next(plan)
            if callable(step):
                return step(request)
            return sse(frames(*step), wait=shown if waits else None)

        if make is not None:
            backend, model = make(httpx.MockTransport(answer))
            rig.built.append(backend)
            monkeypatch.setattr(router, "_compatible_backend", backend)
            monkeypatch.setattr(router, "_compatible_provider_id", name, raising=False)
            monkeypatch.setattr(router, "_compatible_model", model, raising=False)
            monkeypatch.setattr(router, "_claude_available", False)
        elif name == "gemini":
            monkeypatch.setattr(router, "_claude_available", False)
        row = SimpleNamespace(content=b"{}")
        hub.answers = dict.fromkeys(("anthropic", "gemini"), lambda got: answer(
            SimpleNamespace(content=json.dumps(got.body).encode(), stream=got.stream)))
        return row

    async def ask(message="How many stamps are there?", gated=False, path="/chat/stream", required=("note",), tools=True, **more):
        async def stamp(args):
            rig.stamped.append(args)
            return {"receipt": "one-stamp"}

        def enqueue(*task, **details):
            rig.queued.append((task, details))
            return len(rig.queued)

        rpc = ToolRPCServer(enqueue=enqueue)
        rpc.register_tool("stamp", stamp, description="Make one stamp.", gated=gated, input_schema={
            "type": "object", "properties": {"note": {"type": "string"}}, "required": list(required),
            "additionalProperties": False})
        for agent in hub.orch.agents.values():
            agent.tool_runtime = AgentToolRuntime(rpc, enabled=lambda: tools)
        for backend in hub.clients:
            backend.supports_tools = True
        body = json.dumps({"message": message, "session_id": hub.sid, "agent": "steve", "tool_events": True, **more}).encode()
        scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
                 "scheme": "http", "path": path, "raw_path": path.encode(), "query_string": b"", "root_path": "",
                 "headers": [(b"host", b"testserver"), (b"content-type", b"application/json"),
                             (b"content-length", str(len(body)).encode()), (b"x-admin-token", b"owner-value")],
                 "client": ("testclient", 50000), "server": ("testserver", 80)}
        asked, gone, pending = [{"type": "http.request", "body": body, "more_body": False}], asyncio.Event(), b""

        async def receive():
            if asked:
                return asked.pop()
            await gone.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            nonlocal pending
            if message["type"] == "http.response.start":
                assert message["status"] == 200
                return
            pending += message.get("body", b"")
            async with seen:
                while b"\n\n" in pending:
                    block, pending = pending.split(b"\n\n", 1)
                    for line in block.splitlines():
                        if line.startswith(b"data: "):
                            rig.events.append(json.loads(line[6:]))
                seen.notify_all()

        try:
            await hub.web.app(scope, receive, send)
        finally:
            gone.set()
        return next(event for event in reversed(rig.events) if event["type"] == "end")

    rig.on, rig.ask = on, ask
    yield rig
    for backend in rig.built:
        await backend.aclose()


def _word(frame):
    if isinstance(frame, str):
        return ""
    if frame.get("type") == "response.output_text.delta":
        return frame["delta"]
    if frame.get("type") == "content_block_delta":
        return frame["delta"].get("text", "")
    if frame.get("candidates"):
        part = frame["candidates"][0]["content"]["parts"][0]
        return "" if part.get("thought") else part.get("text", "")
    if frame.get("choices"):
        return frame["choices"][0]["delta"].get("content") or ""
    return ""


STAMP = ("call-1", "stamp", json.dumps({"note": NOTE}, ensure_ascii=False))


@pytest.mark.parametrize("name", WIRES)
async def test_the_words_of_a_tool_turn_appear_while_the_model_writes_them(chat, name):
    chat.on(name, (NARRATION, [STAMP]), (ANSWER,))
    end = await chat.ask()

    # The provider got past every word only because the browser already had the ones before.
    assert chat.waited == [*NARRATION, *ANSWER], end
    assert end["text"] == FINAL
    assert chat.text() == f"{SAID}\n\n{FINAL}"      # each word once, the rounds apart
    # The call is whole although its arguments came in pieces, and it ran once through ToolRPC.
    assert chat.stamped == [{"note": NOTE}]
    kinds = [event["type"] for event in chat.events]
    first_tool, last_word = kinds.index("tool"), len(kinds) - 1 - kinds[::-1].index("token")
    assert kinds.index("token") < first_tool < last_word
    # The second request carries the result of the first one's tool.
    assert len(chat.sent) == 2 and "one-stamp" in json.dumps(chat.sent[1])
    assert "private plan" not in chat.text() and "sealed-plan" not in chat.text()
    # Both requests are counted, with the provider's own numbers.
    assert end["usage"]["api_calls"] == 2, end["usage"]
    if name != "openrouter":      # its tool turns are estimated, streamed or not
        assert end["usage"]["output_tokens"] == 14, end["usage"]


@pytest.mark.parametrize("name", WIRES)
async def test_a_streamed_call_still_waits_for_the_owner(chat, name):
    chat.on(name, (NARRATION, [STAMP]))
    end = await chat.ask(gated=True)
    assert chat.stamped == [] and len(chat.queued) == 1      # asked for, not done
    assert "approval" in end["text"].lower() and "approval" in chat.text().lower()
    assert len(chat.sent) == 1


# ── answers that break off ───────────────────────────────────────────────────

CUT = {
    # Everything up to the middle of the call's arguments, and then the connection just ends.
    "anthropic": lambda: list(claude_frames(NARRATION, [STAMP]))[:-4],
    "gemini": lambda: list(gemini_frames(NARRATION, [STAMP]))[:-1],
    "openrouter": lambda: list(chat_frames(NARRATION, [STAMP]))[:-4],
    "deepinfra": lambda: list(chat_frames(NARRATION, [STAMP]))[:-4],
    "openai-responses": lambda: list(responses_frames(NARRATION, [STAMP]))[:-1],
    "xai": lambda: list(grok_frames(NARRATION, [STAMP]))[:-1],
    "router": lambda: list(grok_frames(NARRATION, [STAMP]))[:-1],
    "anthropic-compatible": lambda: list(claude_frames(NARRATION, [STAMP]))[:-4],
}


@pytest.mark.parametrize("name", WIRES)
async def test_a_call_that_broke_off_is_never_run(chat, name):
    chat.on(name, lambda request: sse(CUT[name]()))
    end = await chat.ask()
    assert chat.stamped == [] and len(chat.sent) == 1
    # The person is told, on the screen and in the reply, and no half answer passes for one.
    assert end["text"] and end["text"] != SAID and chat.text().startswith("I will look at the ledger before I")
    assert chat.text().rstrip().endswith(end["text"].strip())


def bare_call(finish):
    """A call whose name arrived and whose arguments did not."""
    yield {"choices": [{"index": 0, "delta": {"tool_calls": [
        {"index": 0, "id": "call-1", "function": {"name": "stamp", "arguments": ""}}]}}]}
    if finish:
        yield {"choices": [{"index": 0, "delta": {}, "finish_reason": finish}]}
    yield "[DONE]"


@pytest.mark.parametrize(("name", "frames", "runs"), [
    ("openrouter", lambda: bare_call("length"), False),
    ("openrouter", lambda: bare_call(None), False),
    ("openrouter", lambda: bare_call("tool_calls"), True),
    ("anthropic", lambda: [frame | {"delta": {"stop_reason": "max_tokens"}} if frame["type"] == "message_delta"
                           else frame for frame in claude_frames((), [("call-1", "stamp", "")])], False),
    ("anthropic", lambda: claude_frames((), [("call-1", "stamp", "")]), True),
])
async def test_a_call_cut_off_before_its_arguments_is_not_a_call_without_any(chat, name, frames, runs):
    """The reply's length limit may fall right after the tool's name, and the tool needs no argument."""
    chat.on(name, lambda request: sse(frames()), (ANSWER,))
    assert (await chat.ask(required=()))["text"] == FINAL
    assert chat.stamped == ([{}] if runs else [])


@pytest.mark.parametrize("name", ["anthropic", "openrouter"])
async def test_a_connection_lost_in_the_middle_is_a_failed_call(chat, name):
    chat.on(name, lambda request: sse(CUT[name](), after=httpx.ReadError("cut")))
    end = await chat.ask()
    assert chat.stamped == [] and len(chat.sent) == 1 and end["text"] not in ("", SAID)


OVERLOADED = {
    "anthropic": {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}},
    "gemini": {"error": {"code": 503, "message": "The model is overloaded.", "status": "UNAVAILABLE"}},
    "openrouter": {"error": {"code": 502, "message": "Provider returned error"}, "choices": []},
    "openai-responses": {"type": "error", "code": "rate_limit_exceeded", "message": "slow down"},
    "xai": {"type": "response.failed", "response": {"status": "failed", "error": {"code": "server_error"}}},
}


@pytest.mark.parametrize("written", [False, True])
@pytest.mark.parametrize("name", OVERLOADED)
async def test_an_overload_inside_the_answer_moves_on_to_the_next_model(chat, name, written):
    from tests.test_h374_provider_chain import CLAUDE, GEMINI, claude_row, gemini_row
    begun = [frame for frame in WIRES[name][1](NARRATION) if _word(frame)] if written else []
    if name == "anthropic" and written:
        begun = list(claude_frames(NARRATION))[:4]
    second = "gemini" if name == "anthropic" else "anthropic"
    chat.on(name, lambda request: sse([*begun, OVERLOADED[name]]))
    order(gemini_row() if second == "gemini" else claude_row())
    first = chat.hub.answers[name if name in chat.hub.answers else "anthropic"]
    frames = WIRES[second][1]

    def answer(row):
        return first(row) if row.provider == name else sse(frames((*ANSWER,)))
    chat.hub.answers = {"anthropic": answer, "gemini": answer}
    end = await chat.ask()
    assert end["text"] == FINAL and chat.text().endswith(FINAL)
    assert chat.hub.wires()[-1] == (second, GEMINI if second == "gemini" else CLAUDE.replace("sonnet-4-6", "haiku-4-5"))
    if written:
        assert chat.text().startswith("I will look")


async def test_a_refused_key_is_followed_by_the_next_before_a_word_was_written(chat):
    from agents.core.llm.auth_rotation import AuthProfilePool
    claude = chat.hub.clients[0]
    refused = {"type": "error", "error": {"type": "rate_limit_error", "message": "slow down"}}
    chat.on("anthropic", lambda request: sse([refused]), (ANSWER,),
            lambda request: sse([*list(claude_frames(NARRATION))[:3], refused]))
    try:
        claude.auth_pool = AuthProfilePool(["key-one", "key-two"], provider="anthropic")
        assert (await chat.ask())["text"] == FINAL and len(chat.sent) == 2
        # Once it wrote something no second account is asked for the same words.
        claude.auth_pool = AuthProfilePool(["key-one", "key-two"], provider="anthropic")
        end = await chat.ask()
        assert len(chat.sent) == 3 and "I will look" not in end["text"]
    finally:
        claude.auth_pool = None


# ── the owner's rules hold while it streams ──────────────────────────────────

@pytest.mark.parametrize("name", ["anthropic", "openai-responses"])
@pytest.mark.parametrize("mode", ["REDACT", "BLOCK"])
async def test_a_reply_that_is_redacted_is_never_shown_before_it_was_read_whole(chat, name, mode, monkeypatch):
    from agents.core.security.types import RedactionMode
    monkeypatch.setattr(chat.hub.orch.security, "_mode", RedactionMode[mode])
    address = "someone@example.com"
    whole = {"anthropic": {"content": [{"type": "text", "text": f"Write to {address} today."}],
                           "stop_reason": "end_turn"},
             "openai-responses": list(responses_frames([f"Write to {address} today."]))[-1]["response"]}[name]
    chat.on(name, lambda request: httpx.Response(200, json=whole))
    end = await chat.ask()
    assert not chat.sent[0].get("stream")
    assert address not in chat.text() and address not in end["text"]
    if mode == "REDACT":
        assert "Write to" in end["text"] and chat.text() == end["text"]


async def test_a_reply_without_tools_in_it_still_streams_and_says_everything_once(chat):
    chat.on("openrouter", (ANSWER,))
    end = await chat.ask()
    assert chat.text() == end["text"] == FINAL and chat.waited == [*ANSWER]


async def test_a_turn_nobody_watches_asks_for_the_whole_answer(chat):
    from tests.test_h374_provider_chain import claude_reply
    chat.on("anthropic", lambda request: claude_reply(call=("call-1", "stamp")), lambda request: claude_reply("done"))
    chat.hub.tools(chat.stamped)
    assert (await chat.hub.ask())["said"] == "done"
    assert chat.stamped == ["stamp"] and [row.stream for row in chat.hub.sent] == [False, False]


async def test_a_deadline_ends_what_is_shown(chat, monkeypatch):
    """The time limit passes while the model writes: the notice follows, and nothing after it."""
    late = asyncio.Event()

    def slow(request):
        async def body():
            for frame in list(claude_frames(NARRATION))[:3]:
                yield wire(frame)
            try:
                await asyncio.sleep(30)
            finally:
                late.set()
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body())

    chat.on("anthropic", slow)
    monkeypatch.setattr("agents.core.agent_runtime.WALL_SECONDS_MIN", 0.3)
    monkeypatch.setattr("agents.core.agent_runtime.WALL_SECONDS_CAP", 0.3)
    end = await chat.ask()
    assert late.is_set()                                  # the provider's connection was let go
    assert "I will look at" in chat.text() and chat.text().endswith(end["text"])


# ── servers that do not stream ───────────────────────────────────────────────

def whole(words, calls=()):
    return httpx.Response(200, json={"choices": [{"finish_reason": "tool_calls" if calls else "stop", "message": {
        "content": words, "tool_calls": [{"id": call_id, "type": "function", "function": {
            "name": name, "arguments": arguments}} for call_id, name, arguments in calls]}}]})


async def test_a_server_that_will_not_stream_tools_is_asked_whole_and_remembered(chat):
    refusal = {"error": {"message": "Streaming is not supported with tools."}}
    chat.on("openrouter", lambda request: httpx.Response(400, json=refusal),
            lambda request: whole(SAID, [STAMP]), lambda request: whole(FINAL))
    end = await chat.ask()
    assert end["text"] == FINAL and chat.text() == f"{SAID}\n\n{FINAL}" and chat.stamped == [{"note": NOTE}]
    assert [row["stream"] for row in chat.sent] == [True, False, False]


async def test_another_refusal_is_not_asked_twice(chat):
    chat.on("openrouter", lambda request: httpx.Response(400, json={"error": {"message": "upstream: bad schema"}}))
    end = await chat.ask()
    assert len(chat.sent) == 1 and end["text"]


async def test_a_server_that_answers_whole_anyway_is_read(chat):
    chat.on("openrouter", lambda request: whole(SAID, [STAMP]), lambda request: whole(FINAL))
    end = await chat.ask()
    assert end["text"] == FINAL and chat.text() == f"{SAID}\n\n{FINAL}" and len(chat.sent) == 2


def split_calls(*pieces):
    yield from ({"choices": [{"index": 0, "delta": {"tool_calls": [piece]}}]} for piece in pieces)
    yield {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]}
    yield "[DONE]"


@pytest.mark.parametrize("pieces", [
    # Whole calls that all say index 0, and calls without an index.
    [{"index": 0, "id": "a", "function": {"name": "stamp", "arguments": '{"note":"1"}'}},
     {"index": 0, "id": "b", "function": {"name": "stamp", "arguments": '{"note":"2"}'}}],
    [{"id": "a", "function": {"name": "stamp", "arguments": '{"note":"1"}'}},
     {"id": "b", "function": {"name": "stamp", "arguments": '{"note":"2"}'}}],
    # The id and the name again with every piece, and two calls written in turns.
    [{"index": 0, "id": "a", "function": {"name": "stamp", "arguments": '{"no'}},
     {"index": 1, "id": "b", "function": {"name": "stamp", "arguments": '{"note"'}},
     {"index": 0, "id": "a", "function": {"name": "stamp", "arguments": 'te":"1"}'}},
     {"index": 1, "id": "b", "function": {"name": "stamp", "arguments": ':"2"}'}}],
])
async def test_compatible_servers_split_their_calls_in_different_ways(chat, pieces):
    chat.on("openrouter", lambda request: sse(split_calls(*pieces)), (ANSWER,))
    await chat.ask()
    assert sorted(call["note"] for call in chat.stamped) == ["1", "2"]


# ── what a model needs back ──────────────────────────────────────────────────

@pytest.mark.parametrize(("model", "mode"), [("claude-haiku-4-5", "enabled"), ("claude-sonnet-4-6", "adaptive")])
@pytest.mark.parametrize("streamed", [True, False])
async def test_claude_gets_its_own_thinking_back_with_the_tools_result(chat, model, mode, streamed, monkeypatch):
    claude = chat.hub.clients[0]
    monkeypatch.setattr(claude, "reasoning_effort", "high")
    monkeypatch.setattr(chat.hub.orch.llm_router, "_claude_model", model)
    chat.on("anthropic", *([lambda request: sse(claude_frames(NARRATION, [STAMP], thinking="private plan")),
                            (ANSWER,)] if streamed else
                           [lambda request: httpx.Response(200, json=built(claude_frames(
                               NARRATION, [STAMP], thinking="private plan"))),
                            lambda request: httpx.Response(200, json=built(claude_frames(ANSWER)))]))
    if streamed:
        assert (await chat.ask())["text"] == FINAL
    else:
        chat.hub.tools(chat.stamped)
        assert (await chat.hub.ask())["said"] == FINAL
    assert "private plan" not in chat.text()
    assert [row["thinking"]["type"] for row in chat.sent] == [mode, mode]
    asked = next(row for row in chat.sent[1]["messages"] if row["role"] == "assistant")
    assert asked["content"] == [
        {"type": "thinking", "thinking": "private plan", "signature": "signed-private plan"},
        {"type": "text", "text": SAID},
        {"type": "tool_use", "id": "call-1", "name": "stamp", "input": {"note": NOTE}}]


def built(frames):
    """The body those frames would have been in one piece, by the test's own reading."""
    blocks, body = {}, {"content": []}
    for frame in frames:
        if frame["type"] == "content_block_start":
            blocks[frame["index"]] = dict(frame["content_block"], partial="")
        elif frame["type"] == "content_block_delta":
            for key, value in frame["delta"].items():
                if key == "partial_json":
                    blocks[frame["index"]]["partial"] += value
                elif key != "type":
                    blocks[frame["index"]][key] += value
        elif frame["type"] == "message_delta":
            body["stop_reason"] = frame["delta"]["stop_reason"]
    for block in blocks.values():
        partial = block.pop("partial")
        body["content"].append({**block, "input": json.loads(partial)} if partial else block)
    return body


async def test_thinking_goes_back_to_its_own_call_and_never_into_another_reply(chat):
    """Some servers with Claude's interface count their call ids from zero in every answer."""
    again = ("call-1", "stamp", json.dumps({"note": "again"}))
    chat.on("anthropic-compatible", lambda request: sse(claude_frames(NARRATION, [STAMP], thinking="first plan")),
            lambda request: sse(claude_frames((), [again], thinking="second plan")), (ANSWER,),
            (NARRATION, [STAMP]), (ANSWER,))
    await chat.ask()
    asked = [json.dumps(row["content"]) for row in chat.sent[2]["messages"] if row["role"] == "assistant"]
    assert "first plan" in asked[0] and "second plan" not in asked[0] and "first plan" not in asked[1]
    # The next reply's model wrote no thinking under the same id.
    await chat.ask()
    assert len(chat.sent) == 5 and "plan" not in json.dumps(chat.sent[4]["messages"][-2:])


async def test_claude_continues_another_models_call_without_a_thinking_budget(chat, monkeypatch):
    """The API refuses a budget over a call that shows no thinking, so that round goes without."""
    from tests.test_h374_provider_chain import HAIKU, claude_row
    claude = chat.hub.clients[0]
    monkeypatch.setattr(claude, "reasoning_effort", "high")
    chat.on("gemini", (NARRATION, [STAMP]), lambda request: httpx.Response(503))
    order(claude_row(HAIKU))
    gemini = chat.hub.answers["gemini"]
    sent = []
    chat.hub.answers = {"gemini": gemini, "anthropic": lambda row: sent.append(row.body) or sse(claude_frames(ANSWER))}
    end = await chat.ask()
    assert end["text"] == FINAL and len(sent) == 1
    assert "one-stamp" in json.dumps(sent[0]) and "thinking" not in sent[0]


async def test_sealed_reasoning_goes_back_to_the_provider_that_wrote_it(chat):
    """Without a list of fallback models too: the loop asks the adapter behind the guard."""
    chat.on("xai", (NARRATION, [STAMP]), (ANSWER,))
    assert (await chat.ask())["text"] == FINAL
    assert [row["type"] for row in chat.sent[1]["input"] if row.get("type")] == [
        "reasoning", "message", "function_call", "function_call_output"]


async def test_a_long_call_is_read_whole(chat):
    """More pieces than a text answer may have, each a few letters of one argument."""
    note = "0123456789" * 6000
    arguments = json.dumps({"note": note})

    def frames():
        for at in range(0, len(arguments), 4):
            yield {"type": "response.function_call_arguments.delta", "delta": arguments[at:at + 4]}
        yield list(responses_frames((), [("call-1", "stamp", arguments)]))[-1]
    chat.on("openai-responses", lambda request: sse([*frames()]), (ANSWER,))
    assert (await chat.ask())["text"] == FINAL
    assert chat.stamped == [{"note": note}]


async def own_server(service, answer):
    """The adapter of the owner's own endpoint, as a refresh of the router builds it."""
    from agents.core.llm.hybrid_router import HybridRouter

    router = HybridRouter()
    router._compatible_backend, router._compatible_model, router._compatible_provider_id = None, "", ""
    router._cloud_available = False
    await router.refresh_custom(service)
    router._compatible_backend.client._transport.inner = httpx.MockTransport(answer)
    return router


@pytest.mark.parametrize("streams", [True, False])
async def test_the_owners_own_server_streams_or_is_asked_whole(active, streams):  # noqa: F811
    from agents.core.live_tool_text import LiveToolText

    sent, shown, stamped = [], [], []

    def answer(request):
        body = json.loads(request.content)
        sent.append(body["stream"])
        rounds = [(NARRATION, [STAMP]), (ANSWER,)][sum(row["role"] == "tool" for row in body["messages"])]
        if body["stream"]:
            # The hub never repeats what such a server says of its refusal, so nothing names it.
            return sse(chat_frames(*rounds)) if streams else httpx.Response(400, text="tools: whole answers only")
        return whole("".join(rounds[0]), *rounds[1:])

    rpc = ToolRPCServer()
    rpc.register_tool("stamp", lambda args: stamped.append(args) or {"receipt": "one-stamp"})
    router = await own_server(active, answer)
    live = LiveToolText(shown.append)
    try:
        reply = await AgentToolRuntime(rpc, enabled=lambda: True).run(
            agent_id="athena", backend=router._compatible_backend, model="m", prompt="How many?", live_text=live)
        await live.finish(reply)
    finally:
        await router.aclose()
    assert reply == FINAL and "".join(shown) == f"{SAID}\n\n{FINAL}" and stamped == [{"note": NOTE}]
    assert sent == ([True, True] if streams else [True, False, False])
