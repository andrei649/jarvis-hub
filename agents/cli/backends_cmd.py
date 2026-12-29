"""`nerva backends`: who does each kind of work for Nerva, and who else could (H357).

The same answer as **Connect → Integrations → Who does what** (``GET /api/admin/backends``). It reads
the hub's registries; no provider is asked anything and nothing changes.
"""

from __future__ import annotations

import argparse

FAMILIES = {"memory": "Search memory", "web": "Web search", "image": "Pictures", "video": "Videos", "tts": "Speech out",
            "stt": "Speech in", "browser": "Browser", "context": "Long conversations"}


def register_parser(verbs):
    parser = verbs.add_parser("backends", help="who does each kind of work: search memory, web search, pictures, videos, "
                                               "speech, the browser, long conversations (admin)")
    parser.add_argument("family", nargs="?", choices=tuple(FAMILIES), help="only this kind of work")
    parser.add_argument("--json", action="store_true")
    return parser


def run(ns: argparse.Namespace, ctx) -> int:
    from .sync_cmd import _line

    rows = [row for row in ctx.client().get("/api/admin/backends")["families"] if ns.family in (None, row["family"])]
    if ns.json:
        ctx.dump({"families": rows})
        return 0
    for row in rows:
        chosen = f" · {_line(row['chosen'])}" if row["chosen"] else ""
        ctx.say(f"{FAMILIES.get(row['family'], _line(row['family']))}{chosen}")
        if row["problem"]:
            ctx.say(f"  ! {_line(row['problem'])}")
        for one in row["providers"]:
            state = "in use" if one["in_use"] and one["ready"] else "can be used" if one["ready"] else "not ready"
            own = ", yours" if one["source"] == "yours" else ""
            ctx.say(f"  {_line(one['name'])} [{state}{own}] {_line(one['place'])}")
            if one["reason"]:
                ctx.say(f"      {_line(one['reason'])}")
        if row["change"]:
            ctx.say(f"  change it: {_line(row['change'])}")
    return 0


__all__ = ["FAMILIES", "register_parser", "run"]
