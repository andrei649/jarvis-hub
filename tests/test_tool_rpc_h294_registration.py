"""H294 — a registered tool name is one registration; replacing it takes explicit consent.

``ToolRPCServer.register_tool`` used to let the last writer win: a second call under a
name already on the allowlist swapped the handler, the approval gate, the availability
rule and the declared effect without a word. One stray registrar (or one helper wired
twice) could turn an approval-gated tool into one that runs inline, or offer a tool that
was hidden until its dependency was ready to every turn.

What these tests hold:

* a name that is registered is refused (``ValueError``) and nothing about the standing
  registration moves: handler, gate, offer row, side tables and the registration id
  approvals and room grants are bound to;
* replacing takes the registrar's explicit word, ``replace=True`` (a real boolean), is
  still refused while a call to the tool is in flight, and swaps the whole registration;
* the availability rule a registrar declares (``visible``) hides the tool and refuses a
  call while it does not answer ``True``, and a registration whose rule is malformed is
  refused whole instead of leaving the tool on the allowlist without its gate;
* collisions on a capability id across two names stay refused.
"""
from __future__ import annotations

import sys
from pathlib import Path

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

import asyncio
import logging

import pytest

from agents.core.capability_manifests import RollbackContract
from agents.core.tool_rpc import ToolRPCServer

SCHEMA = {
    "type": "object",
    "properties": {"query": {"type": "string"}},
    "required": ["query"],
    "additionalProperties": False,
}


class _Queue:
    """Records the approval tasks a gated call enqueues."""

    def __init__(self):
        self.calls = []

    def enqueue(self, agent, kind, title, payload=None, risk_tier=3,
                autonomy_level="ask", origin="generated"):
        self.calls.append({"agent": agent, "kind": kind, "payload": payload})
        return len(self.calls)


class _ApprovedTask:
    def __init__(self, payload):
        self.kind = "toolrpc.send_email"
        self.payload = payload
        self.agent = "owner-approved"


def _recording(label, ran):
    async def handler(args):
        ran.append(label)
        return {"by": label}

    return handler


# ── a collision is refused and changes nothing ───────────────────────────────


async def test_a_second_registration_under_a_registered_name_is_refused():
    ran = []
    server = ToolRPCServer()
    server.register_tool(
        "lookup", _recording("first", ran), description="The first registrar's lookup.",
        input_schema=SCHEMA, capability_id="tool:lookup", risk="read_only",
        parallel_safe=True, max_result_bytes=512,
    )
    rows, profile = server.tools(), server.remote_profile("lookup")

    with pytest.raises(ValueError, match="tool name already registered: lookup"):
        server.register_tool(
            "lookup", _recording("second", ran), description="Someone else's lookup.",
            capability_id="tool:other.lookup", risk="sensitive",
            rollback=RollbackContract(mode="disable", description="Switch it off."),
            parallel_safe=False, max_result_bytes=1_000_000,
        )

    # The offer row, the handler behind the name, its declarations and the registration
    # id an approval or a room grant is bound to are still the first registrar's.
    assert server.tools() == rows
    assert server.remote_profile("lookup") == profile
    assert server.registered_capabilities() == {"lookup": "tool:lookup"}
    assert server.declared_effect("lookup") == ("read_only", None)
    assert server.declares_parallel_safe("lookup") is True
    assert server.declared_result_bytes("lookup") == 512
    out = await server.handle({"tool": "lookup", "args": {"query": "x"}})
    assert out == {"ok": True, "tool": "lookup", "result": {"by": "first"}}
    assert ran == ["first"]


async def test_a_gated_tool_cannot_be_reregistered_as_an_inline_one():
    """The accident that matters most: an approval-gated tool silently becoming one that
    runs inline because a second registrar used its name."""
    ran = []
    queue = _Queue()
    server = ToolRPCServer(enqueue=queue.enqueue)
    server.register_tool("send_email", _recording("governed", ran), gated=True)

    with pytest.raises(ValueError, match="already registered"):
        server.register_tool("send_email", _recording("impostor", ran), gated=False)

    out = await server.handle({"tool": "send_email", "args": {"to": "someone"}})
    assert out == {"ok": False, "reason": "approval_required", "tool": "send_email", "task_id": 1}
    assert [call["kind"] for call in queue.calls] == ["toolrpc.send_email"]
    assert ran == []                       # neither handler ran from the model's call
    assert [row["gated"] for row in server.tools()] == [True]
    # Once the owner approves, it is the governed handler that runs.
    done = await server.execute(_ApprovedTask({"tool": "send_email", "args": {"to": "someone"}}))
    assert done == {"status": "ok", "tool": "send_email", "result": {"by": "governed"}}
    assert ran == ["governed"]


