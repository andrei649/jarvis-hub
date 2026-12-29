"""usage_insights.py — what the hub measured over the last days, in one answer (H417).

Hermes has ``hermes insights``: tokens, costs, tool patterns and activity, read from the
session history. Nerva measured the same things in five places and showed them in none
together. This reads them, writes nothing and asks no model:

* the cost ledger (``cost_tracker.period_report``): calls, tokens and estimated cost, by day
  and by model, and how many of the token counts are a provider's own (H143);
* the ledger of cloud requests (``cloud_ledger``, H143): what the providers' own counts come to,
  and how much more it can be for the requests no provider confirmed;
* the saved chats: messages, which tools a reply called and in which order, and at which
  hour and weekday messages came in;
* the counts of tool calls (``tool_stats``, H047): how the calls of each tool ended, by day,
  scheduled work and deleted chats included;
* the run history: how each agent's runs went;
* the usage sidecar: skills used in the period, uses apart from views;
* the journey (``read_journey``): how much was learned in the period;
* the state of these records themselves (``monitoring.py``, H047).

What is counted is named with it. The period is whole UTC days, as the ledger keeps them;
hours and weekdays are on the owner's clock. A deleted chat is not in the chat figures, an
imported message is another program's and is left out, and a store that could not be read is
in ``missing``: its part is None, never a zero. ``chats.complete`` and ``tools.complete`` are
false when a figure is only at least that much.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

logger = logging.getLogger("jarvis.insights")

MAX_DAYS = 365
DEFAULT_DAYS = 30
#: The most saved chats one answer reads, the newest first, and the longest it reads them for.
MAX_CHATS = 2_000
READ_SECONDS = 10.0
TOP = 12


def period(days: int, now: datetime | None = None) -> tuple[datetime, datetime]:
    """``(the first moment, now)`` of the last *days* UTC days, today included."""
    now = now or datetime.now(UTC)
    start = datetime(now.year, now.month, now.day, tzinfo=UTC) - timedelta(days=days - 1)
    return start, now


def _moment(value) -> datetime | None:
    try:
        when = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return when.replace(tzinfo=UTC) if when.tzinfo is None else when.astimezone(UTC)


def _turns(path: Path, since: datetime) -> list[dict]:
    """The messages of one saved chat; those that left its window too, when some of them can
    be of the period. Raises when it cannot be read whole."""
    from agents.core.memory import earlier_turns

    document = json.loads(path.read_text(encoding="utf-8"))
    window = document["turns"]
    if not isinstance(window, list) or not all(isinstance(turn, dict) for turn in window):
        raise ValueError("not a saved chat")
    first = _moment(window[0].get("timestamp")) if window else None
    if first is not None and first < since:
        return window
    turns, _first, complete = earlier_turns.joined(path.parent, document)
    if not complete:
        raise ValueError("a part of the chat is missing")
    return [turn for turn in turns if isinstance(turn, dict)]


def read_chats(session_ids, root: Path, since: datetime, now: datetime, tz) -> dict:
    """Messages, tools and activity of the saved chats in *root*, from *since* to *now*."""
    from agents.core.memory.conversation import MAX_TOOL_NAMES

    files = []
    unread = 0
    for sid in session_ids:
        path = root / f"{sid}.json"
        try:
            changed = path.stat().st_mtime
        except FileNotFoundError:
            continue                            # nothing was ever said in it
        except OSError:
            unread += 1
            continue
        if changed >= since.timestamp():        # a file not written since holds nothing newer
            files.append((changed, path))
    files.sort(key=lambda item: (-item[0], item[1].name))
    skipped = max(0, len(files) - MAX_CHATS)
    deadline = time.monotonic() + READ_SECONDS
    calls, in_chats, pairs = Counter(), Counter(), Counter()
    hours, weekdays, by_day = [0] * 24, [0] * 7, Counter()
    chats = messages = replies = with_tools = 0
    capped = False
    seen: set[tuple] = set()                    # a continued chat repeats what it started from
    for position, (_changed, path) in enumerate(files[:MAX_CHATS]):
        if time.monotonic() > deadline:
            skipped += min(len(files), MAX_CHATS) - position
            break
        try:
            turns = _turns(path, since)
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
            logger.warning("insights: a saved chat could not be read", exc_info=True)
            unread += 1
            continue
        here: set[str] = set()
        said = 0
        for turn in turns:
            role, when = turn.get("role"), _moment(turn.get("timestamp"))
            if role not in ("user", "assistant") or turn.get("foreign_origin") or when is None or not since <= when <= now:
                continue
            key = (role, str(turn.get("timestamp")), hash(str(turn.get("content"))))
            if key in seen:
                continue
            seen.add(key)
            said += 1
            by_day[when.date().isoformat()] += 1
            if role == "user":
                local = when.astimezone(tz)
                hours[local.hour] += 1
                weekdays[local.weekday()] += 1
                continue
            replies += 1
            tools = turn.get("tools")
            tools = [name for name in tools if isinstance(name, str)] if isinstance(tools, list) else []
            if not tools:
                continue
            with_tools += 1
            capped |= len(tools) >= MAX_TOOL_NAMES      # the reply may have called more
            calls.update(tools)
            here.update(tools)
            pairs.update((one, other) for one, other in zip(tools, tools[1:], strict=False) if one != other)
        messages += said
        chats += bool(said)
        in_chats.update(here)
    whole = not unread and not skipped
    ranked = sorted(calls.items(), key=lambda item: (-item[1], item[0]))
    return {
        "chats": {"chats": chats, "messages": messages, "replies": replies, "unread": unread,
                  "skipped": skipped, "complete": whole},
        "tools": {"calls": sum(calls.values()), "different": len(calls), "replies_with_tools": with_tools,
                  "complete": whole and not capped,
                  "top": [{"tool": name, "calls": count, "chats": in_chats[name]} for name, count in ranked[:TOP]],
                  "one_after_another": [{"first": one, "then": other, "times": times} for (one, other), times
                                        in sorted(pairs.items(), key=lambda item: (-item[1], item[0]))[:5] if times > 1]},
        "activity": {"by_hour": hours, "by_weekday": weekdays, "active_days": len(by_day)},
        "messages_by_day": dict(by_day),
    }


def _chats(orch, since: datetime, now: datetime) -> dict:
    from agents.core.memory.conversation import memory_dir
    from agents.core.owner_clock import zone

    store = orch.checkpoints
    if getattr(store, "_conn", None) is None:
        raise RuntimeError("the list of chats is not open")
    tz = zone()
    # ``session_ids`` raises when the list cannot be read; ``get_sessions`` answers with none.
    found = read_chats(store.session_ids(), memory_dir(), since, now, tz)
    found["activity"]["timezone"] = str(tz)
    return found


def _usage(days: int) -> dict:
    from agents.core import cost_tracker

    return cost_tracker.period_report(days)


def _cloud(since: datetime, now: datetime) -> dict:
    from agents.core.llm import cloud_ledger

    found = cloud_ledger.day_report(since.date().isoformat(), now.date().isoformat())
    return {name: found[name] for name in ("requests", "cost_usd", "unconfirmed_requests", "unconfirmed_usd",
                                           "unpriced_requests", "charged_requests")}


def _outcomes(days: int) -> dict:
    from agents.core.observability.tool_stats import TOOL_STATS

    return TOOL_STATS.report(days)


def _agents(orch, since: datetime) -> list[dict]:
    rows = orch.run_history.agents(since=since.timestamp())
    keep = ("agent_id", "runs", "ok_rate", "avg_latency_ms", "complete")
    return sorted(({name: row[name] for name in keep} for row in rows), key=lambda row: (-row["runs"], row["agent_id"]))


def _skills(orch, since: datetime) -> list[dict]:
    """The skills used in the period. The sidecar keeps a count since the skill was
    installed and the time of the last use, so the counts are the skill's own, not the period's."""
    from agents.core.skills.usage import usage_summary

    rows = []
    for name in orch.skill_usage.list():
        row = usage_summary(orch.skill_usage, name)
        last = _moment(row["last_used_at"])
        if row["use_count"] and last is not None and last >= since:
            rows.append({"skill": name, "uses": row["use_count"], "views": row["view_count"],
                         "last_used_at": last.isoformat()})
    return sorted(rows, key=lambda row: (-row["uses"], row["skill"]))[:TOP]


def _learned(entries: list[dict], since: datetime) -> dict:
    """What entered the journey in the period, by store. ``undated``: facts whose own time is
    not known (only when their file was last saved), so they are in no count."""
    from agents.core.memory.timeline import LEARNED_STORES

    counts, undated = dict.fromkeys(LEARNED_STORES, 0), 0
    for entry in entries:
        epoch = entry.get("learned_epoch", entry.get("epoch"))
        if epoch is None or entry.get("dated") == "ring_saved":
            undated += 1
        elif epoch >= since.timestamp():
            counts[entry["store"]] += 1
    return {**counts, "total": sum(counts.values()), "undated": undated}


async def insights(orch, days: int = DEFAULT_DAYS) -> dict:
    """The whole answer for the last *days* UTC days (module doc)."""
    from agents.core.observability.monitoring import monitoring
    from agents.core.routers.dashboard import read_journey

    since, now = period(days)
    missing: list[str] = []

    async def part(name: str, work, *args):
        try:
            return await asyncio.to_thread(work, *args)
        except Exception:
            logger.warning("insights: %s could not be read", name, exc_info=True)
            missing.append(name)
            return None

    usage = await part("usage", _usage, days)
    cloud = await part("cloud_requests", _cloud, since, now)
    chats = await part("chats", _chats, orch, since, now) or {}
    outcomes = await part("tool_outcomes", _outcomes, days)
    agents = await part("agents", _agents, orch, since)
    skills = await part("skills", _skills, orch, since)
    learned = None
    try:
        entries, drift, unread = await read_journey(orch)
        if unread or drift:
            if drift:
                logger.warning("insights: %s", drift)
            missing.append("learned")
        else:
            learned = _learned(entries, since)
    except Exception:
        logger.warning("insights: the journey could not be read", exc_info=True)
        missing.append("learned")
    by_day = None
    if usage is not None:
        said = chats.get("messages_by_day")
        by_day = [{**row, "messages": said.get(row["day"], 0) if said is not None else None} for row in usage["by_day"]]
    return {
        "days": days, "from": since.date().isoformat(), "to": now.date().isoformat(),
        "usage": usage and usage["totals"], "by_model": usage and usage["by_model"], "by_day": by_day,
        "cloud_requests": cloud,
        "chats": chats.get("chats"), "tools": chats.get("tools"), "activity": chats.get("activity"),
        "tool_outcomes": outcomes,
        "agents": agents, "skills": skills, "learned": learned, "missing": missing,
        "monitoring": await asyncio.to_thread(monitoring, orch),
    }


__all__ = ["DEFAULT_DAYS", "MAX_DAYS", "insights", "period", "read_chats"]
