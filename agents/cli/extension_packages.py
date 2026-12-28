"""H028, H148, H356: ``nerva extensions show | update | remove | search | source`` and a pack's
``show`` and ``activate``.

* ``show`` lists them, with what was left over from ones that are gone; ``show ID`` puts what one
  asked for beside what you granted, with its signature, its source and its versions.
* ``update ID`` sends a newer version of an installed extension the way ``install`` sends the first:
  static checks, the sandbox, a card. An older one, the same one or one of another id is refused
  before any of that. The new version runs only after you agree and activate again.
* ``install --git URL`` (H148) reads an extension at a Git address through the hub, prints what it asks for
  and its code, and asks before it sends exactly that to an install card. ``update ID`` without a
  folder reads the address the installed one came from again.
* ``source add URL`` (H356) asks for a repository whose extensions you want to find: the hub reads which it
  holds at one commit and a card lists them. ``search`` looks through the approved ones without a network,
  ``install --catalog SOURCE/ID`` reviews and asks for one, ``source refresh`` asks for a newer commit.
* ``rollback ID`` brings an earlier version back that Nerva kept, after an update that you do not want.
* ``pack export`` pins a set, signs it with a key from ``pack keygen`` and with ``--files`` copies the installed
  extensions beside it. ``pack install --publisher KEY`` takes only what that publisher signed.
* ``pack show`` says of each member whether exactly the pinned package is installed, agreed to and active.
  ``pack activate`` shows each member's own consent screen and asks for each one; there is no yes for all.
* ``remove ID`` takes away the agreement, the tools, the restart hint, a waiting install card and
  every version of the package. It asks first; without a terminal it needs ``--yes``.

What the hub says is printed through ``_plain``: no control or invisible character reaches the
terminal.
"""

from __future__ import annotations

import argparse
import re
import shutil
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

PACKAGES = "/api/plugins/extension-packages"
GIT_PREVIEW = "/api/plugins/extension-packages/git/preview"
GIT_INSTALL = "/api/plugins/extension-packages/git/install"
#: The hub reads a repository and runs the package in the sandbox before it answers.
WAIT = 300.0
NAME = re.compile(r"[a-z][a-z0-9_]{0,63}")
SOURCES = "/api/plugins/extension-sources"
VERBS = ("show", "update", "remove", "search", "source", "api", "rollback")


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


    search = verbs.add_parser("search", help="find an extension in your approved sources (no network; owner)")
    search.add_argument("words", nargs="*", metavar="WORD")
    search.add_argument("--source", default="", metavar="NAME", help="only this source")
    search.add_argument("--json", action="store_true")
    sources = verbs.add_parser("source", help="repositories whose extensions you want to find, each at one commit (owner)")
    source_verbs = sources.add_subparsers(dest="source_action", required=True, metavar="action")
    source_verbs.add_parser("list", help="your sources, and the ones that wait for you").add_argument("--json", action="store_true")
    add = source_verbs.add_parser("add", help="read which extensions a repository holds and ask to list them (an approval card)")
    add.add_argument("url", metavar="URL", help="https://host/owner/repo, or owner/repo on GitHub")
    add.add_argument("--ref", default="", metavar="BRANCH", help="a branch, a tag or a commit (default: the default branch)")
    add.add_argument("--path", default="", metavar="FOLDER", help="look only below this folder of the repository")
    add.add_argument("--name", default="", help="what you call it (default: the name of the repository)")
    refresh = source_verbs.add_parser("refresh", help="look for a newer commit; a newer one waits for your card")
    drop = source_verbs.add_parser("remove", help="stop offering what it lists (at once; installed extensions stay)")
    for verb in (refresh, drop):
        verb.add_argument("name", metavar="NAME")
    for verb in (add, refresh, drop):
        verb.add_argument("--json", action="store_true")


    api = verbs.add_parser("api", help="what an extension can count on from this Nerva: handlers, events, limits (offline)")
    api.add_argument("--json", action="store_true", help="the contract as published in docs/extension-host-api-v1.json")


    back = verbs.add_parser("rollback", help="bring a kept earlier version back, after an update that you do not want (owner)")
    back.add_argument("extension", metavar="ID")
    back.add_argument("--to", metavar="VERSION", help="which kept version (default: the one that was installed before this one)")
    back.add_argument("--yes", action="store_true", help="go back without the question")
    back.add_argument("--json", action="store_true")


