"""H374: what a turn costs, which rows fit it and who joins the answers, once several models served it.

The rig is the one of ``test_h374_provider_chain``: the real app and orchestrator over in-process
providers. The spend tests put the real cost ledger back.
"""
import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from agents.core import cost_tracker, settings_db
from agents.core.agent_runtime import _specs_tokens
from agents.core.llm import effective_window
from agents.core.llm.base import OllamaBackend
from agents.core.llm.responses import ResponsesBackend
from agents.core.llm.tool_protocol import ToolSpec
from agents.core.turn_usage import turn_usage_scope
from tests import test_h374_provider_chain as chain
from tests.test_h374_provider_chain import (
    CLAUDE,
    GEMINI,
    HAIKU,
    OLLAMA,
    claude_reply,
    claude_row,
    claude_stream,
    gemini_reply,
    gemini_row,
    local_reply,
    local_row,
    notices,
    order,
)

hub, booted = chain.hub, chain.booted
RECORD, REPORT = cost_tracker.record, cost_tracker.daily_report
#: 1M input and 100k output tokens of claude-sonnet-4-6 at $3 and $15 per million.
CLAUDE_ROUND_USD = 4.5


@pytest.fixture
def ledger(hub, monkeypatch):
    """The real daily ledger, without a cap."""
    monkeypatch.setattr(cost_tracker, "record", RECORD)
    monkeypatch.setattr(cost_tracker, "daily_report", REPORT)
    cost_tracker.reset()

    def rows():
        report = cost_tracker.daily_report()
        return report["today_usd"], {row["model"]: row for row in report["rows"]}

    yield rows
    cost_tracker.reset()


def paid_call(name="stamp", usage=(1_000_000, 100_000)):
    return httpx.Response(200, json={
        "content": [{"type": "tool_use", "id": "call-1", "name": name, "input": {}}], "stop_reason": "tool_use",
        "usage": counted(*usage)})


def paid_text(stream=False):
    """A plain reply that costs CLAUDE_ROUND_USD."""
    if not stream:
        return httpx.Response(200, json={"content": [{"type": "text", "text": "paid answer"}],
                                         "stop_reason": "end_turn", "usage": counted(1_000_000, 100_000)})
    return claude_stream(
        {"type": "message_start", "message": {"usage": counted(1_000_000, 0)}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "paid answer"}},
        {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 100_000}},
        {"type": "message_stop"})


