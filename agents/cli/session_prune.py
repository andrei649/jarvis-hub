"""``nerva sessions prune`` and ``nerva sessions undelete`` (H141).

The hub decides what a selection means and what may be deleted; this module shows its
review, sends back exactly what was reviewed, and prints what happened to each chat.
H438: a rule is the filter every session verb shares (``session_words``). ``delete``
is the same review for one conversation, confirmed with ``--yes``.
"""

from __future__ import annotations

import argparse
import re
import uuid
from typing import Any

from agents.core import session_words
from agents.core.validation import is_valid_session_id

from . import owner_time
from .client import HubError, HubUnavailable
from .session_history import display_text

_SHA = re.compile(r"[0-9a-f]{64}\Z")
_SET = re.compile(r"[bc]-[0-9a-f]{16}\Z")
_WHY = {
    "in_use": "open now", "pinned": "pinned", "scheduled": "has a schedule or a running task",
    "not_found": "not found", "changed": "changed since the review", "session_busy": "busy with a turn",
    "backup_failed": "its backup could not be written", "recall_unavailable": "long-term recall did not answer",
    "store_unavailable": "the chat store did not answer", "unreadable": "it cannot be read",
    "files_left": "a saved file could not be removed",
    "other_version": "a different version of this chat is open; delete that one first, then bring this one back",
    "id_in_use": "another chat has its id now", "imported_again": "the same chat was imported again since",
    "parent_missing": "the chat it continues is gone", "copy_unreadable": "its kept copy cannot be read",
}


def register(verbs: Any) -> None:
    prune = verbs.add_parser(
        "prune", help="review and delete several conversations, with an undo (owner)",
        description="Name the conversations, or give a rule: the filter below. Without --apply "
                    "this only shows what would be deleted. --apply takes the SHA-256 from that review and deletes "
                    "exactly those conversations; if any of them changed since, nothing is deleted. Each one is "
                    "backed up first; bring them back with nerva sessions undelete.")
    prune.add_argument("session_ids", nargs="*", metavar="ID")
    session_words.add_arguments(prune)
    session_words.add_visitors(prune)
    prune.add_argument("--apply", dest="prune_apply", metavar="SHA256", help="delete the reviewed conversations")
    prune.add_argument("--json", action="store_true", default=argparse.SUPPRESS)

    delete = verbs.add_parser(
        "delete", help="review and delete one conversation, every part of it, with an undo (owner)",
        description="Show what goes, and with --yes delete it: the conversation with every part that continues it. "
                    "It is backed up first; bring it back with nerva sessions undelete.")
    delete.add_argument("session_ids", nargs=1, metavar="ID")
    delete.add_argument("--yes", action="store_true", help="delete it")
    delete.add_argument("--json", action="store_true", default=argparse.SUPPRESS)

    undelete = verbs.add_parser(
        "undelete", help="list deletes that can be undone, or undo one (owner)",
        description="Without SET, list the deletes the hub still keeps copies of, newest first. With SET, put its "
                    "conversations back under their own ids. With --erase, ask to erase the copies of SET instead: "
                    "an approval waits for you, and once you accept it that delete cannot be undone.")
    undelete.add_argument("set_id", nargs="?", metavar="SET")
    undelete.add_argument("--erase", dest="for_good", action="store_true", help="ask to erase the kept copies of SET for good")
    undelete.add_argument("--json", action="store_true", default=argparse.SUPPRESS)


def _name(row: dict) -> str:
    return f"{row['session_id']}  {row.get('title') or 'Untitled'}"


def _why(row: dict) -> str:
    return display_text(row.get("detail") or _WHY.get(row.get("reason"), row.get("reason")))


def _stopped(row: dict) -> str:
    """What a delete that did not finish did to one chat."""
    gone, parts = row["sessions"], row["parts"]
    if not gone:
        return f"not deleted: {_name(row)} ({_why(row)})\n"
    if gone == parts:
        return f"deleted, with something left: {_name(row)} ({_why(row)})\n"
    return (f"partly deleted: {_name(row)}, {gone} of {parts} parts ({_why(row)})\n"
            f"  To delete the rest, review it: nerva sessions prune {row['left']}\n")


