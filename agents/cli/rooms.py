"""`nerva rooms` — remote room members (H658), copies of a room on another hub (H245), chats and conversations another hub
answers (H085), failover/fencing (H657), and a discussion of the room's agents (H656).

Online verbs over the same admin routes the HUD's Remote Members and Rooms panels use.
A bundle carries a one-time invitation code, so `join` reads it from stdin, never from argv.
"""
from __future__ import annotations

import argparse
import json
import uuid
from urllib.parse import quote

BASE = "/api/room-peers"
ROOMS_BASE = "/api/rooms"


def _tools(text: str) -> list[str]:
    return [t.strip() for t in str(text or "").split(",") if t.strip()]


def _read_json_input(raw_arg: str, ctx, label: str) -> dict:
    raw = (raw_arg or "").strip()
    if not raw:
        raw = ctx.inp.read().strip()
    if not raw:
        raise argparse.ArgumentTypeError(f"{label} JSON object required (--json or stdin)")
    try:
        parsed = json.loads(raw)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{label} must be valid JSON") from None
    if not isinstance(parsed, dict):
        raise argparse.ArgumentTypeError(f"{label} must be a JSON object")
    return parsed


def register_parser(verbs):
    rooms = verbs.add_parser("rooms", help="remote room members and room failover/fencing (admin)")
    ops = rooms.add_subparsers(dest="operation", required=True)
    ops.add_parser("status", help="this hub's key fingerprint, invitations, members and links")
    invite = ops.add_parser("invite", help="invite a member into a room (an approval card on this hub)")
    invite.add_argument("room_id")
    invite.add_argument("member_id")
    invite.add_argument("--tools", default="", help="comma-separated tools it may call")
    invite.add_argument("--allow", action="append", choices=("follow", "stand-in", "message", "read", "sessions"), default=[],
                        help="follow: its hub may keep a copy of the room; stand-in: and take the room over when this hub is gone; "
                             "message: write in the room and get answers; read: what is said in it from then on; sessions: hand conversations over to this hub")
    invite.add_argument("--url", required=True, help="this hub's address as the member hub reaches it")
    invite.add_argument("--status-only", action="store_true", help="it may read task status but not dispatch")
    invite.add_argument("--calls-per-hour", type=int, default=60)
    bundle = ops.add_parser("bundle", help="the one-time bundle of an approved invitation")
    bundle.add_argument("invite_id")
    policy = ops.add_parser("policy", help="change a member's tools (its grant must be re-issued)")
    policy.add_argument("membership_id")
    policy.add_argument("--tools", required=True)
    policy.add_argument("--calls-per-hour", type=int, default=60)
    revoke = ops.add_parser("revoke", help="revoke a member: refused from its next call")
    revoke.add_argument("membership_id")
    join = ops.add_parser("join", help="redeem a bundle read from stdin (on the member's hub)")
    join.add_argument("--label", default="")
    follow = ops.add_parser("follow", help="keep a copy of a link's room on this hub")
    follow.add_argument("link_id")
    follow.add_argument("--off", action="store_true", help="stop; the copy that is here stays")
    follow.add_argument("--wait-hours", type=float, default=None,
                        help="how long the hub that holds the room must be silent before this one may take it over by itself (24). "
                             "That hub stops writing in the room after the same time without this one")
    sync = ops.add_parser("sync", help="bring that copy up to date now, and settle which hub holds the room")
    sync.add_argument("link_id")
    say = ops.add_parser("say", help="write in the room behind a link; an agent there answers")
    say.add_argument("link_id")
    say.add_argument("text")
    say.add_argument("--id", default="", help="8 to 80 letters and digits: sent again with the same one, it is one message")
    read = ops.add_parser("read", help="what was said in the room behind a link, from the time this hub joined it")
    read.add_argument("link_id")
    read.add_argument("--after", type=int, default=0, help="only what came after this message")
    read.add_argument("--wait", type=float, default=0, help="seconds to wait for something new, 15 at most")
    chats = ops.add_parser("chats", help="let the hub behind a link answer chats of this hub's bot")
    chats.add_argument("link_id")
    chats.add_argument("chats", nargs="*", metavar="CHANNEL:CHAT", help="all of them, such as telegram:1000; none ends it")
    over = ops.add_parser("hand-over", help="let a conversation go on at the hub behind a link")
    over.add_argument("link_id")
    over.add_argument("session_id")
    back = ops.add_parser("take-back", help="go on here with a conversation that went to another hub")
    back.add_argument("session_id")
    back.add_argument("--alone", action="store_true", help="that hub does not answer: go on from what is here")
    ops.add_parser("conversations", help="the conversations that went to another hub or came from one")
    call = ops.add_parser("call", help="call a tool on the target hub through a link")
    call.add_argument("link_id")
    call.add_argument("tool")
    call.add_argument("--args", default="{}", help="JSON object of arguments")
    task = ops.add_parser("task", help="status of a task this member queued on the target hub")
    task.add_argument("link_id")
    task.add_argument("task_id", type=int)
    renew = ops.add_parser("renew", help="renew a link's grant")
    renew.add_argument("link_id")
    leave = ops.add_parser("leave", help="forget a link and its grant on this hub")
    leave.add_argument("link_id")

    # H657: room authority replication, failover promotion (epoch+1), and fencing demotion
    rep_state = ops.add_parser("replica-state", help="inspect authority epoch, role, cursor and lineage")
    rep_state.add_argument("room_id")
    log_page = ops.add_parser("log-page", help="export a verbatim hash-chained room log page")
    log_page.add_argument("room_id")
    log_page.add_argument("--after-seq", type=int, default=0)
    log_page.add_argument("--limit", type=int, default=100)
    replicate = ops.add_parser("replicate", help="ingest a verbatim room log page onto a replica")
    replicate.add_argument("room_id")
    replicate.add_argument("--json", dest="page_json", default="", help="log page JSON (or pass via stdin)")
    rename = ops.add_parser("rename", help="give a room another name")
    rename.add_argument("room_id")
    rename.add_argument("name")
    rename.add_argument("--description", default=None)
    delete = ops.add_parser("delete", help="delete a room from this hub: its own, or the copy it keeps")
    delete.add_argument("room_id")
    delete.add_argument("--confirm", action="store_true", help="delete it; without this only what would go is said")
    for verb, text in (("retry", "let an agent answer the last message once more"), ("stop", "end the answers being written now, and the discussion of the agents"),
                       ("show", "the room, and how the discussion of its agents stands")):
        ops.add_parser(verb, help=text).add_argument("room_id")
    discuss = ops.add_parser("discuss", help="let agents of the room discuss a topic; the hub leads it, also when you leave")
    discuss.add_argument("room_id")
    discuss.add_argument("topic")
    discuss.add_argument("--agents", default="", help="who speaks, in this order, comma-separated (the room's agents)")
    discuss.add_argument("--turns", type=int, default=8, help="how many turns in all, 2 to 24 (8)")
    discuss.add_argument("--minutes", type=int, default=10, help="how long at most, 1 to 60 (10)")
    promote = ops.add_parser("promote", help="promote this replica to authority at epoch+1")
    promote.add_argument("room_id")
    promote.add_argument("--epoch", type=int, default=None, help="the epoch you saw: refused when the room has moved on since")
    promote.add_argument("--force", action="store_true", help="go on from what is here although the copy is behind, or may only be a copy")
    promote.add_argument("--holder-off", action="store_true",
                         help="the hub that held the room is switched off; without this it is asked to let go, or waited for")
    promote.add_argument("--confirm", action="store_true", help="explicitly confirm authority claim")
    promote.add_argument("--host", default="", help="override host id recorded on the epoch claim")
    promote.add_argument("--reason", default="", help="lineage reason recorded on the claim")
    demote = ops.add_parser("demote", help="fence and demote an old host given a newer-epoch proof")
    demote.add_argument("room_id")
    demote.add_argument("--json", dest="proof_json", default="", help="fencing proof JSON (or pass via stdin)")
    return rooms