def counted(inputs, outputs):
    return {"input_tokens": inputs, "output_tokens": outputs,
            "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}


def gemini_counted(text="gemini answer", stream=False):
    body = {"candidates": [{"content": {"role": "model", "parts": [{"text": text}]}, "finishReason": "STOP"}],
            "usageMetadata": {"promptTokenCount": 12, "candidatesTokenCount": 4, "thoughtsTokenCount": 0,
                              "toolUsePromptTokenCount": 0, "totalTokenCount": 16}}
    return httpx.Response(200, text=f"data: {json.dumps(body)}\n\n") if stream else httpx.Response(200, json=body)


def runtime_tokens(functions):
    """What the tool loop counts these definitions as."""
    return _specs_tokens([ToolSpec(row["name"], row["description"], row["parameters"]) for row in functions])


def local_only(hub):
    hub.orch.llm_router._claude_available = hub.orch.llm_router._cloud_available = False


# ── the bill ─────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("path", ["/chat", "/chat/stream"])
async def test_paid_rounds_count_against_the_daily_cap_when_a_local_model_finishes_the_turn(hub, ledger, path):
    effect = []
    hub.tools(effect)
    order(local_row())
    hub.answers = {"anthropic": lambda row: httpx.Response(529) if effect else paid_call(),
                   "lm-studio": lambda row: local_reply(stream=row.stream)}
    payload = await hub.ask(path=path)
    assert payload["said"] == "local answer" and effect == ["stamp"]
    spent, rows = ledger()
    assert spent == pytest.approx(CLAUDE_ROUND_USD)
    assert (rows[CLAUDE]["input_tokens"], rows[CLAUDE]["output_tokens"]) == (1_000_000, 100_000)
    assert rows[CLAUDE]["provider_usage_calls"] == 1 and rows[CLAUDE]["locality"] == "cloud"
    # The local model is counted for its own work only.
    assert rows["backup"]["locality"] == "local" and rows["backup"]["input_tokens"] < 100_000

    settings_db.put_category("llm", {"daily_cost_cap_usd": 1})
    hub.sent.clear()
    payload = await hub.ask(path=path)
    assert "anthropic" not in dict(hub.wires())
    assert "The daily cloud limit was reached" in notices(payload)


@pytest.mark.parametrize("path", ["/chat", "/chat/stream"])
async def test_the_turn_that_crosses_the_daily_cap_is_billed_and_the_next_one_is_held(hub, ledger, path):
    """The router answers "over the cap" as soon as the open turn's own cost is known; that turn was still paid."""
    settings_db.put_category("llm", {"daily_cost_cap_usd": 1})
    hub.answers = {"anthropic": lambda row: paid_text(stream=row.stream),
                   "lm-studio": lambda row: local_reply(stream=row.stream)}
    assert (await hub.ask(path=path))["said"] == "paid answer"
    spent, rows = ledger()
    assert spent == pytest.approx(CLAUDE_ROUND_USD)
    assert rows[CLAUDE]["locality"] == "cloud" and rows[CLAUDE]["cost_usd"] == pytest.approx(CLAUDE_ROUND_USD)
    assert hub.orch.run_history.list("steve")[0]["route"] == "claude"
    hub.sent.clear()
    assert (await hub.ask(path=path))["said"] == "local answer"
    assert "anthropic" not in dict(hub.wires())


async def test_each_cloud_model_of_a_turn_is_priced_at_its_own_rate(hub, ledger):
    effect = []
    hub.tools(effect)
    order(claude_row(), gemini_row())

    def claude(row):
        if row.model == HAIKU:
            return httpx.Response(529)          # refused, so nothing is billed for it
        return httpx.Response(529) if effect else paid_call()

    hub.answers = {"anthropic": claude, "gemini": lambda row: gemini_counted(stream=row.stream)}
    assert (await hub.ask())["said"] == "gemini answer"
    spent, rows = ledger()
    assert set(rows) == {CLAUDE, GEMINI}
    assert rows[CLAUDE]["cost_usd"] == pytest.approx(CLAUDE_ROUND_USD)
    assert (rows[GEMINI]["input_tokens"], rows[GEMINI]["output_tokens"]) == (12, 4)
    assert rows[GEMINI]["provider_usage_calls"] == 1
    assert spent == pytest.approx(CLAUDE_ROUND_USD, abs=0.001)


async def test_a_paid_round_without_reported_usage_is_estimated_not_dropped(hub, ledger):
    effect = []
    hub.tools(effect)
    order(local_row())
    silent = httpx.Response(200, json={"content": [
        {"type": "tool_use", "id": "call-1", "name": "stamp", "input": {}}], "stop_reason": "tool_use"})
    hub.answers = {"anthropic": lambda row: httpx.Response(529) if effect else silent,
                   "lm-studio": lambda row: local_reply(stream=row.stream)}
    assert (await hub.ask())["said"] == "local answer"
    spent, rows = ledger()
    assert spent > 0 and rows[CLAUDE]["estimated_calls"] == 1 and rows[CLAUDE]["output_tokens"] > 0


async def test_a_paid_fallback_round_is_billed_when_the_turn_then_runs_out_of_time(hub, ledger, monkeypatch):
    hub.tools([])
    local_only(hub)
    order(claude_row(CLAUDE))

    async def hang(args):
        await asyncio.sleep(30)

    hub.orch.agents["steve"].tool_runtime._server.register_tool(
        "hang", hang, description="Wait.", input_schema={"type": "object"})
    monkeypatch.setattr(hub.orch, "_agent_call_timeout", lambda **kw: (2.0, "flat"))
    hub.answers = {"lm-studio": 503, "anthropic": lambda row: paid_call("hang")}
    await hub.ask()
    # H416: the tool gets a share of the time, so the model is asked once more to finish; both paid rounds are billed.
    assert hub.wires() == [("lm-studio", "first"), ("anthropic", CLAUDE), ("anthropic", CLAUDE)]
    assert "near its limit" in str(hub.sent[-1].body["messages"])
    assert ledger()[0] == pytest.approx(2 * CLAUDE_ROUND_USD)


async def test_a_streamed_turn_that_is_refused_midway_still_bills_the_paid_rounds(hub, ledger):
    """The list is cleared while a paid fallback works, so its next request is refused."""
    effect = []
    hub.tools(effect)
    local_only(hub)
    order(claude_row(CLAUDE))

    def paid_then_cleared(row):
        order()
        return paid_call()

    hub.answers = {"lm-studio": 503, "anthropic": paid_then_cleared}
    await hub.ask(path="/chat/stream")
    assert effect == [] and hub.wires() == [("lm-studio", "first"), ("anthropic", CLAUDE)]
    assert ledger()[0] == pytest.approx(CLAUDE_ROUND_USD)


async def test_a_handoff_keeps_the_bill_of_the_agent_that_handed_over(hub, ledger):
    big = {"content": [{"type": "text", "text": "[handoff:veronica]"}], "stop_reason": "end_turn",
           "usage": counted(1_000_000, 100_000)}
    hub.answers = {"anthropic": lambda row: httpx.Response(200, json=big),
                   "lm-studio": lambda row: local_reply("It is four.", stream=row.stream)}
    assert (await ask_telegram(hub, ASK))["said"] == "It is four."
    spent, rows = ledger()
    assert set(rows) == {CLAUDE, "first"} and rows[CLAUDE]["provider_usage_calls"] == 1
    assert spent == pytest.approx(CLAUDE_ROUND_USD)


# ── which rows fit ───────────────────────────────────────────────────────────────


def responses_primary(hub, monkeypatch, answer):
    def openai(request):
        body = json.loads(request.content)
        hub.sent.append(SimpleNamespace(provider="openai-responses", model=body["model"], body=body))
        return answer()

    backend = ResponsesBackend("synthetic", transport=httpx.MockTransport(openai))
    router = hub.orch.llm_router
    for name, value in (("_compatible_backend", backend), ("_compatible_provider_id", "openai-responses"),
                        ("_compatible_model", "gpt-4.1"), ("_claude_available", False)):
        monkeypatch.setattr(router, name, value, raising=False)
    return backend


@pytest.mark.parametrize("last", ["claude", "small", "ollama"])
async def test_a_first_model_with_a_large_window_leaves_ordinary_rows_usable_on_a_tool_turn(hub, monkeypatch, last):
    """``llm.max_tokens`` is automatic: each model's reply room comes from its own window."""
    hub.tools([])
    settings_db.put_category("llm", {"max_tokens": 0})
    backend = responses_primary(hub, monkeypatch, lambda: httpx.Response(529))
    row = {"claude": claude_row(), "small": local_row("gemma-4-12b"),
           "ollama": local_row("qwen3:32b", "ollama", OLLAMA)}[last]
    monkeypatch.setitem(hub.clients[3]._context_windows, "qwen3:32b", 32768)
    order(row)
    hub.answers = {
        "anthropic": lambda row: claude_reply("continued"),
        "lm-studio": lambda row: local_reply("continued", stream=row.stream),
        "ollama": lambda row: httpx.Response(200, json={
            "message": {"content": "continued"}, "done": True, "done_reason": "stop"})}
    try:
        payload = await hub.ask()
    finally:
        await backend.aclose()
    assert payload["said"] == "continued", payload
    wire = row["model"] + ":local" * (last == "ollama")
    assert hub.wires() == [("openai-responses", "gpt-4.1"), (row["provider"], wire)]
    # Claude gets the limit it would get as the first model, not a share of another window.
    if last == "claude":
        assert hub.sent[-1].body["max_tokens"] <= 64_000


@pytest.mark.parametrize("with_tools", [True, False])
async def test_a_reply_limit_larger_than_a_row_can_give_is_lowered_for_that_row(hub, monkeypatch, with_tools):
    settings_db.put_category("llm", {"max_tokens": 32000})
    if with_tools:
        hub.tools([])
    monkeypatch.setitem(hub.clients[3]._context_windows, "qwen3:32b", 32768)
    order(local_row("qwen3:32b", "ollama", OLLAMA))
    hub.answers = {"anthropic": 529, "ollama": lambda row: httpx.Response(200, json={
        "message": {"content": "continued"}, "response": "continued", "done": True, "done_reason": "stop"})}
    payload = await hub.ask()
    assert payload["said"] == "continued", payload
    assert hub.sent[0].body["max_tokens"] == 32000
    assert hub.sent[-1].body["options"]["num_predict"] == 8192


async def test_a_smaller_model_gets_the_tool_offer_its_own_window_allows(hub, monkeypatch):
    """A first model with room for every MCP tool must not make a smaller one look full."""
    hub.tools([])
    rpc = hub.orch.agents["steve"].tool_runtime._server

    async def noop(args):
        return {}

    for index in range(12):
        rpc.register_tool(f"mcp__shop__tool_{index}", noop, description="word " * 200,
                          input_schema={"type": "object"})
    runtime = hub.orch.agents["steve"].tool_runtime
    monkeypatch.setattr(runtime, "_tool_search", lambda: {
        "tool_search": "auto", "tool_search_threshold_pct": 5, "tool_search_max_tokens": 4000})
    monkeypatch.setattr(OllamaBackend, "context_window", lambda self, model: 8192, raising=False)
    order(local_row("qwen3:8b", "ollama", OLLAMA))
    hub.answers = {"anthropic": 529, "ollama": lambda row: httpx.Response(200, json={
        "message": {"content": "continued"}, "done": True, "done_reason": "stop"})}
    payload = await hub.ask()
    assert payload["said"] == "continued", payload
    first = {tool["name"] for tool in hub.sent[0].body["tools"]}
    then = {tool["function"]["name"] for tool in hub.sent[-1].body["tools"]}
    assert "mcp__shop__tool_0" in first and "mcp__shop__tool_0" not in then
    assert "tool_search" in then and "stamp" in then


async def test_a_fallback_model_is_sent_the_tools_its_loaded_size_has_room_for(hub, monkeypatch):
    """Its server reports no window, but said it loaded the model with 8K; the family has 32K (H664)."""
    hub.tools([])
    runtime = hub.orch.agents["steve"].tool_runtime

    async def noop(args):
        return {}

    for index in range(25):
        runtime._server.register_tool(f"extra_{index}", noop, description="word " * 200,
                                      input_schema={"type": "object"})
    monkeypatch.setattr(runtime, "_tool_search", lambda: {"mode": "auto"})
    monkeypatch.setattr(effective_window, "_loaded", {})
    monkeypatch.setattr(effective_window, "_asked", {})
    effective_window.declare_loaded(OLLAMA, {"qwen3:8b": 8192})
    order(local_row("qwen3:8b", "ollama", OLLAMA))
    hub.answers = {"anthropic": 529, "ollama": lambda row: httpx.Response(200, json={
        "message": {"content": "continued"}, "done": True, "done_reason": "stop"})}
    payload = await hub.ask()
    assert payload["said"] == "continued", payload
    first = {tool["name"] for tool in hub.sent[0].body["tools"]}
    then = {tool["function"]["name"]: tool["function"] for tool in hub.sent[-1].body["tools"]}
    extra = {f"extra_{index}" for index in range(25)}
    assert extra <= first and "tool_search" in then
    assert runtime_tokens(then.values()) <= (8192 * 3 // 4 - 8192 // 4) * 3 // 4
    assert all(name in then["tool_search"]["description"] for name in extra - set(then))


# ── joining the answers ──────────────────────────────────────────────────────────

ASK = "Steve, what is two plus two?"


def split_local(hub, merged="joined answer"):
    """LM Studio's own model is down; the backup row can still join answers."""
    return lambda row: httpx.Response(503) if row.model == "first" else local_reply(merged, stream=row.stream)


@pytest.mark.parametrize("path", ["/chat", "/chat/stream"])
async def test_the_answer_of_a_fallback_model_survives_when_the_merge_model_is_down(hub, path):
    """Nobody picked an agent, so Jarvis restates the specialist's answer in a second call."""
    local_only(hub)
    order(gemini_row(), local_row())
    hub.answers = {"lm-studio": split_local(hub), "gemini": lambda row: gemini_reply("four", stream=row.stream)}
    payload = await hub.ask("jarvis", path, message=ASK)
    if path == "/chat":
        assert payload["said"] == "joined answer"
        # The model that was down a moment ago rests (H606), so joining starts with the next one.
        assert hub.wires() == [("lm-studio", "first"), ("gemini", GEMINI), ("lm-studio", "backup")]
        # A web chat approved the message for the cloud, not other agents' answers.
        assert f"gemini/{GEMINI}: a web chat joins answers on this computer only" in notices(payload)
        assert "four" in json.dumps(hub.sent[-1].body)
    else:
        assert payload["said"] in ("four", "joined answer")

    # Without a usable row the answers are shown as they are, and the owner is told.
    hub.sent.clear()
    order(gemini_row())
    payload = await hub.ask("jarvis", path, message=ASK)
    assert "four" in payload["said"] and "couldn't answer" not in payload["said"]


async def test_several_paid_answers_are_not_lost_when_they_cannot_be_joined(hub):
    local_only(hub)
    order(gemini_row())
    hub.answers = {"lm-studio": 503, "gemini": lambda row: gemini_reply(f"part {len(hub.sent)}", stream=row.stream)}
    payload = await hub.ask("jarvis", "/chat/stream",
                            message="Plan the budget and write code for the invoice")
    answers = [index for index, wire in enumerate(hub.wires(), 1) if wire[0] == "gemini"]
    assert len(answers) > 1 and hub.wires()[-1] == ("lm-studio", "first")
    assert all(f"part {index}" in payload["said"] for index in answers), payload
    assert "each answer is shown as it was given" in notices(payload)


async def test_every_answer_of_a_streamed_multi_agent_turn_is_billed_once_from_its_own_counts(
        hub, ledger, monkeypatch):
    """Also the agent that streamed; a merge that was refused before it was sent costs nothing."""
    def claude(row):
        body = {"content": [{"type": "text", "text": "a part"}], "stop_reason": "end_turn",
                "usage": counted(1000, 100)}
        if not row.stream:
            return httpx.Response(200, json=body)
        events = [{"type": "message_start", "message": {"usage": counted(1000, 1)}},
                  {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "a part"}},
                  {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 100}},
                  {"type": "message_stop"}]
        return httpx.Response(200, text="".join(f"data: {json.dumps(event)}\n\n" for event in events))

    router = hub.orch.llm_router
    monkeypatch.setattr(router, "_select_backend_inner", lambda *_: (router._claude_backend, CLAUDE, "claude"))
    order(gemini_row())
    hub.answers = {"anthropic": claude}
    await hub.ask("jarvis", "/chat/stream", message="Plan the budget and write code for the invoice")
    sent = len(hub.wires())
    _, rows = ledger()
    assert sent > 1 and set(rows) == {CLAUDE}
    assert rows[CLAUDE]["calls"] == rows[CLAUDE]["provider_usage_calls"] == sent
    assert (rows[CLAUDE]["input_tokens"], rows[CLAUDE]["output_tokens"]) == (1000 * sent, 100 * sent)


