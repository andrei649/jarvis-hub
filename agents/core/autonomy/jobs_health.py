"""Read-only scheduler diagnostics; never execute jobs or inspect credentials."""

from datetime import UTC, datetime


def diagnostics(runner, scheduler) -> dict:
    from ..scheduler_health import read_owner, read_pulse

    try:
        recovery = runner.recovery_report()
    except Exception:
        # A failed history read must not hide the job controls or imply an empty scan.
        recovery = {"scan": "unavailable", "checked_at": None, "failures": 0, "recent": [], "more": False}
    return {"pulse": read_pulse(scheduler), "owner": read_owner(scheduler, runner.store), "recovery": recovery}


BLOCKING = {"model_unavailable", "delivery_unavailable"}


def readiness(runner, job):
    """Local configuration only. Keep the final route and send checks at point of use."""
    from .jobs_text import text_targets

    kind = job.action.get("type")
    if kind == "ask" and not job.options.get("no_agent"):
        orch = runner._orch
        try:
            agent = runner._scheduled_agent(job.action)
        except ValueError:
            yield "model_unavailable", "Restore the scheduled agent or select an available agent."
        else:
            if not any(callable(getattr(orch, name, None)) for name in ("process_detailed", "process")):
                yield "model_unavailable", "No model path is available for ask jobs. Restore the model service."
            else:
                from ..llm.job_selection import model_problem
                issue = model_problem(getattr(orch, "llm_router", None), agent, job.options)
                if issue:
                    yield "model_unavailable", issue

    if kind == "task" or (kind == "ask" and not job.action.get("deliver", True)):
        return
    if job.action.get("media_ids"):
        # Media has its own adapter contract and checks account binding when it sends.
        if "telegram" not in (getattr(runner._orch, "channels", None) or {}):
            yield "channel_unavailable", "Telegram media delivery is not connected."
        return
    targets = text_targets(job.options, job.action.get("channel"))
    delivery = runner.text_delivery
    missing = []
    for target in targets:
        try:
            destination = delivery.destination(target)
        except Exception:
            # A temporary settings read failure does not establish a missing destination.
            yield "channel_unavailable", "Could not read delivery settings. Check again before running."
            continue
        issue = delivery.destination_problem(target, destination)
        if issue:
            missing.append(issue)
    if not missing:
        return
    # Direct sends require every destination. Script output can reach the remaining ones.
    scripted = any(job.options.get(key) for key in ("script", "monitor_script", "monitor_url"))
    if ((not scripted or len(missing) == len(targets)) and kind in {"ask", "brief"}
            and not job.options.get("no_agent") and not runner.quiet_hours()):
        yield "delivery_unavailable", "Repair the required delivery configuration. " + ". ".join(missing)
    else:
        for issue in missing:
            yield "channel_unavailable", issue