def _say_what_goes(state: dict) -> str:
    """What deleting this hub's room or copy takes away, from its replica state."""
    if state.get("authority_role") == "owner":
        goes = "this hub holds this room: its messages are deleted for good"
    else:
        goes = (f"this deletes the copy this hub keeps of a room that {state.get('authority_host') or 'another hub'} holds, "
                "with anything only this hub has of it. A link that follows the room copies it again")
    return f"nothing was deleted: {goes}. Add --confirm to delete it"


def run(ns: argparse.Namespace, ctx) -> int:
    op = ns.operation
    method, path, body = "GET", BASE, None
    if op == "invite":
        method, path = "POST", BASE + "/invitations"
        body = {
            "room_id": ns.room_id,
            "member_id": ns.member_id,
            "tools": _tools(ns.tools),
            "target_url": ns.url,
            "max_calls_per_hour": ns.calls_per_hour,
            "permissions": [*(["dispatch"] if _tools(ns.tools) and not ns.status_only else []),
                            *(["status"] if _tools(ns.tools) or ns.status_only else []),
                            *sorted({*(["follow"] if "stand-in" in ns.allow else []), *(word.replace("-", "_") for word in ns.allow)})],
        }
        if not body["permissions"]:
            raise argparse.ArgumentTypeError("say what it may do: --tools, --allow or --status-only")
        if ns.status_only:
            body["tools"] = []
    elif op == "bundle":
        method, path, body = "POST", f"{BASE}/invitations/{quote(ns.invite_id, safe='')}/bundle", {}
    elif op == "policy":
        method, path = "POST", f"{BASE}/members/{quote(ns.membership_id, safe='')}/policy"
        body = {"tools": _tools(ns.tools), "max_calls_per_hour": ns.calls_per_hour}
    elif op == "revoke":
        method, path = "DELETE", f"{BASE}/members/{quote(ns.membership_id, safe='')}"
    elif op == "join":
        text = ctx.inp.readline().strip()
        if not text:
            raise argparse.ArgumentTypeError("bundle required on stdin")
        method, path, body = "POST", BASE + "/links", {"bundle": text, "label": ns.label}
    elif op in ("call", "task"):
        method, path = "POST", f"{BASE}/links/{quote(ns.link_id, safe='')}/call"
        if op == "call":
            try:
                args = json.loads(ns.args)
            except ValueError:
                raise argparse.ArgumentTypeError("--args must be a JSON object") from None
            if not isinstance(args, dict):
                raise argparse.ArgumentTypeError("--args must be a JSON object")
            body = {"op": "dispatch", "tool": ns.tool, "args": args}
        else:
            body = {"op": "status", "task_id": ns.task_id}
    elif op == "follow":
        method, path, body = "PUT", f"{BASE}/links/{quote(ns.link_id, safe='')}/follow", {
            "on": not ns.off, **({"wait_seconds": round(ns.wait_hours * 3600)} if ns.wait_hours is not None else {})}
    elif op == "say":
        method, path = "POST", f"{BASE}/links/{quote(ns.link_id, safe='')}/messages"
        body = {"text": ns.text, "client_event_id": ns.id or uuid.uuid4().hex}
    elif op == "read":
        path = f"{BASE}/links/{quote(ns.link_id, safe='')}/messages?after={max(0, ns.after)}&wait={min(15.0, max(0.0, ns.wait))}"
    elif op == "chats":
        listed = [dict(zip(("channel", "chat"), text.partition(":")[::2], strict=True)) for text in ns.chats]
        method, path, body = "PUT", f"{BASE}/links/{quote(ns.link_id, safe='')}/chats", {"chats": listed}
    elif op == "hand-over":
        method, path, body = "POST", f"{BASE}/conversations", {"session_id": ns.session_id, "link_id": ns.link_id}
    elif op == "take-back":
        method, path, body = "POST", f"{BASE}/conversations/{quote(ns.session_id, safe='')}/back", {"alone": ns.alone}
    elif op == "conversations":
        path = f"{BASE}/conversations"
    elif op == "sync":
        method, path, body = "POST", f"{BASE}/links/{quote(ns.link_id, safe='')}/sync", {}
    elif op == "renew":
        method, path, body = "POST", f"{BASE}/links/{quote(ns.link_id, safe='')}/renew", {}
    elif op == "leave":
        method, path = "DELETE", f"{BASE}/links/{quote(ns.link_id, safe='')}"
    elif op == "replica-state":
        rid = quote(ns.room_id, safe="")
        method, path = "GET", f"{ROOMS_BASE}/{rid}/replica-state"
    elif op == "log-page":
        rid = quote(ns.room_id, safe="")
        method = "GET"
        path = f"{ROOMS_BASE}/{rid}/log-page?after_seq={max(0, int(ns.after_seq))}&limit={max(1, int(ns.limit))}"
    elif op == "replicate":
        rid = quote(ns.room_id, safe="")
        page = _read_json_input(ns.page_json, ctx, "log page")
        method, path, body = "POST", f"{ROOMS_BASE}/{rid}/replicate", {"page": page}
    elif op == "promote":
        rid = quote(ns.room_id, safe="")
        method, path = "POST", f"{ROOMS_BASE}/{rid}/promote"
        body = {"confirm": bool(ns.confirm), "new_host": ns.host, "reason": ns.reason, "force": ns.force, "holder_off": ns.holder_off,
                **({"expected_epoch": ns.epoch} if ns.epoch is not None else {})}
    elif op == "rename":
        method, path = "PATCH", f"{ROOMS_BASE}/{quote(ns.room_id, safe='')}"
        body = {"name": ns.name, **({"description": ns.description} if ns.description is not None else {})}
    elif op == "delete":
        path = f"{ROOMS_BASE}/{quote(ns.room_id, safe='')}"
        if not ns.confirm:
            print(_say_what_goes(ctx.client().request("GET", f"{path}/replica-state", None)), file=ctx.err)
            return 2
        method = "DELETE"
    elif op == "show":
        path = f"{ROOMS_BASE}/{quote(ns.room_id, safe='')}"
    elif op == "discuss":
        method, path = "POST", f"{ROOMS_BASE}/{quote(ns.room_id, safe='')}/discussions"
        body = {"topic": ns.topic, "agents": _tools(ns.agents) or None, "max_turns": ns.turns, "max_seconds": ns.minutes * 60}
    elif op in ("retry", "stop"):
        method, path, body = "POST", f"{ROOMS_BASE}/{quote(ns.room_id, safe='')}/{op}", {}
    elif op == "demote":
        rid = quote(ns.room_id, safe="")
        proof = _read_json_input(ns.proof_json, ctx, "fencing proof")
        method, path, body = "POST", f"{ROOMS_BASE}/{rid}/demote", {"proof": proof}
    elif op != "status":
        raise argparse.ArgumentTypeError("unknown rooms operation")
    # The hub that holds a room is given half a minute to let go of it.
    ctx.dump(ctx.client().request(method, path, body, **({"timeout": 90.0} if op == "promote" else {})))
    return 0
