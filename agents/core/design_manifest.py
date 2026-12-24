"""design_manifest.py — 0.53 Design System Manifest (inspectable token/component inventory).

The HUD's design system lives as CSS custom properties + component classes in the
stylesheets under ``frontend/src`` and prose in ``docs/BRAND_BOOK.md`` — real, but not
*inspectable* by tools. This extracts a **manifest**: design tokens (per look, scheme and
owner axis) and the component-class inventory, so drift is testable and external tools
(docs, the HUD's own Design Manifest panel) can read one structured source.

Two generations of stylesheet are read together, as the page loads them: ``styles.css``
(Classic: ``--accent``, ``.panel``) and ``theme/index.css`` with everything it imports
(Ledger, the default, and the other Nerva looks: ``--n-accent``, ``.n-card``), plus the
frame's own kit. A theme that ``theme/index.css`` starts importing appears by itself.

Honest by construction: it parses what the stylesheets actually say (no hardcoded token list
to rot); unknown/unparseable declarations are skipped, never invented. Pure stdlib regex —
not a full CSS parser, deliberately bounded to the shapes the HUD uses (token blocks on the
page root, ``:root``/``.hud-root``/``body``, and ``.class`` component selectors). Left out on
purpose: tokens a component sets on itself, rules only a ``.n-theme-scope`` preview matches,
and rules that combine a look with another owner axis (the typeface override per look).
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

# repo_root/agents/core/design_manifest.py → parents[2] = repo root
_SRC = Path(__file__).resolve().parents[2] / "frontend" / "src"
# In cascade order. The first two are main.tsx's; the third comes with the frame's components.
DEFAULT_STYLESHEETS = (_SRC / "styles.css", _SRC / "theme" / "index.css",
                       _SRC / "frame" / "kit" / "kit.css")

_COMMENT_RE = re.compile(r"/\*.*?(?:\*/|\Z)", re.S)
_IMPORT_RE = re.compile(r"""@import\s+["'](\.[^"']+)["']""")
_TOKEN_RE = re.compile(r"(--[a-z0-9-]+)\s*:\s*([^;]+)(?:;|\Z)")
_AXIS_RE = re.compile(r'\[(data-[a-z-]+)="([a-z0-9-]+)"\]')
_GROUP_RE = re.compile(r":(?:is|where)\(")
_PAGE_RE = re.compile(r'(?::root|\.hud-root|body|\[data-[a-z-]+(?:="[a-z0-9-]+")?\]|\s)+')
_CLASS_RE = re.compile(r"(?:^|[\s,(])\.([a-z][a-z0-9_-]{1,40})(?=[\s.,:\[)]|$)")
# ":not(.panel)" names a class the rule does not draw; one nested ":is(...)" is all the HUD writes
_NOT_RE = re.compile(r":not\((?:[^()]|\([^()]*\))*\)")
_OTHER_SCHEME = {"light": "dark", "dark": "light"}


def _rules(css: str) -> Iterator[tuple[list[str], str, str]]:
    """``(enclosing preludes, selector, declarations)`` for every closed ``{}`` block."""
    open_blocks: list[str] = []
    for part in re.finditer(r"([^{}]*)([{}])", _COMMENT_RE.sub(" ", css or "")):
        text, brace = part.groups()
        if brace == "{":
            # what precedes the last ";" is an @import or a declaration of the parent block
            open_blocks.append(" ".join(text.rsplit(";", 1)[-1].split()))
        elif open_blocks:
            selector = open_blocks.pop()
            yield list(open_blocks), selector, text


def _split_list(selectors: str) -> list[str]:
    """Split a selector list at its own commas, not at those inside ``:is(...)``."""
    parts, depth, start = [], 0, 0
    for i, char in enumerate(selectors):
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif char == "," and depth == 0:
            parts.append(selectors[start:i].strip())
            start = i + 1
    return [*parts, selectors[start:].strip()]


def _expand(selector: str) -> Iterator[str]:
    """Write ``:is()``/``:where()`` out: one plain selector per alternative."""
    group = _GROUP_RE.search(selector)
    if not group:
        yield selector
        return
    depth = 1
    for end in range(group.end(), len(selector)):
        depth += {"(": 1, ")": -1}.get(selector[end], 0)
        if depth == 0:
            for choice in _split_list(selector[group.end():end]):
                yield from _expand(selector[:group.start()] + choice + selector[end + 1:])
            return


def _page_keys(selector: str) -> list[str]:
    """What the page must carry for this rule to set tokens on it.

    ``""`` is the bare page, else ``data-axis=value`` conditions joined by a space. A selector
    that does not end at the page root gives nothing.
    """
    keys = []
    for part in _split_list(selector):
        for plain in _expand(part):
            if not _PAGE_RE.fullmatch(plain) or not (":root" in plain or ".hud-root" in plain):
                continue
            axes = dict(_AXIS_RE.findall(plain))
            if "data-look" in axes and axes.keys() - {"data-look", "data-scheme"}:
                continue
            keys.append(" ".join(f"{axis}={value}" for axis, value in sorted(axes.items())))
    return list(dict.fromkeys(keys))


def _name_schemes(variants: dict[str, dict[str, str]]) -> dict[str, dict[str, str]]:
    """Give each scheme of a look its own complete variant.

    A theme writes one block for the look and one for its other scheme on top of it
    (frontend/src/theme/CONTRACT.md §2). Read alone, the second block would lose what it
    keeps from the first, so it is laid over it, and the first is named after its scheme.
    """
    named: dict[str, dict[str, str]] = {}
    pairs = {key.split(" ")[0]: scheme for key in variants for scheme in _OTHER_SCHEME
             if key.endswith(f" data-scheme={scheme}")}
    for key, tokens in variants.items():
        look = key.split(" ")[0]
        if key == look and look in pairs:
            named[f"{look} data-scheme={_OTHER_SCHEME[pairs[look]]}"] = tokens
        elif look in pairs:
            named[key] = {**variants.get(look, {}), **tokens}
        else:
            named[key] = tokens
    return named


def extract_tokens(css: str) -> dict:
    """All page-level custom properties: ``{base, variants, conditional}``.

    ``base`` is ``{token: value}`` for the bare page. ``variants`` maps a condition on the
    page to the values it changes, e.g. ``data-accent=amber`` or
    ``data-look=ledger data-scheme=light``. ``conditional`` holds the same two shapes per
    at-rule (``{"@media (min-width: 2200px)": {"base" or condition: {token: value}}}``), so a
    value for one screen width never passes for the look's own.
    """
    base: dict[str, str] = {}
    variants: dict[str, dict[str, str]] = {}
    conditional: dict[str, dict[str, dict[str, str]]] = {}
    for parents, selector, body in _rules(css):
        tokens = {m.group(1): " ".join(m.group(2).split()) for m in _TOKEN_RE.finditer(body)}
        if not tokens or not all(parent.startswith("@") for parent in parents):
            continue
        for key in _page_keys(selector):
            if parents:
                at_rule = conditional.setdefault(" ".join(parents), {})
                at_rule.setdefault(key or "base", {}).update(tokens)
            elif key:
                variants.setdefault(key, {}).update(tokens)
            else:
                base.update(tokens)
    return {"base": base, "variants": _name_schemes(variants), "conditional": conditional}


def extract_components(css: str) -> list[str]:
    """The sorted component-class inventory (deduped, excluding state-ish suffixes)."""
    names = {name for _, selector, _ in _rules(css)
             for name in _CLASS_RE.findall(_NOT_RE.sub("", selector))}
    return sorted(names - {"n-theme-scope"})      # the preview wrapper, a scope and no component


def _read(path: Path, sheets: dict[Path, str]) -> None:
    """Add a stylesheet to ``sheets``, after the ones it imports."""
    if path in sheets:
        return
    css = path.read_text(encoding="utf-8", errors="replace")
    sheets[path] = css
    for imported in _IMPORT_RE.findall(_COMMENT_RE.sub(" ", css)):
        _read((path.parent / imported).resolve(), sheets)
    sheets[path] = sheets.pop(path)


def _label(path: Path) -> str:
    return path.relative_to(_SRC).as_posix() if path.is_relative_to(_SRC) else path.name


def build_manifest(*css_paths: str | Path) -> dict:
    """The full design-system manifest from the stylesheets on disk (the HUD's by default).

    ``{source, tokens: {base, variants, conditional}, components, component_sources, counts}``
    — or ``{error}`` when a stylesheet, or one it imports, is missing (honest, not an empty
    manifest that looks parsed). ``component_sources`` lists the classes per stylesheet.
    """
    entries = [Path(p) for p in css_paths or DEFAULT_STYLESHEETS]
    sheets: dict[Path, str] = {}
    try:
        for entry in entries:
            _read(entry, sheets)
    except FileNotFoundError as missing:
        return {"error": f"stylesheet not found: {missing.filename}"}
    except OSError as refused:
        return {"error": f"stylesheet not readable: {refused.filename}"}
    tokens = extract_tokens("\n".join(sheets.values()))
    component_sources = {_label(path): extract_components(css) for path, css in sheets.items()}
    components = sorted(set().union(*component_sources.values()))
    return {
        "source": " + ".join(_label(entry) for entry in entries),
        "tokens": tokens,
        "components": components,
        "component_sources": component_sources,
        "counts": {"base_tokens": len(tokens["base"]),
                   "variants": len(tokens["variants"]),
                   "components": len(components)},
    }
