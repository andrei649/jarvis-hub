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


BLOCKING = frozenset({"config_invalid", "script_required", "script_unavailable", "workdir_unavailable",
                      "toolsets_unavailable", "intake_unavailable", "model_unavailable", "delivery_unavailable"})


def configuration(runner, job):
    """What the saved job names and this machine no longer has: a folder, a script, a valid record."""
    from .jobs_incidents import safe_diagnostic

    options = job.options
    if "workdir" in options:
        from .jobs_workdir import validate_workdir
        try:
            validate_workdir(options["workdir"])
        except ValueError as exc:
            yield "workdir_unavailable", str(exc)
            return      # the script is judged against this folder
    if options.get("no_agent") and not options.get("script"):
        yield "script_required", "no_agent requires a script"
        return
    issue = record_problem(runner, job)
    if issue:
        yield "config_invalid", issue
        return
    script = options.get("monitor_script") or options.get("script")
    if script:
        from .jobs_guard import job_cwd
        from .jobs_scripts import snapshot_script
        try:
            # Reads and compiles at most 2000 bytes; nothing runs. The approved command is
            # built again from the file when the attempt is prepared.
            snapshot_script(script, cwd=job_cwd(options))
        except Exception as exc:
            yield "script_unavailable", safe_diagnostic(
                exc, broker=getattr(runner._orch, "secret_broker", None)) or "The script could not be read."


def record_problem(runner, job) -> str | None:
    """Why the saved action or options are no longer acceptable, or None."""
    from .jobs import validate_action, validate_options

    # The URL intake is reported on its own; its address is screened when it is there.
    screen = getattr(runner.store, "url_screen", None)
    if job.options.get("monitor_url") and _url_intake_problem(runner):
        def screen(_url):
            return None
    try:
        validate_options(job.options, check_scripts=False, url_screen=screen)
    except ValueError as exc:
        return str(exc)
    except Exception:
        return None     # a store that cannot be read now proves nothing; the run itself refuses
    return "; ".join(validate_action(job.action, job.options)) or None


def _url_intake_problem(runner) -> str | None:
    adapter = runner._script_runtime.url_adapter
    if adapter is None:
        return "URL monitor intake is unavailable. It needs enforced approvals."
    try:
        adapter.available()
    except Exception:
        return "URL monitor intake is unavailable. It needs enforced approvals and a working signer."
    return None


def intake_problem(runner, job) -> str | None:
    """Why the approval queue cannot take this job's work, asked without proposing any."""
    options, kind = job.options, job.action.get("type")
    if options.get("monitor_url"):
        return _url_intake_problem(runner)
    if options.get("script") or options.get("monitor_script"):
        scripts = runner._script_runtime
        if not callable(scripts.submit):
            return "Governed script intake is unavailable."
        return scripts.intake_off() if callable(scripts.intake_off) else None
    if kind == "task":
        if not callable(runner._submit_task):
            return "Governed scheduled-task intake is unavailable."
        return runner._task_problem() if callable(runner._task_problem) else None
    if kind == "brief" and getattr(runner._orch, "autonomy_queue", None) is None:
        return "No task queue is available for the brief."
    return None


def _toolset_problem(runner, job):
    from ..settings_db import SettingsUnreadable
    try:
        runner._job_tool_policy(job.options)
    except SettingsUnreadable:
        return "tool_policy_unreadable", "Scheduled tool policy store is unavailable"
    except (ValueError, KeyError, TypeError) as exc:
        return "toolsets_unavailable", str(exc)
    except Exception:
        return "tool_policy_unreadable", "The tools of this hub could not be listed"
    return None


def _agent_problem(orch, agent, options) -> str | None:
    """Why the owner's own settings stop *agent* from answering a scheduled prompt (H260, H076):
    it is switched off for jobs, or the model set for it cannot be used here."""
    from ..agent_overrides import refusal_here
    from ..llm import cloud_spend
    from ..llm.hybrid_router import HybridRouter, RuntimeChoiceRefused
    from ..llm.request_context import job_reasoning_scope
    from ..session_runtime import peek, route_for

    said = refusal_here(orch, agent, "job")
    router = getattr(orch, "llm_router", None)
    pinned = options.get("model") or options.get("provider")
    if said is None and not pinned and isinstance(router, HybridRouter):
        session = getattr(orch, "session_id", None) or "default"
        try:
            with (job_reasoning_scope(options.get("reasoning_effort")),
                  peek(orch, channel="job", session=session, once=False)):
                route_for(router, agent)
        except RuntimeChoiceRefused as exc:
            # A reached daily limit ends by itself, so it is no reason to pause a job.
            said = None if cloud_spend.blocked(router) else exc.public_reply
        except Exception:
            return None     # a choice that cannot be read now proves nothing; the run itself refuses
    return said.removeprefix("\u26a0\ufe0f Nothing was sent: ") if said else None


