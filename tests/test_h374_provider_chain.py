"""H374: the owner's ordered provider and model list serves a turn whose model failed.

Every case drives the real chat routes or the real agent runtime. The providers are
in-process fakes behind the clients the adapters really use, so the egress ledger, the
429 guard, the data-handling gate and the usage meter all run.
"""
import asyncio
import copy
import json
from collections import deque
from types import SimpleNamespace

import httpx
import pytest

from agents.core import cost_tracker, managed_scope, settings_db
from agents.core.agent_runtime import AgentToolRuntime
from agents.core.llm import model_rests, quota
from agents.core.llm.anthropic import ClaudeBackend
from agents.core.llm.base import LMStudioBackend, OllamaBackend
from agents.core.llm.egress import llm_async_client
from agents.core.llm.gemini import GeminiBackend
from agents.core.llm.providers import get_profile
from agents.core.llm.turn_retry import TurnRetryState
from agents.core.observability.egress_monitor import EGRESS_MONITOR
from agents.core.tool_rpc import ToolRPCServer
from tests.golden_harness import make_golden_orchestrator
from tests.h441_native_fixture import bind_native

LOCAL = "http://127.0.0.1:1234"
OLLAMA = "http://127.0.0.1:11434"
CLAUDE = "claude-sonnet-4-6"
HAIKU = "claude-haiku-4-5"
GEMINI = "gemini-2.5-flash"
CLAUDE_HOST = "api.anthropic.com"
GEMINI_HOST = "generativelanguage.googleapis.com"


def claude_row(model=HAIKU, host=CLAUDE_HOST):
    return {"provider": "anthropic", "model": model, "host": host}


def gemini_row(model=GEMINI, host=GEMINI_HOST):
    return {"provider": "gemini", "model": model, "host": host}


def local_row(model="backup", provider="lm-studio", origin=LOCAL):
    return {"provider": provider, "origin": origin, "model": model}


def order(*rows):
    settings_db.put_category("llm", {"local_fallbacks": list(rows)})


def claude_reply(text="claude answer", call=None):
    content = [{"type": "tool_use", "id": call[0], "name": call[1], "input": {}}] if call else [
        {"type": "text", "text": text}]
    return httpx.Response(200, json={
        "content": content, "stop_reason": "tool_use" if call else "end_turn",
        "usage": {"input_tokens": 11, "output_tokens": 3}})


def claude_stream(*events):
    return httpx.Response(200, text="".join(f"data: {json.dumps(event)}\n\n" for event in events))


def gemini_call(name="stamp"):
    return httpx.Response(200, json={"candidates": [{"content": {"role": "model", "parts": [
        {"functionCall": {"name": name, "args": {}}, "thoughtSignature": "gemini-signed"}]}, "finishReason": "STOP"}]})


def local_call(call_id="call-1", name="stamp"):
    call = {"id": call_id, "type": "function", "function": {"name": name, "arguments": "{}"}}
    return httpx.Response(200, json={"choices": [{"message": {"content": "", "tool_calls": [call]},
                                                  "finish_reason": "tool_calls"}]})


def gemini_reply(text="gemini answer", stream=False):
    body = {"candidates": [{"content": {"role": "model", "parts": [{"text": text}]}, "finishReason": "STOP"}],
            "usageMetadata": {"promptTokenCount": 12, "candidatesTokenCount": 4, "totalTokenCount": 16}}
    return httpx.Response(200, text=f"data: {json.dumps(body)}\n\n") if stream else httpx.Response(200, json=body)


def local_reply(text="local answer", stream=False):
    if stream:
        frame = {"choices": [{"delta": {"content": text}, "finish_reason": "stop"}]}
        return httpx.Response(200, text=f"data: {json.dumps(frame)}\n\ndata: [DONE]\n\n")
    return httpx.Response(200, json={"choices": [{"message": {"content": text}, "finish_reason": "stop"}]})


def _containers(obj):
    return {name: value for name, value in vars(obj).items()
            if isinstance(value, dict | list | set | deque)}


def _put_back(container, content):
    container.clear()
    (container.update if isinstance(container, dict | set) else container.extend)(content)


@pytest.fixture(scope="module")
def booted(tmp_path_factory):
    """One orchestrator per module: booting it is most of what a case costs. ``reset()`` puts
    back what a turn changes in it (attributes, and the content of its own containers)."""
    home = tmp_path_factory.mktemp("h374")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(settings_db, "DB_PATH", home / "settings.db")
        patch.setattr(settings_db, "_initialized", False)
        orch, _ = asyncio.run(make_golden_orchestrator(patch, home))
    saved = [(obj, dict(vars(obj)), {name: copy.copy(value) for name, value in _containers(obj).items()})
             for obj in (orch, orch.llm_router, orch.memory, orch.memory.conversation, orch.learning, orch.bench,
                         orch.run_history, *orch.agents.values())]

    def reset():
        for obj, attributes, contents in saved:
            vars(obj).clear()
            vars(obj).update(attributes)
            for name, content in contents.items():
                _put_back(attributes[name], content)

    return orch, reset


