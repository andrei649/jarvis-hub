"""Owner-guarded, strict-local board drafts tracked in durable MissionStore workspaces."""

from __future__ import annotations

import asyncio
import copy
import json
import re
import sqlite3
import threading
from asyncio import sleep
from contextlib import closing, suppress
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from agents.core.app_state import get_orch
from agents.core.autonomy.missions import MissionError
from agents.core.llm.auxiliary_text import MAX_ONESHOT_CHARS, AuxiliaryBackendFailure
from agents.core.persistence.shared_file import one_writer
from agents.core.routers._deps import user_guard
from agents.core.routers.workshop_studio import _generate_revision, _validate_generated_content
from agents.core.security.store_seal import SealedConnection
from agents.core.web_helpers import nocache_json
from agents.core.workshop_studio import (
    WorkshopStudioError,
    get_workshop_store,
    validated_interaction,
)

router = APIRouter(tags=["workshop"], dependencies=[Depends(user_guard)])
_active: dict[int, asyncio.Task] = {}
_active_boards: dict[int, str] = {}
_retry_pending: set[int] = set()
_RETRY_DELAY = 4.0
_GENERATION_DEADLINE = 90.0
_launch_lock = asyncio.Lock()
_schema_lock = threading.Lock()
_plan_lock = threading.Lock()
_prepared: set[str] = set()

_STEP_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_CLAUSE_SPLIT_RE = re.compile(r"(?:\r?\n)+|(?:\s*;\s*)")
_STEP_PREFIX_RE = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s*")


def _result_db(missions):
    return sqlite3.connect(missions.db_path, timeout=5, factory=SealedConnection)


def _ensure_schema(missions) -> None:
    path = str(missions.db_path)
    if path in _prepared:
        return
    with _schema_lock:
        if path in _prepared:
            return
        with closing(_result_db(missions)) as db, one_writer(db):
            db.execute("""CREATE TABLE IF NOT EXISTS board_task_results (
                task_id INTEGER PRIMARY KEY, board_id TEXT NOT NULL, card_id TEXT NOT NULL,
                binding TEXT NOT NULL, content TEXT NOT NULL, source_receipt TEXT NOT NULL,
                plan_state TEXT NOT NULL DEFAULT '')""")
            cols = {row[1] for row in db.execute("PRAGMA table_info(board_task_results)").fetchall()}
            if "plan_state" not in cols:
                db.execute("ALTER TABLE board_task_results ADD COLUMN plan_state TEXT NOT NULL DEFAULT ''")
            if "correction_state" not in cols:
                db.execute("ALTER TABLE board_task_results ADD COLUMN correction_state TEXT NOT NULL DEFAULT ''")
            db.execute(
                "CREATE INDEX IF NOT EXISTS board_task_results_board "
                "ON board_task_results(board_id, task_id DESC)"
            )
        _prepared.add(path)


def _save_result(
    missions,
    task_id: int,
    binding: dict[str, Any],
    content: str,
    receipt: dict[str, Any],
    correction_revision: int | None = None,
) -> None:
    _ensure_schema(missions)
    with closing(_result_db(missions)) as db, db:
        changed = db.execute(
            "UPDATE board_task_results SET content=?, source_receipt=? "
            "WHERE task_id=? AND binding=? AND content=''",
            (
                content,
                json.dumps(receipt, ensure_ascii=False),
                task_id,
                json.dumps(binding, sort_keys=True),
            ),
        ).rowcount
        if changed != 1:
            raise WorkshopStudioError("board_task_record_changed", 409)
        if correction_revision is not None:
            row = db.execute("SELECT correction_state FROM board_task_results WHERE task_id=?", (task_id,)).fetchone()
            current = _parse_correction(row[0])
            if current["revision"] == correction_revision and current["status"] == "held":
                current.update(revision=correction_revision + 1, status="used")
                used = db.execute("UPDATE board_task_results SET correction_state=? WHERE task_id=? AND correction_state=?",
                                  (json.dumps(current, ensure_ascii=False), task_id, row[0])).rowcount
                if used != 1:
                    raise WorkshopStudioError("correction_revision_conflict", 409)


