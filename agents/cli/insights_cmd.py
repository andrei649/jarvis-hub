"""`nerva insights`: what the hub measured over the last days (H417).

Hermes's ``hermes insights``: tokens and cost, which tools replies called, when messages came
in, and beside them how agents' runs went, the skills used and how much was learned. The same
answer as **Usage and cost → Insights** (``GET /api/analytics/insights``).

`nerva monitoring status` (H047): whether the records those figures are read from are being
kept. Hermes's command of that name shows an export of health data; Nerva exports none,
and says so when the owner has turns' traces sent to a collector (H282).
"""

from __future__ import annotations

import argparse

_WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_PARTS = {"usage": "the cost ledger", "cloud_requests": "the ledger of cloud requests", "chats": "the saved chats", "tool_outcomes": "how tool calls ended", "agents": "the run history",
          "skills": "the skill counters", "learned": "what was learned"}


_RECORDS = {"cost_ledger": "cost ledger", "tool_outcomes": "how tool calls ended",
            "size_comparison": "token estimates against providers' counts", "run_history": "agents' runs",
            "network_ledger": "network connections", "tool_trail": "tool events", "traces": "traces of turns",
            "trace_history": "history of turns", "trace_export": "traces sent to a collector",
            "computer_watch": "watch on memory and disks", "hub_parts": "the hub's parts"}
#: The most days and tools printed; --json has all of them.
SHOWN_DAYS = 31
SHOWN_TOOLS = 12


def _days(text: str) -> int:
    if not text.isascii() or not text.isdigit() or not 1 <= int(text) <= 365:
        raise argparse.ArgumentTypeError("1 to 365")
    return int(text)


def register_parser(verbs):
    parser = verbs.add_parser("insights", help="tokens, cost, tools, activity and what was learned over the last days (admin)")
    parser.add_argument("--days", type=_days, default=30, metavar="1-365", help="how many UTC days, today included (default: 30)")
    parser.add_argument("--json", action="store_true")
    return parser


def register_monitoring(verbs):
    parser = verbs.add_parser("monitoring", help="whether the hub's own measurements are being kept (admin)")
    actions = parser.add_subparsers(dest="monitoring_verb", metavar="VERB")
    status = actions.add_parser("status", help="each record, since when, when last written, and what is wrong (the default)")
    for one in (parser, status):
        one.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    return parser


def _bar(value: int, most: int) -> str:
    return "#" * (max(1, round(20 * value / most)) if value else 0)


def _share(rate: float | None) -> str:
    """A rate as people read it; a rate that is not zero is never printed as 0%."""
    if rate is None:
        return "none ended"
    if 0 < rate < 0.001:
        return "under 0.1%"
    return f"{rate:.1%}" if 0 < rate < 0.1 else f"{rate:.0%}"


def _ended(row: dict) -> str:
    from .usage_cmd import _count

    return (f"{_count(row['calls'], 'call')}, {row['failed']:,} failed ({_share(row['failure_rate'])})"
            + (f", {row['waiting']:,} more waited for your approval" if row["waiting"] else ""))


def _show_certainty(ctx, usage: dict, cloud: dict | None) -> None:
    """H143: whose the token counts are, and what the figures above do not cover."""
    from .usage_cmd import _count, _usd

    if usage["calls"]:
        ctx.say(f"  token counts: {usage['provider_usage_calls']:,} of {_count(usage['calls'], 'call')} from the provider, "
                f"{usage['estimated_calls']:,} estimated here, {usage['usage_source_unknown_calls']:,} of unknown source")
    if usage["legacy_usd"]:
        ctx.say(f"  {_usd(usage['legacy_usd'])} of the cost is from days kept as an amount only")
    if cloud and cloud["requests"]:
        ctx.say(f"  cloud providers counted {_usd(cloud['cost_usd'])} for {_count(cloud['requests'], 'request')}"
                + (f"; {_count(cloud['unconfirmed_requests'], 'request')} not confirmed, up to {_usd(cloud['unconfirmed_usd'])} more"
                   if cloud["unconfirmed_requests"] else "")
                + (f"; {_count(cloud['unpriced_requests'], 'request')} without a known price" if cloud["unpriced_requests"] else ""))


