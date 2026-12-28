"""H028: ``nerva extensions show | update | remove``, the installed extensions one by one.

* ``show`` lists them, with what was left over from ones that are gone; ``show ID`` puts what one
  asked for beside what you granted, with its signature, its source and its versions.
* ``update ID`` sends a newer version of an installed extension the way ``install`` sends the first:
  static checks, the sandbox, a card. An older one, the same one or one of another id is refused
  before any of that. The new version runs only after you agree and activate again.
* ``install --git URL`` (H148) reads an extension at a Git address through the hub, prints what it asks for
  and its code, and asks before it sends exactly that to an install card. ``update ID`` without a
  folder reads the address the installed one came from again.
* ``remove ID`` takes away the agreement, the tools, the restart hint, a waiting install card and
  every version of the package. It asks first; without a terminal it needs ``--yes``.

What the hub says is printed through ``_plain``: no control or invisible character reaches the
terminal.
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path
from typing import Any

PACKAGES = "/api/plugins/extension-packages"
GIT_PREVIEW = "/api/plugins/extension-packages/git/preview"
GIT_INSTALL = "/api/plugins/extension-packages/git/install"
#: The hub reads a repository and runs the package in the sandbox before it answers.
WAIT = 300.0
NAME = re.compile(r"[a-z][a-z0-9_]{0,63}")
VERBS = ("show", "update", "remove")


def _plain(text: Any, width: int = 200) -> str:
    from .nerva import _plain as plain

    return plain(text, width)


def register(verbs) -> None:
    show = verbs.add_parser("show", help="the installed extensions, or one: what it asked for and what you granted (owner)")
    show.add_argument("extension", nargs="?", metavar="ID")
    show.add_argument("--json", action="store_true")
    update = verbs.add_parser("update", help="send a newer version of an installed extension to its install card (owner)")
    update.add_argument("extension", metavar="ID")
    update.add_argument("directory", nargs="?", metavar="DIR",
                        help="a folder with extension.json, main.py and test_extension.py; without one, where it came from is read again")
    update.add_argument("--ref", default="", metavar="BRANCH", help="from its Git address: another branch, tag or commit than last time")
    update.add_argument("--installed", action="store_true",
                        help="take it from the installed Python distribution that declares it (never imported)")
    reviewing(update)
    remove = verbs.add_parser("remove", help="take an extension away: agreement, tools and every version of it (owner)")
    remove.add_argument("extension", metavar="ID")
    remove.add_argument("--yes", action="store_true", help="remove it without the question")
    remove.add_argument("--json", action="store_true")


def from_git(install) -> None:
    """The options of ``install`` for a Git address."""
    install.add_argument("--git", metavar="URL", help="read it from a public Git repository: https://host/owner/repo, or owner/repo on GitHub")
    install.add_argument("--ref", default="", metavar="BRANCH", help="with --git: a branch, a tag or a commit (default: the default branch)")
    install.add_argument("--path", default="", metavar="FOLDER", help="with --git: the folder of the extension inside the repository")
    reviewing(install)


def reviewing(verb) -> None:
    verb.add_argument("--preview", action="store_true", help="from a Git address: show what is there and ask for nothing")
    verb.add_argument("--yes", action="store_true", help="from a Git address: ask for the install card without the question")
    verb.add_argument("--json", action="store_true")


def confirmed(ns: argparse.Namespace, ctx, question: str) -> bool | None:
    """The owner's yes: ``--yes``, or an answer at a terminal. None when there is nobody to ask."""
    if ns.yes:
        return True
    isatty = getattr(ctx.inp, "isatty", None)
    if not callable(isatty) or not isatty():
        ctx.err.write("Nothing was changed: there is no terminal to ask at. Read the above and run it again with --yes.\n")
        return None
    ctx.out.write(f"{question} [y/N] ")
    flush = getattr(ctx.out, "flush", None)
    if callable(flush):
        flush()
    return (ctx.inp.readline() or "").strip().lower() in {"y", "yes"}


def _named(ident: str, ctx) -> bool:
    if NAME.fullmatch(ident) is None:
        ctx.err.write(f"{_plain(ident, 80)} is no extension id\n")
        return False
    return True


