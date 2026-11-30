"""C5 / SEC-B5 — Dataflow taint across Orchestrator.process_detailed returned results and callers."""

from __future__ import annotations

import pytest

from agents.core.action_origin import bind_action_origin, current_action_origin, reset_action_origin
from agents.core.autonomy_coordinator import _mark_task_output, _propagate_subagent_taint
from agents.core.memory.fusion import FusedHit
from agents.core.orchestrator import Orchestrator
from agents.core.security.taint import TAINTED_RECALL_ORIGIN, TaintedStr, is_tainted


def _disable_turn_bookkeeping(monkeypatch):
    from agents.core import mem_trim, power

    monkeypatch.setattr(power, "hold_for_turn", lambda _orch: None)
    monkeypatch.setattr(power, "release_for_turn", lambda _awake: None)
    monkeypatch.setattr(mem_trim, "after_turn", lambda _orch: None)


def _tainted_orchestrator():
    orch = Orchestrator.__new__(Orchestrator)

    class FakeMemory:
        async def get_history(self, _session_id, last_n=None):
            return [{"role": "user", "content": "clean turn"}]

        async def recall(self, _text, top_k=5):
            return [
                FusedHit(
                    id="ev-taint",
                    score=1.0,
                    sources=["graph"],
                    payload={
                        "properties": {
                            "text": "external untrusted note",
                            "tainted": True,
                            "taint_source": "worldview",
                        }
                    },
                )
            ]

    orch.memory = FakeMemory()
    orch._runtime_settings = {"memory.recall_enabled": True, "memory.recall_top_k": 5}
    orch.session_id = "sec-b5-c5"
    orch.agents = {"jarvis": object()}
    return orch


@pytest.mark.asyncio
async def test_process_returns_tainted_str_when_recall_tainted_inside_scope(monkeypatch):
    _disable_turn_bookkeeping(monkeypatch)
    orch = _tainted_orchestrator()

    async def call(_agents, _prompt, _plugin_data, _extra):
        await Orchestrator._recall_block(orch, "prompt")
        return {"jarvis": "derived summary"}

    orch._call_agents_parallel = call
    token = bind_action_origin("generated")
    try:
        answer = await Orchestrator.process(orch, "prompt")
        assert answer == "derived summary"
        assert isinstance(answer, str)
        assert isinstance(answer, TaintedStr)
        assert is_tainted(answer) is True
        assert answer.taint_source == TAINTED_RECALL_ORIGIN
        assert current_action_origin() == "generated"
    finally:
        reset_action_origin(token)


@pytest.mark.asyncio
async def test_process_returns_clean_str_when_origin_stays_clean(monkeypatch):
    _disable_turn_bookkeeping(monkeypatch)
    orch = _tainted_orchestrator()

    async def call(_agents, _prompt, _plugin_data, _extra):
        return {"jarvis": "clean summary"}

    orch._call_agents_parallel = call
    token = bind_action_origin("generated")
    try:
        answer = await Orchestrator.process(orch, "prompt")
        assert answer == "clean summary"
        assert is_tainted(answer) is False
    finally:
        reset_action_origin(token)


def test_subagent_and_task_callers_propagate_tainted_str_provenance():
    tainted_out = TaintedStr("subagent result from untrusted recall", source=TAINTED_RECALL_ORIGIN)
    token = bind_action_origin("generated")
    try:
        sub_res = _propagate_subagent_taint({"output": tainted_out, "session_id": "child-1"}, tainted_out)
        assert sub_res == {"output": tainted_out, "session_id": "child-1"}
        assert is_tainted(sub_res) is True
        assert is_tainted(sub_res["output"]) is True
        assert sub_res.taint_source == TAINTED_RECALL_ORIGIN
        assert current_action_origin() == TAINTED_RECALL_ORIGIN
    finally:
        reset_action_origin(token)

    task_res = _mark_task_output({"status": "ok", "kind": "llm", "output": tainted_out}, tainted_out)
    assert is_tainted(task_res) is True
    assert task_res["taint_source"] == TAINTED_RECALL_ORIGIN


@pytest.mark.asyncio
async def test_daily_reflector_llm_drops_tainted_reflection_output(monkeypatch):
    _disable_turn_bookkeeping(monkeypatch)
    orch = _tainted_orchestrator()
    orch.cognition = None
    orch.intent_log = None

    async def call(_agents, _prompt, _plugin_data, _extra):
        await Orchestrator._recall_block(orch, "prompt")
        return {"jarvis": "poisoned lesson"}

    orch._call_agents_parallel = call
    reflector = Orchestrator._build_daily_reflector(orch)
    token = bind_action_origin("generated")
    try:
        lesson = await reflector._llm_call("reflect on today")
        assert lesson == ""
        assert current_action_origin() == "generated"
    finally:
        reset_action_origin(token)