def _register_task(
    missions,
    task_id: int,
    binding: dict[str, Any],
    plan_state: dict[str, Any] | None = None,
) -> None:
    _ensure_schema(missions)
    encoded_plan = json.dumps(plan_state, ensure_ascii=False, sort_keys=True) if plan_state else ""
    with closing(_result_db(missions)) as db, db:
        db.execute(
            "INSERT INTO board_task_results "
            "(task_id, board_id, card_id, binding, content, source_receipt, plan_state) "
            "VALUES (?, ?, ?, ?, '', '{}', ?)",
            (
                task_id,
                binding["board_id"],
                binding["card_id"],
                json.dumps(binding, sort_keys=True),
                encoded_plan,
            ),
        )


def _parse_plan_state(raw: str | None) -> dict[str, Any] | None:
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _parse_correction(raw: str | None) -> dict[str, Any]:
    return json.loads(raw) if raw else {"revision": 0, "text": "", "status": "empty"}


def _correction(missions, task_id: int) -> dict[str, Any]:
    _ensure_schema(missions)
    with closing(_result_db(missions)) as db:
        row = db.execute("SELECT correction_state FROM board_task_results WHERE task_id=?", (task_id,)).fetchone()
    if row is None:
        raise WorkshopStudioError("board_task_not_found", 404)
    return _parse_correction(row[0])


def _change_correction(missions, task_id: int, body: CorrectionBody, returnable: bool, key: str | None) -> dict[str, Any]:
    _ensure_schema(missions)
    with closing(_result_db(missions)) as db, db:
        row = db.execute("SELECT correction_state FROM board_task_results WHERE task_id=?", (task_id,)).fetchone()
        if row is None:
            raise WorkshopStudioError("board_task_not_found", 404)
        current = _parse_correction(row[0])
        if current["revision"] != body.expected_revision:
            raise WorkshopStudioError("correction_revision_conflict", 409)
        updated = {**current, "revision": current["revision"] + 1}
        if body.action == "save":
            text = (body.text or "").strip()
            if not 1 <= len(text) <= 2000:
                raise WorkshopStudioError("invalid_correction_text", 400)
            updated.update(text=text, status="held")
        elif body.action == "return":
            if not returnable or not key or body.return_key != key or current["status"] != "held":
                raise WorkshopStudioError("correction_not_returnable", 409)
            updated["status"] = "returned"
        else:
            updated.update(text="", status="discarded")
        changed = db.execute("UPDATE board_task_results SET correction_state=? WHERE task_id=? AND correction_state=?",
                             (json.dumps(updated, ensure_ascii=False), task_id, row[0])).rowcount
        if changed != 1:
            raise WorkshopStudioError("correction_revision_conflict", 409)
    return updated


def _record(missions, task_id: int):
    _ensure_schema(missions)
    with closing(_result_db(missions)) as db:
        row = db.execute(
            "SELECT binding, content, source_receipt, plan_state, correction_state FROM board_task_results WHERE task_id=?",
            (task_id,),
        ).fetchone()
    if not row:
        return None
    binding = json.loads(row[0])
    result = _result_from_row(row[1:3])
    plan_state = _parse_plan_state(row[3])
    if plan_state is not None:
        binding = {**binding, "_plan_state": plan_state}
    binding["_correction"] = _parse_correction(row[4])
    return (binding, result)


def _result_from_row(row) -> dict[str, Any] | None:
    return (
        {
            "content": row[0],
            "author": "workshop:strict-local",
            "source_receipt": json.loads(row[1]),
        }
        if row[0]
        else None
    )


def _board_records(missions, board_id: str, limit: int):
    _ensure_schema(missions)
    with closing(_result_db(missions)) as db:
        rows = db.execute(
            "SELECT task_id, binding, content, source_receipt, plan_state, correction_state "
            "FROM board_task_results WHERE board_id=? ORDER BY task_id DESC LIMIT ?",
            (board_id, limit + 1),
        ).fetchall()
    out = []
    for row in rows:
        binding = json.loads(row[1])
        plan_state = _parse_plan_state(row[4])
        if plan_state is not None:
            binding = {**binding, "_plan_state": plan_state}
        binding["_correction"] = _parse_correction(row[5])
        out.append((row[0], binding, _result_from_row(row[2:4])))
    return out


def _strip_internal_binding(binding: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any] | None]:
    clean = dict(binding)
    plan_state = clean.pop("_plan_state", None)
    clean.pop("_correction", None)
    return clean, plan_state if isinstance(plan_state, dict) else None