async def test_a_paid_round_of_the_streaming_agent_is_billed_when_other_agents_answer_too(hub, ledger, monkeypatch):
    effect = []
    hub.tools(effect)
    router = hub.orch.llm_router
    monkeypatch.setattr(router, "_select_backend_inner", lambda *_: (router._claude_backend, CLAUDE, "claude"))
    order(local_row())
    hub.answers = {"anthropic": lambda row: httpx.Response(529) if effect else paid_call(),
                   "lm-studio": lambda row: local_reply(stream=row.stream)}
    await hub.ask("jarvis", "/chat/stream", message="Plan the budget and write code for the invoice")
    assert effect == ["stamp"] and hub.wires().count(("lm-studio", "backup")) > 1
    assert ledger()[0] == pytest.approx(CLAUDE_ROUND_USD)


async def ask_telegram(hub, text, channel="telegram", **extra):
    from agents.core.commands import Principal
    from agents.core.orchestrator import bind_turn_principal, reset_turn_principal
    from agents.core.turn_notices import open_turn_notices, reset_turn_notices

    seen, token = open_turn_notices()
    principal = bind_turn_principal(Principal(channel=channel, sender="owner", admin=True))
    try:
        said = await hub.orch.handle_input(text, channel=channel, session_id=hub.sid, **extra)
    finally:
        reset_turn_principal(principal)
        reset_turn_notices(token)
    return {"said": said, "notices": list(seen)}