def readiness(runner, job):
    """Local configuration only. Keep the final route and send checks at point of use."""
    from .jobs_text import text_targets

    for code, reason in configuration(runner, job):
        yield code, reason
        if code in {"config_invalid", "script_required"}:
            return      # nothing below can be read from a record that is itself refused
    issue = intake_problem(runner, job)
    if issue:
        yield "intake_unavailable", issue
    kind = job.action.get("type")
    if kind == "ask" and not job.options.get("no_agent"):
        problem = _toolset_problem(runner, job)
        if problem:
            yield problem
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
                issue = (_agent_problem(orch, agent, job.options)
                         or model_problem(getattr(orch, "llm_router", None), agent, job.options))
                if issue:
                    yield "model_unavailable", issue

    if kind == "task" or (kind == "ask" and not job.action.get("deliver", True)):
        return
    if job.action.get("media_ids"):
        # Media has its own adapter contract. It is checked in quiet hours too: a held
        # attachment needs the same account and recipient.
        try:
            issue = runner.media.blocked_by(job)
        except Exception:
            yield "channel_unavailable", "Could not read delivery settings. Check again before running."
            return
        if issue:
            yield "delivery_unavailable", f"Repair the media delivery. {issue}"
        return
    targets = text_targets(job.options, job.action.get("channel"))
    delivery = runner.text_delivery
    missing, places = [], 0
    for target in targets:
        try:
            routes, _left_out = delivery.routes(job, [target])
        except Exception:
            # A temporary settings read failure does not establish a missing destination.
            places += 1
            yield "channel_unavailable", "Could not read delivery settings. Check again before running."
            continue
        places += len(routes)
        issues = [delivery.destination_problem(route.target, route.destination) for route in routes]
        missing.extend(issue for issue in issues if issue)
    if not missing:
        return
    # Direct sends require every destination. Script output can reach the remaining ones.
    scripted = any(job.options.get(key) for key in ("script", "monitor_script", "monitor_url"))
    # Quiet hours hold a message until the channel may be back; an urgent one does not wait.
    waits = runner.quiet_hours() and job.action.get("urgent") is not True
    if (not scripted or len(missing) == places) and not waits:
        yield "delivery_unavailable", "Repair the required delivery configuration. " + ". ".join(missing)
    else:
        for issue in missing:
            yield "channel_unavailable", issue


def inspect_jobs(runner) -> dict:
    from ..job_toolsets import catalog, resolve_job_policy
    from ..scheduler_health import PULSE_ID
    from ..settings_db import SettingsUnreadable, read_job_tool_policy
    from .jobs_routes import choices
    server = getattr(runner._orch, "tool_rpc", None)
    targets = runner.text_delivery.targets()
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
    if runner.wake.problem:
        problem(None, "wake_not_set", f"Nothing outside the hub will start it for its next job: {runner.wake.problem}")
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
        # A finished or switched-off job is checked only for what its record names.
        waiting = job.has_attempt and (job.runnable or job.paused_reason)
        for code, reason in (readiness if waiting else configuration)(runner, job):
            if code not in ('toolsets_unavailable', 'tool_policy_unreadable'):  # reported above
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
        "channels": channels, "delivery_targets": targets, "delivery_routes": choices(targets, jobs), "problems": problems,
        "supported_options": ["repeat", "deliver", "script", "no_agent", "monitor_script", "monitor_url", "model", "provider", "workdir", "enabled_toolsets", "reasoning_effort", "continuity", "context_from"],
        "model_pin_contract": "Configured providers only; cloud must match policy route. Changed local models require loaded context metadata; other changes require known windows. Current defaults retain existing window estimates; completion caps at 25%. Recent conversation and agent context remain; compression is deterministic and embedding recall is omitted.",
        "script_contract": "Bounded Python, fresh approval each run; no shell. Optional approved workdir only with script and no_agent true; no model workspace context",
        "toolsets": catalog(server),
        "toolset_contract": "Model-bearing ask only. Job list, then cron platform list, then registered legacy tools; operator groups and live interactive tools are removed. Selected installed groups are an upper bound, intersected with posture and approvals. No dynamic plugin groups.",
        "reasoning_contract": "A canonical per-job rung overrides the global effort request; cloud transports clamp by selected model. LM Studio and Ollama refuse explicit job rungs before generation because no verified local wire control exists.",
        "unsupported_options": ["model_workdir", "skills"],
    }
