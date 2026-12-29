"""Direct model memory batches wait for approval and retain exact write semantics."""

from types import SimpleNamespace

import pytest

from agents.core import memory_tool
from agents.core.autonomy.action_approvals import ActionApprovalQueue
from agents.core.cognition.memory import CoreMemory
from agents.core.learning.memory_proposals import MemoryProposalStore
from agents.core.orchestrator import Orchestrator
from agents.core.tool_rpc import ToolRPCServer


class Audit:
    def __init__(self):
        self.rows = []

    def record(self, **row):
        self.rows.append(row)


class Ledger:
    def __init__(self):
        self.calls = []

    def stage_direct(self, orch, **kwargs):
        self.calls.append(kwargs)
        return {"ok": True, "pending": True, "proposal_id": "mp-test", "applied": False}


@pytest.fixture
def rig(tmp_path, monkeypatch):
    living = SimpleNamespace(core=CoreMemory(path=tmp_path / "core.json"),
                             user_core=CoreMemory(path=tmp_path / "user.json"))
    living.core.put("project uses Python")
    living.user_core.put("prefers green tea")
    audit = Audit()
    ledger = Ledger()
    orch = SimpleNamespace(memory_proposals=ledger, conversation_clean=lambda: True)
    server = ToolRPCServer()
    undo = memory_tool.UndoStore(tmp_path / "undo.json")
    monkeypatch.setattr(memory_tool, "UNDO", undo)
    monkeypatch.setattr("agents.core.learning.memory_proposals.write_approval_required", lambda: True)
    monkeypatch.setattr("agents.core.learning.memory_proposals.stage_direct",
                        lambda orch, **kwargs: ledger.stage_direct(orch, **kwargs), raising=False)
    memory_tool.register_memory_tool(server, living=lambda: living, audit=lambda: audit,
                                     posture=lambda: "operator/owner", origin=lambda: "generated",
                                     orchestrator=lambda: orch, store=undo)
    return SimpleNamespace(living=living, audit=audit, ledger=ledger, server=server, undo=undo)


async def call(rig, operations):
    result = await rig.server.handle({"tool": "memory", "args": {"operations": operations}}, actor="jarvis")
    assert result["ok"] is True
    return result["result"]


@pytest.mark.asyncio
async def test_gate_stages_exact_batch_without_writing(rig):
    batch = [
        {"action": "replace", "target": "memory", "old_text": "uses Python", "text": "project uses Rust"},
        {"action": "remove", "target": "user", "old_text": "green tea"},
        {"action": "add", "target": "user", "text": "prefers black tea"},
    ]
    reply = await call(rig, batch)
    assert reply["pending"] is True and reply["applied"] is False and reply["proposal_id"] == "mp-test"
    assert reply["note"].startswith("nothing saved")
    assert rig.living.core.list() == ["project uses Python"]
    assert rig.living.user_core.list() == ["prefers green tea"]
    assert rig.audit.rows == [] and rig.undo.recent() == []
    staged = rig.ledger.calls[0]
    assert staged["origin"] == "memory_tool" and staged["actor"] == "jarvis"
    assert staged["operations"] == [
        {"action": "replace", "target": "memory", "text": "project uses Rust", "old_text": "project uses Python"},
        {"action": "remove", "target": "user", "text": "", "old_text": "prefers green tea"},
        {"action": "add", "target": "user", "text": "prefers black tea"},
    ]
    assert len(staged["before"]) == 64


@pytest.mark.asyncio
async def test_gate_keeps_noop_immediate_and_refuses_unavailable_review(rig, monkeypatch):
    noop = await call(rig, [{"action": "add", "target": "memory", "text": "project uses Python"}])
    assert noop["changed"] == [] and "pending" not in noop and rig.ledger.calls == []
    monkeypatch.setattr("agents.core.learning.memory_proposals.stage_direct",
                        lambda _orch, **_kwargs: {"ok": False, "reason": "memory_approval_unavailable"})
    refused = await call(rig, [{"action": "add", "target": "memory", "text": "new model note"}])
    assert refused["ok"] is False and refused["reason"] == "memory_approval_unavailable"
    assert rig.living.core.list() == ["project uses Python"] and rig.audit.rows == []


