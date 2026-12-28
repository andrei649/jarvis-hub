"""A colour theme made for VS Code, read as data and fitted to Nerva (H212).

An installed theme is the same thing as one the owner makes (``owner_theme.py``): ``#rrggbb`` for a
few named surfaces over the Ledger look. Everything else of a VS Code theme is left where it is: its
error, warning, button and link colours, because here those say what a danger, a state or a
signature is, and its code, pictures and scripts, because a theme needs none.

An extension package (``.vsix``) is a zip. It is opened in memory, two kinds of file are read from
it (``package.json`` with the licence beside it, and the colour themes that it lists), and nothing
is written to the disk or run.

A theme for an editor is not drawn for Nerva's states, so a colour on which one of them, or a word,
could not be read is moved towards black, white, the ground or the text until it can, and a line that
would be louder than the words is made quieter. What was moved is part of the answer: the owner sees the result before anything is kept.
"""
from __future__ import annotations

import functools
import hashlib
import io
import json
import re
import unicodedata
from collections.abc import Callable, Iterable, Mapping

from agents.core.archive_safe import ArchiveLimits, ArchiveRejected, ZipMemberReader
from agents.core.owner_theme import NAME_LIMIT, ThemeRefused, apart, contrast, css, judge, looks

BASE = "ledger"
PACKAGE_LIMIT = 10 * 1024 * 1024
THEME_LIMIT = 1024 * 1024
THEMES_LIMIT = 120                  # of one extension; the largest known collections stay under it
LICENCE_LIMIT = 6000                # letters of it shown before installing
_ARCHIVE = ArchiveLimits(max_members=5000, max_bytes=100 * 1024 * 1024)

# Each surface and the VS Code colours it can come from, the first one present wins.
_FROM = {
    "bg": ("editor.background",),
    "text": ("editor.foreground", "foreground"),
    "bg-2": ("list.hoverBackground",),
    "bg-3": ("list.inactiveSelectionBackground", "list.activeSelectionBackground"),
    "sheet": ("sideBar.background", "editorWidget.background"),
    "sheet-2": ("editorWidget.background", "dropdown.background"),
    "field-bg": ("input.background",),
    "text-2": ("sideBar.foreground", "foreground"),
    "text-3": ("descriptionForeground", "tab.inactiveForeground"),
    "rule": ("panel.border", "sideBar.border", "editorGroup.border"),
    "rule-field": ("input.border",),
    "focus": ("focusBorder",),
    "selection": ("editor.selectionBackground", "selection.background"),
}
_KEYS = frozenset(key for keys in _FROM.values() for key in keys)
_GROUNDS = ("bg", "bg-2", "sheet", "sheet-2")
_STATES = ("ok", "warn", "bad", "info", "cloud")
_WASHES = ("accent-wash", "ok-wash", "warn-wash", "bad-wash")
_BLACK, _WHITE = "#000000", "#ffffff"
# A little above what owner_theme asks for, so that rounding never decides.
_WORDS, _EDGES, _APART = 4.55, 3.05, 0.052


class ImportRefused(ValueError):
    """Nothing can be made of this file. ``code`` says why."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


# ── reading ────────────────────────────────────────────────────────
# A string is matched whole first, so nothing inside one is taken for a comment. Each alternative
# also ends at the end of the text: a string that never closes is walked over once, not from every quote.
_STRING = r'"(?:[^"\\]|\\.)*(?:"|\\?\Z)'
_COMMENT = re.compile(_STRING + r"|//[^\r\n]*|/\*.*?(?:\*/|\Z)", re.DOTALL)
_COMMA = re.compile(_STRING + r"|,(?=\s*[}\]])", re.DOTALL)


def _jsonc(raw: bytes) -> dict:
    """The object in *raw*: JSON with comments and trailing commas, as VS Code reads it."""
    try:
        text = raw.decode("utf-8-sig")
        text = _COMMENT.sub(lambda match: match[0] if match[0][0] == '"' else " ", text)
        value = json.loads(_COMMA.sub(lambda match: match[0] if match[0][0] == '"' else "", text))
    except (ValueError, RecursionError):
        raise ImportRefused("not_a_theme") from None
    if not isinstance(value, dict):
        raise ImportRefused("not_a_theme")
    return value


def _words(value: object, limit: int) -> str:
    """Text of the file as one line, without control, direction or invisible characters."""
    if not isinstance(value, str):
        return ""
    line = " ".join(value[:4 * limit + 64].split())
    return "".join(char for char in line if unicodedata.category(char)[0] != "C")[:limit].strip()


_COLOUR = re.compile(r"#(?:[0-9a-f]{3,4}|[0-9a-f]{6}|[0-9a-f]{8})")


def _mix(one: str, other: str, part: float) -> str:
    """*one* with *part* of *other* in it."""
    pairs = ((int(one[at:at + 2], 16), int(other[at:at + 2], 16)) for at in (1, 3, 5))
    return "#" + "".join(f"{round(a + (b - a) * part):02x}" for a, b in pairs)


def _colour(value: object, under: str | None) -> str | None:
    """A VS Code colour as ``#rrggbb``; one that is partly clear is laid on *under*."""
    text = value.strip().lower() if isinstance(value, str) and len(value) < 40 else ""
    if not _COLOUR.fullmatch(text):
        return None
    digits = text[1:]
    if len(digits) < 6:
        digits = "".join(digit * 2 for digit in digits)
    solid, clear = f"#{digits[:6]}", int(digits[6:] or "ff", 16) / 255
    return solid if clear == 1 or under is None else _mix(under, solid, clear)


