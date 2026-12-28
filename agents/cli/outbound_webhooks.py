"""`nerva webhook outbound`: send lifecycle events, signed, to addresses of your own (H409).

The admin routes of ``agents/core/routers/outbound_webhooks.py``, the same as **Outbound
webhooks** on the WEBHOOKS card.
"""
from __future__ import annotations

import argparse
from urllib.parse import quote

PATH = "/api/outbound-webhooks"


def register_parser(verbs) -> None:
    parser = verbs.add_parser("outbound", help="send lifecycle events, signed, to an address of yours (admin, H409)")
    acts = parser.add_subparsers(dest="outbound_action", required=True, metavar="action")
    listing = acts.add_parser("list", help="every address, its events, and what became of the last delivery")
    add = acts.add_parser("add", help="register an address; its signing secret is shown once")
    add.add_argument("url", help="https://..., or http:// to an address of this computer or your network")
    add.add_argument("--events", required=True,
                     help="comma-separated events, e.g. turn.completed,tool.completed; `list` names them all")
    add.add_argument("--name", default="", help="a label (default: the host)")
    made = [listing, add]
    for name, text in (("test", "send a signed webhook.ping now and show the answer"),
                       ("on", "send events to it again"), ("off", "send nothing to it; it keeps its secret"),
                       ("rotate", "make a new signing secret, shown once; the old one ends at once"),
                       ("log", "its newest deliveries: event, state, tries, the receiver's status"),
                       ("remove", "delete it, with what still waits for it")):
        one = acts.add_parser(name, help=text)
        one.add_argument("webhook_id")
        made.append(one)
    for one in made:
        one.add_argument("--json", action="store_true")


def _line(text: object) -> str:
    from .sync_cmd import _line as plain

    return plain(text)


def _try(row: dict) -> str:
    from .owner_time import shown

    parts = [row.get("state"), row.get("event"), f"try {row.get('attempts')} of {row.get('max_attempts')}"]
    if row.get("status"):
        parts.append(f"HTTP {row['status']}")
    if row.get("detail") and row.get("state") != "delivered":
        parts.append(row["detail"])
    if row.get("next_at") and row.get("attempts"):
        parts.append(f"next try {shown(row['next_at'])}")
    return _line("  ".join(str(part) for part in parts))


def _secret(ctx, row: dict) -> None:
    ctx.say(f"signing secret: {row.get('signing_secret')}")
    ctx.say("Each request carries X-Signature-256: sha256=<HMAC-SHA256 of the raw body with this secret>.")
    ctx.say("Save it now: it is shown once and never again.")


def run(ns: argparse.Namespace, ctx) -> int:
    from .client import HubError

    client, action = ctx.client(), ns.outbound_action
    path = f"{PATH}/{quote(ns.webhook_id, safe='')}" if hasattr(ns, "webhook_id") else PATH
    try:
        if action == "list":
            reply = client.get(PATH)
        elif action == "add":
            events = [name.strip() for name in ns.events.split(",") if name.strip()]
            reply = client.post(PATH, {"url": ns.url, "events": events, "name": ns.name})
        elif action in ("on", "off"):
            reply = client.request("PATCH", path, {"enabled": action == "on"})
        elif action == "remove":
            reply = client.request("DELETE", path)
        elif action == "log":
            reply = client.get(path + "/deliveries")
        else:                                    # test waits for the receiver, up to 15 seconds
            reply = client.post(f"{path}/{action}", {}, timeout=30.0)
    except HubError as exc:
        if exc.status == 404:
            ctx.err.write(f"no outbound webhook {ns.webhook_id if hasattr(ns, 'webhook_id') else ''}\n")
            return 1
        raise
    reply = reply if isinstance(reply, dict) else {}
    failed = action == "test" and reply.get("ok") is not True
    if ns.json:
        ctx.dump(reply)
        return int(failed)
    if action == "list":
        _listed(ctx, reply)
    elif action in ("add", "rotate"):
        ctx.say(f"{'added' if action == 'add' else 'rotated'} {reply.get('id')}  {_line(reply.get('name'))}  "
                f"{_line(reply.get('url'))}")
        _secret(ctx, reply)
    elif action == "test":
        row = reply.get("delivery")
        ctx.say(f"nothing sent: {_line(reply.get('hold_text'))}" if not isinstance(row, dict) else _try(row))
    elif action == "log":
        rows = reply.get("deliveries") or []
        for row in rows:
            ctx.say(_try(row))
        if not rows:
            ctx.say("no deliveries")
    else:
        ctx.say({"on": "on", "off": "off", "remove": "removed"}[action] + f" {ns.webhook_id}")
    return int(failed)


def _listed(ctx, reply: dict) -> None:
    rows = reply.get("webhooks") or []
    if not rows:
        ctx.say("no outbound webhooks")
    for row in rows:
        ctx.say("  ".join((str(row.get("id")), _line(row.get("name")),
                           _line(row.get("url")) or "address unreadable", "on" if row.get("enabled") else "off",
                           ",".join(row.get("events") or []),
                           f"delivered {row.get('delivered')}, failed {row.get('failed')}, waiting {row.get('waiting')}"
                           + (f", left out {row['dropped']}" if row.get("dropped") else ""))))
        if isinstance(row.get("last"), dict):
            ctx.say(f"  last: {_try(row['last'])}")
    if reply.get("hold_text"):
        ctx.say(f"nothing is sent now: {_line(reply['hold_text'])}")
    ctx.say("events: " + ", ".join(str(row.get("event")) for row in reply.get("events") or []))


__all__ = ["register_parser", "run"]