def _plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


def _selection(ns: argparse.Namespace) -> dict:
    rule, visitors = session_words.fields(ns), getattr(ns, "visitors", False)
    if ns.session_ids:
        if rule or visitors or not all(map(is_valid_session_id, ns.session_ids)):
            raise ValueError("Give conversation ids or a rule, not both.")
        return {"session_ids": list(dict.fromkeys(ns.session_ids))}
    days = [rule[key] for key in ("older_than_days", "newer_than_days") if key in rule]
    if not rule.keys() - {"archived"} or not all(1 <= count <= 36500 for count in days):
        raise ValueError("Give conversation ids, or a filter such as --older-than DAYS (1..36500), --empty or --source.")
    return {**rule, **({"visitors": True} if visitors else {})}


def _again(ns: argparse.Namespace, sha: str) -> str:
    if ns.session_action == "delete":
        return f"nerva sessions delete {ns.session_ids[0]} --yes"
    return " ".join([f"nerva sessions {ns.session_action}", *getattr(ns, "session_ids", ()),
                     *session_words.again(session_words.fields(ns)),
                     *(["--visitors"] if getattr(ns, "visitors", False) else []), "--apply", sha])


def _show_review(ns: argparse.Namespace, ctx: Any, review: dict, done: str = "deleted") -> None:
    verb = {"deleted": "delete", "archived": "archive"}[done]
    for row in review["chats"]:
        marks = [mark for mark in ("pinned", "archived", "scheduled", "empty") if row.get(mark)]
        more = f", {row['sessions']} parts" if row["sessions"] > 1 else ""
        ctx.say(f"{_name(row)}  ({_plural(row['turns'], 'message')}{more}, last used {row['last_activity'] or 'unknown'}"
                f"{', ' + ', '.join(marks) if marks else ''})")
    for row in review["skipped"]:
        ctx.say(f"kept: {_name(row)} ({_why(row)})")
    if not review["chats"]:
        ctx.say(f"Nothing to {verb}.")
        return
    if review["more"]:
        ctx.say(f"{review['more']} more match; {verb} these first, then review again.")
    ctx.say(f"{_plural(len(review['chats']), 'conversation')} would be {done}. Nothing was {done} yet. To {verb} them:")
    ctx.say(f"  {_again(ns, review['review_sha256'])}")


def reviewed(ns: argparse.Namespace, ctx: Any, selection: dict, done: str) -> tuple[bool, dict | None]:
    """The review of one selection: ``(ok, None)`` when it was only shown, or is not the one
    ``--apply`` names; else ``(True, review)``, to be carried out."""
    if ns.prune_apply is not None and not _SHA.match(ns.prune_apply):
        raise ValueError("--apply takes the 64-character SHA-256 from the review.")
    review = ctx.client().post("/sessions/prune/review", selection)
    if ns.prune_apply is None:
        ctx.dump(review) if ns.json else _show_review(ns, ctx, review, done)
        return True, None
    if review["review_sha256"] != ns.prune_apply or not review["chats"]:
        ctx.err.write(f"The conversations are not the ones you reviewed. Nothing was {done}; review again.\n")
        return False, None
    return True, review


def _delete(ns: argparse.Namespace, ctx: Any) -> bool:
    review = ctx.client().post("/sessions/prune/review", _selection(ns))
    if not ns.yes:
        ctx.dump(review) if ns.json else _show_review(ns, ctx, review)
        return True
    if not review["chats"]:
        for row in review["skipped"]:
            ctx.err.write(f"not deleted: {_name(row)} ({_why(row)})\n")
        return False
    return _carry_out(ns, ctx, review)


def _prune(ns: argparse.Namespace, ctx: Any) -> bool:
    ok, review = reviewed(ns, ctx, _selection(ns), "deleted")
    return ok if review is None else _carry_out(ns, ctx, review)