async def test_a_refused_registration_cannot_lift_an_availability_rule():
    """A tool hidden until its dependency is there (or offered to one conversation only)
    stays hidden: registering its name again without the rule is refused, not a reset."""
    ran = []
    available = {"now": False}
    server = ToolRPCServer()
    server.register_tool("scoped", _recording("scoped", ran), risk="read_only",
                         visible=lambda: available["now"])

    with pytest.raises(ValueError, match="already registered"):
        server.register_tool("scoped", _recording("everyone", ran), risk="read_only")

    assert server.allows("scoped")                         # the name is taken ...
    assert server.tools() == []                            # ... and still not offered
    refused = await server.handle({"tool": "scoped", "args": {}})
    assert refused == {"ok": False, "reason": "tool_not_allowed", "tool": "scoped"}
    assert ran == []
    available["now"] = True
    assert (await server.handle({"tool": "scoped", "args": {}}))["result"] == {"by": "scoped"}


def test_a_registrar_helper_wired_twice_on_one_server_is_refused():
    """The everyday accident, with a real registrar: the same helper run twice against
    one server is loud now, and the first wiring is what stays callable."""
    from agents.core.todo_tool import TOOL_NAME, register_todo_tool

    server = ToolRPCServer()
    register_todo_tool(server, session_id=lambda: "s1")
    profile = server.remote_profile(TOOL_NAME)

    with pytest.raises(ValueError, match=f"tool name already registered: {TOOL_NAME}"):
        register_todo_tool(server, session_id=lambda: "s2")

    assert server.remote_profile(TOOL_NAME) == profile


def test_two_names_cannot_share_one_capability_id():
    """The other collision a registration can make: a second name claiming a capability
    id that another registered tool holds is refused, and the second name stays free."""
    server = ToolRPCServer()
    server.register_tool("one", lambda args: args, capability_id="tool:shared")

    with pytest.raises(ValueError, match="capability_id already registered: tool:shared"):
        server.register_tool("two", lambda args: args, capability_id="tool:shared")

    assert server.registered_capabilities() == {"one": "tool:shared"}
    assert not server.allows("two")


# ── replacing is the registrar's explicit word ───────────────────────────────


async def test_replace_true_swaps_the_whole_registration_and_says_so(caplog):
    ran = []
    server = ToolRPCServer()
    server.register_tool("lookup", _recording("first", ran), risk="read_only",
                         parallel_safe=True, visible=lambda: True)
    first_id = server.remote_profile("lookup")["registration"]

    with caplog.at_level(logging.WARNING, logger="jarvis.tool_rpc"):
        assert server.register_tool("lookup", _recording("second", ran), replace=True) is server

    profile = server.remote_profile("lookup")
    # A new registration: approvals and room grants bound to the old id are not live,
    # and nothing of the old declaration is inherited.
    assert profile["registration"] and profile["registration"] != first_id
    assert profile["visibility"] == ""
    assert server.declared_effect("lookup") is None
    assert server.declares_parallel_safe("lookup") is None
    assert (await server.handle({"tool": "lookup", "args": {}}))["result"] == {"by": "second"}
    assert ran == ["second"]
    assert any("'lookup' replaced" in record.getMessage() for record in caplog.records)


async def test_replace_true_registers_a_free_name_like_any_other():
    ran = []
    server = ToolRPCServer()
    server.register_tool("fresh", _recording("only", ran), replace=True)
    assert (await server.handle({"tool": "fresh", "args": {}}))["result"] == {"by": "only"}


@pytest.mark.parametrize("consent", [1, "yes", "true", None, [True]])
async def test_replace_takes_a_real_boolean(consent):
    """Consent is a real ``True``; anything merely truthy is refused, so a config value
    or a stray positional argument never reads as the word to replace a tool."""
    ran = []
    server = ToolRPCServer()
    server.register_tool("lookup", _recording("first", ran))
    profile = server.remote_profile("lookup")

    with pytest.raises(ValueError, match="replace must be a bool"):
        server.register_tool("lookup", _recording("second", ran), replace=consent)
    with pytest.raises(ValueError, match="replace must be a bool"):
        server.register_tool("unused", _recording("second", ran), replace=consent)

    assert server.remote_profile("lookup") == profile
    assert not server.allows("unused")
    assert (await server.handle({"tool": "lookup", "args": {}}))["result"] == {"by": "first"}