@pytest.mark.asyncio
async def test_approved_batch_uses_undo_and_rejects_replay(rig):
    await call(rig, [{"action": "replace", "target": "memory", "old_text": "uses Python",
                      "text": "project uses Rust"}])
    staged = rig.ledger.calls[0]
    first = memory_tool.apply_reviewed_batch(rig.living, staged["operations"], staged["before"],
                                             audit=rig.audit, actor="jarvis")
    assert first["outcome"] == "changed" and first["undo_ref"]
    assert rig.living.core.list() == ["project uses Rust"]
    assert len(rig.audit.rows) == 1 and rig.audit.rows[0]["action"] == "memory.write"
    assert memory_tool.apply_reviewed_batch(rig.living, staged["operations"], staged["before"],
                                            audit=rig.audit, actor="jarvis")["outcome"] == "stale"
    assert len(rig.audit.rows) == 1
    memory_tool.undo(first["undo_ref"], living=rig.living, audit=rig.audit, store=rig.undo)
    assert rig.living.core.list() == ["project uses Python"]


@pytest.mark.asyncio
async def test_approved_batch_rejects_changed_target_and_preserves_other_targets(rig):
    await call(rig, [{"action": "remove", "target": "user", "old_text": "green tea"}])
    staged = rig.ledger.calls[0]
    rig.living.user_core.put("prefers coffee")
    result = memory_tool.apply_reviewed_batch(rig.living, staged["operations"], staged["before"],
                                              audit=rig.audit, actor="jarvis")
    assert result["outcome"] == "stale"
    assert rig.living.user_core.list() == ["prefers green tea", "prefers coffee"]
    assert rig.audit.rows == []


@pytest.fixture
def integrated(tmp_path, monkeypatch):
    from agents.core import safe_mode

    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    monkeypatch.setattr(safe_mode, "enabled", lambda: False)
    monkeypatch.setattr("agents.core.learning.memory_proposals.write_approval_required", lambda: True)
    undo = memory_tool.UndoStore(tmp_path / "undo.json")
    monkeypatch.setattr(memory_tool, "UNDO", undo)
    living = SimpleNamespace(core=CoreMemory(path=tmp_path / "core.json"),
                             user_core=CoreMemory(path=tmp_path / "user.json"))
    living.core.put("project uses Python")
    audit = Audit()
    orch = Orchestrator.__new__(Orchestrator)
    orch.cognition = SimpleNamespace(sub_enabled=lambda key: key == "memory_enabled",
                                     module=lambda key: living)
    orch.get_setting = lambda key, default=None: default
    orch.intent_log = audit
    orch.action_approvals = ActionApprovalQueue(tmp_path / "actions.json")
    ledger_path = tmp_path / "learning" / "memory_proposals.json"
    ledger_path.parent.mkdir()
    orch.memory_proposals = MemoryProposalStore(ledger_path)
    orch._session_id_default = "web-1"
    orch.memory_proposals.admit("web-1")                    # a clean conversation: only the switch holds
    server = ToolRPCServer()
    memory_tool.register_memory_tool(server, living=lambda: living, audit=lambda: audit,
                                     posture=lambda: "operator/owner", origin=lambda: "generated",
                                     orchestrator=lambda: orch, store=undo)
    return SimpleNamespace(living=living, audit=audit, orch=orch, server=server,
                           ledger_path=ledger_path, tmp_path=tmp_path, undo=undo)


@pytest.mark.asyncio
async def test_real_owner_decision_applies_batch_once_with_private_card_and_undo(integrated):
    reply = await call(integrated, [{"action": "replace", "target": "memory",
                                     "old_text": "uses Python", "text": "project uses Rust"}])
    assert reply["pending"] and integrated.living.core.list() == ["project uses Python"]
    record = integrated.orch.memory_proposals.get(reply["proposal_id"])
    card = integrated.orch.action_approvals.get(record["card"])
    assert "project uses Rust" in str(record) and "project uses Rust" not in str(card)
    decided = await integrated.orch.decide_memory_proposal(reply["proposal_id"], True)
    assert decided["status"] == "applied" and decided["applied"] is True
    assert integrated.living.core.list() == ["project uses Rust"]
    ref = decided["proposal"]["undo_ref"]
    assert ref and len(integrated.audit.rows) == 1
    assert "project uses Rust" not in str(integrated.audit.rows)
    memory_tool.undo(ref, living=integrated.living, audit=integrated.audit, store=integrated.undo)
    assert integrated.living.core.list() == ["project uses Python"]


