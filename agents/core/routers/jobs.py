"""Owner-scheduled jobs — the HTTP surface (Hermes absorption, wave 2).

Every route is admin-guarded: arming autonomous work is the owner's decision, and the same
routes serve the HUD, the `nerva jobs` verbs and the chat commands. The runner lives on the
orchestrator (`orch.jobs`); a hub without one answers 503 honestly.
"""

from __future__ import annotations

import asyncio
import sqlite3
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr

from agents.core.app_state import get_orch
from agents.core.autonomy.jobs_dispatch import IdempotencyKeyReused
from agents.core.routers._component import require_component
from agents.core.routers._deps import admin_guard
from agents.core.web_helpers import shown_json

router = APIRouter(tags=["jobs"])


class JobCreateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, max_length=80)
    schedule_text: str | None = Field(default=None, max_length=200)
    action: dict[str, Any] | None = None
    options: dict[str, Any] | None = None
    blueprint: str | None = Field(default=None, max_length=40)
    params: dict[str, Any] | None = None
    # H687 — a creation-time choice, never stored: true fires once now whatever the
    # schedule, false never does; absent leaves it to first_run_decision.
    first_run: StrictBool | None = None
    # H378 — the owner's clearance for a model pin a selection guard asks about; never stored.
    confirm_expensive: StrictBool = False
    acknowledge_training: StrictBool = False


class JobEditBody(BaseModel):
    """Owner-authored job configuration; run outcomes stay internal."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, max_length=80)
    schedule_text: str | None = Field(default=None, max_length=200)
    action: dict[str, Any] | None = None
    options: dict[str, Any] | None = None
    continuity: StrictBool | None = None
    context_from: StrictStr | list[StrictStr] | None = None
    confirm_expensive: StrictBool = False
    acknowledge_training: StrictBool = False


class JobPauseBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str | None = Field(default=None, max_length=500)


def _runner():
    orch = get_orch()
    return getattr(orch, "jobs", None) if orch is not None else None


def _job_view(runner, job):
    result = job.as_dict()
    if 'media_ids' in job.action:
        result['media_delivery'] = runner.media.public(job.id)
    return result


def _refused(reason: str | ValueError, words: str | None = None) -> JSONResponse:
    """422 in the routers' agreed shape (`error`), plus the list form the first callers read. A refused
    schedule, *words*, is told in the owner's language (H284)."""
    if isinstance(reason, ValueError):
        from agents.core import owner_language

        reason = owner_language.reason(reason, words or "")
    return JSONResponse({"error": reason, "errors": [reason]}, status_code=422)


async def _guard_pin(options: Any, body, before: Any = None) -> JSONResponse | None:
    """H378 — a job's model pin passes the model-selection guards, unless it is the pin the
    job already has. The response to send instead (409 / 503), or None to go on."""
    import asyncio

    from agents.core.llm import local_fitness
    from agents.core.llm import selection_guards as sg

    choices = sg.choices_from_job(options)
    if not choices or choices == sg.choices_from_job(before):
        return None
    await local_fitness.prepare(choices)
    try:
        findings = sg.enforce(choices, confirm_expensive=body.confirm_expensive,
                              acknowledge_training=body.acknowledge_training)
    except sg.SelectionRefused as refused:
        return JSONResponse(refused.payload(), status_code=409)
    orch = get_orch()
    try:
        await asyncio.to_thread(sg.record, findings, "job", getattr(orch, "audit", None) if orch else None)
    except sg.ConsentNotRecorded as exc:
        return JSONResponse({"error": "consent_not_recorded", "detail": str(exc)}, status_code=503)
    return None


def _unavailable() -> JSONResponse:
    return JSONResponse({"error": "owner jobs are not available on this hub"}, status_code=503)


@router.get("/api/jobs", dependencies=[Depends(admin_guard)])
async def jobs_list():
    runner = _runner()
    if runner is None:
        return _unavailable()
    requests = [receipt for row in runner.store.dispatch.outstanding()
                if (receipt := runner.store.dispatch.get(row["id"])) is not None]
    pending = runner.store.proposals.list()
    # Older clients label every item in proposals as a new, local-only job.
    return shown_json({"jobs": [_job_view(runner, job) for job in runner.store.list()], "scheduler": runner.snapshot(),
                         "requests": requests, "proposals": [p for p in pending if "operation" not in p],
                         "change_proposals": [p for p in pending if p.get("operation") in ("edit", "pause")],
                         # A page loaded before these existed would show them as a new job to accept.
                         "operation_proposals": [p for p in pending
                                                 if p.get("operation") not in (None, "edit", "pause")],
                         "unread_inbox_count": runner.store.outputs.unread_count()})