def register_pack(pack_verbs) -> None:
    keygen = pack_verbs.add_parser("keygen", help="make the key you sign your packs with, and show the public one (offline)")
    keygen.add_argument("key_file", metavar="KEYFILE", help="a new file for the private key; nobody else may get it")
    show = pack_verbs.add_parser("show", help="of each member: is exactly the pinned package installed, agreed to, active (owner)")
    show.add_argument("pack", metavar="PACK")
    show.add_argument("--json", action="store_true")
    activate = pack_verbs.add_parser("activate", help="agree to and activate the installed members, one question each (owner)")
    activate.add_argument("pack", metavar="PACK")
    activate.add_argument("--yes", action="append", default=[], metavar="ID",
                          help="agree to this member without the question (repeatable; there is no yes for all)")


def from_git(install) -> None:
    """The options of ``install`` for a Git address."""
    install.add_argument("--git", metavar="URL", help="read it from a public Git repository: https://host/owner/repo, or owner/repo on GitHub")
    install.add_argument("--ref", default="", metavar="BRANCH", help="with --git: a branch, a tag or a commit (default: the default branch)")
    install.add_argument("--path", default="", metavar="FOLDER", help="with --git: the folder of the extension inside the repository")
    install.add_argument("--catalog", metavar="SOURCE/ID", help="one that an approved source of yours lists")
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
    if source.get("publisher"):
        return (came_from({key: value for key, value in source.items() if key != "publisher"})
                + f", signed by the publisher {_plain(source['publisher'], 64)}")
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
    vouched = bool((found.get("provenance") or {}).get("publisher"))
    ctx.say(f"  From: {came_from(found.get('provenance'))}. "
            + ("You named that key, and the hub checked it." if vouched else "Nerva does not check who wrote it."))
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
    if trouble := found.get("observer"):
        ctx.say(f"  Since the hub started it failed on {int(trouble['failed'])} events and {int(trouble['dropped'])} were left out "
                f"because too many were waiting (last: {_plain(trouble['reason'], 64)}). Nothing else waited for it.")
    ctx.say(f"  Callable now: {_plain(', '.join(callable_now), 4000) or 'nothing'}")
    if earlier := _kept(found):
        ctx.say(f"  Other versions kept: {', '.join(_plain(row['version'], 64) for row in earlier)}")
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
                                       **({"source": body["source"]} if body.get("source") else {}),
                                       **({"updates": updates} if updates else {})}, timeout=WAIT)
    if ns.json:
        ctx.dump(report)
        return 0 if report.get("ok") is True else 1
    return 0 if (said_update(ctx, report, updates, _say_install) if updates else _say_install(ctx, report)) else 1


def _listed(ctx, source: str, ident: str) -> dict | None:
    """What an approved source lists under this id now, as the request of a review."""
    found = ctx.client().get(f"{SOURCES}?{urlencode({'q': ident, 'source': source, 'limit': 100})}")
    row = next((row for row in found.get("results") or [] if row.get("id") == ident and row.get("source") == source), None)
    if row is None:
        ctx.err.write(f"your approved source {_plain(source, 40)} lists no {_plain(ident, 64)}; look with: nerva extensions search\n")
        return None
    return {"url": row["url"], "ref": row["commit"], "path": row["path"], "source": source}


def install_listed(ns: argparse.Namespace, ctx) -> int:
    source, _, ident = ns.catalog.partition("/")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", source) or not NAME.fullmatch(ident):
        ctx.err.write("--catalog takes SOURCE/ID, such as acme/boats\n")
        return 1
    body = _listed(ctx, source, ident)
    return 1 if body is None else review_and_ask(ns, ctx, body, expected=ident)


