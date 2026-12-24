"""Under ``enforce`` an approved desktop step or spoken message runs once, on its receipt.

The requests go in through the hub's own HTTP routes, the card is accepted through the decision
route, and policy, kernel, queue, worker and executor are the hub's own. Only the screen, the
loudspeaker and the speech engine are stand-ins.
"""

from __future__ import annotations

import json
import re
import sys
from importlib import import_module

import pytest

from agents.core.autonomy.mediation import MediationReceipt
from agents.core.autonomy.queue import TaskQueueError, TaskStatus
from agents.core.security import taint
from tests.support.task_kind_producers import ROOT, task_kind_sites
from tests.test_h287_desktop_caller_identity import DESKTOP_FLAGS, RAN, STEPS, _Driver
from tests.test_mediate_owner_approval_kinds import ADMIN, owner  # noqa: F401 — fixture
from tests.test_research_task_mediation import make_queue, rig  # noqa: F401 — fixture
from tests.test_speak_tool import media_env  # noqa: F401 — fixture


@pytest.fixture
def screen(monkeypatch):
    from agents.core.desktop_drivers import DriverChoice
    from agents.core.routers import multimodal

    for flag in DESKTOP_FLAGS:
        monkeypatch.setenv(flag, "1")
    driver = _Driver()
    monkeypatch.setattr(multimodal, "driver_for_host",
                        lambda *a, **k: DriverChoice(True, "test", driver=driver))
    return driver


@pytest.fixture
def hub(screen, media_env, owner, monkeypatch):  # noqa: F811
    """The hub over an ``enforce`` queue, with a screen and one loudspeaker."""
    from agents import web

    monkeypatch.setattr(web, "USER_TOKEN", "usr-cards")
    owner.screen, owner.media = screen, media_env
    return owner


def _ask(rig, tool):
    if tool == "desktop_run":
        path, body = "/api/desktop/run", {"steps": STEPS}
    else:
        path, body = "/api/toolrpc/call", {"tool": "speak", "args": {
            "text": "Dinner is ready.", "target": "kitchen"}}
    return rig.client.post(path, headers=ADMIN, json=body).json()


def _effects(rig, tool):
    if tool == "desktop_run":
        return list(rig.screen.calls)
    return [(op, device) for op, device, *_ in rig.media.driver.calls]


ONCE = {"desktop_run": RAN, "speak": [("play", "speaker-kitchen")]}
TOOLS = sorted(ONCE)


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", TOOLS)
async def test_an_approved_request_runs_once_on_its_own_receipt(hub, tool):
    asked = _ask(hub, tool)
    assert asked.get("reason") == "approval_required", asked
    task_id = asked["task_id"]
    card = hub.queue.get(task_id)
    assert (card.kind, card.status, card.autonomy_level) == (
        f"toolrpc.{tool}", TaskStatus.BLOCKED.value, "ask")
    receipt = MediationReceipt.from_dict(card.mediation_receipt)
    assert receipt.kind == card.kind
    assert hub.queue.verified_mediation_stats()["authorized_enqueue"] == 1

    await hub.worker.tick(limit=5)          # waiting is waiting
    assert _effects(hub, tool) == []

    answer = hub.client.post(f"/autonomy/tasks/{task_id}/decision", headers=ADMIN,
                             json={"action": "accept"})
    assert answer.status_code == 200, answer.text
    await hub.worker.tick(limit=5)
    done = hub.queue.get(task_id)
    assert done.status == TaskStatus.DONE.value and done.result["status"] == "ok", done.result
    assert _effects(hub, tool) == ONCE[tool]
    stats = hub.queue.verified_mediation_stats()
    assert stats["valid"] and stats["governed"] == 1

    # The receipt is spent: another pass, another accept or the finished row runs nothing.
    hub.client.post(f"/autonomy/tasks/{task_id}/decision", headers=ADMIN, json={"action": "accept"})
    await hub.worker.tick(limit=5)
    assert (await hub.worker.executor(done))["status"] == "refused"
    assert _effects(hub, tool) == ONCE[tool]


def _approve(rig, task_id):
    answer = rig.client.post(f"/autonomy/tasks/{task_id}/decision", headers=ADMIN,
                             json={"action": "accept"})
    assert answer.status_code == 200, answer.text


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", TOOLS)
async def test_the_emergency_stop_refuses_the_card_and_an_approved_run(hub, tool):
    hub.halted = True
    assert _ask(hub, tool)["reason"] in {"kernel_denied", "speak_kernel_denied"}
    assert hub.queue.list() == []
    hub.halted = False
    task_id = _ask(hub, tool)["task_id"]
    _approve(hub, task_id)
    hub.halted = True
    await hub.worker.tick(limit=5)
    assert _effects(hub, tool) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", TOOLS)