@router.get("/api/jobs/blueprints", dependencies=[Depends(admin_guard)])
async def jobs_blueprints():
    from agents.core.autonomy.jobs import blueprint_catalog

    return shown_json({"blueprints": blueprint_catalog()})


def _replay_creation(runner, bound, payload_hash):
    job_id = bound["job_id"]
    if bound["payload_hash"] != payload_hash:
        return JSONResponse({"error": "idempotency_key_reused",
                             "detail": "this Idempotency-Key was already used with a different job request"},
                            status_code=409)
    job = runner.store.get(job_id)
    if job is None:
        return JSONResponse({"error": "job_creation_deleted", "detail": "the original job was deleted",
                             "job_id": job_id}, status_code=409)
    if bound["state"] != "complete":
        return JSONResponse({"error": "job_creation_incomplete",
                             "detail": "the original job was saved; its setup is not confirmed yet: it is still under way, or it was "
                                       "interrupted. Inspect it before retrying",
                             "job_id": job_id}, status_code=409)
    first = runner.store.dispatch.get(bound["first_run_id"]) if bound["first_run_id"] else None
    if bound["first_run_id"] and first is None:
        first = {"id": bound["first_run_id"], "job_id": job_id, "status": "history_unavailable"}
    from agents.core import owner_language

    if owner_language.of(job.schedule_text) == owner_language.ROMANIAN:
        confirmation = f"Sarcina exista deja; programul ei: {job.schedule_text} ({job.cron})"
        confirmation += f"; prima rulare: {first['status'].replace('_', ' ')}" if first else ""
    else:
        confirmation = f"Job already created; current schedule: {job.schedule_text} ({job.cron})"
        confirmation += f"; first run {first['status'].replace('_', ' ')}" if first else ""
    result = shown_json({"ok": True, "replayed": True, "job": _job_view(runner, job),
                           "first_run": first, "confirmation": confirmation})
    result.headers["Idempotent-Replayed"] = "true"
    return result

def _created(runner, job, first_run, confirmation):
    # H687 — the first-run receipt (queued now) or null when the job waits for its cadence.
    return shown_json({"ok": True, "job": _job_view(runner, job), "first_run": first_run,
                         "confirmation": confirmation}, status_code=201)


@router.post("/api/jobs", dependencies=[Depends(admin_guard)])
async def jobs_create(body: JobCreateBody, request: Request):
    import hashlib
    import json

    from agents.core.autonomy.jobs import (
        JobCreateReplay,
        JobCreationIncomplete,
        instantiate_blueprint,
    )
    from agents.core.idempotency import InvalidKey, parse_key

    runner = _runner()
    if runner is None:
        return _unavailable()
    try:
        key = parse_key(request.headers.get("Idempotency-Key"))
    except InvalidKey as exc:
        return JSONResponse({"error": "invalid_idempotency_key", "detail": str(exc)}, status_code=400)
    payload_hash = None
    if key:
        # A retry checks the saved job before the UI asks for one-time consent again.
        payload = body.model_dump(exclude={"confirm_expensive", "acknowledge_training"})
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        payload_hash = hashlib.sha256(canonical.encode()).hexdigest()

    if key and (bound := runner.store.create_receipt(key)) is not None:
        return _replay_creation(runner, bound, payload_hash)
    try:
        if body.blueprint:
            params = dict(body.params or {})
            if body.schedule_text is not None:
                if params.get("schedule_text") is not None:
                    return _refused("schedule_text is given twice: beside params and inside them")
                params["schedule_text"] = body.schedule_text
            name, schedule_text, action = instantiate_blueprint(body.blueprint, params)
            name = body.name or name
        else:
            if not body.name or not body.schedule_text or body.action is None:
                return _refused("name, schedule_text and action are required (or a blueprint)")
            name, schedule_text, action = body.name, body.schedule_text, body.action
        guarded = await _guard_pin(body.options, body)
        if guarded is not None:
            return guarded
        job, first_run, confirmation = runner.arm(name=name, schedule_text=schedule_text, action=action,
                                                  blueprint=body.blueprint, options=body.options,
                                                  first_run=body.first_run, create_key=key, payload_hash=payload_hash)
    except JobCreateReplay as exc:
        return _replay_creation(runner, exc.receipt, payload_hash)
    except JobCreationIncomplete as exc:
        return JSONResponse({"error": "job_creation_incomplete",
                             "detail": "the job was saved but its first run could not be queued; inspect it",
                             "job_id": exc.job_id}, status_code=409)
    except ValueError as exc:
        return _refused(exc, body.schedule_text or str((body.params or {}).get("schedule_text") or ""))
    return _created(runner, job, first_run, confirmation)


class ProposalDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["accept", "dismiss", "edit", "pause", "resume", "remove", "run"]


@router.post("/api/jobs/proposals/{proposal_id}", dependencies=[Depends(admin_guard)])
async def decide_job_proposal(proposal_id: str, body: ProposalDecision):
    """Review a saved suggestion. The caller cannot replace the proposed action."""
    from agents.core.autonomy.jobs import JobCreateReplay
    from agents.core.autonomy.jobs_proposals import ProposalConflict

    runner = _runner()
    if runner is None:
        return _unavailable()
    try:
        if body.decision == "dismiss":
            if runner.store.proposals.dismiss(proposal_id):
                return shown_json({"ok": True, "dismissed": True})
        elif body.decision == "accept":
            return _created(runner, *runner.accept_proposal(proposal_id))
        else:
            job, operation, replayed = runner.apply_change(proposal_id, body.decision)
            # A removed job has no view left; its id says which one the decision was about.
            return shown_json({"ok": True, "operation": operation, "replayed": replayed,
                                 "job": _job_view(runner, job) if job is not None else None})
    except JobCreateReplay as exc:
        return _replay_creation(runner, exc.receipt, proposal_id)
    except ProposalConflict as exc:
        return JSONResponse({"error": "proposal_conflict", "detail": str(exc)}, status_code=409)
    except KeyError:
        pass
    except ValueError as exc:
        return _refused(exc)
    return JSONResponse({"error": "proposal is no longer pending"}, status_code=404)


class SuggestionDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["accept", "dismiss"]
    #: The ``revision`` of the suggestion on screen; required to accept it.
    revision: str | None = Field(default=None, max_length=64)


@router.get("/api/jobs/suggestions", dependencies=[Depends(admin_guard)])
async def jobs_suggestions():
    """Filled-in blueprints Nerva offers. Reading them schedules nothing."""
    runner = _runner()
    return shown_json({"suggestions": runner.suggestions()}) if runner else _unavailable()


@router.post("/api/jobs/suggestions/{key}", dependencies=[Depends(admin_guard)])
async def decide_job_suggestion(key: str, body: SuggestionDecision):
    """Accept once, or dismiss for good. The caller cannot change what is scheduled."""
    from agents.core.autonomy.jobs_suggestions import SuggestionConflict

    runner = _runner()
    if runner is None:
        return _unavailable()
    try:
        if body.decision == "dismiss":
            runner.store.suggestions.dismiss(key)
            return shown_json({"ok": True, "dismissed": True})
        if not body.revision:
            return _refused("send the revision of the suggestion you reviewed")
        job, replayed, confirmation = runner.accept_suggestion(key, body.revision)
    except KeyError:
        return JSONResponse({"error": "no such suggestion"}, status_code=404)
    except SuggestionConflict as exc:
        return JSONResponse({"error": "suggestion_conflict", "detail": str(exc)}, status_code=409)
    except ValueError as exc:
        return _refused(exc)
    if not replayed:
        return _created(runner, job, None, confirmation)
    return shown_json({"ok": True, "replayed": True, "job": _job_view(runner, job), "first_run": None,
                         "confirmation": confirmation})


@router.get("/api/jobs/doctor", dependencies=[Depends(admin_guard)])
async def jobs_doctor():
    runner = _runner()
    return shown_json(runner.doctor()) if runner else _unavailable()