def _show_days(ctx, rows: list[dict]) -> None:
    from .sync_cmd import _line
    from .usage_cmd import _count, _usd

    kept = [row for row in rows if row["recorded"]]
    if len(rows) < 2 or not kept:
        return
    ctx.say("\nby day (UTC):")
    for row in kept[-SHOWN_DAYS:]:
        # A day kept as an amount only, or whose calls nobody measured, has no tokens to show.
        tokens = (f"{_count(row['calls'], 'call')}, {row['input_tokens']:,} tokens in, {row['output_tokens']:,} out"
                  if row["tokens_recorded"] else "tokens not recorded")
        ctx.say(f"  {_line(row['day'])}: {tokens}, {_usd(row['cost_usd'])}")
    if len(kept) > SHOWN_DAYS:
        ctx.say(f"  and {len(kept) - SHOWN_DAYS} earlier days (--json has them)")
    if len(kept) < len(rows):
        ctx.say(f"  nothing recorded on {_count(len(rows) - len(kept), 'other day')}")


def _show_outcomes(ctx, found: dict) -> None:
    from .sync_cmd import _line

    since = _line(str(found["counted_since"] or "")[:10])
    if not since:
        ctx.say("\ntool failures: no tool call has ended since counting began")
        return
    ctx.say(f"\ntool failures (counted since {since}): {_ended(found)}")
    for row in found["by_tool"][:SHOWN_TOOLS]:
        why = ", ".join(f"{_line(item['reason'])} {item['count']:,}" for item in row["reasons"][:3])
        ctx.say(f"  {_line(row['tool'])}: {_ended(row)}" + (f"; {why}; last on {_line(row['last_failed'])}" if why else ""))
    if len(found["by_tool"]) > SHOWN_TOOLS:
        ctx.say(f"  and {len(found['by_tool']) - SHOWN_TOOLS} more tools (--json has them)")
    bad = [row for row in found["by_day"] if row["failed"]]
    if len(found["by_day"]) > 1:
        for row in bad[-7:]:
            ctx.say(f"  {_line(row['day'])}: {_ended(row)}")


