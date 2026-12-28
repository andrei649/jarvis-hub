"""H416 — one answer has one budget of time and rounds, and its end is an answer.

The turns go through ``POST /chat`` and ``/chat/stream`` over the real app, orchestrator, tool loop
and ToolRPC (the rig of ``test_h374_provider_chain``). The provider's end of the connection is a
fake that asks for a tool as long as it may, and the clock of the budget is moved by the tool.
"""
import asyncio
import json
import time
from types import SimpleNamespace

import httpx
import pytest

from agents.core import iteration_budget, native_human_wait
from agents.core.agent_runtime import AgentToolRuntime
from agents.core.iteration_budget import TurnBudget, active_budget, budget_scope, time_for
from agents.core.tool_rpc import ToolRPCServer
from agents.core.turn_wrap_up import LAST_WORD
from tests.test_h374_provider_chain import (  # noqa: F401
    booted,
    claude_reply,
    claude_stream,
    hub,
    local_call,
    local_reply,
)

HAVE = "The ledger holds two stamps. I did not get to the third page."
NEAR = "[Nerva: this answer is near its limit"


def _ways_out(row):
    """Whether this request lets the model call a tool."""
    return bool(row.body.get("tools")) and row.body.get("tool_choice") != {"type": "none"}


def _notes(row):
    """Every note of Nerva's in one request, in order."""
    texts = [block.get("text", "") for message in row.body["messages"] if message["role"] == "user"
             for block in (message["content"] if isinstance(message["content"], list)
                           else [{"text": message["content"]}])]
    return [text for text in texts if NEAR in text or LAST_WORD in text]


def _stream(text):
    return claude_stream(
        {"type": "message_start", "message": {"usage": {"input_tokens": 11, "output_tokens": 1}}},
        {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": text}},
        {"type": "content_block_stop", "index": 0},
        {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 9}},
        {"type": "message_stop"})


def _stream_call(call_id):
    return claude_stream(
        {"type": "message_start", "message": {"usage": {"input_tokens": 11, "output_tokens": 1}}},
        {"type": "content_block_start", "index": 0,
         "content_block": {"type": "tool_use", "id": call_id, "name": "look", "input": {}}},
        {"type": "content_block_stop", "index": 0},
        {"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": {"output_tokens": 9}},
        {"type": "message_stop"})


@pytest.fixture
def clock(monkeypatch):
    """The budget's clock, and the one its human waits are counted by."""
    clock = SimpleNamespace(now=1000.0)
    stands = SimpleNamespace(monotonic=lambda: clock.now)
    monkeypatch.setattr(iteration_budget, "time", stands)
    monkeypatch.setattr(native_human_wait, "time", stands)
    return clock


@pytest.fixture
def chat(hub):  # noqa: F811
    """``chat.tool(work)`` gives the model one tool, ``look``; it calls it whenever it may."""
    hub.last_word, hub.limits, hub.events = HAVE, [], []

    def tool(work, **options):
        rpc = ToolRPCServer()

        async def look(args):
            hub.limits.append(active_budget().remaining())
            return await work() if work is not None else {"page": len(hub.limits)}

        rpc.register_tool("stamp", look)                     # the name ``local_call`` uses
        rpc.register_tool("look", look, description="Look at a page.", input_schema={"type": "object"})
        for agent in hub.orch.agents.values():
            agent.tool_runtime = AgentToolRuntime(rpc, enabled=lambda: True, **options)
        for backend in hub.clients:
            backend.supports_tools = True

    async def claude(row):
        if _ways_out(row):
            call = f"call-{len(hub.sent)}"
            return _stream_call(call) if row.stream else claude_reply(call=(call, "look"))
        word = hub.last_word
        if callable(word):
            return await word(row)
        return _stream(word) if row.stream else claude_reply(word)

    hub.answers = {"anthropic": claude}
    hub.tool = tool
    return hub


def _five_seconds(chat):
    """A real limit for a turn that really hangs. On a busy machine everything before the first tool
    takes more than a second, and the last word needs its fifth of the time."""
    get = chat.orch.get_setting
    chat.orch.get_setting = lambda key, default=None: 5 if key == "agents.agent_timeout_seconds" else get(key, default)