@router.get("/api/jobs/incidents", dependencies=[Depends(admin_guard)])
async def jobs_incidents(job_id: str | None = None,
                         state: Literal["detected", "alerted", "closed"] | None = None,
                         limit: int = Query(default=100, ge=1, le=100)):
    runner = _runner()
    if runner is None:
        return _unavailable()
    return shown_json({"incidents": runner.store.incidents.list(job_id=job_id, state=state,
                                                                   limit=limit)})


@router.post("/api/jobs/incidents/{incident_id}/ack", dependencies=[Depends(admin_guard)])
async def jobs_incident_ack(incident_id: int):
    runner = _runner()
    if runner is None:
        return _unavailable()
    incident = runner.store.incidents.ack(incident_id)
    if incident is None:
        return JSONResponse({"error": "no such incident"}, status_code=404)
    return shown_json({"ok": True, "incident": incident})


async def _with_files(rows: list[dict], run_key: str) -> list[dict]:
    """H580: *rows* of runs, each with the files its reply handed over."""
    from agents.core import reply_attachments

    sources = [reply_attachments.run_source(row["job_id"], row[run_key]) for row in rows]
    try:
        kept = await asyncio.to_thread(reply_attachments.Store().of_sources, sources)
    except (OSError, sqlite3.Error):
        return rows                     # the runs are read all the same
    return [{**row, "attachments": kept[source]["files"]} if kept.get(source, {}).get("files") else row
            for row, source in zip(rows, sources, strict=True)]


@router.get("/api/jobs/runs", dependencies=[Depends(admin_guard)])
async def jobs_runs_recent(job_id: str | None = None, limit: int = Query(default=100, ge=1, le=100),
                           before: int | None = Query(None, ge=1, le=2**63 - 1)):
    runner = _runner()
    if runner is None:
        return _unavailable()
    runs, next_before = runner.store.runs_page(limit=limit, job_id=job_id, before=before)
    return shown_json({"runs": await _with_files([run.as_dict() for run in runs], "id"), "next_before": next_before})


class JobDeliveryReview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["retry", "acknowledge"]
    revision: StrictStr = Field(min_length=1, max_length=128)


@router.get("/api/jobs/deliveries", dependencies=[Depends(admin_guard)])
async def jobs_deliveries(job_id: str | None = None, open_only: bool = True,
                          before: int | None = Query(None, ge=1, le=2**63 - 1),
                          limit: int = Query(50, ge=1, le=100)):
    """Review scheduled text outcomes without exposing message content or account settings."""
    runner = _runner()
    if runner is None:
        return _unavailable()
    rows = runner.store.deliveries.list(job_id=job_id, open_only=open_only, before=before, limit=limit + 1)
    return shown_json({"deliveries": [runner.text_delivery.public(row) for row in rows[:limit]],
                         "next_before": rows[limit - 1]["id"] if len(rows) > limit else None})


@router.get("/api/jobs/deliveries/{delivery_id}", dependencies=[Depends(admin_guard)])
async def jobs_delivery_preview(delivery_id: int):
    """Read the exact pending text and its revision only when the owner opens it."""
    runner = _runner()
    if runner is None:
        return _unavailable()
    row = runner.store.deliveries.preview(delivery_id) if 0 < delivery_id < 2**63 else None
    if row is None:
        return shown_json({"error": "Pending text unavailable. Refresh deliveries."}, 409)
    return shown_json(row)


@router.post("/api/jobs/deliveries/{delivery_id}", dependencies=[Depends(admin_guard)])
async def jobs_review_delivery(delivery_id: int, body: JobDeliveryReview):
    """Retry one proven unsent result or close the receipt without sending. Never rerun the job."""
    runner = _runner()
    if runner is None:
        return _unavailable()
    if not 0 < delivery_id < 2**63:
        return shown_json({"error": "Invalid delivery ID"}, 422)
    try:
        row = await runner.text_delivery.review(delivery_id, body.revision, body.action)
    except ValueError as exc:
        return shown_json({"error": str(exc)}, 409)
    return shown_json({"delivery": row})


class JobInboxReadBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    read: bool = True


@router.get("/api/jobs/inbox", dependencies=[Depends(admin_guard)])
async def jobs_inbox_list(
    unread_only: bool = False,
    job_id: str | None = None,
    limit: int = Query(default=50, ge=1, le=100),
):
    runner = _runner()
    if runner is None:
        return _unavailable()
    items = runner.store.outputs.list_inbox(
        unread_only=unread_only,
        job_id=job_id,
        limit=limit,
    )
    return shown_json({
        "unread_count": runner.store.outputs.unread_count(),
        "items": await _with_files(items, "run_id"),
    })


