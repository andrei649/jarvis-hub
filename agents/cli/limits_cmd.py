"""`nerva limits`: what one answer may spend, as the running hub enforces it now (H286).

Time, model turns, money, tries and sub-agents, with the setting behind each. The same answer as
**Usage and cost → Limits of one answer** (``GET /api/analytics/turn-limits``).
"""

from __future__ import annotations

import argparse

_SCOPES = (("answer", "one answer"), ("sub_agent", "its sub-agents"), ("day", "one day"))
_SOURCES = {"default": "as shipped", "setting": "set by you", "profile": "held lower by the system profile"}


def register_parser(verbs):
    parser = verbs.add_parser("limits", help="what one answer may spend now: time, model turns, money, tries, sub-agents (admin)")
    parser.add_argument("--json", action="store_true")
    return parser


def _amount(row: dict) -> str:
    if row["value"] is None:
        return "unknown: it could not be read"
    if row["none"]:
        return row["none"]
    if row["unit"] == "USD":
        return f"${row['value']:,.2f}" if row["value"] >= 0.01 else f"${row['value']:,.6f}"
    return f"{row['value']:,g} {row['unit']}" if row["unit"] != "percent" else f"{row['value']}%"


def run(ns: argparse.Namespace, ctx) -> int:
    from .sync_cmd import _line

    found = ctx.client().get("/api/analytics/turn-limits")
    rows = found["limits"]
    unknown = any(row["source"] == "unknown" for row in rows)
    if ns.json:
        ctx.dump(found)
        return 1 if unknown else 0
    for scope, title in _SCOPES:
        ctx.say(f"{title}:")
        for row in rows:
            if row["scope"] != scope:
                continue
            ctx.say(f"  {_line(row['label'])}: {_line(_amount(row))}")
            where = [_line(row["setting"])] if row["setting"] else []
            if row["source"] in _SOURCES:
                where.append(_SOURCES[row["source"]])
            if row["set_to"] is not None:
                where.append(f"set to {row['set_to']:g}")
            ctx.say(f"      {_line(row['then'])}" + (f" [{', '.join(where)}]" if where else ""))
    return 1 if unknown else 0