def descriptor_of(ident: str, ctx) -> dict | None:
    """The descriptor of an installed extension, as the hub checked it against what it signed."""
    from agents.core.extensions.manifest import ManifestError, parse_manifest
    from agents.core.extensions.submission import canonical_descriptor

    found = ctx.client().get(f"{PACKAGES}/{ident}")
    try:
        manifest = parse_manifest(found["descriptor"])
        if manifest.id != ident:
            raise ManifestError("another id")
        return canonical_descriptor(manifest)
    except (KeyError, TypeError, ManifestError):
        ctx.err.write(f"Nerva has not kept the descriptor of {ident}: it was installed before Nerva kept them. "
                      "Name its extension.json file instead\n")
        return None


def came_from(source: Any) -> str:
    """One line about where a package came from, or that it is not recorded."""
    if not isinstance(source, dict):
        return "not recorded"
    if source.get("kind") == "distribution":
        return _plain(f"the installed Python distribution {source.get('distribution')} {source.get('version')}")
    if source.get("kind") in {"git", "catalog"}:
        return _plain(f"{source.get('url')} at commit {source.get('commit')}"
                      + (f", folder {source['path']}" if source.get("path") else ""), 900)
    return {"directory": "a folder on the owner's computer",
            "pack": "a folder beside a pack"}.get(str(source.get("kind")), "not recorded")


def _state(row: dict) -> str:
    agreed = (row.get("consent") or {}).get("consent")
    if row.get("status") != "active":
        return "revoked"
    if not row.get("signed"):
        return "its files are not what was signed, so it does not run"
    if row.get("active"):
        return "active"
    return {"granted": "you agreed; not activated", "changed": "it declares other things than you agreed to",
            "not_granted": "you have not agreed yet"}.get(str(agreed), "its descriptor is not kept")


def _say_list(ctx, found: dict) -> None:
    rows, left = found.get("packages") or [], found.get("leftovers") or []
    for row in rows:
        card = f" · install card #{row['waiting_card']} waits" if isinstance(row.get("waiting_card"), int) else ""
        ctx.say(f"  {_plain(row['id'], 64)} {_plain(row['version'], 64)}: {_state(row)}; from {came_from(row.get('provenance'))}{card}")
    if not rows:
        ctx.say("  No extension is installed.")
    for row in left:
        what = " and ".join(word for word, there in (("an agreement", row.get("consent")),
                                                     ("a restart hint", row.get("restart"))) if there)
        ctx.say(f"  {_plain(row['id'], 64)}: {what} left over; it is not installed. "
                f"Clear it: nerva extensions remove {_plain(row['id'], 64)}")


def _say_one(ctx, found: dict) -> None:
    ident = _plain(found["id"], 64)
    ctx.say(f"{ident} {_plain(found['version'], 64)}: {_state(found)}")
    key = found.get("signature") or {}
    ctx.say(f"  Package: {'signed by this hub' if found.get('signed') else 'NOT what this hub signed'} "
            f"(key {_plain(key.get('key_id'), 64)}); sha256 {_plain(found['package_hash'], 64)}")
    ctx.say(f"  Code: main.py sha256 {_plain(found['source_sha256'], 64)}")
    ctx.say(f"  From: {came_from(found.get('provenance'))}. Nerva does not check who wrote it.")
    declared = found.get("declared")
    if declared is None:
        ctx.say("  Nerva has not kept its descriptor, so what it asked for is not shown. To agree or activate, name its "
                "extension.json file.")
    else:
        for row in declared["capabilities"]:
            ctx.say(f"  {'granted' if row.get('granted') else 'NOT granted'}: {_plain(row['title'])} [{_plain(row['id'], 64)}]")
            ctx.say(f"    {_plain(row['risk'], 600)}")
        for label, name in (("Tools", "tools"), ("Commands", "commands"), ("Events", "events"), ("Messenger", "channels")):
            if declared.get(name):
                ctx.say(f"  {label} it declares: {_plain(', '.join(declared[name]), 4000)}")
        changed = (found.get("consent") or {}).get("consent") == "changed"
        for sign, name in (("+", "added_declarations"), ("-", "removed_declarations")):
            for item in ((found.get("consent") or {}).get(name) or []) if changed else []:
                ctx.say(f"    {sign} {_plain(item, 400)}")
    callable_now = [*found.get("callable_tools", []), *(f"/{name}" for name in found.get("callable_commands", []))]
    ctx.say(f"  Callable now: {_plain(', '.join(callable_now), 4000) or 'nothing'}")
    earlier = [row for row in found.get("versions") or [] if row.get("package_hash") != found["package_hash"]]
    if earlier:
        ctx.say(f"  Earlier versions kept: {', '.join(_plain(row['version'], 64) for row in earlier)}")
    if found.get("needed_by"):
        ctx.say(f"  Needed by: {_plain(', '.join(found['needed_by']), 4000)}")
    if isinstance(found.get("waiting_card"), int):
        ctx.say(f"  Install card #{found['waiting_card']} waits for you.")


