"""The owner's own theme: colours, typefaces and corners laid over one of Nerva's looks (H134).

A theme is data, never CSS. Each value is one of a fixed list or a ``#rrggbb`` colour for a named
role, so the text built from it cannot hold a rule, an address or an asset. The colours that carry
meaning (what waits for a signature, the stop, the states) stay those of the look it starts from,
and every pair of colours that carries text has to stay readable: a theme that would hide an
approval is refused, with the pair and the measured contrast.

The looks' own values are in ``appearance_bases.json``, written from the stylesheets by
``scripts/gen_appearance_bases.py``.
"""
from __future__ import annotations

import functools
import json
import math
import re
import unicodedata
from collections.abc import Mapping
from pathlib import Path

NAME_LIMIT = 40
SCHEMES = ("dark", "light")
# What an owner may colour. Left out on purpose: accent*, stop, the states and their washes.
ROLES = ("bg", "bg-2", "bg-3", "sheet", "sheet-2", "text", "text-2", "text-3",
         "rule", "rule-2", "rule-field", "rule-heavy",
         "emph", "emph-wash", "primary", "on-primary", "field-bg", "focus", "selection")
# Only faces the hub serves itself (frontend/src/theme/fonts.css, styles.css) and the system's own.
FONTS = {
    "barlow": ("sans", "Barlow", '"Barlow", "Segoe UI", system-ui, sans-serif'),
    "space-grotesk": ("sans", "Space Grotesk", '"Space Grotesk", system-ui, sans-serif'),
    "system-sans": ("sans", "System sans", 'system-ui, -apple-system, "Segoe UI", sans-serif'),
    "literata": ("serif", "Literata", '"Literata", Georgia, serif'),
    "system-serif": ("serif", "System serif", 'Georgia, "Times New Roman", serif'),
    "jetbrains-mono": ("mono", "JetBrains Mono", '"JetBrains Mono", ui-monospace, monospace'),
    "system-mono": ("mono", "System mono", 'ui-monospace, "SFMono-Regular", Consolas, monospace'),
}
# Which faces each choice sets. Identifiers keep the look's mono: a hash must look like one.
FONT_USES = {"ui": ("ui", "label"), "text": ("text",), "title": ("title", "display")}
SHAPES = {
    "square": {"r-1": "0px", "r-2": "0px", "r-3": "0px", "r-control": "0px"},
    "soft": {"r-1": "4px", "r-2": "8px", "r-3": "10px", "r-control": "6px"},
    "round": {"r-1": "8px", "r-2": "12px", "r-3": "16px", "r-control": "999px"},
}

_HEX = re.compile(r"#[0-9a-f]{6}")
_ID = re.compile(r"[0-9a-f]{12}")
_GROUNDS = ("bg", "bg-2", "sheet", "sheet-2")
_ON_EVERY_GROUND = ("text", "text-2", "text-3", "accent-text", "emph", "ok", "warn", "bad", "info", "cloud")
_STATES = ("ok", "warn", "bad", "info", "cloud")
# The same pairs frontend/src/test/theme-contrast.test.ts holds the shipped looks to.
_PAIRS = (
    ("on-primary", "primary", 4.5), ("rule-field", "bg", 3), ("rule-field", "bg-2", 3), ("rule-field", "sheet", 3),
    ("rule-field", "field-bg", 3), ("focus", "bg", 3), ("focus", "sheet", 3), ("stop", "bg", 3), ("stop", "sheet", 3),
    ("primary", "bg", 3), ("primary", "sheet", 3), ("text", "accent-wash", 4.5), ("text", "ok-wash", 4.5),
    ("text", "warn-wash", 4.5), ("text", "bad-wash", 4.5), ("text", "bg-3", 4.5), ("text", "selection", 4.5),
    ("text", "emph-wash", 4.5), ("text", "field-bg", 4.5), ("text-3", "field-bg", 4.5),
)


class ThemeRefused(ValueError):
    """The theme cannot be used. ``problems`` says why, one entry for each thing to change."""

    def __init__(self, problems: list[dict]):
        super().__init__("theme refused")
        self.problems = problems


