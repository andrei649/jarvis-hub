"""``nerva sessions list``, ``pinned``, ``stats`` and ``archive`` by filter (H438).

The hub judges the filter (``agents/core/session_filter.py``), the same one ``nerva sessions
prune`` takes, so what is listed for a filter is what a delete with it would review.
"""

from __future__ import annotations

import argparse
from typing import Any

from agents.core import session_words

from .client import HubError, HubUnavailable
from .session_history import display_text
from .session_prune import reviewed

ACTIONS = frozenset({"list", "pinned", "stats"})


def register(verbs: Any) -> None:
    for action, explanation in (("list", "list the conversations a filter means, the one used last first (owner)"),
                                ("pinned", "list the pinned conversations (owner)")):
        listed = verbs.add_parser(action, help=explanation, description=explanation[0].upper() + explanation[1:] + ".")
        session_words.add_arguments(listed)
        listed.add_argument("--limit", type=int, default=20, help="how many to show, 1..100 (default 20)")
        listed.add_argument("--offset", type=int, default=0, help="how many to pass over first")
        if action == "list":
            session_words.add_visitors(listed)
        listed.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    counted = verbs.add_parser(
        "stats", help="how many conversations there are, what they used, and what the automatic sweep does (owner)",
        description="Count the conversations a filter means (all of them without one), what they hold and used, the size "
                    "of the store, and what the automatic sweep is set to do.")
    session_words.add_arguments(counted)
    session_words.add_visitors(counted)
    counted.add_argument("--json", action="store_true", default=argparse.SUPPRESS)


def register_bulk_archive(archive: argparse.ArgumentParser) -> None:
    """``archive`` without an ID: the conversations a filter means, after a review."""
    session_words.add_arguments(archive, where=False)
    session_words.add_visitors(archive)
    archive.add_argument("--apply", dest="prune_apply", metavar="SHA256", help="archive the reviewed conversations")


def _list(ns: argparse.Namespace, ctx: Any) -> bool:
    if not 1 <= ns.limit <= 100 or ns.offset < 0:
        raise ValueError("--limit takes 1 to 100, --offset 0 or more.")
    pinned = ns.session_action == "pinned"
    found = ctx.client().post("/sessions/find", {
        **session_words.fields(ns), "limit": ns.limit, "offset": ns.offset,
        **({"pinned": True} if pinned else {}), **({"visitors": True} if getattr(ns, "visitors", False) else {})})
    if ns.json:
        ctx.dump(found)
        return True
    for row in found["chats"]:
        marks = [text for name, text in (("pinned", "pinned"), ("archived", "archived"), ("in_use", "open now"))
                 if row[name]]
        ctx.say(display_text(
            f"{row['session_id']}  {row['title'] or 'Untitled'}  (last used {(row['last_activity'] or 'unknown')[:16]}, "
            f"{row['turns']} message{'' if row['turns'] == 1 else 's'}, {row['source']}, {session_words.cost_line(row)}"
            + "".join(f", {mark}" for mark in marks) + ")"))
    if not found["chats"]:
        ctx.say("No conversation is pinned." if pinned and not found["filter"] else "No conversation matches.")
    if found["next_offset"] is not None:
        ctx.say(f"{found['total'] - found['next_offset']} more: repeat with --offset {found['next_offset']}")
    return True


def _stats(ns: argparse.Namespace, ctx: Any) -> bool:
    got = ctx.client().post("/sessions/stats", {**session_words.fields(ns),
                                                **({"visitors": True} if ns.visitors else {})})
    if ns.json:
        ctx.dump(got)
        return True
    for line in session_words.stats_lines(got):
        ctx.say(display_text(line))
    return True


def _archive(ns: argparse.Namespace, ctx: Any) -> bool:
    rule = session_words.fields(ns)
    if not rule:
        raise ValueError("Give a conversation id, or a filter such as --older-than DAYS.")
    ok, review = reviewed(ns, ctx, {**rule, "archived": "active", **({"visitors": True} if ns.visitors else {})},
                          "archived")
    if review is None:
        return ok
    client, done, failed = ctx.client(), [], []
    for row in review["chats"]:
        try:
            client.post(f"/sessions/{row['session_id']}/archive", {})
            done.append(row["session_id"])
        except HubUnavailable:
            raise
        except HubError as exc:
            failed.append({**row, "why": exc.reason})
    if ns.json:
        ctx.dump({"ok": not failed, "archived": done, "failed": [row["session_id"] for row in failed]})
        return not failed
    ctx.say(f"Archived {len(done)} conversation{'' if len(done) == 1 else 's'}. Bring one back with "
            "nerva sessions unarchive ID.")
    for row in failed:
        ctx.err.write(display_text(f"not archived: {row['session_id']}  {row.get('title') or 'Untitled'} "
                                   f"({row['why']})") + "\n")
    return not failed


def run(ns: argparse.Namespace, ctx: Any) -> int:
    from .nerva import EXIT_AUTH, EXIT_FAILED, EXIT_NO_HUB, EXIT_OK, EXIT_USAGE

    work = {"stats": _stats, "archive": _archive}.get(ns.session_action, _list)
    try:
        return EXIT_OK if work(ns, ctx) else EXIT_FAILED
    except HubUnavailable:
        ctx.err.write("The hub did not answer.\n")
        return EXIT_NO_HUB
    except HubError as exc:
        if exc.status in (401, 403):
            ctx.err.write("Only the owner can do this.\n")
            return EXIT_AUTH
        ctx.err.write({404: "This hub is older than this command; update it.\n",
                       405: "This hub is older than this command; update it.\n",
                       422: "The hub did not accept that filter; check its numbers, or update the hub.\n"}.get(
                           exc.status, "The hub refused the request.\n"))
        return EXIT_USAGE if exc.status == 422 else EXIT_FAILED
    except ValueError as exc:
        ctx.err.write(f"{exc}\n")
        return EXIT_USAGE
    except (KeyError, TypeError):
        ctx.err.write("The hub sent an answer this version does not understand.\n")
        return EXIT_FAILED
