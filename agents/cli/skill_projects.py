"""H343: ``nerva skills project``: the skills a project carries, and whether you trust it.

``list`` shows the trusted projects and those with skills a session worked in; ``show`` one
project's skills or, with ``--skill``, every file of one; ``trust`` and ``untrust`` decide for
the whole project; ``approve`` approves one skill's exact files as ``show --skill`` printed
them. All of it is asked of the running hub (``agents/core/routers/skill_projects.py``)."""

from __future__ import annotations

import argparse
import os
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlencode

BASE = "/api/skill-projects"


def register(skills_verbs) -> None:
    project = skills_verbs.add_parser(
        "project", help="the skills a project carries (.nerva/skills, .hermes/skills, .agents/skills), used "
                        "in its sessions once you trust it (admin)")
    verbs = project.add_subparsers(dest="project_action", required=True, metavar="action")
    verbs.add_parser("list", help="trusted projects, and those with skills that wait for your decision").add_argument(
        "--json", action="store_true")
    where = "the project's folder (default: the current one)"
    for verb, text in (("show", "one project's skills, each with what the package check found"),
                       ("trust", "use this project's skills in the sessions that work in it"),
                       ("untrust", "stop using them, and take back the approvals of its skills")):
        parser = verbs.add_parser(verb, help=text)
        parser.add_argument("root", nargs="?", default=".", help=where)
        if verb == "show":
            parser.add_argument("--skill", metavar="PATH", help="print every file of this skill, to review it "
                                                                "(.agents/skills/deploy)")
        parser.add_argument("--json", action="store_true")
    approve = verbs.add_parser("approve", help="approve one skill's exact files, after `show --skill`")
    approve.add_argument("skill", metavar="PATH", help="the skill's folder in the project (.agents/skills/deploy)")
    approve.add_argument("--project", dest="root", default=".", help=where)
    approve.add_argument("--fingerprint", required=True, metavar="sha256:...",
                         help="the fingerprint `show --skill` printed for the files you read")
    approve.add_argument("--json", action="store_true")


def run(ns: argparse.Namespace, ctx) -> int:
    from .nerva import EXIT_FAILED, EXIT_OK

    action = ns.project_action
    if action == "list":
        reply = ctx.client().get(BASE)
    else:
        root = os.path.abspath(os.path.expanduser(ns.root))
        if action == "show":
            query = {"root": root, **({"path": ns.skill} if ns.skill else {})}
            reply = ctx.client().get(f"{BASE}/{'skill' if ns.skill else 'project'}?{urlencode(query)}")
        elif action == "approve":
            reply = ctx.client().post(f"{BASE}/approve", {"root": root, "path": ns.skill,
                                                          "expected_fingerprint": ns.fingerprint})
        else:
            reply = ctx.client().post(f"{BASE}/{action}", {"root": root})
    if not isinstance(reply, Mapping):
        ctx.err.write("unexpected reply from the hub\n")
        return EXIT_FAILED
    if ns.json:
        ctx.dump(reply)
        return EXIT_OK
    if action == "list":
        return _list(reply, ctx)
    if action == "untrust":
        ctx.say("not trusted any more: its skills are out of the next message" if reply.get("changed")
                else "that project was not trusted")
        return EXIT_OK
    if action == "approve":
        ctx.say(f"approved {_plain(reply.get('path'), 200)}: any later change of its files needs your approval again")
        return EXIT_OK
    if action == "show" and ns.skill:
        return _files(reply, ctx)
    _project(reply, ctx)
    return EXIT_OK


def _plain(text: Any, width: int = 200) -> str:
    from .nerva import _plain as plain

    return plain(text, width)


def _rows(value: Any) -> list[Mapping]:
    return [row for row in value[:256] if isinstance(row, Mapping)] if isinstance(value, list) else []


TRUST = {"trusted": "trusted", "untrusted": "not trusted",
         "changed": "not trusted: another repository is there than the one you trusted"}


def _list(reply: Mapping, ctx) -> int:
    from .nerva import EXIT_OK

    rows = _rows(reply.get("projects"))
    for row in rows:
        state = TRUST.get(str(row.get("trust")), "unknown") if row.get("exists") else "trusted, but the folder is gone"
        ctx.say(f"  {_plain(row.get('root'), 4096)}: {row.get('skills')} skill(s), {state}")
    if not rows:
        ctx.say("no project with skills yet; trust one: nerva skills project trust <folder>")
    return EXIT_OK


def _project(reply: Mapping, ctx) -> None:
    ctx.say(f"{_plain(reply.get('root'), 4096)}: {TRUST.get(str(reply.get('trust')), 'unknown')}")
    for row in _rows(reply.get("skills")):
        state = _plain(row.get("reason"), 300) or "in use"
        found = f" [package check: {_plain(row.get('verdict'), 20)}]" if row.get("verdict") else ""
        ctx.say(f"  {_plain(row.get('path'), 200)} ({_plain(row.get('name'), 80)}): {state}{found}")


def _files(reply: Mapping, ctx) -> int:
    from .nerva import EXIT_FAILED, EXIT_OK

    files = _rows(reply.get("files"))
    if not files:
        ctx.err.write("unexpected reply from the hub: no files in it\n")
        return EXIT_FAILED
    ctx.say(f"{_plain(reply.get('path'), 200)}: {_plain(reply.get('review_note'), 300) or 'in use'}")
    for row in files:
        ctx.say(f"--- {_plain(row.get('path'), 300)}")
        if not isinstance(row.get("text"), str):
            ctx.say("(not shown: binary, a link or unreadable; read it in the project)")
            continue
        for line in row["text"].splitlines():
            ctx.say(_plain(line, 100_000))
        if row.get("truncated"):
            ctx.say("(cut short here: read the rest in the project)")
    if reply.get("more_files"):
        ctx.say(f"({reply['more_files']} more file(s) not shown: read them in the project)")
    if isinstance(reply.get("scan"), Mapping):
        ctx.say(f"package check: {_plain(reply['scan'].get('verdict'), 20)}")
        for found in _rows(reply["scan"].get("findings")):
            ctx.say(f"  {_plain(found.get('severity'), 12)} {_plain(found.get('path'), 200)}:{found.get('line')} "
                    f"{_plain(found.get('message'), 200)}")
    if reply.get("fingerprint"):
        ctx.say(f"fingerprint: {_plain(reply.get('fingerprint'), 80)}")
    return EXIT_OK