@pytest.fixture
async def hub(booted, monkeypatch, tmp_path):
    """The real app over a real orchestrator whose adapters reach in-process providers."""
    import agents.web as web
    from agents.core.security.audit import AuditLogger

    orch, reset = booted
    monkeypatch.setattr(orch, "audit", AuditLogger(tmp_path / "audit.db"))

    monkeypatch.setenv("JARVIS_ADMIN_TOKEN", "owner-value")
    monkeypatch.setenv("JARVIS_USER_TOKEN", "guest-value")
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    settings_db.init_db(force=True)
    monkeypatch.setattr(cost_tracker, "daily_report", lambda *a: {"today_usd": 0.0, "today_unpriced_calls": 0})
    quota.set_store(quota.QuotaStore(tmp_path / "quota.db"))

    async def no_time(_state, _seconds):     # H394: a failed model without a list is asked again after a wait
        return None

    monkeypatch.setattr(TurnRetryState, "wait", no_time)
    ledger, append = [], EGRESS_MONITOR.record

    def record(plugin, host, *args, **kw):
        ledger.append((plugin, host, kw.get("allowed", True)))
        return append(plugin, host, *args, **kw)

    monkeypatch.setattr(EGRESS_MONITOR, "record", record)
    rig = SimpleNamespace(orch=orch, web=web, sent=[], answers={}, metered=[], clients=[], ledger=ledger)

    def serve(provider):
        async def transport(request):
            body = json.loads(request.content)
            model = body.get("model") or request.url.path.rsplit("/", 1)[-1].split(":")[0]
            rig.sent.append(SimpleNamespace(provider=provider, model=model, body=body, host=request.url.host,
                                            stream=body.get("stream") is True or ":stream" in request.url.path))
            answer = rig.answers[provider]
            result = answer(rig.sent[-1]) if callable(answer) else httpx.Response(answer)
            return await result if asyncio.iscoroutine(result) else result
        return httpx.MockTransport(transport)

    claude = ClaudeBackend("synthetic", model=CLAUDE)
    gemini = GeminiBackend("synthetic", model=GEMINI, profile=get_profile("gemini"))
    lm = LMStudioBackend(LOCAL, trust_env=False)
    ollama = OllamaBackend(OLLAMA, trust_env=False)
    for name, backend, extra in (("anthropic", claude, {}), ("gemini", gemini, {}),
                                 ("lm-studio", lm, {"base_url": LOCAL}), ("ollama", ollama, {"base_url": OLLAMA})):
        await backend.client.aclose()
        backend.client = llm_async_client(name, transport=serve(name), **extra)
        rig.clients.append(backend)
    router = orch.llm_router
    router._claude_backend, router._claude_model, router._claude_available = claude, CLAUDE, True
    router._gemini_backend, router._gemini_model, router._cloud_available = gemini, GEMINI, True
    router._backend, router._backend_name, router._local_model = lm, "lm-studio", "first"
    router._ollama_backend, router._ollama_available = ollama, True
    router._compatible_backend = None
    lm.supports_tools = claude.supports_tools = gemini.supports_tools = False
    get_setting = orch.get_setting
    orch.get_setting = lambda key, default=None: (
        False if key == "memory.session_titles" else get_setting(key, default))
    bind_native(orch, monkeypatch)
    monkeypatch.setattr(web, "orch", orch)
    monkeypatch.setattr(cost_tracker, "record",
                        lambda *a, **kw: rig.metered.append((kw.get("route"), kw.get("model"))))
    rig.sid = await orch.memory.new_session("h374")
    await orch.memory.add_turn(rig.sid, "user", "PRIVATE_EARLIER_TURN")

    async def ask(agent="steve", path="/chat", headers=None, **extra):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web.app), base_url="http://testserver") as http:
            response = await http.post(path, json={"message": "What is two plus two?", "session_id": rig.sid,
                                                   "agent": agent, **extra},
                                       headers={"X-Admin-Token": "owner-value"} if headers is None else headers)
        assert response.status_code == 200, response.text
        payload = (json.loads(response.text.split("data: ")[-1]) if path.endswith("stream") else response.json())
        payload["said"] = payload.get("reply", payload.get("text"))
        return payload

    def tools(effect):
        async def stamp(args):
            effect.append("stamp")
            return {"receipt": "one-stamp"}
        rpc = ToolRPCServer()
        rpc.register_tool("stamp", stamp, description="Make one stamp.", input_schema={"type": "object"})
        for agent in orch.agents.values():
            agent.tool_runtime = AgentToolRuntime(rpc, enabled=lambda: True)
        for backend in rig.clients:
            backend.supports_tools = True

    async def telegram():
        """The owner's Telegram turn, which has no per-send web chat disclosure."""
        from agents.core.commands import Principal
        from agents.core.orchestrator import bind_turn_principal, reset_turn_principal
        from agents.core.turn_notices import open_turn_notices, reset_turn_notices

        seen, token = open_turn_notices()
        principal = bind_turn_principal(Principal(channel="telegram", sender="owner", admin=True))
        try:
            said = await orch.handle_input("What is two plus two?", channel="telegram",
                                           agent_override="steve", session_id=rig.sid)
        finally:
            reset_turn_principal(principal)
            reset_turn_notices(token)
        return {"said": said, "notices": list(seen)}

    rig.ask, rig.tools, rig.telegram = ask, tools, telegram
    rig.wires = lambda: [(row.provider, row.model) for row in rig.sent]
    yield rig
    quota.set_store(None)
    for backend in rig.clients:
        await backend.client.aclose()
    monkeypatch.undo()
    reset()


def notices(payload):
    return " | ".join(row["text"] for row in payload["notices"])