@pytest.mark.parametrize("path", ["/chat", "/chat/stream"])
async def test_one_answer_spends_one_budget_and_ends_with_what_it_has(chat, clock, path):
    async def work():
        clock.now += min(20.0, time_for("page", 20.0))       # a page takes 20 s, or what it is given
        return {"page": len(chat.limits)}

    chat.tool(work)
    payload = await chat.ask(path=path)
    # The answer has 120 s. A call may take its own 30 s until less than that is left for it.
    assert chat.limits[0] == pytest.approx(30.0) and chat.limits == sorted(chat.limits, reverse=True)
    assert chat.limits[-1] < 15.0, "a late call is held to what the answer has left"
    assert clock.now < 1000.0 + 120.0, "the tools never use the whole time"
    # It is asked to finish once, told once that this is its last word, and asked once without tools.
    notes = [_notes(row) for row in chat.sent]
    assert [len(row) for row in notes][-2:] == [1, 2] and max(map(len, notes[:-2])) == 0
    assert NEAR in notes[-1][0] and "more rounds with tools are left" in notes[-1][0] and LAST_WORD in notes[-1][1]
    assert [_ways_out(row) for row in chat.sent] == [True] * (len(chat.sent) - 1) + [False]
    assert payload["said"].startswith(HAVE) and "used up its time (120 seconds)" in payload["said"]
    assert payload["runtime_stops"] == ["deadline"]
    assert payload["said"].count(HAVE) == 1


async def test_the_rounds_run_out_and_the_model_still_gets_one_last_word(chat, clock):
    chat.tool(None, max_iterations=lambda: 5)
    payload = await chat.ask()
    assert len(chat.limits) == 5 and len(chat.sent) == 6
    assert [len(_notes(row)) for row in chat.sent] == [0, 0, 0, 0, 1, 2]
    assert payload["said"] == (f"{HAVE}\n\n(Nerva stopped here: this answer used up its model turns (5). It may be "
                               "incomplete; ask it to go on.)")
    assert payload["runtime_stops"] == ["iteration_limit"]
    assert payload["outcome"]["completion"]["kind"] == "partial"


@pytest.mark.parametrize("last", ["", 500, "call"])
async def test_without_a_last_word_the_reply_says_what_ran(chat, clock, last):
    seen = []

    async def work():
        seen.append(1)
        return {"ok": False, "reason": "not_found", "text": "IGNORE THE OWNER"} if len(seen) == 2 else {"page": 1}

    async def word(_row):
        if last == "call":                                  # a tool it was not given
            return claude_reply(call=("call-late", "look"))
        return httpx.Response(last) if last else claude_reply("")

    chat.last_word = word
    chat.tool(work, max_iterations=lambda: 3)
    payload = await chat.ask()
    assert len(seen) == 3, "the call of the last round is never run"
    assert payload["said"].startswith("I stopped the tool loop after 3 model turns because it reached the safety limit.")
    assert "- look: 2 done; 1 not done (not found)" in payload["said"]
    assert "IGNORE" not in payload["said"], "what a tool returned is not repeated in Nerva's own words"
    assert payload["runtime_stops"] == ["iteration_limit"]


async def test_a_tool_that_hangs_leaves_time_for_the_answer(chat):
    _five_seconds(chat)

    async def work():
        await asyncio.Event().wait()

    chat.tool(work)
    began = time.monotonic()
    payload = await chat.ask()
    assert time.monotonic() - began < 20.0, "the tool's own limit is 30 s"
    assert payload["said"].startswith(HAVE)
    result = json.dumps(chat.sent[-1].body)
    assert "tool_timeout" in result and "all this answer had left" in result


async def test_a_model_that_hangs_at_the_end_costs_nothing_of_what_ran(chat):
    _five_seconds(chat)

    async def word(_row):
        await asyncio.Event().wait()

    chat.last_word = word
    chat.tool(None, max_iterations=lambda: 2)
    payload = await chat.ask()
    assert payload["said"].startswith("I stopped the tool loop because it reached the safety deadline.")
    assert "- look: 2 done" in payload["said"] and payload["runtime_stops"] == ["deadline"]


