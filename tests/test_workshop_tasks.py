"""WP-10: durable, bounded Workshop task generation and guarded approval."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from agents.core.autonomy.missions import MissionStore
from agents.core.llm.auxiliary_text import AuxiliaryBackendFailure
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
        cancelled_correction = await client.post(
            f"{base}/{second_id}/correction",
            json={"action": "save", "expected_revision": 0, "text": "Recover after stop"},
        )
        assert cancelled_correction.json()["task"]["correction"] == {
            "revision": 1, "text": "Recover after stop", "status": "held",
        }
        assert "owned source" not in missions.get(first_id).goal
        for index in range(510):
            missions.create(title=f"Unrelated {index}")
        listed = (await client.get(base)).json()["tasks"]
        assert first_id in {task["id"] for task in listed}
    assert workshop_tasks._record(missions, second_id)[0]["_correction"]["status"] == "held"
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


@pytest.mark.asyncio
async def test_correction_is_durable_scoped_and_used_only_after_validated_result(monkeypatch, tmp_path):
    boards = WorkshopStudioStore(tmp_path / "boards.json")
    board = boards.create_board(title="Task board")
    other = boards.create_board(title="Other board")
    card = boards.add_card(board["id"], title="Card", content="original")
    missions = MissionStore(str(tmp_path / "missions.db"), str(tmp_path / "artifacts")).initialize()
    monkeypatch.setattr(workshop_tasks, "get_orch", lambda: SimpleNamespace(missions=missions, llm_router=object()))
    monkeypatch.setattr(workshop_tasks, "get_workshop_store", lambda: boards)
    entered, release = asyncio.Event(), asyncio.Event()
    prompts = []

    async def generate(_router, compiled):
        prompts.append(compiled["prompt"])
        entered.set()
        await release.wait()
        compiled["source_receipt"]["models"] = [{"model": "local-test"}]
        return "revised"

    monkeypatch.setattr(workshop_tasks, "_generate_revision", generate)
    app = FastAPI()
    app.include_router(workshop_tasks.router)
    app.dependency_overrides[workshop_tasks.user_guard] = lambda: None
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        base = f"/api/workshop/boards/{board['id']}/tasks"
        key = "a" * 64
        launched = await client.post(base, json={"card_id": card["id"], "instruction": "Improve", "return_key": key})
        assert launched.status_code == 201
        task = launched.json()["task"]
        task_id = task["id"]
        assert task["return_key"] == key
        assert task["correction"] == {"revision": 0, "text": "", "status": "empty"}
        await entered.wait()
        endpoint = f"{base}/{task_id}/correction"
        assert (await client.post(endpoint, json={"action": "save", "expected_revision": 0, "text": "  Follow note  "})).json()["task"]["correction"] == {"revision": 1, "text": "Follow note", "status": "held"}
        assert (await client.post(endpoint, json={"action": "save", "expected_revision": 0, "text": "stale"})).status_code == 409
        assert (await client.post(endpoint, json={"action": "return", "expected_revision": 1, "return_key": key})).status_code == 409
        assert (await client.get(f"/api/workshop/boards/{other['id']}/tasks/{task_id}")).status_code == 404
        assert (await client.post(f"/api/workshop/boards/{other['id']}/tasks/{task_id}/correction", json={"action": "discard", "expected_revision": 1})).status_code == 404
        release.set()
        for _ in range(100):
            state = (await client.get(f"{base}/{task_id}")).json()["task"]
            if state["status"] == "done":
                break
            await asyncio.sleep(.01)
        assert state["status"] == "done"
        assert state["correction"] == {"revision": 1, "text": "Follow note", "status": "held"}
        assert all("Follow note" not in prompt for prompt in prompts)
        assert (await client.post(endpoint, json={"action": "return", "expected_revision": 1, "return_key": "b" * 64})).status_code == 409
        returned = await client.post(endpoint, json={"action": "return", "expected_revision": 1, "return_key": key})
        assert returned.json()["task"]["correction"] == {"revision": 2, "text": "Follow note", "status": "returned"}
        assert "no-store" in returned.headers["cache-control"]
        assert (await client.post(endpoint, json={"action": "return", "expected_revision": 2, "return_key": key})).status_code == 409
        assert (await client.post(endpoint, json={"action": "discard", "expected_revision": 2})).json()["task"]["correction"] == {"revision": 3, "text": "", "status": "discarded"}
    assert workshop_tasks._record(missions, task_id)[0]["_correction"] == {"revision": 3, "text": "", "status": "discarded"}
    missions.close()


@pytest.fixture
def retry_gate(monkeypatch):
    waiting, release = asyncio.Event(), asyncio.Event()

    async def pause(_delay):
        waiting.set()
        await asyncio.wait_for(release.wait(), 10)

    monkeypatch.setattr(workshop_tasks, "sleep", pause)
    return waiting, release


@pytest.mark.asyncio
async def test_transient_retry_uses_latest_held_correction_once(monkeypatch, tmp_path, retry_gate):
    boards = WorkshopStudioStore(tmp_path / "boards.json")
    board = boards.create_board(title="Task board")
    card = boards.add_card(board["id"], title="Card", content="original")
    missions = MissionStore(str(tmp_path / "missions.db"), str(tmp_path / "artifacts")).initialize()
    monkeypatch.setattr(workshop_tasks, "get_orch", lambda: SimpleNamespace(missions=missions, llm_router=object()))
    monkeypatch.setattr(workshop_tasks, "get_workshop_store", lambda: boards)
    calls = []

    async def generate(_router, compiled):
        calls.append(compiled["prompt"])
        if len(calls) == 1:
            raise AuxiliaryBackendFailure("offline")
        compiled["source_receipt"]["models"] = [{"model": "local-test"}]
        return "revised"

    monkeypatch.setattr(workshop_tasks, "_generate_revision", generate)
    waiting, release = retry_gate
    app = FastAPI()
    app.include_router(workshop_tasks.router)
    app.dependency_overrides[workshop_tasks.user_guard] = lambda: None
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        base = f"/api/workshop/boards/{board['id']}/tasks"
        task_id = (await client.post(base, json={"card_id": card["id"], "instruction": "Improve"})).json()["task"]["id"]
        endpoint = f"{base}/{task_id}"
        await asyncio.wait_for(waiting.wait(), 10)
        state = (await client.get(endpoint)).json()["task"]
        assert state["retry_pending"] is True
        assert (await client.post(endpoint + "/correction", json={"action": "save", "expected_revision": 0, "text": "Use fresh detail"})).status_code == 200
        worker = workshop_tasks._active[task_id]
        release.set()
        await asyncio.wait_for(worker, 10)
        state = (await client.get(endpoint)).json()["task"]
        assert state["status"] == "done"
        assert len(calls) == 2 and "Use fresh detail" in calls[1]
        assert state["retry_pending"] is False
        assert state["correction"] == {"revision": 2, "text": "Use fresh detail", "status": "used"}
        assert state["result"]["source_receipt"]["correction_revision"] == 1
    missions.close()


@pytest.mark.asyncio
async def test_planned_correction_survives_restart_and_is_used_after_execute(monkeypatch, tmp_path):
    boards = WorkshopStudioStore(tmp_path / "boards.json")
    board = boards.create_board(title="Task board")
    card = boards.add_card(board["id"], title="Card", content="original")
    missions = MissionStore(str(tmp_path / "missions.db"), str(tmp_path / "artifacts")).initialize()
    monkeypatch.setattr(workshop_tasks, "get_orch", lambda: SimpleNamespace(missions=missions, llm_router=object()))
    monkeypatch.setattr(workshop_tasks, "get_workshop_store", lambda: boards)
    calls = []

    async def generate(_router, compiled):
        calls.append(compiled["prompt"])
        compiled["source_receipt"]["models"] = [{"model": "local-test"}]
        return "revised"

    monkeypatch.setattr(workshop_tasks, "_generate_revision", generate)
    app = FastAPI()
    app.include_router(workshop_tasks.router)
    app.dependency_overrides[workshop_tasks.user_guard] = lambda: None
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        base = f"/api/workshop/boards/{board['id']}/tasks"
        key = "a" * 64
        task_id = (await client.post(base, json={"card_id": card["id"], "instruction": "Improve", "mode": "plan_first", "return_key": key})).json()["task"]["id"]
        endpoint = f"{base}/{task_id}"
        saved = await client.post(endpoint + "/correction", json={"action": "save", "expected_revision": 0, "text": "Keep the heading"})
        assert saved.json()["task"]["correction"]["status"] == "held"
        assert (await client.post(endpoint + "/correction", json={"action": "return", "expected_revision": 1, "return_key": key})).status_code == 409
        assert workshop_tasks._record(missions, task_id)[0]["_correction"]["text"] == "Keep the heading"
        executed = await client.post(endpoint + "/execute", json={"expected_revision": 1})
        assert executed.status_code == 200
        assert executed.json()["task"]["correction"]["text"] == "Keep the heading"
        for _ in range(100):
            state = (await client.get(endpoint)).json()["task"]
            if state["status"] == "done":
                break
            await asyncio.sleep(.01)
        assert state["status"] == "done"
        assert "Keep the heading" in calls[0]
        assert state["correction"] == {"revision": 2, "text": "Keep the heading", "status": "used"}
        assert state["result"]["source_receipt"]["correction_revision"] == 1
    missions.close()


def test_existing_task_record_migrates_to_empty_correction(tmp_path):
    missions = MissionStore(str(tmp_path / "missions.db"), str(tmp_path / "artifacts")).initialize()
    mission = missions.create(title="Old task")
    with sqlite3.connect(missions.db_path) as db:
        db.execute("""CREATE TABLE board_task_results (
            task_id INTEGER PRIMARY KEY, board_id TEXT NOT NULL, card_id TEXT NOT NULL,
            binding TEXT NOT NULL, content TEXT NOT NULL, source_receipt TEXT NOT NULL,
            plan_state TEXT NOT NULL DEFAULT '')""")
        db.execute("INSERT INTO board_task_results VALUES (?, ?, ?, ?, '', '{}', '')",
                   (mission.id, "board", "card", json.dumps({"board_id": "board", "card_id": "card"})))
    workshop_tasks._prepared.discard(str(missions.db_path))
    assert workshop_tasks._record(missions, mission.id)[0]["_correction"] == {
        "revision": 0, "text": "", "status": "empty",
    }
    missions.close()


@pytest.mark.asyncio
async def test_failed_retry_keeps_unconfirmed_correction(monkeypatch, tmp_path, retry_gate):
    boards = WorkshopStudioStore(tmp_path / "boards.json")
    board = boards.create_board(title="Task board")
    card = boards.add_card(board["id"], title="Card", content="original")
    missions = MissionStore(str(tmp_path / "missions.db"), str(tmp_path / "artifacts")).initialize()
    monkeypatch.setattr(workshop_tasks, "get_orch", lambda: SimpleNamespace(missions=missions, llm_router=object()))
    monkeypatch.setattr(workshop_tasks, "get_workshop_store", lambda: boards)
    attempts = []

    async def fail(_router, compiled):
        attempts.append(compiled["prompt"])
        raise AuxiliaryBackendFailure("offline")

    monkeypatch.setattr(workshop_tasks, "_generate_revision", fail)
    waiting, release = retry_gate
    app = FastAPI()
    app.include_router(workshop_tasks.router)
    app.dependency_overrides[workshop_tasks.user_guard] = lambda: None
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        base = f"/api/workshop/boards/{board['id']}/tasks"
        task_id = (await client.post(base, json={"card_id": card["id"], "instruction": "Improve"})).json()["task"]["id"]
        endpoint = f"{base}/{task_id}"
        await asyncio.wait_for(waiting.wait(), 10)
        state = (await client.get(endpoint)).json()["task"]
        assert state["retry_pending"]
        assert (await client.post(endpoint + "/correction", json={"action": "save", "expected_revision": 0, "text": "Try this"})).status_code == 200
        worker = workshop_tasks._active[task_id]
        release.set()
        await asyncio.wait_for(worker, 10)
        state = (await client.get(endpoint)).json()["task"]
        assert state["status"] == "failed"
        assert len(attempts) == 2 and "Try this" in attempts[1]
        assert state["correction"] == {"revision": 1, "text": "Try this", "status": "held"}
        assert state["result"] is None
    missions.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(("budget", "expected_calls"), [(0, 0), (90, 1)])
async def test_generation_deadline_does_not_start_a_late_retry(monkeypatch, tmp_path, budget, expected_calls):
    boards = WorkshopStudioStore(tmp_path / "boards.json")
    board = boards.create_board(title="Task board")
    card = boards.add_card(board["id"], title="Card", content="original")
    missions = MissionStore(str(tmp_path / "missions.db"), str(tmp_path / "artifacts")).initialize()
    monkeypatch.setattr(workshop_tasks, "get_orch", lambda: SimpleNamespace(missions=missions, llm_router=object()))
    monkeypatch.setattr(workshop_tasks, "get_workshop_store", lambda: boards)
    monkeypatch.setattr(workshop_tasks, "_GENERATION_DEADLINE", budget)
    calls = []

    async def hang(_router, compiled):
        calls.append(compiled["prompt"])
        raise TimeoutError("local generation expired")

    monkeypatch.setattr(workshop_tasks, "_generate_revision", hang)
    app = FastAPI()
    app.include_router(workshop_tasks.router)
    app.dependency_overrides[workshop_tasks.user_guard] = lambda: None
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        base = f"/api/workshop/boards/{board['id']}/tasks"
        task_id = (await client.post(base, json={"card_id": card["id"], "instruction": "Improve"})).json()["task"]["id"]
        for _ in range(100):
            state = (await client.get(f"{base}/{task_id}")).json()["task"]
            if state["status"] == "failed":
                break
            await asyncio.sleep(.01)
        assert state["status"] == "failed"
        assert state["result"] is None and state["retry_pending"] is False
        assert len(calls) == expected_calls
    missions.close()