# ── fitting ────────────────────────────────────────────────────────
def _towards(colour: str, *targets: str) -> Iterable[str]:
    """*colour*, then ever more of each target, up to the target itself."""
    yield colour
    for target in targets:
        for step in range(1, 41):
            yield _mix(colour, target, step / 40)


def _first(fits: Callable[[str], bool], colours: Iterable[str]) -> str:
    """The first colour that fits; the last one when none does, and the judge then refuses it."""
    colour = ""
    for colour in colours:
        if fits(colour):
            break
    return colour


def _fit(given: Mapping[str, str], fixed: Mapping[str, str], dark: bool) -> dict[str, str]:
    """A colour for each surface: the theme's own where it can be read, else the nearest that can."""
    far = _WHITE if dark else _BLACK
    meaning = [fixed[role] for role in ("accent-text", *_STATES)]
    signs = [fixed[role] for role in ("accent", "stop")]

    def ground(colour: str) -> bool:
        return all(contrast(colour, word) >= _WORDS for word in meaning) and contrast(colour, fixed["stop"]) >= _EDGES

    def own(colour: str) -> bool:           # not to be taken for a signature, the stop or a state
        return all(apart(colour, sign) >= _APART for sign in (*signs, *(fixed[state] for state in _STATES)))

    out: dict[str, str] = {}
    near = _BLACK if dark else _WHITE
    bg = out["bg"] = _first(ground, _towards(given["bg"], near))
    ink = given.get("text", far)
    for role, part in (("sheet", .03), ("sheet-2", .06)):
        out[role] = _first(ground, _towards(given.get(role) or _mix(bg, ink, part), bg))
    # What the pointer is on has to be seen, on a page that is as light or dark as it may be too.
    out["bg-2"] = _first(lambda c: ground(c) and apart(c, bg) >= .012,
                         (*_towards(given.get("bg-2") or _mix(bg, ink, .05), bg), *_towards(bg, far), *_towards(bg, near)))
    papers = [out[role] for role in _GROUNDS]

    def readable(colour: str, on: Iterable[str]) -> bool:
        return all(contrast(colour, paper) >= _WORDS for paper in on)

    # What is pressed or chosen has to stand out from the page, with the words on it still readable:
    # pale words leave no room for that, so they are made stronger until there is some.
    pressed = (*_towards(given.get("bg-3") or _mix(bg, ink, .1), bg), *_towards(bg, ink), *_towards(bg, far))
    pressed = [colour for colour in pressed if own(colour) and all(apart(colour, one) >= .022 for one in papers)]
    text = ""
    for text in _towards(ink, far):
        if own(text) and readable(text, papers) and readable(text, (fixed[wash] for wash in _WASHES)):
            out["bg-3"] = next((colour for colour in pressed if readable(text, (colour,))), "")
            if out["bg-3"]:
                break
    if not out.get("bg-3"):
        raise ImportRefused("unreadable")
    out["text"] = text
    out["field-bg"] = _first(lambda c: readable(text, (c,)) and own(c), _towards(given.get("field-bg") or out["sheet"], bg))
    out["selection"] = _first(lambda c: readable(text, (c,)) and own(c), _towards(given.get("selection") or _mix(bg, text, .2), bg))
    written_on = (*papers, out["field-bg"])
    for role, part in (("text-2", .2), ("text-3", .4)):
        out[role] = _first(lambda c: own(c) and readable(c, written_on),
                           _towards(given.get(role) or _mix(text, bg, part), text))
    for role, part in (("rule-field", .45), ("focus", .8)):
        out[role] = _first(lambda c: own(c) and all(contrast(c, one) >= _EDGES for one in written_on),
                           _towards(given.get(role) or _mix(bg, text, part), text))
    # A line is seen and stays quieter than the edge of a field: an editor may frame its panels in its loudest colour.
    lines = (*_towards(given.get("rule") or _mix(bg, text, .12), bg), *_towards(bg, text))
    out["rule"] = _first(lambda c: own(c) and contrast(c, bg) <= 2 and all(apart(c, one) >= .03 for one in (bg, out["sheet"])), lines)
    out["rule-2"] = _first(own, _towards(_mix(bg, text, .22), text))
    out["rule-heavy"] = _first(own, _towards(_mix(bg, text, .55), text))
    return out


