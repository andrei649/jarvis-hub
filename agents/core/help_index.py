"""The documentation Nerva shows: one list of pages, read by the Documentation page of the app and by the site that
``scripts/build_docs.py`` makes (H165, H575, H653).

``docs/public-docs.json`` names each page: its slug, which is its address and stays, its title, its file and its group.
A file that it does not name is never read. A page of the manual (``docs/manual/``) opens with lines that say what it is
about: settings, variables, pages, commands and tests. What they name is looked up here. So the table of settings, the
version and the tests behind a page are not typed by hand, and a name that is gone is found by :func:`problems`.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import re
import shlex
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
LIST = "docs/public-docs.json"
MANUAL = "docs/manual/"
MAX_DOC_CHARS = 400_000      # the longest of them, docs/FLAGS.md, passed 256,000 on 2026-12-24
#: The parts every page of the manual has, in this order. Settings and the source of the page follow by themselves.
PARTS = ("What it does", "Example", "Limits")
#: The lines at the top of a page of the manual that hold a list of names.
NAMES = ("pages", "commands", "settings", "variables", "tests")

_SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_FRONT = re.compile(r"---\n(.*?)\n---\n", re.S)
_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_FENCE = re.compile(r"^\s*(```|~~~)")
_CODE_SPAN = re.compile(r"`([^`\n]+)`")
_PLACE = re.compile(r"""<a id="([^"]+)"></a>""")
#: A code span, or a link with its label and target.
_CODE_OR_LINK = re.compile(r"`[^`\n]+`|(!?)\[((?:[^\[\]]|\[[^\[\]]*\])*)\]\(([^()\s]*(?:\([^()\s]*\)[^()\s]*)*)\)")
_WORD = re.compile(r"[\w.-]+")


@dataclass(frozen=True)
class Page:
    slug: str
    title: str
    path: str
    group: str
    summary: str = ""

    @property
    def manual(self) -> bool:
        return self.path.startswith(MANUAL)


@dataclass(frozen=True)
class Catalog:
    groups: tuple[str, ...]
    pages: dict[str, Page]
    #: Slugs that a page had before, and the one it has now.
    moved: dict[str, str] = field(default_factory=dict)
    #: Texts that look private and are not, each with the reason somebody gave.
    allowed: dict[str, str] = field(default_factory=dict)

    def of_file(self, path: str) -> Page | None:
        return next((page for page in self.pages.values() if page.path == path), None)


def catalog(root: Path | None = None) -> Catalog:
    data = json.loads(((root or ROOT) / LIST).read_text(encoding="utf-8"))
    pages: dict[str, Page] = {}
    for row in data["pages"]:
        page = Page(row["slug"], row["title"], row["path"], row["group"], row.get("summary", ""))
        parts = PurePosixPath(page.path).parts
        if (not _SLUG.fullmatch(page.slug) or page.slug in pages or page.group not in data["groups"] or parts[:1] != ("docs",)
                or ".." in parts or not page.path.endswith(".md")):
            raise ValueError(f"{LIST}: the row of {page.slug!r} is not a page with an address, a file and a group of its own")
        pages[page.slug] = page
    return Catalog(tuple(data["groups"]), pages, dict(data.get("moved", {})), {row["text"]: row["why"] for row in data.get("allowed", [])})


def source(page: Page, root: Path | None = None) -> str | None:
    """The file of *page*, or ``None`` when this install does not have it. A link is not followed."""
    path = (root or ROOT) / page.path
    try:
        if path.is_symlink() or not path.is_file():
            return None
        return path.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
    except OSError:
        return None


# ── headings and places ──────────────────────────────────────────────────────


def heading_anchor(text: str) -> str:
    """frontend/src/markdown.tsx headingAnchor, character for character."""
    return re.sub(r"[^a-z0-9_.]+", "-", text.replace("`", "").lower()).strip("-")


def _on_github(title: str) -> str:
    """The name the repository's own page gives the heading. The links in the files are written for it."""
    return re.sub(r"[^\w\- ]", "", re.sub(r"[`*]|\]\([^)]*\)|\[", "", title).strip().lower()).replace(" ", "-")


