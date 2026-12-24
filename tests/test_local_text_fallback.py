"""Ordered retries keep the primary choice and send only to its local origin."""
import json
from types import SimpleNamespace

import httpx
import pytest

from agents.core import settings_db
from agents.core.agent import Agent
from agents.core.llm.base import LMStudioBackend, OllamaBackend, is_backend_failure_reply
from agents.core.llm.egress import llm_async_client
from agents.core.llm.provider_errors import provider_failure_scope
from agents.core.turn_notices import open_turn_notices, reset_turn_notices
from agents.core.turn_usage import model_calls_from_snapshot, model_usage_scope, turn_usage_scope

ORIGIN = "http://127.0.0.1:1234"


def row(model, provider="lm-studio", origin=ORIGIN):
    return {"provider": provider, "origin": origin, "model": model}


@pytest.fixture
def configure(tmp_path, monkeypatch):
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    settings_db.init_db(force=True)

    def save(*items):
        settings_db.put_category("llm", {"local_fallbacks": list(items)})

    return save


def agent_for(backend):
    agent = object.__new__(Agent)
    agent.id = "friday"
    agent.tool_runtime = None
    agent._checkpoint_manager = None
    agent.llm_router = SimpleNamespace(
        _backend=backend, _local_model="first", model_manager=None,
        is_model_approved=lambda agent_id, model: True,
        check_data_handling=lambda backend, model: None,
    )
    return agent


async def call(answer, *, stream=False, setup=None, ollama=False, deadline=None):
    provider = "ollama" if ollama else "lm-studio"
    backend = (OllamaBackend if ollama else LMStudioBackend)(ORIGIN, trust_env=False)
    await backend.client.aclose()
    seen, tokens = [], []

    def serve(request):
        body = json.loads(request.content)
        seen.append(body["model"])
        return answer(request, body)

    backend.client = llm_async_client(provider, base_url=ORIGIN, trust_env=False,
                                      transport=httpx.MockTransport(serve))
    agent = agent_for(backend)
    if setup:
        setup(agent)
    notices, token = open_turn_notices()
    try:
        with provider_failure_scope() as failures, turn_usage_scope() as usage, model_usage_scope(
            model="first", route="local", agent_id=agent.id
        ):
            reply = await agent._generate_response(
                backend, "first", "private question", "instructions", 64, 0,
                on_token=tokens.append if stream else None, deadline=deadline,
            )
        assert agent.llm_router._local_model == "first"
        return SimpleNamespace(reply=reply, seen=seen, tokens=tokens, failures=failures,
                               notices=notices, calls=model_calls_from_snapshot(usage.snapshot()))
    finally:
        reset_turn_notices(token)
        await backend.aclose()


def success(body):
    usage = {"prompt_tokens": 777, "completion_tokens": 3, "total_tokens": 780}
    if body["stream"]:
        frame = {"choices": [{"delta": {"content": "done"}, "finish_reason": "stop"}], "usage": usage}
        return httpx.Response(200, text="data: " + json.dumps(frame) + "\n\ndata: [DONE]\n\n")
    return httpx.Response(200, json={"choices": [{"message": {"content": "done"}}], "usage": usage})


@pytest.mark.parametrize("stream", [False, True])
async def test_ordered_retry_drops_intermediate_errors_and_records_each_wire_model(configure, stream):
    configure(row("first"), row("second"), row("third"))
    def answer(request, body):
        if body["model"] == "first":
            return httpx.Response(429)
        if body["model"] == "second":
            return httpx.Response(503)
        return success(body)
    result = await call(answer, stream=stream)
    assert result.seen == ["first", "second", "third"]
    assert result.reply == "done" and "".join(result.tokens) == ("done" if stream else "")
    assert not result.failures
    assert result.calls == [{"provider": "lm-studio", "model": name} for name in result.seen]
    assert result.notices and "third" in str(result.notices) and "private question" not in str(result.notices)