async def test_a_card_changed_after_the_accept_is_never_acted_on(hub, tool):
    task_id = _ask(hub, tool)["task_id"]
    _approve(hub, task_id)
    hub.queue._conn.execute(
        "UPDATE tasks SET payload=replace(replace(payload, 'Ready', 'Wiped'), 'Dinner', 'Nothing') "
        "WHERE id=?", (task_id,))
    hub.queue._conn.commit()
    await hub.worker.tick(limit=5)
    assert hub.queue.get(task_id).status == TaskStatus.QUARANTINED.value
    assert _effects(hub, tool) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("decided_by", ["policy", "kernel", "smart_approval", "aux_llm"])
@pytest.mark.parametrize("tool", TOOLS)
async def test_a_machine_that_accepts_the_card_moves_and_says_nothing(hub, tool, decided_by):
    task_id = _ask(hub, tool)["task_id"]
    hub.queue.transition(task_id, TaskStatus.APPROVED, decided_by=decided_by, decision="accept")
    await hub.worker.tick(limit=5)
    assert _effects(hub, tool) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", TOOLS)
async def test_an_accepted_row_run_outside_the_worker_does_nothing(hub, tool):
    """The one-use permit of the worker's own pass is needed, not only a row marked running."""
    task_id = _ask(hub, tool)["task_id"]
    _approve(hub, task_id)
    hub.queue._conn.execute("UPDATE tasks SET status='running' WHERE id=?", (task_id,))
    hub.queue._conn.commit()
    handler = hub.worker.executor.__self__._handlers[f"toolrpc.{tool}"]
    refused = await handler(hub.queue.get(task_id))
    assert refused["reason"] == "trusted_execution_required"
    assert _effects(hub, tool) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", TOOLS)
async def test_a_sub_agent_on_an_outside_channel_gets_a_marked_signed_card_that_runs(
    hub, tool, tmp_path
):
    from agents.core.action_origin import bind_action_origin, reset_action_origin
    from agents.core.subagents import SubAgentManager

    asked = {}

    async def child(task, session_id, agent):
        args = {"steps": STEPS} if tool == "desktop_run" else {
            "text": "Dinner is ready.", "target": "kitchen"}
        asked.update(await hub.orch.tool_rpc.handle({"tool": tool, "args": args}, actor=agent))
        return {"output": "asked"}

    manager = SubAgentManager(runner=child, cost_probe=dict, persist=False, halt_probe=lambda: None,
                              pause_path=tmp_path / "SPAWN_PAUSED", state_dir=tmp_path / "subagents")
    token = bind_action_origin("inbound")
    try:
        await manager.spawn("Help", agent="friday", parent="friday")
    finally:
        reset_action_origin(token)
    assert asked["reason"] == "approval_required", asked
    card = hub.queue.get(asked["task_id"])
    assert (card.agent, card.origin) == ("friday", "inbound")
    assert "asked by sub-agent" in card.title
    assert taint.is_tainted(card.payload) and card.mediation_receipt["verdict"] == "queue"
    _approve(hub, card.id)
    await hub.worker.tick(limit=5)
    assert hub.queue.get(card.id).result["status"] == "ok", hub.queue.get(card.id).result
    assert _effects(hub, tool) == ONCE[tool]


@pytest.mark.parametrize("kind", [f"toolrpc.{tool}{end}" for tool in TOOLS for end in (".extra", "s")]
                         + ["toolrpc.DESKTOP_RUN", "toolrpc.", "toolrpc.never_registered"])
def test_a_kind_that_only_resembles_a_tool_card_stays_refused(hub, kind):
    assert hub.queue.classify_mediation(kind) is None
    with pytest.raises(TaskQueueError, match="requires mediation"):
        hub.worker.govern_enqueue("jarvis", kind, "Card", {})
    assert hub.queue.list() == []


@pytest.mark.parametrize("text", ["x" * 17_000, "half an emoji \ud83d"])
def test_a_step_that_cannot_be_signed_says_so_and_leaves_no_card(hub, text):
    body = json.dumps({"steps": [{"action": "type", "args": {"name": "Title", "text": text}}]})
    answer = hub.client.post("/api/desktop/run", headers={**ADMIN, "Content-Type": "application/json"},
                             content=body).json()
    assert answer["reason"] == "request_cannot_be_signed" and "Shorten it" in answer["detail"]
    assert hub.queue.list() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("rung, kind", [("ask", "ambient.decision"), ("act_silently", "ambient.action")])
