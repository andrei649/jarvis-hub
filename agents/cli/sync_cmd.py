"""`nerva sync` — H040 end-to-end encrypted cross-device configuration & skills sync.

H345: the skills other hubs offer this one (`offers`, `review`, `approve`, `reject`,
`reconsider`) and an organisation's skill mirror (`org-join`, `org-leave`, `skill --org`).
"""

from __future__ import annotations

import argparse
import json
from urllib.parse import quote

BASE = "/api/sync"


def register_parser(verbs):
    sync = verbs.add_parser("sync", help="E2E encrypted config & skills sync between your devices")
    ops = sync.add_subparsers(dest="operation", required=True)
    ops.add_parser("status", help="device label, encryption backend, skill policies, and peer hubs")

    push = ops.add_parser("push", help="collect config & enabled skills, encrypt, and ship")
    push.add_argument("--no-config", action="store_true", help="omit declared settings")
    push.add_argument("--no-skills", action="store_true", help="omit user skills")

    pull = ops.add_parser("pull", help="receive encrypted candidates for review; no automatic import")
    pull.add_argument("--manifest-json", default="", help="optional explicit encrypted manifest JSON")

    ops.add_parser("now", help="stage incoming candidates for review, then push local config and skills")

    label = ops.add_parser("label", help="set human-readable label for this device")
    label.add_argument("device_label")

    skill = ops.add_parser("skill", help="enable or disable cross-device sync for one skill")
    skill.add_argument("skill_name")
    skill_group = skill.add_mutually_exclusive_group(required=True)
    skill_group.add_argument("--enable", action="store_true")
    skill_group.add_argument("--disable", action="store_true")
    skill.add_argument("--org", action="store_true", help="share it with the organisation instead of your devices")

    used = ops.add_parser("used", help="also send the skills used on this hub, without naming each one")
    used.add_argument("answer", choices=("on", "off"))

    p_add = ops.add_parser("peer-add", help="register an owner peer hub URL for ciphertext sync")
    p_add.add_argument("peer_id")
    p_add.add_argument("url")
    p_add.add_argument("--label", default="")
    p_add.add_argument("--token", action="store_true", help="ask for that hub's user token (never on the command line)")

    p_rm = ops.add_parser("peer-rm", help="remove an owner peer hub from cross-device sync")
    p_rm.add_argument("peer_id")

    offers = ops.add_parser("offers", help="skills other hubs offered this one, and what was decided")
    offers.add_argument("--json", action="store_true")
    review = ops.add_parser("review", help="read an offered skill whole: its files, what it asks for, what it replaces")
    review.add_argument("offer_id")
    review.add_argument("--json", action="store_true")
    approve = ops.add_parser("approve", help="install an offered skill after reading it")
    approve.add_argument("offer_id")
    approve.add_argument("--address", default="", help="the address you read with `review` (needed without a terminal)")
    approve.add_argument("--replace", action="store_true", help="replace the installed skill of that folder; a copy is kept")
    for name, about in (("reject", "refuse an offered skill; it is not offered again"),
                        ("reconsider", "forget a decision, so that the next pull may offer the skill again")):
        ops.add_parser(name, help=about).add_argument("offer_id")

    join = ops.add_parser("org-join", help="use an organisation's skill mirror; asks for its key")
    join.add_argument("name")
    join.add_argument("--author", required=True, help="the name your skills carry there")
    where = join.add_mutually_exclusive_group(required=True)
    where.add_argument("--folder", default="", help="a folder every member can reach")
    where.add_argument("--url", default="", help="the hub that holds the mirror")
    join.add_argument("--token", action="store_true", help="ask for that hub's user token too")
    ops.add_parser("org-leave", help="stop using the organisation's mirror and forget its key")
    return sync


def _visible(text: object) -> str:
    """A sender's text on a terminal: nothing cut, and what does not show is spelled out."""
    from agents.core.security.quarantine import unseen_characters

    shown = str(text if text is not None else "").replace("\r\n", "\n")
    return shown.translate({ord(ch): f"<U+{ord(ch):04X}>" for ch in unseen_characters(shown)})