@pytest.mark.parametrize("stream", [False, True])
async def test_corrections_arriving_during_failures_reach_each_next_model_once(configure, stream, monkeypatch):
    from agents.core import trajectory
    from agents.core.steering import steering_scope
    from agents.core.subagents import SteerChannel, SteerMessage

    configure(row("second"), row("third"))
    monkeypatch.setattr(trajectory, "capture_enabled", lambda: True)
    channel = SteerChannel("trial")
    notes = ["keep the cover blue", "use the revised notebook title", "add the date"]
    channel.push(SteerMessage("trial", notes[0], origin="user"))
    seen = []

    def answer(request, body):
        seen.append(json.dumps(body))
        if len(seen) < 3:
            channel.push(SteerMessage("trial", notes[len(seen)], origin="user"))
            return httpx.Response(503)
        channel.push(SteerMessage("trial", "arrived after the last request"))
        return success(body)

    with steering_scope(channel, agent_id="friday"):
        with trajectory.capture(agent_id="friday", model="first", system="", prompt="original") as record:
            result = await call(answer, stream=stream)
        assert record.model == "third" and all(record.prompt.count(note) == 1 for note in notes)
        assert result.seen == ["first", "second", "third"]
        assert [[prompt.count(note) for note in notes] for prompt in seen] == [
            [1, 0, 0], [1, 1, 0], [1, 1, 1],
        ]
        assert seen[-1].index(notes[0]) < seen[-1].index(notes[1]) < seen[-1].index(notes[2])
        assert [item["text"] for item in channel.delivered] == notes
        assert [item["text"] for item in channel.peek()] == ["arrived after the last request"]
        assert result.reply == "done"


@pytest.mark.parametrize("too_large", [False, True])
async def test_rejected_retry_does_not_consume_guidance(configure, too_large):
    from agents.core.steering import steering_scope
    from agents.core.subagents import SteerChannel, SteerMessage

    configure(row("second"))
    channel = SteerChannel("trial")
    seen = []

    def answer(request, body):
        seen.append(body["model"])
        if len(seen) == 1:
            channel.push(SteerMessage("trial", "revise " * (550 if too_large else 1)))
        return httpx.Response(503)

    with steering_scope(channel, agent_id="friday"):
        if too_large:
            result = await call(
                answer, setup=lambda a: setattr(a.llm_router._backend, "context_window", lambda m: 512))
            assert seen == ["first"] and is_backend_failure_reply(result.reply)
        else:
            result = await call(answer)
            assert seen == ["first", "second"] and is_backend_failure_reply(result.reply)
        assert channel.pending == 1 and not channel.delivered


@pytest.mark.parametrize("status", [400, 401, 403, 404, 422])
async def test_refusals_do_not_fall_through(configure, status):
    configure(row("second"))
    result = await call(lambda *_: httpx.Response(status), stream=True)
    assert result.seen == ["first"] and is_backend_failure_reply(result.reply)
    assert "".join(result.tokens) == result.reply and result.failures[0].status == status


async def test_ambiguous_read_timeout_does_not_repeat_input(configure):
    configure(row("second"))
    def fail(request, body):
        raise httpx.ReadTimeout("uncertain", request=request)
    result = await call(fail)
    assert result.seen == ["first"] and result.failures[0].kind == "idle_timeout"


async def test_only_final_failure_surfaces_and_no_duplicate_stream_error(configure):
    configure(row("second"))
    result = await call(lambda *_: httpx.Response(503), stream=True)
    assert result.seen == ["first", "second"] and is_backend_failure_reply(result.reply)
    assert "".join(result.tokens) == result.reply
    assert [f.model for f in result.failures] == ["second"]


async def test_other_origin_provider_and_unapproved_model_are_never_sent(configure):
    configure(row("other", origin="http://127.0.0.1:4444"), row("wrong", "ollama"), row("blocked"))
    result = await call(lambda *_: httpx.Response(503),
                        setup=lambda a: setattr(a.llm_router, "is_model_approved", lambda _, m: m != "blocked"))
    assert result.seen == ["first"] and result.failures[0].model == "first"


async def test_revocation_during_primary_stops_retry(configure):
    configure(row("second"))
    def fail(*_):
        configure()
        return httpx.Response(503)
    result = await call(fail)
    assert result.seen == ["first"] and result.failures[0].model == "first"


async def test_ollama_alternate_is_physically_local_and_receipt_uses_wire_name(configure):
    configure(row("second", "ollama"))
    def answer(request, body):
        if body["model"] == "first":
            raise httpx.ConnectError("refused", request=request)
        return httpx.Response(200, json={"response": "done", "done": True})
    result = await call(answer, ollama=True)
    assert result.seen == ["first", "second:latest:local"] and result.reply == "done"
    assert result.calls[-1] == {"provider": "ollama", "model": "second:latest:local"}


async def test_disabled_manager_allows_retry_but_active_residency_and_pins_do_not(configure, monkeypatch):
    from agents.core import managed_scope

    configure(row("second"))
    for enabled in (False, True):
        result = await call(lambda *_: httpx.Response(503), setup=lambda a, enabled=enabled: setattr(
            a.llm_router, "model_manager", SimpleNamespace(enabled=enabled)))
        assert result.seen == (["first"] if enabled else ["first", "second"])
    original = managed_scope.setting_pin
    monkeypatch.setattr(managed_scope, "setting_pin", lambda cat, key, *args:
                        ("first", "policy") if key == "default_model" else original(cat, key, *args))
    assert (await call(lambda *_: httpx.Response(503))).seen == ["first"]