@router.post("/api/jobs/inbox/{run_id}/read", dependencies=[Depends(admin_guard)])
async def jobs_inbox_mark_read(run_id: int, body: JobInboxReadBody | None = None):
    runner = _runner()
    if runner is None:
        return _unavailable()
    read_flag = True if body is None else bool(body.read)
    updated = runner.store.outputs.mark_read(run_id, read=read_flag)
    if updated is None:
        return JSONResponse({"error": "no such inbox run"}, status_code=404)
    return shown_json({
        "ok": True,
        "item": updated,
        "unread_count": runner.store.outputs.unread_count(),
    })


@router.post("/api/jobs/inbox/{run_id}/continue", dependencies=[Depends(admin_guard)])
async def jobs_inbox_continue(run_id: int, request: Request):
    import secrets
    from contextlib import suppress

    from agents.core.commands import Principal
    from agents.core.orchestrator import bind_turn_principal, reset_turn_principal

    runner = _runner()
    if runner is None:
        return _unavailable()
    item = runner.store.outputs.get_inbox_item(run_id)
    if item is None:
        return JSONResponse({"error": "no such inbox run"}, status_code=404)
    if item["job_kind"] == "script":
        return JSONResponse(
            {
                "error": "Script-only scheduled runs cannot continue in Chat",
                "detail": "script_run_cannot_continue_in_chat",
            },
            status_code=409,
        )
    if item["job_kind"] != "agent" or not item["can_continue_in_chat"]:
        return JSONResponse(
            {
                "error": "Non-agent scheduled runs cannot continue in Chat",
                "detail": "non_agent_run_cannot_continue_in_chat",
            },
            status_code=409,
        )
    orch, memory, err = require_component("memory", "conversation memory is not available")
    if err is not None:
        return err

    existing_sid = item.get("continued_session_id")
    if isinstance(existing_sid, str) and existing_sid:
        resumed = False
        with suppress(Exception):
            resumed = bool(await memory.resume_session(existing_sid))
        if resumed:
            orch.session_id = existing_sid
            updated = runner.store.outputs.record_continuation(run_id, existing_sid) or item
            return shown_json({
                "ok": True,
                "reused": True,
                "session_id": existing_sid,
                "job_id": str(item["job_id"]),
                "run_id": int(run_id),
                "agent_id": str(item["agent_id"]),
                "item": updated,
                "unread_count": runner.store.outputs.unread_count(),
            })

    sid = f"job_run_{int(run_id)}_{secrets.token_hex(6)}"
    token = bind_turn_principal(Principal(channel="web", sender="owner", admin=True, chat="web"))
    try:
        await memory.new_session(sid)
        checkpoints = getattr(orch, "checkpoints", None)
        if checkpoints is not None and hasattr(checkpoints, "set_title"):
            with suppress(Exception):
                checkpoints.set_title(sid, f"{item['job_name']} · #{run_id}")
        prompt_line = str(item.get("prompt") or "").strip()
        citation_header = (
            f"[Scheduled job '{item['job_name']}' ({item['job_id']}) · "
            f"run #{run_id} · {item['recorded_at']}]"
        )
        seed_question = f"{citation_header}\n{prompt_line}" if prompt_line else citation_header
        await memory.add_turn(sid, "user", seed_question, channel="web")
        await memory.add_turn(
            sid,
            "assistant",
            str(item["content"]),
            agent_id=str(item["agent_id"]),
            channel="web",
        )
        note = getattr(orch, "_note_turn_taint", None)
        if item["tainted"] and callable(note):
            await note(sid, "web_or_file_or_image")     # H457: nothing is learned from it without the owner
        orch.session_id = sid
    finally:
        reset_turn_principal(token)

    updated = runner.store.outputs.record_continuation(run_id, sid) or item
    return shown_json({
        "ok": True,
        "reused": False,
        "session_id": sid,
        "job_id": str(item["job_id"]),
        "run_id": int(run_id),
        "agent_id": str(item["agent_id"]),
        "item": updated,
        "unread_count": runner.store.outputs.unread_count(),
    })