def install_git(ns: argparse.Namespace, ctx) -> int:
    return review_and_ask(ns, ctx, {"url": ns.git, "ref": ns.ref, "path": ns.path})


def _update_from_source(ns: argparse.Namespace, ctx) -> int:
    found = ctx.client().get(f"{PACKAGES}/{ns.extension}")
    source = found.get("provenance") or {}
    if source.get("kind") == "distribution":
        ns.installed = True
        return _update(ns, ctx)
    if source.get("kind") == "catalog" and not ns.ref:
        body = _listed(ctx, str(source.get("source")), ns.extension)
        return 1 if body is None else review_and_ask(ns, ctx, body, expected=ns.extension, updates=str(found["version"]))
    if source.get("kind") not in {"git", "catalog"}:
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
    if ns.preview or ns.ref:
        ctx.err.write("--preview and --ref are for an extension from a Git address; nothing was asked for\n")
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


def _kept(found: dict) -> list[dict]:
    """The other versions that can come back; one that the owner revoked cannot."""
    return [row for row in found.get("versions") or [] if row.get("package_hash") != found["package_hash"]
            and row.get("status") == "retained"]


def _rollback(ns: argparse.Namespace, ctx) -> int:
    if not _named(ns.extension, ctx):
        return 1
    client = ctx.client()
    found = client.get(f"{PACKAGES}/{ns.extension}")
    # In the order of the store: the version that an install replaced is the last one before it.
    kept = _kept(found)
    now = next(row for row in found["versions"] if row["package_hash"] == found["package_hash"])
    wanted = ([row for row in kept if row["version"] == ns.to] if ns.to else
              [row for row in kept if row["installed_at"] < now["installed_at"]])
    if not wanted:
        names = ", ".join(_plain(row["version"], 64) for row in kept)
        ctx.err.write(f"{f'{_plain(ns.to, 64)} of' if ns.to else 'No version from before'} {ns.extension}"
                      f"{'' if ns.to else ' ' + _plain(found['version'], 64)} is {'not ' if ns.to else ''}kept. "
                      + (f"Kept: {names}. Name one with --to\n" if names else "Nothing was changed\n"))
        return 1
    target = wanted[-1]
    if not ns.json:
        ctx.say(f"{ns.extension} {_plain(target['version'], 64)} (sha256 {_plain(target['package_hash'], 64)}) comes back in place of "
                f"{_plain(found['version'], 64)}, which is kept. Its tools stop until you activate it again.")
    if not (answer := confirmed(ns, ctx, f"Go back to {ns.extension} {_plain(target['version'], 64)}?")):
        if answer is False:
            ctx.say("Nothing was changed.")
        return 1
    done = client.post(f"{PACKAGES}/{ns.extension}/rollback", {"package_hash": found["package_hash"], "to": target["package_hash"]})
    if ns.json:
        ctx.dump(done)
        return 0
    ctx.say(f"{ns.extension} {_plain(done['version'], 64)} is installed again.")
    if done.get("consent") != "granted":
        ctx.say(f"  It declares other things than you agreed to last: nerva extensions consent {ns.extension}")
    ctx.say(f"  Then activate it: nerva extensions activate {ns.extension}")
    return 0


def _search(ns: argparse.Namespace, ctx) -> int:
    query = {"q": " ".join(ns.words)[:100], **({"source": ns.source} if ns.source else {})}
    found = ctx.client().get(f"{SOURCES}?{urlencode(query)}")
    if ns.json:
        ctx.dump(found)
        return 0
    rows = found.get("results") or []
    for row in rows:
        offers = ", ".join([*row.get("tools", []), *(f"/{name}" for name in row.get("commands", [])), *row.get("events", [])])
        ctx.say(f"  {_plain(row['source'], 40)}/{_plain(row['id'], 64)} {_plain(row['version'], 64)}: {_plain(offers, 300)}")
        ctx.say(f"    {_plain(row['url'], 400)} at commit {_plain(row['commit'], 40)}{', folder ' + _plain(row['path'], 256) if row.get('path') else ''}")
    if rows:
        ctx.say(f"  Read one and ask for it: nerva extensions install --catalog {_plain(rows[0]['source'], 40)}/{_plain(rows[0]['id'], 64)}")
    else:
        ctx.say("  Nothing found." if any(row.get("approved") for row in found.get("sources") or []) else
                "  You have no approved source yet. Add one: nerva extensions source add URL")
    ctx.say(_plain(found.get("notice"), 300))
    return 0