def lines_outside_code(markdown: str, *, inside: bool = False) -> list[tuple[int, str]]:
    """The numbered lines that are not in a code fence, or with *inside* those that are; the fences themselves left out."""
    out, within, fence = [], [], None
    for number, line in enumerate(markdown.replace("\r\n", "\n").split("\n")):
        opened = _FENCE.match(line)
        if fence is not None:
            if line.strip().startswith(fence):
                fence = None
            else:
                within.append((number, line))
        elif opened:
            fence = opened.group(1)
        else:
            out.append((number, line))
    return within if inside else out


def sections(markdown: str) -> list[dict]:
    """Each heading's anchor, title and the names its code spans document.

    The HUD links a setting straight to the section that names it (a FLAGS.md
    heading such as `llm.execute_code_sessions` (+ `llm.execute_code_image`, …)
    documents four keys). Headings inside code fences are not headings.
    """
    out: list[dict] = []
    seen: dict[str, int] = {}
    for number, line in lines_outside_code(markdown):
        match = _HEADING.match(line)
        if not match:
            continue
        base = heading_anchor(match.group(2))
        count = seen.get(base, 0)
        seen[base] = count + 1
        out.append({"anchor": f"{base}-{count + 1}" if count else base, "title": match.group(2).replace("`", ""),
                    "names": _CODE_SPAN.findall(match.group(2)), "line": number, "level": len(match.group(1))})
    return out


def places(markdown: str) -> dict[str, str]:
    """Every ``#name`` that a link to the page may use, and the one that it has here."""
    out = {name: name for _, line in lines_outside_code(markdown) for name in _PLACE.findall(line)}
    seen: dict[str, int] = {}
    for number, line in lines_outside_code(markdown):
        if match := _HEADING.match(line):
            name = _on_github(match.group(2))
            count = seen.get(name, 0)
            seen[name] = count + 1
            out.setdefault(f"{name}-{count}" if count else name, str(number))
    by_line = {str(row["line"]): row["anchor"] for row in sections(markdown)}
    out = {name: by_line.get(place, place) for name, place in out.items()}
    return {**out, **{anchor: anchor for anchor in by_line.values()}}


def all_places(pages: Catalog, root: Path | None = None) -> dict[str, dict[str, str]]:
    return {slug: places(source(page, root) or "") for slug, page in pages.pages.items()}


# ── a page of the manual ─────────────────────────────────────────────────────


def about(text: str) -> tuple[dict[str, Any], str]:
    """The lines at the top of a page of the manual, and the page without them."""
    head = _FRONT.match(text)
    if not head:
        return {}, text
    facts: dict[str, Any] = {}
    for line in head[1].split("\n"):
        name, _, value = line.partition(":")
        facts[name.strip()] = [part.strip() for part in value.split(",") if part.strip()] if name.strip() in NAMES else value.strip()
    return facts, text[head.end():]


def _setting_rows() -> dict[str, dict]:
    from agents.core.settings_db import DEFAULTS

    return {f"{row['category']}.{row['key']}": row for row in DEFAULTS}


def _variables() -> dict[str, dict]:
    """Each variable under every spelling that the program takes."""
    from agents.core import env_registry

    rows = env_registry.entries()
    return {**{other: row for row in rows.values() for other in row.get("aliases", [])}, **rows}


def _cell(text: object) -> str:
    return " ".join(str(text).split()).replace("|", "\\|")


def _as_shipped(value: object) -> str:
    if isinstance(value, bool):
        return "on" if value else "off"
    if value in ("", None, [], {}):
        return "empty"
    return "`" + (", ".join(map(str, value)) if isinstance(value, list | tuple) else str(value)) + "`"


def _where(facts: dict[str, Any]) -> list[str]:
    named = [("- In the app: ", facts.get("pages")), ("- In a terminal: ", facts.get("commands"))]
    rows = [start + ", ".join(f"`{name}`" for name in names) for start, names in named if names]
    return ["", "## Where it is", "", *rows] if rows else []