def inspect_jobs(runner) -> dict:
    from ..job_toolsets import catalog, resolve_job_policy
    from ..scheduler_health import PULSE_ID
    from ..settings_db import SettingsUnreadable, read_job_tool_policy
    server = getattr(runner._orch, "tool_rpc", None)
    now = datetime.fromtimestamp(runner._now(), UTC)
    jobs = runner.store.list()
    outcomes = runner.store.scheduler_results()
    script_attempts = {r['job_id']: r for r in runner.store.script_attempts.rows()}
    channels = sorted((getattr(runner._orch, "channels", None) or {}).keys())
    problems = []
    rows = []

    def problem(job_id, code, reason):
        problems.append({"job_id": job_id, "code": code, "reason": reason})

    try:
        policy_settings = read_job_tool_policy()
    except SettingsUnreadable:
        policy_settings = None
        problem(None, "tool_policy_unreadable", "Scheduled tool policy store is unavailable")

    scheduler = None
    registered = {}
    try:
        scheduler = runner._scheduler()
        if scheduler is not None:
            registered = {str(job.id): job for job in scheduler.get_jobs()}
    except Exception:
        problem(None, "scheduler_unreadable", "Scheduler state could not be read")
    alive = scheduler is not None and bool(getattr(scheduler, "running", False))
    if not alive or getattr(scheduler, "state", 1) != 1:
        problem(None, "scheduler_not_running", "Scheduler is stopped or paused")
    if getattr(scheduler, "_nerva_health_error", False):
        problem(None, "health_recording_failed", "Scheduler outcomes could not be persisted")
    try:
        # Jobs fire in the app's own zone (H450), which can differ from the host scheduler's.
        zone = str(runner.scheduler_timezone())
    except ValueError as exc:
        zone = "unknown"
        problem(None, "timezone_unavailable", str(exc))
    evidence = diagnostics(runner, scheduler)
    # Keep the public codes explicit so the troubleshooting guide can check their spelling.
    pulse = f"scheduler_pulse_{evidence['pulse']['state']}"
    if pulse in {"scheduler_pulse_waiting", "scheduler_pulse_stale", "scheduler_pulse_unavailable"}:
        problem(None, pulse, "No recent scheduler callback confirmed in this hub process")
    owner = evidence["owner"]
    if owner["advice"]:
        problem(None, "scheduler_owned_elsewhere", f"{owner['summary']}. {owner['advice']}")
    elif owner["state"] == "unverified" or (owner["state"] == "this_process" and not owner["recorded"]):
        problem(None, "scheduler_owner_unverified",
                "The scheduler lock or its owner record could not be used. Check the data folder")
    scan = f"recovery_{evidence['recovery']['scan']}"
    if scan in {"recovery_failed", "recovery_incomplete", "recovery_unavailable", "recovery_skipped"}:
        problem(None, scan, "Check missed slots and request history before repeating work")

    def next_run(job_id, entry):
        value = getattr(entry, "next_run_time", None)
        if value is None:
            problem(job_id, "missing_next_run", "Active job has no next run")
            return None
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
            problem(job_id, "invalid_next_run", "Next run must be a timezone-aware timestamp")
            return None
        if value < now:
            problem(job_id, "overdue", "Next run is in the past")
        return value.isoformat()

    owner_ids = {f"job-{job.id}" for job in jobs}
    for job in jobs:
        row = {"job_id": job.id, "active": bool(job.runnable), "next_run_at": None}
        rows.append(row)
        row['requested_reasoning_effort'] = job.options.get('reasoning_effort')
        try:
            if policy_settings is None:
                raise ValueError('scheduled tool policy store is unavailable')
            policy = resolve_job_policy(job.options, server, settings=policy_settings)
            row['toolset_upper_bound'] = sorted(policy.allowed_names)
            row['toolset_source'] = policy.source
            row['toolset_removed'] = sorted(policy.removed_names)
        except (ValueError, KeyError, TypeError) as exc:
            row['toolset_upper_bound'] = []
            row['toolset_source'] = 'unavailable'
            row['toolset_removed'] = []
            problem(job.id, 'toolsets_unavailable', str(exc))
        outcome = outcomes.get(f"job-{job.id}")
        row["last_outcome"] = outcome
        if outcome and outcome["status"] not in {"ok", "pending"}:
            problem(job.id, "last_run_" + outcome["status"], "Last scheduled execution did not succeed")
        if job.last_status == "failed":
            problem(job.id, "last_run_failed", "Last execution failed")
        if job.last_delivery_status == "failed":
            problem(job.id, "last_delivery_failed", "Last delivery failed")
        count = runner.store.deliveries.open_count(job.id)
        if count:
            problem(job.id, "delivery_needs_review", f"{count} text deliveries need review in Jobs")
        attempt = script_attempts.get(job.id)
        if attempt:
            row['script_state'] = attempt['state']
            row['script_task_id'] = attempt['data'].get('task_id')
        if job.options.get('no_agent') and not job.options.get('script'):
            problem(job.id, 'script_required', 'no_agent requires a script')
        if job.options.get('script') or job.options.get('monitor_script'):
            from .jobs_scripts import script_problem
            issue = script_problem(job.options.get('monitor_script') or job.options['script'])
            if issue:
                problem(job.id, 'script_unavailable', issue)
        if 'workdir' in job.options:
            from .jobs_workdir import validate_workdir
            try:
                validate_workdir(job.options['workdir'])
            except ValueError as exc:
                problem(job.id, 'workdir_unavailable', str(exc))
        if job.has_attempt and (job.runnable or job.paused_reason):
            for code, reason in readiness(runner, job):
                problem(job.id, code, reason)
        if not job.runnable:
            continue
        entry = registered.get(f"job-{job.id}")
        if entry is None:
            problem(job.id, "not_registered", "Active job is not registered with the scheduler")
        else:
            row["next_run_at"] = next_run(job.id, entry)
    for job_id, entry in registered.items():
        if job_id not in owner_ids and job_id != PULSE_ID:
            outcome = outcomes.get(job_id)
            rows.append({"job_id": job_id, "active": True, "next_run_at": next_run(job_id, entry),
                         "last_outcome": outcome})
            if outcome and outcome["status"] not in {"ok", "pending"}:
                problem(job_id, "last_run_" + outcome["status"], "Last scheduled execution did not succeed")

    return {
        "ok": not problems, "checked_at": now.isoformat(), "jobs": rows,
        "scheduler": {
            **evidence,
            "alive": alive, "timezone": zone,
            "registered": sorted(key[4:] for key in registered if key.startswith("job-")),
            "jobs": len(jobs), "runnable": sum(bool(job.runnable) for job in jobs),
            "paused": sum(bool(job.paused_reason) for job in jobs),
            "held": runner.store.held_count(), "quiet_hours": runner.quiet_hours(),
        },
        "channels": channels, "delivery_targets": runner.text_delivery.targets(), "problems": problems,
        "supported_options": ["repeat", "deliver", "script", "no_agent", "monitor_script", "monitor_url", "model", "provider", "workdir", "enabled_toolsets", "reasoning_effort", "continuity", "context_from"],
        "model_pin_contract": "Configured providers only; cloud must match policy route. Changed local models require loaded context metadata; other changes require known windows. Current defaults retain existing window estimates; completion caps at 25%. Recent conversation and agent context remain; compression is deterministic and embedding recall is omitted.",
        "script_contract": "Bounded Python, fresh approval each run; no shell. Optional approved workdir only with script and no_agent true; no model workspace context",
        "toolsets": catalog(server),
        "toolset_contract": "Model-bearing ask only. Job list, then cron platform list, then registered legacy tools; operator groups and live interactive tools are removed. Selected installed groups are an upper bound, intersected with posture and approvals. No dynamic plugin groups.",
        "reasoning_contract": "A canonical per-job rung overrides the global effort request; cloud transports clamp by selected model. LM Studio and Ollama refuse explicit job rungs before generation because no verified local wire control exists.",
        "unsupported_options": ["model_workdir", "skills"],
    }