async def test_a_telegram_merge_moves_down_the_list_and_its_cost_is_counted(hub, ledger):
    local_only(hub)
    order(gemini_row(), claude_row(CLAUDE))
    replies = iter([gemini_reply("four"), httpx.Response(529)])
    big = {"content": [{"type": "text", "text": "It is four."}], "stop_reason": "end_turn",
           "usage": counted(1_000_000, 100_000)}
    hub.answers = {"lm-studio": 503, "gemini": lambda row: next(replies),
                   "anthropic": lambda row: httpx.Response(200, json=big)}
    payload = await ask_telegram(hub, ASK)
    assert payload["said"] == "It is four."
    assert hub.wires() == [("lm-studio", "first"), ("gemini", GEMINI), ("gemini", GEMINI), ("anthropic", CLAUDE)]
    spent, rows = ledger()
    assert rows[CLAUDE]["cost_usd"] == pytest.approx(CLAUDE_ROUND_USD)
    assert rows[GEMINI]["calls"] == 1 and spent == pytest.approx(CLAUDE_ROUND_USD, abs=0.001)
    audit = [row.content_preview for row in hub.orch.audit.query(limit=20)
             if row.action_taken == "model_fallback_answered"]
    assert any(f"anthropic/{CLAUDE}" in line for line in audit)