def _show(ns: argparse.Namespace, ctx) -> int:
    if ns.extension and not _named(ns.extension, ctx):
        return 1
    found = ctx.client().get(f"{PACKAGES}/{ns.extension}" if ns.extension else PACKAGES)
    if ns.json:
        ctx.dump(found)
    else:
        (_say_one if ns.extension else _say_list)(ctx, found)
    return 0


def _say_file(ctx, title: str, file: dict) -> None:
    ctx.say(f"--- {title} ({int(file['bytes'])} bytes, sha256 {_plain(file['sha256'], 64)})")
    if file.get("hidden"):
        ctx.say(f"!!! {int(file['hidden'])} characters that a screen hides or reorders are written out as \\uXXXX")
    for line in str(file["text"]).split("\n"):
        ctx.say("  " + _plain(line.expandtabs(4), 1 << 20))


def say_review(ctx, seen: dict) -> None:
    """What the owner reads before he asks for the card: where it is from, what it asks for, its code."""
    from agents.core.extensions.capabilities import render_screen

    ctx.say(f"{_plain(seen['extension'], 64)} {_plain(seen['version'], 64)}, {_plain(seen['provenance'], 900)}.")
    if seen.get("installed"):
        ctx.say(f"{_plain(seen['installed'].get('version'), 64)} is installed now.")
    _say_file(ctx, "main.py", seen["source"])
    _say_file(ctx, "test_extension.py", seen["test"])
    ctx.say("---")
    for line in render_screen(seen["screen"]):
        ctx.say(_plain(line, 4000))
    if not seen["checks"].get("ok"):
        ctx.say(f"This cannot be installed: {_plain(seen['checks'].get('detail') or seen['checks'].get('reason'), 400)}.")


def review_and_ask(ns: argparse.Namespace, ctx, body: dict, *, expected: str = "", updates: str | None = None) -> int:
    """One extension at a Git address: read, shown, asked about, and exactly that sent to a card."""
    from .nerva import _say_install

    client = ctx.client()
    seen = client.post(GIT_PREVIEW, body, timeout=WAIT)
    if ns.json:
        if ns.preview or not ns.yes:
            ctx.dump(seen)
    else:
        say_review(ctx, seen)
    if expected and seen["extension"] != expected:
        ctx.err.write(f"that address holds {_plain(seen['extension'], 64)} now, not {expected}; nothing was asked for\n")
        return 1
    if ns.preview:
        return 0
    if not seen["checks"].get("ok"):
        ctx.err.write("Nothing was asked for.\n")
        return 1
    if not (answer := confirmed(ns, ctx, f"Ask for the install card of exactly this {seen['extension']} {seen['version']}?")):
        if answer is False:
            ctx.say("Nothing was asked for.")
        return 1
    report = client.post(GIT_INSTALL, {**{key: seen[key] for key in ("url", "commit", "path", "ref", "pins")},
                                       **({"updates": updates} if updates else {})}, timeout=WAIT)
    if ns.json:
        ctx.dump(report)
        return 0 if report.get("ok") is True else 1
    return 0 if (said_update(ctx, report, updates, _say_install) if updates else _say_install(ctx, report)) else 1


def install_git(ns: argparse.Namespace, ctx) -> int:
    return review_and_ask(ns, ctx, {"url": ns.git, "ref": ns.ref, "path": ns.path})


