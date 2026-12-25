"""`nerva usage`: what cloud models cost on one UTC day, and the check against OpenRouter's own bill (H370).

The owner's routes of ``agents/core/routers/models_llm.py``, the same as **Daily spend** on the
Provider Quota page.
"""

from __future__ import annotations

import argparse
from urllib.parse import quote

BASE = "/api/llm/daily-spend"


def register_parser(verbs):
    parser = verbs.add_parser("usage", help="what cloud models cost on one UTC day, by provider and model, and the daily limit (admin)")
    parser.add_argument("--day", metavar="YYYY-MM-DD", help="a UTC day (default: today)")
    parser.add_argument("--check", action="store_true",
                        help="also ask OpenRouter what it charged your key today; exit 1 when the totals differ")
    parser.add_argument("--json", action="store_true")
    return parser


def _line(text: object) -> str:
    from .sync_cmd import _line as plain

    return plain(text)


def _usd(amount: object) -> str:
    return f"${float(amount or 0):,.4f}"


def _count(count: int, word: str) -> str:
    return f"{count:,} {word}{'' if count == 1 else 's'}"


def _shown(ctx, report: dict) -> None:
    sent = report.get("provider") or {"rows": []}
    ctx.say(f"{_line(report['day'])} (UTC)")
    if not report.get("recorded"):
        ctx.say("  nothing recorded")
    for row in sent["rows"]:
        parts = [_count(row["requests"], "request"), f"{row['input_tokens']:,} tokens in", f"{row['output_tokens']:,} out"]
        if row["cache_read_tokens"]:
            parts.append(f"{row['cache_read_tokens']:,} of them read from the provider's cache")
        if row["unconfirmed_requests"]:
            parts.append(f"{row['unconfirmed_requests']} not confirmed, up to {_usd(row['unconfirmed_usd'])} more")
        if row["refused_requests"]:
            parts.append(f"{row['refused_requests']} refused by the provider")
        if row["unpriced_requests"]:
            parts.append(f"{row['unpriced_requests']} without a known price")
        ctx.say(f"  {_line(row['provider'])} {_line(row['model'])}: {_usd(row['cost_usd'])} ({', '.join(parts)})")
    if sent["rows"]:
        ctx.say(f"  cloud total: {_usd(sent['cost_usd'])}"
                + (f", up to {_usd(sent['unconfirmed_usd'])} more not confirmed" if sent["unconfirmed_requests"] else ""))
    elif report.get("recorded"):
        ctx.say(f"  estimated total: {_usd(report['cost_usd'])}")
    cap = report.get("cap_usd")
    if cap is None:
        ctx.say("daily limit: could not be read")
    elif not cap:
        ctx.say("daily limit: none")
    else:
        aside = report.get("today_set_aside_usd") or 0
        ctx.say(f"daily limit: {_usd(cap)}, today so far {_usd(report['today_usd'])}"
                + (f" (of which {_usd(aside)} set aside)" if aside else "")
                + (" - reached" if report.get("cap_reached") else ""))


def run(ns: argparse.Namespace, ctx) -> int:
    client = ctx.client()
    report = client.get(BASE + (f"?day={quote(ns.day, safe='')}" if ns.day else ""))
    found = client.post(f"{BASE}/check", {}) if ns.check else None
    if ns.json:
        ctx.dump(report if found is None else {**report, "check": found})
    else:
        _shown(ctx, report)
        if found is not None:
            ctx.say(_line(found.get("message")))
    return 0 if found is None or (found.get("ok") is True and found.get("verdict") in ("match", "within_unconfirmed")) else 1


__all__ = ["register_parser", "run"]