async def test_an_answer_a_local_model_gave_is_not_joined_by_a_cloud_row(hub):
    local_only(hub)
    order(local_row(), gemini_row())
    down = []

    def local(row):
        if row.model == "first" or down:
            return httpx.Response(503)
        down.append(1)
        return local_reply("PRIVATE_LOCAL_ANSWER")

    hub.answers = {"lm-studio": local, "gemini": 200}
    payload = await ask_telegram(hub, ASK)
    assert {provider for provider, _ in hub.wires()} == {"lm-studio"}
    assert "PRIVATE_LOCAL_ANSWER" in payload["said"]
    assert "a local model already worked on this turn" in notices(payload)


async def test_a_strictly_local_answer_is_joined_on_this_machine_or_shown_as_it_is(hub):
    local_only(hub)
    order(gemini_row(), claude_row())
    hub.answers = {"lm-studio": 503, "gemini": 200, "anthropic": 200}
    said = await hub.orch.agents["jarvis"].synthesize({"frigga": "PRIVATE_HOUSE_ANSWER"}, None)
    assert {provider for provider, _ in hub.wires()} == {"lm-studio"}
    assert "PRIVATE_HOUSE_ANSWER" in said


async def test_a_merge_with_no_usable_answer_still_reports_the_failure(hub):
    local_only(hub)
    order(gemini_row())
    hub.answers = {"lm-studio": 503, "gemini": 529}
    payload = await hub.ask("jarvis", message=ASK)
    assert "[steve]" not in payload["said"] and "couldn't answer" in payload["said"]
    assert "each answer is shown" not in notices(payload)


