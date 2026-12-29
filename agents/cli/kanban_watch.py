"""`nerva kanban watch` and `nerva kanban tail <card>`: follow a board in the terminal (H581).

They read ``GET /api/kanban/events`` page by page and go on from the last event they were given, so a hub that is
started again in between leaves no gap and repeats nothing. ``watch`` starts at now, ``tail`` with the card's history.
"""
from __future__ import annotations

import json
import os
import sys
import time
from urllib.parse import urlencode

from . import owner_time
from .client import HubError, HubUnavailable, ProfileHubNotFound

LEAST_S, MOST_S = 0.2, 3600.0


def _printed(event: dict) -> str:
    from .nerva import _plain

    parts = [f"[{owner_time.shown(event.get('created_at') or 0, owner_time.RUN)}]",
             _plain(event.get("task_id"), 64), _plain(event.get("kind"), 64)]
    if event.get("run_id") is not None:
        parts.append(f"run #{event['run_id']}")
    if event.get("assignee"):
        parts.append("@" + _plain(event["assignee"], 64))
    if event.get("title"):
        parts.append(_plain(event["title"], 80))
    if event.get("payload"):
        parts.append(_plain(json.dumps(event["payload"], ensure_ascii=False)))
    return "  ".join(parts)


def follow(ns, ctx) -> int:
    from .nerva import EXIT_FAILED, EXIT_OK, EXIT_USAGE

    if not LEAST_S <= ns.interval <= MOST_S:                    # also refuses "nan"
        ctx.err.write(f"--interval takes {LEAST_S:g} to {MOST_S:g} seconds\n")
        return EXIT_USAGE
    tail = ns.kanban_action == "tail"
    asked = {"task_id": ns.task_id, "since": 0} if tail else {
        "assignee": ns.assignee, "tenant": ns.tenant, "kinds": ns.kinds}
    asked = {"board": ns.board, **asked}
    begun, away = False, False
    try:
        while True:
            try:
                page = ctx.client().get("/api/kanban/events?" + urlencode({k: v for k, v in asked.items() if v is not None}))
            except HubError as exc:
                # 502 and 504 are the answer of a proxy whose hub is gone.
                if not begun or not (isinstance(exc, (HubUnavailable, ProfileHubNotFound)) or exc.status in (502, 504)):
                    raise
                ctx._client = None                               # a named profile comes back as another run, on any port
                if not away:
                    ctx.err.write("The hub does not answer. This goes on when it does; Ctrl+C ends it.\n")
                away = True
                time.sleep(max(ns.interval, 1.0))
                continue
            if not isinstance(page, dict) or type(page.get("cursor")) is not int or not isinstance(page.get("events"), list):
                ctx.err.write("Kanban returned an invalid page of events\n")
                return EXIT_FAILED
            if away:
                ctx.err.write("The hub answers again.\n")
            if not begun:
                ctx.err.write(f"Following {ns.task_id if tail else 'board ' + str(page.get('board'))}. Ctrl+C ends it.\n")
            # The board that answered first stays the one that is followed, whatever is selected later.
            begun, away, asked = True, False, {**asked, "board": page.get("board"), "since": page["cursor"]}
            for event in page["events"]:
                ctx.say(_printed(event))
            ctx.out.flush()
            if not page.get("more"):
                time.sleep(ns.interval)
    except KeyboardInterrupt:
        return EXIT_OK
    except BrokenPipeError:                                      # what reads this output has ended (`| head`)
        if ctx.out is sys.stdout:
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return EXIT_OK
