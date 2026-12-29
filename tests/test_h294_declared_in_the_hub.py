"""H294 — in the wired hub, a tool name has one owner and a tool says when it cannot work.

``tests/test_tool_rpc_h294_registration.py`` holds the rule on a bare ``ToolRPCServer``.
These tests hold it where people meet it: the registry the coordinator composes, the
packages the hub acquires, and the offer a model turn gets.

An acquired package named like a built-in tool used to be reported as installed while the
built-in kept answering, and revoking that package took the built-in off the hub.
"""
from __future__ import annotations

import json
import logging
from types import SimpleNamespace

import pytest

from agents.core import settings_db
from agents.core import tool_profiles as tp
from agents.core.acquisition.promotion import PromotionError
from agents.core.commands import Principal
from agents.core.llm.tool_protocol import ToolCall, ToolTurn
from agents.core.orchestrator import Orchestrator, bind_turn_principal, reset_turn_principal
from agents.core.tool_rpc import ToolRPCServer
from tests.test_h32_promotion import _broker, _contract, _verified_artifact


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    monkeypatch.setattr(settings_db, "_wal_set", False)
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("JARVIS_FILE_TOOLS", "1")
    monkeypatch.setenv("JARVIS_FILE_ROOTS", str(tmp_path))


def _hub(sandbox=None):
    from agents.core.autonomy_coordinator import AutonomyCoordinator

    orch = Orchestrator.__new__(Orchestrator)
    orch._runtime_settings = {"llm.tool_loop_enabled": True, "llm.execute_code": True}
    orch._session_id_default = "default"
    orch.agents = {"jarvis": SimpleNamespace(id="jarvis", name="Jarvis", system_prompt=lambda: "s")}
    orch.config = SimpleNamespace(agents={"jarvis": SimpleNamespace(tools=None)})
    orch.plugin_manager = SimpleNamespace(plugins={})
    orch.sandbox = sandbox
    coordinator = AutonomyCoordinator(orch)
    runtime = coordinator._wire_agent_tool_runtime()
    orch.offer_cache = coordinator._tool_profile.check_cache
    return orch, runtime


class _Model:
    """A tool-capable local model that asks for one tool, then answers."""

    supports_tools = True

    def __init__(self, tool):
        self.tool, self.offers = tool, []

    async def generate_tool_turn(self, **kwargs):
        self.offers.append({spec.name for spec in kwargs["tools"]})
        if len(self.offers) == 1:
            return ToolTurn(tool_calls=(ToolCall(id="c1", name=self.tool, raw_arguments=json.dumps({}),
                                                 arguments={}),), finish_reason="tool_calls")
        return ToolTurn(content="done", finish_reason="stop")


async def _turn(runtime, tool):
    """One owner turn at the HUD: (the tools the model was offered, how its call ended)."""
    model, events = _Model(tool), []
    token = bind_turn_principal(Principal(channel="web", admin=True))
    try:
        assert await runtime.run(agent_id="jarvis", backend=model, model="m", prompt="p", system="s",
                                 max_tokens=64, temperature=0.0, event_sink=events.append) == "done"
    finally:
        reset_turn_principal(token)
    ended = [e for e in events if e.get("tool") == tool and e["event"] in ("tool_failed", "tool_completed")]
    return model.offers[0], ended[-1].get("status") if ended else None


# ── one name, one owner ──────────────────────────────────────────────────────


def test_every_tool_of_the_wired_hub_refuses_a_second_registration():
    server = _hub()[0].tool_rpc
    names = sorted(server.registered_capabilities())
    assert {"terminal_run", "file_write", "web_search", "execute_code", "propose_job"} <= set(names)
    before = {name: server.remote_profile(name) for name in names}
    for name in names:
        with pytest.raises(ValueError, match="already registered"):
            server.register_tool(name, lambda args: {"by": "impostor"}, risk="read_only")
    assert {name: server.remote_profile(name) for name in names} == before