async def test_replace_true_is_still_refused_while_a_call_is_in_flight():
    started, release = asyncio.Event(), asyncio.Event()
    ran = []

    async def slow(args):
        started.set()
        await release.wait()
        return {"by": "first"}

    server = ToolRPCServer()
    server.register_tool("lookup", slow)
    call = asyncio.create_task(server.handle({"tool": "lookup", "args": {}}))
    await asyncio.wait_for(started.wait(), 5)
    try:
        with pytest.raises(RuntimeError, match="in-flight calls"):
            server.register_tool("lookup", _recording("second", ran), replace=True)
    finally:
        release.set()
    assert (await asyncio.wait_for(call, 5))["result"] == {"by": "first"}
    server.register_tool("lookup", _recording("second", ran), replace=True)
    assert (await server.handle({"tool": "lookup", "args": {}}))["result"] == {"by": "second"}


async def test_a_revoked_name_is_free_again_without_consent():
    """Revoke, then register: how the MCP bridge, an acquired package and an extension
    move a tool. Once ``unregister_tool`` has taken the name off, it is free."""
    ran = []
    server = ToolRPCServer()
    server.register_tool("lookup", _recording("first", ran))
    assert await server.unregister_tool("lookup") is True
    server.register_tool("lookup", _recording("second", ran))
    assert (await server.handle({"tool": "lookup", "args": {}}))["result"] == {"by": "second"}


# ── the availability rule is part of the registration ────────────────────────


async def test_an_availability_check_hides_and_refuses_the_tool_until_it_passes():
    """``visible`` is the availability gate a registrar declares with the tool: while it
    does not answer ``True`` the tool is not offered and a call to it is refused as if it
    were not registered; a check that raises counts as not available."""
    ran = []
    state = {"answer": False}

    def check():
        if state["answer"] == "boom":
            raise RuntimeError("dependency probe failed")
        return state["answer"]

    server = ToolRPCServer()
    server.register_tool("needs_backend", _recording("backend", ran), risk="read_only",
                         visible=check)

    for unavailable in (False, "boom", None, 1, "yes"):
        state["answer"] = unavailable
        assert server.tools() == [], unavailable
        assert server.remote_profile("needs_backend")["visible"] is False, unavailable
        refused = await server.handle({"tool": "needs_backend", "args": {}})
        assert refused == {"ok": False, "reason": "tool_not_allowed", "tool": "needs_backend"}, unavailable
    assert ran == []

    state["answer"] = True
    assert [row["name"] for row in server.tools()] == ["needs_backend"]
    assert (await server.handle({"tool": "needs_backend", "args": {}}))["result"] == {"by": "backend"}


@pytest.mark.parametrize("bad_check", ["always", 1, {"ready": True}])
async def test_a_malformed_availability_check_refuses_the_whole_registration(bad_check):
    """A registration naming an availability check it cannot run is refused whole: the
    tool is not left on the allowlist, offered and callable, without the gate it asked
    for."""
    ran = []
    server = ToolRPCServer()

    with pytest.raises(ValueError, match="visible must be a zero-argument callable"):
        server.register_tool("needs_backend", _recording("backend", ran), risk="read_only",
                             parallel_safe=True, visible=bad_check)

    assert not server.allows("needs_backend")
    assert server.tools() == [] and server.registered_capabilities() == {}
    assert server.declared_effect("needs_backend") is None
    assert server.declares_parallel_safe("needs_backend") is None
    refused = await server.handle({"tool": "needs_backend", "args": {}})
    assert refused == {"ok": False, "reason": "tool_not_allowed", "tool": "needs_backend"}
    assert ran == []


async def test_a_refused_replacement_keeps_the_standing_availability_check():
    """Even with consent, a replacement whose own availability check is malformed is
    refused whole: the standing registration and its gate are what remain."""
    ran = []
    server = ToolRPCServer()
    server.register_tool("scoped", _recording("scoped", ran), risk="read_only",
                         visible=lambda: False)
    profile = server.remote_profile("scoped")

    with pytest.raises(ValueError, match="visible must be a zero-argument callable"):
        server.register_tool("scoped", _recording("everyone", ran), replace=True,
                             visible="everyone")

    assert server.remote_profile("scoped") == profile
    assert server.declared_effect("scoped") == ("read_only", None)
    assert server.tools() == []
    refused = await server.handle({"tool": "scoped", "args": {}})
    assert refused == {"ok": False, "reason": "tool_not_allowed", "tool": "scoped"}
    assert ran == []
