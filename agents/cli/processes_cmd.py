"""`nerva processes`: the programs an approved command left running in the background (H302).

The owner's routes of ``agents/core/routers/processes.py``, the same as the Background programs page.
"""

from __future__ import annotations

import argparse
import time
from urllib.parse import quote

BASE = "/api/processes"
EVERY_S = 1.0


def register_parser(verbs):
    parser = verbs.add_parser("processes", help="programs an approved command left running in the background: list, read, stop, "
                                                "ask again (admin)")
    ops = parser.add_subparsers(dest="action")
    listing = ops.add_parser("list", help="the newest programs, running and ended")
    listing.add_argument("--json", action="store_true")
    show = ops.add_parser("show", help="what one printed, the end of it first")
    show.add_argument("process_id")
    show.add_argument("--follow", action="store_true", help="go on printing until it ends (Ctrl-C leaves it running)")
    show.add_argument("--json", action="store_true")
    ops.add_parser("stop", help="end one, with everything it started").add_argument("process_id")
    ops.add_parser("restart", help="end one and ask for its command again; the new start waits in Approvals").add_argument("process_id")
    return parser


def _line(text: object) -> str:
    from .sync_cmd import _line as plain

    return plain(text)


def _listed(ctx, rows: list) -> None:
    if not rows:
        ctx.say("no program runs in the background")
    for row in rows:
        ctx.say(f"{_line(row.get('id'))}  {_line(row.get('status'))}  {_line(row.get('command'))}")
        there = f"{_line(row.get('target'))}:" if row.get("elsewhere") else ""
        ctx.say(f"    {_line(row.get('said'))}  {there}{_line(row.get('cwd'))}")


def _output(ctx, client, ident: str, *, follow: bool) -> int:
    from .sync_cmd import _visible

    after = None
    while True:
        found = client.get(f"{BASE}/{ident}/output" + ("" if after is None else f"?after={after}"))
        output = found["output"]
        if output["missed"] and after is not None:
            ctx.say(f"[{output['missed']} bytes were printed and are no longer kept]")
        ctx.out.write("".join(_visible(piece) for piece in output["text"].splitlines(keepends=True)))
        ctx.out.flush()
        after = output["next"]
        if found["status"] != "running" and after >= output["end"]:
            ctx.err.write(f"{_line(found['said'])}\n")
            return 0
        if not follow:
            ctx.err.write(f"{_line(found['said'])}\n")
            return 0
        time.sleep(EVERY_S)


def run(ns: argparse.Namespace, ctx) -> int:
    client, action = ctx.client(), ns.action or "list"
    if action == "list":
        reply = client.get(BASE)
        if getattr(ns, "json", False):
            ctx.dump(reply)
        else:
            _listed(ctx, reply["processes"])
        return 0
    ident = quote(ns.process_id, safe="")
    if action == "show":
        if ns.json:
            ctx.dump(client.get(f"{BASE}/{ident}/output"))
            return 0
        return _output(ctx, client, ident, follow=ns.follow)
    reply = client.post(f"{BASE}/{ident}/{action}", {}, timeout=60)      # the hub waits half a minute for a machine elsewhere
    ctx.say(_line(reply.get("said")))
    return 0


__all__ = ["register_parser", "run"]