@pytest.mark.asyncio
async def test_real_queue_decision_survives_restart_and_replay_does_not_repeat(integrated):
    reply = await call(integrated, [{"action": "remove", "target": "memory", "old_text": "uses Python"}])
    rec = integrated.orch.memory_proposals.get(reply["proposal_id"])
    integrated.orch.action_approvals.decide(rec["card"], True, by="admin")
    integrated.orch.memory_proposals = MemoryProposalStore(integrated.ledger_path)
    integrated.orch.action_approvals = ActionApprovalQueue(integrated.tmp_path / "actions.json")
    assert (await integrated.orch.settle_memory_proposals())["applied"] == 1
    assert integrated.living.core.list() == []
    assert (await integrated.orch.settle_memory_proposals())["applied"] == 0
    assert len(integrated.audit.rows) == 1


@pytest.mark.asyncio
async def test_safe_mode_blocks_a_previously_staged_memory_change(integrated, monkeypatch):
    reply = await call(integrated, [{"action": "replace", "target": "memory",
                                     "old_text": "uses Python", "text": "project uses Rust"}])
    assert reply["pending"]
    monkeypatch.setattr("agents.core.safe_mode.enabled", lambda: True)
    decided = await integrated.orch.decide_memory_proposal(reply["proposal_id"], True)
    assert decided["status"] == "failed"
    assert decided["proposal"]["operations"][0]["outcome"] == "blocked"
    assert integrated.living.core.list() == ["project uses Python"]
    assert integrated.audit.rows == []


@pytest.mark.asyncio
async def test_real_approval_rejects_stale_replacement(integrated):
    reply = await call(integrated, [{"action": "replace", "target": "memory",
                                     "old_text": "uses Python", "text": "project uses Rust"}])
    integrated.living.core.put("a later owner note")
    decided = await integrated.orch.decide_memory_proposal(reply["proposal_id"], True)
    assert decided["status"] == "failed" and decided["proposal"]["operations"][0]["outcome"] == "stale"
    assert integrated.living.core.list() == ["project uses Python", "a later owner note"]
    assert integrated.audit.rows == []


@pytest.mark.asyncio
async def test_source_receipt_change_alone_makes_approved_batch_stale(integrated):
    reply = await call(integrated, [{"action": "replace", "target": "memory",
                                     "old_text": "uses Python", "text": "project uses Rust"}])
    receipt = {"session_id": "source-chat", "turn": 0, "revision": "a" * 64, "role": "user"}
    assert integrated.living.core.compare_and_set(["project uses Python"], ["project uses Python"],
                                                    sources={"project uses Python": receipt})
    decided = await integrated.orch.decide_memory_proposal(reply["proposal_id"], True)
    assert decided["status"] == "failed" and decided["proposal"]["operations"][0]["outcome"] == "stale"
    assert integrated.living.core.source_for("project uses Python") == receipt
    assert integrated.audit.rows == []


@pytest.mark.asyncio
async def test_exact_review_can_replace_legacy_fact_longer_than_model_old_text_limit(integrated):
    old = "legacy " + "x" * 320
    integrated.living.core.put(old)
    reply = await call(integrated, [{"action": "replace", "target": "memory",
                                     "old_text": "legacy ", "text": "legacy updated"}])
    record = integrated.orch.memory_proposals.get(reply["proposal_id"])
    assert record["operations"][0]["old_text"] == old
    decided = await integrated.orch.decide_memory_proposal(reply["proposal_id"], True)
    assert decided["status"] == "applied"
    assert old not in integrated.living.core.list() and "legacy updated" in integrated.living.core.list()
