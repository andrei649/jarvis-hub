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
        self.change_calls = []

    def propose(self, blueprint, params, *, agent):
        self.calls.append((blueprint, params, agent))
        if params.get("message") == "Refuse":
            raise ValueError("bad schedule")
        return {"id": "jp-1", "blueprint": blueprint, "agent": agent}

    def propose_change(self, operation, job, changes, *, agent):
        self.change_calls.append((operation, job, changes, agent))
        if job == "secret error":
            raise ValueError("stored private message: password")
        if job == "safe error":
            error = ValueError("stored private message: password")
            error.public_reason = "Choose an existing job."
            raise error
        return {"id": "jp-change", "operation": operation, "name": "Private name",
                "action": {"message": "stored private message: password"}}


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
@pytest.mark.parametrize("args,operation,changes", [
    ({"operation": "edit", "job": "Daily reminder", "changes": {"message": "New text"}},
     "edit", {"message": "New text"}),
    ({"operation": "pause", "job": "job-id"}, "pause", {}),
    ({"operation": "pause", "job": "job-id", "changes": {}}, "pause", {}),
])
async def test_change_proposal_only_returns_review_handle(args, operation, changes):
    runner = Runner()
    server = ToolRPCServer(enqueue=lambda *a, **k: 1)
    register_job_proposal_tool(server, runner=lambda: runner)

    result = await call(server, args)

    assert result == {"ok": True, "proposal": {"id": "jp-change", "operation": operation},
                      "applied": False, "review": result["review"]}
    assert "Scheduled jobs" in result["review"]
    assert "Private name" not in str(result)
    assert "stored private message" not in str(result)
    assert runner.change_calls == [(operation, args["job"], changes, "friday")]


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
@pytest.mark.parametrize("principal,origin,turn", [
    (Principal(channel="web", admin=False), "generated", "t1"),
    (Principal(channel="telegram", admin=True), "generated", "t1"),
    (Principal(channel="web", admin=True), "inbound", "t1"),
    (Principal(channel="web", admin=True), "generated", None),
])
async def test_change_requires_clean_interactive_web_owner_turn(principal, origin, turn):
    runner = Runner()
    server = ToolRPCServer(enqueue=lambda *a, **k: 1)
    register_job_proposal_tool(server, runner=lambda: runner)
    result = await call(server, {"operation": "pause", "job": "Private name"},
                        principal=principal, origin=origin, turn=turn)
    assert result["ok"] is False
    assert runner.change_calls == []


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


@pytest.mark.asyncio
async def test_change_shape_and_refusals_do_not_leak_saved_details():
    runner = Runner()
    server = ToolRPCServer(enqueue=lambda *a, **k: 1)
    register_job_proposal_tool(server, runner=lambda: runner)
    invalid = (
        {"operation": "edit", "job": "id"},
        {"operation": "pause", "job": "id", "changes": {"message": "x"}},
        {"operation": "edit", "job": "id", "changes": {"cron": "x"}},
        {"operation": "edit", "job": "id", "changes": {"name": 3}},
        {"operation": "edit", "job": " ", "changes": {"name": "x"}},
        {"operation": "edit", "job": "id", "changes": {"name": "x"}, "params": {}},
        {"operation": "create", "job": "id", "changes": {"name": "x"}},
    )
    for args in invalid:
        assert await call(server, args) == {"ok": False, "reason": "job_proposal_bad_args"}
    assert runner.change_calls == []

    generic = await call(server, {"operation": "pause", "job": "secret error"})
    safe = await call(server, {"operation": "pause", "job": "safe error"})
    assert generic == {"ok": False, "reason": "job_proposal_refused",
                       "detail": "The requested change could not be proposed."}
    assert safe == {"ok": False, "reason": "job_proposal_refused", "detail": "Choose an existing job."}
    assert "password" not in str((generic, safe))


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
    assert schema["properties"]["operation"]["enum"] == ["edit", "pause", "resume", "remove", "run"]
    assert set(schema["properties"]["changes"]["properties"]) == {
        "name", "schedule_text", "message", "prompt"}
