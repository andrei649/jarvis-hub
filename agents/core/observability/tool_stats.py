"""tool_stats.py — how each tool's calls ended, by UTC day, kept over a restart (H047).

The tool trail (``tool_events.py``) forgets at a restart, and the saved chats say which tools a
reply called but not how the calls ended. This counts the end of every call the tool loop makes:
``TOOL_EVENTS`` hands over the terminal pair, ``tool_result`` and ``tool_failed``.

* ``failed`` is a call that answered with an error or was refused; its machine reason is counted.
* ``waiting`` is a call held for the owner's approval. The tool did not run, so it is in neither
  side of a failure rate. What happens after the approval is the approval queue's own record.
* ``repeated`` is a call answered with an earlier call's result (H411). The tool did not run again.

Names and numbers only: no argument, no result, no conversation. A name or reason that does not
look like an identifier, or that holds something shaped like a key, is counted under a placeholder.
``count`` runs on the event loop and touches no disk (``persistence/write_behind.py``).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from functools import lru_cache
from typing import Any

from agents.core.persistence.write_behind import Document, StoreUnreadable, WriteBehind

MAX_DAYS = 400
#: A day's tools past this many are counted together as :data:`OTHER_TOOLS`.
MAX_TOOLS = 200
MAX_REASONS = 16
OTHER_TOOLS = "(other tools)"
UNNAMED = "(unnamed tool)"
OTHER_REASON = "other"
#: A call held for the owner: the tool did not run.
WAITING = frozenset({"approval_required"})
COUNTS = ("ok", "failed", "waiting", "repeated")

_NAME = re.compile(r"[A-Za-z0-9_.:/@-]{1,128}")
_REASON = re.compile(r"[A-Za-z0-9_.:-]{1,64}")


@lru_cache(maxsize=1024)
def _plain(text: str, reason: bool) -> str:
    """*text* when it is an identifier and holds no key, else its placeholder."""
    from agents.core.security.log_redaction import scrub_credentials

    if (_REASON if reason else _NAME).fullmatch(text) and scrub_credentials(text) == text:
        return text
    return OTHER_REASON if reason else UNNAMED


def _today() -> str:
    return datetime.now(UTC).date().isoformat()


def _slot(tools: dict[str, dict[str, Any]], tool: str) -> dict[str, Any]:
    if tool not in tools and len(tools) >= MAX_TOOLS:
        tool = OTHER_TOOLS
    return tools.setdefault(tool, {**dict.fromkeys(COUNTS, 0), "reasons": {}})


def _count_reason(reasons: dict[str, int], reason: str, count: int) -> None:
    if reason not in reasons and len(reasons) >= MAX_REASONS:
        reason = OTHER_REASON
    reasons[reason] = reasons.get(reason, 0) + count


def _whole(value: object) -> bool:
    return type(value) is int and value >= 0


def _rate(ok: int, failed: int) -> float | None:
    """The share of the calls that ended which failed; None when none ended."""
    return round(failed / (ok + failed), 6) if ok + failed else None


def _shown(counts: Mapping[str, int]) -> dict[str, Any]:
    return {"calls": counts["ok"] + counts["failed"], "failed": counts["failed"], "waiting": counts["waiting"],
            "repeated": counts["repeated"], "failure_rate": _rate(counts["ok"], counts["failed"])}


class ToolStats(WriteBehind):
    file = "tool_stats.json"

    def empty(self) -> Document:
        return {"since": None, "days": {}}

    def merge(self, into: Document, more: Document) -> None:
        into["since"] = into["since"] or more["since"]
        days = into["days"]
        for day, tools in more["days"].items():
            kept = days.setdefault(day, {})
            for tool, counts in tools.items():
                slot = _slot(kept, tool)
                for name in COUNTS:
                    slot[name] += counts[name]
                for reason, count in counts["reasons"].items():
                    _count_reason(slot["reasons"], reason, count)
        for day in sorted(days)[:-MAX_DAYS]:
            del days[day]

    def checked(self, raw: Any) -> Document:
        days: dict[str, dict] = {}
        for day, tools in raw["days"].items():
            if date.fromisoformat(day).isoformat() != day:
                raise ValueError(day)
            days[day] = {}
            for tool, counts in tools.items():
                if not all(map(_whole, [*(counts[name] for name in COUNTS), *counts["reasons"].values()])):
                    raise ValueError(tool)
                days[day][tool] = {**{name: counts[name] for name in COUNTS}, "reasons": dict(counts["reasons"])}
        return {"since": datetime.fromisoformat(raw["since"]).isoformat(), "days": days}

    def count(self, row: Mapping[str, Any]) -> None:
        """Count one terminal row of the tool trail; any other row is not a call's end."""
        event = row.get("event")
        if event not in {"tool_result", "tool_failed"}:
            return
        tool = _plain(str(row.get("tool") or ""), False)
        reason = _plain(str(row.get("status") or ""), True)
        outcome = ("repeated" if row.get("repeat") is True else "ok" if event == "tool_result"
                   else "waiting" if reason in WAITING else "failed")
        day, now = _today(), datetime.now(UTC).isoformat(timespec="seconds")

        def one(waiting: Document) -> None:
            waiting["since"] = waiting["since"] or now
            slot = _slot(waiting["days"].setdefault(day, {}), tool)
            slot[outcome] += 1
            if outcome == "failed":
                _count_reason(slot["reasons"], reason, 1)

        self.add(one)

    def report(self, days: int) -> dict[str, Any]:
        """The last *days* UTC days, today included: ``by_tool`` (most calls first) and
        ``by_day`` (oldest first, ``recorded`` false for a day nothing was counted on).
        ``calls`` are the ones that ended, well or not. Raises :class:`StoreUnreadable`."""
        document = self.document()
        last = date.fromisoformat(_today())
        totals, tools, by_day = dict.fromkeys(COUNTS, 0), {}, []
        for back in range(days - 1, -1, -1):
            day = (last - timedelta(days=back)).isoformat()
            counted = document["days"].get(day, {})
            here = dict.fromkeys(COUNTS, 0)
            for tool, counts in counted.items():
                row = tools.setdefault(tool, {**dict.fromkeys(COUNTS, 0), "reasons": {}, "last_failed": None})
                for name in COUNTS:
                    here[name] += counts[name]
                    row[name] += counts[name]
                    totals[name] += counts[name]
                for reason, count in counts["reasons"].items():
                    row["reasons"][reason] = row["reasons"].get(reason, 0) + count
                if counts["failed"]:
                    row["last_failed"] = day
            by_day.append({"day": day, "recorded": bool(counted), **_shown(here)})
        ranked = sorted(tools.items(), key=lambda item: (-(item[1]["ok"] + item[1]["failed"]), item[0]))
        return {
            **_shown(totals), "counted_since": document["since"],
            "by_tool": [{"tool": tool, **_shown(row), "last_failed": row["last_failed"],
                         "reasons": [{"reason": reason, "count": count} for reason, count
                                     in sorted(row["reasons"].items(), key=lambda item: (-item[1], item[0]))]}
                        for tool, row in ranked],
            "by_day": by_day,
        }

    def health(self) -> dict[str, Any]:
        """Whether the counting itself works: ``error`` is None, or a sentence for the owner."""
        found, waiting, error = self.state()
        unsaved = sum(counts[name] for tools in waiting["days"].values() for counts in tools.values() for name in COUNTS)
        return {"since": found["since"], "last_write": found["saved_at"], "unsaved": unsaved if error else 0, "error": error}


#: The process-wide counter, fed by ``tool_events.TOOL_EVENTS``.
TOOL_STATS = ToolStats()

__all__ = ["TOOL_STATS", "StoreUnreadable", "ToolStats"]
