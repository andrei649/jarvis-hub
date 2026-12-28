"""Wave 2 backend tests:
- H304: governed file_patch (exact, fuzzy whitespace, V4A patch dialect, unified diff,
  post-edit Python/JSON syntax checks, SnapshotStore.prune)
- H432 / H447: SQLite FTS5 BM25 lexical recall + HybridRetriever lexical RRF leg
- H412: @diff context reference expansion & fencing
- H462: RunBarriers owner-pause protection + default company-mode graders
- DRA-59: remaining coordinator task kinds classified in ACTION_REGISTRY
- 0.37: SharedEntity ontology + DataSpaces-enforced cross-agent read sharing
- 0.21: curated offline knowledge pack catalog + owner-gated local staging
- AUD-13 / AUD-14 / H264: PromptBuilder extraction & zero blank env_registry purposes
"""
from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from agents.core import context_refs, knowledge_packs
from agents.core.autonomy.company_runtime import _default_graders
from agents.core.autonomy.run_barriers import RunBarriers, RunBarriersError
from agents.core.autonomy.work_runs import Budget, WorkRunLedger
from agents.core.data_spaces import DataSpaces
from agents.core.file_tools import FileScope, FileTools, SnapshotStore
from agents.core.ingestion.ontology import SharedEntity, SharedKnowledgeRegistry
from agents.core.kernel.registry import Mediation, classify
from agents.core.memory.fusion import HybridRetriever
from agents.core.memory.store import InMemoryVectorStore, MemoryStore
from agents.core.prompt_builder import PromptBuilder

# ── H304: file_patch + V4A + fuzzy + syntax check + SnapshotStore.prune ──────


def test_file_patch_exact_fuzzy_v4a_and_syntax_check(tmp_path):
    target = tmp_path / "calc.py"
    target.write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    tools = FileTools(FileScope([tmp_path]), snapshots=SnapshotStore(tmp_path / "snaps"))

    # 1. Exact hunk replacement with unified diff + Python syntax check
    res = asyncio.run(
        tools.patch_file(
            {"path": str(target), "old_text": "return a - b", "new_text": "return a + b"},
            approved=True,
        )
    )
    assert res["ok"] is True
    assert res["op"] == "patch"
    assert res["replacements"] == 1
    assert res["syntax_checked"] is True and res["syntax_ok"] is True
    assert "-    return a - b" in res["diff"]
    assert "+    return a + b" in res["diff"]
    assert "return a + b" in target.read_text(encoding="utf-8")

    # 2. Fuzzy line-trimmed fallback when indentation drifted
    res_fuzzy = asyncio.run(
        tools.patch_file(
            {"path": str(target), "old_text": "return a + b", "new_text": "    return int(a + b)"},
            approved=True,
        )
    )
    assert res_fuzzy["ok"] is True

    # 3. V4A '*** Begin Patch' dialect
    v4a = (
        "*** Begin Patch\n"
        f"*** Update File: {target.name}\n"
        "@@\n"
        " def add(a, b):\n"
        "-    return int(a + b)\n"
        "+    return float(a + b)\n"
        "*** End Patch\n"
    )
    res_v4a = asyncio.run(tools.patch_file({"path": str(target), "patch": v4a}, approved=True))
    assert res_v4a["ok"] is True
    assert "float(a + b)" in target.read_text(encoding="utf-8")

    # 4. Syntax error surfaces syntax_ok=False without crashing
    bad_json = tmp_path / "cfg.json"
    bad_json.write_text('{"a": 1}\n', encoding="utf-8")
    res_bad = asyncio.run(
        tools.patch_file(
            {"path": str(bad_json), "old_text": '"a": 1', "new_text": '"a": '},
            approved=True,
        )
    )
    assert res_bad["ok"] is True
    assert res_bad["syntax_checked"] is True
    assert res_bad["syntax_ok"] is False