@pytest.mark.parametrize("path", ["/chat", "/chat/stream"])
@pytest.mark.parametrize(("status", "tried"), [
    (429, [("anthropic", CLAUDE), ("anthropic", HAIKU), ("gemini", GEMINI)]),
    (529, [("anthropic", CLAUDE), ("anthropic", HAIKU), ("gemini", GEMINI)]),
    (401, [("anthropic", CLAUDE), ("gemini", GEMINI)]),
])
async def test_the_chain_crosses_providers_on_rate_limit_overload_and_refused_key(hub, path, status, tried):
    order(claude_row(), gemini_row(), local_row())
    hub.answers = {"anthropic": status, "gemini": lambda row: gemini_reply(stream=row.stream), "lm-studio": 500}
    payload = await hub.ask(path=path)
    assert payload["said"] == "gemini answer"
    assert hub.wires() == tried
    assert f"HTTP {status}" in notices(payload) and GEMINI in notices(payload)
    assert "synthetic" not in notices(payload)
    # The turn is billed and routed as the model that answered, not the one that failed.
    assert hub.metered[-1] == ("cloud-fallback", GEMINI)
    assert payload["usage"]["api_calls"] == len(tried)
    # Every hop is its own egress row, and the audit log names who answered.
    assert [row[0] for row in hub.ledger] == [f"llm:{provider}" for provider, _ in tried]
    assert hub.ledger[-1] == ("llm:gemini", GEMINI_HOST, True)
    audit = [row.content_preview for row in hub.orch.audit.query(limit=20)
             if row.action_taken == "model_fallback_answered"]
    assert len(audit) == 1 and f"gemini/{GEMINI}" in audit[0] and f"HTTP {status}" in audit[0]


async def test_a_provider_change_between_tool_rounds_keeps_the_calls_and_runs_no_tool_twice(hub):
    effect = []
    hub.tools(effect)
    order(gemini_row())

    def claude(row):
        # The model asks for one tool, then its provider is overloaded.
        return claude_reply(call=("call-1", "stamp")) if len(hub.sent) == 1 else httpx.Response(529)

    hub.answers = {"anthropic": claude, "gemini": lambda row: gemini_reply("stamped once", stream=row.stream)}
    payload = await hub.ask()
    assert payload["said"] == "stamped once"
    assert effect == ["stamp"]
    assert hub.wires() == [("anthropic", CLAUDE), ("anthropic", CLAUDE), ("gemini", GEMINI)]
    seen = json.dumps(hub.sent[-1].body)
    assert "functionCall" in seen and "stamp" in seen and "one-stamp" in seen
    assert "What is two plus two?" in seen
    assert hub.metered[-1] == ("cloud-fallback", GEMINI)


async def test_private_replay_data_of_the_failed_provider_stays_with_it(hub, monkeypatch):
    from agents.core.llm.xai import XAIBackend
    from tests.test_xai_responses import completed

    effect, answers = [], []

    def grok(request):
        hub.sent.append(SimpleNamespace(provider="xai", model="grok-4.6", body=json.loads(request.content)))
        answers.append(1)
        call = {"type": "function_call", "id": "item-1", "status": "completed", "call_id": "call-1",
                "name": "stamp", "arguments": "{}"}
        return (httpx.Response(200, json=completed("", calls=[call], reasoning=True)) if len(answers) == 1
                else httpx.Response(529))

    backend = XAIBackend("synthetic", transport=httpx.MockTransport(grok))
    router = hub.orch.llm_router
    monkeypatch.setattr(router, "_compatible_backend", backend)
    monkeypatch.setattr(router, "_compatible_provider_id", "xai", raising=False)
    monkeypatch.setattr(router, "_compatible_model", "grok-4.6", raising=False)
    # Without Claude, a cloud turn takes the compatible route.
    monkeypatch.setattr(router, "_claude_available", False)
    hub.tools(effect)
    order(gemini_row())
    hub.answers = {"gemini": lambda row: gemini_reply("stamped once", stream=row.stream)}
    try:
        payload = await hub.ask()
    finally:
        await backend.aclose()
    assert payload["said"] == "stamped once" and effect == ["stamp"]
    assert hub.wires() == [("xai", "grok-4.6"), ("xai", "grok-4.6"), ("gemini", GEMINI)]
    assert "fixture-ciphertext" in json.dumps(hub.sent[1].body)
    seen = json.dumps(hub.sent[2].body)
    assert "one-stamp" in seen and "functionCall" in seen
    assert "fixture-ciphertext" not in seen


async def test_a_local_model_continues_a_cloud_turn_with_the_whole_conversation(hub):
    order(local_row())
    hub.answers = {"anthropic": 529, "lm-studio": lambda row: local_reply(stream=row.stream)}
    payload = await hub.ask()
    assert payload["said"] == "local answer"
    assert hub.wires() == [("anthropic", CLAUDE), ("lm-studio", "backup")]
    # Earlier turns need permission for a cloud model; this machine already holds them.
    assert "PRIVATE_EARLIER_TURN" not in json.dumps(hub.sent[0].body)
    assert "PRIVATE_EARLIER_TURN" in json.dumps(hub.sent[1].body)
    assert hub.metered[-1] == ("local-fallback", "backup")


async def test_a_cloud_model_that_replaces_a_local_one_gets_no_earlier_turns(hub):
    order(gemini_row())
    hub.orch.llm_router._claude_available = hub.orch.llm_router._cloud_available = False
    hub.answers = {"lm-studio": 503, "gemini": lambda row: gemini_reply(stream=row.stream)}
    payload = await hub.ask()
    assert payload["said"] == "gemini answer"
    assert hub.wires() == [("lm-studio", "first"), ("gemini", GEMINI)]
    assert "PRIVATE_EARLIER_TURN" in json.dumps(hub.sent[0].body)
    assert "PRIVATE_EARLIER_TURN" not in json.dumps(hub.sent[1].body)
    assert "What is two plus two?" in json.dumps(hub.sent[1].body)


