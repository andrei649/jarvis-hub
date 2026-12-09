"""Owner controls for the bounded recurring instruction in this conversation."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from agents.vendor.hermes.hermes_cli.loops import parse_interval_token

_USAGE = "Usage: /heartbeat every <interval> <prompt> [--times N] | status | pause | resume | clear"
_CONTROL = {"status", "pause", "resume", "clear"}


def _when(value: Any) -> str:
    if value is None:
        return "none"
    return datetime.fromtimestamp(float(value)).astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")


def _parse(args: str) -> tuple[str, dict[str, Any]] | None:
    raw = args.strip()
    if not raw or raw == "status":
        return "status", {}
    if raw in _CONTROL:
        return raw, {}
    match = re.fullmatch(r"every\s+(\S+)\s+(.+)", raw, re.DOTALL)
    if not match or len(match.group(1)) > 32:
        return None
    seconds = parse_interval_token(match.group(1))
    if seconds is None or not 60 <= seconds <= 86400:
        return None
    prompt = match.group(2).strip()
    limit = 10
    if "--times" in prompt:
        if prompt.count("--times") != 1:
            return None
        times = re.fullmatch(r"(.+?)\s+--times\s+(\d{1,3})", prompt, re.DOTALL)
        if times is None:
            return None
        prompt = times.group(1).strip()
        limit = int(times.group(2))
    if not prompt or prompt.startswith("/") or len(prompt) > 2000 or not 1 <= limit <= 100:
        return None
    return "start", {"prompt": prompt, "interval_seconds": seconds, "limit": limit, "agent": "jarvis"}


async def heartbeat_command(ctx: Any) -> str:
    from agents.core.session_heartbeat import HeartbeatRefused, control

    if not ctx.principal.admin or ctx.principal.channel not in {"web", "telegram"} \
            or ctx.principal.scope != "dm":
        return "Heartbeat controls require the owner in a web or Telegram direct conversation. Nothing changed."
    session_id = getattr(ctx.orch, "session_id", None)
    if not session_id:
        return "There is no conversation here to schedule. Nothing changed."
    parsed = _parse(ctx.args or "")
    if parsed is None:
        return f"{_USAGE}. Interval: 1m to 24h; runs: 1 to 100; prompt: 1 to 2000 characters."
    action, options = parsed
    try:
        result = await control(ctx.orch, str(session_id), ctx.principal,
                               expected_session_instance=None, action=action, revision=None,
                               command=True, **options)
    except HeartbeatRefused as exc:
        return f"Heartbeat unchanged: {exc}"
    heartbeat = result.get("heartbeat")
    scheduler = "running" if result.get("scheduler_running") else "unavailable; nothing will fire until it resumes"
    if heartbeat is None:
        return (f"No heartbeat is set for this conversation. Scheduler: {scheduler}. "
                "For a calendar schedule or reminders, use Jobs.")
    status = heartbeat["status"]
    runs = heartbeat["runs"]
    limit = heartbeat["limit"]
    next_at = _when(heartbeat.get("next_at"))
    text = (f"Heartbeat {status}: {runs}/{limit} runs, every {heartbeat['interval_seconds']}s; "
            f"next: {next_at}; scheduler: {scheduler}. "
            f"Agent: {heartbeat['agent']} (local model).")
    if heartbeat.get("reason"):
        text += f" Reason: {heartbeat['reason']}."
    if action == "start":
        text += " Each run is a new turn in this conversation."
    text += " Tools may use the network. Pausing or clearing stops future runs only."
    return text + " Use /heartbeat status, pause, resume or clear; for calendar schedules, use Jobs."
