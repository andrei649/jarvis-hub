"""WP-18 / L8177: single-claim continuation of lost sub-agent transcripts + capability failure diagnostics."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

import pytest

from agents.core import estop
from agents.core.autonomy.queue import TaskQueue
from agents.core.observability import capability_registry as cr
from agents.core.observability import reality_harness as rh
from agents.core.observability.reality_evidence import explain_verdict
from agents.core.observability.reality_harness import RealityCase, run_reality
from agents.core.subagents import SubAgentManager


@pytest.fixture(autouse=True)
def _clean_state():
    estop.disengage()
    cr.clear_verifications()
    yield
    estop.disengage()
    cr.clear_verifications()


def _manager(runner, root: Path, *, store: TaskQueue) -> SubAgentManager:
    return SubAgentManager(
        runner=runner,
        store=store,
        pause_path=root / "pause" / "SPAWN_PAUSED",
        state_dir=root / "subagents",
    )


@pytest.mark.asyncio
async def test_competing_dispatchers_resume_two_lost_child_transcripts_once_and_skip_completed(tmp_path):
    db_path = str(tmp_path / "autonomy.db")
    boot1_queue = TaskQueue(db_path).initialize()
    hang = asyncio.Event()
    calls: list[tuple[str, str]] = []

    async def boot1_runner(task: str, session_id: str, agent: str):
        calls.append(("boot1", task))
        if task.startswith("lost-"):
            await hang.wait()
        return {"output": f"completed:{task}"}

    boot1 = _manager(boot1_runner, tmp_path, store=boot1_queue)
    done_1 = await boot1.spawn_background("done-1", agent="howard")
    done_2 = await boot1.spawn_background("done-2", agent="frigga")
    lost_1 = await boot1.spawn_background("lost-1", agent="howard")
    lost_2 = await boot1.spawn_background("lost-2", agent="frigga")

    for target in (done_1, done_2):
        for _ in range(100):
            await asyncio.sleep(0.01)
            if boot1_queue.delegation_get(target["delegation_id"])["status"] == "done":
                break
        assert boot1_queue.delegation_get(target["delegation_id"])["status"] == "done"

    # Simulate crash of boot1: two independent dispatchers reconnect to the same durable store.
    q_a = TaskQueue(db_path).initialize()
    q_b = TaskQueue(db_path).initialize()
    try:
        resumed_calls: list[tuple[str, str]] = []

        def make_resume_runner(label: str):
            async def _runner(task: str, session_id: str, agent: str):
                assert "YOU ALREADY STARTED THIS TASK" in task and "recorded no tool call" in task      # H401
                resumed_calls.append((label, task.split("\n")[0]))
                await asyncio.sleep(0.02)
                return {"output": f"resumed:{label}:{task}"}

            return _runner

        disp_a = _manager(make_resume_runner("disp-a"), tmp_path, store=q_a)
        disp_b = _manager(make_resume_runner("disp-b"), tmp_path, store=q_b)

        recovered = disp_a.recover(now=time.time() + 1000)
        assert {r["delegation_id"] for r in recovered} == {lost_1["delegation_id"], lost_2["delegation_id"]}

        all_ids = [
            done_1["delegation_id"],
            done_2["delegation_id"],
            lost_1["delegation_id"],
            lost_2["delegation_id"],
        ]
        outcomes = await asyncio.gather(
            *(disp_a.resume_lost(did, consumer="disp-a") for did in all_ids),
            *(disp_b.resume_lost(did, consumer="disp-b") for did in all_ids),
        )

        # Completed children are never re-run by either dispatcher.
        done_outcomes = [o for o in outcomes if o.get("original_delegation_id") in {done_1["delegation_id"], done_2["delegation_id"]}
                         or o.get("id") in {done_1["delegation_id"], done_2["delegation_id"]}]
        assert len(done_outcomes) == 4
        assert all(o["ok"] is False and o["reason"] == "not_lost" for o in done_outcomes)

        # Each of the two lost children is claimed and executed by exactly one dispatcher.
        succeeded = [o for o in outcomes if o.get("ok") is True]
        rejected_dups = [o for o in outcomes if o.get("reason") == "already_resumed"]
        assert len(succeeded) == 2
        assert len(rejected_dups) == 2
        assert sorted(task for _, task in resumed_calls) == ["lost-1", "lost-2"]

        for orig in (lost_1, lost_2):
            orig_row = q_a.delegation_get(orig["delegation_id"])
            assert orig_row["status"] == "lost"
            new_did = orig_row["resumed_by"]
            assert new_did
            cont_row = q_a.delegation_get(new_did)
            assert cont_row is not None
            assert cont_row["status"] == "done"
            assert cont_row["resumed_from"] == orig["delegation_id"]

            # Transcript preserves original start, explicit resumed marker, and final completion in sequence.
            tr = disp_a.transcript(orig["delegation_id"])
            assert tr is not None
            event_types = [e["type"] for e in tr["events"]]
            assert event_types == ["start", "resumed", "end"]
            seqs = [e["seq"] for e in tr["events"]]
            assert seqs == [1, 2, 3]
            assert tr["status"] == "done"
    finally:
        hang.set()
        await asyncio.sleep(0.05)
        q_a.close()
        q_b.close()
        boot1_queue.close()


@pytest.mark.asyncio
async def test_format_reality_failures_names_unexpected_capability_ref_and_detail():
    async def ok_probe():
        return True

    async def seam_probe():
        return False

    async def boom_probe():
        raise RuntimeError("transient socket reset")

    cases = [
        RealityCase("tool:echo", "tool-echo", "echo holds", ok_probe),
        RealityCase("skill:Weather Intel", "skill-weather", "seam stays seam", seam_probe),
        RealityCase("component:flaky_rail", "component-flaky-rail", "rail holds", boom_probe),
    ]
    result = await run_reality(cases, promote=False)
    assert [r["ref"] for r in result["results"]] == [
        "reality-v1:tool-echo",
        "reality-v1:skill-weather",
        "reality-v1:component-flaky-rail",
    ]
    diag = rh.format_reality_failures(result, excusable={"skill:Weather Intel"})
    assert "component:flaky_rail" in diag
    assert "reality-v1:component-flaky-rail" in diag
    assert "transient socket reset" in diag
    assert "skill:Weather Intel" not in diag
    assert "tool:echo" not in diag

    verdict = explain_verdict({
        "cases": [
            {
                "capability_id": "component:flaky_rail",
                "name": "component-flaky-rail",
                "ref": "reality-v1:component-flaky-rail",
                "passed": False,
                "skipped": False,
                "detail": "probe error: transient socket reset",
            }
        ],
        "expected_seam_failures": [],
        "owner_live_not_exercised": [],
    })
    blob = "\n".join(verdict["lines"])
    assert "reality-v1:component-flaky-rail" in blob
    assert "transient socket reset" in blob