@pytest.mark.parametrize("channel", ["web", "telegram"])
async def test_a_cloud_model_never_gets_tool_results_a_local_model_produced(hub, channel):
    effect = []
    hub.tools(effect)
    order(gemini_row())
    hub.orch.llm_router._claude_available = hub.orch.llm_router._cloud_available = False

    hub.answers = {"lm-studio": lambda row: local_call() if len(hub.sent) == 1 else httpx.Response(503),
                   "gemini": 200}
    payload = await (hub.telegram() if channel == "telegram" else hub.ask())
    assert effect == ["stamp"]
    assert {provider for provider, _ in hub.wires()} == {"lm-studio"}
    assert "a local model already worked on this turn" in notices(payload)


async def test_a_draft_a_local_model_wrote_is_not_sent_to_a_cloud_model(hub):
    from agents.core import turn_steer

    hub.tools([])
    order(gemini_row())
    hub.orch.llm_router._claude_available = hub.orch.llm_router._cloud_available = False

    def local(row):
        if len(hub.sent) > 1:
            return httpx.Response(503)
        # The owner steers while the answer is on its way: the draft stays and a new round runs.
        assert turn_steer.steer_owner_session(hub.sid, "Also say why.")[1] == 1
        return local_reply("PRIVATE_LOCAL_DRAFT")

    hub.answers = {"lm-studio": local, "gemini": 200}
    payload = await hub.ask()
    assert [provider for provider, _ in hub.wires()] == ["lm-studio", "lm-studio"]
    assert "PRIVATE_LOCAL_DRAFT" in json.dumps(hub.sent[1].body)
    assert "a local model already worked on this turn" in notices(payload)


@pytest.mark.parametrize("path", ["/chat", "/chat/stream"])
@pytest.mark.parametrize("primary", ["cloud", "local"])
async def test_a_cloud_fallback_can_call_a_tool_and_then_answer(hub, path, primary):
    effect = []
    hub.tools(effect)
    if primary == "local":
        hub.orch.llm_router._claude_available = hub.orch.llm_router._cloud_available = False
    # Claude calls the tool, then its own provider is overloaded: the turn moves once more.
    order(claude_row(), gemini_row())
    hub.answers = {
        "lm-studio": 503,
        "anthropic": lambda row: (claude_reply(call=("call-1", "stamp"))
                                  if row.model == HAIKU and "stamp" not in effect else httpx.Response(529)),
        "gemini": lambda row: gemini_reply("stamped once", stream=row.stream)}
    payload = await hub.ask(path=path)
    assert payload["said"] == "stamped once" and effect == ["stamp"]
    first = ("anthropic", CLAUDE) if primary == "cloud" else ("lm-studio", "first")
    assert hub.wires() == [first, ("anthropic", HAIKU), ("anthropic", HAIKU), ("gemini", GEMINI)]
    assert "one-stamp" in json.dumps(hub.sent[-1].body)
    assert "PRIVATE_EARLIER_TURN" not in json.dumps([row.body for row in hub.sent[1:]])


async def test_a_gemini_fallback_can_call_a_tool_and_then_answer(hub):
    effect = []
    hub.tools(effect)
    order(gemini_row())
    hub.answers = {"anthropic": 529, "gemini": lambda row: (
        gemini_reply("stamped once", stream=row.stream) if effect else gemini_call())}
    payload = await hub.ask()
    assert payload["said"] == "stamped once" and effect == ["stamp"]
    assert hub.wires() == [("anthropic", CLAUDE), ("gemini", GEMINI), ("gemini", GEMINI)]


async def test_a_telegram_turn_moves_to_a_cloud_model_with_the_prompt_the_first_one_got(hub):
    effect = []
    hub.tools(effect)
    order(gemini_row())
    hub.orch.llm_router._claude_available = hub.orch.llm_router._cloud_available = False
    hub.answers = {"lm-studio": 503, "gemini": lambda row: (
        gemini_reply("stamped once", stream=row.stream) if effect else gemini_call())}
    payload = await hub.telegram()
    assert payload["said"] == "stamped once" and effect == ["stamp"]
    assert hub.wires() == [("lm-studio", "first"), ("gemini", GEMINI), ("gemini", GEMINI)]
    # No per-send choice exists here, so the earlier turns go along, as the guide says.
    assert "PRIVATE_EARLIER_TURN" in json.dumps(hub.sent[1].body)
    # The saved reply names the models that were asked, as one from the web chat does.
    saved = (await hub.orch.memory.get_history(hub.sid))[-1]
    assert saved["model_calls"] == [{"provider": "lm-studio", "model": "first"}, {"provider": "gemini", "model": GEMINI}]
    assert (saved["reply_usage"]["api_calls"], saved["reply_usage"]["cost_basis"]) == (3, "unknown")


async def test_a_larger_model_continues_a_conversation_that_filled_the_first_window(hub, monkeypatch):
    effect, held = [], "word " * 900
    hub.tools(effect)

    async def read(args):
        return {"text": held}

    hub.orch.agents["steve"].tool_runtime._server.register_tool(
        "read", read, description="Read the page.", input_schema={"type": "object"})
    order(gemini_row())
    monkeypatch.setattr(ClaudeBackend, "context_window", lambda self, model: 6900, raising=False)
    hub.answers = {"anthropic": lambda row: (claude_reply(call=("call-1", "read")) if len(hub.sent) == 1
                                             else httpx.Response(529)),
                   "gemini": lambda row: gemini_reply(stream=row.stream)}
    payload = await hub.ask()
    assert payload["said"] == "gemini answer", payload