@router.post("/api/jobs/tick", dependencies=[Depends(admin_guard)])
async def jobs_tick():
    runner = _runner()
    if runner is None:
        return _unavailable()
    try:
        return shown_json({"runs":[r.as_dict() for r in await runner.tick()]})
    except ValueError as exc:
        return JSONResponse({"error":str(exc)}, status_code=409)


class JobNotepadBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(max_length=4096)


class JobNotepadKeyBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str
    value: str


@router.get("/api/jobs/{job_id}/notepad/keys", dependencies=[Depends(admin_guard)])
async def jobs_notepad_keys(job_id: str, key: str | None = None):
    runner = _runner()
    if runner is None:
        return _unavailable()
    try:
        if key is None:
            return shown_json({"entries": runner.store.notepad_kv.list(job_id)})
        value = runner.store.notepad_kv.get(job_id, key)
    except KeyError:
        return JSONResponse({"error": "no such job"}, status_code=404)
    except ValueError as exc:
        return _refused(exc)
    if value is None:
        return JSONResponse({"error": "no such key"}, status_code=404)
    return shown_json({"entry": {"key": key, "value": value}})


@router.put("/api/jobs/{job_id}/notepad/keys", dependencies=[Depends(admin_guard)])
async def jobs_notepad_key_set(job_id: str, body: JobNotepadKeyBody):
    runner = _runner()
    if runner is None:
        return _unavailable()
    try:
        runner.store.notepad_kv.set(job_id, body.key, body.value)
    except KeyError:
        return JSONResponse({"error": "no such job"}, status_code=404)
    except ValueError as exc:
        return _refused(exc)
    return shown_json({"ok": True, "entry": {"key": body.key, "value": body.value}})


@router.delete("/api/jobs/{job_id}/notepad/keys", dependencies=[Depends(admin_guard)])
async def jobs_notepad_key_delete(job_id: str, key: str = Query(...)):
    runner = _runner()
    if runner is None:
        return _unavailable()
    try:
        removed = runner.store.notepad_kv.delete(job_id, key)
    except KeyError:
        return JSONResponse({"error": "no such job"}, status_code=404)
    except ValueError as exc:
        return _refused(exc)
    if not removed:
        return JSONResponse({"error": "no such key"}, status_code=404)
    return shown_json({"ok": True, "key": key})


@router.put("/api/jobs/{job_id}/notepad", dependencies=[Depends(admin_guard)])
async def jobs_notepad(job_id: str, body: JobNotepadBody):
    from agents.core.security.store_seal import MaskedEdit, restore_edit

    runner = _runner()
    if runner is None:
        return _unavailable()
    try:
        before = runner.store.get(job_id)
        text = restore_edit(before.notepad, body.text) if before is not None else body.text      # H495
        return shown_json({"ok":True,"job":runner.store.update(job_id, notepad=text).as_dict()})
    except MaskedEdit:
        return _refused("the notes have [REDACTED:...] where there was no credential")
    except KeyError:
        return JSONResponse({"error":"no such job"},status_code=404)


@router.get("/api/jobs/{job_id}", dependencies=[Depends(admin_guard)])
async def jobs_get(job_id: str):
    runner = _runner()
    if runner is None:
        return _unavailable()
    job = runner.store.get(job_id)
    if job is None:
        return JSONResponse({"error": "no such job"}, status_code=404)
    return shown_json({"job": _job_view(runner, job), "runs": [run.as_dict() for run in runner.store.runs(job_id)]})


@router.patch("/api/jobs/{job_id}", dependencies=[Depends(admin_guard)])
async def jobs_edit(job_id: str, body: JobEditBody):
    """Change a job's name, schedule or action. Omitted fields keep their value.

    PATCH rather than PUT: a job carries run history and failure counters the owner never
    authored, so a whole-record replace would either drop them or invite a caller to send
    them back stale.
    """
    runner = _runner()
    if runner is None:
        return _unavailable()
    if body.options is not None and (body.continuity is not None or body.context_from is not None):
        return _refused("additive continuity/context_from and replacement options cannot be edited together")
    if body.options is not None:
        current = runner.store.get(job_id)
        guarded = await _guard_pin(body.options, body, getattr(current, "options", None))
        if guarded is not None:
            return guarded
    from agents.core.security.store_seal import MaskedEdit, restore_edit

    try:
        before = runner.store.get(job_id)
        # H495: the screen that edits a job was shown it with its credentials masked.
        name, action, options = (restore_edit((before.name, before.action, before.options), (
            body.name, body.action, body.options)) if before is not None else (body.name, body.action, body.options))
        job = runner.edit(
            job_id, name=name, schedule_text=body.schedule_text, action=action,
            options=options, continuity=body.continuity, context_from=body.context_from,
        )
    except MaskedEdit:
        return _refused("the edit has [REDACTED:...] where there was no credential; write the credential "
                        "itself there, or leave that field as it was")
    except KeyError:
        return JSONResponse({"error": "no such job"}, status_code=404)
    except ValueError as exc:
        return _refused(exc, body.schedule_text)
    return shown_json({"ok": True, "job": _job_view(runner, job)})


