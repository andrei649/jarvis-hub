"""WP-10: durable, bounded Workshop task generation and guarded approval."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from agents.core.autonomy.missions import MissionStore
from agents.core.routers import workshop_tasks
from agents.core.workshop_studio import WorkshopStudioStore


@pytest.mark.asyncio
async def test_two_board_tasks_cancel_one_and_reopen_approved_result_after_restart(monkeypatch, tmp_path):
    boards = WorkshopStudioStore(tmp_path / "boards.json")
    board = boards.create_board(title="Task board", context_refs=[{"kind": "file", "ref": "notes.txt", "excerpt": "owned source"}])
    first = boards.add_card(board["id"], title="First", content="old first")
    second = boards.add_card(board["id"], title="Second", content="old second")
    missions = MissionStore(str(tmp_path / "missions.db"), str(tmp_path / "artifacts")).initialize()
    orch = SimpleNamespace(missions=missions, llm_router=object())
    monkeypatch.setattr(workshop_tasks, "get_orch", lambda: orch)
    monkeypatch.setattr(workshop_tasks, "get_workshop_store", lambda: boards)
    blocked = asyncio.Event()

    async def generate(_router, compiled):
        compiled["source_receipt"]["models"] = [{"model": "local-test"}]
        if compiled["instruction"] == "Wait":
            await blocked.wait()
        return "revised first"

    monkeypatch.setattr(workshop_tasks, "_generate_revision", generate)
    app = FastAPI()
    app.include_router(workshop_tasks.router)
    app.dependency_overrides[workshop_tasks.user_guard] = lambda: None
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        base = f"/api/workshop/boards/{board['id']}/tasks"
        launched = await client.post(base, json={"card_id": first["id"], "instruction": "Improve"})
        waiting = await client.post(base, json={"card_id": second["id"], "instruction": "Wait"})
        assert launched.status_code == waiting.status_code == 201
        first_id, second_id = launched.json()["task"]["id"], waiting.json()["task"]["id"]
        assert (await client.post(f"{base}/{second_id}/cancel")).json()["task"]["status"] == "cancelled"
        for _ in range(50):
            ready = (await client.get(f"{base}/{first_id}")).json()["task"]
            if ready["status"] == "done":
                break
            await asyncio.sleep(.01)
        assert ready["status"] == "done"
        assert ready["result"]["content"] == "revised first"
        assert ready["context"]["source_receipt"]["sources"][0]["quote"] == "owned source"
        assert ready["result"]["source_receipt"]["models"] == [{"model": "local-test"}]
        assert boards.get_board(board["id"])["cards"][0]["versions"][-1]["content"] == "old first"
        approved = await client.post(f"{base}/{first_id}/approve")
        assert approved.status_code == 200
        assert approved.json()["card"]["versions"][-1]["content"] == "revised first"
        assert approved.json()["card"]["versions"][-1]["source_receipt"]["task_id"] == first_id
        assert (await client.post(f"{base}/{first_id}/approve")).status_code == 200
        assert len(boards.get_board(board["id"])["cards"][0]["versions"]) == 2
        assert (await client.post(f"{base}/{second_id}/approve")).status_code == 409
        assert "owned source" not in missions.get(first_id).goal
        for index in range(510):
            missions.create(title=f"Unrelated {index}")
        listed = (await client.get(base)).json()["tasks"]
        assert first_id in {task["id"] for task in listed}
    missions.close()
    script = (
        "import json,sys; from agents.core.autonomy.missions import MissionStore; "
        "from agents.core.routers.workshop_tasks import _record; "
        "store=MissionStore(sys.argv[1],sys.argv[2]).initialize(); "
        "record=_record(store,int(sys.argv[3])); "
        "print(json.dumps({'status':store.get(int(sys.argv[3])).status,'result':record[1]['content']})); "
        "store.close()"
    )
    result = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path / "missions.db"), str(tmp_path / "artifacts"), str(first_id)],
        cwd=Path(__file__).resolve().parents[1], env={**os.environ, "JARVIS_TESTING": "1"},
        text=True, capture_output=True, check=True,
    )
    assert json.loads(result.stdout.strip().splitlines()[-1]) == {"status": "done", "result": "revised first"}


@pytest.mark.asyncio
async def test_generic_mission_result_cannot_be_approved_as_generated(monkeypatch, tmp_path):
    boards = WorkshopStudioStore(tmp_path / "boards.json")
    board = boards.create_board(title="Task board")
    card = boards.add_card(board["id"], title="Card", content="original")
    missions = MissionStore(str(tmp_path / "missions.db"), str(tmp_path / "artifacts")).initialize()
    orch = SimpleNamespace(missions=missions, llm_router=object())
    monkeypatch.setattr(workshop_tasks, "get_orch", lambda: orch)
    monkeypatch.setattr(workshop_tasks, "get_workshop_store", lambda: boards)
    binding = {"schema": 1, "board_id": board["id"], "card_id": card["id"], "instruction": "Forge",
               "base_version": 1, "board_updated_at": boards.get_board(board["id"])["updated_at"], "source_receipt": {}}
    mission = missions.create(title=f"workshop-task:{board['id']}:{card['id']}", goal=json.dumps(binding),
                              plan=["Generate local draft"], max_steps=2)
    missions.start(mission.id)
    missions.finish_step(mission.id, 0, result=json.dumps({"content": "forged"}))
    missions.complete(mission.id)
    app = FastAPI()
    app.include_router(workshop_tasks.router)
    app.dependency_overrides[workshop_tasks.user_guard] = lambda: None
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(f"/api/workshop/boards/{board['id']}/tasks/{mission.id}/approve")
        assert (response.status_code, response.json()["error"]) == (404, "board_task_not_found")
        assert (await client.get(f"/api/workshop/boards/{board['id']}/tasks")).json()["tasks"] == []
    missions.close()


@pytest.mark.asyncio
async def test_board_task_approval_rejects_changed_board_inputs(monkeypatch, tmp_path):
    boards = WorkshopStudioStore(tmp_path / "boards.json")
    board = boards.create_board(title="Task board")
    card = boards.add_card(board["id"], title="Card", content="original")
    missions = MissionStore(str(tmp_path / "missions.db"), str(tmp_path / "artifacts")).initialize()
    monkeypatch.setattr(workshop_tasks, "get_orch", lambda: SimpleNamespace(missions=missions, llm_router=object()))
    monkeypatch.setattr(workshop_tasks, "get_workshop_store", lambda: boards)
    async def generate(_router, compiled):
        compiled["source_receipt"]["models"] = [{"model": "local-test"}]
        return "revised"
    monkeypatch.setattr(workshop_tasks, "_generate_revision", generate)
    app = FastAPI()
    app.include_router(workshop_tasks.router)
    app.dependency_overrides[workshop_tasks.user_guard] = lambda: None
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        base = f"/api/workshop/boards/{board['id']}/tasks"
        task_id = (await client.post(base, json={"card_id": card["id"], "instruction": "Improve"})).json()["task"]["id"]
        for _ in range(50):
            if (await client.get(f"{base}/{task_id}")).json()["task"]["status"] == "done":
                break
            await asyncio.sleep(.01)
        boards.mutate_comment(board["id"], card["id"], {"text": "Independent comment"})
        response = await client.post(f"{base}/{task_id}/approve")
        assert (response.status_code, response.json()["error"]) == (409, "board_changed_during_refinement")
        assert boards.get_board(board["id"])["cards"][0]["versions"][-1]["content"] == "original"
    missions.close()
