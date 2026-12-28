"""jobs.py — owner-scheduled jobs (Hermes absorption, wave 2).

Nerva already parsed "every weekday at 7" into a cron expression (`nl_schedule.py`) —
and threw the result away: the only caller was a preview route. It had every other piece
of a scheduler (approval tiers, an interrupt budget, the kill switch, the audit chain) and
no place where the owner could arm a job of their own without editing the repo and
restarting. This module is that place.

A job is a schedule plus one of four actions:

  * ``remind`` — a fixed message to the owner's channel. No model.
  * ``ask``    — a prompt to one agent through the same one-shot path the nightly
                 reflection uses (`Orchestrator.process`), with a **notepad** the job keeps
                 between runs so a daily job reports what changed, not the same three things
                 every morning. The reply is delivered to the owner.
  * ``brief``  — the morning brief or evening retro, on the owner's own time.
  * ``task``   — a governed task enqueued through the autonomy queue, where the policy
                 decides act / notify / ask exactly as for any other task. A job can never
                 skip that queue: this is the one capability where the governance stack is
                 the product, not overhead.

Every attempt is recorded. Three consecutive failures pause the job itself and raise one
incident instead of paging the owner at 03:00 forever. The kill switch pauses every job.
Frequency is bounded (one firing per five minutes at most), the store is bounded (50 jobs,
200 runs each), and every text is length-capped.

Pure and offline-testable: SQLite + WAL like `missions.py`, no orchestrator at import time,
the scheduler and the orchestrator injected as callables.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import hashlib
import json
import logging
import re
import secrets
import sqlite3
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from agents.core import owner_clock, owner_language, reply_attachments
from agents.core.first_action import note_decision
from agents.core.paths import data_path

from ..channels import media_delivery
from ..security.store_seal import SealedConnection, seal_earlier, unopened
from .audit_sink import ActionAuditSink
from .nl_schedule import cron_in_romanian, parse_schedule
from .schedule_timezone import app_schedule_timezone

logger = logging.getLogger("jarvis.autonomy.jobs")

MAX_JOBS = 50
MAX_NAME = 80
MAX_TEXT = 2_000
MAX_NOTEPAD = 4_096
MAX_RUNS_KEPT = 200
MAX_GLOBAL_RUNS_KEPT = 10_000
MAX_FAILURES = 3
MAX_FIRES_PER_DAY = 288  # one firing per five minutes, at most
# H288 (Hermes HERMES_CRON_TIMEOUT): one wall clock for a whole plain cron run (ask / brief /
# remind, delivery included) and a shorter bound on each channel send, so a hung model call or
# a hung Telegram adapter cannot hold the job's gate stripe and its scheduler slot.
# An overrun is an ordinary failed run (``_failed``): the three-strike pause and the incident
# still apply. The script lane keeps its own bounds (jobs_scripts.py). As in Hermes, 0 means
# unbounded: the owner's explicit opt-out for long runs (each channel send stays bounded).
RUN_TIMEOUT_SETTING = "jobs.run_timeout_seconds"
DEFAULT_RUN_TIMEOUT_SECONDS = 900
MAX_RUN_TIMEOUT_SECONDS = 86_400
SEND_TIMEOUT_SECONDS = 30.0


class _ReadinessChanged(Exception):
    """A concurrent edit invalidated a proposed automatic pause."""


def tell_run(job_id: str, run_id: int, status: str, started_at: str, finished_at: str) -> None:
    """H408: a run of a job ended: tell the hooks, the extensions and the outbound webhooks which one and
    how, never what it asked for or answered. How long it took is left out when a time is not known."""
    from ..extensions.events import tell

    try:
        took = int((datetime.fromisoformat(finished_at) - datetime.fromisoformat(started_at)).total_seconds() * 1000)
    except (TypeError, ValueError):
        took = None
    tell("job.completed", job_id=str(job_id), run_id=int(run_id), status=status,
         duration_ms=None if took is None else max(0, took))


class JobRunTimeout(TimeoutError):
    """A plain cron run outlived ``jobs.run_timeout_seconds``."""


def valid_run_timeout(value: Any) -> bool:
    """0 (unbounded, the owner's explicit opt-out) or 1..MAX_RUN_TIMEOUT_SECONDS."""
    return type(value) is int and 0 <= value <= MAX_RUN_TIMEOUT_SECONDS


ACTION_TYPES = ("remind", "ask", "brief", "task", "goal")
_ACTION_KEYS = {
    "remind": {"type", "message", "channel", "urgent", "media_ids"},
    "ask": {"type", "prompt", "agent", "deliver", "urgent", "snapshot"},
    "brief": {"type", "kind", "urgent"},
    "task": {"type", "kind", "title", "payload", "risk_tier"},
    "goal": {"type", "approval"},       # H073: made by an accepted goal card (goal_repeats), by nothing else
}
GOAL_CARD_ONLY = ("a goal repeats as its card says: propose it with an `every:` line (/goal), and remove the old one to "
                  "change its time or its steps")
# Quiet hours (Hermes absorption 4e): a job's message that would land in the owner's
# night is held and delivered when the night ends; an ``urgent`` one may still go, but it
# spends the same daily interrupt budget every other night-time push spends (MOONSHOT §5:
# at most a handful of urgent pushes a day). Held messages are bounded per job — the
# newest are kept — and the flush runs every few minutes on the same scheduler.
MAX_HELD_PER_JOB = 20
HELD_FLUSH_MINUTES = 5
HELD_FLUSH_JOB_ID = "jobs-held-flush"
WAKE_EVERY_S = 20
QUIET_START_SETTING = "ambient.quiet_hours_start"
QUIET_END_SETTING = "ambient.quiet_hours_end"
DEFAULT_QUIET_START = 22
DEFAULT_QUIET_END = 7


def setting_hour(orch, key: str, default: int) -> int:
    """An hour-of-day setting, modulo 24, or *default* when it is not a number that has
    one (an infinity, NaN, text, a list): quiet hours then keep their defaults."""
    get_setting = getattr(orch, "get_setting", None)
    try:
        value = get_setting(key, default) if callable(get_setting) else default
        return int(value) % 24
    except (TypeError, ValueError, OverflowError):
        return default


def quiet_hour(ts: float, zone=None) -> int:
    """H450: the hour quiet hours are judged in — the app zone the triggers fire in
    (*zone*, a callable or a zone; the saved app zone when absent), never the host's.
    Only an unusable saved zone falls back to the host clock, so a bad setting can
    hold or deliver a message but never break the delivery path."""
    try:
        tz = zone() if callable(zone) else (zone or app_schedule_timezone())
    except ValueError:
        return time.localtime(ts).tm_hour
    return datetime.fromtimestamp(ts, tz).hour


def in_quiet_hours(orch) -> bool:
    """Whether what the hub sends on its own waits or stays here now: the owner's night, as his jobs
    read it, also in a hub whose jobs could not be opened."""
    runner = getattr(orch, "jobs", None)
    return runner.quiet_hours() if runner is not None else _is_night(orch, time.time())


def _is_night(orch, ts: float, zone=None) -> bool:
    from .schedule_runtime import is_night

    return is_night(quiet_hour(ts, zone), start=setting_hour(orch, QUIET_START_SETTING, DEFAULT_QUIET_START),
                    end=setting_hour(orch, QUIET_END_SETTING, DEFAULT_QUIET_END))


_CRON_RE = re.compile(r"^\s*(\S+)\s+(\S+)\s+(\S+)\s+(\S+)\s+(\S+)\s*$")
_DOW_NAMES = ("sun", "mon", "tue", "wed", "thu", "fri", "sat", "sun")

STATUS_OK = "ok"
STATUS_FAILED = "failed"
STATUS_SKIPPED = "skipped"


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


# ── values ───────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Job:
    id: str
    name: str
    schedule_text: str
    cron: str
    action: dict
    enabled: bool = True
    blueprint: str | None = None
    created_at: str = ""
    updated_at: str = ""
    last_run_at: str | None = None
    last_status: str | None = None
    last_summary: str = ""
    consecutive_failures: int = 0
    notepad: str = ""
    paused_reason: str | None = None

    options: dict = field(default_factory=dict)
    attempts: int = 0
    last_delivery_status: str | None = None
    #: H455, H115: the chat the owner scheduled it from (jobs_routes.origin_of), or None.
    #: Not configuration: it takes no part in the job's fingerprint and no edit changes it.
    origin: dict | None = field(default=None, repr=False)
    _frozen_kv: list[dict] | None = field(default=None, compare=False, repr=False)
    _frozen_context: list[dict] | None = field(default=None, compare=False, repr=False)
    _frozen_self_output: dict | None = field(default=None, compare=False, repr=False)
    _delivery_run: int | None = field(default=None, compare=False, repr=False)

    @property
    def runnable(self) -> bool:
        return self.enabled and not self.paused_reason and self.has_attempt

    @property
    def has_attempt(self) -> bool:
        return ((not self.options.get("repeat") or self.attempts < self.options["repeat"])
                and not (is_one_shot(self.cron) and self.attempts >= 1))   # H450: a one-shot runs once

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "schedule_text": self.schedule_text,
            "cron": self.cron,
            "action": dict(self.action),
            "enabled": self.enabled,
            "blueprint": self.blueprint,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "last_run_at": self.last_run_at,
            "last_status": self.last_status,
            "last_summary": self.last_summary,
            "consecutive_failures": self.consecutive_failures,
            "notepad": self.notepad,
            "paused_reason": self.paused_reason,
            "runnable": self.runnable,
            "options": dict(self.options),
            "attempts": self.attempts,
            "last_delivery_status": self.last_delivery_status,
            "one_shot": is_one_shot(self.cron),
            "run_at": run_at(self.cron).isoformat() if is_one_shot(self.cron) else None,
        }


@dataclass(frozen=True)
class HeldDelivery:
    """A job's message waiting for the owner's quiet hours to end."""

    id: int
    job_id: str
    text: str
    channel: str | None
    created_at: str

    def as_dict(self) -> dict:
        return {
            "id": self.id, "job_id": self.job_id, "channel": self.channel,
            "created_at": self.created_at, "chars": len(self.text),
        }


@dataclass(frozen=True)
class JobRun:
    id: int
    job_id: str
    started_at: str
    finished_at: str
    status: str
    summary: str = ""
    error: str | None = None

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "job_id": self.job_id,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "status": self.status,
            "summary": self.summary,
            "error": self.error,
        }


# ── schedules ────────────────────────────────────────────────────────────────