async def test_the_list_cleared_while_a_cloud_fallback_asks_for_a_tool_stops_that_tool(hub):
    effect = []
    hub.tools(effect)
    order(gemini_row())

    def revoke(row):
        order()
        return gemini_call()

    hub.answers = {"anthropic": 529, "gemini": revoke}
    await hub.ask()
    assert effect == [] and hub.wires() == [("anthropic", CLAUDE), ("gemini", GEMINI)]


async def test_a_managed_pin_set_after_the_hop_stops_the_fallback_model(hub, monkeypatch):
    effect, pins = [], {}
    hub.tools(effect)
    order(claude_row("claude-opus-4-6"))
    hub.orch.llm_router._claude_available = False
    monkeypatch.setattr(managed_scope, "setting_pin", lambda cat, key, current=None:
                        (pins[key], "managed") if cat == "llm" and key in pins else None)

    def claude(row):
        pins["claude_model"] = HAIKU
        return claude_reply(call=("call-1", "stamp"))

    hub.answers = {"gemini": 529, "anthropic": claude}
    await hub.ask()
    assert hub.wires() == [("gemini", GEMINI), ("anthropic", "claude-opus-4-6")]
    assert effect == []


@pytest.mark.parametrize("with_tool", [False, True], ids=["text", "tool-round"])
async def test_a_row_too_small_for_the_conversation_is_skipped_and_the_next_one_answers(hub, monkeypatch, with_tool):
    effect = []
    if with_tool:
        hub.tools(effect)
    monkeypatch.setattr(LMStudioBackend, "context_window", lambda self, model: 600, raising=False)
    order(local_row(), gemini_row())
    hub.answers = {"anthropic": lambda row: (claude_reply(call=("call-1", "stamp"))
                                             if with_tool and not effect else httpx.Response(529)),
                   "gemini": lambda row: gemini_reply(stream=row.stream)}
    payload = await hub.ask()
    assert payload["said"] == "gemini answer" and effect == ["stamp"] * with_tool
    assert hub.wires() == [("anthropic", CLAUDE)] * (1 + with_tool) + [("gemini", GEMINI)]
    assert "lm-studio/backup: the conversation does not fit this model" in notices(payload)

    # With no larger row the turn reports what failed, not a problem with its size.
    effect.clear()
    hub.sent.clear()
    order(local_row())
    payload = await hub.ask()
    assert "HTTP 529" in payload["said"] and "lm-studio" not in dict(hub.wires())
    assert "lm-studio/backup: the conversation does not fit this model" in notices(payload)


async def test_the_notice_about_a_long_conversation_names_the_size_of_the_model_that_answers(hub):
    """H673: "backup" is in no list, so its size is an estimate; the first model's is another one."""
    for n in range(6):
        await hub.orch.memory.add_turn(hub.sid, "user", f"Note {n}. " + "a long note of words " * 800)
    order(local_row())
    hub.answers = {"anthropic": 529, "lm-studio": lambda row: local_reply(stream=row.stream)}
    payload = await hub.ask()
    assert payload["said"] == "local answer"
    said, = [row["text"] for row in payload["notices"] if row["code"] == "context_overflow_blocked"]
    assert "taken to read 32,000 tokens at once (estimated:" in said


@pytest.mark.parametrize("first", ["anthropic", "gemini"])
async def test_a_gemini_3_row_continues_tool_calls_that_it_did_not_make(hub, monkeypatch, first):
    """Gemini 3 answers 400 when the first call of a step carries no signature."""
    effect = []
    hub.tools(effect)
    pro = "gemini-3.1-pro"
    if first == "gemini":
        monkeypatch.setattr(hub.orch.llm_router, "_claude_available", False)
    order(gemini_row(pro))

    def gemini(row):
        if row.model == GEMINI:
            return httpx.Response(529) if effect else gemini_call()
        for step in row.body["contents"]:
            calls = [part for part in step["parts"] if "functionCall" in part]
            if calls and calls[0].get("thoughtSignature") != "skip_thought_signature_validator":
                return httpx.Response(400, json={"error": {"message": "missing or foreign thought_signature"}})
        return gemini_reply("stamped once", stream=row.stream)

    hub.answers = {"gemini": gemini, "anthropic": lambda row: (
        httpx.Response(529) if effect else claude_reply(call=("toolu_1", "stamp")))}
    payload = await hub.ask()
    assert payload["said"] == "stamped once" and effect == ["stamp"]
    assert hub.wires()[-1] == ("gemini", pro)


async def test_a_gemini_3_model_behind_a_gateway_is_skipped_after_a_tool_round(hub, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "synthetic-openrouter")
    effect = []
    hub.tools(effect)
    order({"provider": "openrouter", "model": "google/gemini-3.1-pro", "host": "openrouter.ai"}, gemini_row())
    hub.answers = {"anthropic": lambda row: (httpx.Response(529) if effect
                                             else claude_reply(call=("call-1", "stamp"))),
                   "gemini": lambda row: gemini_reply(stream=row.stream)}
    payload = await hub.ask()
    assert payload["said"] == "gemini answer" and effect == ["stamp"]
    assert ("google/gemini-3.1-pro: the provider cannot continue another model's tool calls" in notices(payload))