def _line(text: object) -> str:
    return " ".join(_visible(text).split())


def _origin(offer: dict) -> str:
    return offer.get("label") or f"from your device {_line(offer.get('source_label') or offer.get('source'))}"


def _show_review(out, offer: dict, *, sender: bool = True) -> None:
    asks = offer.get("asks_for") or {}
    where = _origin(offer) if sender else f"from {offer.get('source_label')}"
    out.write(f"{_line(offer.get('name'))} {_line(offer.get('version'))} - {_line(where)}\n")
    out.write(f"  {_line(offer.get('description'))}\n")
    out.write(f"  address: {offer.get('address')}\n")
    said = " (as the sender states it)" if sender else ""
    if sender:
        out.write(f"  licence{said}: {_line(offer.get('license')) or 'none stated'}\n")
    for key, value in (offer.get("provenance") or {}).items():
        if value:
            out.write(f"  {_line(key).replace('_', ' ') if not sender else _line(key)}{said}: {_line(value)}\n")
    out.write(f"  runs code on this hub: {'yes' if asks.get('runs_code') else 'no'}\n")
    for key in ("agents", "commands", "requires", "apps", "settings"):
        if asks.get(key):
            out.write(f"  {key}: {_line(', '.join(map(str, asks[key])))}\n")
    changes = offer.get("changes") or {}
    for key in ("added", "changed", "removed"):
        for name in changes.get(key) or []:
            out.write(f"  {key}: {_line(name)}\n")
    for warning in (*(offer.get("warnings") or []), *(offer.get("notes") or [])):
        out.write(f"  warning: {_line(warning)}\n")
    scan = offer.get("scan") or {}
    out.write(f"  package check: {_line(scan.get('verdict')) or 'no answer'}\n")
    for finding in scan.get("findings") or []:
        out.write(f"    {_line(finding.get('severity'))}: {_line(finding.get('path'))}:{finding.get('line')} "
                  f"{_line(finding.get('message'))}\n")
    if scan.get("more"):
        out.write(f"    and {scan['more']} more findings\n")
    for finding in offer.get("code_warnings") or []:
        out.write(f"  warning in the code: {_line(json.dumps(finding, ensure_ascii=False, default=str))}\n")
    for item in offer.get("files") or []:
        out.write(f"\n--- {_line(item.get('path'))} ({item.get('size')} bytes, sha256 {item.get('sha256')})\n")
        text = item.get("text")
        out.write("(not text)\n" if text is None else _visible(text) + ("" if str(text).endswith("\n") else "\n"))


def _approve(ns: argparse.Namespace, ctx) -> int:
    from .nerva import EXIT_FAILED, EXIT_OK, EXIT_USAGE
    from .skill_sources import _ask

    path = f"{BASE}/offers/{quote(ns.offer_id, safe='')}"
    offer = ctx.client().get(path)
    if offer.get("blocked"):
        ctx.err.write(f"cannot install it: {_line((offer.get('warnings') or ['refused'])[0])}\n")
        return EXIT_FAILED
    if offer.get("local") and not ns.replace:
        ctx.err.write(f"{_line(offer.get('folder'))} is already installed: add --replace to put this one in its place "
                      "(a copy of the old one is kept)\n")
        return EXIT_USAGE
    if ns.address:
        if ns.address != offer.get("address"):
            ctx.err.write("that is not the address of this offer now: read it again with `nerva sync review`\n")
            return EXIT_FAILED
    else:
        _show_review(ctx.err, offer)
        if not _ask(ctx, "\nInstall exactly this skill and switch it on? [y/N] ",
                    "not a terminal: read it with `nerva sync review`, then approve with --address <its address>"):
            ctx.err.write("nothing was installed\n")
            return EXIT_USAGE
    reply = ctx.client().request("POST", path, {"decision": "approve", "address": offer["address"],
                                                "replace": offer.get("local") or ""})
    ctx.dump(reply)
    return EXIT_OK if reply.get("ok") else EXIT_FAILED


