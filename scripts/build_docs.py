#!/usr/bin/env python3
"""Make the documentation site of one version: searchable pages, addresses that stay, and an index for programs (H653, H575).

    python scripts/build_docs.py                      # into dist/docs
    python scripts/build_docs.py --out DIR
    python scripts/build_docs.py --check              # only look for what would stop it
    python -m http.server --directory dist/docs       # read it at http://127.0.0.1:8000

``docs/public-docs.json`` names the pages; a file it does not name is never read. The site of a version lies in a
folder of that name, so earlier versions stay beside it, and ``latest`` is the newest one built. The same files and
the same version give the same bytes.

Nothing is written when a link leads nowhere, when a page of the manual names something the program does not have, or
when a text looks private. Such a text is named by its file and line and never repeated. A text that only looks
private goes into the list's ``allowed``, with the reason. This script sends nothing: to put the folder on the web is
a decision of the owner and a step of its own (docs/RELEASE.md).
"""

from __future__ import annotations

import argparse
import html
import json
import re
import shutil
import subprocess  # nosec B404 - git with a fixed list of arguments, no shell
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agents.core import help_index  # noqa: E402
from agents.core.help_index import Catalog, Reading  # noqa: E402

if __package__:
    from .docs_html import render
else:
    from docs_html import render

ASSETS = Path(__file__).resolve().parent / "docs_site"
_VERSION = re.compile(r"\d+\.\d+\.\d+(?:[-.][A-Za-z0-9.]+)?")
#: Names that stand for anybody's.
_ANYBODY = {"you", "your-name", "yourname", "name", "me", "user", "username", "someone", "<you>", "<user>", "<name>", "%username%", "nerva", "runner"}
_PRIVATE = (
    ("an e-mail address", re.compile(r"[\w.+-]+@(?!example\.(?:com|org|net)\b|(?:[\w-]+\.)*example\b)[\w-]+(?:\.[\w-]+)*\.[A-Za-z]{2,}\b")),
    ("a folder of one person", re.compile(r"""(?:(?<![\w/])/(?:home|Users)/|\b[A-Za-z]:[\\/]+[Uu]sers[\\/]+)([^\s/\\`'"()|,;]+)""")),
    ("a computer in somebody's network", re.compile(
        r"\b(?:10(?:\.\d{1,3}){3}|192\.168(?:\.\d{1,3}){2}|172\.(?:1[6-9]|2\d|3[01])(?:\.\d{1,3}){2}|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])(?:\.\d{1,3}){2})\b")),
    ("a paper that is not for readers", re.compile(
        r"OWNER_TASKS|BACKLOG|\bdocs/(?:business|decisions|handoff|qa-runs|meetings|research)/|\bmarketing/")),
)
#: A part of a word chain that no person would write: long, and of letters and digits or of both cases.
_NOT_A_WORD = re.compile(r"(?=[^\d]*\d)(?=[^A-Za-z]*[A-Za-z])[A-Za-z0-9+=]{16,}|(?=[^A-Z]*[A-Z])(?=[^a-z]*[a-z])[A-Za-z0-9+=]{24,}")


def private_lines(name: str, text: str, allowed: dict[str, str], first: int = 1) -> list[str]:
    """``file:line: looks like …`` for each line of *text*, which begins at line *first* of the file, that
    should not leave the repository."""
    from agents.core.security.scanner import SecretScanner

    scan, found = SecretScanner().scan, []
    for number, line in enumerate(text.split("\n"), first):
        for kept in allowed:
            line = line.replace(kept, "")
        kinds = [kind for kind, rule in _PRIVATE for match in rule.finditer(line)
                 if not (match.lastindex and match[1].casefold().rstrip(".") in _ANYBODY)]
        if any(hit.pattern_name != "high_entropy_secret" or any(map(_NOT_A_WORD.fullmatch, re.split(r"[-_/.]", hit.matched_text)))
               for hit in scan(line).findings):
            kinds.append("a key or a password")
        found += [f"{name}:{number}: looks like {kind}" for kind in dict.fromkeys(kinds)]
    return found


def _revision(root: Path) -> str:
    done = subprocess.run(["git", "rev-parse", "--short=12", "HEAD"], cwd=root, capture_output=True, text=True, check=False)  # nosec B603 B607
    return done.stdout.strip() if done.returncode == 0 else ""