@functools.cache
def looks() -> dict[str, dict]:
    """Each look's family, fallback scheme and colours, as its stylesheet writes them."""
    return json.loads(Path(__file__).with_name("appearance_bases.json").read_text(encoding="utf-8"))


def bases() -> tuple[str, ...]:
    """The looks an owner's theme can start from. Classic draws its colours from older names."""
    return tuple(look for look, entry in looks().items() if entry["family"] == "nerva")


def ground(look: str, scheme: str) -> str:
    """The page colour of *look* in *scheme*, as the browser's own bar shows it."""
    return looks()[look][scheme]["bg"]


def _linear(colour: str) -> tuple[float, float, float]:
    parts = (int(colour[at:at + 2], 16) / 255 for at in (1, 3, 5))
    red, green, blue = (v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in parts)
    return red, green, blue


# The pages ask for the same few pairs each time they read the look, so the answers are kept.
@functools.lru_cache(maxsize=4096)
def contrast(one: str, other: str) -> float:
    dark, light = sorted(0.2126 * r + 0.7152 * g + 0.0722 * b for r, g, b in (_linear(one), _linear(other)))
    return (light + 0.05) / (dark + 0.05)


@functools.lru_cache(maxsize=4096)
def apart(one: str, other: str) -> float:
    """How far two colours look from each other (OKLab distance)."""
    def lab(colour: str) -> tuple[float, float, float]:
        r, g, b = _linear(colour)
        long = math.cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b)
        mid = math.cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b)
        short = math.cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b)
        return (0.2104542553 * long + 0.793617785 * mid - 0.0040720468 * short,
                1.9779984951 * long - 2.428592205 * mid + 0.4505937099 * short,
                0.0259040371 * long + 0.7827717662 * mid - 0.808675766 * short)
    return math.dist(lab(one), lab(other))


def _unreadable(base: str, scheme: str, own: Mapping[str, str]) -> list[dict]:
    """What cannot be told apart once *own* is laid over the look. A pair the owner left as the
    look has it is the look's own affair (theme-contrast.test.ts)."""
    colours = {**looks()[base][scheme], **own}

    def source(role: str) -> str:
        while colours[role].startswith("="):     # a role that follows another one
            role = colours[role][1:]
        return role

    def value(role: str) -> str:
        return colours[source(role)]

    def touched(role: str, on: str) -> bool:
        return source(role) in own or source(on) in own

    problems = []
    for role, on, needs in (*((role, on, 4.5) for role in _ON_EVERY_GROUND for on in _GROUNDS), *_PAIRS):
        ratio = contrast(value(role), value(on)) if touched(role, on) else needs
        if ratio < needs:
            problems.append({"kind": "contrast", "scheme": scheme, "role": role, "on": on,
                             "ratio": math.floor(ratio * 100) / 100, "needs": needs})
    # A state must not read as plain text, nor an ordinary button as the signature or the stop.
    pairs = [(role, "text", 0.05) for role in _STATES] + [("emph-wash", on, 0.02) for on in ("bg", "bg-2", "sheet")]
    pairs += [(role, on, 0.05) for role in ("primary", "emph") if source(role) in own for on in ("accent", "stop")]
    problems += [{"kind": "alike", "scheme": scheme, "role": role, "on": on}
                 for role, on, least in pairs if touched(role, on) and apart(value(role), value(on)) < least]
    return problems


def _wrong(field: str) -> dict:
    return {"kind": "value", "field": field}