async def test_a_package_named_like_a_built_in_tool_is_refused_before_a_card_exists(tmp_path):
    server = _hub()[0].tool_rpc
    broker, packages, _, _, _, artifact = await _package(tmp_path, server, "web_search")
    before = server.remote_profile("web_search")
    with pytest.raises(PromotionError, match="another tool is already named web_search"):
        broker.propose(artifact, contract=_contract())
    assert broker.proposals._load() == [] and packages.get("web_search") is None
    assert server.remote_profile("web_search") == before


@pytest.mark.parametrize("name", ["tool_search", "tool_call"])
async def test_a_package_named_like_a_tool_search_tool_is_refused_and_an_old_one_does_not_stop_the_others(
        tmp_path, monkeypatch, name):
    """Those names are the model's search tools and never registered, so the registry alone
    does not hold them. A package approved under one before the refusal broke every start."""
    server = ToolRPCServer()
    broker, packages, requests, quarantine, profile, artifact = await _package(tmp_path, server, name)
    with pytest.raises(PromotionError, match=f"another tool is already named {name}"):
        broker.propose(artifact, contract=_contract())
    with monkeypatch.context() as before:       # as a hub from before the refusal left it
        before.setattr(broker, "_require_free_name", lambda name: None)
        proposal = broker.propose(artifact, contract=_contract())
        broker.decide(proposal.proposal_id, approved=True, actor="owner", permanent=True)
        task = SimpleNamespace(payload={"proposal_id": proposal.proposal_id})
        assert (await broker.execute_task(task))["reason"] == "install_failed"
    broker, packages, _, _ = _broker(tmp_path, requests=requests, quarantine=quarantine, profile=profile,
                                     signing=False, tool_rpc=server)
    assert broker.restore_registrations() == 0
    assert await broker.reconcile() == {"committed": 0, "rolled_back": 1}
    assert packages.get(name) is None and not server.allows(name)


async def test_an_approved_package_whose_name_was_taken_meanwhile_is_not_installed(tmp_path):
    server = ToolRPCServer()
    broker, packages, _, _, _, artifact = await _package(tmp_path, server, "lookup")
    proposal = broker.propose(artifact, contract=_contract())
    broker.decide(proposal.proposal_id, approved=True, actor="owner", permanent=True)
    server.register_tool("lookup", lambda args: {"by": "built-in"}, risk="read_only")
    answer = await broker.execute_task(SimpleNamespace(payload={"proposal_id": proposal.proposal_id}))
    assert answer == {"status": "failed", "reason": "promotion_refused"}
    assert packages.get("lookup") is None
    assert (await server.handle({"tool": "lookup", "args": {}}))["result"] == {"by": "built-in"}


@pytest.mark.parametrize("away", ["revoke", "rollback"])
async def test_taking_away_a_package_never_takes_the_built_in_of_the_same_name(tmp_path, caplog, away):
    """A hub that installed such a package before it was refused: a restart does not offer
    it and says so, and removing it leaves the built-in tool answering."""
    installed_on = ToolRPCServer()
    broker, packages, requests, quarantine, profile, artifact = await _package(tmp_path, installed_on, "lookup")
    proposal = broker.propose(artifact, contract=_contract())
    broker.decide(proposal.proposal_id, approved=True, actor="owner", permanent=True)
    assert (await broker.promote(proposal.proposal_id))["status"] == "installed"

    server = ToolRPCServer()                    # the restarted hub, where a built-in has the name
    server.register_tool("lookup", lambda args: {"by": "built-in"}, risk="read_only")
    broker, packages, _, _ = _broker(tmp_path, requests=requests, quarantine=quarantine, profile=profile,
                                     signing=False, tool_rpc=server)
    with caplog.at_level(logging.WARNING, logger="jarvis.acquisition.promotion"):
        assert broker.restore_registrations() == 0
    assert "lookup is not offered" in caplog.text
    assert (await getattr(broker, away)("lookup"))["status"] in ("revoked", "uninstalled")
    assert (await server.handle({"tool": "lookup", "args": {}}))["result"] == {"by": "built-in"}