async def test_expired_turn_cannot_start_an_alternate(configure):
    configure(row("second"))
    result = await call(lambda *_: httpx.Response(503), deadline=0)
    assert result.seen == ["first"] and result.failures[0].status == 503


async def test_alternate_deadline_reports_the_attempt_without_replaying(configure, monkeypatch):
    import asyncio

    from agents.core.llm import local_fallback

    configure(row("second"), row("third"))
    timer = asyncio.timeout(None)
    monkeypatch.setattr(local_fallback, "asyncio", SimpleNamespace(
        get_running_loop=asyncio.get_running_loop, timeout_at=lambda deadline: timer))

    async def answer(request, body):
        if body["model"] == "first":
            return httpx.Response(503)
        timer.reschedule(asyncio.get_running_loop().time() - 1)
        await asyncio.Future()

    result = await call(answer, stream=True)
    assert result.seen == ["first", "second"]
    assert is_backend_failure_reply(result.reply) and "".join(result.tokens) == result.reply
    assert [f.model for f in result.failures] == ["second"]
    assert "second" in str(result.notices)


async def test_job_pin_and_reasoning_choice_keep_the_selected_model(configure):
    from agents.core.llm.job_selection import apply_selection, selection_scope
    from agents.core.llm.request_context import reasoning_scope

    configure(row("second"))

    def resolve(agent):
        router = agent.llm_router
        router._backend_name = "lm-studio"
        apply_selection(router, agent.id, router._backend, "first", "local")

    with selection_scope({"model": "first"}):
        assert (await call(lambda *_: httpx.Response(503), setup=resolve)).seen == ["first"]
    with reasoning_scope("high"):
        assert (await call(lambda *_: httpx.Response(503))).seen == ["first"]


async def test_failure_text_alone_cannot_trigger_retry(configure):
    configure(row("second"))
    result = await call(lambda *_: httpx.Response(200, json={
        "choices": [{"message": {"content": "⚠️ The local model looks busy."}}]}))
    assert result.seen == ["first"] and not result.failures


async def test_ollama_aliases_do_not_repeat_a_wire_model(configure):
    configure(row("first:latest", "ollama"), row("second", "ollama"))
    result = await call(lambda *_: httpx.Response(503), ollama=True)
    assert result.seen == ["first", "second:latest:local"]


async def test_stop_propagates_without_trying_another_model(configure):
    import asyncio

    configure(row("second"))
    seen = []

    def cancel(request, body):
        seen.append(body["model"])
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await call(cancel, stream=True)
    assert seen == ["first"]


@pytest.mark.parametrize("visible", [True, False])
async def test_partial_stream_is_never_replayed(configure, visible):
    configure(row("second"))

    class Broken(httpx.AsyncByteStream):
        async def __aiter__(self):
            key = "content" if visible else "reasoning_content"
            frame = {"choices": [{"delta": {key: "Here is some visible text before the connection closed.\n"}}]}
            yield ("data: " + json.dumps(frame) + "\n\n").encode()
            raise httpx.ConnectError("interrupted")

    result = await call(lambda *_: httpx.Response(200, stream=Broken()), stream=True)
    assert result.seen == ["first"]
    assert ("visible text" in "".join(result.tokens)) is visible


async def test_guard_rechecks_choice_on_physical_dispatch(configure):
    from agents.core.llm.data_handling import DataHandlingRefused

    configure(row("second"))
    seen = []

    def authorize(backend, model):
        if model == "second":
            configure()

    def answer(request, body):
        seen.append(body["model"])
        return httpx.Response(503)

    with pytest.raises(DataHandlingRefused):
        await call(answer, setup=lambda a: setattr(a.llm_router, "check_data_handling", authorize))
    assert seen == ["first"]


async def test_an_alternate_with_a_shorter_window_is_skipped_and_the_failure_is_reported(configure):
    configure(row("second"))
    seen = []

    def answer(request, body):
        seen.append(body["model"])
        return httpx.Response(503)

    result = await call(answer, setup=lambda a: setattr(a.llm_router._backend, "context_window", lambda m: 4))
    assert seen == ["first"] and is_backend_failure_reply(result.reply)
    assert [failure.model for failure in result.failures] == ["first"]