# ── turns inside a turn, and turns that end early ────────────────────────────────


def is_child(row):
    return "CHILDGOAL" in json.dumps(row.body) and "two plus two" not in json.dumps(row.body)


def delegation(hub, monkeypatch):
    """The production ``delegate_task`` tool; *steve* hands a goal to a sub-agent of the same id."""
    from agents.core.autonomy_coordinator import make_subagent_runner
    from agents.core.delegate_tool import register_delegate_tool
    from agents.core.orchestrator import current_principal
    from agents.core.subagents import SubAgentManager

    orch, offered = hub.orch, frozenset({"stamp", "delegate_task"})
    manager = SubAgentManager(runner=make_subagent_runner(orch), tool_registry=lambda agent="": tuple(offered))
    assert register_delegate_tool(
        orch.agents["steve"].tool_runtime._server, manager=lambda: manager, principal=current_principal,
        settings=lambda key, default=None: True if key == "llm.delegate_task" else default,
        offer=lambda: offered, mode=lambda agent: "auto", agents=lambda: orch.agents)


DELEGATE = {"name": "delegate_task", "input": {"tasks": [{"goal": "CHILDGOAL list the build steps"}]}}


@pytest.mark.parametrize("path", ["/chat", "/chat/stream"])
async def test_a_sub_agent_on_the_fallback_list_leaves_the_bill_of_its_parent_alone(hub, ledger, monkeypatch, path):
    """The sub-agent has the id of the agent that delegates; its local model fails and a row answers."""
    hub.tools([])
    delegation(hub, monkeypatch)
    router = hub.orch.llm_router
    monkeypatch.setattr(router, "_select_backend_inner", lambda agent, text: (
        (router._backend, "first", "local") if "CHILDGOAL" in text else (router._claude_backend, CLAUDE, "claude")))
    order(local_row())

    def claude(row):
        content, stop = [{"type": "tool_use", "id": "d1", **DELEGATE}], "tool_use"
        if "tool_result" in json.dumps(row.body):
            content, stop = [{"type": "text", "text": "parent done"}], "end_turn"
        return httpx.Response(200, json={"content": content, "stop_reason": stop, "usage": counted(500_000, 50_000)})

    hub.answers = {"anthropic": claude, "lm-studio": lambda row: (
        httpx.Response(503) if row.model == "first" else local_reply(stream=row.stream))}
    payload = await hub.ask(path=path)
    assert payload["said"] == "parent done"
    assert hub.wires() == [("anthropic", CLAUDE), ("lm-studio", "first"), ("lm-studio", "backup"),
                           ("anthropic", CLAUDE)]
    spent, rows = ledger()
    assert spent == pytest.approx(CLAUDE_ROUND_USD)
    assert (rows[CLAUDE]["calls"], rows[CLAUDE]["input_tokens"], rows[CLAUDE]["provider_usage_calls"]) == (
        1, 1_000_000, 1)
    # Claude answered the parent, so only the sub-agent's own turn is on record as a fallback.
    audit = [row.content_preview for row in hub.orch.audit.query(limit=20) if "model_fallback" in row.action_taken]
    assert audit == ["steve: lm-studio/backup after lm-studio/first (HTTP 503)"]


