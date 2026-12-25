"""H321 — a write on a connected MCP server is asked for, and asked for again, as that server's.

The tool call used to cross the Action Kernel as any tool of the hub (``tool.rpc`` and a name). It
now crosses as ``mcp.mutating``: which server, which of its tools and the authority the owner's card
is bound to, once when it asks and once more when the approved card runs. The server is a separate
process that writes down each call it gets, so a refused one that leaked would show there.
"""

from __future__ import annotations

import json
import shlex
import sys

import pytest

from agents.core import kernel
from agents.core.autonomy.policy import AutonomyPolicy
from agents.core.security.capability import KillSwitch
from agents.core.tool_rpc import ToolRPCServer
from tests.test_h554_independent_hub import STDLIB_SERVER, WRITE, _hub

CHAT = "chat-a"


@pytest.fixture
async def hub(tmp_path, monkeypatch):
    """The hub's own tool composition, queue, worker, routes and kernel over one real server."""
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    (tmp_path / "receipts.jsonl").touch()
    script = tmp_path / "plain_server.py"
    script.write_text(STDLIB_SERVER, encoding="utf-8")
    endpoint = {"command": shlex.join([sys.executable, str(script)]), "cwd": str(tmp_path),
                "env": {"MCP_RECEIPTS": str(tmp_path / "receipts.jsonl")}}
    async with _hub(tmp_path, monkeypatch, endpoint) as value:
        value.asked, value.stop = [], KillSwitch(str(tmp_path / "kill.json"))
        policy = AutonomyPolicy()

        def ask(action, *_args, **_kw):
            value.asked.append(action)
            return kernel.authorize(action, policy=policy, kill_switch=value.stop)

        value.orch.tool_rpc._kernel = ask
        yield value


def _authority(hub) -> str:
    return hub.server.card_class(next(t for t in hub.server.tools if t.name == "mutate"))


@pytest.mark.asyncio
async def test_a_write_crosses_the_kernel_as_that_servers_when_it_asks_and_again_when_it_runs(hub):
    await hub.allow(CHAT, "session")
    [card] = await hub.ask(CHAT, "marker-value")
    assert [a.kind for a in hub.asked] == ["mcp.mutating"]
    assert await hub.approve(card) == [""] and hub.markers() == ["marker-value"]

    assert [a.kind for a in hub.asked] == ["mcp.mutating", "mcp.mutating"]
    for action in hub.asked:
        assert action.scope == "mcp:independent"
        assert action.payload["server"] == "independent" and action.payload["mcp_tool"] == "mutate"
        # The authority the kernel saw is the one the owner's card is bound to.
        assert action.payload["authority"] == hub.queue.get(card).payload["class"] == _authority(hub)
        assert action.payload["args_keys"] == ["marker"] and "marker-value" not in json.dumps(action.payload)


@pytest.mark.asyncio
async def test_an_approved_card_is_judged_again_at_the_moment_it_runs(hub):
    """The owner approved, then stopped that one server: the call does not leave."""
    await hub.allow(CHAT, "session")
    [stopped, later] = await hub.ask(CHAT, "stopped", "later")
    assert await hub.decide(stopped, "accept") == 200
    hub.stop.engage("mcp:independent", reason="owner")
    await hub.orch.autonomy.tick()
    assert "kernel_denied" in hub.why(stopped) and "mcp:independent" in hub.why(stopped)
    # While it is stopped the model cannot even ask, and another server's stop is not this one's.
    refused = await hub.orch.tool_rpc.handle({"tool": WRITE, "args": {"marker": "asked"}}, actor="jarvis")
    assert (refused["reason"], "task_id" in refused) == ("kernel_denied", False)
    hub.stop.disengage("mcp:independent")
    hub.stop.engage("mcp:other", reason="owner")
    assert await hub.approve(later) == [""] and hub.markers() == ["later"]