def _offer_op(ns: argparse.Namespace, ctx) -> int:
    if ns.operation == "approve":
        return _approve(ns, ctx)
    client = ctx.client()
    if ns.operation == "offers":
        found = client.get(f"{BASE}/offers")
        if ns.json:
            ctx.dump(found)
            return 0
        rows = found.get("offers") or []
        for row in rows:
            ctx.say(f"{row['id']}  {_line(row['state']):9}  {_line(row['folder'])}  {_line(_origin(row))}")
        ctx.say("read one with `nerva sync review ID`" if rows else "no skill was offered to this hub")
        return 0
    path = f"{BASE}/offers/{quote(ns.offer_id, safe='')}"
    if ns.operation == "review":
        offer = client.get(path)
        ctx.dump(offer) if ns.json else _show_review(ctx.out, offer)
        return 0
    row = next((r for r in client.get(f"{BASE}/offers").get("offers") or [] if r.get("id") == ns.offer_id), None)
    if row is None:
        raise argparse.ArgumentTypeError("there is no such offer on this hub")
    ctx.dump(client.request("POST", path, {"decision": ns.operation, "address": row["address"]}))
    return 0


def run(ns: argparse.Namespace, ctx) -> int:
    from .mcp_manage import _read_secret

    op = ns.operation
    if op in ("offers", "review", "approve", "reject", "reconsider"):
        return _offer_op(ns, ctx)
    method, path, body = "GET", BASE, None
    if op == "push":
        method, path = "POST", f"{BASE}/push"
        body = {
            "sync_device_state": True,
            "include_config": not bool(ns.no_config),
            "include_skills": not bool(ns.no_skills),
        }
    elif op == "pull":
        method, path = "POST", f"{BASE}/pull"
        manifest = {}
        raw = (ns.manifest_json or "").strip()
        if raw:
            try:
                manifest = json.loads(raw)
            except ValueError:
                raise argparse.ArgumentTypeError("--manifest-json must be valid JSON") from None
            if not isinstance(manifest, dict):
                raise argparse.ArgumentTypeError("--manifest-json must be a JSON object")
        body = {"apply_device_state": True, "manifest": manifest}
    elif op == "now":
        method, path, body = "POST", f"{BASE}/now", {}
    elif op == "label":
        method, path, body = "PUT", f"{BASE}/device", {"label": ns.device_label}
    elif op == "skill":
        slug = quote(ns.skill_name, safe="")
        method, path, body = "PUT", f"{BASE}/{'org/' if ns.org else ''}skills/{slug}", {"enabled": bool(ns.enable)}
    elif op == "used":
        method, path, body = "PUT", f"{BASE}/used-skills", {"enabled": ns.answer == "on"}
    elif op == "peer-add":
        method, path = "POST", f"{BASE}/peers"
        body = {"peer_id": ns.peer_id, "url": ns.url, "label": ns.label}
        if ns.token:
            body["token"] = _read_secret(ctx, f"user token of {ns.peer_id}")
    elif op == "peer-rm":
        pid = quote(ns.peer_id, safe="")
        method, path = "DELETE", f"{BASE}/peers/{pid}"
    elif op == "org-join":
        method, path = "PUT", f"{BASE}/org"
        body = {"name": ns.name, "author": ns.author, "folder": ns.folder, "url": ns.url,
                "key": _read_secret(ctx, "the organisation's key")}
        if ns.token:
            body["token"] = _read_secret(ctx, "user token of the mirror's hub")
    elif op == "org-leave":
        method, path = "DELETE", f"{BASE}/org"
    elif op != "status":
        raise argparse.ArgumentTypeError("unknown sync operation")

    ctx.dump(ctx.client().request(method, path, body))
    return 0