def _settings_part(facts: dict[str, Any]) -> list[str]:
    rows, known, variables = [], _setting_rows(), _variables()
    for name in facts.get("settings", []):
        row = known.get(name)
        if row:
            rows.append(f"| `{name}` | {_cell(row['label'])} | {_cell(_as_shipped(row['value']))} |")
    lines = ["", "## Settings", ""]
    if rows:
        lines += ["In **Settings**, or with `nerva config set NAME VALUE`.", "", "| Setting | What it does | As shipped |", "| --- | --- | --- |", *rows]
    more = [f"| `{name}` | {_cell(row['purpose'])} | {_cell(row['default_rule'] or _as_shipped(row['default']))} |"
            for name in facts.get("variables", []) if (row := variables.get(name))]
    if more:
        lines += ["" if rows else "This part has no setting of its own in the app.", *([] if rows else [""]),
                  "In the `.env` file, read when Nerva starts.", "", "| Variable | What it is for | When it is not set |", "| --- | --- | --- |", *more]
    if not rows and not more:
        lines.append("There is nothing to set.")
    return lines


def text_of(page: Page, *, version: str, revision: str = "", root: Path | None = None) -> str | None:
    """What a reader of *page* gets, as Markdown: the file, and for the manual what is looked up for it."""
    raw = source(page, root)
    if raw is None or not page.manual:
        return raw
    facts, body = about(raw)
    built = f"Nerva {version}" + (f", revision `{revision}`" if revision else "")
    tests = ", ".join(f"`{name}`" for name in facts.get("tests", []))
    return "\n".join((body.rstrip("\n"), *_where(facts), *_settings_part(facts), "", "## Where this comes from", "",
                      f"This page describes {built}. What it says is held by these tests of the program: {tests}. They run on every change; "
                      "the page does not say how the last run ended.", ""))


# ── links ────────────────────────────────────────────────────────────────────


def _target(page: Page, link: str) -> tuple[str, str]:
    """The file below the install root that a relative *link* of *page* means, and the place in it."""
    path, _, place = link.partition("#")
    if not path:
        return page.path, place
    parts: list[str] = []
    for part in (PurePosixPath(page.path).parent / path).parts:
        if part == "..":
            parts = parts[:-1]
        elif part != ".":
            parts.append(part)
    return "/".join(parts), place


def _is_relative(link: str) -> bool:
    return not re.match(r"[a-z][a-z0-9+.-]*:|//|/", link, re.I)


def relink(markdown: str, page: Page, pages: Catalog, known: dict[str, dict[str, str]], href: Callable[[str, str], str]) -> str:
    """*markdown* with each link to a listed page led to ``href(slug, place)``, and each to another file
    of the repository left as its words: a reader has the pages and not the repository. *known* is
    :func:`all_places`."""
    outside = {number for number, _ in lines_outside_code(markdown)}

    def swap(found: re.Match) -> str:
        image, label, link = found[1], found[2], found[3]
        if label is None or not _is_relative(link):
            return found[0]
        path, place = _target(page, link)
        other = pages.of_file(path)
        if other is None or image:
            return label
        return f"[{label}]({href(other.slug, known.get(other.slug, {}).get(place, place))})"

    lines = markdown.split("\n")
    return "\n".join(_CODE_OR_LINK.sub(swap, line) if number in outside else line for number, line in enumerate(lines))


def problems(root: Path | None = None) -> list[str]:
    """What would mislead a reader: a page that is gone, a link into nothing, a name that the program does not have."""
    base, pages = root or ROOT, catalog(root)
    texts = {slug: source(page, base) for slug, page in pages.pages.items()}
    found = [f"{pages.pages[slug].path}: is not there" for slug, text in texts.items() if text is None]
    found += [f"{LIST}: {old} is said to have become {new}, which is no page" for old, new in pages.moved.items() if new not in pages.pages or old in pages.pages]
    anchors = {slug: places(text or "") for slug, text in texts.items()}
    for slug, text in texts.items():
        page = pages.pages[slug]
        for number, line in lines_outside_code(text or ""):
            for link in (match[3] for match in _CODE_OR_LINK.finditer(line) if match[2] is not None and _is_relative(match[3])):
                path, place = _target(page, link)
                other = pages.of_file(path)
                if other and place and place not in anchors[other.slug]:
                    found.append(f"{page.path}:{number + 1}: {link} leads to no place in {path}")
                elif not other and not (base / path).exists():
                    found.append(f"{page.path}:{number + 1}: {link} leads to no file")
        if page.manual and text is not None:
            found += _manual_problems(page, text, base)
    return found