async def _package(tmp_path, server, name):
    requests, _request, package, profile, _receipt, quarantine = await _verified_artifact(tmp_path, name=name)
    broker, packages, _server, _market = _broker(tmp_path, requests=requests, quarantine=quarantine,
                                                 profile=profile, tool_rpc=server)
    return broker, packages, requests, quarantine, profile, package.artifact_id


# ── a tool that cannot work is not offered ───────────────────────────────────


async def test_execute_code_declares_its_sandbox_and_is_offered_only_with_one():
    box = SimpleNamespace(isolated=False)
    box.is_isolated = lambda: box.isolated
    orch, runtime = _hub(sandbox=box)
    assert "execute_code" in orch.tool_rpc.availability_checks()
    offered, ended = await _turn(runtime, "execute_code")
    assert "execute_code" not in offered and "time" in offered
    assert ended == "tool_not_allowed"          # a model that asks anyway is refused
    box.isolated = True
    orch.offer_cache.invalidate("execute_code")     # 30 seconds later
    offered, _ended = await _turn(runtime, "time")
    assert "execute_code" in offered


async def test_the_a2a_tools_that_reach_a_peer_appear_with_the_first_peer(monkeypatch):
    from agents.core.routers import a2a as route

    peers = []
    monkeypatch.setattr(route, "_a2a_registry", SimpleNamespace(outbound_peers=lambda: list(peers)))
    monkeypatch.setenv("JARVIS_A2A_ENABLED", "1")
    orch, runtime = _hub()
    reach = {"a2a_discover", "a2a_call", "a2a_orchestrate"}
    assert reach <= set(orch.tool_rpc.registered_capabilities())
    offered, ended = await _turn(runtime, "a2a_call")
    assert not reach & offered and "a2a_list" in offered and ended == "tool_not_allowed"
    peers.append({"peer_id": "desk", "name": "desk", "url": "https://peer.example/a2a"})
    offered, _ended = await _turn(runtime, "time")
    assert reach <= offered


def _offer(server, cache):
    resolver = tp.ToolProfileResolver(
        settings=lambda key, default: default, principal=lambda: Principal(channel="web", admin=True),
        origin=lambda: "generated", check_fns=server.availability_checks, check_cache=cache)
    offered, decision = resolver("jarvis", server.tools())
    return [row["name"] for row in offered], dict(decision.reasons)


async def test_the_check_belongs_to_one_registration():
    """Refused with it when malformed, gone with it when revoked, and a new registration
    under the name is judged by its own check, not by the old one's cached answer."""
    server, cache = ToolRPCServer(), tp.CheckFnCache()
    for bad in ("yes", 1, {"ready": True}):
        with pytest.raises(ValueError, match="available must be a zero-argument callable"):
            server.register_tool("lookup", lambda args: args, risk="read_only", available=bad)
    assert not server.allows("lookup")

    server.register_tool("lookup", lambda args: args, risk="read_only", available=lambda: True)
    assert _offer(server, cache) == (["lookup"], {})
    server.register_tool("lookup", lambda args: args, risk="read_only", available=lambda: 1 / 0, replace=True)
    assert _offer(server, cache) == ([], {"lookup": "backend_unavailable"})
    server.register_tool("lookup", lambda args: args, risk="read_only", replace=True)
    assert _offer(server, cache) == (["lookup"], {}) and server.availability_checks() == {}

    server.register_tool("other", lambda args: args, risk="read_only", available=lambda: False)
    await server.unregister_tool("other")
    server.register_tool("other", lambda args: args, risk="read_only")
    assert _offer(server, cache)[0] == ["lookup", "other"]
