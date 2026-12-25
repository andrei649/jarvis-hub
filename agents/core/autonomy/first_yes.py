"""The first yes (GAP-0): one harmless action a new person can accept in the first-run window.

Nothing here is a second way to schedule: the offer is the suggested Morning brief
(``jobs_suggestions``), and a yes goes through :meth:`JobRunner.accept_suggestion` like a yes
on the Jobs page. What this window adds is that the job runs once at once and that its result
stays in Nerva, so it needs no model, no key, no channel and no network.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from .. import estop
from ..day_report import build_receipt
from ..first_action import activation_state
from .jobs_suggestions import SuggestionConflict

logger = logging.getLogger("jarvis.autonomy.first_yes")

KEY = "morning_brief"
#: The yes that made the job: to this offer, or to the same brief when an agent proposed it.
ACCEPTED = ("job.suggestion.accepted", "job.proposal.accepted")
#: The result is kept with the run and sent nowhere.
OPTIONS = {"deliver": []}


def _runner(orch: Any) -> Any:
    return getattr(orch, "jobs", None) if orch is not None else None


def available(orch: Any) -> bool:
    return _runner(orch) is not None


def _blocked(orch: Any) -> str | None:
    """Why a yes would not lead to a result now, or None."""
    if getattr(orch, "autonomy_queue", None) is None:
        return "The task list this brief reads is not available."
    if estop.is_engaged():
        return "The emergency stop is on, so no job runs. Lift it first."
    if _runner(orch)._held():
        return "Nerva is in safe mode, where no job runs. Restart it without safe mode first."
    return None


def first_action(orch: Any, path: str, *, started: bool) -> dict:
    """The offer as one line of the command center: whether it can be decided now, no contents."""
    row = {"key": "first_yes", "title": "Say yes to one harmless action", "kind": "decision", "path": path,
           "admin": True, "ready": False, "reason": "still starting", "state": "unavailable"}
    if not started or not available(orch):
        return row
    try:
        suggestions = _runner(orch).store.suggestions
        state = suggestions.row(KEY)["state"]
        if state != "pending":
            return row | {"state": state, "reason": "it was accepted or set up before" if state == "accepted" else "you said no"}
        reason = _blocked(orch) if suggestions.view(KEY) is not None else "this version offers nothing"
    except Exception:  # noqa: BLE001 - one line of the screen must not take the rest with it
        logger.warning("the first action could not be read", exc_info=True)
        return row | {"reason": "the saved jobs could not be read"}
    return row | {"state": "offered", "ready": reason is None, "reason": reason}


async def accept(orch: Any, revision: str) -> None:
    """Schedule the offer that was shown and run it once. A repeated yes changes nothing."""
    runner = _runner(orch)
    if runner.store.suggestions.row(KEY)["state"] == "pending" and (blocked := _blocked(orch)):
        raise SuggestionConflict(f"{blocked} Nothing was scheduled.")
    job, _replayed, _said = runner.accept_suggestion(KEY, revision, options=OPTIONS, first_run=True)
    # The scheduler would take the queued run within seconds; the person is looking at the window.
    await runner.store.dispatch.drain(runner, job_id=job.id)


def dismiss(orch: Any) -> None:
    _runner(orch).store.suggestions.dismiss(KEY)


def _entry(orch: Any, job_id: str) -> dict | None:
    """The signed audit line of the yes that made *job_id*, checked against the whole chain."""
    log = getattr(orch, "intent_log", None)
    if log is None:
        return None
    line = next((entry for entry in log.list(limit=1_000_000)
                 if entry["action"] in ACCEPTED and entry["cause"] == f"job:{job_id}"), None)
    receipt = build_receipt(log, line["seq"])["receipt"] if line is not None else None
    return None if receipt is None else {"seq": line["seq"], "action": line["action"], "at": receipt["at"],
                                         "verified": receipt["verified"], "reason": receipt["reason"]}


async def view(orch: Any) -> dict:
    """What the window shows: the offer, or the job, its latest result, its audit line and the clock."""
    shown: dict[str, Any] = {"state": "unavailable", "blocked": None, "offer": None, "job": None, "run": None,
                             "running": False, "audit": None, "activation": None}
    if not available(orch):
        return shown
    from .jobs import MAX_TEXT

    store = _runner(orch).store
    try:
        row = store.suggestions.row(KEY)
    except KeyError:
        return shown
    if row["state"] == "pending":
        offer = store.suggestions.view(KEY)
        if offer is None:
            return shown
        shown |= {"state": "offered", "blocked": _blocked(orch),
                  "offer": {key: offer[key] for key in ("name", "schedule_text", "timezone", "revision")}}
        return shown
    shown["state"] = row["state"]
    if row["state"] != "accepted":
        return shown
    state = activation_state()
    shown["activation"] = {key: state.get(key) for key in ("activated", "seconds", "inferred_start")}
    shown["audit"] = await asyncio.to_thread(_entry, orch, row["job_id"])
    job = store.get(row["job_id"])
    if job is None:
        return shown
    shown["job"] = {"id": job.id, "name": job.name, "schedule_text": job.schedule_text,
                    "timezone": str(store._schedule_zone()), "paused_reason": job.paused_reason}
    shown["running"] = any(request["job_id"] == job.id for request in store.dispatch.outstanding())
    finished = (run for run in store.runs(job.id, limit=5) if run.status != "pending")
    if (run := next(finished, None)) is not None:
        text = run.summary or run.error or ""
        shown["run"] = {"id": run.id, "status": run.status, "at": run.finished_at, "text": text,
                        "cut": len(text) >= MAX_TEXT}
    return shown