@pytest.mark.parametrize("path", ["/chat", "/chat/stream"])
@pytest.mark.parametrize("with_tool", [False, True])
async def test_real_chat_and_loopback_server_report_actual_retry(configure, monkeypatch, tmp_path, path, with_tool):
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    import agents.web as web
    from agents.core import cost_tracker
    from agents.core.agent_runtime import AgentToolRuntime
    from agents.core.llm.providers import get_profile
    from agents.core.tool_rpc import ToolRPCServer
    from tests.golden_harness import make_golden_orchestrator
    from tests.h441_native_fixture import bind_native

    requests, metered, interactions = [], [], []
    effects = []

    async def stamp(args):
        effects.append("stamp")
        return {"receipt": "one-local-stamp"}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append(body)
            if with_tool and len(requests) == 1:
                response = httpx.Response(200, json={"choices": [{"finish_reason": "tool_calls", "message": {
                    "tool_calls": [{"id": "stamp-1", "type": "function",
                                    "function": {"name": "stamp", "arguments": "{}"}}]}}]})
            else:
                response = httpx.Response(503) if len(requests) == 1 + int(with_tool) else success(body)
            self.send_response(response.status_code)
            self.end_headers()
            self.wfile.write(response.content)

        def log_message(self, *args):
            pass

    orch, _ = await make_golden_orchestrator(monkeypatch, tmp_path)
    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        origin = f"http://127.0.0.1:{server.server_port}"
        configure(row("backup", origin=origin))
        backend = LMStudioBackend(origin, trust_env=False)
        backend.profile = get_profile("lm-studio")
        backend.supports_tools = with_tool
        if with_tool:
            rpc = ToolRPCServer()
            rpc.register_tool("stamp", stamp, description="Make one test stamp.", input_schema={"type": "object"})
            runtime = AgentToolRuntime(rpc, enabled=lambda: True)
            for agent in orch.agents.values():
                agent.tool_runtime = runtime
        orch.llm_router._backend = backend
        orch.llm_router._backend_name = "lm-studio"
        get_setting = orch.get_setting
        orch.get_setting = lambda key, default=None: (
            False if key == "memory.session_titles" else get_setting(key, default))
        bind_native(orch, monkeypatch)
        sid = await orch.memory.new_session("fallback_receipt")
        await orch.memory.add_turn(sid, "user", "Previous question")
        monkeypatch.setattr(web, "orch", orch)
        monkeypatch.setattr(cost_tracker, "record", lambda *args, **kw: metered.append(kw.get("model")))
        monkeypatch.setattr(orch.learning, "record", lambda **kw: interactions.append(kw["metadata"]))
        worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        worker.start()
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web.app),
                                         base_url="http://testserver") as client:
                response = await client.post(path, json={"message": "What is two plus two?", "session_id": sid})
            assert response.status_code == 200
            payload = (json.loads(response.text.split("data: ")[-1]) if path.endswith("stream")
                       else response.json())
            primary = orch.llm_router._local_model
            assert [r["model"] for r in requests] == [primary] * (1 + int(with_tool)) + ["backup"]
            if with_tool:
                assert effects == ["stamp"]
                assert requests[-1]["tools"] == requests[-2]["tools"]
                assert requests[-1]["messages"][1:] == requests[-2]["messages"][1:]
                assert "one-local-stamp" in requests[-1]["messages"][-1]["content"]
            assert payload.get("reply", payload.get("text")) == "done"
            if path.endswith("stream"):
                events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
                assert "".join(e["text"] for e in events if e["type"] == "token") == "done"
            assert any(n["code"].startswith("local_model_fallback_") and "backup" in n["text"]
                       and "HTTP 503" in n["text"] for n in payload["notices"])
            assert payload["usage"]["api_calls"] == len(requests)
            assert payload["usage"]["input_tokens"] is None
            # Reopened from disk, the reply still names what was asked, and claims no price for it.
            from agents.core.memory.conversation import ConversationMemory

            reopened = ConversationMemory(persist=True)
            assert await reopened.resume_session(sid)
            saved = (await reopened.get_history(sid))[-1]
            assert saved["content"] == "done"
            assert saved["model_calls"] == payload["model_calls"] == [
                {"provider": "lm-studio", "model": model} for model in dict.fromkeys(r["model"] for r in requests)]
            assert saved["reply_usage"] == payload["reply_usage"] == {
                "api_calls": len(requests), "input_tokens": None, "output_tokens": None, "cache_read_tokens": None,
                "estimated_cost_usd": None, "cost_basis": "unknown", "price_verified_at": None}
            assert "backup" in metered
            assert interactions[-1]["usage_source"] == "estimate"
            assert interactions[-1]["input_tokens"] >= 777
        finally:
            server.shutdown()
            worker.join()
            await backend.aclose()
