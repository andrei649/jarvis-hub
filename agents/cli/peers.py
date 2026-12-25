"""`nerva peers`: other agents that this hub asks, and that ask this hub (H478, H038).

The owner's routes of ``agents/core/routers/a2a.py``, the same as the A2A panel. ``ask`` is the owner's own message, so
it needs no card here; the owner of the other hub still decides there. A secret is shown once by ``add`` and read from
stdin by ``connect``, never from the command line.
"""
from __future__ import annotations

import argparse
import time
from urllib.parse import quote

BASE = "/api/a2a"
OPEN = ("calling", "sending", "waiting", "working")
EVERY_S = 2.0
STATES = {"calling": "is being asked", "sending": "not delivered yet", "waiting": "waits for its owner", "working": "is being answered",
          "done": "answered", "failed": "no answer", "refused": "refused", "cancelled": "cancelled"}


def register_parser(verbs):
    parser = verbs.add_parser("peers", help="other agents: ask one, read its answer, decide what they ask of this hub (admin)")
    ops = parser.add_subparsers(dest="action")
    for name, text in (("list", "the agents this hub knows"), ("sent", "what this hub asked, and the answers"),
                       ("inbox", "what other agents ask of this hub")):
        ops.add_parser(name, help=text).add_argument("--json", action="store_true")
    ask = ops.add_parser("ask", help="give a task to a peer; its answer comes when it is ready")
    ask.add_argument("peer", metavar="PEER[/AGENT]")
    ask.add_argument("text", nargs="+")
    ask.add_argument("--context", default="", help="go on with this conversation (its id is in `sent`)")
    ask.add_argument("--wait", type=float, default=0.0, metavar="SECONDS", help="wait this long for the answer and print it")
    ops.add_parser("cancel", help="stop a task that has no answer yet, at the peer too; take an ended one off the list").add_argument("key")
    add = ops.add_parser("add", help="let an agent send tasks here; its secret is shown once")
    add.add_argument("peer_id")
    add.add_argument("--name", default="")
    ops.add_parser("remove", help="forget an agent and its secret").add_argument("peer_id")
    connect = ops.add_parser("connect", help="let this hub ask a peer; the shared secret or token is read from stdin")
    connect.add_argument("peer_id")
    connect.add_argument("--url", required=True)
    connect.add_argument("--known-as", default="", metavar="ID", help="the peer is a Nerva, and this is the id it gave this hub")
    connect.add_argument("--lan", action="store_true", help="the address is in your own network")
    told = ops.add_parser("callback", help="tell a peer by itself what became of its tasks, at the address its owner gave")
    told.add_argument("peer_id")
    told.add_argument("url", nargs="?", default="", help="without one the peer has to ask")
    told.add_argument("--lan", action="store_true")
    for name, text in (("approve", "let an agent of this hub answer, as a guest"), ("refuse", "answer nothing"),
                       ("take", "put the task into a chat of yours"), ("stop", "end the answer an agent is writing")):
        ops.add_parser(name, help=text).add_argument("task_id")
    answer = ops.add_parser("answer", help="send your own answer to a task you took")
    answer.add_argument("task_id")
    answer.add_argument("text", nargs="+")
    return parser


def _line(text: object) -> str:
    from .sync_cmd import _line as plain

    return plain(text)