def read_all(root: Path, version: str, revision: str) -> tuple[Catalog, list[Reading], list[str]]:
    """Every page as the site shows it, and what is wrong with the pages."""
    pages = help_index.catalog(root)
    wrong = help_index.problems(root)
    if wrong:
        return pages, [], wrong
    known, book = help_index.all_places(pages, root), []
    for page in pages.pages.values():
        text = help_index.text_of(page, version=version, revision=revision, root=root)
        text = help_index.relink(text, page, pages, known, lambda slug, place: f"../{slug}/" + (f"#{place}" if place else ""))
        file = help_index.source(page, root)
        above = file[:len(file) - len(help_index.about(file)[1])].count("\n") if page.manual else 0
        wrong += private_lines(page.path, text, pages.allowed, 1 + above)
        book.append(help_index.reading(page, text))
    unused = [text for text in pages.allowed if not any(text in (help_index.source(page, root) or "") for page in pages.pages.values())]
    return pages, book, wrong + [f"{help_index.LIST}: an allowed text is on no page any more ({pages.allowed[text]})" for text in unused]


def site(pages: Catalog, book: list[Reading], version: str, revision: str) -> dict[str, str]:
    """The files of one version: path below its folder → content."""
    def address(slug: str, place: str) -> str:
        return f"{slug}/" + (f"#{place}" if place else "")

    out = {f"assets/{path.name}": path.read_text(encoding="utf-8") for path in sorted(ASSETS.iterdir())}
    out["index.json"] = json.dumps(help_index.index(book, version=version, revision=revision, href=address), ensure_ascii=False, indent=1) + "\n"
    out["search.json"] = json.dumps({"version": version, "parts": [part for read in book for part in read.parts]}, ensure_ascii=False) + "\n"
    out["llms.txt"] = help_index.llms(book, pages.groups, version=version, href=lambda slug, _place: f"{slug}/")
    out["llms-full.txt"] = out["llms.txt"] + "\n\n" + "\n\n".join(read.text for read in book)
    out["index.html"] = _page(pages, None, version, revision, _front(pages, book, version))
    for read in book:
        anchors = iter([row["anchor"] for row in help_index.sections(read.text)])
        out[f"{read.page.slug}/index.html"] = _page(pages, read, version, revision, render(read.text, anchors))
        out[f"{read.page.slug}/index.md"] = read.text
    for old, new in pages.moved.items():
        out[f"{old}/index.html"] = _elsewhere(f"../{new}/", pages.pages[new].title)
    return out


def _front(pages: Catalog, book: list[Reading], version: str) -> str:
    parts = [f"<h1>Nerva {html.escape(version)}</h1>", "<p>A personal assistant that runs on your own computer and asks before it acts.</p>"]
    for group in pages.groups:
        rows = [f'<li><a href="{read.page.slug}/">{html.escape(read.page.title)}</a><br>{html.escape(read.summary)}</li>' for read in book if read.page.group == group]
        parts += [f"<h2>{html.escape(group)}</h2>", "<ul>", *rows, "</ul>"] if rows else []
    parts.append('<h2>For programs</h2><p><a href="index.json">index.json</a> lists every page with its parts and a digest of its text, '
                 '<a href="llms.txt">llms.txt</a> is the same list for a language model and <a href="llms-full.txt">llms-full.txt</a> the whole text. '
                 "Each page has its Markdown beside it, as <code>index.md</code>.</p>")
    return "\n".join(parts)


