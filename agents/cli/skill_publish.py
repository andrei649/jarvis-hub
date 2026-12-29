"""H352 — ``nerva skills publish | published | publish-target``: a skill of the catalog on GitHub.

``publish NAME --to owner/repo`` asks to open a pull request with the approved catalog
package of a skill, and says what is in it; ``published`` lists the pull requests and what
became of them, checks one, or takes one back; ``publish-target`` keeps the repositories
that may be published to. Whatever would change something on GitHub waits as an approval
card, so none of these commands sends it itself (``agents/core/skills/remote_publish.py``).
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Mapping
from typing import Any
from urllib.parse import quote

PUBLISHING = "/api/skills/publishing"
VERBS = ("publish", "published", "publish-target")
#: Opening one request at GitHub can take this long to answer a check.
_WAIT = 120.0


def register(skills_verbs) -> None:
    publish = skills_verbs.add_parser(
        "publish", help="ask to publish an approved catalog skill to a GitHub repository by pull request (an "
                        "approval card; admin)")
    publish.add_argument("name", help="the skill's name in the catalog")
    publish.add_argument("--to", required=True, metavar="OWNER/REPO", help="one of your publish targets")
    publish.add_argument("--json", action="store_true")
    published = skills_verbs.add_parser(
        "published", help="the pull requests your skills went out with, and what their repositories decided (admin)")
    one = published.add_mutually_exclusive_group()
    one.add_argument("--check", metavar="ID", help="ask GitHub now what became of this one")
    one.add_argument("--take-back", metavar="ID", help="ask to close it while it is open, or to return the folder to "
                                                       "what it was once it is merged (an approval card)")
    published.add_argument("--json", action="store_true")
    target = skills_verbs.add_parser(
        "publish-target", help="the GitHub repositories skills may be published to (admin)")
    verbs = target.add_subparsers(dest="target_action", required=True, metavar="action")
    verbs.add_parser("list", help="your publish targets").add_argument("--json", action="store_true")
    add = verbs.add_parser("add", help="ask to allow one repository (an approval card)")
    add.add_argument("repo", help="owner/repo on GitHub")
    add.add_argument("--base", default="main", help="the branch pull requests go to (default main)")
    add.add_argument("--path", default="skills", help="the folder that holds one folder per skill (default skills)")
    add.add_argument("--key-name", default="github_token",
                     help="the stored key to use: github_token (default) or github_token_<something>")
    add.add_argument("--json", action="store_true")
    remove = verbs.add_parser("remove", help="stop publishing there (at once; open pull requests stay)")
    remove.add_argument("repo", help="owner/repo, or the target id")
    remove.add_argument("--json", action="store_true")


def _plain(text: Any, width: int = 200) -> str:
    from .nerva import _plain as plain

    return plain(text, width)


def _ident(raw: str) -> str | None:
    from .skill_sources import _tap_ident

    return _tap_ident(raw)          # the same owner--repo id as a tap


def run(ns: argparse.Namespace, ctx) -> int:
    from .client import HubError
    from .nerva import EXIT_FAILED, EXIT_USAGE

    if ns.action == "publish":
        ident, work = _ident(ns.to), _publish
    elif ns.action == "published":
        ident, work = "-", _published
    else:
        ident, work = "-" if ns.target_action == "list" else _ident(ns.repo), _target
    if ident is None:
        ctx.err.write("give the repository as owner/repo\n")
        return EXIT_USAGE
    try:
        reply = work(ns, ctx, ident)
    except HubError as exc:
        if not exc.code and not exc.message:
            raise
        ctx.err.write(f"{_plain(exc.message or exc.reason, 400)}\n")
        return EXIT_FAILED
    if not isinstance(reply, Mapping):
        ctx.err.write("unexpected reply from the hub\n")
        return EXIT_FAILED
    if ns.json:
        ctx.out.write(json.dumps(reply, indent=2, ensure_ascii=True, default=str) + "\n")
        return _done(reply)
    return _say(ns, ctx, reply)


def _done(reply: Mapping) -> int:
    from .nerva import EXIT_FAILED, EXIT_OK

    return EXIT_OK if reply.get("ok") is True or "targets" in reply else EXIT_FAILED


def _publish(ns, ctx, ident: str) -> Any:
    client = ctx.client()
    versions = client.get(f"/api/skills/marketplace/{quote(ns.name, safe='')}/versions")
    current = versions.get("current") if isinstance(versions, Mapping) else None
    revision = current.get("revision") if isinstance(current, Mapping) else None
    if not isinstance(revision, str):
        return None
    return client.post(f"{PUBLISHING}/publish", {"name": ns.name, "target": ident, "expected_revision": revision})


def _published(ns, ctx, _ident: str) -> Any:
    if ns.check:
        return ctx.client().post(f"{PUBLISHING}/{quote(ns.check, safe='')}/refresh", {}, timeout=_WAIT)
    if ns.take_back:
        return ctx.client().post(f"{PUBLISHING}/{quote(ns.take_back, safe='')}/rollback", {})
    return ctx.client().get(PUBLISHING)


def _target(ns, ctx, ident: str) -> Any:
    if ns.target_action == "add":
        return ctx.client().post(f"{PUBLISHING}/targets", {"repo": ns.repo, "base": ns.base, "path": ns.path,
                                                           "key_name": ns.key_name})
    if ns.target_action == "remove":
        return ctx.client().request("DELETE", f"{PUBLISHING}/targets/{quote(ident, safe='')}")
    return ctx.client().get(PUBLISHING)


def _rows(value: Any) -> list[Mapping]:
    return [row for row in value if isinstance(row, Mapping)] if isinstance(value, list) else []


def _say(ns, ctx, reply: Mapping) -> int:
    from .nerva import EXIT_FAILED

    if reply.get("status") == "pending_approval":
        ctx.say(f"approval pending #{_plain(reply.get('task_id'), 20)}: nothing is sent before you accept it "
                "(`nerva approvals list`)")
        _say_card(ctx, reply.get("card"))
        return _done(reply)
    if reply.get("removed"):
        ctx.say(f"removed {_plain(reply.get('removed'), 210)}; pull requests that were opened there stay")
        return _done(reply)
    if isinstance(reply.get("publication"), Mapping):
        _say_publication(ctx, reply["publication"])
        return _done(reply)
    if "targets" not in reply or "publications" not in reply:
        ctx.err.write("unexpected reply from the hub\n")
        return EXIT_FAILED
    if ns.action == "published":
        for row in _rows(reply["publications"]):
            _say_publication(ctx, row)
        if not reply["publications"]:
            ctx.say("nothing published yet: nerva skills publish NAME --to owner/repo")
        return _done(reply)
    for row in _rows(reply["targets"]):
        ctx.say(f"  {_plain(row.get('repo'), 201)} ({_plain(row.get('base'), 100)}), folder {_plain(row.get('path'), 256)}, "
                f"key {_plain(row.get('key_name'), 64)}: {_plain(row.get('status'), 20)}")
    if not reply["targets"]:
        ctx.say("no publish target yet: nerva skills publish-target add owner/repo")
    return _done(reply)


def _say_card(ctx, card: Any) -> None:
    if not isinstance(card, Mapping):
        return
    for key, label in (("repository", "repository"), ("base_branch", "into"), ("folder", "folder"),
                       ("licence", "licence"), ("from", "from"), ("returns_to", "returns to"), ("check", "package check")):
        if card.get(key):
            ctx.say(f"  {label}: {_plain(card[key], 300)}")
    for key, label in (("files", "file"), ("removes", "removes"), ("left_out", "stays here")):
        for item in card.get(key) or []:
            ctx.say(f"  {label}: {_plain(item, 400)}")
    if card.get("effect"):
        ctx.say(f"  {_plain(card['effect'], 400)}")


_STATES = {"requested": "waits for your decision", "sending": "is being opened", "open": "waits for their review",
           "merged": "accepted: merged", "closed": "rejected: closed without merging",
           "withdrawn": "closed by you", "failed": "not opened",
           "unconfirmed": "not known whether it was opened; check it", "declined": "you did not approve it"}


def _say_publication(ctx, row: Mapping) -> None:
    what = "take back " if row.get("action") == "rollback" else ""
    state = "withdrawn" if row.get("decision") == "withdrawn" else str(row.get("state"))
    ctx.say(f"  {_plain(row.get('id'), 20)} {what}{_plain(row.get('name'), 80)} {_plain(row.get('version'), 40)} -> "
            f"{_plain(row.get('repo'), 201)}: {_STATES.get(state, _plain(state, 20))}")
    if row.get("url"):
        ctx.say(f"      {_plain(row.get('url'), 300)}")
    if row.get("changed_there"):
        ctx.say("      its branch was changed there after it was published")
    if row.get("reason_text"):
        ctx.say(f"      {_plain(row.get('reason_text'), 400)}")