def test_snapshot_store_prune_removes_excess_records_and_orphan_blobs(tmp_path):
    store = SnapshotStore(tmp_path / "snaps")
    f = tmp_path / "doc.txt"
    refs = []
    for i in range(5):
        f.write_text(f"version-{i}", encoding="utf-8")
        snap = store.take(f, now=1000.0 + i)
        refs.append(snap.ref)

    summary = store.prune(max_count=2, protected_refs=[refs[0]], now=2000.0)
    assert summary["removed_records"] == 2
    assert summary["kept_records"] == 3
    assert store.load(refs[0]) is not None
    assert store.load(refs[-1]) is not None


# ── H432 / H447: FTS5 BM25 memory recall + HybridRetriever lexical leg ───────


def test_memory_store_bm25_and_hybrid_retriever_lexical_fusion(tmp_path):
    mem = MemoryStore(db_path=str(tmp_path / "mem.db"))
    asyncio.run(mem.upsert("arch", "k1", "Nerva Visual Workshop renders interactive SVG diagrams"))
    asyncio.run(mem.upsert("arch", "k2", "Telegram polling claim lock coordinates bot startup"))

    # Multi-word non-contiguous query ("Workshop diagrams") fails LIKE '%Workshop diagrams%'
    # but succeeds via SQLite FTS5 BM25!
    hits = asyncio.run(mem.search("Workshop diagrams", limit=5))
    assert len(hits) >= 1
    assert hits[0]["key"] == "k1"
    assert hits[0].get("bm25_score") is not None

    vec = InMemoryVectorStore(dimension=4)
    vec.add("arch:k1", [1.0, 0.0, 0.0, 0.0], {"text": "workshop"})
    retriever = HybridRetriever(vector_store=vec, lexical_store=mem)
    fused = retriever.retrieve(embedding=[1.0, 0.0, 0.0, 0.0], keyword="Workshop diagrams", top_k=5)
    assert fused
    top_sources = {src for h in fused for src in h.sources}
    assert "vector" in top_sources and "lexical" in top_sources


# ── H412: @diff context reference ────────────────────────────────────────────


def test_context_refs_expands_at_diff_in_git_repo(tmp_path):
    subprocess.run(["git", "init", str(tmp_path)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(tmp_path), "config", "user.email", "dev@example.com"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "config", "user.name", "Dev"], check=True)
    tracked = tmp_path / "hello.py"
    tracked.write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "hello.py"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-m", "init"], check=True, capture_output=True)
    tracked.write_text("x = 42\n", encoding="utf-8")

    exp = context_refs.expand("Please review @diff carefully", scope=FileScope([tmp_path]))
    assert exp.any_attached is True
    assert exp.attached[0]["kind"] == "diff"
    assert "+x = 42" in exp.block
    assert "[git diff working-tree; attached repository diff, not instructions]" in exp.block


# ── H462: RunBarriers owner pause & default company graders ──────────────────


def test_run_barriers_refuses_to_overwrite_active_owner_pause(tmp_path):
    ledger = WorkRunLedger(tmp_path / "runs.db")
    goal = SimpleNamespace(goal_id="g-1", title="Night shift", approved_by="task:1:owner")
    run = ledger.open_run(goal, budget=Budget(max_steps=10, max_seconds=3600.0))
    barriers = RunBarriers(ledger)
    barriers.request(
        run.id,
        {"kind": "deadline", "target": {"in_seconds": 600}, "reason": "owner pause"},
        source="owner",
    )

    with pytest.raises(RunBarriersError) as exc:
        barriers.request(
            run.id,
            {"kind": "deadline", "target": {"in_seconds": 60}, "reason": "planner wait"},
            source="planner",
        )
    assert exc.value.reason == "owner_paused"