def _source(ns: argparse.Namespace, ctx) -> int:
    client = ctx.client()
    if ns.source_action == "list":
        found = client.get(SOURCES)
        if ns.json:
            ctx.dump(found)
            return 0
        for row in found.get("sources") or []:
            state = "approved" if row.get("approved") else "not approved yet"
            card = f"; request #{row['waiting_card']} waits" if isinstance(row.get("waiting_card"), int) else ""
            ctx.say(f"  {_plain(row['name'], 40)}: {state}{card}; {int(row['extensions'])} extension(s); "
                    f"{_plain(row['url'], 400)} at commit {_plain(row['commit'], 40)}")
            for entry in row.get("refused") or []:
                where = "a folder with an unusual name" if entry.get("reason") == "unsafe_path" else (
                    _plain(entry.get("path"), 256) or "the top folder")
                ctx.say(f"    not offered: {where} ({_plain(entry.get('reason'), 64)})")
        if not found.get("sources"):
            ctx.say("  You have no source. Nerva ships none.")
        ctx.say(_plain(found.get("notice"), 300))
        return 0
    if ns.source_action != "add" and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", ns.name) is None:
        ctx.err.write(f"{_plain(ns.name, 80)} is no name of a source\n")
        return 1
    if ns.source_action == "remove":
        done = client.request("DELETE", f"{SOURCES}/{ns.name}")
        ctx.dump(done) if ns.json else ctx.say(f"Removed {ns.name}. Extensions installed from it stay.")
        return 0
    if ns.source_action == "add":
        done = client.post(SOURCES, {"url": ns.url, "ref": ns.ref, "path": ns.path, "name": ns.name}, timeout=WAIT)
    else:
        done = client.post(f"{SOURCES}/{ns.name}/refresh", {}, timeout=WAIT)
    if ns.json:
        ctx.dump(done)
    elif done.get("changed") is not True:
        ctx.say(f"{_plain(done.get('source'), 40)} is approved at the newest commit already ({_plain(done.get('commit'), 40)}).")
    else:
        ctx.say(f"{_plain(done['source'], 40)} at commit {_plain(done['commit'], 40)} holds: "
                + ", ".join(f"{_plain(row['id'], 64)} {_plain(row['version'], 64)}" for row in done.get("extensions") or []))
        ctx.say(f"Request #{int(done['pending'])} waits for you: nerva approvals accept {int(done['pending'])}. "
                "Nothing of it is offered before that.")
        ctx.say(_plain(done.get("notice"), 300))
    return 0


# ── packs (H356) ─────────────────────────────────────────────────────────────

def read_member(ctx):
    """How ``packs.load_pack`` has the hub read a Git entry at its pinned commit."""
    return lambda git: ctx.client().post(GIT_PREVIEW, {"url": git["url"], "ref": git["commit"], "path": git.get("path", "")},
                                         timeout=WAIT)


def ask_member(ctx, member, signed: dict) -> Any:
    """The install card of one Git member: the hub reads the commit again and holds it to the pins."""
    return ctx.client().post(GIT_INSTALL, {**member.git, "pins": member.pins, **signed}, timeout=WAIT)


_ORIGIN_WORDS = {
    "pack_not_signed": "nobody signed this pack, so it cannot be from the publisher you named",
    "another_publisher": "this pack is signed with another key than the publisher's you named",
    "origin_not_verified": "the signature does not fit this pack: it was changed after it was signed",
}