def from_vscode(document: Mapping, name: str = "") -> dict:
    """What Nerva can use of a VS Code colour theme, as the owner is shown it before installing."""
    colours = document.get("colors")
    if not isinstance(colours, Mapping):
        raise ImportRefused("not_a_theme")
    bg = _colour(colours.get("editor.background"), None)
    if bg is None:                          # also a theme that only says which other file it changes
        raise ImportRefused("no_background")
    given, unread = {"bg": bg}, []
    for role, keys in _FROM.items():
        for key in keys:
            value = _colour(colours.get(key), bg)
            if value is not None:
                given.setdefault(role, value)
                break
            if colours.get(key) is not None and key not in unread:
                unread.append(key)
    dark = contrast(bg, _WHITE) > contrast(bg, _BLACK)      # by the page's colour, whatever the file says it is
    scheme = "dark" if dark else "light"
    fitted = _fit(given, _fixed(scheme), dark)
    label = _words(name, NAME_LIMIT) or _words(document.get("name"), NAME_LIMIT) or "Imported theme"
    try:
        theme = judge({"name": label, "base": BASE, "colours": {scheme: fitted}, "fonts": {}, "shape": "theme"})
    except ThemeRefused:
        raise ImportRefused("unreadable") from None
    identity = hashlib.sha256(json.dumps(theme, sort_keys=True).encode("utf-8")).hexdigest()[:12]
    theme = {"id": identity, **theme}
    return {
        "id": identity, "name": label, "scheme": scheme, "base": BASE, "css": css(theme), "theme": theme,
        "changed": [{"role": role, "from": given[role], "to": fitted[role]}
                    for role in fitted if role in given and apart(given[role], fitted[role]) >= .02],
        "unused": sum(1 for key in colours if key not in _KEYS), "unread": unread,
    }


@functools.cache
def _fixed(scheme: str) -> dict[str, str]:
    """The colours of the look that a theme cannot change, each as a value."""
    colours = looks()[BASE][scheme]

    def value(role: str) -> str:
        while colours[role].startswith("="):
            role = colours[role][1:]
        return colours[role]
    return {role: value(role) for role in ("accent", "accent-text", "stop", *_STATES, *_WASHES)}


# ── files ──────────────────────────────────────────────────────────
def _member(path: object) -> str:
    """Where a path of ``package.json`` lies in the package; the reader refuses one that leads out."""
    parts = [part for part in str(path or "").replace("\\", "/").split("/") if part not in ("", ".")]
    return "/".join(("extension", *parts))


