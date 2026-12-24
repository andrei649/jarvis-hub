"""H417: ``nerva skills learn``: Nerva drafts a skill, you edit it, then it waits for your approval.

The draft comes from the hub's local model (``POST /api/skills/procedures/draft``) and opens in
your editor. What you save goes to ``POST /api/skills/procedures``, where every taught procedure
goes. ``--edit NAME`` opens one that already waits, and changes it there."""

from __future__ import annotations

import argparse
import secrets
from collections.abc import Mapping
from urllib.parse import quote

VERB = "learn"
#: The draft waits on a local model; the hub gives up after 150 seconds.
DRAFT_WAIT = 170.0


def register(skills_verbs) -> None:
    learn = skills_verbs.add_parser(
        VERB, help="draft a skill with the local model, edit it in your editor, and send it to your review (admin)")
    learn.add_argument("topic", nargs="?", default="", help="what it should do, in your words")
    learn.add_argument("--agent", default="jarvis", metavar="NAME", help="the agent that learns it (default: jarvis)")
    learn.add_argument("--session", metavar="ID", help="also learn from this conversation (nerva sessions list)")
    learn.add_argument("--facts", action="store_true", help="facts to rely on, instead of steps to follow")
    learn.add_argument("--blank", action="store_true", help="no draft: write it yourself, with the same guidance")
    learn.add_argument("--edit", metavar="NAME", help="change a skill that waits for your review")


def _kept(line: str) -> str:
    """A line of the skill as the file holds it: one that begins with # is not a remark."""
    return f"\\{line}" if line.startswith(("#", "\\#")) else line


def _document(description: str, steps: list[str], notes: list[str]) -> str:
    return "\n".join([
        "# Line 1: when to use the skill. After it: one step (or fact) on each line, without a number.",
        "# Lines that start with # are not part of it. An empty file changes nothing.",
        *(f"# {line}" for line in notes), "", _kept(description), "", *map(_kept, steps), ""])


def _words(document: str) -> tuple[str, list[str]]:
    rows = [line.strip() for line in document.splitlines() if line.strip() and not line.lstrip().startswith("#")]
    rows = [row[1:] if row.startswith("\\#") or row.startswith("\\\\#") else row for row in rows]
    return (rows[0], rows[1:]) if rows else ("", [])


def run(ns: argparse.Namespace, ctx) -> int:
    from .nerva import EXIT_FAILED, EXIT_OK, EXIT_USAGE, _edit_private_document
    from .sync_cmd import _line

    client = ctx.client()
    if ns.edit:
        if ns.topic or ns.session or ns.blank or ns.facts:
            ctx.err.write("--edit opens a skill that is there already; it takes no topic, --session, --facts or --blank\n")
            return EXIT_USAGE
        waiting = client.get(f"/api/skills/pending/{quote(ns.edit, safe='')}")
        words = waiting.get("words") if isinstance(waiting, Mapping) else None
        if not isinstance(words, Mapping):
            ctx.err.write(f"{_line(ns.edit)} cannot be edited here: read it whole in Console → Pending skills\n")
            return EXIT_FAILED
        found = {"description": words["description"], "steps": words["steps"], "standard": [], "advice": []}
    elif ns.blank:
        from agents.core.skills.authoring import STANDARD

        found = {"description": "", "steps": [], "standard": STANDARD["knowledge" if ns.facts else "procedure"], "advice": []}
    elif not (ns.topic or ns.session):
        ctx.err.write("say what to learn, or name a conversation with --session ID (or --blank to write it yourself)\n")
        return EXIT_USAGE
    else:
        ctx.err.write("the local model writes a draft...\n")
        body = {"agent": ns.agent, "topic": ns.topic, "kind": "knowledge" if ns.facts else "procedure"}
        found = client.post("/api/skills/procedures/draft", {**body, **({"session_id": ns.session} if ns.session else {})},
                            timeout=DRAFT_WAIT)
    notes = [f"A good skill: {_line(rule)}" for rule in found["standard"]]
    notes += [f"Look at this: {_line(line)}" for line in found["advice"]]
    if found.get("own_words") is False:
        notes.append("Look at this: the conversation also holds text that is not yours, or was not watched from its start.")
    if found.get("left_out"):
        notes.append(f"Left out: {found['left_out']} message(s): an agent that never leaves the hub's machine "
                     "took part, or it is not known who did.")
    edited = _edit_private_document(ctx, _document(found["description"], found["steps"], notes), name="nerva-skill.txt")
    if edited is None:
        return EXIT_FAILED
    description, steps = _words(edited)
    if not description:
        ctx.err.write("the file is empty; nothing changed\n")
        return EXIT_USAGE
    if not steps:
        ctx.err.write("there is no step after the first line; nothing changed\n")
        return EXIT_USAGE
    if ns.edit:
        if (description, steps) == (found["description"], found["steps"]):
            ctx.say("nothing changed")
            return EXIT_OK
        reply = client.post(f"/api/skills/pending/{quote(ns.edit, safe='')}/edit",
                            {"description": description, "steps": steps, "expected_fingerprint": waiting["fingerprint"]})
        name = ns.edit
    else:
        reply = client.post("/api/skills/procedures", {
            "agent": ns.agent, "description": description, "steps": steps, "request_id": secrets.token_hex(16)})
        name = reply.get("skill") if isinstance(reply, Mapping) else None
    if not isinstance(reply, Mapping) or reply.get("ok") is not True:
        ctx.err.write("unexpected reply from the hub: nothing is confirmed\n")
        return EXIT_FAILED
    ctx.say(f"{_line(name)} waits for your approval; nothing uses it until then")
    for line in reply.get("advice") or []:
        ctx.say(f"  look at this: {_line(line)}")
    ctx.say(f"  change it: nerva skills learn --edit \"{_line(name)}\"; approve it: Console → Pending skills")
    return EXIT_OK


__all__ = ["VERB", "register", "run"]