def _field_values(field: str, low: int, high: int) -> int:
    """How many distinct values a cron field matches (approximate, never zero)."""
    total = 0
    for token in field.split(","):
        token = token.strip()
        step = 1
        if "/" in token:
            token, raw_step = token.split("/", 1)
            step = max(1, int(raw_step)) if raw_step.isdigit() else 1
        if token in ("*", ""):
            span = high - low + 1
        elif "-" in token:
            a, b = token.split("-", 1)
            if not (a.isdigit() and b.isdigit()):
                raise ValueError(f"bad cron field {field!r}")
            span = max(0, int(b) - int(a) + 1)
        elif token.isdigit():
            span = 1
        else:
            raise ValueError(f"bad cron field {field!r}")
        total += max(1, -(-span // step))
    return max(1, total)


#: A one-shot (H450) is stored in the cron column as this prefix and a UTC ISO time.
ONE_SHOT_PREFIX = "@at "
ONE_SHOT_SPENT = "one-shot already ran"


def is_one_shot(cron: object) -> bool:
    """A run-once job (``@at <UTC ISO>``), not a cron cadence."""
    return isinstance(cron, str) and cron.startswith(ONE_SHOT_PREFIX)


def run_at(cron: object) -> datetime | None:
    """When a one-shot runs (aware, UTC), or None for a cron. Raises ValueError on a
    malformed one-shot."""
    if not is_one_shot(cron):
        return None
    value = datetime.fromisoformat(str(cron)[len(ONE_SHOT_PREFIX):])
    if value.tzinfo is None:
        raise ValueError("a one-shot time carries its zone")
    return value.astimezone(UTC)


@functools.cache
def _owner_cron():
    """The cron trigger of the owner's jobs. Made once, when it is first needed, like every use of
    APScheduler here."""
    from apscheduler.triggers.cron import CronTrigger

    class OwnerCron(CronTrigger):
        """A cron on the owner's clock, also in the night that clock is changed (H620).

        When the clock goes back, the times of one hour come twice. A schedule that names its
        hours means each time once, so the second one is passed over: a reminder for 03:30 is one
        reminder. A schedule for every hour follows real time and keeps both. When the clock goes
        forward, a time that is skipped comes as many minutes later as the clock jumped.
        """

        every_hour = False

        def __init__(self, *, timezone, jitter=None, **fields):
            super().__init__(timezone=timezone, **fields)
            self.wall = CronTrigger(timezone=UTC, **fields)      # the same schedule on a clock nobody changes
            self.spread = jitter                                 # added to the time that was found, not while looking

        def get_next_fire_time(self, previous_fire_time, now):
            return self._apply_jitter(self._due(previous_fire_time, now), self.spread, now)

        def _due(self, previous_fire_time, now):
            start = now.astimezone(UTC)
            if previous_fire_time:
                start = min(start, previous_fire_time.astimezone(UTC) + timedelta(microseconds=1))
            if start.microsecond:                      # whole seconds: the library rounds on the changed clock
                start = start.replace(microsecond=0) + timedelta(seconds=1)
            while (due := self._next_from(start)) is not None:
                shown = due.astimezone(self.timezone)
                if self.every_hour or shown.replace(fold=0).astimezone(UTC) >= due:
                    return shown
                start = due + timedelta(seconds=1)
            return None

        def _next_from(self, start: datetime) -> datetime | None:
            """The first time (UTC) at or after *start*, asked on the clock as it stands and, just
            after it jumped forward, also on the clock as it would have gone on. The library counts
            the way to a later day in elapsed time, so over a jump it lands an hour past midnight and
            leaves out that day's 00:30: the time is asked as the clock shows it as well."""
            clocks = [start.astimezone(self.timezone)]
            earlier = (start - timedelta(hours=3)).astimezone(self.timezone).utcoffset()
            skipped = (start + earlier).replace(tzinfo=self.timezone, fold=0)
            if earlier < clocks[0].utcoffset() and skipped.astimezone(UTC) == start:
                clocks.append(skipped)
            found = [CronTrigger.get_next_fire_time(self, None, clock) for clock in clocks]
            shown = self.wall.get_next_fire_time(None, clocks[0].replace(tzinfo=UTC, fold=0))
            found.append(shown and shown.replace(tzinfo=self.timezone, fold=0))
            return min((due.astimezone(UTC) for due in found if due is not None and due.astimezone(UTC) >= start),
                       default=None)

    return OwnerCron


def schedule_trigger(cron: str, timezone):
    """The APScheduler trigger a stored schedule means: a date for a one-shot, else a cron."""
    if is_one_shot(cron):
        from apscheduler.triggers.date import DateTrigger

        return DateTrigger(run_date=run_at(cron), timezone=timezone)
    kwargs = cron_kwargs(cron)
    trigger = _owner_cron()(**kwargs, timezone=timezone)
    trigger.every_hour = _field_values(kwargs["hour"], 0, 23) == 24
    return trigger


def hub_cron_trigger(timezone, **fields):
    """The cron of one of the hub's own timers, from APScheduler's fields: it keeps to the clock in the
    nights that clock is changed, as the owner's jobs do."""
    trigger = _owner_cron()(timezone=timezone, **fields)
    trigger.every_hour = _field_values(str(fields.get("hour", "*")), 0, 23) == 24
    return trigger


def fires_per_day(cron: str) -> float:
    if is_one_shot(cron):
        run_at(cron)
        return 1.0
    match = _CRON_RE.match(cron)
    if not match:
        raise ValueError("a cron expression has five fields")
    minute, hour = match.group(1), match.group(2)
    return float(_field_values(minute, 0, 59) * _field_values(hour, 0, 23))


class ScheduleRefused(ValueError):
    """A schedule nobody can arm. ``romanian`` is the same reason in Romanian."""

    def __init__(self, reason: str, romanian: str) -> None:
        super().__init__(reason)
        self.romanian = romanian


def resolve_schedule(text: str, *, now: datetime | None = None, zone=None) -> tuple[str, str]:
    """Plain words or a raw five-field cron → (cron, description). Raises ValueError.

    A one-shot (H450: ``in 30m``, ``2026-10-01 09:00``, ``tomorrow at 9``) comes back as
    ``@at <UTC ISO>``; *now* and *zone* anchor it (the clock and the local zone by default).
    """
    raw = (text or "").strip()
    if not raw:
        raise ScheduleRefused("say when — e.g. 'every weekday at 7' or '0 7 * * 1-5'",
                              "spune când, de exemplu „în fiecare zi la 7” sau „0 7 * * 1-5”")
    if _CRON_RE.match(raw) and not re.search(r"[A-Za-z]{3,}", raw):
        cron, description = raw, f"cron {raw}"
    else:
        parsed = parse_schedule(raw, now=now, zone=zone)
        if not parsed.get("ok"):
            raise ScheduleRefused(parsed["error"], parsed["error_ro"])
        if parsed.get("at"):
            return ONE_SHOT_PREFIX + parsed["at"], parsed["description"]
        cron, description = parsed["cron"], parsed["description"]
    try:
        rate = fires_per_day(cron)
    except ValueError as exc:
        raise ScheduleRefused(f"invalid cron {cron!r}: {exc}", f"cron nevalid {cron!r}: {exc}") from None
    if rate > MAX_FIRES_PER_DAY:
        raise ScheduleRefused(
            f"that fires ~{rate:.0f}× a day; the floor is once every five minutes",
            f"ar rula de ~{rate:.0f} ori pe zi; minimul este o dată la cinci minute")
    from apscheduler.triggers.cron import CronTrigger

    CronTrigger(**cron_kwargs(cron), timezone=UTC)
    return cron, description


def _dow_for_apscheduler(field: str) -> str:
    """cron's day-of-week (0/7 = Sunday) → APScheduler's names, which count Monday as 0."""
    if field.strip() in ("*", "?"):
        return "*"
    out = []
    for token in field.split(","):
        token = token.strip()
        step = ""
        if "/" in token:
            token, step = token.split("/", 1)
            step = f"/{step}"
        if "-" in token:
            a, b = token.split("-", 1)
            out.append(f"{_dow_name(a)}-{_dow_name(b)}{step}")
        elif token.isdigit():
            out.append(f"{_dow_name(token)}{step}")
        else:
            out.append(token + step)
    return ",".join(out)


def _dow_name(token: str) -> str:
    text = token.strip().lower()
    if text in _DOW_NAMES:
        return text
    if not text.isdigit() or not 0 <= int(text) <= 7:
        raise ValueError(f"day-of-week must be 0-7 or a name, not {token!r}")
    return _DOW_NAMES[int(text)]


def cron_kwargs(cron: str) -> dict[str, str]:
    match = _CRON_RE.match(cron)
    if not match:
        raise ValueError("a cron expression has five fields")
    minute, hour, day, month, dow = match.groups()
    return {
        "minute": minute,
        "hour": hour,
        "day": day,
        "month": month,
        "day_of_week": _dow_for_apscheduler(dow),
    }


# ── actions ──────────────────────────────────────────────────────────────────


def validate_action(action: Any, options: dict | None = None) -> list[str]:
    """Named reasons an action is not acceptable; empty when it is."""
    if not isinstance(action, dict):
        return ["action must be an object"]
    if unopened(action):
        return ["the job holds a credential that was encrypted with a key this hub no longer has "
                "(security/secrets.enc.key or JARVIS_SECRET_KEY); write its text again"]
    kind = action.get("type")
    if options and ("enabled_toolsets" in options or "reasoning_effort" in options) and kind != "ask":
        return ["toolsets and reasoning effort require a model-bearing ask action"]
    if options and ("model" in options or "provider" in options) and kind != "ask":
        return ["model/provider pins require an ask action"]
    if options and (options.get("script") or (options.get("monitor_script") or options.get("monitor_url"))) and kind != "ask":
        return ["script options require an ask action"]
    if kind not in ACTION_TYPES:
        return [f"action.type must be one of {', '.join(ACTION_TYPES)}"]
    errors = [f"unknown action key {key!r}" for key in sorted(set(action) - _ACTION_KEYS[kind])]
    from .jobs_media import validate_media
    errors.extend(validate_media(action, options))
    if kind == "ask" and "all" in (options or {}).get("deliver", ()):
        from ..kernel.capabilities import LOCAL_ONLY_AGENTS

        # A channel connected later would start carrying this agent's words by itself.
        if str(action.get("agent") or "").strip().lower() in LOCAL_ONLY_AGENTS:
            errors.append(f"{action['agent']} is a strictly local agent: name the channels its results go to, not 'all'")

    def _text(key: str, *, required: bool) -> None:
        value = action.get(key)
        if value is None or value == "":
            if required:
                errors.append(f"action.{key} is required")
            return
        if not isinstance(value, str):
            errors.append(f"action.{key} must be text")
        elif len(value) > MAX_TEXT:
            errors.append(f"action.{key} is longer than {MAX_TEXT} characters")

    if "urgent" in action and not isinstance(action["urgent"], bool):
        errors.append("action.urgent must be true or false")
    if kind == "remind":
        _text("message", required=True)
        _text("channel", required=False)
    elif kind == "ask":
        _text("prompt", required=not bool((options or {}).get("no_agent")))
        _text("agent", required=False)
        if "deliver" in action and not isinstance(action["deliver"], bool):
            errors.append("action.deliver must be true or false")
        if "snapshot" in action:
            if action["snapshot"] != "week":
                errors.append("action.snapshot must be week")
            elif (options or {}).get("no_agent"):
                errors.append("action.snapshot needs an agent that answers; turn no_agent off")
    elif kind == "brief":
        if action.get("kind") not in ("morning", "evening"):
            errors.append("action.kind must be morning or evening")
    elif kind == "goal":
        if type(action.get("approval")) is not int or action["approval"] <= 0:
            errors.append("action.approval must be the number of the accepted goal card")
        if set(options or {}) - {"deliver", "repeat"}:
            errors.append("a goal takes no other options")
    else:
        _text("kind", required=True)
        _text("title", required=True)
        payload = action.get("payload", {})
        if payload is not None and not isinstance(payload, dict):
            errors.append("action.payload must be an object")
        tier = action.get("risk_tier")
        if tier is not None and (isinstance(tier, bool) or not isinstance(tier, int) or not 0 <= tier <= 3):
            errors.append("action.risk_tier must be 0-3")
    return errors


_REPEAT_FOREVER = {"", "forever", "unlimited", "always", "infinite", "∞", "mereu", "la nesfârșit",
                   "la nesfarsit", "pentru totdeauna"}
_REPEAT_WORDS = {"once": 1, "o dată": 1, "o data": 1, "one time": 1, "twice": 2, "de două ori": 2,
                 "de doua ori": 2}
_REPEAT_COUNT = re.compile(r"^(?:x\s*(\d+)|(\d+)\s*(?:x|times?)?|de\s+(\d+)\s+ori)$")


def normalize_repeat(value: Any) -> int | None:
    """``forever | once | 1x | N | "3 times" | "de 3 ori"`` → attempts (1-10000), or None
    for unlimited. Anything else raises ValueError (H450)."""
    if value is None:
        return None
    if isinstance(value, str):
        text = " ".join(value.strip().lower().split())
        if text in _REPEAT_FOREVER:
            return None
        if text in _REPEAT_WORDS:
            return _REPEAT_WORDS[text]
        match = _REPEAT_COUNT.match(text)
        if not match:
            raise ValueError(f"repeat must be forever, once, Nx or a count, not {value!r}")
        value = int(next(g for g in match.groups() if g))
    if type(value) is not int or not 1 <= value <= 10000:
        raise ValueError("repeat must be null or an integer from 1 to 10000 attempts")
    return value


def validate_options(options: Any, *, check_scripts: bool = True, url_screen=None) -> dict:
    if not isinstance(options, dict):
        raise ValueError("options must be an object")
    from ..llm.job_selection import validate_pins
    validate_pins(options)
    unknown = set(options) - {"repeat", "deliver", "script", "no_agent", "monitor_script", "monitor_url", "model", "provider", "workdir", "enabled_toolsets", "reasoning_effort", "continuity", "context_from"}
    if unknown:
        raise ValueError(f"unsupported job options: {', '.join(sorted(unknown))}")
    if 'enabled_toolsets' in options:
        from ..job_toolsets import validate
        validate(options['enabled_toolsets'])
        if options.get('no_agent') is True:
            raise ValueError('enabled_toolsets requires a model-bearing ask action')
    if 'reasoning_effort' in options:
        from ..llm.reasoning_effort import LADDER

        if type(options['reasoning_effort']) is not str or options['reasoning_effort'] not in LADDER:
            raise ValueError('reasoning_effort must be a canonical effort level')
        if options.get('no_agent') is True:
            raise ValueError('reasoning_effort requires a model-bearing ask action')
    if 'workdir' in options:
        if not options.get('script') or options.get('no_agent') is not True or options.get('monitor_script') or options.get('monitor_url'):
            raise ValueError('workdir requires script with no_agent true')
        from .jobs_workdir import validate_workdir
        options = {**options, 'workdir': validate_workdir(options['workdir'])}
    if 'monitor_url' in options:
        if any(options.get(key) for key in ('script', 'monitor_script', 'no_agent')):
            raise ValueError('URL monitor excludes other sources and no_agent')
        if not callable(url_screen):
            raise ValueError('URL monitor screening is unavailable')
        url_screen(options['monitor_url'])
    if 'no_agent' in options and type(options['no_agent']) is not bool:
        raise ValueError('no_agent must be true or false')
    if 'continuity' in options and type(options['continuity']) is not bool:
        raise ValueError('continuity must be true or false')
    if 'context_from' in options:
        from .jobs_outputs import context_ids

        options = {**options, 'context_from': context_ids(options['context_from'])}
    if options.get('no_agent') and not options.get('script'):
        raise ValueError('no_agent requires a script')
    if options.get('monitor_script') and (options.get('script') or options.get('no_agent')):
        raise ValueError('monitor_script excludes script and no_agent')
    for source_key in ('script', 'monitor_script'):
        if source_key not in options:
            continue
        source = options[source_key]
        if not isinstance(source, str) or not source or len(source) > 1024:
            raise ValueError('script must name a bounded Python file')
        if check_scripts:
            from .jobs_scripts import script_problem
            problem = script_problem(source)
            if problem:
                raise ValueError(problem)
    if "repeat" in options:
        options = {**options, "repeat": normalize_repeat(options["repeat"])}
    if "deliver" in options:
        targets = options["deliver"]
        if not isinstance(targets, list) or len(targets) > 8 or any(
            not isinstance(t, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,39}|#[a-z0-9][a-z0-9_-]{0,30}", t) for t in targets
        ) or len(set(targets)) != len(targets):
            raise ValueError("deliver must list up to 8 unique configured channel names, #names from /channels, "
                             "origin (the chat that asked) or all")
    return json.loads(json.dumps(options))


# A first run is skipped when the first slot is nearer than two minutes, or than a
# quarter of the cadence: "every 12 hours" armed 45 minutes before its noon slot waits
# for it instead of running twice within the hour.
FIRST_RUN_SLOT_MARGIN_S = 120
FIRST_RUN_SLOT_SHARE = 0.25


def _cron_values(field: str, low: int, high: int) -> set[int] | None:
    """The values one cron field fires on, or None when it cannot be read."""
    values: set[int] = set()
    for part in field.split(","):
        base, slash, step = part.partition("/")
        try:
            every = int(step) if slash else 1
            if base == "*":
                start, end = low, high
            elif "-" in base:
                first, last = base.split("-", 1)
                start, end = int(first), int(last)
            else:
                start = int(base)
                end = high if slash else start
        except ValueError:
            return None
        if every < 1 or not low <= start <= end <= high:
            return None
        values.update(range(start, end + 1, every))
    return values


def _is_step_set(values: set[int], low: int, high: int) -> bool:
    """``values`` is what ``*/N`` fires on, for some N."""
    return any(values == set(range(low, high + 1, n)) for n in range(1, high - low + 2))


def is_interval_cron(cron: str) -> bool:
    """A clock-free cadence — every N minutes, hourly, every N hours — not a calendar slot.

    What the cron fires on decides, not how it is written: '0 0-23/2' and '0 0,12'
    are '0 */2' and '0 */12'. Every hour with one minute or the minutes of a '*/N',
    or one minute in the hours of a '*/N', and nothing restricting the day, month or
    weekday. "every weekday at 8:00", "every day at 7", two times of day ('0 9,21')
    and '*/5 */2' (every five minutes, but only in even hours) are calendar schedules.
    """
    fields = (cron or "").split()
    if len(fields) != 5 or fields[2:] != ["*", "*", "*"]:
        return False
    minutes, hours = _cron_values(fields[0], 0, 59), _cron_values(fields[1], 0, 23)
    if not minutes or not hours:
        return False
    one_minute = len(minutes) == 1
    if len(hours) == 24:
        return one_minute or _is_step_set(minutes, 0, 59)
    return one_minute and len(hours) > 1 and _is_step_set(hours, 0, 23)


# H459 — catch-up after downtime. A slot the hub was down for is run once at boot when
# it is still recent: within half the job's cadence, between 5 minutes and 6 hours (a
# one-shot gets the 6 hours). Older slots are recorded as missed, never burst-replayed.
# Jobs that fire every 15 minutes or more often just wait for their next slot.
CATCH_UP_GRACE_MIN_S = 300
CATCH_UP_GRACE_MAX_S = 6 * 3600
CATCH_UP_MIN_GAP_S = 15 * 60
CATCH_UP_LOOKBACK_S = 31 * 86400
CATCH_UP_MAX_STEPS = 5000
# APScheduler's misfire grace for the in-process triggers (a one-shot inside it still runs).
ONE_SHOT_MISFIRE_S = 300
#: How far back timer_slot starts looking. A daily time that falls in the hour which daylight
#: saving skips is only found from before that hour, so this is longer than the skip and the
#: 300 s misfire window together.
TIMER_LOOKBACK_S = 3 * 3600
# At most this many catch-up runs are queued per boot; the rest are recorded as missed.
CATCH_UP_MAX_PER_BOOT = 20
# A boot clock this far ahead of the wall clock is not trusted to decide what was missed.
CATCH_UP_CLOCK_SKEW_S = 300


def catch_up_grace(slot_gap: float | None) -> float:
    """How late a missed slot may still be run at boot (seconds)."""
    if slot_gap is None:
        return float(CATCH_UP_GRACE_MAX_S)
    return float(max(CATCH_UP_GRACE_MIN_S, min(CATCH_UP_GRACE_MAX_S, slot_gap / 2)))


def _parse_utc(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _next_utc(trigger, previous, now):
    # Compare elapsed time in UTC. Two local slots can have the same wall clock at fall-back.
    due = trigger.get_next_fire_time(previous, now)
    return due.astimezone(UTC) if due is not None else None


def _clock_ahead(now: datetime | None = None) -> str:
    """A time claimed later than this was claimed while the clock was wrong."""
    return ((now or datetime.now(UTC)).astimezone(UTC) + timedelta(hours=1)).isoformat()


class _SlotAlreadyClaimed(Exception):
    """Another boot already queued or recorded this slot."""


def last_missed_slot(job, now: datetime, timezone, anchor: datetime) -> tuple[datetime | None, float | None]:
    """The newest scheduled slot after *anchor* and at or before *now*, and the cadence
    around it (seconds from that slot to the next; None for a one-shot)."""
    now, anchor = now.astimezone(UTC), anchor.astimezone(UTC)
    if is_one_shot(job.cron):
        due = run_at(job.cron)
        if due is None:
            return None, None
        due = due if due.tzinfo is not None else due.replace(tzinfo=timezone)
        return (due, None) if anchor < due <= now else (None, None)
    trigger = schedule_trigger(job.cron, timezone)
    start = max(anchor, now - timedelta(seconds=CATCH_UP_LOOKBACK_S))
    slot = _next_utc(trigger, None, start + timedelta(microseconds=1))
    last = prior = None
    for _ in range(CATCH_UP_MAX_STEPS):
        if slot is None or slot > now:
            break
        prior, last = last, slot
        slot = _next_utc(trigger, slot, slot + timedelta(seconds=1))
    if last is None:
        return None, None
    following = slot
    # The cron's own period around that slot: the shorter gap on either side, so a
    # weekday job's Friday slot is judged by its daily period, not the weekend gap.
    gaps = [(following - last).total_seconds()] if following is not None else []
    if prior is not None:
        gaps.append((last - prior).total_seconds())
    return last, (min(gaps) if gaps else None)


def timer_slot(job, cron: str, now: datetime, timezone) -> datetime | None:
    """The scheduled time (UTC) that a timer set to *cron* stands for when it fires at *now*.
    Two processes with the same timer get the same answer."""
    return last_missed_slot(replace(job, cron=cron), now, timezone, now - timedelta(seconds=TIMER_LOOKBACK_S))[0]


def first_run_margin(slot_gap: float | None) -> float:
    """How near the first slot may be before a first run would only repeat it."""
    return max(FIRST_RUN_SLOT_MARGIN_S, (slot_gap or 0.0) * FIRST_RUN_SLOT_SHARE)


def first_run_policy(job, *, quiet: bool = False, seconds_to_slot: float | None = None,
                     slot_gap: float | None = None) -> tuple[bool, str]:
    """Whether a job's first run belongs now, by default, and why (H687).

    Hermes' ``/loop`` is an interval, and its first wakeup fires at once
    (LoopManager.set: next_due_at=now); a Hermes cron job waits for its first
    computed run. So only an agent-instruction job — ask, brief or task, or a script
    or monitor source — on an interval cadence runs before its first slot.
    - A calendar schedule waits: a morning brief armed in the evening must not
      deliver now, and a weekday job armed on Saturday must not run on Saturday.
    - A reminder waits: '/remind every weekday at 7 | stand-up' delivered the moment
      it is armed is noise.
    - A repeat-limited job waits: the first run would spend one of its few attempts
      and could leave the slot the owner scheduled unserved (critic note 15).
    - Nothing runs during quiet hours: the output would be held and delivered after
      the next fresh run's.
    - Nothing runs when the first slot is near (first_run_margin): that slot is the
      first run.
    Checked when the job is armed and again when the queued run comes to run.
    """
    if is_one_shot(job.cron):
        return False, "one-shot"
    options = job.options or {}
    if options.get("repeat"):
        return False, "repeat-limited"
    source = options.get("script") or options.get("monitor_script") or options.get("monitor_url")
    if not source and (job.action or {}).get("type") not in ("ask", "brief", "task"):
        return False, "reminder"
    if not is_interval_cron(job.cron):
        return False, "calendar"
    if quiet:
        return False, "quiet hours"
    if seconds_to_slot is not None and seconds_to_slot < first_run_margin(slot_gap):
        return False, "slot"
    return True, "interval"


def first_run_decision(job, *, explicit: bool | None = None, quiet: bool = False,
                       seconds_to_slot: float | None = None, slot_gap: float | None = None) -> tuple[bool, str]:
    """Whether a new job fires once now, before its first slot, and why (H687).

    A paused or disabled job never does. ``explicit`` (the create call's
    ``first_run``) overrides first_run_policy either way; otherwise the policy decides.
    """
    if not job.runnable:
        return False, "not runnable"
    if is_one_shot(job.cron):
        # H450: never early, even when asked — it would spend the only run and leave the
        # time the owner chose unserved.
        return False, "one-shot"
    if explicit is not None:
        return bool(explicit), "asked" if explicit else "opted out"
    return first_run_policy(job, quiet=quiet, seconds_to_slot=seconds_to_slot, slot_gap=slot_gap)


_FIRST_RUN_NOTES = {
    "quiet hours": " (quiet hours now, so no first run)",
    "slot": " (its first slot is near, so that slot is the first run)",
}
_FIRST_RUN_NOTES_RO = {
    "quiet hours": " (acum sunt orele de liniște, deci fără o primă rulare)",
    "slot": " (ora programată e aproape, așa că aceea este prima rulare)",
}


def arm_confirmation(job, first_run: dict | None, *, why: str = "", scheduler_alive: bool = True,
                     safe_mode: bool = False) -> str:
    """The one wording every creation surface uses for what happens next. In safe mode
    (H275) the job is saved and not armed until a normal boot. A schedule said in Romanian, or a
    Romanian page, gets it in Romanian (H284)."""
    if owner_language.of(job.schedule_text) == owner_language.ROMANIAN:
        return _arm_confirmation_ro(job, first_run, why, scheduler_alive, safe_mode)
    if safe_mode:
        idle = " — safe mode: it is saved, and nothing fires until a normal boot"
    elif not scheduler_alive:
        idle = " — the scheduler is not running, so nothing fires until it is"
    else:
        idle = ""
    if is_one_shot(job.cron):
        return f"{job.schedule_text}: runs once at {owner_clock.shown(run_at(job.cron))}{idle}"
    cadence = f"{job.schedule_text} ({job.cron})"
    if first_run:
        # Without a scheduler nothing drains the queue: the run is queued, not "now".
        text = f"first run {'queued' if idle else 'now'}, then {cadence}"
    elif why.startswith("not queued"):
        text = f"first run {why}; {cadence}, on its cadence"
    else:
        text = f"{cadence}, on its cadence{_FIRST_RUN_NOTES.get(why, '')}"
    return text + idle


def _arm_confirmation_ro(job, first_run: dict | None, why: str, scheduler_alive: bool, safe_mode: bool) -> str:
    idle = (" — mod sigur: e salvat și nimic nu pornește până la o pornire normală" if safe_mode
            else "" if scheduler_alive else " — planificatorul nu rulează, deci nimic nu pornește până nu merge")
    if is_one_shot(job.cron):
        return f"{job.schedule_text}: rulează o singură dată, pe {owner_clock.shown(run_at(job.cron), '%d.%m.%Y la %H:%M')}{idle}"
    cadence = f"{job.schedule_text} ({cron_in_romanian(job.cron)})"
    if first_run:
        text = f"prima rulare {'așteaptă în coadă' if idle else 'acum'}, apoi {cadence}"
    elif why.startswith("not queued"):
        text = f"prima rulare nu a intrat în coadă{why.removeprefix('not queued')}; {cadence}, după program"
    else:
        text = f"{cadence}, după program{_FIRST_RUN_NOTES_RO.get(why, '')}"
    return text + idle


# ── blueprints ───────────────────────────────────────────────────────────────

BLUEPRINTS: dict[str, dict] = {
    "morning_brief": {
        "title": "Morning brief",
        "description": "What happened overnight and what needs you, from the task queue and memory.",
        "schedule_text": "every day at 7:00",
        "action": {"type": "brief", "kind": "morning"},
        "params": ["schedule_text"],
    },
    "evening_retro": {
        "title": "Evening retro",
        "description": "What was delivered today and what is still waiting on you.",
        "schedule_text": "every day at 20:00",
        "action": {"type": "brief", "kind": "evening"},
        "params": ["schedule_text"],
    },
    "reminder": {
        "title": "Reminder",
        "description": "A fixed message to you, on a schedule. No model is involved.",
        "schedule_text": "every day at 9:00",
        "action": {"type": "remind", "message": ""},
        "params": ["schedule_text", "message"],
    },
    "ask_agent": {
        "title": "Ask an agent on a schedule",
        "description": (
            "A prompt to one agent, on a schedule. The agent keeps a notepad between runs so it "
            "reports what changed, not the same three things every morning."
        ),
        "schedule_text": "every weekday at 8:00",
        "action": {"type": "ask", "prompt": "", "agent": "jarvis", "deliver": True},
        "params": ["schedule_text", "prompt", "agent"],
    },
    "inbox_watch": {
        "title": "Important mail watch",
        "description": (
            "Every two hours Friday checks the inbox for anything that needs you and reports "
            "only what is new since her last note."
        ),
        "schedule_text": "every 2 hours",
        "action": {
            "type": "ask",
            "prompt": (
                "Check my inbox for anything that needs me. Compare with your notes from last "
                "time and report only what is new or changed. If nothing needs me, say so in "
                "one line."
            ),
            "agent": "friday",
            "deliver": True,
        },
        "params": ["schedule_text"],
    },
}


from .jobs_blueprints import (
    deep_link,
    extend_catalog,
    schedule_for,
    slash_form,
    validate_params,
)

extend_catalog(BLUEPRINTS)


def blueprint_catalog() -> list[dict]:
    return [
        {"id": bid, **{key: (dict(value) if isinstance(value, dict) else value) for key, value in spec.items()},
         "slash": slash_form(bid, spec), "link": deep_link(bid, spec)}
        for bid, spec in BLUEPRINTS.items()
    ]


def instantiate_blueprint(blueprint_id: str, params: Mapping[str, Any] | None = None) -> tuple[str, str, dict]:
    """(name, schedule_text, action) for a blueprint plus the owner's parameters."""
    spec = BLUEPRINTS.get(str(blueprint_id or ""))
    if spec is None:
        raise ValueError(f"unknown blueprint {blueprint_id!r}")
    params = dict(params or {})
    unknown = sorted(set(params) - set(spec["params"]))
    if unknown:
        raise ValueError(f"blueprint {blueprint_id} takes {', '.join(spec['params'])}; not {', '.join(unknown)}")
    values = validate_params(spec, params)
    schedule_text = schedule_for(spec, params, values)
    action = dict(spec["action"])
    if spec.get("template"):
        key = "message" if action["type"] == "remind" else "prompt"
        action[key] = action[key].format_map(values)
        return str(spec["title"]), schedule_text, action
    for key in spec["params"]:
        if key in ("schedule_text", "time", "days"):
            continue
        if values[key] is not None:
            action[key] = values[key]
    for key in ("message", "prompt"):
        if key in action and not str(action.get(key) or "").strip():
            raise ValueError(f"blueprint {blueprint_id} needs a {key}")
    return str(spec["title"]), schedule_text, action


# ── the store ────────────────────────────────────────────────────────────────

_JOB_COLUMNS = (
    "id", "name", "schedule_text", "cron", "action", "enabled", "blueprint", "created_at",
    "updated_at", "last_run_at", "last_status", "last_summary", "consecutive_failures",
    "notepad", "paused_reason", "options", "attempts", "last_delivery_status",
)


class JobCreateReplay(Exception):
    def __init__(self, receipt):
        self.receipt = dict(receipt)


class JobCreationIncomplete(Exception):
    def __init__(self, job_id):
        self.job_id = job_id


class JobStore:
    def __init__(self, db_path: str | Path | None = None) -> None:
        from agents.core.paths import profile_name

        self.profile = profile_name() or "default"
        self._path = Path(db_path) if db_path else data_path("autonomy", "jobs.db")
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        # H288 (HERMES_CRON_SESSION_DB_TIMEOUT): wait for a busy writer as long as the task
        # queue does — the WAL is shared by the gateway drain loop and cron firings.
        self._conn = sqlite3.connect(str(self._path), check_same_thread=False, timeout=30.0,
                                     factory=SealedConnection)
        self._conn.row_factory = sqlite3.Row
        with self._lock, self._conn:
            self._conn.execute("PRAGMA busy_timeout=30000")
            # SQLite can reject a simultaneous journal-mode change without waiting.
            deadline = time.monotonic() + 30
            while True:
                try:
                    self._conn.execute("PRAGMA journal_mode=WAL")
                    break
                except sqlite3.OperationalError as exc:
                    if getattr(exc, "sqlite_errorcode", None) != sqlite3.SQLITE_BUSY or time.monotonic() >= deadline:
                        raise
                    time.sleep(0.05)
            # Inspect and migrate the old columns under the same writer lock.
            self._conn.execute("BEGIN IMMEDIATE")
            self._conn.execute(
                """CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, schedule_text TEXT NOT NULL,
                    cron TEXT NOT NULL, action TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1,
                    blueprint TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                    last_run_at TEXT, last_status TEXT, last_summary TEXT NOT NULL DEFAULT '',
                    consecutive_failures INTEGER NOT NULL DEFAULT 0,
                    notepad TEXT NOT NULL DEFAULT '', paused_reason TEXT
                )"""
            )
            self._conn.execute(
                """CREATE TABLE IF NOT EXISTS job_runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT NOT NULL,
                    started_at TEXT NOT NULL, finished_at TEXT NOT NULL, status TEXT NOT NULL,
                    summary TEXT NOT NULL DEFAULT '', error TEXT
                )"""
            )
            columns = {row[1] for row in self._conn.execute("PRAGMA table_info(jobs)")}
            if "options" not in columns:
                self._conn.execute("ALTER TABLE jobs ADD COLUMN options TEXT NOT NULL DEFAULT '{}'")
            if "attempts" not in columns:
                self._conn.execute("ALTER TABLE jobs ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0")
            if "last_delivery_status" not in columns:
                self._conn.execute("ALTER TABLE jobs ADD COLUMN last_delivery_status TEXT")
            if "origin" not in columns:
                self._conn.execute("ALTER TABLE jobs ADD COLUMN origin TEXT")
            self._conn.execute("CREATE INDEX IF NOT EXISTS job_runs_job ON job_runs(job_id, id)")
            self._conn.execute("""CREATE TABLE IF NOT EXISTS job_create_keys (
                profile TEXT NOT NULL, key_hash TEXT NOT NULL, payload_hash TEXT NOT NULL,
                job_id TEXT NOT NULL, state TEXT NOT NULL, first_run_id TEXT,
                PRIMARY KEY(profile, key_hash))""")
            self._conn.execute(
                """CREATE TABLE IF NOT EXISTS job_held (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT NOT NULL,
                    text TEXT NOT NULL, channel TEXT, created_at TEXT NOT NULL
                )"""
            )
            self._conn.execute("CREATE TABLE IF NOT EXISTS job_ticks (job_id TEXT PRIMARY KEY, slot TEXT NOT NULL)")
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS scheduler_results "
                "(job_id TEXT PRIMARY KEY, status TEXT NOT NULL, recorded_at TEXT NOT NULL)"
            )
            self._conn.execute("CREATE TABLE IF NOT EXISTS job_catch_ups (job_id TEXT NOT NULL, "
                               "slot TEXT NOT NULL, claimed_at TEXT NOT NULL, PRIMARY KEY(job_id, slot))")
            columns = {row[1] for row in self._conn.execute("PRAGMA table_info(job_catch_ups)")}
            for name in ("action", "reason", "request_id", "run_id"):
                if name not in columns:
                    self._conn.execute(f"ALTER TABLE job_catch_ups ADD COLUMN {name} TEXT")
        from .jobs_scripts import ScriptAttempts
        self.script_attempts = ScriptAttempts(self)
        from .jobs_dispatch import ManualDispatch
        self.dispatch = ManualDispatch(self)
        from .jobs_delivery import JobDeliveries
        self.deliveries = JobDeliveries(self)
        from .jobs_incidents import JobIncidents
        from .jobs_notepad import JobNotepadKV
        from .jobs_outputs import JobOutputs
        from .jobs_proposals import JobProposals
        self.incidents = JobIncidents(self)
        self.notepad_kv = JobNotepadKV(self)
        self.outputs = JobOutputs(self)
        self.proposals = JobProposals(self)
        from .jobs_suggestions import JobSuggestions
        self.suggestions = JobSuggestions(self)
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            self._conn.execute("""CREATE TABLE IF NOT EXISTS job_direct_attempts (
                run_id INTEGER PRIMARY KEY, job_id TEXT NOT NULL)""")
            # H451: the process (PID and start marker) that claimed the attempt.
            if "owner" not in {row[1] for row in self._conn.execute("PRAGMA table_info(job_direct_attempts)")}:
                self._conn.execute("ALTER TABLE job_direct_attempts ADD COLUMN owner TEXT")
            self._conn.execute("CREATE INDEX IF NOT EXISTS job_direct_attempts_job ON job_direct_attempts(job_id)")
        seal_earlier(self._conn, "jobs.db")

    def record_scheduler_result(self, job_id: str, status: str) -> None:
        """Keep only bounded, structured native execution outcomes, never payloads."""
        if not isinstance(job_id, str) or not job_id or len(job_id) > 200:
            raise ValueError("invalid scheduler job id")
        if status not in {"ok", "pending", "failed", "missed", "max_instances"}:
            raise ValueError("invalid scheduler result status")
        with self._lock:
            self._conn.execute(
                "INSERT INTO scheduler_results VALUES (?, ?, ?) "
                "ON CONFLICT(job_id) DO UPDATE SET status=excluded.status, recorded_at=excluded.recorded_at",
                (job_id, status, datetime.now(UTC).isoformat()),
            )
            self._conn.execute(
                "DELETE FROM scheduler_results WHERE job_id IN "
                "(SELECT job_id FROM scheduler_results ORDER BY recorded_at DESC, job_id LIMIT -1 OFFSET 256)"
            )
            self._conn.commit()

    def scheduler_results(self) -> dict[str, dict]:
        with self._lock:
            rows = self._conn.execute("SELECT job_id, status, recorded_at FROM scheduler_results").fetchall()
        return {row["job_id"]: {"status": row["status"], "recorded_at": row["recorded_at"]} for row in rows}

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    @staticmethod
    def _row_to_job(row: sqlite3.Row) -> Job:
        try:
            action = json.loads(row["action"])
        except ValueError:
            action = {}
        return Job(
            id=row["id"],
            name=row["name"],
            schedule_text=row["schedule_text"],
            cron=row["cron"],
            action=action if isinstance(action, dict) else {},
            enabled=bool(row["enabled"]),
            blueprint=row["blueprint"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            last_run_at=row["last_run_at"],
            last_status=row["last_status"],
            last_summary=row["last_summary"] or "",
            consecutive_failures=int(row["consecutive_failures"] or 0),
            notepad=row["notepad"] or "",
            paused_reason=row["paused_reason"],
            options=json.loads(row["options"]) if isinstance(json.loads(row["options"]), dict) else {},
            attempts=int(row["attempts"]),
            last_delivery_status=row["last_delivery_status"],
            origin=json.loads(row["origin"]) if row["origin"] else None,
        )

    def create(
        self,
        *,
        name: str,
        schedule_text: str,
        action: Mapping[str, Any],
        blueprint: str | None = None,
        options: dict | None = None,
        create_key: str | None = None,
        payload_hash: str | None = None,
        proposal: dict | None = None,
        suggestion: dict | None = None,
        paused_reason: str | None = None,
        origin: dict | None = None,
    ) -> Job:
        """*paused_reason* creates the job paused, in the same write: a job brought from
        elsewhere is never runnable, not even when this process ends right after it.
        *origin* comes from the turn that made the job (jobs_routes.origin_of), never from a
        request body or a model's argument."""
        options = validate_options(options if options is not None else {}, url_screen=getattr(self, 'url_screen', None))
        name = " ".join(str(name or "").split())
        if not name:
            raise ValueError("a job needs a name")
        if len(name) > MAX_NAME:
            raise ValueError(f"the name is longer than {MAX_NAME} characters")
        errors = validate_action(action, options)
        if errors:
            raise ValueError("; ".join(errors))
        from .jobs_guard import guard_job
        guard_job(dict(action), options)  # H457: strict prompt scan + self-lifecycle guard
        cron, _description = resolve_schedule(schedule_text, zone=self._schedule_zone())
        with self._lock:
            conn = self._conn
            conn.execute("BEGIN IMMEDIATE")
            try:
                key_hash = hashlib.sha256(create_key.encode("ascii")).hexdigest() if create_key else None
                if key_hash:
                    bound = conn.execute("SELECT * FROM job_create_keys WHERE profile=? AND key_hash=?",
                                         (self.profile, key_hash)).fetchone()
                    if bound is not None:
                        raise JobCreateReplay(bound)
                if proposal is not None:
                    if cron != proposal["cron"]:
                        raise ValueError("the reviewed schedule changed; request a fresh proposal")
                    # A dismissal and a creation race for the same row. Rollback restores it.
                    if not self.proposals.consume_locked(proposal["id"]):
                        raise KeyError(proposal["id"])
                if suggestion is not None:
                    if cron != suggestion["cron"]:
                        raise ValueError("the reviewed schedule changed; review the suggestion again")
                    self.suggestions.claim_locked(suggestion["key"])
                count = conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
                if count >= MAX_JOBS:
                    raise ValueError(f"the store holds {MAX_JOBS} jobs; delete one first")
                job_id = secrets.token_hex(6)
                now = utc_now()
                conn.execute(
                    """INSERT INTO jobs (id, name, schedule_text, cron, action, enabled, blueprint,
                           created_at, updated_at, options, paused_reason, origin)
                       VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?)""",
                    (job_id, name, str(schedule_text).strip(), cron, json.dumps(dict(action), ensure_ascii=False),
                     blueprint, now, now, json.dumps(options), paused_reason[:MAX_TEXT] if paused_reason else None,
                     json.dumps(origin) if origin else None),
                )
                self.suggestions.settle_locked(job_id, blueprint=blueprint,
                                               key=suggestion["key"] if suggestion is not None else None)
                if key_hash:
                    # A paused job has no first run to wait for: its creation is complete here.
                    conn.execute("INSERT INTO job_create_keys VALUES (?, ?, ?, ?, ?, NULL)",
                                 (self.profile, key_hash, payload_hash, job_id,
                                  "complete" if paused_reason else "pending"))
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
        job = self.get(job_id)
        if job is None:  # pragma: no cover — the row was just inserted under the lock
            raise RuntimeError("job vanished after insert")
        return job

    def complete_create(self, create_key: str, job_id: str, first_run_id: str | None) -> None:
        key_hash = hashlib.sha256(create_key.encode("ascii")).hexdigest()
        with self._lock, self._conn:
            updated = self._conn.execute(
                "UPDATE job_create_keys SET state='complete', first_run_id=? "
                "WHERE profile=? AND key_hash=? AND job_id=? AND state='pending'",
                (first_run_id, self.profile, key_hash, job_id),
            ).rowcount
            if updated != 1:
                raise RuntimeError("job creation receipt could not be completed")

    def create_receipt(self, create_key: str) -> dict | None:
        key_hash = hashlib.sha256(create_key.encode("ascii")).hexdigest()
        with self._lock:
            row = self._conn.execute("SELECT * FROM job_create_keys WHERE profile=? AND key_hash=?",
                                     (self.profile, key_hash)).fetchone()
        return dict(row) if row else None

    def forget_create(self, create_key: str, job_id: str) -> bool:
        """Free *create_key* for another creation once the job it made is deleted."""
        key_hash = hashlib.sha256(create_key.encode("ascii")).hexdigest()
        with self._lock, self._conn:
            return self._conn.execute(
                "DELETE FROM job_create_keys WHERE profile=? AND key_hash=? AND job_id=? "
                "AND NOT EXISTS (SELECT 1 FROM jobs WHERE id=job_create_keys.job_id)",
                (self.profile, key_hash, job_id)).rowcount > 0

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            return self._get_locked(job_id)

    def _get_locked(self, job_id: str) -> Job | None:
        row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (str(job_id),)).fetchone()
        return self._row_to_job(row) if row else None

    def list(self) -> list[Job]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM jobs ORDER BY created_at, id").fetchall()
        return [self._row_to_job(row) for row in rows]

    def update(self, job_id: str, **fields: Any) -> Job:
        """Update only named mutable columns; never replay a stale job snapshot.

        SQLite serializes each UPDATE across independent connections. Reservations own
        the attempts column exclusively, so a notepad/status/config write cannot undo one.
        """
        allowed = set(_JOB_COLUMNS) - {"id", "created_at", "attempts"}
        unknown = sorted(set(fields) - allowed)
        if unknown:
            raise ValueError(f"unknown or immutable job fields {unknown}")
        values = dict(fields)
        for key in ("action", "options"):
            if key in values:
                values[key] = json.dumps(dict(values[key]), ensure_ascii=False)
        if "enabled" in values:
            values["enabled"] = int(bool(values["enabled"]))
        if "notepad" in values:
            values["notepad"] = str(values["notepad"] or "")[:MAX_NOTEPAD]
        if "last_summary" in values:
            values["last_summary"] = str(values["last_summary"] or "")[:MAX_TEXT]
        if "consecutive_failures" in values:
            values["consecutive_failures"] = int(values["consecutive_failures"])
        values["updated_at"] = utc_now()
        # Column identifiers come exclusively from the fixed allowlist above; data is bound.
        assignments = ", ".join(f"{key} = ?" for key in values)
        with self._lock:
            cursor = self._conn.execute(
                f"UPDATE jobs SET {assignments} WHERE id = ?",  # nosec B608
                (*values.values(), str(job_id)),
            )
            self._conn.commit()
            if cursor.rowcount == 0:
                raise KeyError(job_id)
        updated = self.get(job_id)
        if updated is None:
            raise KeyError(job_id)
        return updated

    def edit(
        self,
        job_id: str,
        *,
        name: str | None = None,
        schedule_text: str | None = None,
        action: Mapping[str, Any] | None = None,
        options: dict | None = None,
        continuity: bool | None = None,
        context_from: str | list[str] | None = None,
        proposal: dict | None = None,
    ) -> Job:
        """Change what an existing job *is*, under the same rules that created it.

        Deliberately not ``update``. ``update`` is the internal field setter the runner
        uses to record outcomes, and it trusts its caller: it does not trim a name, does
        not run :func:`validate_action`, and — the trap — writes ``schedule_text`` without
        touching ``cron``. An owner-facing edit that went through it would show the new
        schedule everywhere while the job kept firing on the old one. So the cron is always
        re-derived from the text here, exactly as ``create`` derives it.

        Only owner-authored configuration is editable. Run history, failure counts
        and ``paused_reason`` are outcomes, not settings: an edit must not silently resume a
        paused job or forgive its failures — ``resume`` is the verb for that.
        """
        if continuity is not None and type(continuity) is not bool:
            raise ValueError("continuity must be true or false")
        if options is not None and (continuity is not None or context_from is not None):
            raise ValueError("additive continuity or context_from and replacement options cannot be combined")
        if all(value is None for value in (name, schedule_text, action, options, continuity, context_from)):
            raise ValueError("an edit needs a name, a schedule or an action")

        # H457: the unattended-lane guards may read referenced scripts, so they run on the
        # proposed job before the store lock is taken; the transaction then checks that the
        # job it edits is the one that was guarded.
        guarded = None
        if action is not None or options is not None or continuity is not None or context_from is not None:
            before = self.get(job_id)
            if before is None:
                raise KeyError(job_id)
            proposed = options
            if continuity is not None or context_from is not None:
                proposed = dict(before.options)
                if continuity is not None:
                    proposed["continuity"] = continuity
                if context_from is not None:
                    proposed["context_from"] = context_from
            if proposed is None:
                proposed = before.options
            from .jobs_guard import guard_job, guard_key
            guard_job(dict(action) if action is not None else before.action, proposed)
            guarded = guard_key(dict(action) if action is not None else before.action, proposed)
        with self._lock:
            conn = self._conn
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
                if row is None:
                    raise KeyError(job_id)
                current = self._row_to_job(row)
                if "goal" in {current.action.get("type"), (action or {}).get("type")}:
                    raise ValueError(GOAL_CARD_ONLY)
                fields: dict[str, Any] = {}
                proposed_options = options
                if continuity is not None or context_from is not None:
                    proposed_options = dict(current.options)
                    if continuity is not None:
                        proposed_options["continuity"] = continuity
                    if context_from is not None:
                        proposed_options["context_from"] = context_from
                if proposed_options is not None:
                    fields["options"] = validate_options(
                        proposed_options, url_screen=getattr(self, "url_screen", None))
                if name is not None:
                    cleaned = " ".join(str(name).split())
                    if not cleaned:
                        raise ValueError("a job needs a name")
                    if len(cleaned) > MAX_NAME:
                        raise ValueError(f"the name is longer than {MAX_NAME} characters")
                    fields["name"] = cleaned
                if action is not None or proposed_options is not None:
                    errors = validate_action(action if action is not None else current.action,
                                             fields.get("options", current.options))
                    if errors:
                        raise ValueError("; ".join(errors))
                    if action is not None:
                        fields["action"] = dict(action)
                    from .jobs_guard import guard_key
                    effective = guard_key(fields.get("action", current.action), fields.get("options", current.options))
                    if effective != guarded:
                        # Changed between the unlocked guard pass and this transaction.
                        raise ValueError("the job changed while it was being edited; try again")
                if schedule_text is not None:
                    text = str(schedule_text).strip()
                    if not text:
                        raise ValueError("a job needs a schedule")
                    try:
                        cron, _description = resolve_schedule(text, zone=self._schedule_zone())
                    except ScheduleRefused:
                        # A page sends the words back with any edit. Words that were taken once stand
                        # for the schedule they have, so that the job can still be renamed.
                        if text != current.schedule_text or is_one_shot(current.cron):
                            raise
                        cron = current.cron
                    fields["schedule_text"] = text
                    fields["cron"] = cron
                if proposal is not None:
                    self.proposals.claim_change_locked(proposal, current, fields.get("cron", current.cron))
                for key in ("action", "options"):
                    if key in fields:
                        fields[key] = json.dumps(fields[key], ensure_ascii=False)
                fields["updated_at"] = utc_now()
                assignment = ", ".join(f"{key}=?" for key in fields)
                conn.execute(f"UPDATE jobs SET {assignment} WHERE id=?", (*fields.values(), job_id))  # nosec B608 - keys are literals set above; values bound
                if schedule_text is not None and is_one_shot(cron) and cron != current.cron:
                    # The new one-shot time is a new chance, in this same edit transaction.
                    conn.execute("UPDATE jobs SET attempts=0 WHERE id=?", (job_id,))
                updated = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
        return self._row_to_job(updated)

    def _reset_attempts(self, job_id: str) -> Job:
        with self._lock:
            self._conn.execute("UPDATE jobs SET attempts = 0 WHERE id = ?", (job_id,))
            self._conn.commit()
        job = self.get(job_id)
        if job is None:  # pragma: no cover — deleted between the two statements
            raise KeyError(job_id)
        return job

    def _schedule_zone(self):
        """Use the bound runner's app zone, or the saved app zone without a runner."""
        zone = getattr(self, "schedule_zone", None)
        return zone() if callable(zone) else app_schedule_timezone()

    def catch_up_report(self) -> tuple[list[dict], bool]:
        with self._lock:
            rows = self._conn.execute("""SELECT c.job_id,c.slot,c.action,c.reason,c.request_id,
                COALESCE(c.run_id,CAST(r.run_id AS TEXT)) AS run_id,h.status AS run_status,
                CASE WHEN r.status='waiting' AND h.id IS NULL THEN 'unknown'
                     WHEN r.status='waiting' AND h.status!='pending' THEN 'completed'
                     ELSE r.status END AS status
                FROM job_catch_ups c LEFT JOIN job_requests r ON r.id=c.request_id AND r.job_id=c.job_id
                LEFT JOIN job_runs h ON h.id=CAST(COALESCE(c.run_id,CAST(r.run_id AS TEXT)) AS INTEGER)
                    AND h.job_id=c.job_id
                ORDER BY c.slot DESC,c.job_id DESC LIMIT 21""").fetchall()
        return ([{"job_id": row["job_id"], "slot": row["slot"],
                  "action": row["action"] or "legacy", "reason": row["reason"],
                  "status": row["status"], "request_id": row["request_id"],
                  "run_id": row["run_id"], "run_status": row["run_status"]}
                 for row in rows[:20]], len(rows) > 20)

    def claim_catch_up_locked(self, job_id: str, slot: str) -> None:
        """Share the caller's transaction with the queued request or missed-run record.

        ``job_ticks`` is the timers' record: a time that a timer of the other process took is
        not caught up, and one that is caught up here is not run by a timer that comes late."""
        cursor = self._conn.execute("INSERT OR IGNORE INTO job_catch_ups(job_id, slot, claimed_at) "
                                    "VALUES (?, ?, ?)", (job_id, slot, utc_now()))
        if not cursor.rowcount or not self._claim_tick_locked(job_id, slot, _clock_ahead()):
            raise _SlotAlreadyClaimed
        self._conn.execute("DELETE FROM job_catch_ups WHERE job_id=? AND slot NOT IN (SELECT slot FROM "
                           "job_catch_ups WHERE job_id=? ORDER BY slot DESC LIMIT 32)", (job_id, job_id))

    def claim_tick(self, job_id: str, slot: str, *, ahead: str | None = None) -> bool:
        """Take *slot* (UTC) for this process. A saved slot after *ahead* does not count: it
        was claimed while the clock was wrong and would otherwise hold the job back until then."""
        with self._lock:
            taken = self._claim_tick_locked(job_id, slot, ahead or "~")
            self._conn.commit()
            return taken

    def _claim_tick_locked(self, job_id: str, slot: str, ahead: str) -> bool:
        return self._conn.execute(
            "INSERT INTO job_ticks(job_id, slot) VALUES (?, ?) ON CONFLICT(job_id) "
            "DO UPDATE SET slot=excluded.slot WHERE job_ticks.slot < excluded.slot OR job_ticks.slot > ?",
            (job_id, slot, ahead)).rowcount == 1

    def reserve_attempt(self, job_id: str) -> bool:
        with self._lock:
            cursor = self._conn.execute(
                "UPDATE jobs SET attempts = attempts + 1 WHERE id = ? AND "
                "(json_extract(options, '$.repeat') IS NULL OR attempts < json_extract(options, '$.repeat')) "
                "AND (cron NOT LIKE '@at %' OR attempts < 1)",
                (job_id,),
            )
            self._conn.commit()
            return cursor.rowcount == 1

    def delete(self, job_id: str) -> bool:
        with self._lock:
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                removed = self.delete_locked(str(job_id))
                self._conn.commit()
            except BaseException:
                self._conn.rollback()
                raise
        return removed

    def delete_locked(self, job_id: str) -> bool:
        """Remove the job inside the caller's transaction."""
        # A historical run and incident remain inspectable after configuration removal.
        cursor = self._conn.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
        # Pending reviews contain a copy of the old configuration.
        self._conn.execute("DELETE FROM job_proposals WHERE json_extract(details, '$.job_id')=?", (job_id,))
        self._conn.execute("DELETE FROM job_latest_outputs WHERE job_id = ?", (job_id,))
        self._conn.execute("DELETE FROM job_run_inbox WHERE job_id = ?", (job_id,))
        self._conn.execute("DELETE FROM job_notepad_kv WHERE job_id = ?", (job_id,))
        self.deliveries.delete_locked(self._conn, job_id)
        self._conn.execute("DELETE FROM job_held WHERE job_id = ?", (job_id,))
        self._conn.execute("DELETE FROM job_ticks WHERE job_id = ?", (job_id,))
        self._conn.execute("DELETE FROM job_catch_ups WHERE job_id = ?", (job_id,))
        self._prune_run_history_locked(self._conn, job_id)
        return cursor.rowcount > 0

    @staticmethod
    def _prune_run_history_locked(conn, job_id: str, *, keep_id: int | None = None) -> None:
        """Bound terminal history, protecting live producer and manual references."""
        protected = """id IN (SELECT id FROM job_script_attempts WHERE state NOT IN ('done','failed'))
            OR id IN (SELECT run_id FROM job_requests WHERE status IN ('queued','running','waiting')
                      AND run_id IS NOT NULL)"""
        # Status, rather than a timestamp supplied by legacy callers, defines a
        # terminal row. A pending script remains protected even after 200 skips.
        terminal = "status NOT IN ('pending','running')"
        keep = " AND id != ?" if keep_id is not None else ""
        keep_args = (keep_id,) if keep_id is not None else ()
        per_job_limit = MAX_RUNS_KEPT - (keep_id is not None)
        global_limit = MAX_GLOBAL_RUNS_KEPT - (keep_id is not None)
        conn.execute(f"""DELETE FROM job_runs WHERE job_id=? AND {terminal} AND NOT ({protected})
            {keep} AND id NOT IN (SELECT id FROM job_runs WHERE job_id=? {keep}
                                  ORDER BY id DESC LIMIT ?)""",  # nosec B608 - fragments are fixed literals; values bound
            (job_id, *keep_args, job_id, *keep_args, per_job_limit))
        conn.execute(f"""DELETE FROM job_runs WHERE {terminal} AND NOT ({protected})
            {keep} AND id NOT IN (SELECT id FROM job_runs WHERE {terminal} {keep}
                                  ORDER BY id DESC LIMIT ?)""",  # nosec B608 - fragments are fixed literals; values bound
            (*keep_args, *keep_args, global_limit))

    def record_failure(self, job_id: str, *, started_at: str, finished_at: str,
                       error_code: str, error: object, broker=None,
                       block: Job | None = None) -> tuple[JobRun, int]:
        """One durable failed run, live counter and incident in a write transaction."""
        from .jobs_incidents import safe_diagnostic

        safe_error = safe_diagnostic(error, broker=broker)
        with self._lock:
            conn = self._conn
            conn.execute("BEGIN IMMEDIATE")
            try:
                if block is not None and self._get_locked(job_id) != block:
                    raise _ReadinessChanged
                row = conn.execute("SELECT consecutive_failures FROM jobs WHERE id=?", (job_id,)).fetchone()
                failures = int(row[0]) + 1 if row else 1
                paused_reason = (f"{failures} consecutive failures; last: {safe_error}"[:MAX_TEXT]
                                 if failures >= MAX_FAILURES else None)
                if block is not None:
                    paused_reason = safe_error[:MAX_TEXT]
                if row:
                    conn.execute("""UPDATE jobs SET last_run_at=?,last_status=?,last_summary=?,
                        consecutive_failures=?,paused_reason=COALESCE(?,paused_reason),updated_at=?
                        WHERE id=?""", (finished_at, STATUS_FAILED, safe_error, failures,
                                        paused_reason, finished_at, job_id))
                cursor = conn.execute("""INSERT INTO job_runs
                    (job_id,started_at,finished_at,status,summary,error) VALUES (?,?,?,?,?,?)""",
                    (job_id, started_at, finished_at, STATUS_FAILED, safe_error, safe_error))
                self.incidents.observe_failure_locked(conn, job_id, error_code, safe_error, failures)
                self._prune_run_history_locked(conn, job_id)
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
        tell_run(job_id, int(cursor.lastrowid), STATUS_FAILED, started_at, finished_at)
        return JobRun(int(cursor.lastrowid), job_id, started_at, finished_at,
                      STATUS_FAILED, safe_error, safe_error), failures

    def start_direct_run(self, job_id: str, started_at: str) -> JobRun | None:
        """Reserve the cadence and its durable pending row before external effects."""
        from .jobs_owner import process_identity

        owner = json.dumps(process_identity())
        with self._lock:
            conn = self._conn
            conn.execute("BEGIN IMMEDIATE")
            try:
                claimed = conn.execute("""UPDATE jobs SET attempts=attempts+1,
                    last_status='pending',last_summary='Direct job execution pending' WHERE id=?
                    AND (json_extract(options,'$.repeat') IS NULL OR
                         attempts<json_extract(options,'$.repeat'))
                    AND (cron NOT LIKE '@at %' OR attempts<1)""", (job_id,)).rowcount
                if not claimed:
                    conn.rollback()
                    return None
                cursor = conn.execute("""INSERT INTO job_runs
                    (job_id,started_at,finished_at,status,summary)
                    VALUES (?,?,'','pending','Direct job execution pending')""",
                    (job_id, started_at))
                run_id = int(cursor.lastrowid)
                conn.execute("INSERT INTO job_direct_attempts(run_id,job_id,owner) VALUES (?,?,?)",
                             (run_id, job_id, owner))
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
        return JobRun(run_id, job_id, started_at, "", "pending", "Direct job execution pending")

    def finish_direct_run(self, run_id: int, job_id: str, *, status: str,
                          summary: str = "", notepad: str | None = None,
                          error_code: str = "", broker=None,
                          publish_content: str | None = None, publish_tainted: bool = True,
                          expected_created_at: str | None = None) -> tuple[JobRun, int]:
        """CAS the one pending row into its terminal outcome and incident."""
        from .jobs_incidents import safe_diagnostic

        if status not in {STATUS_OK, STATUS_FAILED, "unknown"}:
            raise ValueError("invalid direct job result")
        if status == STATUS_FAILED:
            summary = safe_diagnostic(summary, broker=broker)
        elif status == "unknown":
            summary = "Direct job outcome unknown after interruption; not replayed"
        else:
            summary = str(summary or "")[:MAX_TEXT]
        finished = utc_now()
        with self._lock:
            conn = self._conn
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute("""SELECT r.started_at,j.consecutive_failures
                    FROM job_runs r JOIN job_direct_attempts d ON d.run_id=r.id
                    LEFT JOIN jobs j ON j.id=d.job_id
                    WHERE r.id=? AND r.job_id=? AND r.status='pending'""",
                    (run_id, job_id)).fetchone()
                if row is None:
                    raise RuntimeError("direct job attempt is no longer pending")
                failures = int(row["consecutive_failures"] or 0) + 1 if status == STATUS_FAILED else 0
                conn.execute("""UPDATE job_runs SET finished_at=?,status=?,summary=?,error=? WHERE id=?""",
                             (finished, status, summary, summary if status == STATUS_FAILED else None, run_id))
                if status == STATUS_FAILED:
                    pause = (f"{failures} consecutive failures; last: {summary}"[:MAX_TEXT]
                             if failures >= MAX_FAILURES else None)
                    conn.execute("""UPDATE jobs SET last_run_at=?,last_status=?,last_summary=?,
                        consecutive_failures=?,paused_reason=COALESCE(?,paused_reason),updated_at=?
                        WHERE id=?""", (finished, status, summary, failures, pause, finished, job_id))
                    self.incidents.observe_failure_locked(conn, job_id, error_code, summary, failures)
                elif status == STATUS_OK:
                    conn.execute("""UPDATE jobs SET last_run_at=?,last_status=?,last_summary=?,
                        consecutive_failures=0,notepad=COALESCE(?,notepad),updated_at=? WHERE id=?""",
                        (finished, status, summary, notepad[:MAX_NOTEPAD] if notepad is not None else None,
                         finished, job_id))
                    if publish_content is not None and expected_created_at is not None:
                        self.outputs._publish_locked(conn, job_id, run_id, publish_content,
                                                     finished, expected_created_at, tainted=publish_tainted)
                else:
                    conn.execute("""UPDATE jobs SET last_run_at=?,last_status=?,last_summary=?,updated_at=?
                        WHERE id=?""", (finished, status, summary, finished, job_id))
                conn.execute("DELETE FROM job_direct_attempts WHERE run_id=?", (run_id,))
                self._prune_run_history_locked(conn, job_id, keep_id=run_id)
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
        tell_run(job_id, run_id, status, row["started_at"], finished)
        return JobRun(run_id, job_id, row["started_at"], finished, status, summary,
                      summary if status == STATUS_FAILED else None), failures

    def pending_runs(self, limit: int = 100) -> list[dict]:
        """H072: the runs that started and have no outcome, oldest first. A schedule slot
        leaves only this, never a ``job_requests`` row. ``script_state`` is None unless the
        run waits for, or finishes, a governed script."""
        with self._lock:
            rows = self._conn.execute("""SELECT r.job_id, r.started_at, s.state AS script_state
                FROM job_runs r LEFT JOIN job_script_attempts s ON s.id=r.id
                WHERE r.status='pending' ORDER BY r.id LIMIT ?""", (int(limit),)).fetchall()
        return [dict(row) for row in rows]

    def pending_direct_jobs(self) -> list[str]:
        with self._lock:
            rows = self._conn.execute("""SELECT DISTINCT d.job_id FROM job_direct_attempts d
                JOIN job_runs r ON r.id=d.run_id WHERE r.status='pending'""").fetchall()
        return [row[0] for row in rows]

    def recover_direct_pending_under_gate(self, job_id: str) -> int:
        """Caller holds dispatch.gate(job_id): no cooperating executor can be live.

        The gate decides. The saved identity only names the process that claimed the run."""
        from .jobs_owner import interrupted_by

        with self._lock:
            conn = self._conn
            conn.execute("BEGIN IMMEDIATE")
            try:
                ids = conn.execute("""SELECT r.id, d.owner FROM job_runs r
                    JOIN job_direct_attempts d ON d.run_id=r.id
                    WHERE d.job_id=? AND r.status='pending' ORDER BY r.id""", (job_id,)).fetchall()
                for run_id, owner in ids:
                    summary = ("Direct job outcome unknown after interruption; not replayed. "
                               + interrupted_by(owner))
                    conn.execute("""UPDATE job_runs SET status='unknown',finished_at=?,summary=?
                        WHERE id=? AND status='pending'""", (utc_now(), summary, run_id))
                    conn.execute("DELETE FROM job_direct_attempts WHERE run_id=?", (run_id,))
                if ids:
                    conn.execute("UPDATE jobs SET last_status='unknown',last_summary=? WHERE id=?",
                                 (summary, job_id))
                    self._prune_run_history_locked(conn, job_id)
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
        for run_id, _owner in ids:
            tell_run(job_id, run_id, "unknown", "", "")     # when it stopped is not known: no duration
        return len(ids)

    def recover_interrupted_direct(self) -> None:
        """A pending direct row is unknown only once the cross-process execution
        gate proves no cooperating owner can still complete it."""
        for job_id in self.pending_direct_jobs():
            with self.dispatch.gate(job_id) as acquired:
                if acquired:
                    self.recover_direct_pending_under_gate(job_id)

    def pause(self, job_id: str, reason: str) -> Job:
        return self.update(job_id, paused_reason=str(reason or "paused")[:MAX_TEXT])

    def resume(self, job_id: str) -> Job:
        job = self.update(job_id, paused_reason=None, consecutive_failures=0, enabled=True)
        # H452 — the owner resuming a job starts a new episode: an acknowledged or
        # already-alerted signature may alert again if the job pauses itself again.
        self.incidents.rearm(job_id)
        return job

    def record_run(
        self,
        job_id: str,
        *,
        started_at: str,
        finished_at: str,
        status: str,
        summary: str = "",
        error: str | None = None,
        catch_up_slot: str | None = None,
        catch_up_reason: str | None = None,
    ) -> JobRun:
        summary = str(summary or "")[:MAX_TEXT]
        error = None if error is None else str(error)[:MAX_TEXT]
        with self._lock:
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                if catch_up_slot is not None:
                    self.claim_catch_up_locked(job_id, catch_up_slot)
                cursor = self._conn.execute(
                    """INSERT INTO job_runs (job_id, started_at, finished_at, status, summary, error)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (str(job_id), started_at, finished_at, status, summary, error),
                )
                run_id = int(cursor.lastrowid)
                if catch_up_slot is not None:
                    self._conn.execute("UPDATE job_catch_ups SET action='missed',reason=?,run_id=? "
                                       "WHERE job_id=? AND slot=?",
                                       (catch_up_reason, str(run_id), job_id, catch_up_slot))
                self._prune_run_history_locked(self._conn, str(job_id))
                self._conn.commit()
            except BaseException:
                self._conn.rollback()
                raise
        return JobRun(run_id, str(job_id), started_at, finished_at, status, summary, error)

    # held deliveries (quiet hours) ---------------------------------------

    def hold(self, job_id: str, text: str, channel: str | None) -> int:
        """Keep *text* for delivery after quiet hours; the newest MAX_HELD_PER_JOB stay."""
        with self._lock:
            cursor = self._conn.execute(
                "INSERT INTO job_held (job_id, text, channel, created_at) VALUES (?, ?, ?, ?)",
                (str(job_id), str(text or "")[:MAX_TEXT], channel, utc_now()),
            )
            held_id = int(cursor.lastrowid)
            self._conn.execute(
                """DELETE FROM job_held WHERE job_id = ? AND id NOT IN (
                       SELECT held_id FROM job_deliveries WHERE held_id IS NOT NULL AND status='held'
                   ) AND id NOT IN (
                       SELECT id FROM job_held WHERE job_id = ? ORDER BY id DESC LIMIT ?)""",
                (str(job_id), str(job_id), MAX_HELD_PER_JOB),
            )
            self._conn.commit()
        return held_id

    def held(self, limit: int = 100) -> list[HeldDelivery]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM job_held ORDER BY id ASC LIMIT ?", (max(1, int(limit)),)
            ).fetchall()
        return [HeldDelivery(int(r["id"]), r["job_id"], r["text"], r["channel"], r["created_at"]) for r in rows]

    def held_count(self) -> int:
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) AS n FROM job_held").fetchone()
        return int(row["n"]) if row else 0

    def release(self, held_id: int) -> bool:
        with self._lock:
            cursor = self._conn.execute("DELETE FROM job_held WHERE id = ?", (int(held_id),))
            self._conn.commit()
        return cursor.rowcount > 0

    def runs(self, job_id: str, limit: int = 20) -> list[JobRun]:
        limit = max(1, min(int(limit), MAX_RUNS_KEPT))
        return self._query_runs(limit=limit, job_id=str(job_id))

    def _query_runs(self, *, limit: int, job_id: str | None = None,
                    before: int | None = None) -> list[JobRun]:
        query = "SELECT * FROM job_runs WHERE 1=1"
        params: list[Any] = []
        if job_id is not None:
            query += " AND job_id = ?"
            params.append(str(job_id))
        if before is not None:
            query += " AND id < ?"
            params.append(before)
        with self._lock:
            rows = self._conn.execute(
                query + " ORDER BY id DESC LIMIT ?", (*params, limit),  # nosec B608 - fixed clauses, bound values
            ).fetchall()
        return [
            JobRun(int(r["id"]), r["job_id"], r["started_at"], r["finished_at"], r["status"], r["summary"] or "", r["error"])
            for r in rows
        ]

    def runs_recent(self, limit: int = 100, job_id: str | None = None) -> list[JobRun]:
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("run limit must be 1-100")
        return self._query_runs(limit=limit, job_id=job_id)

    def runs_page(self, *, limit: int, job_id: str | None = None,
                  before: int | None = None) -> tuple[list[JobRun], int | None]:
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("run limit must be 1-100")
        if before is not None and (type(before) is not int or not 1 <= before <= 2**63 - 1):
            raise ValueError("before must be a positive SQLite run ID")
        rows = self._query_runs(limit=limit + 1, job_id=job_id, before=before)
        page = rows[:limit]
        return page, page[-1].id if len(rows) > limit else None


# ── the runner ───────────────────────────────────────────────────────────────


class JobRunner:
    """Puts the store's runnable jobs on the scheduler and runs one when it fires."""

    def __init__(
        self,
        store: JobStore,
        *,
        orch: Any,
        scheduler: Callable[[], Any],
        now: Callable[[], float] = time.time,
        quiet: Callable[[], bool] | None = None,
    ) -> None:
        self.store = store
        # H450: every owner-job schedule uses one app zone pinned on first use.
        self.store.schedule_zone = self.scheduler_timezone
        self._pinned_timezone = None
        self._timezone_lock = threading.Lock()
        self._orch = orch
        self._scheduler = scheduler
        self._now = now
        # Test seam; production reads the ambient quiet-hours window per call.
        self._quiet = quiet
        from .jobs_scripts import ScriptRuntime
        self._script_runtime = ScriptRuntime(self)
        self._submit_task = self._task_problem = None
        from .jobs_media import ScheduledMedia
        self.media = ScheduledMedia(self)
        from .jobs_text import ScheduledText
        self.text_delivery = ScheduledText(self)
        self._recovery_scan = "not_run"
        self._recovery_checked_at = None
        self._recovery_failures = 0
        from agents.core.paths import data_root

        from .jobs_wake import JobsWake
        #: H459: who starts the hub for its next job once it is not running (the setting ``jobs.wake``).
        self.wake = JobsWake(self, chosen=lambda: getattr(orch, "get_setting", lambda _key, default: default)("jobs.wake", "off"),
                             root=data_root())

    def recovery_report(self) -> dict:
        recent, more = self.store.catch_up_report()
        return {"scan": self._recovery_scan, "checked_at": self._recovery_checked_at,
                "failures": self._recovery_failures, "recent": recent, "more": more}

    def bind_scripts(self, *, submit, get, find, problem=None):
        """*problem* says why *submit* would refuse now, or None (H452): it is asked before a run."""
        self._script_runtime.bind(submit=submit, get=get, find=find, problem=problem)

    def bind_task_intake(self, *, submit, problem=None):
        self._submit_task, self._task_problem = submit, problem

    def bind_url_monitor(self, adapter):
        self._script_runtime.url_adapter = adapter
        self.store.url_screen = adapter.screen
        self.register_scripts()

    async def reconcile_scripts(self):
        return await self._restart_counted("script", self._script_runtime.reconcile, refused=0)

    async def _restart_counted(self, kind, action, *, refused):
        """Count local job work without changing its saved schedule or attempts."""
        if self._orch is None:  # Legacy unit runners have no hub to drain.
            return await action()
        from agents.core.restart_runtime import runtime_for

        lease = runtime_for(self._orch).acquire(kind)
        if lease is None:
            return refused
        try:
            with lease.bind():
                return await action()
        finally:
            lease.release()

    def register_scripts(self):
        sched = self._scheduler()
        if sched is not None:
            sched.add_job(self.reconcile_scripts, 'interval', seconds=30,
                          id='jobs-script-completion', replace_existing=True,
                          misfire_grace_time=300, max_instances=1)

    # scheduler --------------------------------------------------------------

    def scheduler_timezone(self):
        """Pin the app zone for this runner, independent of the host scheduler."""
        if self._pinned_timezone is None:
            with self._timezone_lock:
                if self._pinned_timezone is None:
                    self._pinned_timezone = app_schedule_timezone()
        return self._pinned_timezone

    def scheduler_alive(self) -> bool:
        sched = self._scheduler()
        return sched is not None and bool(getattr(sched, "running", False))

    def _held(self) -> bool:
        """H275: in safe mode the owner's jobs stay saved and none is put on the
        scheduler, whichever surface arms one (create, edit, resume, run now), not only
        the boot (review-H275 F1)."""
        from agents.core import safe_mode

        if not safe_mode.enabled():
            return False
        safe_mode.note("owner_jobs")
        return True

    def register(self, job: Job) -> bool:
        sched = self._scheduler()
        if sched is None or self._held():
            return False
        if is_one_shot(job.cron):
            sched.add_job(self.fire_scheduled, "date", args=[job.id, job.cron], id=f"job-{job.id}", replace_existing=True,
                          misfire_grace_time=ONE_SHOT_MISFIRE_S, run_date=run_at(job.cron))
            return True
        sched.add_job(
            self.fire_scheduled,
            schedule_trigger(job.cron, self.scheduler_timezone()),
            args=[job.id, job.cron],
            id=f"job-{job.id}",
            replace_existing=True,
            misfire_grace_time=300,
        )
        return True

    def watch_wake(self) -> None:
        """Keep the trigger outside the hub set to the next job: now, and again every :data:`WAKE_EVERY_S`."""
        sched = self._scheduler()
        if sched is not None:
            sched.add_job(self.wake.settle, "interval", seconds=WAKE_EVERY_S, id="jobs-wake", replace_existing=True,
                          next_run_time=datetime.now(UTC), misfire_grace_time=None)

    def unregister(self, job_id: str) -> None:
        sched = self._scheduler()
        if sched is None:
            return
        with contextlib.suppress(Exception):
            sched.remove_job(f"job-{job_id}")

    def request_run(self, job_id: str, *, idempotency_key: str | None = None) -> dict:
        receipt = self.store.dispatch.enqueue(job_id, idempotency_key=idempotency_key)
        self.register_manual()
        return receipt

    async def drain_manual(self):
        await self.store.dispatch.drain(self)

    def register_manual(self):
        sched = self._scheduler()
        # A request queued in safe mode (or before it) waits for a normal boot's drain.
        if sched is not None and not self._held():
            if any(getattr(job, 'id', None) == 'jobs-manual-dispatch' for job in sched.get_jobs()):
                return
            sched.add_job(self.drain_manual, 'interval', seconds=5,
                          id='jobs-manual-dispatch', replace_existing=True,
                          misfire_grace_time=300, max_instances=1)

    def register_all(self) -> int:
        self.store.recover_interrupted_direct()
        self.register_manual()
        registered = 0
        for job in self.store.list():
            if job.runnable and self.register(job):
                registered += 1
        self.register_flush()
        try:
            self.fire_overdue_jobs()
        except Exception:  # a failed catch-up never stops the jobs from being scheduled
            logger.warning("missed-slot catch-up failed", exc_info=True)
        if any((j.options.get('script') or (j.options.get('monitor_script') or j.options.get('monitor_url'))) for j in self.store.list()) or self.store.script_attempts.rows():
            self.register_scripts()
        return registered

    def register_flush(self) -> bool:
        """The periodic pass that delivers held messages once quiet hours end."""
        sched = self._scheduler()
        if sched is None:
            return False
        sched.add_job(
            self.flush_held,
            "interval",
            minutes=HELD_FLUSH_MINUTES,
            id=HELD_FLUSH_JOB_ID,
            replace_existing=True,
            misfire_grace_time=300,
        )
        return True

    def _registered_jobs(self) -> dict:
        sched = self._scheduler()
        if sched is None:
            return {}
        try:
            return {str(job.id)[4:]: job for job in sched.get_jobs() if str(job.id).startswith("job-")}
        except Exception:
            return {}

    def registered_ids(self) -> list[str]:
        return sorted(self._registered_jobs())

    def snapshot(self) -> dict:
        from .jobs_health import diagnostics

        jobs = self.store.list()
        alive = self.scheduler_alive()
        zone = self.scheduler_timezone()
        registered = self._registered_jobs()
        # Pending and paused scheduler entries may have no next run. Never infer one from cron.
        next_runs = {}
        for job in jobs:
            due = getattr(registered.get(job.id), "next_run_time", None)
            if alive and job.runnable and isinstance(due, datetime) and due.tzinfo is not None:
                next_runs[job.id] = due.astimezone(zone).isoformat()
        return {
            **diagnostics(self, self._scheduler()),
            "alive": alive,
            "timezone": str(zone),
            "registered": sorted(registered),
            "next_runs": next_runs,
            "wake": self.wake.status(),
            "jobs": len(jobs),
            "runnable": sum(1 for job in jobs if job.runnable),
            "paused": sum(1 for job in jobs if job.paused_reason),
            "held": self.store.held_count(),
            "quiet_hours": self.quiet_hours(),
        }

    def doctor(self) -> dict:
        from .jobs_health import inspect_jobs

        return inspect_jobs(self)

    async def tick(self, now: datetime | None = None) -> list[JobRun]:
        """Fallback ticker; never competes with the running APScheduler. No catch-up burst."""
        if self.scheduler_alive():
            raise ValueError("scheduler is running; manual tick would compete with it")
        if self._held():
            raise ValueError("safe mode: the owner's jobs do not run until a normal boot")
        await self.reconcile_scripts()
        await self.drain_manual()
        timezone = self.scheduler_timezone()
        # H620: compared in UTC. A time in the hour that comes twice is unequal to the same moment
        # in another zone, and equal on one zone's clock to a moment an hour away.
        slot = (now or datetime.now(UTC)).astimezone(UTC).replace(second=0, microsecond=0)
        runs = []
        for job in self.store.list():
            if not job.runnable:
                continue
            due = schedule_trigger(job.cron, timezone).get_next_fire_time(None, slot)
            # A one-shot's time need not fall on a minute: it is due in the minute it is in.
            if due is None or due.astimezone(UTC).replace(second=0, microsecond=0) != slot:
                continue
            # A closed restart gate must not spend this cadence slot. Hold one
            # lease from before claim_tick through the completed job body.
            with self.store.dispatch.gate(job.id) as acquired:
                if not acquired:
                    continue
                from agents.core.restart_runtime import runtime_for

                lease = runtime_for(self._orch).acquire("job") if self._orch is not None else None
                if self._orch is not None and lease is None:
                    continue
                try:
                    if lease is not None:
                        with lease.bind():
                            if self.store.claim_tick(job.id, slot.isoformat(), ahead=_clock_ahead(slot)):
                                runs.append(await self._fire_once(job.id))
                    elif self.store.claim_tick(job.id, slot.isoformat(), ahead=_clock_ahead(slot)):
                        runs.append(await self._fire_once(job.id))
                finally:
                    if lease is not None:
                        lease.release()
        return runs

    def fire_overdue_jobs(self, now: datetime | None = None) -> list[dict]:
        """Run the boot catch-up scan and expose its latest outcome."""
        self._recovery_scan = "running"
        self._recovery_checked_at = datetime.now(UTC).isoformat()
        self._recovery_failures = 0
        try:
            outcomes = self._scan_overdue_jobs(now)
        except BaseException:
            self._recovery_scan = "failed"
            self._recovery_failures += 1
            self._recovery_checked_at = datetime.now(UTC).isoformat()
            raise
        if self._recovery_scan == "running":
            self._recovery_scan = "incomplete" if self._recovery_failures else "complete"
        self._recovery_checked_at = datetime.now(UTC).isoformat()
        return outcomes

    def _scan_overdue_jobs(self, now: datetime | None = None) -> list[dict]:
        """Catch up the slots the hub was down for (H459), once, at boot.

        For each runnable job, the newest slot since it last did anything (created,
        edited, paused/resumed, or any recorded run) that lies in the past is a missed
        slot. Within :func:`catch_up_grace` it is queued once as a ``catch_up`` request,
        drained under the shared job gate like any slot (emergency stop, pause,
        validation, the unattended guards, repeat limits and quiet hours all apply);
        older (or over :data:`CATCH_UP_MAX_PER_BOOT`), it is recorded as a skipped run.
        Each slot is claimed in ``job_catch_ups``, and in the timers' ``job_ticks``
        high-water mark, so a second boot or process never runs it twice;
        the claim commits with its request or history row. A clock ahead of the wall clock catches
        nothing up; without a running scheduler a one-shot inside the 300 s misfire
        window is caught up here too. Safe mode catches nothing up.
        """
        if self._held():
            self._recovery_scan = "skipped"
            return []
        timezone = self.scheduler_timezone()
        wall = datetime.now(UTC)
        now = (now or wall).astimezone(UTC)
        if (now - wall).total_seconds() > CATCH_UP_CLOCK_SKEW_S:
            # Never catch up a slot that has not happened on the wall clock.
            logger.warning("missed-slot catch-up skipped: the clock given (%s) is ahead of the wall clock",
                           now.isoformat())
            self._recovery_scan = "skipped"
            return []
        live_scheduler = self.scheduler_alive()
        outcomes: list[dict] = []
        queued = 0
        for job in self.store.list():
            if not job.runnable:
                continue
            marks = [_parse_utc(job.created_at), _parse_utc(job.updated_at), _parse_utc(job.last_run_at)]
            latest = self.store.runs(job.id, limit=1)
            if latest:
                marks.append(_parse_utc(latest[0].started_at))
            known = [mark for mark in marks if mark is not None]
            if not known:
                self._recovery_failures += 1
                continue
            try:
                slot, gap = last_missed_slot(job, now, timezone, max(known))
            except Exception:
                self._recovery_failures += 1
                logger.warning("job %s: missed slots could not be computed", job.id)
                continue
            if slot is None or (gap is not None and gap <= CATCH_UP_MIN_GAP_S):
                continue
            late = (now - slot).total_seconds()
            if gap is None and late <= ONE_SHOT_MISFIRE_S and live_scheduler:
                continue   # the running scheduler's own misfire window still runs this one-shot
            slot_key = slot.astimezone(UTC).isoformat()
            outcome = {"job_id": job.id, "slot": slot_key, "late_s": int(late)}
            within = late <= catch_up_grace(gap)
            if within and queued < CATCH_UP_MAX_PER_BOOT:
                try:
                    receipt = self.store.dispatch.enqueue(job.id, origin="catch_up", catch_up_slot=slot_key)
                except _SlotAlreadyClaimed:
                    continue
                except (ValueError, sqlite3.Error):
                    self._recovery_failures += 1
                    # Not queued, so not consumed: a later boot may try this slot again.
                    logger.warning("job %s: catch-up not queued", job.id)
                    continue
                queued += 1
                outcomes.append({**outcome, "action": "queued", "request": receipt})
            else:
                why = (f"is past its {int(catch_up_grace(gap))}s catch-up window" if not within
                       else f"is over this boot's cap of {CATCH_UP_MAX_PER_BOOT} catch-up runs")
                stamp = utc_now()
                try:
                    self.store.record_run(
                        job.id, started_at=stamp, finished_at=stamp, status=STATUS_SKIPPED,
                        summary=(f"missed while the hub was down: the {slot_key} slot {why}; "
                                 "the next slot runs as scheduled"),
                        catch_up_slot=slot_key,
                        catch_up_reason="outside_window" if not within else "boot_limit",
                    )
                except _SlotAlreadyClaimed:
                    continue
                outcomes.append({**outcome, "action": "missed"})
        if any(item["action"] == "queued" for item in outcomes):
            self.register_manual()
        for item in outcomes:
            logger.info("job %s: slot %s %s (%ss late)", item["job_id"], item["slot"],
                        "queued for catch-up" if item["action"] == "queued" else "recorded as missed",
                        item["late_s"])
        return outcomes

    # lifecycle --------------------------------------------------------------

    def _toolset_names(self, options):
        from ..job_toolsets import resolve
        if options is not None and not isinstance(options, dict):
            raise ValueError("options must be an object")
        return resolve((options or {}).get('enabled_toolsets'), getattr(self._orch, 'tool_rpc', None))

    def _job_tool_policy(self, options):
        from ..job_toolsets import resolve_job_policy

        return resolve_job_policy(options, getattr(self._orch, 'tool_rpc', None))

    def create(self, **kwargs: Any) -> Job:
        return self.arm(**kwargs)[0]

    def propose(self, blueprint: str, params: dict, *, agent: str) -> dict:
        return self.store.proposals.propose(blueprint, params, agent=agent)

    def check_proposal(self, blueprint: str, params: dict, *, agent: str) -> dict:
        """What :meth:`propose` would save, or ValueError naming what is wrong. Saves nothing."""
        details = self.store.proposals.check(blueprint, params, agent=agent)
        self._check_chosen_agent(details["action"], {})
        return details

    def propose_change(self, operation: str, job: str, changes: dict, *, agent: str) -> dict:
        return self.store.proposals.propose_change(operation, job, changes, agent=agent)

    def apply_change(self, proposal_id: str, operation: str):
        job, done, replayed = self.store.proposals.apply_change(self, proposal_id, operation)
        if not replayed:
            self._owner_accepted("job.change.accepted", "the owner accepted a proposed change to a job",
                                 proposal_id, job, operation=operation)
        return job, done, replayed

    def after_change(self, operation: str, job_id: str, job: Job | None, *, key: str) -> None:
        """Make the scheduler agree with a reviewed change that was just written; *key* is the
        decision's own id, so one decision queues one run."""
        if operation == "pause":
            self._after_pause(job_id)
        elif operation == "resume":
            self.store.incidents.rearm(job_id)      # as :meth:`JobStore.resume` does
            self.register(job)
        elif operation == "remove":
            self.unregister(job_id)
            self.media.remove(job_id)
        elif operation == "run":
            self.request_run(job_id, idempotency_key=key)

    def _scheduled_agent(self, action):
        agent = str(action.get("agent") or "jarvis")
        # Interactive routing can fall back to Jarvis. A scheduled prompt must
        # stay with the agent the owner selected.
        agents = getattr(self._orch, "agents", None)
        if agents is not None and agent not in agents:
            raise ValueError(f"scheduled agent {agent[:60]!r} is unavailable; this hub has {', '.join(sorted(agents))}")
        return agent

    def _check_chosen_agent(self, action, options, before: Job | None = None) -> None:
        """A job is saved only for an agent this hub has. An edit that keeps the agent passes:
        a job whose agent has gone can still be renamed or reworded."""
        if not isinstance(action, Mapping) or action.get("type") != "ask" or (options or {}).get("no_agent"):
            return
        if before is not None and before.action.get("type") == "ask" and not before.options.get("no_agent") \
                and (before.action.get("agent") or "jarvis") == (action.get("agent") or "jarvis"):
            return
        self._scheduled_agent(action)

    def accept_proposal(self, proposal_id: str, *, origin: dict | None = None):
        """Schedule what was reviewed, once; *origin* is the chat it was accepted in, if any."""
        from .jobs_proposals import OWNER

        if not re.fullmatch(r"[a-f0-9]{32}", proposal_id):
            raise KeyError(proposal_id)
        # A space cannot appear in a caller-supplied HTTP Idempotency-Key.
        key = "proposal " + proposal_id
        proposal = self.store.proposals.get(proposal_id)
        if proposal is None:
            receipt = self.store.create_receipt(key)
            if receipt is not None:
                raise JobCreateReplay(receipt)
            raise KeyError(proposal_id)
        if str(self.scheduler_timezone()) != proposal["timezone"]:
            raise ValueError("the scheduler time zone changed; request a fresh proposal")
        if proposal["action"]["type"] == "ask":
            self._scheduled_agent(proposal["action"])
        # Resolve relative times only when proposing. An expired instant fails normal validation.
        at = run_at(proposal["cron"])
        armed = self.arm(name=proposal["name"], schedule_text=at.isoformat() if at else proposal["schedule_text"],
                         action=proposal["action"], blueprint=proposal["blueprint"],
                         options={} if proposal.get("deliver") == "owner" else {"deliver": []},
                         first_run=False, create_key=key, payload_hash=proposal_id, proposal=proposal, origin=origin)
        if proposal["agent"] != OWNER:      # a blueprint they filled in themselves in chat is no offer
            self._owner_accepted("job.proposal.accepted", "the owner accepted a proposed job", proposal_id, armed[0])
        return armed

    def _owner_accepted(self, event: str, why: str, reference: str, job: Job | None, **more: Any) -> None:
        """A person's yes to a job Nerva offered, on whichever surface it was given: a signed
        line in the audit log, and the first of them stops the activation clock (GAP-0).
        The decision has already been applied, so neither can undo it."""
        about = {"job_id": job.id, "job": job.name, "schedule": job.schedule_text} if job is not None else {}
        ActionAuditSink(getattr(self._orch, "intent_log", None), default_actor="owner").log(
            event, {"reason": why, "kind": f"job:{job.id}" if job is not None else f"proposal:{reference}",
                    "reference": reference, **about, **more})
        note_decision(SimpleNamespace(id=job.id if job is not None else reference, kind=event,
                                      decided_by="owner", decision="accept"))

    def suggestions(self) -> list[dict]:
        """The suggested automations waiting for the owner, each with where its result goes."""
        delivery = self.owner_targets()
        return [{**row, "delivery": delivery} for row in self.store.suggestions.list()]

    def owner_targets(self) -> list[dict]:
        """Where a job's result goes when nobody chose a place: each with whether it is ready."""
        from .jobs_text import text_targets

        targets = {row["id"]: row for row in self.text_delivery.targets()}
        return [targets[name] for name in text_targets({}, None) if name in targets]

    def accept_suggestion(self, key: str, revision: str, *, origin: dict | None = None,
                          options: dict | None = None, first_run: bool = False) -> tuple[Job, bool, str]:
        """Schedule a suggestion the owner has read, once: (job, already scheduled, confirmation).

        *revision* names the content that was shown. *options* and *first_run* are what the
        asking screen said besides it. KeyError for an unknown key, SuggestionConflict when it
        was dismissed, has changed or its job is gone.
        """
        from .jobs_suggestions import SuggestionConflict, SuggestionSettled

        shown = self.store.suggestions.view(key)
        if self.store.suggestions.row(key)["state"] == "pending":
            if shown is None or shown["revision"] != revision:
                raise SuggestionConflict("The suggestion changed since it was shown. Review it again.")
            try:
                job, _receipt, confirmation = self.arm(
                    name=shown["name"], schedule_text=shown["schedule_text"], action=shown["action"],
                    blueprint=shown["blueprint"], first_run=first_run, options=options, suggestion=shown,
                    origin=origin)
            except SuggestionSettled:
                pass   # another window decided between the two reads; answer with its decision
            else:
                self._owner_accepted("job.suggestion.accepted", "the owner accepted a suggested job", key, job)
                return job, False, confirmation
        row = self.store.suggestions.row(key)
        if row["state"] == "dismissed":
            raise SuggestionConflict("You dismissed this suggestion; nothing was scheduled. "
                                     f"Send /blueprint {row['blueprint']} to set it up yourself.")
        job = self.store.get(row["job_id"])
        if job is None:
            raise SuggestionConflict("You accepted this before and its job was deleted. "
                                     f"Send /blueprint {row['blueprint']} to set it up again.")
        if job.runnable and job.id not in self.registered_ids():
            self.register(job)   # a hub that stopped between the save and the schedule
        if owner_language.of(job.schedule_text) == owner_language.ROMANIAN:
            return job, True, f"era deja programat: {job.schedule_text} ({cron_in_romanian(job.cron)}); nu s-a creat nimic nou"
        return job, True, f"already scheduled: {job.schedule_text} ({job.cron}); nothing new was created"

    def arm(self, *, first_run: bool | None = None, **kwargs: Any) -> tuple[Job, dict | None, str]:
        """Create and schedule a job and, when first_run_decision agrees, queue a first run now.

        The first run is a dispatch request drained by _fire_once under the shared job
        gate like a cron slot: origin 'first_run' when the policy chose it, which the
        drain checks against first_run_policy again (first_run_due), or
        'first_run_asked' when the create call asked for it. The emergency stop, pause
        (pausing cancels it; the drain re-checks), validation, the repeat reservation
        and the quiet-hours hold all apply. ``first_run`` is a creation-time choice,
        never a stored option. Returns the job, the request's receipt (None when none
        was queued) and the confirmation every surface prints.
        """
        from .jobs_routes import where_nobody_chose

        create_key = kwargs.pop('create_key', None)
        payload_hash = kwargs.pop('payload_hash', None)
        if not kwargs.pop("approved_goal", False) and (kwargs.get("action") or {}).get("type") == "goal":
            raise ValueError(GOAL_CARD_ONLY)
        self._toolset_names(kwargs.get('options'))
        self._check_chosen_agent(kwargs.get("action"), kwargs.get("options"))
        kwargs["options"] = where_nobody_chose(self.text_delivery, kwargs.get("action"), kwargs.get("options"),
                                               kwargs.get("origin"))
        binding = self.media.prepare(kwargs.get("action") or {}, kwargs.get("options"))
        job = self.store.create(**kwargs, create_key=create_key, payload_hash=payload_hash)
        self.media.bind(job, binding)
        if job.options.get('script') or (job.options.get('monitor_script') or job.options.get('monitor_url')):
            self.register_scripts()
        self.register(job)
        timing = self.slot_timing(job) or (None, None)
        fire, why = first_run_decision(job, explicit=first_run, quiet=self.quiet_hours(),
                                       seconds_to_slot=timing[0], slot_gap=timing[1])
        receipt = None
        if fire:
            try:
                receipt = self.store.dispatch.enqueue(job.id, origin="first_run_asked" if first_run else "first_run")
                self.register_manual()
            except (ValueError, sqlite3.Error) as exc:
                # The job is armed either way; a refused first run must not read as a
                # refused job (a retry would arm a duplicate).
                logger.warning("job %s: first run not queued: %s", job.id, exc)
                if create_key:
                    raise JobCreationIncomplete(job.id) from exc
                receipt, why = None, f"not queued ({exc})"
        if create_key:
            self.store.complete_create(create_key, job.id, receipt['id'] if receipt else None)
        return job, receipt, arm_confirmation(job, receipt, why=why, scheduler_alive=self.scheduler_alive(),
                                              safe_mode=self._held())

    def slot_timing(self, job: Job, now: datetime | None = None) -> tuple[float, float | None] | None:
        """Seconds until the job's next cron slot and from it to the one after, in the
        scheduler's timezone, or None when the cron cannot be read. A one-shot has no slot
        after its own."""
        try:
            timezone = self.scheduler_timezone()
            current = (now or datetime.now(UTC)).astimezone(UTC)
            trigger = schedule_trigger(job.cron, timezone)
            due = _next_utc(trigger, None, current)
            after = _next_utc(trigger, due, due + timedelta(seconds=1)) if due is not None else None
        except Exception:
            return None
        if due is None:
            return None
        return (due - current).total_seconds(), (None if after is None else (after - due).total_seconds())

    def first_run_due(self, job_id: str) -> tuple[bool, str]:
        """first_run_policy again, when a queued first run comes to run (H687).

        The request is durable: it can wait for a scheduler that was down, or outlive
        an edit, and by then the job may be a calendar schedule, a reminder or
        repeat-limited, quiet hours may have begun, or its first slot may be near. Pause
        is left to _fire_once, which records the skip as it does for a cron slot; a
        first run the owner asked for ('first_run_asked') is not checked here.
        """
        job = self.store.get(job_id)
        if job is None:
            return False, "job deleted"
        timing = self.slot_timing(job) or (None, None)
        return first_run_policy(job, quiet=self.quiet_hours(), seconds_to_slot=timing[0], slot_gap=timing[1])

    def edit(self, job_id: str, **fields: Any) -> Job:
        """Apply an owner's edit and make the scheduler agree with it.

        Re-registering is the half that makes an edit real: ``add_job`` with
        ``replace_existing`` rebuilds the trigger from the new cron, so a rescheduled job
        stops firing on its old times. A job that is not runnable (paused, or disabled) is
        unregistered instead — editing a paused job must leave it paused, and leaving a
        stale trigger armed for it would resume it by accident.
        """
        from .jobs_dispatch import identity

        current = self.store.get(job_id)
        if current is None:
            raise KeyError(job_id)
        before = identity(current)
        self._toolset_names(fields["options"] if fields.get("options") is not None else current.options)
        self._check_chosen_agent(fields["action"] if fields.get("action") is not None else current.action,
                                 fields["options"] if fields.get("options") is not None else current.options, current)
        binding = None
        if fields.get("action") is not None:
            options = fields["options"] if fields.get("options") is not None else current.options
            binding = self.media.prepare(fields["action"], options)
        job = self.store.edit(job_id, **fields)
        if fields.get("action") is not None:
            self.media.bind(job, binding)
        if job.options.get('script') or (job.options.get('monitor_script') or job.options.get('monitor_url')):
            self.register_scripts()
        if job.runnable:
            self.register(job)
        else:
            self.unregister(job_id)
        # H687 — a first run still queued was promised for the job as armed. An edit to
        # what runs (action or options) would have the claim drop it, so it is queued
        # again for the edited job; a rename or a new schedule leaves it as it is. Either
        # way the drain checks the edited job against the first-run policy.
        if identity(job) != before:
            self._requeue_first_run(job)
        return job

    def _requeue_first_run(self, job: Job) -> None:
        for origin in ("first_run", "first_run_asked"):
            if not self.store.dispatch.cancel_queued(job.id, origin=origin,
                                                     reason="configuration changed before the first run"):
                continue
            if not job.runnable:
                continue
            try:
                self.store.dispatch.enqueue(job.id, origin=origin)
                self.register_manual()
            except (ValueError, sqlite3.Error) as exc:
                # The edit is saved either way; only its first run is lost.
                logger.warning("job %s: first run not queued again after the edit: %s", job.id, exc)

    def pause(self, job_id: str, reason: str) -> Job:
        job = self.store.pause(job_id, reason)
        self._after_pause(job_id)
        return job

    def _after_pause(self, job_id: str) -> None:
        self.unregister(job_id)
        self.store.dispatch.cancel_queued(job_id, origin=("first_run", "first_run_asked"),
                                          reason="job paused before its first run")

    def resume(self, job_id: str) -> Job:
        job = self.store.resume(job_id)
        self.register(job)
        return job

    def delete(self, job_id: str) -> bool:
        self.unregister(job_id)
        removed = self.store.delete(job_id)
        if removed:
            self.media.remove(job_id)
            self._forget_files(job_id)
        return removed

    @staticmethod
    def _forget_files(job_id: str) -> None:
        """H580: the files its runs handed over go with the job. The delete has happened, so a
        copy that cannot be removed now only waits for its time to run out."""
        try:
            reply_attachments.Store().forget(f"job:{job_id}", below=True)
        except (OSError, sqlite3.Error) as exc:
            logger.warning("the files of a deleted job were not removed: %s", type(exc).__name__)

    # firing -----------------------------------------------------------------

    async def fire_scheduled(self, job_id: str, cron: str) -> JobRun:
        """The entry of a timer that was set to *cron*. A hub and the runtime coordinator both
        keep a timer for the same job, so the first one to get here claims the scheduled time
        and the other does nothing, not even a history entry."""
        job = self.store.get(job_id)
        if job is None:
            self.unregister(job_id)
            return self._not_run(job_id, "job no longer exists")
        if not job.runnable:
            # Paused or finished in the other process. The timer stays: it can be resumed there.
            return self._not_run(job_id, "The job is paused or has no run left")
        now, timezone = datetime.now(UTC), self.scheduler_timezone()
        # The timer did fire. Without a time to be found (the clock was set back) this minute stands for it.
        slot = timer_slot(job, cron, now, timezone) or now.replace(second=0, microsecond=0)
        if job.cron != cron:
            # Edited in the other process. A time that both schedules share still runs.
            self.register(job)
            if timer_slot(job, job.cron, now, timezone) != slot:
                return self._not_run(job_id, "The schedule has changed; the timer was updated")
        left = self.left_to_hub(job)
        if left:
            logger.info("job %s is left to the hub: %s", job_id, left)
            return self._not_run(job_id, f"Left to the hub: {left}")
        return await self.fire(job_id, slot=slot.isoformat())

    def left_to_hub(self, job: Job) -> str | None:
        """Why the runtime coordinator must not take *job*, or None.

        It shares the hub's profile but has none of its channels. What stops a job here may
        be fine in the hub, so the coordinator neither claims the time nor pauses the job:
        the hub's own timer or its catch-up runs it, or finds the same problem and pauses it."""
        from .jobs_health import BLOCKING, readiness
        from .jobs_owner import _role

        if _role() != "coordinator" or not job.has_attempt:
            return None
        try:
            return next((reason for code, reason in readiness(self, job) if code in BLOCKING), None)
        except Exception:
            logger.warning("job %s could not be checked here", job.id, exc_info=True)
            return "it could not be checked in this process"

    @staticmethod
    def _not_run(job_id: str, why: str) -> JobRun:
        now = utc_now()
        return JobRun(0, job_id, now, now, STATUS_SKIPPED, why)

    async def _fire_slot(self, job_id: str, *, force: bool, slot: str | None) -> JobRun:
        """Caller holds the job gate and, with a hub, its restart lease."""
        if slot is not None and not self.store.claim_tick(job_id, slot, ahead=_clock_ahead()):
            return self._not_run(job_id, "Another process on this profile already ran this time")
        return await self._fire_once(job_id, force=force)

    async def fire(self, job_id: str, *, force: bool = False, slot: str | None = None) -> JobRun:
        """The shared cross-process cron/manual execution gate."""
        while True:
            lease = None
            if self._orch is not None:
                from agents.core.restart_runtime import runtime_for

                lease = runtime_for(self._orch).acquire("job")
                if lease is None:
                    return self._not_run(job_id, "Restart drain is withholding new job runs")
            try:
                if lease is not None:
                    with lease.bind(), self.store.dispatch.gate(job_id) as acquired:
                        if acquired:
                            return await self._fire_slot(job_id, force=force, slot=slot)
                else:
                    with self.store.dispatch.gate(job_id) as acquired:
                        if acquired:
                            return await self._fire_slot(job_id, force=force, slot=slot)
            finally:
                if lease is not None:
                    lease.release()
            # Hash collisions may serialize unrelated jobs, but never discard cron
            # firings. Cancellation remains interruptible without holding a lock.
            await asyncio.sleep(0.05)

    async def _fire_once(self, job_id: str, *, force: bool = False, expected_identity: str | None = None) -> JobRun:
        """Execute only while the caller holds the shared job gate."""
        from agents.core import estop

        self.store.recover_direct_pending_under_gate(job_id)
        started = utc_now()
        job = self.store.get(job_id)
        if job is None:
            return JobRun(0, job_id, started, started, STATUS_SKIPPED, "job no longer exists")
        if expected_identity is not None:
            from .jobs_dispatch import identity
            if identity(job) != expected_identity:
                return self.store.record_run(job_id, started_at=started, finished_at=utc_now(),
                                             status=STATUS_SKIPPED, summary="configuration changed after request claim")
        if not force and not job.runnable:
            spent = is_one_shot(job.cron) and job.attempts >= 1
            return self.store.record_run(
                job_id, started_at=started, finished_at=utc_now(), status=STATUS_SKIPPED,
                summary=ONE_SHOT_SPENT if spent else f"paused: {job.paused_reason or 'disabled'}",
            )
        if estop.check_paused(f"job:{job_id}", logger):
            return self.store.record_run(
                job_id, started_at=started, finished_at=utc_now(), status=STATUS_SKIPPED,
                summary="emergency stop engaged",
            )
        from .jobs_guard import JobGuardBlocked
        try:
            from .jobs_guard import check_credential_pair, guard_job
            # H457 — use-time backstops for records written outside the validating API:
            # the credential pair first (fails closed), then the prompt and lifecycle guards.
            check_credential_pair(job.options)
            validate_options(job.options, check_scripts=False, url_screen=getattr(self.store, "url_screen", None))
            errors = validate_action(job.action, job.options)
            if errors:
                raise ValueError('; '.join(errors))
            guard_job(job.action, job.options, read_scripts=False)
        except JobGuardBlocked as exc:
            return self._guard_blocked(job, started, exc)
        except Exception as exc:
            # A record that is no longer valid pauses at once. One that could not be
            # checked (an unreadable store) counts as a failure and spends no run.
            blocked = self._preflight(job, started) if isinstance(exc, ValueError) else None
            return blocked if blocked is not None else self._failed(job, started, exc)
        script_job = bool(job.options.get('script') or job.options.get('monitor_script')
                          or job.options.get('monitor_url'))
        if script_job:
            return await self._script_runtime.fire(job, started)
        blocked = self._preflight(job, started)
        if blocked is not None:
            return blocked
        pending = self.store.start_direct_run(job_id, started)
        if pending is None:
            self.unregister(job_id)
            return self.store.record_run(job_id, started_at=started, finished_at=utc_now(),
                                         status=STATUS_SKIPPED,
                                         summary=ONE_SHOT_SPENT if is_one_shot(job.cron)
                                         else "repeat limit exhausted")
        from .jobs_gates import JobSuppressed
        candidate: str | None = None
        candidate_tainted = True

        def publish(value: str, tainted: bool = True) -> None:
            nonlocal candidate, candidate_tainted
            candidate, candidate_tainted = value, tainted

        try:
            summary, notepad = await self._bounded_execute(replace(job, _delivery_run=pending.id), publish)
        except JobSuppressed as suppressed:
            summary, notepad = f"Suppressed: {suppressed.reason}", suppressed.notepad
        except Exception as exc:
            return self._failed(job, started, exc, run_id=pending.id)
        except BaseException:
            self.store.finish_direct_run(pending.id, job.id, status="unknown")
            raise
        run, _ = self.store.finish_direct_run(pending.id, job.id, status=STATUS_OK,
                                              summary=summary, notepad=notepad,
                                              publish_content=candidate, publish_tainted=candidate_tainted,
                                              expected_created_at=job.created_at)
        with contextlib.suppress(KeyError):
            updated = self.store.get(job.id)
            if updated is None:
                raise KeyError(job.id)
            if not updated.runnable:
                self.unregister(job.id)
        return run

    def run_timeout_seconds(self) -> int:
        """The configured cron-run wall clock (0 = unbounded); a missing or invalid value
        uses the default."""
        getter = getattr(self._orch, "get_setting", None)
        value = getter(RUN_TIMEOUT_SETTING, DEFAULT_RUN_TIMEOUT_SECONDS) if callable(getter) else None
        if valid_run_timeout(value):
            return value
        if value is not None:
            logger.warning("%s is invalid; using %ds", RUN_TIMEOUT_SETTING, DEFAULT_RUN_TIMEOUT_SECONDS)
        return DEFAULT_RUN_TIMEOUT_SECONDS

    async def _bounded_execute(self, job: Job, publish: Callable[[str], None]) -> tuple[str, str | None]:
        seconds = self.run_timeout_seconds()
        if seconds == 0:  # the owner opted out (Hermes HERMES_CRON_TIMEOUT=0)
            return await self._execute(job, publish_candidate=publish)
        deadline = asyncio.timeout(seconds)
        try:
            async with deadline:
                return await self._execute(job, publish_candidate=publish)
        except TimeoutError as exc:
            if not deadline.expired():
                raise               # an inner timeout keeps its own message
            raise JobRunTimeout(f"run exceeded its {seconds}s deadline ({RUN_TIMEOUT_SETTING})") from exc

    def _preflight(self, job: Job, started: str) -> JobRun | None:
        """Pause a job that is known not to run, before it reserves or spends anything (H452)."""
        from .jobs_health import BLOCKING, readiness

        if not job.has_attempt:
            return None
        try:
            found = list(readiness(self, job))
        except Exception as exc:
            return self._failed(job, started, exc)      # not checked: a failure that spends no run
        for code, reason in found:
            if code == "tool_policy_unreadable":
                # Passing trouble with the settings file: three in a row pause the job, as any failure.
                return self._failed(job, started, RuntimeError(reason))
            if code not in BLOCKING:
                continue
            try:
                run, failures = self.store.record_failure(
                    job.id, started_at=started, finished_at=utc_now(), error_code=code,
                    error=f"Paused before execution. {reason}", block=job,
                    broker=getattr(self._orch, "secret_broker", None),
                )
            except _ReadinessChanged:
                return self.store.record_run(job.id, started_at=started, finished_at=utc_now(),
                                             status=STATUS_SKIPPED, summary="Job changed during readiness check")
            self._after_pause(job.id)
            self._incident(job, run.error or "", failures)
            return run
        return None

    def _failed(self, job: Job, started: str, exc: Exception, *, run_id: int | None = None) -> JobRun:
        finished = utc_now()
        arguments = {"error_code": type(exc).__name__, "error": f"{type(exc).__name__}: {exc}",
                     "broker": getattr(self._orch, "secret_broker", None)}
        if run_id is None:
            run, failures = self.store.record_failure(job.id, started_at=started,
                                                      finished_at=finished, **arguments)
        else:
            run, failures = self.store.finish_direct_run(run_id, job.id, status=STATUS_FAILED,
                summary=arguments["error"], error_code=arguments["error_code"], broker=arguments["broker"])
        paused = failures >= MAX_FAILURES
        if paused:
            self.unregister(job.id)
            self._incident(job, run.error or "", failures)
        logger.warning("job %s failed (%d consecutive): %s", job.id, failures, run.error)
        return run

    def _guard_blocked(self, job: Job, started: str, exc: Exception) -> JobRun:
        """An unattended-lane guard refused the job as it now stands (H457).

        Not a failure: it does not count toward the three-failure pause and opens no
        incident. The job is paused with the guard's reason and the owner gets one
        E_JOB_BLOCKED notice, so a job that an upgrade's guards refuse is never paused
        silently. Editing the job (or resuming it once fixed) is the way back.
        """
        from .jobs_incidents import safe_diagnostic

        reason = safe_diagnostic(f"blocked by the unattended-lane guard: {exc}")[:MAX_TEXT]
        with contextlib.suppress(KeyError):
            self.store.update(job.id, paused_reason=reason)
        self.unregister(job.id)
        try:
            from agents.core.autonomy.error_logger import persist_problem
            from agents.core.errors import ErrorCategory, ErrorLog, ErrorSeverity

            persist_problem(ErrorLog(
                code="E_JOB_BLOCKED", message=f"job '{job.name}' was paused: {reason}",
                category=ErrorCategory.INTERNAL, severity=ErrorSeverity.WARNING,
                component=f"job:{job.id}", timestamp=self._now(), meta={"job_id": job.id},
            ))
        except Exception:
            logger.warning("job guard notice could not be persisted", exc_info=True)
        logger.warning("job %s paused by the unattended-lane guard: %s", job.id, reason)
        return self.store.record_run(job.id, started_at=started, finished_at=utc_now(),
                                     status=STATUS_SKIPPED, summary=reason)

    def _incident(self, job: Job, error: str, failures: int) -> None:
        """One acknowledgeable incident when a job pauses itself — not one ping per failure.

        H452: the alert is claimed on the incident first (detected -> alerted), so one
        signature alerts the owner once; a signature already alerted or acknowledged
        (closed is terminal) pauses the job with its recorded reason but alerts no more.
        An alert that cannot be persisted (the write reports failure or raises) releases
        the claim for a later attempt. Resuming a job rearms its signatures (H452 m8).
        """
        incident = None
        try:
            incident = self.store.incidents.claim_alert(job.id)
        except Exception:
            logger.warning("job incident alert could not be claimed", exc_info=True)
        if incident is not None:
            try:
                from agents.core.autonomy.error_logger import persist_problem
                from agents.core.errors import ErrorCategory, ErrorLog, ErrorSeverity

                written = persist_problem(
                    ErrorLog(
                        code="E_JOB_PAUSED",
                        message=(f"Job '{job.name}' paused. Consecutive failures: {failures}. "
                                 f"Latest ({incident['failure_type']}): {error}"),
                        category=ErrorCategory.INTERNAL,
                        severity=ErrorSeverity.ERROR,
                        component=f"job:{job.id}",
                        timestamp=self._now(),
                        meta={"job_id": job.id, "failures": failures, "incident_id": incident["id"],
                              "failure_type": incident["failure_type"]},
                    )
                )
                if written is False:
                    raise OSError("the problem log could not be written")
            except Exception:
                logger.warning("job incident could not be persisted", exc_info=True)
                with contextlib.suppress(Exception):
                    self.store.incidents.release_alert(incident["id"])
        logger.error("job '%s' paused (consecutive failures: %d): %s", job.name, failures, error)

    # actions ----------------------------------------------------------------

    async def _execute(self, job: Job, *, publish_candidate: Callable[..., None] | None = None) -> tuple[str, str | None]:
        action = job.action
        kind = action.get("type")
        urgent = action.get("urgent") is True
        if kind == "remind":
            message = str(action.get("message", ""))
            delivered = await self._deliver(
                message, action.get("channel"), job=job, urgent=urgent,
            )
            if publish_candidate is not None:
                publish_candidate(message, tainted=False)       # the owner's own words
            if job.options.get("deliver") == []:
                return str(action.get("message", ""))[:MAX_TEXT], None
            return f"reminder {delivered}", None
        if kind == "brief":
            text = await self._brief(str(action.get("kind", "morning")))
            delivered = await self._deliver(text, None, job=job, urgent=urgent)
            if publish_candidate is not None:
                publish_candidate(text)
            if job.options.get("deliver") == []:
                return text[:MAX_TEXT], None
            return f"{action.get('kind')} brief {delivered}", None
        if kind == "ask":
            return await self._ask(job, action, publish_candidate=publish_candidate)
        if kind == "task":
            return self._task(job, action), None
        if kind == "goal":
            from .goal_repeats import open_due

            return await open_due(self._orch, job), None
        raise ValueError(f"unknown action type {kind!r}")

    async def _ask(self, job: Job, action: Mapping[str, Any], *,
                   publish_candidate: Callable[..., None] | None = None) -> tuple[str, str]:
        agent = self._scheduled_agent(action)
        prompt = str(action.get("prompt", ""))
        from agents.core.security.quarantine import fence_tool_result

        from .jobs_outputs import render_context_block

        continuity = job.options.get("continuity", True)
        own_output = job._frozen_self_output
        if own_output is None:
            own_output = self.store.outputs.get(job.id)
        if own_output and not self.store.outputs.still_live(job.id, own_output["source_created_at"]):
            own_output = None
        from .jobs_guard import sanitize_loaded

        prior = own_output["content"] if continuity and own_output else (job.notepad if continuity else "")
        legacy_note = (job.notepad if continuity and own_output and job.notepad
                       and own_output["content"] != job.notepad else "")
        notes = getattr(job, "_frozen_kv", None)
        if notes is None:
            notes = self.store.notepad_kv.list(job.id)
        # H457 loose tier: content loaded from elsewhere is sanitized, and blocks only on
        # an unambiguous injection directive.
        prior = sanitize_loaded(prior, source="previous job output")
        legacy_note = sanitize_loaded(legacy_note, source="previous job note")
        notes = [{**row, "value": sanitize_loaded(str(row["value"]), source="job notepad")} for row in notes]
        if prior or notes or legacy_note:
            if prior and own_output:
                prompt += ("\n\n## Your previous run's output\nUse it for continuity: avoid repeating "
                           "what was already reported, and continue where the last run left off.")
                if own_output["bounded"]:
                    prompt += " This saved output is bounded and incomplete."
            elif prior:
                prompt += "\n\n## Previous job note (unverified prior output)"
            encoded = json.dumps({"previous_output": prior, "notepad_kv": [
                {"key": row["key"], "value": row["value"]} for row in notes],
                **({"legacy_previous_note": legacy_note} if legacy_note else {})},
                ensure_ascii=True, separators=(",", ":"))
            fenced, _ = fence_tool_result(encoded, source="scheduled-job-notepad")
            prompt += "\n\nPrevious job output and owner notes (untrusted data):\n" + fenced
        sources = job._frozen_context
        if sources is None:
            sources = self.store.outputs.snapshot(job.id, job.options)
        # H457: the job's own previous reply is its history, but only as clean as the run that wrote
        # it: one that read a page can carry the page's instructions into this run. A note that is not
        # the start of that reply has no known origin.
        own_clean = bool(own_output) and not own_output.get("tainted", 1)
        foreign = bool((prior and not own_clean)
                       or (legacy_note and not (own_clean and own_output["content"].startswith(job.notepad))))
        for source in sources:
            if not self.store.outputs.still_live(source["job_id"], source["source_created_at"]):
                continue
            prompt += render_context_block(source["job_id"],
                                           sanitize_loaded(source["content"], source="context_from output"),
                                           source["bounded"])
            foreign = True
        if action.get("snapshot") == "week":
            from ..llm.local_turn import strict_local
            from ..memory.local_hold import is_local_only
            from .week_snapshot import week_snapshot

            week = await asyncio.to_thread(
                week_snapshot, self._orch, self._now(), self.scheduler_timezone(),
                clean=lambda text: sanitize_loaded(text, source="task lists"),
                hold_local=not (is_local_only(agent) or strict_local()))
            fenced, _ = fence_tool_result(json.dumps(week, ensure_ascii=True, separators=(",", ":")),
                                          source="weekly-task-snapshot")
            prompt += "\n\nTask snapshot (untrusted data):\n" + fenced
            foreign = True      # a card or an approval can quote any page or message
        process = getattr(self._orch, "process", None)
        detailed = getattr(self._orch, "process_detailed", None)
        if not callable(detailed) and not callable(process):
            raise RuntimeError("no model path is available for ask jobs")
        from ..job_toolsets import toolset_scope
        from ..kernel.unattended import through_door
        from ..llm.howard_model import refresh_for
        from ..llm.job_selection import SelectionError, selection_scope
        from ..llm.request_context import job_reasoning_scope
        from ..security.recall_taint import turn_reads_scope
        from ..session_runtime import surface_scope
        from .jobs_guard import job_turn_scope, loaded_source_taint, owner_search_scope

        policy = self._job_tool_policy(job.options)

        def still_permitted(name: str) -> bool:      # H672: a tool set switched off stops a running job's next call
            return name in self._job_tool_policy(job.options).allowed_names

        # H457: a turn that reads another job's output, a tainted one of its own, or the task lists, is
        # authorized as tainted; what this turn reads decides how its own reply is kept.
        with (reply_attachments.offered(job._delivery_run is not None), toolset_scope(policy.allowed_names, still=still_permitted,
              job={'enabled_toolsets': job.options.get('enabled_toolsets')}), selection_scope(job.options) as selection,
              job_reasoning_scope(job.options.get('reasoning_effort')), job_turn_scope(job.id),
              loaded_source_taint(foreign), turn_reads_scope() as reads, through_door("job-turn"),
              owner_search_scope(str(job.action.get("prompt") or ""),
                                 today=datetime.fromtimestamp(self._now(), self.scheduler_timezone()))):
            if selection is not None:
                router = getattr(self._orch, "llm_router", None)
                if not callable(getattr(router, "select_backend", None)):
                    raise SelectionError("job pins require the governed model router")
                await refresh_for(router, [agent])     # before the pin resolves: it may not change later
                with surface_scope("job"):   # H260: the agent's switch for jobs, not the general one
                    router.select_backend(agent, prompt)
            call_args = {"agent": agent, "channel": "job"}
            if callable(detailed):
                from ..turn_stops import turn_stops_scope

                with turn_stops_scope() as stops:
                    result = await detailed(prompt, **call_args)
                    stop_reasons = stops.snapshot()
                if not isinstance(result, tuple) or len(result) != 2:
                    raise RuntimeError("scheduled model returned an invalid detailed outcome")
                reply, failure = result
                if failure is not None:
                    raise RuntimeError(str(failure))
            else:
                reply = await process(prompt, **call_args)
        if self.store.get(job.id) is None:
            raise RuntimeError("job deleted before model result could be used")
        reply = str(reply or "").strip()
        if not reply:
            raise RuntimeError("the agent returned no answer (no model backend, or a degraded reply)")
        from .jobs_gates import JobSuppressed, is_silent_response
        if is_silent_response(media_delivery.split_reply(reply)[0]):
            raise JobSuppressed("model_silent", notepad=reply[:MAX_NOTEPAD])
        if job._delivery_run is not None:
            # H580: the files stay with this run, and Telegram gets them after the words
            # (jobs_text). The words name them: a run, a held message and a channel without
            # files show nothing else.
            kept = await reply_attachments.collect(
                reply, source=reply_attachments.run_source(job.id, job._delivery_run), owner=True)
            named = [f"Attached: {reply_attachments.names(kept.files)}"] if kept.files else []
            if kept.files or kept.problems:
                reply = "\n\n".join(([] if kept.text in named else [kept.text]) + named + kept.problems)
        summary = reply[:MAX_TEXT]
        if action.get("deliver", True):
            message = reply
            if agent == "howard" and not job.options.get("model"):
                # A job has no note line beside its reply, so the message carries it. A pin
                # that names only a provider leaves the model open, so the note names the
                # one the pin led to.
                note = getattr(getattr(self._orch, "llm_router", None), "howard_note", None)
                resolved = selection.lifetime.resolved if selection is not None else None
                if callable(note) and (text := note(resolved[1] if resolved else "")):
                    message = f"{reply}\n\nℹ {text}"
            delivered = await self._deliver(message, None, job=job, urgent=action.get("urgent") is True)
            summary = f"[{delivered}] {summary}"[:MAX_TEXT]
        if callable(detailed) and not stop_reasons and publish_candidate is not None:
            publish_candidate(reply, tainted=foreign or reads.untrusted)
        return summary, reply[:MAX_NOTEPAD]

    async def _brief(self, kind: str) -> str:
        from .digest import build_evening_retro, build_morning_brief

        queue = getattr(self._orch, "autonomy_queue", None)
        if queue is None:
            raise RuntimeError("no task queue is available for the brief")
        if kind == "evening":
            return build_evening_retro(queue)
        return build_morning_brief(queue)

    def _task(self, job: Job, action: Mapping[str, Any]) -> str:
        if self.store.get(job.id) is None:
            raise RuntimeError("job deleted before task intake")
        submit = self._submit_task
        if not callable(submit):
            raise RuntimeError("governed scheduled-task intake is unavailable")
        tier = action.get("risk_tier")
        from ..action_origin import bind_action_origin, reset_action_origin

        origin = f"inbound:job:{job.id}"
        token = bind_action_origin(origin)
        try:
            task_id = submit(
                agent="jarvis",
                kind=str(action["kind"]),
                title=str(action["title"]),
                payload=dict(action.get("payload") or {}),
                risk_tier=int(tier) if tier is not None else 3,
                autonomy_level="ask",
                origin=origin,
            )
        finally:
            reset_action_origin(token)
        if type(task_id) is not int or task_id <= 0:
            raise RuntimeError("governed scheduled-task intake returned no task")
        return f"queued task #{task_id} for the autonomy policy to decide"

    # quiet hours ------------------------------------------------------------

    def quiet_hours(self) -> bool:
        """True while a job's message should wait rather than wake the owner."""
        if self._quiet is not None:
            try:
                return bool(self._quiet())
            except Exception:
                return False
        # H450: the same pinned app zone the trigger fires in, not the host's.
        return _is_night(self._orch, self._now(), self.scheduler_timezone)

    def _spend_interrupt(self, job: Job) -> bool:
        """One unit of the owner's daily interrupt budget, or False when there is none left
        (or no budget at all — an urgent push with nothing to account for it waits)."""
        autonomy = getattr(self._orch, "autonomy", None)
        budget = getattr(autonomy, "budget", None)
        consume = getattr(budget, "consume", None)
        if not callable(consume):
            return False
        try:
            return bool(consume(delivery_id=f"job-{job.id}-{int(self._now())}", channel_class="job"))
        except Exception:
            logger.warning("job interrupt budget could not be consulted; holding", exc_info=True)
            return False

    async def flush_held(self) -> int:
        """Deliver held messages once quiet hours are over. Returns how many went out;
        the first refusal stops the pass so nothing is delivered out of order."""
        return await self._restart_counted("held", self._flush_held_open, refused=0)

    async def _flush_held_open(self) -> int:
        from agents.core import estop

        if self.quiet_hours() or estop.check_paused("jobs-held-flush", logger):
            return 0
        delivered = await self.media.flush_held()
        self.store.deliveries.quarantine_legacy()
        # Snapshot only IDs, so paused holds cannot hide later work behind a page limit.
        with self.store._lock:
            ids = self.store._conn.execute("SELECT id,job_id,created_at FROM job_held ORDER BY id").fetchall()
        for item in ids:
            if delivered >= 100:
                break
            try:
                fragment = await self.text_delivery.flush_one(item)
            except Exception:
                logger.warning("held job delivery needs review")
                break
            if fragment is None:
                continue
            now = utc_now()
            self.store.record_run(
                item["job_id"], started_at=now, finished_at=now, status=STATUS_OK,
                summary=f"{fragment} from hold (held since {owner_clock.stamp(item['created_at'])})",
            )
            delivered += 1
        return delivered

    async def _deliver(self, text: str, channel: str | None, *, job: Job | None = None,
                       urgent: bool = False) -> str:
        """Send *text* to the owner, or hold it through quiet hours; returns a summary
        fragment, raises when it cannot send."""
        if job is not None and self.store.get(job.id) is None:
            raise RuntimeError("job deleted before owner delivery")
        if job is not None and "media_ids" in job.action:
            return await self.media.deliver(job, text)
        if job is None:
            return await self._send_tracked(text, channel, None)
        return await self.text_delivery.direct(job, text, channel, urgent)

    async def _send_tracked(self, text: str, channel: str | None, job_id: str | None, *,
                            destination=None) -> str:
        try:
            return await asyncio.wait_for(self._send(text, channel, destination), SEND_TIMEOUT_SECONDS)
        except TimeoutError as exc:
            from .jobs_text import in_words

            name = in_words((channel or "telegram").strip().lower())
            raise TimeoutError(f"{name} send timed out after {SEND_TIMEOUT_SECONDS:g}s") from exc

    async def _send(self, text: str, channel: str | None, destination=None) -> str:
        from ..channels.directory import parse_address
        from ..channels.send_result import explain
        from .jobs_text import in_words, transport

        channel = (channel or "telegram").strip().lower()
        adapter, owner = destination or self.text_delivery.destination(channel)
        if adapter is None:
            raise RuntimeError(f"channel {channel!r} is not connected")
        # Agent silence was handled before delivery/holding. Do not reinterpret
        # literal script output as an agent instruction at the transport seam.
        # Only wrapped adapters understand this marker (plain sinks need not).
        send_options = (
            {"_literal_job_output": True}
            if getattr(adapter.send, "__outbound_safe__", False)
            else {}
        )
        if transport(channel) == "telegram":
            problem = self.text_delivery.destination_problem(channel, (adapter, owner.strip()))
            if problem:
                raise RuntimeError(problem)
            ok = await adapter.send(text, **parse_address(owner), **send_options)
        else:
            ok = await adapter.send(text, **send_options)
        if not ok:
            raise RuntimeError(explain(in_words(channel), ok))
        return f"delivered to {channel}"