@pytest.fixture
def no_rests(monkeypatch):
    """A model that failed is asked again at once: which one answers is not the question here (test_h606)."""
    monkeypatch.setattr("agents.core.llm.local_fallback.note", lambda *_args: None)


async def test_what_a_sub_agent_spent_is_counted_once_and_already_while_its_parent_works(hub, ledger, monkeypatch, no_rests):
    from agents.core.llm import cloud_spend

    hub.tools([])
    delegation(hub, monkeypatch)
    local_only(hub)
    order(claude_row(CLAUDE))
    settings_db.put_category("llm", {"daily_cost_cap_usd": 6})
    held = []

    def local(row):
        if is_child(row):
            return httpx.Response(503)
        if len(hub.sent) > 1:
            held.append((ledger()[0], cloud_spend.blocked(hub.orch.llm_router)))
            return local_reply("parent done", stream=row.stream)
        call = {"id": "d1", "type": "function", "function": {
            "name": "delegate_task", "arguments": json.dumps(DELEGATE["input"])}}
        return httpx.Response(200, json={"choices": [{"message": {"content": "", "tool_calls": [call]},
                                                      "finish_reason": "tool_calls"}]})

    hub.answers = {"lm-studio": local, "anthropic": lambda row: big_reply()}
    # The owner's voice turn: a web chat approves its own message for the cloud, not a sub-agent's goal.
    # A receipt is open around it, as it is around every chat reply.
    with turn_usage_scope() as receipt:
        said = await ask_telegram(hub, "What is two plus two?", channel="voice", agent_override="steve")
        assert receipt.snapshot()["api_calls"] == 4   # the sub-agent's calls stay on the turn's receipt
    assert said["said"] == "parent done"
    # $4.50 of a $6 cap: neither missing nor counted twice.
    assert held == [(pytest.approx(CLAUDE_ROUND_USD), "")]
    assert ledger()[0] == pytest.approx(CLAUDE_ROUND_USD)

    # The same from a web chat stays on this machine, and the owner reads why.
    hub.sent.clear()
    payload = await hub.ask()
    assert payload["said"] == "parent done" and {provider for provider, _ in hub.wires()} == {"lm-studio"}
    assert f"Skipped anthropic/{CLAUDE}" in notices(payload), payload["notices"]


def big_reply(text="PAID"):
    return httpx.Response(200, json={"content": [{"type": "text", "text": text}], "stop_reason": "end_turn",
                                     "usage": counted(1_000_000, 100_000)})


@pytest.mark.parametrize("primary", ["local", "cloud"])
async def test_a_background_completion_is_billed_and_stopped_by_the_daily_cap(hub, ledger, primary):
    """Autonomy jobs, reflection, kanban workers and summaries go through ``process``."""
    settings_db.put_category("llm", {"daily_cost_cap_usd": 1})
    if primary == "local":
        local_only(hub)
        order(claude_row(CLAUDE))
    hub.answers = {"lm-studio": 503, "anthropic": lambda row: big_reply()}
    said = [await hub.orch.process("Summarise my day", agent="steve", channel="autonomy") for _ in range(3)]
    assert said[0] == "PAID" and "PAID" not in said[1:]
    assert [wire for wire in hub.wires() if wire[0] == "anthropic"] == [("anthropic", CLAUDE)]
    spent, rows = ledger()
    assert spent == pytest.approx(CLAUDE_ROUND_USD) and rows[CLAUDE]["calls"] == 1


async def test_a_background_completion_is_held_by_the_cap_between_its_own_rounds(hub, ledger):
    effect = []
    hub.tools(effect)
    local_only(hub)
    order(claude_row(CLAUDE))
    settings_db.put_category("llm", {"daily_cost_cap_usd": 1})
    hub.answers = {"lm-studio": 503, "anthropic": lambda row: paid_call()}
    await hub.orch.process("Summarise my day", agent="steve", channel="autonomy")
    assert hub.wires() == [("lm-studio", "first"), ("anthropic", CLAUDE)]
    assert ledger()[0] == pytest.approx(CLAUDE_ROUND_USD)


async def test_a_free_or_refused_background_completion_writes_no_cost_row(hub, ledger):
    hub.answers = {"lm-studio": lambda row: local_reply(), "anthropic": 529}
    assert "local answer" not in await hub.orch.process("Summarise my day", agent="steve")
    local_only(hub)
    assert await hub.orch.process("Summarise my day", agent="steve") == "local answer"
    assert hub.wires() == [("anthropic", CLAUDE)] * 3 + [("lm-studio", "first")] and ledger() == (0, {})