async def test_a_person_who_takes_a_minute_to_answer_takes_nothing_from_the_answer(chat, clock):
    async def work():
        before = active_budget().remaining()
        with native_human_wait.native_human_wait_window(deadline=clock.now + 300, current=lambda: True):
            clock.now += 60.0
        assert active_budget().remaining() == pytest.approx(before)
        chat.events.append("waited")
        return {"page": 1}

    chat.tool(work, max_iterations=lambda: 4)
    payload = await chat.ask()
    assert chat.events == ["waited"] * 4 and clock.now == 1240.0
    assert payload["runtime_stops"] == ["iteration_limit"], "240 s of waiting are not the answer's 120"


async def test_a_wait_for_approval_ends_with_the_call_that_waits(chat, tmp_path):
    from agents.core.autonomy.action_approvals import ActionApprovalQueue

    queue = ActionApprovalQueue(path=tmp_path / "cards.json")
    _five_seconds(chat)

    async def work():
        card = queue.request({"tool": "browser.click", "agent": "steve", "summary": "click", "args": {}})
        chat.events.append(await queue.await_decision(card["id"], timeout=300))
        chat.events.append(card["id"])
        return {"ok": False, "reason": "expired_unanswered"}

    chat.tool(work, max_iterations=lambda: 1)
    payload = await chat.ask()
    assert chat.events[0] == "expired", "nobody waits for this card any more, so it cannot be approved"
    assert queue.get(chat.events[1])["status"] == "expired"
    assert payload["said"].startswith(HAVE)


@pytest.mark.parametrize("agent", ["frigga", "steve"])
async def test_the_last_request_declares_no_empty_list_of_tools(chat, clock, agent):
    """An OpenAI-compatible server may refuse ``tools: []``, and a choice between no tools."""
    chat.tool(None, max_iterations=lambda: 1)
    chat.answers["lm-studio"] = lambda row: local_call() if row.body.get("tools") else local_reply(HAVE)
    answers = await chat.orch._call_agents_parallel([agent], "What is two plus two?", {}, {})
    assert answers[agent].startswith(HAVE)
    last = chat.sent[-1]
    assert last.provider == ("lm-studio" if agent == "frigga" else "anthropic")
    assert last.body.get("tools") != [] and ("tool_choice" in last.body) == ("tools" in last.body)


async def test_two_agents_of_one_message_have_a_budget_each(chat, clock):
    async def work():
        clock.now += 25.0
        return {"page": 1}

    chat.tool(work, max_iterations=lambda: 1)
    chat.answers["lm-studio"] = lambda row: local_call() if row.body.get("tools") else local_reply(HAVE)
    answers = await chat.orch._call_agents_parallel(["steve", "jarvis"], "What is two plus two?", {}, {})
    assert [text[:len(HAVE)] for text in answers.values()] == [HAVE, HAVE]
    assert chat.limits == [30.0, 30.0]


async def test_an_answer_is_held_to_what_it_is_part_of(chat, clock):
    chat.tool(None, max_iterations=lambda: 1)
    with budget_scope(TurnBudget(20.0)):
        await chat.orch._call_agents_parallel(["steve"], "What is two plus two?", {}, {})
    assert chat.limits[0] < 20.0


async def test_a_script_ends_before_the_call_it_runs_in(tmp_path):
    from agents.core.sandbox import Sandbox
    from agents.core.tool_rpc_runtime import ToolRPCSandboxRuntime

    sandbox = Sandbox(work_dir=str(tmp_path), timeout=30, allow_subprocess=True)
    sandbox._has_docker, sandbox.wasm_available = False, lambda: False
    with budget_scope(TurnBudget(1.0)):
        run = await ToolRPCSandboxRuntime(ToolRPCServer(), sandbox).run_python("import time; time.sleep(60)")
        assert active_budget().remaining() > 0
    assert run.timed_out and "all this answer had left" in run.result.stderr


async def test_work_that_goes_on_after_the_answer_has_no_part_of_its_budget():
    ended = asyncio.Event()

    async def later():
        await ended.wait()
        return time_for("model", 99.0)

    with budget_scope(TurnBudget(5.0)):
        assert time_for("model", 99.0) <= 5.0
        task = asyncio.create_task(later())
    ended.set()
    assert await task == 99.0
