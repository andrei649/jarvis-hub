"""Owner-guarded, strict-local board drafts tracked in durable MissionStore workspaces."""

from __future__ import annotations

import asyncio
import copy
import json
import sqlite3
import threading
from contextlib import closing, suppress
from typing import Any

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from agents.core.app_state import get_orch
from agents.core.autonomy.missions import MissionError
from agents.core.llm.auxiliary_text import MAX_ONESHOT_CHARS
from agents.core.routers._deps import user_guard
from agents.core.routers.workshop_studio import _generate_revision, _validate_generated_content
from agents.core.web_helpers import nocache_json
from agents.core.workshop_studio import (
    WorkshopStudioError,
    get_workshop_store,
    validated_interaction,
)

router = APIRouter(tags=["workshop"], dependencies=[Depends(user_guard)])
_active: dict[int, asyncio.Task] = {}
_active_boards: dict[int, str] = {}
_launch_lock = asyncio.Lock()
_schema_lock = threading.Lock()
_prepared: set[str] = set()


def _result_db(missions):
    return sqlite3.connect(missions.db_path, timeout=5)


def _ensure_schema(missions) -> None:
    path = str(missions.db_path)
    if path in _prepared:
        return
    with _schema_lock:
        if path in _prepared:
            return
        with closing(_result_db(missions)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS board_task_results (
                task_id INTEGER PRIMARY KEY, board_id TEXT NOT NULL, card_id TEXT NOT NULL,
                binding TEXT NOT NULL, content TEXT NOT NULL, source_receipt TEXT NOT NULL)""")
            db.execute("CREATE INDEX IF NOT EXISTS board_task_results_board ON board_task_results(board_id, task_id DESC)")
        _prepared.add(path)


def _save_result(missions, task_id: int, binding: dict[str, Any], content: str, receipt: dict[str, Any]) -> None:
    _ensure_schema(missions)
    with closing(_result_db(missions)) as db, db:
        changed = db.execute("UPDATE board_task_results SET content=?, source_receipt=? WHERE task_id=? AND binding=? AND content=''",
                             (content, json.dumps(receipt, ensure_ascii=False), task_id,
                              json.dumps(binding, sort_keys=True))).rowcount
        if changed != 1:
            raise WorkshopStudioError("board_task_record_changed", 409)


def _register_task(missions, task_id: int, binding: dict[str, Any]) -> None:
    _ensure_schema(missions)
    with closing(_result_db(missions)) as db, db:
        db.execute("INSERT INTO board_task_results VALUES (?, ?, ?, ?, '', '{}')",
                   (task_id, binding["board_id"], binding["card_id"], json.dumps(binding, sort_keys=True)))


def _record(missions, task_id: int):
    _ensure_schema(missions)
    with closing(_result_db(missions)) as db:
        row = db.execute("SELECT binding, content, source_receipt FROM board_task_results WHERE task_id=?",
                         (task_id,)).fetchone()
    return (json.loads(row[0]), _result_from_row(row[1:])) if row else None


def _result_from_row(row) -> dict[str, Any] | None:
    return ({"content": row[0], "author": "workshop:strict-local", "source_receipt": json.loads(row[1])}
            if row[0] else None)


def _board_records(missions, board_id: str, limit: int):
    _ensure_schema(missions)
    with closing(_result_db(missions)) as db:
        rows = db.execute("SELECT task_id, binding, content, source_receipt FROM board_task_results WHERE board_id=? "
                          "ORDER BY task_id DESC LIMIT ?", (board_id, limit + 1)).fetchall()
    return [(row[0], json.loads(row[1]), _result_from_row(row[2:])) for row in rows]


class LaunchBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    card_id: str = Field(..., min_length=1, max_length=64)
    instruction: str = Field(..., min_length=1, max_length=2000)


def _mission_store():
    orch = get_orch()
    return getattr(orch, "missions", None) if orch else None


def _error(reason: str, status: int) -> JSONResponse:
    return JSONResponse({"ok": False, "error": reason}, status_code=status)


def _public(mission, binding: dict[str, Any], result: dict[str, Any] | None) -> dict[str, Any]:
    status = "interrupted" if mission.status == "active" and mission.id not in _active else mission.status
    return {"id": mission.id, "board_id": binding["board_id"], "card_id": binding["card_id"],
            "instruction": binding["instruction"], "status": status,
            "plan": [{"title": part["title"], "status": part["status"]} for part in mission.plan],
            "context": {"base_version": binding["base_version"], "base_content": binding["base_content"],
                        "source_receipt": binding["source_receipt"]},
            "result": result, "created_at": mission.created_at}


def _get_task(mission_id: int, board_id: str | None = None):
    missions = _mission_store()
    mission = missions.get(mission_id) if missions else None
    record = _record(missions, mission_id) if mission else None
    if record is None or board_id is not None and record[0]["board_id"] != board_id:
        raise WorkshopStudioError("board_task_not_found", 404)
    return missions, mission, *record


async def _generate(mission_id: int, compiled: dict[str, Any], llm_router) -> None:
    missions = _mission_store()
    try:
        content = await asyncio.wait_for(_generate_revision(llm_router, compiled), timeout=90)
        _validate_generated_content(content, compiled["kind"])
        if compiled.get("interactive"):
            content = validated_interaction(content, compiled["current_content"])
        if content == compiled["current_content"]:
            raise WorkshopStudioError("model_output_unchanged", 409)
        mission = await asyncio.to_thread(missions.get, mission_id)
        if mission and mission.status == "active":
            record = await asyncio.to_thread(_record, missions, mission_id)
            if record is None:
                raise WorkshopStudioError("board_task_record_missing", 409)
            binding, _ = record
            receipt = compiled["source_receipt"]
            await asyncio.to_thread(_save_result, missions, mission_id, binding, content, receipt)
            await asyncio.to_thread(missions.finish_step, mission_id, 0, result="Validated local draft stored for review")
            await asyncio.to_thread(missions.complete, mission_id)
    except asyncio.CancelledError:
        return
    except Exception:
        mission = await asyncio.to_thread(missions.get, mission_id) if missions else None
        if mission and mission.status == "active":
            with suppress(MissionError):
                await asyncio.to_thread(missions.fail, mission_id, reason="local_generation_failed")
    finally:
        _active.pop(mission_id, None)
        _active_boards.pop(mission_id, None)


@router.get("/api/workshop/boards/{board_id}/tasks")
async def board_tasks(board_id: str, limit: int = Query(30, ge=1, le=100)):
    missions = _mission_store()
    if not missions:
        return _error("missions_unavailable", 503)
    try:
        await asyncio.to_thread(get_workshop_store().get_board, board_id)
    except WorkshopStudioError as exc:
        return _error(exc.reason, exc.status_code)
    rows = await asyncio.to_thread(_board_records, missions, board_id, limit)
    visible = []
    for task_id, binding, result in rows[:limit]:
        mission = await asyncio.to_thread(missions.get, task_id)
        if mission is not None:
            visible.append(_public(mission, binding, result))
    return nocache_json({"ok": True, "tasks": visible,
                         "truncated": len(rows) > limit})


@router.post("/api/workshop/boards/{board_id}/tasks")
async def launch_board_task(board_id: str, body: LaunchBody):
    missions = _mission_store()
    orch = get_orch()
    if not missions or orch is None or getattr(orch, "llm_router", None) is None:
        return _error("local_model_unavailable", 503)
    try:
        compiled = await asyncio.to_thread(get_workshop_store().compile_refinement_prompt,
                                           board_id, instruction=body.instruction, card_id=body.card_id)
        if len(compiled["prompt"]) > MAX_ONESHOT_CHARS:
            raise WorkshopStudioError("refinement_context_too_large", 413)
    except WorkshopStudioError as exc:
        return _error(exc.reason, exc.status_code)
    async with _launch_lock:
        if sum(value == board_id for value in _active_boards.values()) >= 2:
            return _error("board_task_limit_reached", 429)
        binding = {"schema": 1, "board_id": board_id, "card_id": body.card_id,
                   "instruction": body.instruction.strip(), "base_version": compiled["expected_version"],
                   "base_content": compiled["current_content"],
                   "board_updated_at": compiled["expected_board_updated_at"],
                   "source_receipt": copy.deepcopy(compiled["source_receipt"])}
        mission = await asyncio.to_thread(missions.create, title="Workshop card draft",
                                          goal="Generate a local draft for explicit review.",
                                          plan=["Generate local draft", "Review and approve card change"],
                                          max_steps=3, max_seconds=120)
        await asyncio.to_thread(_register_task, missions, mission.id, binding)
        mission = await asyncio.to_thread(missions.start, mission.id)
        _active_boards[mission.id] = board_id
        _active[mission.id] = asyncio.create_task(_generate(mission.id, compiled, orch.llm_router))
    return nocache_json({"ok": True, "task": _public(mission, binding, None)}, status_code=201)


@router.get("/api/workshop/boards/{board_id}/tasks/{task_id}")
async def get_board_task(board_id: str, task_id: int):
    try:
        _, mission, binding, result = await asyncio.to_thread(_get_task, task_id, board_id)
    except WorkshopStudioError as exc:
        return _error(exc.reason, exc.status_code)
    return nocache_json({"ok": True, "task": _public(mission, binding, result)})


@router.post("/api/workshop/boards/{board_id}/tasks/{task_id}/cancel")
async def cancel_board_task(board_id: str, task_id: int):
    try:
        missions, mission, binding, result = await asyncio.to_thread(_get_task, task_id, board_id)
        if mission.status not in {"planned", "active", "paused"}:
            raise WorkshopStudioError("board_task_not_cancellable", 409)
        mission = await asyncio.to_thread(missions.cancel, task_id)
        worker = _active.get(task_id)
        if worker:
            worker.cancel()
    except WorkshopStudioError as exc:
        return _error(exc.reason, exc.status_code)
    except MissionError:
        return _error("board_task_not_cancellable", 409)
    return nocache_json({"ok": True, "task": _public(mission, binding, result)})


@router.post("/api/workshop/boards/{board_id}/tasks/{task_id}/approve")
async def approve_board_task(board_id: str, task_id: int):
    try:
        _, mission, binding, result = await asyncio.to_thread(_get_task, task_id, board_id)
        if mission.status != "done" or mission.plan[0]["status"] != "done":
            raise WorkshopStudioError("board_task_not_ready", 409)
        if result is None:
            raise WorkshopStudioError("board_task_result_unavailable", 409)
        receipt = result["source_receipt"]
        store = get_workshop_store()
        card = await asyncio.to_thread(store.apply_board_task, board_id, binding["card_id"],
                                       task_id=task_id, expected_board_updated_at=binding["board_updated_at"],
                                       expected_version=binding["base_version"], content=result["content"],
                                       instruction=binding["instruction"], source_receipt=receipt)
    except WorkshopStudioError as exc:
        return _error(exc.reason, exc.status_code)
    except (KeyError, ValueError, TypeError, AttributeError):
        return _error("board_task_result_unavailable", 409)
    return nocache_json({"ok": True, "card": card})