async def test_an_agent_that_hands_over_to_itself_is_billed_for_both_of_its_answers(hub, ledger, no_rests):
    effect = []
    hub.tools(effect)
    order(local_row())
    paid = iter([paid_call(), httpx.Response(529), big_reply("It is four.")])
    hub.answers = {"anthropic": lambda row: next(paid),
                   "lm-studio": lambda row: local_reply(
                       "[handoff:steve]" if len(hub.sent) == 3 else "It is four.", stream=row.stream)}
    assert (await ask_telegram(hub, ASK))["said"] == "It is four."
    spent, rows = ledger()
    assert rows[CLAUDE]["calls"] == 2 and "backup" in rows
    assert spent == pytest.approx(2 * CLAUDE_ROUND_USD)


@pytest.mark.parametrize("where", ["turn", "background", "merge"])
async def test_a_turn_that_is_cancelled_still_bills_the_paid_rounds(hub, ledger, monkeypatch, where):
    waiting = asyncio.Event()

    async def hang(row_or_args):
        waiting.set()
        await asyncio.sleep(30)

    if where == "merge":
        monkeypatch.setattr(hub.orch.llm_router, "_claude_available", True)
        hub.answers = {"anthropic": lambda row: big_reply("four"), "lm-studio": hang}
        turn = ask_telegram(hub, ASK)
    else:
        hub.tools([])
        hub.orch.agents["steve"].tool_runtime._server.register_tool(
            "hang", hang, description="Wait.", input_schema={"type": "object"})
        hub.answers = {"anthropic": lambda row: paid_call("hang")}
        turn = hub.telegram() if where == "turn" else hub.orch.process("Summarise my day", agent="steve")
    task = asyncio.create_task(turn)
    await asyncio.wait_for(waiting.wait(), 10)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert ledger()[0] == pytest.approx(CLAUDE_ROUND_USD)


# ── the choices and prices set elsewhere ─────────────────────────────────────────


@pytest.mark.parametrize("path", ["/chat", "/chat/stream"])
async def test_what_the_pages_say_a_turn_cost_is_the_sum_of_its_models(hub, ledger, path):
    """The paid round of the first model is in the run history and the trace, not only in the ledger."""
    effect = []
    hub.tools(effect)
    order(local_row())
    hub.answers = {"anthropic": lambda row: httpx.Response(529) if effect else paid_call(),
                   "lm-studio": lambda row: local_reply(stream=row.stream)}
    shown, trace = [], hub.orch._update_cognition

    def seen(*args, **kwargs):
        from agents.core.cognition_trace import _turn_cost

        shown.append(_turn_cost(hub.orch, "steve", "", ""))
        return trace(*args, **kwargs)

    hub.orch._update_cognition = seen
    await hub.ask(path=path)
    assert ledger()[0] == pytest.approx(CLAUDE_ROUND_USD)
    assert shown[0]["cost"] == pytest.approx(CLAUDE_ROUND_USD) and shown[0]["tokens_in"] > 1_000_000
    assert (shown[0]["model"], shown[0]["locality"], shown[0]["unpriced_calls"]) == ("backup", "local", 0)
    run = hub.orch.run_history.list("steve")[0]
    assert run["cost"] == pytest.approx(CLAUDE_ROUND_USD) and run["priced"] is True


@pytest.fixture
def choices(tmp_path):
    from agents.core import session_runtime

    path = tmp_path / "runtime_choices.json"

    def use(text=None):
        if text is not None:
            path.write_text(text, encoding="utf-8")
        store = session_runtime.RuntimeChoiceStore(path)
        session_runtime.use_store(store)
        return store

    yield use
    session_runtime.use_store(None)


async def test_a_damaged_choice_file_keeps_cloud_rows_out_of_the_list(hub, choices):
    choices('{"sessions": {')
    local_only(hub)
    order(claude_row(), local_row())
    hub.answers = {"lm-studio": lambda row: httpx.Response(503) if row.model == "first" else local_reply(),
                   "anthropic": 200}
    payload = await hub.ask()
    assert payload["said"] == "local answer"
    assert hub.wires() == [("lm-studio", "first"), ("lm-studio", "backup")]
    assert "the saved model choices cannot be read" in notices(payload)


async def test_a_model_chosen_for_the_conversation_is_not_replaced_by_the_list(hub, choices):
    store = choices()
    local_only(hub)
    order(gemini_row(), local_row())
    hub.answers = {"lm-studio": 503, "gemini": 200}
    store.update("session", hub.sid, model={"provider": "lm-studio", "model": "first"})
    await hub.ask()
    assert set(hub.wires()) == {("lm-studio", "first")}
