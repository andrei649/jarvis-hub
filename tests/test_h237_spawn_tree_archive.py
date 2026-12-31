"""H237 — Save, reload and compare a completed delegation tree."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from agents.core.data_purge import _purge_everything_but_keep
from agents.core.subagents import SubAgentManager
from agents.core.worktree_commands import delegations_command


async def test_h237_save_reload_and_compare_completed_delegation_tree(tmp_path, monkeypatch):
    """H237 acceptance: save, reload and compare a completed delegation tree, including
    across a fresh manager restart, slash-command replay/diff, secret scrubbing, and
    data_purge erasure."""
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "data"))

    # Run 1: parent spawns two children, and child-1 spawns a nested grandchild.
    mgr_run1: SubAgentManager | None = None

    async def runner_v1(task: str, session_id: str, agent: str) -> dict:
        assert mgr_run1 is not None
        if "coordinate architecture" in task:
            sub = await mgr_run1.spawn("audit sql schema", agent="stark", model="ollama:qwen2.5-coder")
            assert sub["ok"] is True
            return {
                "output": "Architecture coordinated; token sk-ant-api03-" + "SECRETKEY12345" * 3,
                "usage": {"input_tokens": 120, "output_tokens": 45, "cost_usd": 0.0025},
            }
        if "audit sql schema" in task:
            return {
                "output": "Schema clean (3 tables)",
                "usage": {"input_tokens": 80, "output_tokens": 30, "cost_usd": 0.001},
            }
        return {
            "output": "Docs checked",
            "usage": {"input_tokens": 50, "output_tokens": 20, "cost_usd": 0.0005},
        }

    mgr_run1 = SubAgentManager(
        runner=runner_v1,
        max_concurrent=4,
        max_depth=4,
        halt_probe=lambda: None,
    )
    r1 = await mgr_run1.spawn("coordinate architecture", agent="veronica", model="ollama:llama3.3")
    r2 = await mgr_run1.spawn("verify release docs", agent="friday", model="ollama:llama3.3")
    assert r1["ok"] is True and r2["ok"] is True

    orch_1 = SimpleNamespace(subagents=mgr_run1, autonomy_queue=None)
    saved_msg = await delegations_command(SimpleNamespace(orch=orch_1, args="save tuesday-run"))
    assert "Saved delegation tree tuesday-run: 3 node(s), max depth 2" in saved_msg

    # Persisted file never stores raw secrets.
    tree_file = tmp_path / "data" / "subagents" / "trees" / "tuesday-run.json"
    assert tree_file.is_file()
    assert "SECRETKEY12345" not in tree_file.read_text(encoding="utf-8")

    # Run 2 (fresh manager after simulated restart): reload Run 1, execute a modified Run 2
    # where the nested SQL check fails on a different model and an extra smoke child runs,
    # save Run 2, and compare both trees side-by-side.
    mgr_run2: SubAgentManager | None = None

    async def runner_v2(task: str, session_id: str, agent: str) -> dict:
        assert mgr_run2 is not None
        if "coordinate architecture" in task:
            sub = await mgr_run2.spawn("audit sql schema", agent="stark", model="ollama:deepseek-r1")
            assert sub["ok"] is False or sub["status"] == "failed"
            return {
                "output": "Architecture halted on schema drift",
                "usage": {"input_tokens": 140, "output_tokens": 50, "cost_usd": 0.004},
            }
        if "audit sql schema" in task:
            raise RuntimeError("missing migration 0042")
        if "run smoke probe" in task:
            return {
                "output": "Smoke probe green",
                "usage": {"input_tokens": 40, "output_tokens": 15, "cost_usd": 0.0005},
            }
        return {
            "output": "Docs checked",
            "usage": {"input_tokens": 50, "output_tokens": 20, "cost_usd": 0.0005},
        }

    mgr_run2 = SubAgentManager(
        runner=runner_v2,
        max_concurrent=4,
        max_depth=4,
        halt_probe=lambda: None,
    )
    orch_2 = SimpleNamespace(subagents=mgr_run2, autonomy_queue=None)

    # Reload Run 1 from disk on the fresh manager (its _spawns is empty!).
    reloaded = mgr_run2.load_tree("tuesday-run")
    assert reloaded["tree_id"] == "tuesday-run"
    assert reloaded["totals"]["node_count"] == 3
    assert reloaded["totals"]["max_depth"] == 2
    assert len(reloaded["hierarchy"]) == 2
    assert len(reloaded["hierarchy"][0]["children"]) == 1
    assert reloaded["hierarchy"][0]["children"][0]["goal"] == "audit sql schema"

    replay_text = await delegations_command(SimpleNamespace(orch=orch_2, args="load tuesday-run"))
    assert "Delegation tree tuesday-run" in replay_text
    assert "audit sql schema" in replay_text

    await mgr_run2.spawn("coordinate architecture", agent="veronica", model="ollama:llama3.3")
    await mgr_run2.spawn("verify release docs", agent="friday", model="ollama:llama3.3")
    await mgr_run2.spawn("run smoke probe", agent="friday", model="ollama:llama3.3")
    saved_2 = mgr_run2.save_tree("thursday-run")
    assert saved_2["totals"]["node_count"] == 4

    listed = mgr_run2.list_trees()
    assert {row["tree_id"] for row in listed} == {"tuesday-run", "thursday-run"}
    trees_text = await delegations_command(SimpleNamespace(orch=orch_2, args="trees"))
    assert "tuesday-run" in trees_text and "thursday-run" in trees_text

    diff = mgr_run2.diff_trees("tuesday-run", "thursday-run")
    assert diff["identical"] is False
    assert diff["unchanged_count"] == 1  # "verify release docs" stayed identical
    assert [n["goal"] for n in diff["added"]] == ["run smoke probe"]
    assert diff["removed"] == []
    changed_by_goal = {item["goal"]: item["changes"] for item in diff["changed"]}
    assert set(changed_by_goal) == {"coordinate architecture", "audit sql schema"}
    assert changed_by_goal["audit sql schema"]["status"] == {"left": "done", "right": "failed"}
    assert changed_by_goal["audit sql schema"]["model"] == {
        "left": "ollama:qwen2.5-coder",
        "right": "ollama:deepseek-r1",
    }
    assert diff["totals_delta"]["node_count"] == 1
    assert diff["totals_delta"]["cost_usd"] == pytest.approx(0.001)

    diff_text = await delegations_command(
        SimpleNamespace(orch=orch_2, args="diff tuesday-run thursday-run")
    )
    assert "tuesday-run vs thursday-run: different" in diff_text
    assert "+ " in diff_text and "run smoke probe" in diff_text
    assert "audit sql schema" in diff_text

    # Reject path-traversal ids and verify Forget-Me data_purge removes archived trees completely.
    with pytest.raises(ValueError):
        mgr_run2.load_tree("../escape")
    _purge_everything_but_keep(tmp_path / "data")
    assert not (tmp_path / "data" / "subagents" / "trees").exists()
    assert mgr_run2.list_trees() == []


async def test_h237_refuses_saving_while_a_child_is_still_running(tmp_path, monkeypatch):
    import asyncio

    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "data"))
    gate = asyncio.Event()
    started = asyncio.Event()

    async def slow_runner(task: str, session_id: str, agent: str) -> dict:
        started.set()
        await gate.wait()
        return {"output": "finished"}

    mgr = SubAgentManager(runner=slow_runner, max_concurrent=2, halt_probe=lambda: None)
    bg = await mgr.spawn_background("long task", agent="stark")
    assert bg["ok"] is True
    await asyncio.wait_for(started.wait(), 2.0)
    try:
        with pytest.raises(ValueError, match="running"):
            mgr.save_tree("mid-flight")
    finally:
        gate.set()
        for _ in range(50):
            if mgr.stats()["active"] == 0:
                break
            await asyncio.sleep(0.02)
    saved = mgr.save_tree("settled-flight")
    assert saved["totals"]["node_count"] == 1
