"""`nerva insights`: what the hub measured over the last days (H417).

Hermes's ``hermes insights``: tokens and cost, which tools replies called, when messages came
in, and beside them how agents' runs went, the skills used and how much was learned. The same
answer as **Usage and cost → Insights** (``GET /api/analytics/insights``).
"""

from __future__ import annotations

import argparse

_WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_PARTS = {"usage": "the cost ledger", "chats": "the saved chats", "agents": "the run history",
          "skills": "the skill counters", "learned": "what was learned"}


def _days(text: str) -> int:
    if not text.isascii() or not text.isdigit() or not 1 <= int(text) <= 365:
        raise argparse.ArgumentTypeError("1 to 365")
    return int(text)


def register_parser(verbs):
    parser = verbs.add_parser("insights", help="tokens, cost, tools, activity and what was learned over the last days (admin)")
    parser.add_argument("--days", type=_days, default=30, metavar="1-365", help="how many UTC days, today included (default: 30)")
    parser.add_argument("--json", action="store_true")
    return parser


def _bar(value: int, most: int) -> str:
    return "#" * (max(1, round(20 * value / most)) if value else 0)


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
        for row in found["by_model"][:10]:
            ctx.say(f"  {_line(row['model'])} ({_line(row['locality'])}): {_count(row['calls'], 'call')}, "
                    f"{row['input_tokens'] + row['output_tokens']:,} tokens, {_usd(row['cost_usd'])}")
        if len(found["by_model"]) > 10:
            ctx.say(f"  and {len(found['by_model']) - 10} more (--json has them)")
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


def run(ns: argparse.Namespace, ctx) -> int:
    found = ctx.client().get(f"/api/analytics/insights?days={ns.days}")
    if ns.json:
        ctx.dump(found)
    else:
        _shown(ctx, found)
    return 1 if found["missing"] else 0