@router.get("/api/jobs/{job_id}/runs", dependencies=[Depends(admin_guard)])
async def jobs_runs(job_id: str, limit: int = 20,
                    before: int | None = Query(None, ge=1, le=2**63 - 1)):
    runner = _runner()
    if runner is None:
        return _unavailable()
    if not 1 <= limit <= 100:
        return _refused("run limit must be 1-100")
    runs, next_before = runner.store.runs_page(limit=limit, job_id=job_id, before=before)
    return shown_json({"runs": await _with_files([run.as_dict() for run in runs], "id"), "next_before": next_before})


@router.post("/api/jobs/{job_id}/pause", dependencies=[Depends(admin_guard)])
async def jobs_pause(job_id: str, body: JobPauseBody | None = None):
    runner = _runner()
    if runner is None:
        return _unavailable()
    try:
        job = runner.pause(job_id, (body.reason if body and body.reason else "paused by the owner"))
    except KeyError:
        return JSONResponse({"error": "no such job"}, status_code=404)
    return shown_json({"ok": True, "job": _job_view(runner, job)})


@router.post("/api/jobs/{job_id}/resume", dependencies=[Depends(admin_guard)])
async def jobs_resume(job_id: str):
    runner = _runner()
    if runner is None:
        return _unavailable()
    try:
        job = runner.resume(job_id)
    except KeyError:
        return JSONResponse({"error": "no such job"}, status_code=404)
    return shown_json({"ok": True, "job": _job_view(runner, job)})


@router.post("/api/jobs/{job_id}/run", dependencies=[Depends(admin_guard)])
async def jobs_run(job_id: str, req: Request = None):
    runner = _runner()
    if runner is None:
        return _unavailable()
    from agents.core.idempotency import InvalidKey, parse_key

    try:
        key = parse_key(req.headers.get("Idempotency-Key")) if req is not None else None
    except InvalidKey as exc:
        return JSONResponse({"error": "invalid_idempotency_key", "detail": str(exc)}, status_code=400)
    from agents.core import safe_mode

    if safe_mode.enabled():
        # H275: no owner job runs in safe mode, and a request queued now would run
        # unasked on the next normal boot.
        safe_mode.note("owner_jobs")
        return JSONResponse({"error": safe_mode.REASON,
                             "message": "jobs do not run in safe mode; restart normally first"},
                            status_code=409)
    try:
        receipt = runner.request_run(job_id, idempotency_key=key)
    except KeyError:
        return JSONResponse({"error": "no such job"}, status_code=404)
    except IdempotencyKeyReused:
        return JSONResponse({"error": "idempotency_key_reused"}, status_code=409)
    except ValueError as exc:
        return _refused(exc)
    return shown_json({"ok": True, "pending": True, "request": receipt}, status_code=202)


@router.get("/api/jobs/{job_id}/requests/{request_id}", dependencies=[Depends(admin_guard)])
async def jobs_request(job_id: str, request_id: str):
    runner = _runner()
    if runner is None:
        return _unavailable()
    receipt = runner.store.dispatch.get(request_id)
    if receipt is None or receipt["job_id"] != job_id:
        return JSONResponse({"error": "no such request"}, status_code=404)
    return shown_json({"request": receipt})


@router.delete("/api/jobs/{job_id}", dependencies=[Depends(admin_guard)])
async def jobs_delete(job_id: str):
    runner = _runner()
    if runner is None:
        return _unavailable()
    if not runner.delete(job_id):
        return JSONResponse({"error": "no such job"}, status_code=404)
    return shown_json({"ok": True})
