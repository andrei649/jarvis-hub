"""Persist scheduler outcomes without retaining arguments, return data or exceptions."""

import logging
import threading
from datetime import UTC, datetime
from os import getpid
from time import monotonic

from apscheduler.events import (
    EVENT_JOB_ERROR,
    EVENT_JOB_EXECUTED,
    EVENT_JOB_MAX_INSTANCES,
    EVENT_JOB_MISSED,
)

from .autonomy.jobs import JobRun

logger = logging.getLogger(__name__)

_INTERVAL = 15
_STALE = 3 * _INTERVAL
PULSE_ID = "scheduler-pulse"


def install_pulse(scheduler, *, owner=None, recover=None) -> None:
    """Only a dispatched callback can attest to progress in this hub process.

    ``owner`` is the profile's SchedulerOwner. Each beat refreshes its record, or takes
    over from an owner that ended. While this process is the owner, each beat also calls
    ``recover`` to close what any ended process left open: that process need not have been
    the owner, and an attempt that failed is made again on the next beat."""
    started = monotonic()
    scheduler._nerva_owner = owner

    async def beat():
        scheduler._nerva_pulse = (started, getpid(), datetime.now(UTC), monotonic())
        try:
            if owner is not None and owner.beat():
                logger.info("This process took over the scheduler of its profile")
            if owner is not None and owner.held and recover is not None:
                recover()
        except Exception:
            # The pulse and the jobs go on; diagnostics show what the owner record lacks.
            logger.warning("Scheduler owner heartbeat failed", exc_info=True)

    scheduler._nerva_pulse = (started, None, None, None)
    scheduler.add_job(beat, "interval", seconds=_INTERVAL, id=PULSE_ID,
                      next_run_time=datetime.now(UTC), replace_existing=True, coalesce=True,
                      max_instances=1, misfire_grace_time=_INTERVAL)


def read_pulse(scheduler) -> dict:
    """A recent beat proves local dispatch, not exclusive ownership of a profile."""
    sample = getattr(scheduler, "_nerva_pulse", None)
    now, tick = datetime.now(UTC), monotonic()
    result = {"state": "unavailable", "observed_at": now.isoformat(), "last_at": None,
              "age_s": None, "pid": None, "interval_s": _INTERVAL, "stale_s": _STALE}
    if isinstance(sample, tuple):
        started, pid, last, at = sample
        if pid is None:
            result["state"] = "waiting" if tick - started < _STALE else "stale"
        elif pid == getpid():
            # Wall time also catches suspend on clocks that pause during sleep.
            age = max(tick - at, (now - last).total_seconds())
            result.update(pid=pid, last_at=last.isoformat(), age_s=int(age),
                          state="fresh" if 0 <= age < _STALE else "stale")
    if scheduler is None or not getattr(scheduler, "running", False):
        result["state"] = "stopped"
    elif getattr(scheduler, "state", 1) != 1:
        result["state"] = "paused"
    return result


def read_owner(scheduler, store) -> dict:
    """The process that owns this profile's scheduler, even when it is not this one."""
    from .autonomy.jobs_owner import SchedulerOwner, unverified_report

    try:
        return (getattr(scheduler, "_nerva_owner", None) or SchedulerOwner(store._path)).read()
    except Exception:
        # A failed lookup must not hide the job controls, nor pass for a healthy owner.
        logger.warning("Scheduler owner could not be read", exc_info=True)
        return unverified_report()


def _returned_status(value) -> str:
    if isinstance(value, JobRun):
        return value.status
    if not isinstance(value, dict):
        return "ok"
    explicit = value.get("_scheduler_status")
    if explicit in {"failed", "skipped"}:
        return explicit
    # These are the existing native job contracts, not arbitrary error-text matching.
    if value.get("reason") in {"probe_failed", "scan_failed", "living_memory_failed"}:
        return "failed"
    reprojection = value.get("reprojection")
    if isinstance(reprojection, dict) and reprojection.get("reason") == "reprojection_failed":
        return "failed"
    decay = value.get("decay")
    if isinstance(decay, dict) and decay.get("reason") == "decay_failed":
        return "failed"
    skipped = value.get("skipped")
    if skipped is True or (isinstance(skipped, str) and skipped and value.get("ok") is False):
        return "skipped"
    return "failed" if value.get("ok") is False else "ok"


def install_scheduler_health(scheduler, store) -> None:
    """Install once per scheduler; recording failures must not affect job execution."""
    if getattr(scheduler, "_nerva_health_listener", None) is not None:
        return
    pending = set()
    overflow = False
    lock = threading.Lock()

    def persist(event):
        nonlocal overflow
        statuses = {EVENT_JOB_ERROR: "failed", EVENT_JOB_MISSED: "missed",
                    EVENT_JOB_MAX_INSTANCES: "max_instances"}
        try:
            status = statuses.get(event.code) or _returned_status(getattr(event, "retval", None))
            if status == "skipped":
                return
            store.record_scheduler_result(str(event.job_id), status)
            pending.discard(event.job_id)
            scheduler._nerva_health_error = bool(pending) or overflow
        except Exception:
            if len(pending) < 256:
                pending.add(event.job_id)
            else:
                overflow = True
            scheduler._nerva_health_error = True
            logger.warning("Scheduler health outcome could not be persisted")

    def record(event):
        # A probe describes this process only. Persisting a misfire would outlive recovery.
        if event.job_id == PULSE_ID:
            return
        with lock:
            persist(event)

    scheduler.add_listener(record, EVENT_JOB_EXECUTED | EVENT_JOB_ERROR | EVENT_JOB_MISSED | EVENT_JOB_MAX_INSTANCES)
    scheduler._nerva_health_listener = record
    scheduler._nerva_health_error = False