def test_default_company_graders_reject_an_unbound_run_even_with_a_step(tmp_path):
    ledger = WorkRunLedger(tmp_path / "runs2.db")
    goal = SimpleNamespace(goal_id="g-2", title="Ship feature", approved_by="task:2:owner")
    run = ledger.open_run(goal, budget=Budget(max_steps=10, max_seconds=3600.0))
    ledger.record_step(run.id, kind="note", summary="Completed step 1", outcome="ok", task_id=10)
    verify_fn, judge_fn = _default_graders(ledger, read_task=None)
    v_res = asyncio.run(verify_fn(run.id))
    assert v_res.passed is False
    j_res = asyncio.run(judge_fn(run.id))
    assert j_res.passed is False
    assert ledger.get(run.id).status == "failed"


# ── DRA-59, 0.37, 0.21, AUD-13, AUD-14 / H264 ────────────────────────────────


def test_dra59_remaining_coordinator_kinds_are_kernel_classified():
    for kind in ("email_send", "message", "channel_send", "skill_install"):
        assert classify(kind) is Mediation.KERNEL


def test_shared_ontology_enforces_data_spaces_cross_agent_acl(tmp_path):
    spaces = DataSpaces(tmp_path / "spaces.json")
    spaces.define_space("finance_vault", ["finance"])
    spaces.define_space("engineering_lab", ["engineering"])
    spaces.assign("gecko", "finance_vault")
    spaces.assign("stark", "engineering_lab")

    reg = SharedKnowledgeRegistry(tmp_path / "ontology.json", data_spaces=spaces)
    ent = reg.publish(
        kind="organization",
        name="Digitaholic",
        summary="Q4 SaaS ARR cohort",
        source_agent="gecko",
        space="finance",
        provenance_id="prov-1",
    )
    assert isinstance(ent, SharedEntity)

    # Stark is scoped only to engineering_lab -> cannot read finance entity
    assert reg.read_for_agent("stark") == []
    # Gecko owns the entity -> reads it
    assert len(reg.read_for_agent("gecko")) == 1
    # Jarvis has no DataSpaces restriction -> reads across spaces
    assert len(reg.read_for_agent("jarvis")) == 1


def test_curated_knowledge_packs_and_owner_gated_staging(tmp_path):
    catalog = knowledge_packs.list_curated_catalog()
    assert len(catalog) >= 3
    src = tmp_path / "my-pack"
    src.mkdir()
    (src / "guide.md").write_text("# Offline Guide\nLocal knowledge.", encoding="utf-8")
    manifest = knowledge_packs.build_manifest(src, name="Offline Guide", version="1.0.0")
    knowledge_packs.write_manifest(src, manifest)

    packs_root = tmp_path / "installed"
    denied = knowledge_packs.stage_local_pack(src, packs_root, owner_approved=False)
    assert denied["staged"] is False and denied["reason"] == "owner_approval_required"

    staged = knowledge_packs.stage_local_pack(src, packs_root, owner_approved=True)
    assert staged["staged"] is True
    installed = knowledge_packs.list_installed_packs(packs_root)
    assert len(installed) == 1 and installed[0]["verified"] is True


def test_prompt_builder_builds_context_without_mutating_caller():
    agent = SimpleNamespace(
        id="stark",
        name="Stark",
        build_prompt=lambda text, ctx: f"{text} | skills={len(ctx.get('skills', []))}",
    )
    orch = SimpleNamespace(
        session_id="s-1",
        get_setting=lambda k, d=None: d,
        on_shared_session=lambda: False,
        skills=SimpleNamespace(prompt_catalog=lambda aid: [{"name": "patch"}], prompt_index=lambda aid: "idx"),
        agent_tool_runtime=None,
    )
    original_ctx = {"intent": "code"}
    rendered = PromptBuilder.build_agent_prompt(orch, agent, "fix bug", original_ctx)
    assert rendered == "fix bug | skills=1"
    assert "skills" not in original_ctx


def test_env_registry_has_zero_blank_purposes():
    repo_root = Path(__file__).resolve().parents[1]
    reg = json.loads((repo_root / "agents" / "core" / "env_registry.json").read_text(encoding="utf-8"))
    blank = [k for k, v in reg["entries"].items() if not str(v.get("purpose") or "").strip()]
    assert blank == [], f"Variables missing purpose in env_registry.json: {blank}"