def _update_from_source(ns: argparse.Namespace, ctx) -> int:
    found = ctx.client().get(f"{PACKAGES}/{ns.extension}")
    source = found.get("provenance") or {}
    if source.get("kind") == "distribution":
        ns.installed = True
        return _update(ns, ctx)
    if source.get("kind") != "git":
        ctx.err.write(f"{ns.extension} came from {came_from(source)}, so name the folder with the newer version: "
                      f"nerva extensions update {ns.extension} DIR\n")
        return 1
    return review_and_ask(ns, ctx, {"url": source["url"], "ref": ns.ref or source.get("ref", ""), "path": source.get("path", "")},
                          expected=ns.extension, updates=str(found["version"]))


def _update(ns: argparse.Namespace, ctx) -> int:
    from agents.core.extensions.submission import SubmissionError, read_directory, read_installed

    from .nerva import _install_body, _say_install

    if not _named(ns.extension, ctx):
        return 1
    if not ns.directory and not ns.installed:
        return _update_from_source(ns, ctx)
    if ns.directory and ns.installed:
        ctx.err.write("name the folder with the newer version, or pass --installed (not both)\n")
        return 1
    try:
        authored = read_installed(ns.extension) if ns.installed else read_directory(Path(ns.directory))
    except SubmissionError as exc:
        ctx.err.write(f"{exc.reason}{f' ({exc.detail})' if exc.detail else ''}\n")
        return 1
    if authored.manifest.id != ns.extension:
        ctx.err.write(f"that folder holds {authored.manifest.id}, not {ns.extension}\n")
        return 1
    found = ctx.client().get(f"{PACKAGES}/{ns.extension}")
    report = ctx.client().post("/api/plugins/extensions/install",
                               {**_install_body(authored), "updates": found["version"]})
    if ns.json:
        ctx.dump(report)
        return 0 if isinstance(report, dict) and report.get("ok") is True else 1
    return 0 if said_update(ctx, report, str(found["version"]), _say_install) else 1


def said_update(ctx, report: Any, before: str, say_install) -> bool:
    if not say_install(ctx, report):
        return False
    ctx.say(f"  It replaces {_plain(before, 64)}, which stays until you accept.")
    if report.get("consent") != "granted":
        ctx.say("  It declares other things than you agreed to, so you are asked again: "
                f"nerva extensions consent {report['extension']}")
    ctx.say(f"  Then activate it again: nerva extensions activate {report['extension']}")
    return True


def _remove(ns: argparse.Namespace, ctx) -> int:
    from .client import HubError

    if not _named(ns.extension, ctx):
        return 1
    client, query = ctx.client(), ""
    try:
        found = client.get(f"{PACKAGES}/{ns.extension}")
        query = f"?package_hash={found['package_hash']}"
        going = [f"every version of its package ({', '.join(_plain(row['version'], 64) for row in found['versions'])})",
                 "your agreement", "its tools and commands"]
        if isinstance(found.get("waiting_card"), int):
            going.append(f"install card #{found['waiting_card']}")
    except HubError as exc:
        if exc.status != 404:
            raise
        going = ["what is left over of it"]     # the hub says so when there is nothing
    if not ns.json:
        ctx.say(f"This takes away {ns.extension}: {', '.join(going)}. It cannot be undone; it can be installed again.")
    if not (answer := confirmed(ns, ctx, f"Remove {ns.extension}?")):
        if answer is False:
            ctx.say("Nothing was removed.")
        return 1
    done = client.request("DELETE", f"{PACKAGES}/{ns.extension}{query}")
    if ns.json:
        ctx.dump(done)
        return 0
    ctx.say(f"Removed {ns.extension}" + (f" {', '.join(_plain(item, 64) for item in done['versions'])}" if done.get("versions")
                                         else ": what was left over") + ".")
    if done.get("cards_closed"):
        ctx.say(f"  Install card {', '.join(f'#{int(card)}' for card in done['cards_closed'])} installs nothing any more.")
    if (done.get("restart_restore") or {}).get("state") == "remove_failed":
        ctx.say("  The note that brings its commands back after a restart could not be deleted. It does nothing without "
                "the package and your agreement.")
    for channel in done.get("channels") or []:
        ctx.say(f"  Keys you gave its messenger are still stored. Take one out: nerva channels key {_plain(channel, 64)} NAME --remove")
    return 0


def run(ns: argparse.Namespace, ctx) -> int:
    return {"show": _show, "update": _update, "remove": _remove}[ns.action](ns, ctx)
