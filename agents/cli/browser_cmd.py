"""`nerva browser`: a browser of the owner's that approved plans may use (H246).

``attach`` is the program beside that browser (:mod:`agents.cli.browser_attach`). The other verbs
speak to the owner's routes of ``agents/core/routers/browser_broker.py``, the same as the Browser
broker page.
"""

from __future__ import annotations

import argparse
import time

BASE = "/api/browser/broker"


def register_parser(verbs):
    parser = verbs.add_parser("browser", help="let approved plans use a browser you are signed in to: attach, list, "
                                              "take over, hand back, stop, detach (admin)")
    ops = parser.add_subparsers(dest="action")
    attach = ops.add_parser("attach", help="start a browser with a profile that stays, or connect to one you started, "
                                           "and lend it to approved plans until Ctrl-C")
    attach.add_argument("--name", default="browser", help="what it is called on the approval card (default: browser)")
    where = attach.add_mutually_exclusive_group()
    # Its own name in the namespace: "profile" there is the installation's profile (-p).
    where.add_argument("--profile", dest="folder", metavar="FOLDER", help="keep the browser's profile in this folder instead of the data folder")
    where.add_argument("--cdp", metavar="URL", help="connect to a Chrome you started with a debugging port on this "
                                                    "computer, such as http://127.0.0.1:9222")
    attach.add_argument("--headless", action="store_true", help="no window; you cannot sign in or take over in one")
    ops.add_parser("list", help="the attached browsers, and what runs or waits in each").add_argument(
        "--json", action="store_true")
    take = ops.add_parser("take-over", help="use the browser yourself; a plan in it waits")
    take.add_argument("name")
    take.add_argument("--minutes", type=int, default=10, help="how long a plan waits for you, 1 to 60 (default: 10)")
    back = ops.add_parser("hand-back", help="give it back; a plan that waits goes on")
    back.add_argument("name")
    back.add_argument("--note", default="", help="what the agent should know, up to 500 characters")
    ops.add_parser("stop", help="end the plan in it; the browser stays attached").add_argument("name")
    ops.add_parser("detach", help="end the plan in it and the attachment").add_argument("name")
    return parser


def _line(text: object) -> str:
    from .sync_cmd import _line as plain

    return plain(text)


def _left(until: object) -> str:
    minutes = max(0, round((float(until or 0) - time.time()) / 60))
    return "less than a minute" if minutes < 1 else "1 more minute" if minutes == 1 else f"{minutes} more minutes"


def _state(row: dict) -> str:
    if not row.get("live"):
        return "does not answer"
    plan, held = row.get("plan"), row.get("takeover_active")
    where = f"plan #{plan['task_id']}, step {plan['step']} of {plan['steps']}" if plan else ""
    if held:
        left = f"for {_left(row.get('takeover_expires_at'))}"
        return f"{where}: waits for you, {left}" if plan else f"you have it, {left}"
    return f"{where}: running" if plan else "ready"


def _attached(client) -> list[dict]:
    rows = client.get(BASE).get("sessions") or []
    return [row for row in rows if row.get("runs_plans") and not row.get("detached")]


def _find(ctx, client, name: str) -> dict | None:
    found = [row for row in _attached(client) if row.get("label") == name]
    if not found:
        ctx.err.write(f"no browser named {_line(name)} is attached. See: nerva browser list\n")
        return None
    return max(found, key=lambda row: (bool(row.get("live")), row.get("created_at") or 0))


def _list(ctx, rows: list[dict]) -> None:
    if not rows:
        ctx.say("no browser is attached. Attach one with: nerva browser attach --name NAME")
    for row in rows:
        at = f"  {_line(row['current_url'])}" if row.get("current_url") else ""
        ctx.say(f"{_line(row.get('label'))}  {_state(row)}{at}")


def run(ns: argparse.Namespace, ctx) -> int:
    action = ns.action or "list"
    if action == "attach":
        from .browser_attach import attach

        return attach(ns, ctx)
    if action == "take-over" and not 1 <= ns.minutes <= 60:
        raise argparse.ArgumentTypeError("--minutes takes 1 to 60")
    if action == "hand-back" and len(ns.note) > 500:
        raise argparse.ArgumentTypeError("--note takes up to 500 characters")
    client = ctx.client()
    if action == "list":
        rows = _attached(client)
        if getattr(ns, "json", False):
            ctx.dump({"browsers": rows})
        else:
            _list(ctx, rows)
        return 0
    row = _find(ctx, client, ns.name)
    if row is None:
        return 1
    name, one = _line(row["label"]), f"{BASE}/sessions/{row['session_id']}"
    if action == "take-over":
        client.post(f"{one}/takeover", {"ttl_s": ns.minutes * 60})
        ctx.say(f"You have {name} for {ns.minutes} minutes; no plan does anything in it. "
                f"Then: nerva browser hand-back {name}")
    elif action == "hand-back":
        if not row.get("takeover_active"):
            ctx.err.write(f"you do not have {name} now, so there is nothing to hand back\n")
            return 1
        client.post(f"{one}/handback", {"note": ns.note})
        ctx.say(f"{name} is handed back" + ("; the plan goes on" if row.get("plan") else ""))
    elif action == "stop":
        client.post(f"{one}/plan/stop", {})
        ctx.say(f"the plan in {name} is stopped; the browser stays attached")
    else:
        client.request("DELETE", one)
        ctx.say(f"{name} is detached; its program ends by itself")
    return 0


__all__ = ["register_parser", "run"]