def _rows(ctx, client, action: str) -> int:
    path, key = {"list": ("peers", "peers"), "sent": ("sent", "sent"), "inbox": ("inbox", "inbox")}[action]
    rows = client.get(f"{BASE}/{path}")[key]
    if not rows:
        ctx.say({"list": "no agent is known here", "sent": "nothing was asked of another agent", "inbox": "no other agent asked anything"}[action])
    for row in rows:
        if action == "list":
            out = row.get("outbound") or {}
            ctx.say(f"{_line(row['peer_id'])}  {_line(row.get('name'))}  {'allowed' if row.get('allowed') else 'suspended'}  "
                    f"{'can be asked: ' + _line(out['url']) if out.get('url') else 'sends tasks only'}")
        elif action == "sent":
            ctx.say(f"{_line(row['key'])}  {_line(row['peer'])}  {STATES.get(row['state'], _line(row['state']))}  {_line(row['text'])[:80]}")
            if row.get("reply") or row.get("why"):
                ctx.say(f"    {_line(row.get('reply') or row.get('why'))[:300]}  (context {_line(row['context_id'])})")
        else:
            state = (row.get("outcome") or {}).get("state") or row.get("status")
            text = str(row.get("view") or "").split("\n\n", 1)[-1].rsplit("\n[end of the message", 1)[0]
            ctx.say(f"{_line(row['id'])}  {_line(row['peer_id'])}  {_line('you answer it' if row.get('taken') and state == 'working' else state)}  {_line(text)[:120]}")
    return 0


def _ask(ctx, client, ns) -> int:
    from .sync_cmd import _visible

    peer, _, agent = ns.peer.partition("/")
    sent = client.request("POST", f"{BASE}/peers/{quote(peer, safe='')}/ask", {
        "text": " ".join(ns.text), "agent": agent, "context_id": ns.context})
    until = time.monotonic() + max(0.0, ns.wait)
    while True:
        row = next((row for row in client.get(f"{BASE}/sent")["sent"] if row["key"] == sent["key"]), None)
        if row is None or row["state"] not in OPEN or time.monotonic() >= until:
            break
        time.sleep(EVERY_S)
    if row is not None and row["state"] == "done":
        ctx.say("\n".join(_visible(piece) for piece in str(row["reply"]).splitlines()))
        ctx.err.write(f"{_line(row['peer'])} answered; go on with --context {_line(row['context_id'])}\n")
        return 0
    if row is None or row["state"] not in OPEN:
        ctx.err.write(f"no answer: {_line((row or {}).get('why') or 'the task is gone')}\n")
        return 1
    ctx.say(f"{_line(sent['key'])}  {_line(row['peer'])}  {STATES[row['state']]}")
    ctx.err.write("`nerva peers sent` shows the answer when it is there\n")
    return 0


def run(ns, ctx) -> int:
    action = getattr(ns, "action", None) or "list"
    client = ctx.client()
    if action in ("list", "sent", "inbox") and not getattr(ns, "json", False):
        return _rows(ctx, client, action)
    if action == "ask":
        return _ask(ctx, client, ns)
    ident = quote(str(getattr(ns, "peer_id", None) or getattr(ns, "task_id", None) or getattr(ns, "key", "")), safe="")
    if action in ("list", "sent", "inbox"):
        found = client.get(f"{BASE}/{'peers' if action == 'list' else action}")
    elif action == "add":
        found = client.request("POST", f"{BASE}/peers", {"peer_id": ns.peer_id, "name": ns.name})
        ctx.err.write("give this secret to the owner of the other hub; it is not shown again\n")
    elif action == "connect":
        secret = ctx.inp.readline().strip()
        if not secret:
            raise argparse.ArgumentTypeError("the shared secret (or the peer's token) is read from stdin")
        found = client.request("PUT", f"{BASE}/peers/{ident}/outbound", {
            "url": ns.url, "token": secret, "known_as": ns.known_as, "allow_lan": ns.lan})
    elif action == "callback":
        found = client.request("PUT", f"{BASE}/peers/{ident}/callback", {"url": ns.url, "allow_lan": ns.lan})
    elif action in ("approve", "refuse"):
        found = client.request("POST", f"{BASE}/inbox/{ident}/decide", {"approve": action == "approve"})
    elif action == "answer":
        found = client.request("POST", f"{BASE}/inbox/{ident}/answer", {"text": " ".join(ns.text)})
    elif action in ("take", "stop"):
        found = client.request("POST", f"{BASE}/inbox/{ident}/{action}", {})
    else:
        found = client.request("DELETE", f"{BASE}/{'sent' if action == 'cancel' else 'peers'}/{ident}")
    ctx.dump(found)
    return 0