def parse(document: object) -> dict:
    """*document* with only known fields and values of the right kind, or ``ThemeRefused``."""
    if not isinstance(document, Mapping):
        raise ThemeRefused([_wrong("theme")])
    problems = [_wrong(str(key)[:40]) for key in document if key not in ("name", "base", "colours", "fonts", "shape")]
    name = document.get("name")
    name = " ".join(name.split()) if isinstance(name, str) else ""
    # no control, direction or invisible character: the name is shown beside other words
    if not name or len(name) > NAME_LIMIT or any(unicodedata.category(char)[0] == "C" for char in name):
        problems.append(_wrong("name"))
    base = document.get("base")
    if not isinstance(base, str) or base not in bases():
        problems.append(_wrong("base"))
    shape = document.get("shape", "theme")
    if not isinstance(shape, str) or shape not in ("theme", *SHAPES):
        problems.append(_wrong("shape"))
    fonts = document.get("fonts", {})
    if not isinstance(fonts, Mapping):
        problems.append(_wrong("fonts"))
        fonts = {}
    problems += [_wrong(f"fonts.{str(use)[:40]}") for use, font in fonts.items()
                 if use not in FONT_USES or not isinstance(font, str) or font not in FONTS]
    colours: dict[str, dict[str, str]] = {}
    given = document.get("colours", {})
    if not isinstance(given, Mapping) or not given.keys() <= set(SCHEMES):
        problems.append(_wrong("colours"))
        given = {}
    for scheme, roles in given.items():
        if not isinstance(roles, Mapping):
            problems.append(_wrong(f"colours.{scheme}"))
            continue
        for role, colour in roles.items():
            text = colour.lower() if isinstance(colour, str) else ""
            if role not in ROLES or not _HEX.fullmatch(text):
                problems.append(_wrong(f"colours.{scheme}.{str(role)[:40]}"))
            else:
                colours.setdefault(scheme, {})[role] = text
    if problems:
        raise ThemeRefused(problems[:50])
    return {"name": name, "base": base, "colours": colours, "fonts": dict(fonts), "shape": shape}


def unreadable(theme: Mapping) -> list[dict]:
    """The pairs of colours of a parsed theme that cannot be told apart, over both schemes."""
    return [problem for scheme in SCHEMES
            for problem in _unreadable(theme["base"], scheme, theme["colours"].get(scheme, {}))]


def judge(document: object) -> dict:
    """A theme that may be used: parsed, and readable on every ground; or ``ThemeRefused``."""
    theme = parse(document)
    if problems := unreadable(theme):
        raise ThemeRefused(problems[:50])
    return theme


def stored(value: object) -> tuple[dict | None, list[dict]]:
    """A theme read back from the settings and what stands against using it.

    It is judged again on every read: whoever wrote the row, nothing else than a theme gets into
    the page. A theme that an update of its look made unreadable is still returned, with the
    reasons, so its owner can repair it; anything else is ``(None, [])``."""
    if not isinstance(value, Mapping) or not isinstance(value.get("id"), str) or not _ID.fullmatch(value["id"]):
        return None, []
    try:
        theme = {"id": value["id"], **parse({key: part for key, part in value.items() if key != "id"})}
    except ThemeRefused:
        return None, []
    return theme, unreadable(theme)


def css(theme: Mapping) -> str:
    """The rules that lay *theme* over its look: only names and values from the lists above."""
    at = f':is(:root,.n-theme-scope)[data-look][data-own-theme="{theme["id"]}"]'
    common = [f"--n-font-{face}:{FONTS[theme['fonts'][use]][2]};"
              for use, faces in FONT_USES.items() if use in theme["fonts"] for face in faces]
    common += [f"--n-{name}:{value};" for name, value in SHAPES.get(theme["shape"], {}).items()]
    rules = [f"{at}{{{''.join(common)}}}"] if common else []
    for scheme in SCHEMES:
        own = theme["colours"].get(scheme)
        if own:
            body = "".join(f"--n-{role}:{own[role]};" for role in ROLES if role in own)
            rules.append(f'{at}[data-scheme="{scheme}"]{{{body}}}')
    return "\n".join(rules)


def catalogue() -> dict:
    """What the theme page offers: the looks to start from, the roles, the faces and the corners."""
    return {
        "name_limit": NAME_LIMIT,
        "roles": list(ROLES),
        "bases": {look: {scheme: looks()[look][scheme] for scheme in SCHEMES} for look in bases()},
        "fonts": [{"id": key, "category": kind, "name": name, "stack": stack} for key, (kind, name, stack) in FONTS.items()],
        "font_uses": {use: list(faces) for use, faces in FONT_USES.items()},
        "shapes": SHAPES,
    }