def open_pack(ns: argparse.Namespace, ctx) -> tuple[list[dict], dict] | None:
    """The entries of a pack to install, and what the hub needs to check its publisher again."""
    from agents.core.extensions.origin import KEY, OriginError, require
    from agents.core.extensions.packs import PackError, parse_signed, read_bytes

    named = ns.publisher
    if named is not None and KEY.fullmatch(named) is None:
        ctx.err.write("--publisher takes a public key: 64 characters, 0-9 and a-f\n")
        return None
    try:
        raw = read_bytes(ns.pack)
        entries, signed_by = parse_signed(raw)
    except PackError as exc:
        if exc.reason not in _ORIGIN_WORDS:
            raise
        ctx.err.write(f"{exc.reason}: {_ORIGIN_WORDS[exc.reason]}. Nothing was asked for.\n")
        return None
    try:
        require(signed_by, named)
    except OriginError as exc:
        words = _ORIGIN_WORDS.get(exc.reason) or (
            f"this pack is signed with the key {signed_by}. That says nothing until you know whose key it is. Compare it with "
            "the one the publisher gave you, not with one that came with the pack, and name it with --publisher")
        ctx.err.write(f"{exc.reason}: {words}. Nothing was asked for.\n")
        return None
    if not ns.json:
        ctx.say(f"Signed by the publisher you named ({signed_by})." if signed_by else
                "Nobody signed this pack: every file is what it pins, but who made it is not checked.")
    return entries, {"pack": raw.decode("utf-8"), "publisher": signed_by} if signed_by else {}


def _keygen(ns: argparse.Namespace, ctx) -> int:
    from agents.core.extensions.origin import OriginError, make_key

    try:
        public = make_key(ns.key_file)
    except OriginError as exc:
        ctx.err.write(f"{exc.reason}\n")
        return 1
    ctx.say(f"The private key is in {_plain(ns.key_file, 1000)}. Keep it to yourself and keep a copy: nobody can make it again.")
    ctx.say("Give this public key to whoever installs your packs, by another way than the pack itself:")
    ctx.say(public)
    return 0


def _pack_export(ns: argparse.Namespace, ctx) -> int:
    from agents.core.extensions.packs import PackError, export_pack, write_copy

    if any(NAME.fullmatch(ident) is None for ident in ns.installed):
        ctx.err.write("--installed takes the id of an installed extension\n")
        return 1
    if ns.files and not ns.installed:
        ctx.err.write("--files copies what --installed names; the folders you name are there already\n")
        return 1
    copies = []
    try:
        if ns.files:
            for found in [ctx.client().get(f"{PACKAGES}/{ident}/files") for ident in ns.installed]:
                copies.append(write_copy(found, Path(ns.pack).parent))
            pack = export_pack([*ns.directories, *copies], ns.pack, key_file=ns.sign_key)
        else:
            held = [ctx.client().get(f"{PACKAGES}/{ident}") for ident in ns.installed]
            pack = export_pack(ns.directories, ns.pack, installed=held, key_file=ns.sign_key)
    except PackError as exc:
        for folder in copies:                   # made just now: they would be in the way of the next try
            shutil.rmtree(folder, ignore_errors=True)
        words = {"folder_exists": ": a folder with the name of one of them is beside the pack already, and it is not written over",
                 "installed_from_a_folder": ": it came from a folder, so name that folder, or copy its files with --files"}
        ctx.err.write(f"{exc.reason}{words.get(exc.reason, '')}\n")
        return 1
    if ns.json:
        ctx.dump(pack)
        return 0
    ctx.say(f"Pinned {len(pack['extensions'])} extension(s) in {ns.pack}.")
    if "origin" in pack:
        ctx.say(f"Signed with your key; its public half is {pack['origin']['public_key']}.")
    return 0


def _members(ns: argparse.Namespace, ctx) -> list[dict] | None:
    """Each member of a pack with what the hub has of it."""
    from agents.core.extensions.packs import PackError, read_pack

    from .client import HubError

    try:
        entries = read_pack(ns.pack)
    except PackError as exc:
        ctx.err.write(f"{exc.reason}{f' (entry {exc.index})' if exc.index is not None else ''}\n")
        return None
    rows = []
    for entry in entries:
        try:
            found = ctx.client().get(f"{PACKAGES}/{entry['id']}")
        except HubError as exc:
            if exc.status != 404:
                raise
            found = None
        same = found is not None and found.get("pins") == {name: entry[name] for name in (
            "declared_digest", "descriptor_sha256", "source_sha256", "test_sha256")}
        rows.append({"id": entry["id"], "version": entry["version"], "found": found, "pinned": same, "state": (
            "not installed" if found is None else
            f"another package is installed ({_plain(found['version'], 64)}), not the pinned one" if not same else _state(found))})
    return rows