def _decompose_instruction_steps(
    instruction: str,
    *,
    card_title: str,
    card_kind: str,
    has_sources: bool,
) -> list[dict[str, Any]]:
    raw_parts = [
        _STEP_PREFIX_RE.sub("", chunk).strip()
        for chunk in _CLAUSE_SPLIT_RE.split(instruction.strip())
    ]
    clauses = [part for part in raw_parts if part]
    steps: list[dict[str, Any]] = []
    if len(clauses) >= 2:
        for idx, clause in enumerate(clauses[:7], start=1):
            title = clause if len(clause) <= 96 else f"{clause[:93].rstrip()}..."
            steps.append(
                {
                    "step_id": f"step-{idx}",
                    "title": title,
                    "description": clause[:1000],
                    "enabled": True,
                    "note": "",
                    "status": "pending",
                }
            )
        steps.append(
            {
                "step_id": f"step-{len(steps) + 1}",
                "title": f"Validate {card_kind} output and preserve unaffected content",
                "description": (
                    f"Verify the revised '{card_title}' card satisfies {card_kind} constraints "
                    "and keeps unedited sections intact."
                ),
                "enabled": True,
                "note": "",
                "status": "pending",
            }
        )
        return steps

    single = clauses[0] if clauses else instruction.strip()
    short_title = single if len(single) <= 96 else f"{single[:93].rstrip()}..."
    context_title = (
        "Inspect current card and attached source excerpts"
        if has_sources
        else "Inspect current card baseline and review comments"
    )
    return [
        {
            "step_id": "step-1",
            "title": context_title,
            "description": (
                f"Review '{card_title}' ({card_kind}), open margin comments, "
                "and any attached board context before drafting."
            ),
            "enabled": True,
            "note": "",
            "status": "pending",
        },
        {
            "step_id": "step-2",
            "title": f"Apply requested change: {short_title}"[:200],
            "description": single[:1000],
            "enabled": True,
            "note": "",
            "status": "pending",
        },
        {
            "step_id": "step-3",
            "title": f"Validate {card_kind} output and preserve unaffected content",
            "description": (
                f"Verify valid {card_kind} syntax and ensure sections outside the requested "
                "scope remain unchanged."
            ),
            "enabled": True,
            "note": "",
            "status": "pending",
        },
    ]