@pytest.mark.parametrize("to_claude", [True, False])
async def test_a_turn_that_holds_a_tool_image_still_moves_on(hub, to_claude):
    from agents.core.tool_rpc import ToolContent
    from tests.test_h297_bounded_images import REAL_PNG, REAL_PNG_B64

    hub.tools([])
    shots = []

    async def shot(args):
        shots.append(1)
        return ToolContent([ToolContent.image(REAL_PNG, "image/png")])

    hub.orch.agents["steve"].tool_runtime._server.register_tool(
        "shot", shot, description="Take a picture.", input_schema={"type": "object"})
    order(claude_row() if to_claude else gemini_row())
    hub.answers = {"anthropic": lambda row: (
        claude_reply(call=("call-1", "shot")) if not shots
        else claude_reply("seen") if row.model == HAIKU else httpx.Response(529)),
        "gemini": lambda row: gemini_reply("seen", stream=row.stream)}
    payload = await hub.ask()
    assert payload["said"] == "seen" and shots == [1]
    last = json.dumps(hub.sent[-1].body)
    # Another Claude model sees the picture; a model that cannot is told it is gone.
    assert (REAL_PNG_B64 in last) is to_claude
    assert ("no longer attached (the model changed)" in last) is not to_claude


@pytest.mark.parametrize("agent", ["frigga", "ultron"])
async def test_a_strictly_local_agent_skips_every_cloud_row(hub, agent):
    order(claude_row(), gemini_row(), local_row())
    hub.answers = {"lm-studio": lambda row: (httpx.Response(503) if row.model == "first"
                                             else local_reply(stream=row.stream))}
    payload = await hub.ask(agent)
    assert payload["said"] == "local answer"
    assert hub.wires() == [("lm-studio", "first"), ("lm-studio", "backup")]
    assert "only uses local models" in notices(payload)
    assert not [row for row in hub.ledger if "anthropic" in row[0] or "gemini" in row[0]]


async def test_the_strict_local_switch_keeps_the_whole_chain_on_this_machine(hub, monkeypatch):
    monkeypatch.setenv("JARVIS_STRICT_LOCAL", "1")
    order(claude_row(), gemini_row())
    hub.answers = {"lm-studio": 503}
    await hub.ask()
    assert hub.wires() == [("lm-studio", "first")]


async def test_a_spend_cap_reached_during_the_turn_skips_cloud_rows_and_a_local_model_answers(hub, monkeypatch):
    settings_db.put_category("llm", {"daily_cost_cap_usd": 1})
    monkeypatch.setattr(cost_tracker, "daily_report",
                        lambda *a: {"today_usd": 5.0 if hub.sent else 0.0, "today_unpriced_calls": 0})
    order(gemini_row(), local_row())
    hub.answers = {"anthropic": 429, "lm-studio": lambda row: local_reply(stream=row.stream)}
    payload = await hub.ask()
    assert payload["said"] == "local answer"
    assert hub.wires() == [("anthropic", CLAUDE), ("lm-studio", "backup")]
    assert f"gemini/{GEMINI}: The daily cloud limit was reached" in notices(payload)


async def test_rows_the_owner_or_policy_does_not_allow_are_skipped_with_the_reason(hub, monkeypatch):
    router = hub.orch.llm_router
    monkeypatch.setattr(router, "approved_models", lambda agent: [CLAUDE, GEMINI, "backup"])
    order(claude_row(), gemini_row(host="other.example"), local_row())
    hub.answers = {"anthropic": 529, "lm-studio": lambda row: local_reply(stream=row.stream)}
    payload = await hub.ask()
    assert payload["said"] == "local answer"
    assert hub.wires() == [("anthropic", CLAUDE), ("lm-studio", "backup")]
    said = notices(payload)
    assert f"anthropic/{HAIKU}: the model is not approved for this agent" in said
    assert f"gemini/{GEMINI}: the provider's address changed" in said


async def test_turning_cloud_fallback_off_stops_cloud_rows(hub):
    settings_db.put_category("llm", {"cloud_fallback": "never"})
    hub.orch.llm_router.set_cloud_fallback_mode("never")
    order(gemini_row())
    hub.answers = {"anthropic": 529}
    payload = await hub.ask()
    assert hub.wires() == [("anthropic", CLAUDE)]
    assert "cloud fallback is off" in notices(payload) and "HTTP 529" in notices(payload)


async def test_a_managed_model_choice_is_not_replaced(hub, monkeypatch):
    order(gemini_row("gemini-2.5-pro"), local_row())
    pins = {"gemini_model": GEMINI}
    monkeypatch.setattr(managed_scope, "setting_pin", lambda cat, key, current=None:
                        (pins[key], "managed") if cat == "llm" and key in pins else None)
    hub.answers = {"anthropic": 529, "lm-studio": lambda row: local_reply(stream=row.stream)}
    payload = await hub.ask()
    assert hub.wires() == [("anthropic", CLAUDE), ("lm-studio", "backup")]
    assert "a managed policy pins another model" in notices(payload)


async def test_clearing_the_list_during_the_turn_stops_the_next_hop(hub):
    order(gemini_row())

    def revoke(row):
        order()
        return httpx.Response(429)

    hub.answers = {"anthropic": revoke}
    payload = await hub.ask()
    assert hub.wires() == [("anthropic", CLAUDE)] and "HTTP 429" in payload["said"]


@pytest.mark.parametrize("status", [400, 404, 413])
async def test_a_refused_request_is_not_repeated_on_another_provider(hub, status):
    order(gemini_row())
    hub.answers = {"anthropic": status}
    await hub.ask()
    assert {provider for provider, _ in hub.wires()} == {"anthropic"}


async def test_an_empty_list_asks_no_other_model(hub):
    hub.answers = {"anthropic": 529}
    payload = await hub.ask()
    assert hub.wires() == [("anthropic", CLAUDE)] * 3 and payload["notices"] == []