async def test_an_ambient_monitors_card_is_signed_and_touches_nothing(rig, rung, kind):  # noqa: F811
    from agents.core.ambient.contracts import AmbientDecision
    from agents.core.ambient.proposals import AmbientProposalSink
    from tests.test_h33_ladder_engine import _definition, _event

    definition, event = _definition(), _event("e1")
    task_id = AmbientProposalSink(rig.worker.govern_enqueue, generation_provider=lambda: 1)(
        AmbientDecision(
            decision_id="d1", monitor_id=definition.monitor_id, monitor_version=1,
            monitor_hash=definition.definition_hash, event_fingerprint=event.fingerprint,
            transition="alert", matched=True, reason="matched", decided_at=1.0,
            consent_generation=4, rung=rung,
            attention_mode="digest" if rung == "ask" else "none"), event, definition)
    task = rig.queue.get(task_id)
    assert (task.kind, task.mediation_receipt["kind"]) == (kind, kind)
    if task.status == TaskStatus.BLOCKED.value:
        await rig.worker.apply_decision(task_id, "accept", decided_by="owner")
    await rig.worker.tick(limit=5)
    assert rig.queue.get(task_id).result["status"] in {"noop", "revoked"}
    assert rig.outside == []


# ── no producer without a classification ─────────────────────────────────────────────────

def _registered(module, name):
    return lambda: getattr(import_module(module), name)


def _tools(names):
    return {f"toolrpc.{name}" for name in names}


def _irreversible_kinds():
    from agents.core.autonomy import irreversible

    return irreversible.kinds()


def _remediations():
    from agents.core.autonomy.observer import ServiceProbe, ServiceSpec

    (signal,) = ServiceProbe([ServiceSpec("web", 1, restart_cmd="x")], checker=lambda *_a: False)()
    return {signal.remediation.kind}


def _media_kinds():
    from agents.core.media_gen import KINDS

    return {f"media.{kind}" for kind in KINDS}


def _brokered(module, name):
    def kinds():
        broker = getattr(import_module(module), name)
        return {target["kind"] for target in broker(enqueue=lambda *a, **k: 1).targets()}
    return kinds


def _file_tools():
    from agents.core.file_tools import FILE_TOOL_SPECS

    return _tools(name for name, spec in FILE_TOOL_SPECS.items() if spec["gated"])


def _a2a_tools():
    from agents.core.a2a_outbound import SENDING_TOOLS

    return _tools(SENDING_TOOLS)


#: Producers that choose their kind while they run, and every kind they can choose.
CHOSEN_AT_RUN_TIME = {
    "agents/core/a2a_outbound.py::register_a2a_tools": _a2a_tools,
    "agents/core/autonomy/irreversible.py::enqueue": _irreversible_kinds,
    "agents/core/autonomy/observer.py::ProactiveObserver._submit": _remediations,
    "agents/core/autonomy_coordinator.py::AutonomyCoordinator._wire_agent_tool_runtime"
    "._file_mutation_intake": _file_tools,
    "agents/core/checkpoint_controller.py::CheckpointController.request":
        _registered("agents.core.checkpoint_controller", "CHECKPOINT_KINDS"),
    # The name comes from the MCP server the owner connected; this one stands for all of them.
    "agents/core/mcp/model_bridge.py::MCPModelBridge.sync":
        lambda: {"toolrpc.<a gated MCP tool>"},
    "agents/core/media_gen.py::MediaGenManager._queue_cloud": _media_kinds,
    "agents/core/routers/files.py::_queue": lambda: {"files.delete", "files.rename"},
    "agents/core/social.py::SocialBroker.request": _brokered("agents.core.social", "SocialBroker"),
    "agents/core/writeback.py::WriteBackBroker.request":
        _brokered("agents.core.writeback", "WriteBackBroker"),
}

#: Calls that pass on a kind somebody else named; an unclassified one is refused at intake.
PASSED_ON = {
    "agents/core/autonomy/company_runtime.py::_governed_intake": "looks the intake up",
    "agents/core/autonomy/company_supervisor.py::CompanySupervisor._arrange":
        "a step of the goal the owner approved",
    "agents/core/autonomy/jobs.py::JobRunner._task": "the kind written in the owner's job",
    "agents/core/autonomy_coordinator.py::AutonomyCoordinator._governed_enqueue": "the brokers' intake",
    "agents/core/autonomy_coordinator.py::AutonomyCoordinator._submit_job_task": "the jobs' intake",
    "agents/core/routers/autonomy.py::autonomy_submit": "the kind the administrator posted",
    "agents/core/tool_rpc.py::ToolRPCServer._handle": "each gated tool, found where it registers",
}

#: Real producers that ``enforce`` still refuses, by name, with the reason. Nothing is added
#: here to make the test pass: classify the kind (``kernel/registry.py``), and take the line out.
STILL_REFUSED = {
    "create_task": "mediate-remaining-producers",
    "media.image": "mediate-remaining-producers",
    "media.thumbnail": "mediate-remaining-producers",
    "media.video": "mediate-remaining-producers",
    "roompeer.invite": "mediate-remaining-producers",
    "roompeer.confirm": "mediate-remaining-producers",
    "roompeer.call": "mediate-remaining-producers",
    "toolrpc.a2a_call": "mediate-remaining-producers",
    "toolrpc.a2a_orchestrate": "mediate-remaining-producers",
    "toolrpc.channel_send": "mediate-remaining-producers",
    "toolrpc.<a gated MCP tool>": "mediate-remaining-producers",
    "identity.change": "nothing in the hub asks for one yet (see the test below)",
}


