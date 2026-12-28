"""Write agents/core/appearance_bases.json from the theme stylesheets.

The hub needs the colours of each look twice: to judge an owner's theme against the look it
starts from, and to put the right page colour in the first bytes of the page. The stylesheets in
frontend/src/theme are not part of an installed hub, so their values are kept beside the code.

    python scripts/gen_appearance_bases.py          # write
    python scripts/gen_appearance_bases.py --check  # exit 1 when the file is out of date

tests/test_h134_owner_theme.py runs the check.
"""
from __future__ import annotations

import json
import math
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "frontend" / "src"
OUT = ROOT / "agents" / "core" / "appearance_bases.json"

# tokens.css: what a derived role takes when a theme does not set it.
DERIVED = {"emph": "=accent-text", "emph-wash": "=accent-wash", "primary": "=accent",
           "on-primary": "=on-accent", "field-bg": "=sheet"}
# The contract's colour roles (frontend/src/theme/CONTRACT.md, section 3), without `scrim`: it may
# carry alpha, and no text sits on it.
ROLES = {"bg", "bg-2", "bg-3", "sheet", "sheet-2", "text", "text-2", "text-3", "rule", "rule-2", "rule-field",
         "rule-heavy", "accent", "accent-text", "accent-wash", "on-accent", "stop", "on-stop", "ok", "warn", "bad",
         "info", "cloud", "ok-wash", "warn-wash", "bad-wash", "focus", "selection", *DERIVED}


def _comments_out(css: str) -> str:
    return re.sub(r"/\*.*?\*/", "", css, flags=re.S)


def _block(css: str, selector: str) -> dict[str, str]:
    for found, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
        if " ".join(found.split()) == selector:
            return dict(re.findall(r"--n-([a-z0-9-]+)\s*:\s*([^;]+);", body))
    return {}


def hex_of(value: str) -> str | None:
    """``#rrggbb`` or ``=role`` for a colour role's value; None for anything else."""
    value = value.strip().lower()
    if re.fullmatch(r"#[0-9a-f]{6}", value):
        return value
    if ref := re.fullmatch(r"var\(\s*--n-([a-z0-9-]+)\s*\)", value):
        return "=" + ref[1]
    ok = re.fullmatch(r"oklch\(\s*([\d.]+)\s+([\d.]+)\s+([\d.]+)\s*\)", value)
    if not ok:
        return None
    light, chroma, hue = (float(part) for part in ok.groups())
    a, b = chroma * math.cos(math.radians(hue)), chroma * math.sin(math.radians(hue))
    lms = [(light + 0.3963377774 * a + 0.2158037573 * b) ** 3, (light - 0.1055613458 * a - 0.0638541728 * b) ** 3,
           (light - 0.0894841775 * a - 1.291485548 * b) ** 3]
    rows = ((4.0767416621, -3.3077115913, 0.2309699292), (-1.2684380046, 2.6097574011, -0.3413193965),
            (-0.0041960863, -0.7034186147, 1.707614701))
    out = "#"
    for row in rows:
        x = min(1.0, max(0.0, sum(k * v for k, v in zip(row, lms, strict=True))))
        out += f"{math.floor((12.92 * x if x <= 0.0031308 else 1.055 * x ** (1 / 2.4) - 0.055) * 255 + 0.5):02x}"
    return out


def build() -> dict:
    registry = _comments_out((SRC / "theme" / "registry.ts").read_text(encoding="utf-8"))
    looks: dict[str, dict] = {}
    for look, family, schemes, fallback in re.findall(
            r"id: '([a-z]+)', family: '([a-z]+)', schemes: \[([^\]]*)\], defaultScheme: '([a-z]+)'", registry):
        named = re.findall(r"'([a-z]+)'", schemes)
        entry: dict = {"family": family, "fallback": fallback}
        if family == "nerva":
            css = _comments_out((SRC / "theme" / "themes" / f"{look}.css").read_text(encoding="utf-8"))
            selector = f':is(:root, .n-theme-scope)[data-look="{look}"]'
            base = _block(css, selector)
            for scheme in named:
                roles = base if scheme == "dark" else {**base, **_block(css, f'{selector}[data-scheme="light"]')}
                values = {role: hex_of(value) for role, value in roles.items() if role in ROLES}
                entry[scheme] = {**DERIVED, **{role: value for role, value in values.items() if value}}
        else:
            # Classic keeps its colours in styles.css (:root for Obsidian, one block for Graphite).
            css = _comments_out((SRC / "styles.css").read_text(encoding="utf-8"))
            block = css if look == "obsidian" else css[css.index(f'[data-look="{look}"]'):]
            entry["dark"] = {"bg": re.search(r"--void:\s*(#[0-9a-fA-F]{6})", block)[1].lower()}
        looks[look] = entry
    return looks


def main(argv: list[str]) -> int:
    text = json.dumps(build(), indent=1, sort_keys=True) + "\n"
    if "--check" in argv:
        if OUT.is_file() and OUT.read_text(encoding="utf-8") == text:
            return 0
        print("agents/core/appearance_bases.json is out of date: run python scripts/gen_appearance_bases.py")
        return 1
    OUT.write_text(text, encoding="utf-8", newline="\n")
    print(f"wrote {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
