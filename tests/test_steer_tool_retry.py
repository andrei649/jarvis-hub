"""Mid-flight corrections reach each local tool-loop retry once."""

from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from agents.core.llm.base import is_backend_failure_reply
from agents.core.llm.tool_protocol import ToolCall, ToolTurn
from agents.core.steering import steering_scope
from agents.core.subagents import SteerChannel, SteerMessage
from tests.test_h388_guidance_runtime import setup_runtime

FAILURE = "⚠️ The local LM Studio model hit an error and couldn't answer."


class LocalOrder:
    cloud = False
    cloud_dispatch = None
    unasked = False

    def __init__(self, backend, *, window=16000):
        self.backend = backend
        self.native = SimpleNamespace(context_window=lambda model: window)
        self.index = 0

    @property
    def model(self):
        return ("first", "second", "third")[self.index]

    def advance(self, reply, failures, usage_sink, messages=None, fits=None):
        if self.index == 2 or not is_backend_failure_reply(reply):
            return False
        self.index += 1
        return True

    @contextmanager
    def dispatch(self, status_window, *, check_tool_payload):
        yield

    def received(self, turn, answered):
        pass

    def before_tools(self):
        pass

    def asking(self):
        pass


@pytest.mark.asyncio
async def test_corrections_arriving_during_failed_tool_round_reach_each_alternate_once():
    channel = SteerChannel("child")
    channel.push(SteerMessage("child", "initial correction"))
    effects, requests, events = [], [], []
    runtime = setup_runtime()
    runtime._guidance_context = lambda aid: {}

    async def echo(args):
        effects.append(args)
        return {"receipt": "one tool effect"}

    runtime._server._tools["echo"]["handler"] = echo

    class Backend:
        async def generate_tool_turn(self, **kwargs):
            requests.append(kwargs)
            if len(requests) == 1:
                return ToolTurn(tool_calls=(ToolCall("call-1", "echo", "{}", {}),),
                                finish_reason="tool_calls")
            if len(requests) in (2, 3):
                channel.push(SteerMessage("child", f"correction {len(requests) - 1}"))
                return ToolTurn(content=FAILURE, finish_reason="stop")
            if len(requests) == 4:
                return ToolTurn(tool_calls=(ToolCall("call-2", "echo", '{"n": 2}', {"n": 2}),),
                                finish_reason="tool_calls")
            return ToolTurn(content="done", finish_reason="stop")

    backend = Backend()
    with steering_scope(channel, agent_id="jarvis"):
        result = await runtime.run(
            agent_id="jarvis", backend=backend, model="first", prompt="synthetic",
            system="AUTHORITY", max_tokens=64, temperature=0,
            local_order=LocalOrder(backend), event_sink=events.append,
        )

    assert result == "done" and len(requests) == 5
    assert len(effects) == 2
    for request, counts in zip(requests, ((0, 0), (0, 0), (1, 0), (1, 1), (1, 1)), strict=True):
        messages = request["messages"]
        assert str(messages).count("initial correction") == 1
        assert tuple(str(messages).count(f"correction {i}") for i in (1, 2)) == counts
    assert all("one tool effect" in str(request["messages"]) for request in requests[1:])
    assert requests[2]["model"] == "second" and requests[3]["model"] == "third"
    assert channel.pending == 0
    assert sum(e["count"] for e in events if e["event"] == "tool_loop_steered") == 3


@pytest.mark.asyncio
async def test_rejected_alternate_keeps_new_correction_pending():
    channel = SteerChannel("child")
    channel.push(SteerMessage("child", "initial correction"))
    requests = []
    runtime = setup_runtime()
    runtime._guidance_context = lambda aid: {}

    class Backend:
        async def generate_tool_turn(self, **kwargs):
            requests.append(kwargs)
            channel.push(SteerMessage("child", "keep this correction"))
            return ToolTurn(content=FAILURE, finish_reason="stop")

    backend = Backend()
    with steering_scope(channel, agent_id="jarvis"):
        await runtime.run(
            agent_id="jarvis", backend=backend, model="first", prompt="synthetic",
            system="AUTHORITY", max_tokens=64, temperature=0,
            local_order=LocalOrder(backend, window=100),
        )

    assert len(requests) == 1 and channel.pending == 2 and channel.delivered == []


@pytest.mark.asyncio
async def test_exhausted_alternates_leave_staged_corrections_pending():
    channel = SteerChannel("child")
    channel.push(SteerMessage("child", "initial correction"))
    requests = []
    runtime = setup_runtime()
    runtime._guidance_context = lambda aid: {}

    class Backend:
        async def generate_tool_turn(self, **kwargs):
            requests.append(kwargs)
            if len(requests) == 1:
                channel.push(SteerMessage("child", "late correction"))
            return ToolTurn(content=FAILURE, finish_reason="stop")

    backend = Backend()
    with steering_scope(channel, agent_id="jarvis"):
        result = await runtime.run(
            agent_id="jarvis", backend=backend, model="first", prompt="synthetic",
            system="AUTHORITY", max_tokens=64, temperature=0,
            local_order=LocalOrder(backend),
        )

    assert result == FAILURE and [r["model"] for r in requests] == ["first", "second", "third"]
    assert str(requests[-1]["messages"]).count("initial correction") == 1
    assert str(requests[-1]["messages"]).count("late correction") == 1
    assert channel.pending == 2 and channel.delivered == []
