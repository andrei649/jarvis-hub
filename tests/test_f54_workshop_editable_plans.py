"""F54 (D01): editable multi-step execution plans in Workshop Board Tasks."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from agents.core.autonomy.missions import MissionStore
from agents.core.routers import workshop_tasks
from agents.core.workshop_studio import WorkshopStudioStore


@pytest.mark.asyncio
async def test_plan_first_task_edit_reorder_disable_note_cas_and_execute_with_restart_persistence(
    monkeypatch,
    tmp_path,
):
    boards = WorkshopStudioStore(tmp_path / "boards.json")
    board = boards.create_board(
        title="Plan mode board",
        context_refs=[{"kind": "file", "ref": "metrics.txt", "excerpt": "Q4 ARR 120000 RON"}],
    )
    card = boards.add_card(board["id"], title="Quarterly Brief", content="Draft v1")

    db_path = str(tmp_path / "missions.db")
    artifacts_path = str(tmp_path / "artifacts")
    missions = MissionStore(db_path, artifacts_path).initialize()
    state = {"missions": missions}
    monkeypatch.setattr(
        workshop_tasks,
        "get_orch",
        lambda: SimpleNamespace(missions=state["missions"], llm_router=object()),
    )
    monkeypatch.setattr(workshop_tasks, "get_workshop_store", lambda: boards)

    seen_prompts: list[str] = []

    async def generate(_router, compiled):
        seen_prompts.append(compiled["prompt"])
        compiled["source_receipt"]["models"] = [{"model": "local-plan-model"}]
        return "# Quarterly Brief\n\n- Q4 ARR: 120,000.00 RON"

    monkeypatch.setattr(workshop_tasks, "_generate_revision", generate)

    app = FastAPI()
    app.include_router(workshop_tasks.router)
    app.dependency_overrides[workshop_tasks.user_guard] = lambda: None

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        base = f"/api/workshop/boards/{board['id']}/tasks"
        launched = await client.post(
            base,
            json={
                "card_id": card["id"],
                "instruction": "1. Normalize section headers; 2. Add Q4 KPI summary; 3. Append internal scratchpad",
                "mode": "plan_first",
            },
        )
        assert launched.status_code == 201
        task = launched.json()["task"]
        task_id = task["id"]
        assert task["mode"] == "plan_first"
        assert task["status"] == "awaiting_plan_approval"
        assert task["plan_revision"] == 1
        assert task["approved_plan_revision"] is None
        assert len(task["steps"]) == 4
        assert seen_prompts == []

        # Reject disabling every step
        all_off = await client.put(
            f"{base}/{task_id}/plan",
            json={
                "expected_revision": 1,
                "steps": [
                    {"step_id": s["step_id"], "title": s["title"], "enabled": False}
                    for s in task["steps"]
                ],
            },
        )
        assert (all_off.status_code, all_off.json()["error"]) == (400, "plan_requires_enabled_step")

        # Reorder step-2 ahead of step-1, disable step-3, and attach steering note
        edited_steps = [
            {
                "step_id": "step-2",
                "title": "Synthesize Q4 ARR KPI summary",
                "description": "Summarize Q4 ARR from attached metrics.",
                "enabled": True,
                "note": "Format currency in RON with 2 decimals",
            },
            {
                "step_id": "step-1",
                "title": "Normalize Markdown H1/H2 headers",
                "description": "Ensure clean heading hierarchy.",
                "enabled": True,
                "note": "",
            },
            {
                "step_id": "step-3",
                "title": "Append internal scratchpad",
                "description": "Do not include internal notes.",
                "enabled": False,
                "note": "",
            },
        ]
        saved = await client.put(
            f"{base}/{task_id}/plan",
            json={"expected_revision": 1, "steps": edited_steps},
        )
        assert saved.status_code == 200
        updated = saved.json()["task"]
        assert updated["plan_revision"] == 2
        assert updated["status"] == "awaiting_plan_approval"
        assert [s["step_id"] for s in updated["steps"]] == ["step-2", "step-1", "step-3"]
        assert [s["status"] for s in updated["steps"]] == ["pending", "pending", "skipped"]

        # Stale CAS revision rejected on both PUT /plan and POST /execute
        stale_put = await client.put(
            f"{base}/{task_id}/plan",
            json={"expected_revision": 1, "steps": edited_steps},
        )
        assert (stale_put.status_code, stale_put.json()["error"]) == (409, "plan_revision_conflict")

        stale_exec = await client.post(
            f"{base}/{task_id}/execute",
            json={"expected_revision": 1},
        )
        assert (stale_exec.status_code, stale_exec.json()["error"]) == (409, "plan_revision_conflict")

    # Simulate hub restart before execution: awaiting_plan_approval and edited steps survive
    missions.close()
    workshop_tasks._prepared.discard(db_path)
    reopened = MissionStore(db_path, artifacts_path).initialize()
    state["missions"] = reopened

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        base = f"/api/workshop/boards/{board['id']}/tasks"
        rehydrated = (await client.get(f"{base}/{task_id}")).json()["task"]
        assert rehydrated["status"] == "awaiting_plan_approval"
        assert rehydrated["plan_revision"] == 2
        assert rehydrated["steps"][0]["note"] == "Format currency in RON with 2 decimals"
        assert rehydrated["steps"][2]["enabled"] is False

        started = await client.post(
            f"{base}/{task_id}/execute",
            json={"expected_revision": 2},
        )
        assert started.status_code == 200
        assert started.json()["task"]["approved_plan_revision"] == 2

        for _ in range(50):
            done = (await client.get(f"{base}/{task_id}")).json()["task"]
            if done["status"] == "done":
                break
            await asyncio.sleep(0.01)
        assert done["status"] == "done"
        assert [s["status"] for s in done["steps"]] == ["completed", "completed", "skipped"]
        assert len(seen_prompts) == 1
        prompt = seen_prompts[0]
        idx_kpi = prompt.index("Synthesize Q4 ARR KPI summary")
        idx_hdr = prompt.index("Normalize Markdown H1/H2 headers")
        assert idx_kpi < idx_hdr
        assert "Format currency in RON with 2 decimals" in prompt
        assert "Disabled steps (do NOT perform): Append internal scratchpad" in prompt

        # Plan is locked once approved/executed
        locked = await client.put(
            f"{base}/{task_id}/plan",
            json={"expected_revision": 2, "steps": edited_steps},
        )
        assert (locked.status_code, locked.json()["error"]) == (409, "task_plan_locked")

        # WP-10 draft approval gate applies cleanly and preserves plan provenance
        approved = await client.post(f"{base}/{task_id}/approve")
        assert approved.status_code == 200
        latest_ver = approved.json()["card"]["versions"][-1]
        assert latest_ver["content"] == "# Quarterly Brief\n\n- Q4 ARR: 120,000.00 RON"
        assert latest_ver["source_receipt"]["approved_plan_revision"] == 2
        assert [s["step_id"] for s in latest_ver["source_receipt"]["executed_steps"]] == [
            "step-2",
            "step-1",
        ]

    reopened.close()


@pytest.mark.asyncio
async def test_immediate_mode_default_remains_backward_compatible_and_plan_endpoints_refused(
    monkeypatch,
    tmp_path,
):
    boards = WorkshopStudioStore(tmp_path / "boards.json")
    board = boards.create_board(title="Immediate board")
    card = boards.add_card(board["id"], title="Card", content="v1")
    missions = MissionStore(str(tmp_path / "missions.db"), str(tmp_path / "artifacts")).initialize()
    monkeypatch.setattr(
        workshop_tasks,
        "get_orch",
        lambda: SimpleNamespace(missions=missions, llm_router=object()),
    )
    monkeypatch.setattr(workshop_tasks, "get_workshop_store", lambda: boards)

    async def generate(_router, compiled):
        compiled["source_receipt"]["models"] = [{"model": "local-immediate"}]
        return "v2"

    monkeypatch.setattr(workshop_tasks, "_generate_revision", generate)

    app = FastAPI()
    app.include_router(workshop_tasks.router)
    app.dependency_overrides[workshop_tasks.user_guard] = lambda: None

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        base = f"/api/workshop/boards/{board['id']}/tasks"
        launched = await client.post(base, json={"card_id": card["id"], "instruction": "Tighten prose"})
        assert launched.status_code == 201
        task_id = launched.json()["task"]["id"]
        assert launched.json()["task"]["mode"] == "immediate"

        for _ in range(50):
            current = (await client.get(f"{base}/{task_id}")).json()["task"]
            if current["status"] == "done":
                break
            await asyncio.sleep(0.01)
        assert current["status"] == "done"

        put_resp = await client.put(
            f"{base}/{task_id}/plan",
            json={"expected_revision": 1, "steps": [{"title": "Step", "enabled": True}]},
        )
        assert (put_resp.status_code, put_resp.json()["error"]) == (409, "task_plan_locked")

        exec_resp = await client.post(f"{base}/{task_id}/execute", json={"expected_revision": 1})
        assert (exec_resp.status_code, exec_resp.json()["error"]) == (
            409,
            "task_not_awaiting_plan_approval",
        )

    missions.close()