def _pack_show(ns: argparse.Namespace, ctx) -> int:
    rows = _members(ns, ctx)
    if rows is None:
        return 1
    if ns.json:
        ctx.dump([{key: row[key] for key in ("id", "version", "pinned", "state")} for row in rows])
        return 0
    for row in rows:
        ctx.say(f"  {row['id']} {_plain(row['version'], 64)}: {row['state']}")
        if row["pinned"]:
            ctx.say(f"    from {came_from(row['found'].get('provenance'))}")
    return 0


def _pack_activate(ns: argparse.Namespace, ctx) -> int:
    """One consent screen and one question a member, in the order they need each other. A no, a member
    that is not installed or one that is not the pinned package holds back what needs it, and only that."""
    from .client import HubError
    from .nerva import _extension_consent_screen

    rows = _members(ns, ctx)
    if rows is None:
        return 1
    known = {row["id"]: row for row in rows}
    if unknown := [ident for ident in ns.yes if ident not in known]:
        ctx.err.write(f"{', '.join(_plain(item, 64) for item in unknown)} is not in this pack\n")
        return 1
    needs = {row["id"]: [name for name in ((((row["found"] or {}).get("descriptor") or {}).get("requires") or {})
                                           .get("extensions") or {}) if name in known] for row in rows}
    said: dict[str, str] = {}
    waiting = list(known)
    while waiting:
        # Installing the pack refused a cycle; if one is here all the same, nobody in it goes first.
        ident = next((name for name in waiting if all(other in said for other in needs[name])), waiting[0])
        waiting.remove(ident)
        row, held = known[ident], [name for name in needs[ident] if said.get(name) != "active"]
        if held:
            said[ident] = f"left out: it needs {', '.join(held)}"
        elif not row["pinned"]:
            said[ident] = f"left out: {row['state']}"
        elif row["found"].get("active"):
            said[ident] = "active"
        else:
            said[ident] = _activate_member(ctx, row["found"], ident in ns.yes, _extension_consent_screen, HubError)
    for ident, words in said.items():
        ctx.say(f"  {ident}: {words}")
    return 0 if all(words == "active" for words in said.values()) else 1


def _activate_member(ctx, found: dict, yes: bool, screen, hub_error) -> str:
    descriptor = found["descriptor"]
    agreed = screen(argparse.Namespace(preview=False, json=False, yes=yes), ctx, descriptor)
    if agreed is not True:
        return "left out: you did not agree"
    try:
        ctx.client().post("/api/plugins/extensions/consent", {"manifest": descriptor, "revoke": False})
        ctx.client().post("/api/plugins/extensions/activate",
                          {"manifest": descriptor, "package_hash": found["package_hash"]}, timeout=WAIT)
    except hub_error as exc:
        if exc.status in (0, 401, 403):
            raise
        return f"you agreed, but it did not start: {_plain(exc.reason, 300)}"
    return "active"


def _api(ns: argparse.Namespace, ctx) -> int:
    from agents.core.extensions.host_api import contract, render

    found = contract()
    if ns.json:
        ctx.dump(found)
    else:
        for line in render(found):
            ctx.say(line)
    return 0


def run_pack(ns: argparse.Namespace, ctx) -> int:
    return {"show": _pack_show, "activate": _pack_activate, "export": _pack_export, "keygen": _keygen}[ns.pack_action](ns, ctx)


def run(ns: argparse.Namespace, ctx) -> int:
    return {"show": _show, "update": _update, "remove": _remove, "search": _search, "source": _source,
            "api": _api, "rollback": _rollback}[ns.action](ns, ctx)
