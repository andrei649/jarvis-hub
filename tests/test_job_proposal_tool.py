"""The chat model may propose an owner-reviewed job, never arm one."""

from __future__ import annotations

import pytest

from agents.core.action_origin import bind_action_origin, reset_action_origin
from agents.core.commands import Principal
from agents.core.job_proposal_tool import register_job_proposal_tool
from agents.core.orchestrator import bind_turn_principal, reset_turn_principal
from agents.core.tool_rpc import ToolRPCServer, bind_tool_turn, reset_tool_turn


class Runner:
    def __init__(self):
        self.calls = []

    def propose(self, blueprint, params, *, agent):
        self.calls.append((blueprint, params, agent))
        if params.get("message") == "Refuse":
            raise ValueError("bad schedule")
        return {"id": "jp-1", "blueprint": blueprint, "agent": agent}


async def call(server, args, *, principal=None, origin="generated", turn="t1", actor="friday"):
    if principal is None:
        principal = Principal(channel="web", admin=True)
    p = bind_turn_principal(principal)
    o = bind_action_origin(origin)
    t = bind_tool_turn(turn)
    try:
        envelope = await server.handle({"tool": "propose_job", "args": args}, actor=actor)
        return envelope.get("result", envelope)
    finally:
        reset_tool_turn(t)
        reset_action_origin(o)
        reset_turn_principal(p)


@pytest.mark.asyncio
async def test_owner_chat_proposes_with_bound_actor_and_never_arms():
    runner = Runner()
    server = ToolRPCServer(enqueue=lambda *a, **k: 1)
    register_job_proposal_tool(server, runner=lambda: runner)

    result = await call(server, {"blueprint": "reminder", "params": {
        "message": "Stretch", "schedule_text": "every day at 9"}})

    assert result["ok"] is True
    assert result["proposal"]["id"] == "jp-1"
    assert result["scheduled"] is False
    assert runner.calls == [("reminder", {"message": "Stretch", "schedule_text": "every day at 9"}, "friday")]
    assert "Chat" in result["review"] and "Scheduled jobs" in result["review"]


@pytest.mark.asyncio
@pytest.mark.parametrize("principal,origin,turn", [
    (Principal(channel="web", admin=False), "generated", "t1"),
    (Principal(channel="telegram", admin=True), "generated", "t1"),
    (Principal(channel="web", admin=True), "inbound", "t1"),
    (Principal(channel="web", admin=True), "web", "t1"),
    (Principal(channel="web", admin=True), "generated", None),
    (Principal(channel="workflow", admin=True), "generated", "t1"),
])
async def test_only_clean_interactive_web_owner_turn_can_propose(principal, origin, turn):
    runner = Runner()
    server = ToolRPCServer(enqueue=lambda *a, **k: 1)
    register_job_proposal_tool(server, runner=lambda: runner)
    result = await call(server, {"blueprint": "reminder", "params": {"message": "Stretch"}},
                        principal=principal, origin=origin, turn=turn)
    assert result["ok"] is False
    assert runner.calls == []


@pytest.mark.asyncio
async def test_dispatch_requires_actor_even_in_owner_chat():
    runner = Runner()
    server = ToolRPCServer(enqueue=lambda *a, **k: 1, agent="")
    register_job_proposal_tool(server, runner=lambda: runner)
    result = await call(server, {"blueprint": "reminder", "params": {"message": "Stretch"}}, actor="")
    assert result == {"ok": False, "reason": "job_proposal_actor_unavailable"}
    assert runner.calls == []


def test_offer_requires_owner_web_context_and_live_runner():
    runner = Runner()
    target = [runner]
    server = ToolRPCServer(enqueue=lambda *a, **k: 1)
    register_job_proposal_tool(server, runner=lambda: target[0])

    def offered(principal, origin):
        p = bind_turn_principal(principal)
        o = bind_action_origin(origin)
        try:
            return "propose_job" in {row["name"] for row in server.tools()}
        finally:
            reset_action_origin(o)
            reset_turn_principal(p)

    owner = Principal(channel="web", admin=True)
    assert offered(owner, "generated")
    for principal, origin in (
        (Principal(channel="web", admin=False), "generated"),
        (Principal(channel="telegram", admin=True), "generated"),
        (Principal(channel="workflow", admin=True), "generated"),
        (owner, "inbound"),
        (owner, "web"),
    ):
        assert not offered(principal, origin)
    target[0] = None
    assert not offered(owner, "generated")
    target[0] = object()
    assert not offered(owner, "generated")
    target[0] = runner
    assert offered(owner, "generated")


@pytest.mark.asyncio
async def test_bad_arguments_missing_runner_and_backend_refusal_do_not_schedule():
    runner = Runner()
    server = ToolRPCServer(enqueue=lambda *a, **k: 1)
    register_job_proposal_tool(server, runner=lambda: runner)
    for args in ({"blueprint": "reminder", "params": [], "extra": 1},
                 {"blueprint": "unknown", "params": {}},
                 {"blueprint": "reminder", "params": {"wrong": "x"}}):
        assert (await call(server, args))["ok"] is False
    assert runner.calls == []

    assert (await call(server, {"blueprint": "reminder", "params": {"message": "Stretch"}}))["ok"]
    unavailable = ToolRPCServer(enqueue=lambda *a, **k: 1)
    register_job_proposal_tool(unavailable, runner=lambda: None)
    result = await call(unavailable, {"blueprint": "reminder", "params": {"message": "Stretch"}})
    assert result["reason"] == "tool_not_allowed"
    result = await call(server, {"blueprint": "reminder", "params": {"message": "Refuse"}})
    assert result == {"ok": False, "reason": "job_proposal_refused", "detail": "bad schedule"}


def test_schema_is_derived_from_the_live_blueprint_catalog():
    from agents.core.autonomy.jobs import blueprint_catalog

    server = ToolRPCServer(enqueue=lambda *a, **k: 1)
    register_job_proposal_tool(server, runner=Runner)
    p = bind_turn_principal(Principal(channel="web", admin=True))
    o = bind_action_origin("generated")
    try:
        row = next(item for item in server.tools() if item["name"] == "propose_job")
    finally:
        reset_action_origin(o)
        reset_turn_principal(p)
    schema = row["input_schema"]
    catalog = blueprint_catalog()
    assert schema["properties"]["blueprint"]["enum"] == [item["id"] for item in catalog]
    assert set(schema["properties"]["params"]["properties"]) == {
        field["key"] for item in catalog for field in item["fields"]}