def _manual_problems(page: Page, text: str, root: Path) -> list[str]:
    facts, body = about(text)
    titles = [row["title"] for row in sections(body) if row["level"] == 2]
    found = [f"{page.path}: has no part called {part!r}, or not in its place" for n, part in enumerate(PARTS) if titles[n:n + 1] != [part]]
    known = {"settings": set(_setting_rows()), "variables": set(_variables()), "pages": _addresses(root)}
    found += [f"{page.path}: {name} is none of the program's {kind}" for kind, names in known.items() for name in facts.get(kind, []) if name not in names]
    found += [f"{page.path}: there is no command `{name}`" for name in facts.get("commands", []) if not _is_a_command(name)]
    above = text[:len(text) - len(body)].count("\n") + 1
    found += [f"{page.path}:{above + number}: Nerva does not understand `{said}`" for number, said in _shown_commands(body) if not _is_understood(said)]
    tests = facts.get("tests", [])
    found += [] if tests else [f"{page.path}: names no test"]
    found += [f"{page.path}: the test {name} is not there" for name in tests if not (root / name).is_file()]
    return found


def _is_a_command(name: str) -> bool:
    """``nerva jobs list``: a family of the command, and one of its actions when it has any."""
    from agents.cli.nerva import build_parser, command_tree

    first, *words = name.split()
    tree = command_tree(build_parser())
    return first == "nerva" and bool(words) and words[0] in tree and (len(words) == 1 or not tree[words[0]] or words[1] in tree[words[0]])


def _shown_commands(body: str) -> list[tuple[int, str]]:
    """What a page tells the reader to type: ``nerva …`` and a chat's ``/name …``, on a line of a code fence or in a code span."""
    whole = [(number, line.strip()) for number, line in lines_outside_code(body, inside=True)]
    spans = [(number, said) for number, line in lines_outside_code(body) for said in _CODE_SPAN.findall(line)]
    return [(number, said) for number, said in (*whole, *spans) if re.match(r"nerva\s|/[a-z][a-z-]*(?:\s|$)", said)]


def _is_understood(said: str) -> bool:
    """Whether the program takes the command as it is written, options and all."""
    if said.startswith("/"):
        from agents.cli.repl import LOCAL_COMMANDS  # `nerva chat -i` runs these itself
        from agents.core.commands import build_default_registry

        name = said.split()[0]
        return name in LOCAL_COMMANDS or build_default_registry().get(name[1:]) is not None
    from agents.cli.nerva import build_parser

    try:
        words = shlex.split(re.split(r"\s(?:\||>|<|&&)\s", said)[0], comments=True)
        with contextlib.redirect_stderr(io.StringIO()):
            build_parser().parse_args(words[1:])
    except (SystemExit, ValueError):
        return False
    return True


def _addresses(root: Path) -> set[str]:
    path = root / "desktop/src-tauri/hud-routes.json"
    return set(json.loads(path.read_text(encoding="utf-8"))["main"]) if path.is_file() else set()


# ── finding something ────────────────────────────────────────────────────────


def plain(markdown: str) -> str:
    """The words of *markdown*, without its marks."""
    text = re.sub(r"^\s*(?:```|~~~).*$|^\s*\|?(?:\s*:?-{3,}:?\s*\|)+\s*:?-*:?\s*$|" + _PLACE.pattern, "", markdown, flags=re.M)
    text = _CODE_OR_LINK.sub(lambda found: found[0].strip("`") if found[2] is None else found[2], text)
    return " ".join(re.sub(r"^\s*(?:#{1,6}|>|[-*+]|\d+\.)\s+|\*\*|__|\|", " ", text, flags=re.M).split())