def _shown(ctx, found: dict) -> None:
    from .sync_cmd import _line
    from .usage_cmd import _count, _usd

    ctx.say(f"{_line(found['from'])} to {_line(found['to'])} (UTC days)")
    usage, chats, tools = found["usage"], found["chats"], found["tools"]
    if usage is not None:
        ctx.say(f"\nmodels: {_count(usage['calls'], 'call')}, {usage['input_tokens']:,} tokens in, "
                f"{usage['output_tokens']:,} out, about {_usd(usage['cost_usd'])}"
                + (f"; {_count(usage['unpriced_calls'], 'call')} without a known price" if usage["unpriced_calls"] else "")
                + (f"; {_count(usage['unmeasured_calls'], 'call')} the provider never measured" if usage["unmeasured_calls"] else ""))
        _show_certainty(ctx, usage, found["cloud_requests"])
        for row in found["by_model"][:10]:
            ctx.say(f"  {_line(row['model'])} ({_line(row['locality'])}): {_count(row['calls'], 'call')}, "
                    f"{row['input_tokens'] + row['output_tokens']:,} tokens, {_usd(row['cost_usd'])}")
        if len(found["by_model"]) > 10:
            ctx.say(f"  and {len(found['by_model']) - 10} more (--json has them)")
        _show_days(ctx, found["by_day"])
    if chats is not None:
        ctx.say(f"\nchats: {_count(chats['chats'], 'chat')}, {_count(chats['messages'], 'message')}"
                + ("" if chats["complete"] else f"; {chats['unread'] + chats['skipped']} saved chats were not read, "
                   "so these are at least"))
    if tools is not None:
        ctx.say(f"\ntools: {'' if tools['complete'] else 'at least '}{_count(tools['calls'], 'call')} in "
                f"{tools['replies_with_tools']:,} of {chats['replies']:,} replies")
        for row in tools["top"]:
            ctx.say(f"  {_line(row['tool'])}: {_count(row['calls'], 'call')} in {_count(row['chats'], 'chat')}")
        for row in tools["one_after_another"]:
            ctx.say(f"  {_line(row['first'])}, then {_line(row['then'])}: {row['times']:,} times")
    if found["tool_outcomes"] is not None:
        _show_outcomes(ctx, found["tool_outcomes"])
    activity = found["activity"]
    if activity is not None and sum(activity["by_hour"]):
        ctx.say(f"\nmessages came in on {_count(activity['active_days'], 'day')} ({_line(activity['timezone'])}):")
        for name, value in zip(_WEEKDAYS, activity["by_weekday"], strict=True):
            ctx.say(f"  {name} {value:>6,} {_bar(value, max(activity['by_weekday']))}".rstrip())
        for hour, value in enumerate(activity["by_hour"]):
            if value:
                ctx.say(f"  {hour:02}h {value:>6,} {_bar(value, max(activity['by_hour']))}")
    if found["agents"]:
        ctx.say("\nagents:")
        for row in found["agents"]:
            ctx.say(f"  {_line(row['agent_id'])}: {'' if row['complete'] else 'at least '}{_count(row['runs'], 'run')}, "
                    f"{row['ok_rate']:.0%} without an error, {row['avg_latency_ms'] / 1000:,.1f} s on average")
    if found["skills"]:
        ctx.say("\nskills used in these days (uses and views since each was installed):")
        for row in found["skills"]:
            ctx.say(f"  {_line(row['skill'])}: {_count(row['uses'], 'use')}, {_count(row['views'], 'view')}")
    learned = found["learned"]
    if learned is not None:
        ctx.say(f"\nlearned: {_count(learned['memory'] + learned['user'] + learned['facts'], 'fact')} and "
                f"{_count(learned['skill'], 'skill')} (nerva journey list shows them)"
                + (f"; {_count(learned['undated'], 'entry').replace('entrys', 'entries')} without a known time" if learned["undated"] else ""))
    for name in found["missing"]:
        ctx.say(f"\nnot read: {_PARTS.get(name, _line(name))}; the hub's log says why")
    bad = [_RECORDS.get(row["name"], _line(row["name"])) for row in found["monitoring"]["records"] if row["status"] == "degraded"]
    ctx.say("\nmonitoring: " + (f"needs a look: {', '.join(bad)} (nerva monitoring status)" if bad else "every record is being kept"))


def run(ns: argparse.Namespace, ctx) -> int:
    found = ctx.client().get(f"/api/analytics/insights?days={ns.days}")
    if ns.json:
        ctx.dump(found)
    else:
        _shown(ctx, found)
    return 1 if found["missing"] else 0


def run_monitoring(ns: argparse.Namespace, ctx) -> int:
    from .sync_cmd import _line

    found = ctx.client().get("/api/analytics/monitoring")
    if getattr(ns, "json", False):
        ctx.dump(found)
        return 0 if found["status"] == "ok" else 1
    ctx.say("monitoring: " + ("every record is being kept" if found["status"] == "ok" else "something needs a look"))
    for row in found["records"]:
        name = _RECORDS.get(row["name"], _line(row["name"]))
        when = ", ".join(f"{word} {_line(row[key])}" for word, key in (("since", "since"), ("last", "last")) if row[key])
        ctx.say(f"  {_line(row['status']):<9} {name}" + (f" ({when})" if when else ""))
        if row["detail"]:
            ctx.say(f"            {_line(row['detail'])}")
    to = found.get("exported_to")
    ctx.say(f"These records stay on this computer, except the traces of turns, which go to {_line(to)}." if to
            else "These records stay on this computer: Nerva sends its measurements to no collector.")
    return 0 if found["status"] == "ok" else 1
