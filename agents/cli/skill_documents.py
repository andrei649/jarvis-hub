"""H619: ``nerva skills document``: a skill out of a document, for the agents you name.

``make`` sends one file to the running hub, prints the whole skill it would become (and a diff,
when an earlier version is installed) and asks before it is installed; ``list`` shows the ones
that are here; ``withdraw`` takes one out of use (``agents/core/routers/skill_documents.py``)."""

from __future__ import annotations

import argparse
import base64
from collections.abc import Mapping
from pathlib import Path
from urllib.parse import quote

BASE = "/api/skill-documents"
MAX_BYTES = 8 * 1024 * 1024


def register(skills_verbs) -> None:
    document = skills_verbs.add_parser(
        "document", help="make a skill from a document, for the agents you name; take one out of use (admin)")
    verbs = document.add_subparsers(dest="document_action", required=True, metavar="action")
    make = verbs.add_parser("make", help="show the skill a file would become, and install it when you say yes")
    make.add_argument("file", help="the document: .md, .txt, .pdf, .docx, .pptx, .xlsx or .csv")
    make.add_argument("--agent", action="append", required=True, metavar="NAME",
                      help="an agent the skill is for; repeat it for more. No other agent is shown the skill")
    make.add_argument("--title", help="also the name of its folder; one title is one skill (default: the document's own)")
    make.add_argument("--description", help="when the agent should use it")
    make.add_argument("--step", action="append", metavar="TEXT",
                      help="one step; repeat it in order (default: the document's own numbered list)")
    make.add_argument("--address", default="", help="install without a question: the address of the skill you read")
    make.add_argument("--replace", action="store_true", help="with --address: replace the installed version; a copy is kept")
    listing = verbs.add_parser("list", help="the skills made from documents, and whether they are in use")
    listing.add_argument("--json", action="store_true")
    withdraw = verbs.add_parser("withdraw", help="stop using one, in every conversation; its files stay for review")
    withdraw.add_argument("folder", help="its folder, as `list` shows it")


def run(ns: argparse.Namespace, ctx) -> int:
    from .nerva import EXIT_FAILED, EXIT_OK
    from .sync_cmd import _line

    if ns.document_action == "make":
        return _make(ns, ctx)
    if ns.document_action == "withdraw":
        reply = ctx.client().request("POST", f"{BASE}/skills/{quote(ns.folder, safe='')}/withdraw", {})
        if not isinstance(reply, Mapping) or not reply.get("ok"):
            ctx.err.write("unexpected reply from the hub\n")
            return EXIT_FAILED
        ctx.say(f"{_line(reply.get('folder'))} is out of use in every conversation; its files wait under Pending Skills"
                if not reply.get("already") else f"{_line(reply.get('folder'))} was out of use already")
        if reply.get("other_hubs"):
            ctx.say("your other hubs hear of it with the next `nerva sync push` here and `nerva sync pull` there")
        if not reply.get("recorded"):
            ctx.say("the skill ledger could not record this, so its history does not show it")
        return EXIT_OK
    reply = ctx.client().get(BASE)
    if ns.json:
        ctx.dump(reply)
        return EXIT_OK
    for row in reply.get("skills") or []:
        state = "in use" if row.get("in_use") else "not in use: it waits for your review"
        ctx.say(f"{_line(row.get('folder'))}  {_line(row.get('version'))}  from {_line(row['document']['name'])}, for "
                f"{_line(', '.join(row.get('agents') or []))}: {state}")
    for row in reply.get("waiting") or []:
        ctx.say(f"{_line(row.get('folder'))}  not installed: a draft from {_line(row.get('source_label'))} waits for you")
    if not reply.get("skills") and not reply.get("waiting"):
        ctx.say("no skill was made from a document yet: nerva skills document make FILE --agent NAME")
    return EXIT_OK


def _make(ns: argparse.Namespace, ctx) -> int:
    from .nerva import EXIT_FAILED, EXIT_OK, EXIT_USAGE
    from .skill_sources import _ask
    from .sync_cmd import _line, _show_review, _visible

    file = Path(ns.file).expanduser()
    try:
        too_large = file.stat().st_size > MAX_BYTES
        data = b"" if too_large else file.read_bytes()
    except OSError as exc:
        ctx.err.write(f"{_line(ns.file)} could not be read: {exc.strerror or type(exc).__name__}\n")
        return EXIT_USAGE
    if too_large:
        ctx.err.write(f"{_line(ns.file)} is larger than {MAX_BYTES // 2**20} MB\n")
        return EXIT_USAGE
    body = {"filename": file.name, "data": base64.b64encode(data).decode("ascii"), "agents": ns.agent}
    body.update({key: value for key, value in (("title", ns.title), ("description", ns.description), ("steps", ns.step))
                 if value is not None})
    offer = ctx.client().request("POST", BASE, body)
    if offer.get("status") == "already_here":
        ctx.say(f"{_line(offer.get('folder'))}: {_line(offer.get('message'))}")
        return EXIT_OK if offer.get("in_use") else EXIT_FAILED
    if offer.get("blocked"):
        ctx.err.write(f"cannot install it: {_line((offer.get('warnings') or ['refused'])[0])}\n")
        return EXIT_FAILED
    if ns.address:
        if ns.address != offer.get("address"):
            ctx.err.write("that is not the address of this skill now: the document, your words or the installed version "
                          "changed. Read it again without --address\n")
            return EXIT_FAILED
        if offer.get("local") and not ns.replace:
            ctx.err.write(f"{_line(offer.get('folder'))} is already installed: add --replace to put this version in its "
                          "place (a copy of the old one is kept)\n")
            return EXIT_USAGE
    else:
        _show_review(ctx.err, offer, sender=False)
        for change in offer.get("diffs") or []:
            ctx.err.write(f"\n=== what changes in {_line(change.get('path'))}\n{_visible(change.get('diff'))}")
        question = "Replace the installed version with exactly this skill?" if offer.get("local") else (
            "Install exactly this skill and switch it on?")
        if not _ask(ctx, f"\n{question} [y/N] ", "\nnothing is installed. Not a terminal: once you have read it, add "
                    f"--address {offer.get('address')}{' --replace' if offer.get('local') else ''}"):
            ctx.err.write("nothing was installed\n")
            return EXIT_USAGE
    reply = ctx.client().request("POST", f"{BASE}/{quote(str(offer['id']), safe='')}", {
        "decision": "approve", "address": offer["address"], "replace": offer.get("local") or ""})
    if not reply.get("ok") or not reply.get("active"):
        ctx.err.write(f"{_line(reply.get('message') or 'it is not in use')}\n")
        return EXIT_FAILED
    ctx.say(f"{_line(reply.get('installed'))} is in use for {_line(', '.join(ns.agent))}")
    if reply.get("kept_copy"):
        ctx.say(f"the old version is kept in {_line(reply['kept_copy'])}")
    return EXIT_OK