def _normalize_plan_steps(raw_steps: list[PlanStepInput]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for idx, item in enumerate(raw_steps, start=1):
        candidate_id = item.step_id.strip() if item.step_id else f"step-{idx}"
        if not _STEP_ID_RE.fullmatch(candidate_id) or candidate_id in seen_ids:
            raise WorkshopStudioError("invalid_plan_step_id", 400)
        seen_ids.add(candidate_id)
        title = item.title.strip()
        if not title:
            raise WorkshopStudioError("plan_step_title_required", 400)
        enabled = bool(item.enabled)
        normalized.append(
            {
                "step_id": candidate_id,
                "title": title,
                "description": item.description.strip(),
                "enabled": enabled,
                "note": item.note.strip(),
                "status": "pending" if enabled else "skipped",
            }
        )
    if not any(step["enabled"] for step in normalized):
        raise WorkshopStudioError("plan_requires_enabled_step", 400)
    return normalized


def _compile_plan_instruction(base_instruction: str, steps: list[dict[str, Any]]) -> str:
    enabled_steps = [step for step in steps if step.get("enabled")]
    disabled_steps = [step for step in steps if not step.get("enabled")]
    lines = [base_instruction.strip(), "", "Approved Execution Plan (execute enabled steps in exact order):"]
    for idx, step in enumerate(enabled_steps, start=1):
        entry = f"{idx}. {step['title']}"
        desc = (step.get("description") or "").strip()
        if desc and desc != step["title"]:
            entry += f" — {desc}"
        note = (step.get("note") or "").strip()
        if note:
            entry += f" [Owner steering note: {note}]"
        lines.append(entry)
    if disabled_steps:
        skipped_titles = "; ".join(step["title"] for step in disabled_steps)
        lines.append(f"Disabled steps (do NOT perform): {skipped_titles}")
    combined = "\n".join(lines).strip()
    return combined[:2000]


def _update_plan_state_cas(
    missions,
    task_id: int,
    *,
    expected_revision: int | None,
    mutator,
) -> dict[str, Any]:
    _ensure_schema(missions)
    with _plan_lock, closing(_result_db(missions)) as db, db:
        row = db.execute(
            "SELECT plan_state FROM board_task_results WHERE task_id=?",
            (task_id,),
        ).fetchone()
        if not row:
            raise WorkshopStudioError("board_task_not_found", 404)
        current = _parse_plan_state(row[0])
        if not current or current.get("mode") != "plan_first":
            raise WorkshopStudioError("task_plan_not_editable", 409)
        current_rev = int(current.get("plan_revision", 1))
        if expected_revision is not None and current_rev != expected_revision:
            raise WorkshopStudioError("plan_revision_conflict", 409)
        updated = mutator(copy.deepcopy(current))
        db.execute(
            "UPDATE board_task_results SET plan_state=? WHERE task_id=?",
            (json.dumps(updated, ensure_ascii=False, sort_keys=True), task_id),
        )
        return updated


def _mark_plan_step_statuses(missions, task_id: int, target_status: str) -> None:
    _ensure_schema(missions)
    with _plan_lock, closing(_result_db(missions)) as db, db:
        row = db.execute(
            "SELECT plan_state FROM board_task_results WHERE task_id=?",
            (task_id,),
        ).fetchone()
        if not row:
            return
        current = _parse_plan_state(row[0])
        if not current or current.get("mode") != "plan_first":
            return
        next_steps = []
        for step in current.get("steps", []):
            if step.get("enabled"):
                next_steps.append({**step, "status": target_status})
            else:
                next_steps.append({**step, "status": "skipped"})
        current["steps"] = next_steps
        db.execute(
            "UPDATE board_task_results SET plan_state=? WHERE task_id=?",
            (json.dumps(current, ensure_ascii=False, sort_keys=True), task_id),
        )


class LaunchBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    card_id: str = Field(..., min_length=1, max_length=64)
    instruction: str = Field(..., min_length=1, max_length=2000)
    mode: Literal["immediate", "plan_first"] = "immediate"
    return_key: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class CorrectionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["save", "return", "discard"]
    expected_revision: StrictInt = Field(..., ge=0)
    text: str | None = None
    return_key: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class PlanStepInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    step_id: str = Field(default="", max_length=64)
    title: str = Field(..., min_length=1, max_length=200)
    description: str = Field(default="", max_length=1000)
    enabled: bool = True
    note: str = Field(default="", max_length=500)


class UpdateTaskPlanBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: StrictInt = Field(..., ge=1)
    steps: list[PlanStepInput] = Field(..., min_length=1, max_length=16)


class ExecuteTaskPlanBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: StrictInt | None = Field(default=None, ge=1)


def _mission_store():
    orch = get_orch()
    return getattr(orch, "missions", None) if orch else None


def _error(reason: str, status: int) -> JSONResponse:
    return JSONResponse({"ok": False, "error": reason}, status_code=status)


def _public(mission, binding: dict[str, Any], result: dict[str, Any] | None) -> dict[str, Any]:
    clean_binding, plan_state = _strip_internal_binding(binding)
    mode = plan_state.get("mode", "immediate") if plan_state else "immediate"
    if mode == "plan_first" and mission.status == "planned" and plan_state.get("approved_revision") is None:
        status = "awaiting_plan_approval"
    elif mission.status == "active" and mission.id not in _active:
        status = "interrupted"
    else:
        status = mission.status
    return {
        "id": mission.id,
        "board_id": clean_binding["board_id"],
        "card_id": clean_binding["card_id"],
        "instruction": clean_binding["instruction"],
        "return_key": clean_binding.get("return_key"),
        "retry_pending": mission.id in _retry_pending,
        "correction": copy.deepcopy(binding.get("_correction", {"revision": 0, "text": "", "status": "empty"})),
        "mode": mode,
        "status": status,
        "plan_revision": int(plan_state.get("plan_revision", 0)) if plan_state else 0,
        "approved_plan_revision": plan_state.get("approved_revision") if plan_state else None,
        "steps": copy.deepcopy(plan_state.get("steps", [])) if plan_state else [],
        "plan": [{"title": part["title"], "status": part["status"]} for part in mission.plan],
        "context": {
            "base_version": clean_binding["base_version"],
            "base_content": clean_binding["base_content"],
            "source_receipt": clean_binding["source_receipt"],
        },
        "result": result,
        "created_at": mission.created_at,
    }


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
        if missions:
            await asyncio.to_thread(_mark_plan_step_statuses, missions, mission_id, "running")
        deadline = asyncio.get_running_loop().time() + _GENERATION_DEADLINE
        for attempt in range(2):
            correction = await asyncio.to_thread(_correction, missions, mission_id)
            used_revision = correction["revision"] if correction["status"] == "held" else None
            candidate = copy.deepcopy(compiled)
            if used_revision is not None:
                candidate["prompt"] += "\n\nOwner correction for this draft:\n" + correction["text"]
            if len(candidate["prompt"]) > MAX_ONESHOT_CHARS:
                raise WorkshopStudioError("refinement_context_too_large", 413)
            try:
                content = await asyncio.wait_for(
                    _generate_revision(llm_router, candidate),
                    timeout=deadline - asyncio.get_running_loop().time(),
                )
                break
            except (AuxiliaryBackendFailure, ConnectionError):
                if attempt or asyncio.get_running_loop().time() + _RETRY_DELAY >= deadline:
                    raise
                _retry_pending.add(mission_id)
                try:
                    await sleep(_RETRY_DELAY)
                finally:
                    _retry_pending.discard(mission_id)
        _validate_generated_content(content, candidate["kind"])
        if candidate.get("interactive"):
            content = validated_interaction(content, candidate["current_content"])
        if content == candidate["current_content"]:
            raise WorkshopStudioError("model_output_unchanged", 409)
        mission = await asyncio.to_thread(missions.get, mission_id)
        if mission and mission.status == "active":
            record = await asyncio.to_thread(_record, missions, mission_id)
            if record is None:
                raise WorkshopStudioError("board_task_record_missing", 409)
            raw_binding, _ = record
            clean_binding, plan_state = _strip_internal_binding(raw_binding)
            receipt = copy.deepcopy(candidate["source_receipt"])
            if used_revision is not None:
                receipt["correction_revision"] = used_revision
            if plan_state and plan_state.get("mode") == "plan_first":
                receipt["approved_plan_revision"] = plan_state.get("approved_revision")
                receipt["executed_steps"] = [
                    {
                        "step_id": step["step_id"],
                        "title": step["title"],
                        "note": step.get("note", ""),
                    }
                    for step in plan_state.get("steps", [])
                    if step.get("enabled")
                ]
            await asyncio.to_thread(_save_result, missions, mission_id, clean_binding, content, receipt, used_revision)
            await asyncio.to_thread(_mark_plan_step_statuses, missions, mission_id, "completed")
            await asyncio.to_thread(
                missions.finish_step,
                mission_id,
                0,
                result="Validated local draft stored for review",
            )
            await asyncio.to_thread(missions.complete, mission_id)
    except asyncio.CancelledError:
        return
    except Exception:
        if missions:
            await asyncio.to_thread(_mark_plan_step_statuses, missions, mission_id, "failed")
        mission = await asyncio.to_thread(missions.get, mission_id) if missions else None
        if mission and mission.status == "active":
            with suppress(MissionError):
                await asyncio.to_thread(missions.fail, mission_id, reason="local_generation_failed")
    finally:
        _retry_pending.discard(mission_id)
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
    return nocache_json({"ok": True, "tasks": visible, "truncated": len(rows) > limit})


@router.post("/api/workshop/boards/{board_id}/tasks")
async def launch_board_task(board_id: str, body: LaunchBody):
    missions = _mission_store()
    orch = get_orch()
    if not missions or orch is None or getattr(orch, "llm_router", None) is None:
        return _error("local_model_unavailable", 503)
    try:
        compiled = await asyncio.to_thread(
            get_workshop_store().compile_refinement_prompt,
            board_id,
            instruction=body.instruction,
            card_id=body.card_id,
        )
        if len(compiled["prompt"]) > MAX_ONESHOT_CHARS:
            raise WorkshopStudioError("refinement_context_too_large", 413)
    except WorkshopStudioError as exc:
        return _error(exc.reason, exc.status_code)

    clean_instruction = body.instruction.strip()
    binding = {
        "schema": 1,
        "board_id": board_id,
        "card_id": body.card_id,
        "instruction": clean_instruction,
        "return_key": body.return_key,
        "base_version": compiled["expected_version"],
        "base_content": compiled["current_content"],
        "board_updated_at": compiled["expected_board_updated_at"],
        "source_receipt": copy.deepcopy(compiled["source_receipt"]),
    }

    if body.mode == "plan_first":
        card = compiled.get("card") or {}
        steps = _decompose_instruction_steps(
            clean_instruction,
            card_title=str(card.get("title") or body.card_id),
            card_kind=str(compiled.get("kind") or "markdown"),
            has_sources=bool((compiled.get("source_receipt") or {}).get("sources")),
        )
        plan_state = {
            "mode": "plan_first",
            "plan_revision": 1,
            "approved_revision": None,
            "steps": steps,
        }
        mission = await asyncio.to_thread(
            missions.create,
            title="Workshop card draft",
            goal="Prepare and approve an execution plan before generating a local draft.",
            plan=["Generate local draft", "Review and approve card change"],
            max_steps=3,
            max_seconds=120,
        )
        await asyncio.to_thread(_register_task, missions, mission.id, binding, plan_state)
        return nocache_json(
            {"ok": True, "task": _public(mission, {**binding, "_plan_state": plan_state}, None)},
            status_code=201,
        )

    async with _launch_lock:
        if sum(value == board_id for value in _active_boards.values()) >= 2:
            return _error("board_task_limit_reached", 429)
        mission = await asyncio.to_thread(
            missions.create,
            title="Workshop card draft",
            goal="Generate a local draft for explicit review.",
            plan=["Generate local draft", "Review and approve card change"],
            max_steps=3,
            max_seconds=120,
        )
        await asyncio.to_thread(_register_task, missions, mission.id, binding)
        mission = await asyncio.to_thread(missions.start, mission.id)
        _active_boards[mission.id] = board_id
        _active[mission.id] = asyncio.create_task(_generate(mission.id, compiled, orch.llm_router))
    return nocache_json({"ok": True, "task": _public(mission, binding, None)}, status_code=201)


@router.put("/api/workshop/boards/{board_id}/tasks/{task_id}/plan")
async def update_board_task_plan(board_id: str, task_id: int, body: UpdateTaskPlanBody):
    try:
        missions, mission, binding, result = await asyncio.to_thread(_get_task, task_id, board_id)
        _, plan_state = _strip_internal_binding(binding)
        if (
            not plan_state
            or plan_state.get("mode") != "plan_first"
            or mission.status != "planned"
            or plan_state.get("approved_revision") is not None
        ):
            raise WorkshopStudioError("task_plan_locked", 409)
        steps = _normalize_plan_steps(body.steps)

        def _mutate(current: dict[str, Any]) -> dict[str, Any]:
            if current.get("approved_revision") is not None:
                raise WorkshopStudioError("task_plan_locked", 409)
            current["plan_revision"] = int(current.get("plan_revision", 1)) + 1
            current["steps"] = steps
            return current

        updated_plan = await asyncio.to_thread(
            _update_plan_state_cas,
            missions,
            task_id,
            expected_revision=body.expected_revision,
            mutator=_mutate,
        )
        clean_binding, _ = _strip_internal_binding(binding)
        return nocache_json(
            {"ok": True, "task": _public(mission, {**binding, "_plan_state": updated_plan}, result)}
        )
    except WorkshopStudioError as exc:
        return _error(exc.reason, exc.status_code)


@router.post("/api/workshop/boards/{board_id}/tasks/{task_id}/execute")
async def execute_board_task_plan(
    board_id: str,
    task_id: int,
    body: ExecuteTaskPlanBody | None = None,
):
    orch = get_orch()
    if orch is None or getattr(orch, "llm_router", None) is None:
        return _error("local_model_unavailable", 503)
    expected_rev = body.expected_revision if body is not None else None
    try:
        missions, mission, binding, result = await asyncio.to_thread(_get_task, task_id, board_id)
        clean_binding, plan_state = _strip_internal_binding(binding)
        if (
            not plan_state
            or plan_state.get("mode") != "plan_first"
            or mission.status != "planned"
            or plan_state.get("approved_revision") is not None
        ):
            raise WorkshopStudioError("task_not_awaiting_plan_approval", 409)
        steps = plan_state.get("steps") or []
        if not any(step.get("enabled") for step in steps):
            raise WorkshopStudioError("plan_requires_enabled_step", 400)
        if expected_rev is not None and int(plan_state.get("plan_revision", 1)) != expected_rev:
            raise WorkshopStudioError("plan_revision_conflict", 409)

        effective_instruction = _compile_plan_instruction(clean_binding["instruction"], steps)
        compiled = await asyncio.to_thread(
            get_workshop_store().compile_refinement_prompt,
            board_id,
            instruction=effective_instruction,
            card_id=clean_binding["card_id"],
        )
        if (
            compiled["expected_board_updated_at"] != clean_binding["board_updated_at"]
            or compiled["expected_version"] != clean_binding["base_version"]
        ):
            raise WorkshopStudioError("board_changed_during_refinement", 409)
        if len(compiled["prompt"]) > MAX_ONESHOT_CHARS:
            raise WorkshopStudioError("refinement_context_too_large", 413)

        async with _launch_lock:
            if sum(value == board_id for value in _active_boards.values()) >= 2:
                return _error("board_task_limit_reached", 429)

            def _lock_plan(current: dict[str, Any]) -> dict[str, Any]:
                if current.get("approved_revision") is not None:
                    raise WorkshopStudioError("task_not_awaiting_plan_approval", 409)
                if not any(s.get("enabled") for s in current.get("steps", [])):
                    raise WorkshopStudioError("plan_requires_enabled_step", 400)
                current["approved_revision"] = int(current.get("plan_revision", 1))
                current["steps"] = [
                    {**s, "status": "running" if s.get("enabled") else "skipped"}
                    for s in current.get("steps", [])
                ]
                return current

            locked_plan = await asyncio.to_thread(
                _update_plan_state_cas,
                missions,
                task_id,
                expected_revision=expected_rev if expected_rev is not None else int(plan_state.get("plan_revision", 1)),
                mutator=_lock_plan,
            )
            mission = await asyncio.to_thread(missions.start, task_id)
            _active_boards[task_id] = board_id
            _active[task_id] = asyncio.create_task(_generate(task_id, compiled, orch.llm_router))
        return nocache_json(
            {"ok": True, "task": _public(mission, {**binding, "_plan_state": locked_plan}, result)}
        )
    except WorkshopStudioError as exc:
        return _error(exc.reason, exc.status_code)
    except MissionError:
        return _error("task_not_awaiting_plan_approval", 409)


@router.get("/api/workshop/boards/{board_id}/tasks/{task_id}")
async def get_board_task(board_id: str, task_id: int):
    try:
        _, mission, binding, result = await asyncio.to_thread(_get_task, task_id, board_id)
    except WorkshopStudioError as exc:
        return _error(exc.reason, exc.status_code)
    return nocache_json({"ok": True, "task": _public(mission, binding, result)})


@router.post("/api/workshop/boards/{board_id}/tasks/{task_id}/correction")
async def change_board_task_correction(board_id: str, task_id: int, body: CorrectionBody):
    try:
        # Serialize return with plan execution and task launch, which can start a worker.
        async with _launch_lock:
            missions, mission, binding, _ = await asyncio.to_thread(_get_task, task_id, board_id)
            returnable = mission.status in {"done", "failed", "cancelled"} or (
                mission.status == "active" and task_id not in _active
            )
            await asyncio.to_thread(
                _change_correction, missions, task_id, body,
                returnable and task_id not in _active,
                binding.get("return_key"),
            )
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
        clean_binding, _ = _strip_internal_binding(binding)
        if mission.status != "done" or mission.plan[0]["status"] != "done":
            raise WorkshopStudioError("board_task_not_ready", 409)
        if result is None:
            raise WorkshopStudioError("board_task_result_unavailable", 409)
        receipt = result["source_receipt"]
        store = get_workshop_store()
        card = await asyncio.to_thread(
            store.apply_board_task,
            board_id,
            clean_binding["card_id"],
            task_id=task_id,
            expected_board_updated_at=clean_binding["board_updated_at"],
            expected_version=clean_binding["base_version"],
            content=result["content"],
            instruction=clean_binding["instruction"],
            source_receipt=receipt,
        )
    except WorkshopStudioError as exc:
        return _error(exc.reason, exc.status_code)
    except (KeyError, ValueError, TypeError, AttributeError):
        return _error("board_task_result_unavailable", 409)
    return nocache_json({"ok": True, "card": card})