async def test_an_overload_inside_a_stream_moves_on_but_partial_text_does_not(hub):
    order(gemini_row())
    overloaded = {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}
    start = {"type": "message_start", "message": {"usage": {"input_tokens": 5}}}
    hub.answers = {"anthropic": lambda row: claude_stream(start, overloaded),
                   "gemini": lambda row: gemini_reply(stream=row.stream)}
    payload = await hub.ask(path="/chat/stream")
    assert payload["said"] == "gemini answer" and "HTTP 529" in notices(payload)

    model_rests.end()          # H606: otherwise the next message passes the model by
    hub.sent.clear()
    piece = {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "Half an ans"}}
    hub.answers["anthropic"] = lambda row: claude_stream(start, piece, overloaded)
    payload = await hub.ask(path="/chat/stream")
    assert {provider for provider, _ in hub.wires()} == {"anthropic"}
    assert payload["said"].startswith("Half an ans")


async def test_a_rate_limit_hold_sends_the_next_turn_straight_to_the_next_model(hub):
    order(gemini_row())
    hub.answers = {"anthropic": lambda row: httpx.Response(429, headers={"retry-after": "120"}),
                   "gemini": lambda row: gemini_reply(stream=row.stream)}
    assert (await hub.ask())["said"] == "gemini answer"
    hub.sent.clear()
    assert (await hub.ask())["said"] == "gemini answer"
    assert hub.wires() == [("gemini", GEMINI)]


@pytest.mark.parametrize("path", ["/chat", "/chat/stream"])
async def test_a_reopened_reply_names_the_models_asked_and_a_price_only_when_every_attempt_was_counted(hub, path):
    """A 429 reports no tokens, so the first reply's price is unknown. While the provider is held
    only the fallback is asked, it reports its tokens, and the second reply has its list price."""
    from agents.core.llm.cost_estimator import price_row
    from agents.core.memory.conversation import ConversationMemory

    def counted(row):
        # Every counter the receipt asks for: Gemini's total covers four of them.
        body = gemini_reply(stream=row.stream).text.replace(
            '"promptTokenCount"', '"thoughtsTokenCount": 0, "toolUsePromptTokenCount": 0, "promptTokenCount"')
        return httpx.Response(200, text=body)

    order(gemini_row())
    hub.answers = {"anthropic": lambda row: httpx.Response(429, headers={"retry-after": "120"}), "gemini": counted}
    live, asked = [], []
    for _ in range(2):
        hub.sent.clear()
        live.append(await hub.ask(path=path))
        asked.append([{"provider": provider, "model": model} for provider, model in hub.wires()])
    hub.orch.memory.conversation = ConversationMemory(persist=True)          # what the disk holds
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=hub.web.app), base_url="http://testserver") as http:
        reopened = await http.get(f"/sessions/{hub.sid}/view", headers={"X-Admin-Token": "owner-value"})
    first, second = [row for row in reopened.json()["turns"] if row["role"] == "assistant"]
    assert [first["model_calls"], second["model_calls"]] == asked
    assert asked == [[{"provider": "anthropic", "model": CLAUDE}, {"provider": "gemini", "model": GEMINI}],
                     [{"provider": "gemini", "model": GEMINI}]]
    assert [first["reply_usage"], second["reply_usage"]] == [row["reply_usage"] for row in live]
    assert (first["reply_usage"]["cost_basis"], first["reply_usage"]["estimated_cost_usd"]) == ("unknown", None)
    assert first["reply_usage"]["api_calls"] == 2 and first["reply_usage"]["input_tokens"] is None
    price = price_row("gemini", GEMINI)
    assert second["reply_usage"]["estimated_cost_usd"] == pytest.approx(
        (12 * price["input"] + 4 * price["output"]) / 1e6)
    assert (second["reply_usage"]["cost_basis"], second["reply_usage"]["price_verified_at"]) == (
        "price_table", price["checked"])


async def test_two_turns_at_once_keep_their_own_chain(hub):
    order(gemini_row())
    other = await hub.orch.memory.new_session("h374-other")
    await hub.orch.memory.add_turn(other, "user", "Another chat")
    both = asyncio.Barrier(2)

    async def overloaded(row):
        await both.wait()      # neither turn sees the other's failure before it asks
        return httpx.Response(529)

    hub.answers = {"anthropic": overloaded, "gemini": lambda row: gemini_reply(stream=row.stream)}
    first, second = await asyncio.gather(hub.ask(), hub.ask(session_id=other))
    assert first["said"] == second["said"] == "gemini answer"
    assert sorted(hub.wires()) == sorted([("anthropic", CLAUDE), ("gemini", GEMINI)] * 2)


async def test_a_guest_turn_never_reaches_an_unshared_provider_through_the_list(hub, monkeypatch):
    # The hub's own guard, which puts a guest on the guests' conversation (H435).
    monkeypatch.setattr(hub.web.app, "dependency_overrides", {})
    order(gemini_row(), claude_row())
    hub.orch.llm_router._claude_available = hub.orch.llm_router._cloud_available = False
    hub.answers = {"lm-studio": 503}
    payload = await hub.ask(headers={"X-User-Token": "guest-value"}, session_id=None)
    assert hub.wires() == [("lm-studio", "first")]
    # A guest is not told which providers the owner has.
    assert "Skipped" not in notices(payload) and "gemini" not in notices(payload)