def pieces(page: Page, text: str) -> list[dict]:
    """*text* cut at its headings: what a search answers with."""
    lines, heads = text.split("\n"), sections(text)
    cuts = [*heads, {"line": len(lines)}]
    own = {"slug": page.slug, "page": page.title, "manual": page.manual}
    out = [{**own, "anchor": "" if row["level"] == 1 else row["anchor"], "title": row["title"],
            "text": plain("\n".join(lines[row["line"] + 1:cuts[n + 1]["line"]]))} for n, row in enumerate(heads)]
    if not heads or heads[0]["line"] > 0:
        out.insert(0, {**own, "anchor": "", "title": page.title, "text": plain("\n".join(lines[:cuts[0]["line"]]))})
    return out


@dataclass(frozen=True)
class Reading:
    """A page as somebody reads it: its text, the text cut for a search, and one sentence about it."""

    page: Page
    text: str
    parts: list[dict]
    summary: str


def reading(page: Page, text: str) -> Reading:
    parts = pieces(page, text)
    first = next((part["text"] for part in parts if part["text"]), "")
    cut = re.match(r".{20,240}?[.!?](?=\s|$)", first)
    return Reading(page, text, parts, page.summary or (cut[0] if cut else first[:200]))


def search(parts: list[dict], query: str, limit: int = 20) -> list[dict]:
    """The parts that hold every word of *query*, best first; when none does, those with most of them. A page of the
    manual goes before a guide that says the words as often: it is where a reader starts."""
    words = list(dict.fromkeys(word.casefold().strip(".-") for word in _WORD.findall(query)[:12]))
    words = [word for word in words if word]
    if not words:
        return []
    scored = []
    for order, part in enumerate(parts):
        page, title, text = (part[key].casefold() for key in ("page", "title", "text"))
        hits = [6 * (word in title) + 3 * (word in page) + min(4, text.count(word)) for word in words]
        have = sum(hit > 0 for hit in hits)
        if have:
            scored.append((have, sum(hits) + 5 * part["manual"], -order, part))
    most = max((row[0] for row in scored), default=0)
    scored = sorted((row for row in scored if row[0] == most and (most == len(words) or most * 2 >= len(words))), key=lambda row: row[1:3], reverse=True)
    return [{**{key: part[key] for key in ("slug", "page", "anchor", "title")}, "snippet": _around(part["text"], words)}
            for *_, part in scored[:max(0, limit)]]


def _around(text: str, words: list[str], size: int = 180) -> str:
    folded = text.casefold()
    at = min((spot for word in words if (spot := folded.find(word)) >= 0), default=0)
    start = max(0, text.rfind(" ", 0, max(0, at - size // 3)) + 1) if at > size // 3 else 0
    cut = text[start:start + size]
    return ("… " if start else "") + (cut if start + size >= len(text) else cut.rsplit(" ", 1)[0] + " …")


# ── for a program that reads them ────────────────────────────────────────────


def index(book: list[Reading], *, version: str, revision: str = "", href: Callable[[str, str], str]) -> dict:
    """Every page with its address, its parts and the digest of its text."""
    return {"schema": 1, "product": "Nerva", "version": version, "revision": revision, "pages": [
        {"slug": read.page.slug, "title": read.page.title, "group": read.page.group, "summary": read.summary,
         "url": href(read.page.slug, ""), "sha256": hashlib.sha256(read.text.encode("utf-8")).hexdigest(),
         "sections": [{"title": part["title"], "url": href(read.page.slug, part["anchor"])} for part in read.parts if part["anchor"]]}
        for read in book]}


def llms(book: list[Reading], groups: tuple[str, ...], *, version: str, href: Callable[[str, str], str]) -> str:
    """The list of pages for a language model, in the form of llms.txt."""
    lines = ["# Nerva", "", f"> A local-first personal assistant that asks before it acts. Documentation of version {version}.", ""]
    for group in groups:
        rows = [f"- [{read.page.title}]({href(read.page.slug, '')}): {read.summary}" for read in book if read.page.group == group]
        lines += [f"## {group}", "", *rows, ""] if rows else []
    return "\n".join(lines)