def _unclassified(sites):
    from agents.core.autonomy.queue import _canonical_mediation_classification as classification

    kinds = {}
    for site in sites:
        named = site.kinds if site.kinds is not None else CHOSEN_AT_RUN_TIME.get(site.where, tuple)()
        for kind in named:
            kinds.setdefault(kind, f"{site.where}:{site.line}")
    return kinds, {kind: where for kind, where in kinds.items() if classification(kind) is None}


def test_every_kind_the_program_can_queue_is_classified():
    """The kinds are read from the source, so a new producer shows up here by itself."""
    from agents.core.autonomy import goal_contract, irreversible
    from agents.core.autonomy_coordinator import _TRUSTED_TOOL_RPC_KINDS, NOTICE_KINDS
    from agents.core.permission_ledger import KIND as PERMISSION_KIND

    sites = task_kind_sites()
    chosen = {site.where for site in sites if site.kinds is None}
    unknown = sorted(chosen - set(CHOSEN_AT_RUN_TIME) - set(PASSED_ON))
    assert not unknown, f"say which kinds these can queue (CHOSEN_AT_RUN_TIME): {unknown}"
    assert sorted((set(CHOSEN_AT_RUN_TIME) | set(PASSED_ON)) - chosen) == [], "gone from the source"

    kinds, unclassified = _unclassified(sites)
    known = {*irreversible.kinds(), *_TRUSTED_TOOL_RPC_KINDS, *NOTICE_KINDS, PERMISSION_KIND,
             goal_contract.KIND}
    assert known <= set(kinds) | {"toolrpc.browser_run"}, "the scan lost a producer it used to see"
    assert set(unclassified) - set(STILL_REFUSED) == set(), (
        f"enforce refuses these; classify them in kernel/registry.py: {unclassified}")
    assert set(STILL_REFUSED) - set(unclassified) == set(), "classified by now: take these lines out"


def test_no_part_of_the_hub_asks_for_an_identity_change_yet():
    """The day one does, ``identity.change`` needs a classification like every other kind."""
    asking = [path.relative_to(ROOT).as_posix() for path in (ROOT / "agents").rglob("*.py")
              if path.name != "identity_manifest.py"
              and re.search(r"\bidentity_manifest\b", path.read_text(encoding="utf-8"))]
    assert asking == []


@pytest.mark.parametrize("source, kinds", [
    ("def f(q):\n    q.enqueue('a', 'brand.new', 'T', {})\n", {"brand.new"}),
    ("KIND = 'brand.new'\nclass B:\n    KIND = 'brand.newer'\n    def f(self, w):\n"
     "        w.submit(agent='a', kind=self.KIND, title='T', payload={})\n"
     "        w.anything(KIND, autonomy_level='ask', kind=KIND)\n", {"brand.new", "brand.newer"}),
    ("import asyncio\nfrom agents.core.autonomy import irreversible\nasync def f(o):\n"
     "    await asyncio.to_thread(irreversible.enqueue, o, 'brand.new', title='T')\n", {"brand.new"}),
    ("def f(server):\n    server.register_tool('brand_new', print, gated=True)\n", {"toolrpc.brand_new"}),
    ("def f(q, kind):\n    q.enqueue('a', kind, 'T', {})\n", None),
    ("def f(q, name):\n    q.enqueue('a', f'brand.{name}', 'T', {})\n", None),
])
def test_the_scan_sees_a_new_producer(tmp_path, monkeypatch, source, kinds):
    from tests.support import task_kind_producers

    path = tmp_path / "brand_new_producer.py"
    path.write_text(source, encoding="utf-8")
    monkeypatch.setattr(task_kind_producers, "ROOT", tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    found = task_kind_sites(path)
    sys.modules.pop("brand_new_producer", None)
    if kinds is None:
        assert [site.kinds for site in found] == [None]
        return
    assert set().union(*(site.kinds for site in found)) == kinds
    assert set(_unclassified(found)[1]) == kinds


def test_every_gated_tool_of_the_running_hub_is_found_by_the_scan(hub):
    """What is registered while the hub runs, against what was read from the source."""
    kinds, _open = _unclassified(task_kind_sites())
    gated = {name: spec for name, spec in hub.orch.tool_rpc._tools.items() if spec["gated"]}
    assert {"desktop_run", "speak"} <= set(gated)
    assert [name for name, spec in gated.items()
            if spec.get("gated_intake") is None and f"toolrpc.{name}" not in kinds] == []