def _page(pages: Catalog, read: Reading | None, version: str, revision: str, body: str) -> str:
    up, slug = ("../", read.page.slug) if read else ("", "")
    title = f"{read.page.title} · Nerva {version}" if read else f"Nerva {version}: documentation"
    groups = []
    for group in pages.groups:
        rows = [f'<li><a href="{up}{page.slug}/"{" aria-current=page" if page.slug == slug else ""}>{html.escape(page.title)}</a></li>'
                for page in pages.pages.values() if page.group == group]
        groups += [f"<h2>{html.escape(group)}</h2><ul>{''.join(rows)}</ul>"] if rows else []
    heads = [row for row in help_index.sections(read.text) if row["level"] == 2] if read else []
    here = "<h2>On this page</h2><ul>" + "".join(f'<li><a href="#{html.escape(row["anchor"])}">{html.escape(row["title"])}</a></li>' for row in heads) + "</ul>" if heads else ""
    built = f"Nerva {html.escape(version)}" + (f", revision {html.escape(revision)}" if revision else "")
    return "\n".join((
        "<!doctype html>", f'<html lang="en" data-root="{up}" data-version="{html.escape(version)}" data-slug="{slug + "/" if slug else ""}">', "<head>",
        '<meta charset="utf-8">', '<meta name="viewport" content="width=device-width, initial-scale=1">', f"<title>{html.escape(title)}</title>",
        f'<meta name="description" content="{html.escape(read.summary if read else "Documentation of Nerva")}">',
        f'<link rel="stylesheet" href="{up}assets/docs.css">', f'<script src="{up}assets/docs.js" defer></script>', "</head>", "<body>",
        '<a class="skip" href="#content">Skip to the page</a>',
        f'<header><a href="{up or "./"}">Nerva documentation</a><span id="versions">version {html.escape(version)}</span>'
        '<form class="find" role="search"><label for="q" hidden>Search the documentation</label>'
        '<input id="q" type="search" placeholder="Search the documentation" autocomplete="off"><ul id="found" aria-live="polite"></ul></form></header>',
        f'<div class="sheet"><nav aria-label="Pages">{"".join(groups)}</nav>', '<main id="content">', body, f"<footer>{built}</footer>", "</main>",
        f'<aside aria-label="On this page">{here}</aside></div>', "</body>", "</html>", ""))


def _elsewhere(link: str, title: str) -> str:
    return (f'<!doctype html>\n<html lang="en"><head><meta charset="utf-8"><title>Moved</title><meta http-equiv="refresh" content="0; url={html.escape(link)}">'
            f'<link rel="canonical" href="{html.escape(link)}"></head><body><p>This page is now <a href="{html.escape(link)}">{html.escape(title)}</a>.</p></body></html>\n')


def _newest_first(versions: list[str]) -> list[str]:
    return sorted(versions, key=lambda name: ([int(part) for part in re.findall(r"\d+", name.split("-")[0])], "-" not in name, name), reverse=True)


def write(files: dict[str, str], out: Path, version: str) -> None:
    """Put the version into *out*, whole or not at all, and lead ``latest`` and the start page to the newest one."""
    out.mkdir(parents=True, exist_ok=True)
    others = [path.name for path in out.iterdir() if path.is_dir() and _VERSION.fullmatch(path.name) and path.name != version]
    versions = _newest_first([version, *others])
    with tempfile.TemporaryDirectory(prefix=".building-", dir=out) as staged:
        made = Path(staged) / version
        for name, content in files.items():
            path = made / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8", newline="\n")
        for target in (version, "latest") if versions[0] == version else (version,):
            fresh = Path(staged) / f"fresh-{target}"
            shutil.copytree(made, fresh)
            shutil.rmtree(out / target, ignore_errors=True)
            fresh.replace(out / target)
    (out / "versions.json").write_text(json.dumps({"latest": versions[0], "versions": versions}) + "\n", encoding="utf-8", newline="\n")
    (out / "index.html").write_text(_elsewhere("latest/", f"Nerva {versions[0]}"), encoding="utf-8", newline="\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=ROOT / "dist" / "docs", help="where the site goes (default: dist/docs)")
    parser.add_argument("--version", help="the version the pages describe (default: the program's)")
    parser.add_argument("--revision", help="the revision the pages come from (default: this checkout's)")
    parser.add_argument("--check", action="store_true", help="write nothing; end with 1 when something would stop the build")
    parser.add_argument("--root", type=Path, default=ROOT, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    version = args.version or json.loads((ROOT / "project-status.json").read_text(encoding="utf-8"))["version"]
    if not _VERSION.fullmatch(version):
        print(f"{version!r} is not a version such as 1.2.0", file=sys.stderr)
        return 2
    revision = args.revision if args.revision is not None else _revision(args.root)
    pages, book, wrong = read_all(args.root, version, revision)
    if wrong:
        print("\n".join(wrong), file=sys.stderr)
        print(f"{len(wrong)} thing{'s' if len(wrong) != 1 else ''} to put right; nothing was written", file=sys.stderr)
        return 1
    files = site(pages, book, version, revision)
    if args.check:
        print(f"{len(book)} pages, nothing in the way")
        return 0
    write(files, args.out, version)
    print(f"wrote {len(book)} pages of version {version} to {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