def _carry_out(ns: argparse.Namespace, ctx: Any, review: dict) -> bool:
    client = ctx.client()
    result = client.post("/sessions/prune", {
        "chats": [{"session_id": row["session_id"], "revision": row["revision"]} for row in review["chats"]],
        "confirm": "DELETE", "request_id": str(uuid.uuid4())})
    if ns.json:
        ctx.dump(result)
        return result["ok"]
    ctx.say(f"Deleted {_plural(len(result['deleted']), 'conversation')}.")
    for row in result["failed"]:
        ctx.err.write(_stopped(row))
    if result["set_id"]:
        ctx.say(f"Undo: nerva sessions undelete {result['set_id']}  (until "
                f"{_plural(result['undo']['kept_until_newer_deletes'], 'newer delete')})")
    return result["ok"]


def _undelete(ns: argparse.Namespace, ctx: Any) -> bool:
    if ns.for_good and ns.set_id is None:
        raise ValueError("--erase needs the SET to erase.")
    client = ctx.client()
    if ns.set_id is None:
        found = client.get("/sessions/deleted")
        if ns.json:
            ctx.dump(found)
            return True
        if not found["sets"]:
            ctx.say("No deleted conversations are kept.")
        for row in found["sets"]:
            note = ("  back already" if row["back"] else "  a copy cannot be read" if not row["readable"]
                    else "  a different version is open" if row["other_version"] else "")
            ctx.say(f"{row['set_id']}  {owner_time.shown(row['deleted_at'])}  {_plural(row['conversations'], 'conversation')}: "
                    f"{', '.join(row['titles'])}{note}")
        return True
    if not _SET.match(ns.set_id):
        raise ValueError("SET is an id from nerva sessions undelete, such as b-0123456789abcdef.")
    if ns.for_good:
        asked = client.post(f"/sessions/deleted/{ns.set_id}/purge", {})
        if ns.json:
            ctx.dump(asked)
        else:
            ctx.say(f"Nothing is erased yet: approval {asked['pending']} waits for you. Accept it in the Decision "
                    f"Inbox or with nerva approvals accept {asked['pending']}, and this delete cannot be undone any more.")
        return True
    result = client.post(f"/sessions/deleted/{ns.set_id}/restore", {})
    if ns.json:
        ctx.dump(result)
        return result["ok"]
    for row in result["restored"]:
        lost = "; its long-term recall entries did not come back" if row["recall"] is None else ""
        kept = "; a part that is open in a different version was left as it is" if row["other_version"] else ""
        ctx.say(f"{'already here' if row['existing'] else 'back'}: {_name(row)}{kept}{lost}")
    for row in result["failed"]:
        ctx.err.write(f"not back: {row['session_id']} ({_why(row)})\n")
    return result["ok"]


def run(ns: argparse.Namespace, ctx: Any) -> int:
    from .nerva import EXIT_AUTH, EXIT_FAILED, EXIT_NO_HUB, EXIT_OK, EXIT_USAGE

    applying = (ns.session_action == "undelete" and ns.set_id or getattr(ns, "prune_apply", None)
                or getattr(ns, "yes", False))
    work = {"prune": _prune, "delete": _delete, "undelete": _undelete}[ns.session_action]
    try:
        return EXIT_OK if work(ns, ctx) else EXIT_FAILED
    except HubUnavailable:
        ctx.err.write("The hub did not answer." + (" The change may have been made; look at nerva sessions undelete "
                                                   "before trying again." if applying else "") + "\n")
        return EXIT_NO_HUB
    except HubError as exc:
        if exc.status in (401, 403):
            ctx.err.write("Only the owner can do this.\n")
            return EXIT_AUTH
        ctx.err.write({409: "A conversation changed after the review. Nothing was deleted; review again.\n",
                       404: "That delete is not kept any more.\n",
                       422: "The hub did not accept that filter; check its numbers, or update the hub.\n",
                       503: "The hub could not queue the approval or read its store. Nothing was changed.\n"}.get(exc.status, "The hub refused the request.\n"))
        return EXIT_FAILED
    except ValueError as exc:
        ctx.err.write(f"{exc}\n")
        return EXIT_USAGE
    except (KeyError, TypeError):
        ctx.err.write("The hub sent an answer this version does not understand.\n")
        return EXIT_FAILED
