"""`nerva traces`: what each turn of the last fourteen days did and cost (H282).

``list`` answers "why did last Tuesday's run cost that much": one line for each turn with its
agents, models, tokens and amount, dearest first with ``--by-cost``. ``export`` writes the same
turns as a file of OpenTelemetry JSON lines for a tool of your own. Neither has a word of what was
said, and neither sends anything: a collector is switched on with ``observability.trace_export_enabled``.
"""

from __future__ import annotations

import argparse
from datetime import date, datetime

#: The most the hub keeps of fourteen days, as OpenTelemetry (``trace_history.MAX_DAY_BYTES``).
LARGEST = 1 << 30


def _days(text: str) -> int:
    if not text.isascii() or not text.isdigit() or not 1 <= int(text) <= 14:
        raise argparse.ArgumentTypeError("1 to 14")
    return int(text)


def _day(text: str) -> str:
    try:
        if date.fromisoformat(text).isoformat() == text:
            return text
    except ValueError:
        pass
    raise argparse.ArgumentTypeError("a date such as 2026-12-31")


def _limit(text: str) -> int:
    if not text.isascii() or not text.isdigit() or not 1 <= int(text) <= 500:
        raise argparse.ArgumentTypeError("1 to 500")
    return int(text)


def register_parser(verbs):
    parser = verbs.add_parser("traces", help="what each turn of the last 14 days did and cost, as a list or an OpenTelemetry file (admin)")
    actions = parser.add_subparsers(dest="traces_verb", metavar="VERB")
    shown = actions.add_parser("list", help="one line for each turn: agents, models, tokens and cost")
    exported = actions.add_parser("export", help="the turns as OpenTelemetry JSON lines, without what was said")
    for one in (shown, exported):
        when = one.add_mutually_exclusive_group()
        when.add_argument("--days", type=_days, default=14, metavar="1-14", help="how many UTC days, today included (default: 14)")
        when.add_argument("--day", type=_day, metavar="YYYY-MM-DD", help="one UTC day")
    shown.add_argument("--by-cost", action="store_true", help="the dearest turns first (default: the newest)")
    shown.add_argument("--limit", type=_limit, default=20, metavar="1-500", help="how many turns to show (default: 20)")
    shown.add_argument("--json", action="store_true")
    exported.add_argument("-o", "--out", required=True, help="the new file ('-' = stdout)")
    return parser


def _usd(value: float) -> str:
    return f"${value:,.6f}" if 0 < value < 0.01 else f"${value:,.4f}"


def _list(ns: argparse.Namespace, ctx) -> int:
    from .sync_cmd import _line
    from .usage_cmd import _count

    query = f"day={ns.day}" if ns.day else f"days={ns.days}"
    found = ctx.client().get(f"/api/admin/traces/kept?{query}&limit={ns.limit}" + ("&by_cost=true" if ns.by_cost else ""))
    if ns.json:
        ctx.dump(found)
        return 0
    period = ns.day or ("today" if ns.days == 1 else f"the last {ns.days} days")
    if not found["turns"]:
        ctx.say(f"No turn is kept for {period} (UTC).")
        return 0
    ctx.say(f"{_count(found['turns'], 'turn')} for {period} (UTC), {_usd(found['cost_usd'])}"
            + (f" (not counted: {_count(found['unpriced_calls'], 'model call')} without a known price)" if found["unpriced_calls"] else ""))
    for row in found["traces"]:
        when = datetime.fromtimestamp(row["ended"]).astimezone().strftime("%Y-%m-%d %H:%M")
        ctx.say(f"  {when}  {_usd(row['cost_usd'])}  {_line(', '.join(row['agents']) or 'no agent')} on {_line(row['channel'])}, "
                f"{row['ms'] / 1000:.1f} s" + ("" if row["ok"] else ", failed"))
        for call in row["models"]:
            amount = _usd(call["cost_usd"]) if call["priced"] else "no known price"
            about = "" if call["counted_by"] == "provider" else "about "
            ctx.say(f"      {_line(call['model'] or 'unknown model')} ({_line(call['place'])}): {about}{call['tokens_in']:,} tokens in, "
                    f"{call['tokens_out']:,} out, {amount}")
    if found["turns"] > len(found["traces"]):
        ctx.say(f"{found['turns'] - len(found['traces']):,} more; --limit shows up to 500.")
    return 0


def _export(ns: argparse.Namespace, ctx) -> int:
    from .usage_cmd import _count

    query = f"day={ns.day}" if ns.day else f"days={ns.days}"
    data = ctx.client().fetch(f"/api/admin/traces/export?{query}", limit=LARGEST, timeout=120.0)
    turns = _count(data.count(b"\n"), "turn")
    if ns.out == "-":
        ctx.out.write(data.decode("utf-8"))
        return 0
    try:
        with open(ns.out, "xb") as handle:
            handle.write(data)
    except FileExistsError:
        ctx.err.write(f"{ns.out} exists already and was left as it is. Name another file.\n")
        return 1
    except OSError as exc:
        ctx.err.write(f"{ns.out} could not be written ({exc.strerror or type(exc).__name__}).\n")
        return 1
    ctx.say(f"{turns} written to {ns.out}, without what was said. Nothing was sent anywhere.")
    return 0


def run(ns: argparse.Namespace, ctx) -> int:
    if ns.traces_verb == "export":
        return _export(ns, ctx)
    if ns.traces_verb is None:
        ns = argparse.Namespace(day="", days=14, by_cost=False, limit=20, json=False)
    return _list(ns, ctx)