async def test_permission_for_earlier_turns_does_not_follow_to_another_model(hub):
    order(gemini_row())
    hub.answers = {"anthropic": 529, "gemini": lambda row: gemini_reply(stream=row.stream)}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=hub.web.app),
                                 base_url="http://testserver") as http:
        preview = await http.post("/api/chat/cloud-history/preview", headers={"X-Admin-Token": "owner-value"}, json={
            "message": "What is two plus two?", "session_id": hub.sid, "agent": "steve"})
    assert preview.status_code == 200, preview.text
    choice = preview.json()
    payload = await hub.ask(cloud_history={key: choice[key] for key in
                                           ("session_id", "agent", "provider", "model", "revision")})
    assert payload["said"] == "gemini answer"
    assert "PRIVATE_EARLIER_TURN" in json.dumps(hub.sent[0].body)
    assert "PRIVATE_EARLIER_TURN" not in json.dumps(hub.sent[1].body)
    assert "approved for another model and were not sent" in notices(payload)


async def test_a_provider_that_is_not_the_active_one_is_built_for_the_turn_and_closed(hub, monkeypatch):
    from agents.core.llm import backend_factory

    built, construct = [], backend_factory.construct_backend

    def fake(provider, **kw):
        backend = construct(provider, api_key="synthetic-openrouter", **kw)

        async def transport(request):
            body = json.loads(request.content)
            hub.sent.append(SimpleNamespace(provider=provider, model=body["model"], body=body,
                                            host=request.url.host, stream=body.get("stream") is True))
            return local_reply("router answer", stream=body.get("stream") is True)

        backend.client = llm_async_client(provider, base_url=backend.base_url,
                                          transport=httpx.MockTransport(transport))
        built.append(backend)
        return backend

    monkeypatch.setattr(backend_factory, "construct_backend", fake)
    order({"provider": "xai", "model": "grok-unknown", "host": "api.x.ai"},
          {"provider": "openrouter", "model": "vendor/model-one", "host": "openrouter.ai"})
    hub.answers = {"anthropic": 401}
    payload = await hub.ask()
    assert payload["said"] == "router answer"
    assert hub.wires() == [("anthropic", CLAUDE), ("openrouter", "vendor/model-one")]
    assert "xai/grok-unknown: the provider does not offer that model here" in notices(payload)
    assert hub.metered[-1] == ("cloud-compatible", "vendor/model-one")
    assert ("llm:openrouter", "openrouter.ai", True) in hub.ledger
    assert len(built) == 1 and built[0].client.is_closed


def test_a_malformed_cloud_row_is_not_stored():
    for bad in (
        {"provider": "nobody", "model": "m", "host": "x.example"},
        {"provider": "anthropic", "model": "", "host": CLAUDE_HOST},
        {"provider": "anthropic", "model": "m\nm", "host": CLAUDE_HOST},
        {"provider": "anthropic", "model": "m", "host": "https://api.anthropic.com"},
        {"provider": "anthropic", "model": "m", "host": ""},
        {"provider": "anthropic", "model": "m", "host": CLAUDE_HOST, "key": "x"},
        {"provider": "gemini", "model": "vendor/other", "host": GEMINI_HOST},
        {"provider": "openrouter", "model": "moa:team", "host": "openrouter.ai"},
        {"provider": "chatgpt-plan", "model": "m", "host": "chatgpt.com"},
        {"provider": "ollama", "model": "m", "host": "localhost:11434"},
    ):
        assert settings_db.validate_category("llm", {"local_fallbacks": [bad]}), bad
    assert settings_db.validate_category("llm", {"local_fallbacks": [claude_row(), claude_row()]})
    assert not settings_db.validate_category("llm", {"local_fallbacks": [claude_row(), gemini_row(), local_row()]})


URL = "/api/admin/local-fallbacks"


async def test_the_owner_reviews_and_saves_a_cloud_row_over_http(hub, monkeypatch):
    from agents.core.llm.fallback_settings import read_local_fallbacks

    monkeypatch.setenv("ANTHROPIC_API_KEY", "synthetic-anthropic")
    monkeypatch.setattr(hub.web.app.state, "runtime_profile", ("default", "default"), raising=False)
    owner = {"X-Admin-Token": "owner-value"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=hub.web.app),
                                 base_url="http://testserver") as http:
        assert (await http.get(URL, headers={"X-User-Token": "guest-value"})).status_code in (401, 403)
        view = (await http.get(URL, headers=owner)).json()

        async def save(rows, **flags):
            return await http.put(URL, headers=owner, json={
                "revision": view["revision"], "rows": rows, "acknowledge_context": True, **flags})

        assert (await save([claude_row()])).status_code == 422               # the cloud was not accepted
        assert (await save([claude_row(host="other.example")], acknowledge_cloud=True)).status_code == 422
        free = {"provider": "openrouter", "model": "vendor/model:free", "host": "openrouter.ai"}
        asked = await save([free], acknowledge_cloud=True)
        assert asked.status_code == 409 and asked.json()["needs"] == ["acknowledge_training"]
        assert read_local_fallbacks() == [] and hub.sent == []
        saved = await save([claude_row(), local_row()], acknowledge_cloud=True)
        assert saved.status_code == 200, saved.text
        assert saved.json()["rows"] == read_local_fallbacks() == [claude_row(), local_row()]
        assert (await save([], )).status_code == 409                          # a stale review
        listed = await http.get(URL, params={"include_models": True}, headers=owner)
        offered = {row["provider"]: row for row in listed.json()["cloud"]}
        assert offered["anthropic"]["host"] == CLAUDE_HOST and "synthetic" not in listed.text
        # Removing or reordering what is already accepted asks nothing again.
        view = saved.json()
        assert (await save([local_row(), claude_row()], acknowledge_cloud=False)).status_code == 200