def _package(raw: bytes) -> dict:
    try:
        with ZipMemberReader(io.BytesIO(raw), limits=_ARCHIVE) as archive:
            about = _jsonc(archive.read("extension/package.json", limit=THEME_LIMIT))
            contributed = about.get("contributes")
            listed = contributed.get("themes") if isinstance(contributed, Mapping) else None
            listed = [entry for entry in listed if isinstance(entry, Mapping)] if isinstance(listed, list) else []
            if not listed:
                raise ImportRefused("no_themes")
            themes, left = [], []
            for entry in listed[:THEMES_LIMIT]:
                label = _words(entry.get("label"), NAME_LIMIT)
                file = _member(entry.get("path"))
                if not label or label.startswith("%"):      # a name kept in another file of the package
                    label = _words(file.rsplit("/", 1)[-1].rsplit(".", 1)[0], NAME_LIMIT)
                try:
                    themes.append(from_vscode(_jsonc(archive.read(file, limit=THEME_LIMIT)), label))
                except ArchiveRejected:
                    left.append({"name": label, "why": "unsafe_archive"})
                except ImportRefused as refused:
                    left.append({"name": label, "why": refused.code})
            licence = next((name for name in archive.names() if re.fullmatch(
                r"extension/licen[cs]e(?:[.-][\w.-]{1,20})?", name, re.IGNORECASE)), None)
            terms = archive.read(licence, limit=THEME_LIMIT).decode("utf-8", "replace") if licence else ""
    except ArchiveRejected:
        raise ImportRefused("unsafe_archive") from None
    terms = "".join(char for char in terms if char == "\n" or unicodedata.category(char)[0] != "C")
    return {
        "extension": f"{_words(about.get('publisher'), 64)}.{_words(about.get('name'), 100)}".strip("."),
        "version": _words(about.get("version"), 40), "licence": _words(about.get("license"), 80),
        "terms": terms[:LICENCE_LIMIT], "terms_cut": len(terms) > LICENCE_LIMIT,
        "themes": themes, "left": left, "more": max(0, len(listed) - THEMES_LIMIT),
    }


def read(raw: bytes, source: str = "file") -> dict:
    """The themes in a file the owner chose or asked for: a ``.vsix`` package or one colour theme."""
    if len(raw) > PACKAGE_LIMIT:
        raise ImportRefused("too_large")
    if raw[:2] == b"PK":
        found = _package(raw)
    elif len(raw) > THEME_LIMIT:
        raise ImportRefused("too_large")
    else:
        found = {"extension": "", "version": "", "licence": "", "terms": "", "terms_cut": False,
                 "themes": [from_vscode(_jsonc(raw))], "left": [], "more": 0}
    return {"source": source, **found}


# ── the VS Code Marketplace ────────────────────────────────────────
HOST = "marketplace.visualstudio.com"
_GALLERY = f"https://{HOST}/_apis/public/gallery"
_REFERENCE = re.compile(r"(?:ext install |https://marketplace\.visualstudio\.com/items/?\?(?:[\w%.=-]*&)?itemName=)?"
                        r"([a-z0-9][a-z0-9-]{0,62})\.([a-z0-9][a-z0-9._-]{0,100}?)(?:@([0-9][0-9a-z.+-]{0,39}))?(?:[&#].*)?",
                        re.IGNORECASE)


def reference(text: str) -> tuple[str, str, str]:
    """``publisher``, ``name`` and ``version`` ("" for the newest) of what the owner typed or pasted."""
    match = _REFERENCE.fullmatch(text.strip())
    if not match or ".." in match[2]:
        raise ImportRefused("bad_reference")
    return match[1], match[2], match[3] or ""


def package_url(publisher: str, name: str, version: str) -> str:
    return f"{_GALLERY}/publishers/{publisher}/vsextensions/{name}/{version or 'latest'}/vspackage"


SEARCH_URL = f"{_GALLERY}/extensionquery"
SEARCH_LIMIT = 1024 * 1024


def search_body(text: str) -> dict:
    """One page of the extensions in the Marketplace's own category for themes, best match first."""
    asked = [(8, "Microsoft.VisualStudio.Code"), (5, "Themes"), (10, text)]
    return {"filters": [{"criteria": [{"filterType": kind, "value": value} for kind, value in asked],
                         "pageNumber": 1, "pageSize": 20, "sortBy": 0, "sortOrder": 0}], "flags": 0x200}


def search_results(raw: bytes) -> list[dict]:
    """Names and one line about each, as plain text. What does not look like one is left out."""
    try:
        listed = json.loads(raw)["results"][0]["extensions"]
        found = [(f"{entry['publisher']['publisherName']}.{entry['extensionName']}", entry) for entry in listed[:20]]
    except (ValueError, LookupError, TypeError, RecursionError):
        raise ImportRefused("no_answer") from None
    return [{"extension": identity, "name": _words(entry.get("displayName"), 80) or identity,
             "about": _words(entry.get("shortDescription"), 200)}
            for identity, entry in found if _REFERENCE.fullmatch(identity)]


def check_asked(found: dict, publisher: str, name: str, version: str) -> None:
    """The package is the one that was asked for, by the name and version it gives itself."""
    if found["extension"].casefold() != f"{publisher}.{name}".casefold() or (version and found["version"] != version):
        raise ImportRefused("other_extension")