@pytest.mark.asyncio
async def test_neither_the_kernel_nor_the_card_stands_in_for_the_owners_consent(hub):
    [without] = await hub.ask(CHAT, "without")
    assert "consent_required" in (await hub.approve(without))[0]
    assert len(hub.asked) == 2 and hub.markers() == []
    await hub.allow(CHAT, "once")
    [once, twice] = await hub.ask(CHAT, "once", "twice")
    ran, refused = await hub.approve(once, twice)
    assert ran == "" and "consent_required" in refused and hub.markers() == ["once"]


@pytest.mark.asyncio
async def test_a_card_does_not_outlive_the_authority_it_was_given_under(hub):
    """Edited, revoked or another definition under the same name: approved before, refused now."""
    await hub.allow(CHAT, "session")
    [edited] = await hub.ask(CHAT, "edited")
    before = _authority(hub)
    assert await hub.decide(edited, "accept") == 200
    hub.server.new_grant()                                   # what an edit, a revoke and a sign-out do
    assert _authority(hub) != before
    await hub.orch.agent_tool_runtime._tool_sync()
    await hub.orch.autonomy.tick()
    assert "approval_class_mismatch" in hub.why(edited)

    [changed] = await hub.ask(CHAT, "changed")
    assert await hub.decide(changed, "accept") == 200
    tool = next(t for t in hub.server.tools if t.name == "mutate")
    tool.definition_digest = "0" * 64                        # the server now describes another tool
    await hub.orch.agent_tool_runtime._tool_sync()
    await hub.orch.autonomy.tick()
    assert "approval_class_mismatch" in hub.why(changed) and hub.markers() == []


@pytest.mark.asyncio
async def test_a_write_whose_authority_is_unknown_is_refused_and_a_hub_tool_is_asked_as_before():
    asked, queued, ran = [], [], []

    def ask(action):
        asked.append(action)
        return kernel.Decision(kernel.Verdict.GRANT)

    async def handler(args):
        ran.append(args)
        return {"ok": True}

    rpc = ToolRPCServer(kernel=ask, enqueue=lambda *a, **k: queued.append((a, k)) or len(queued))
    rpc.register_tool("mcp__mail__send", handler, gated=True, capability_id="tool:mcp.mcp__mail__send",
                      mcp_target=("mail", "send"))
    rpc.register_tool("file_like", handler, gated=True, capability_id="tool:file_like")
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("JARVIS_ACTION_KERNEL", "1")
        answer = await rpc.handle({"tool": "mcp__mail__send", "args": {}})
        assert answer["reason"] == "mcp_authority_unknown" and not queued and not asked
        from types import SimpleNamespace

        out = await rpc.execute(SimpleNamespace(agent="jarvis", payload={"tool": "mcp__mail__send", "args": {}}))
        assert (out["status"], out["reason"]) == ("failed", "mcp_authority_unknown") and not ran
        assert (await rpc.handle({"tool": "file_like", "args": {}}))["reason"] == "approval_required"
    assert [a.kind for a in asked] == ["tool.rpc"]


def test_the_signed_card_of_a_servers_write_is_admitted_under_the_mcp_contract(tmp_path):
    from agents.core.autonomy.queue import TaskQueue

    looked_up = []

    def contract(kind):
        looked_up.append(kind)
        return {"mcp.mutating": "kernel", "tool.rpc": "kernel"}.get(kind)

    queue = TaskQueue(str(tmp_path / "tasks.db"), mediation_mode="enforce", mediation_classifier=contract)
    queue.bind_gated_tools(lambda name: name in {"mcp__mail__send", "file_like"})
    for kind, used in (("toolrpc.mcp__mail__send", "mcp.mutating"), ("toolrpc.file_like", "tool.rpc")):
        looked_up.clear()
        assert queue.classify_mediation(kind) is True and looked_up == [kind, used]
    assert queue.classify_mediation("toolrpc.mcp__mail__gone") is None
