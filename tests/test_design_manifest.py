"""0.53 Design System Manifest — token/component extraction + drift guard.

Parses the REAL HUD stylesheets (Classic in frontend/src/styles.css, Ledger and the other
Nerva looks in frontend/src/theme): the guard pins that the core tokens, every Ledger token
and the known component classes stay extractable, so design-system drift breaks a test
instead of silently un-syncing tools that read the manifest.
"""
import shutil
import sys
from pathlib import Path

import pytest

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from core import design_manifest as dm  # noqa: E402


def test_extracts_tokens_and_variants_from_synthetic_css():
    css = """
    :root, .hud-root { --accent:#2bb8f0; --font-ui:'X', sans-serif; }
    .hud-root[data-accent="amber"] { --accent:#ffb23f; }
    .panel { color: var(--accent); }
    """
    t = dm.extract_tokens(css)
    assert t["base"]["--accent"] == "#2bb8f0"
    assert t["variants"]["data-accent=amber"]["--accent"] == "#ffb23f"
    assert "panel" in dm.extract_components(css)


def test_real_stylesheet_manifest_core_tokens_present():
    m = dm.build_manifest()
    assert "error" not in m
    base = m["tokens"]["base"]
    # the load-bearing HUD tokens — renaming one breaks tools reading the manifest
    for token in ("--accent", "--accent-light", "--font-ui", "--font-mono",
                  "--ink", "--surface", "--panel-line", "--radius"):
        assert token in base, f"core token {token} missing from styles.css"
    # the four accent variants + graphite look ship as data-* overrides
    assert "data-accent=amber" in m["tokens"]["variants"]
    assert "data-look=graphite" in m["tokens"]["variants"]


def test_real_stylesheet_component_inventory_is_substantial():
    m = dm.build_manifest()
    comps = set(m["components"])
    # a sample of load-bearing component classes across the HUD's surfaces
    for cls in ("panel", "topbar", "convo", "bubble", "inputbar", "rail-btn",
                "art-card", "dcard", "badge"):
        assert cls in comps, f"component .{cls} missing"
    assert m["counts"]["components"] > 100          # the HUD is a real library


def test_missing_stylesheet_is_honest():
    assert "error" in dm.build_manifest("/nope/styles.css")


# ── the default look: Ledger ────────────────────────────────────────────────
# Every name is pinned: a token removed from Ledger, or its light value lost, fails here.
# When Ledger gains or drops a token on purpose, change the list in the same commit.

LEDGER_COLOURS = """
    bg bg-2 bg-3 sheet sheet-2 scrim text text-2 text-3 rule rule-2 rule-field rule-heavy
    accent accent-text accent-wash on-accent stop on-stop ok warn bad info cloud ok-wash
    warn-wash bad-wash focus selection"""
LEDGER_LIGHT = LEDGER_COLOURS + " shadow-2 shadow-sheet"
LEDGER_DARK = LEDGER_LIGHT + """
    emph emph-wash primary on-primary font-ui font-label font-text font-title font-display
    font-mono label-case label-track label-weight r-0 r-1 r-2 r-3 panel-bg panel-border
    panel-top panel-radius panel-shadow shadow-1 measure col-gap"""
# what Ledger, and the page under every look, set for one screen width or reduced motion
CONDITIONAL = {
    ("@media (min-width: 2200px)", "data-look=ledger"): """
        fs-meta lh-meta fs-label lh-label fs-ui lh-ui fs-own lh-own fs-prose lh-prose fs-title
        lh-title fs-verdict lh-verdict fs-figure lh-figure page-x col-gap""",
    ("@media (max-width: 1679px)", "data-look=ledger"): "col-gap",
    ("@media (max-width: 1339px)", "data-look=ledger"): "col-gap",
    ("@media (max-width: 1679px)", "base"): "page-x col-gap",
    ("@media (max-width: 1339px)", "base"): "page-x col-gap",
    ("@media (prefers-reduced-motion: reduce)", "base"): "dur-1 dur-2",
}
# theme/tokens.css: the scales every Nerva look starts from, with Ledger's values
SHARED = LEDGER_DARK + """
    field-bg fs-meta fs-label fs-ui fs-own fs-prose fs-title fs-verdict fs-figure lh-meta
    lh-label lh-ui lh-own lh-prose lh-title lh-verdict lh-figure w-reg w-med w-semi w-bold
    term-max title-track numerals r-pill r-control hair heavy panel-pad register-pad
    control-h control-h-sm bar-h s-1 s-2 s-3 s-4 s-5 s-6 s-8 s-10 s-12 dur-1 dur-2 ease
    page-x"""


def _roles(names):
    return {f"--n-{name}" for name in names.split()}


def _canonical(tokens):
    return {name for name in tokens if name.startswith("--n-")}


@pytest.fixture(scope="module")
def manifest():
    built = dm.build_manifest()
    assert "error" not in built
    return built


def test_ledger_dark_and_light_are_separate_variants_with_their_own_values(manifest):
    variants = manifest["tokens"]["variants"]
    dark = variants["data-look=ledger data-scheme=dark"]
    light = variants["data-look=ledger data-scheme=light"]
    assert dark["--n-bg"] == "oklch(0.176 0.008 165)"
    assert light["--n-bg"] == "oklch(0.979 0.006 150)"
    assert "--n-accent" in dark and "--n-accent" in light
    assert "data-look=ledger" not in variants         # one name per scheme, not a third one


def test_every_ledger_token_is_in_the_manifest(manifest):
    variants = manifest["tokens"]["variants"]
    dark = variants["data-look=ledger data-scheme=dark"]
    light = variants["data-look=ledger data-scheme=light"]
    assert _canonical(dark) == _roles(LEDGER_DARK)
    # light keeps what it does not redraw (typefaces, shape) and redraws exactly these
    assert set(light) == set(dark)
    assert {name for name in light if light[name] != dark[name]} == _roles(LEDGER_LIGHT)
    assert _canonical(manifest["tokens"]["base"]) == _roles(SHARED)


def test_values_for_one_screen_width_stay_apart_from_the_look(manifest):
    tokens = manifest["tokens"]
    assert tokens["variants"]["data-look=ledger data-scheme=dark"]["--n-col-gap"] == "56px"
    assert tokens["base"]["--n-page-x"] == "32px"
    conditional = tokens["conditional"]
    assert conditional["@media (min-width: 2200px)"]["data-look=ledger"]["--n-col-gap"] == "64px"
    assert conditional["@media (max-width: 1339px)"]["base"]["--n-page-x"] == "20px"
    assert {(rule, key): set(values) for rule, keys in conditional.items()
            for key, values in keys.items() if key in ("base", "data-look=ledger")
            } == {where: _roles(names) for where, names in CONDITIONAL.items()}


def test_the_kit_classes_are_listed_under_the_stylesheet_that_draws_them(manifest):
    kit = {"n-card", "n-btn", "n-btn--primary", "n-tag", "n-tag--ok", "n-chip", "n-row",
           "n-state", "n-field", "n-seg", "n-link", "n-kbd", "n-meter", "n-json"}
    assert kit <= set(manifest["component_sources"]["theme/kit.css"])
    assert {"n-register", "n-register__head", "n-consequence"} <= set(
        manifest["component_sources"]["frame/kit/kit.css"])
    listed = set().union(*manifest["component_sources"].values())
    assert set(manifest["components"]) == listed


def test_a_class_named_only_in_a_comment_is_not_a_component():
    css = "/* like .ghost on Card */ .real:not(.other) .inner, :is(.twin, .pair) { gap: 0; }"
    assert dm.extract_components(css) == ["inner", "pair", "real", "twin"]


def test_every_shipped_look_is_in_the_manifest(manifest):
    from agents.core.appearance import OPTIONS

    variants = manifest["tokens"]["variants"]
    for look in OPTIONS["look"]:
        if look in ("obsidian", "graphite"):          # Classic is dark only
            assert f"data-look={look}" in variants
        else:
            dark, light = (variants[f"data-look={look} data-scheme={s}"] for s in ("dark", "light"))
            assert dark["--n-bg"] != light["--n-bg"]


def test_a_legacy_token_has_the_value_ledger_gives_it(manifest):
    """styles.css says cyan; under Ledger the bridge points it at the look's own ink."""
    tokens = manifest["tokens"]
    assert tokens["base"]["--accent"] == "#2bb8f0"
    for scheme in ("dark", "light"):
        assert tokens["variants"][f"data-look=ledger data-scheme={scheme}"]["--accent"] == "var(--n-emph)"


def test_theme_selector_forms_from_synthetic_css():
    css = """
    /* :root[data-look="ghost"] { --n-bg: red; } */
    :is(:root, .n-theme-scope) { --n-bg: black; --n-gap: 1px }
    :is(:root, .n-theme-scope)[data-look="ink"] { --n-bg: navy; --n-font: "A", serif; }
    :is(:root, .n-theme-scope)[data-look="ink"][data-scheme="light"] { --n-bg: white; }
    :root:is([data-look="ink"], [data-look="old"]) .hud-root { --pad: 4px; }
    :root[data-look][data-density="compact"] { --n-gap: 0; }
    .n-theme-scope[data-look="preview"] { --n-bg: pink; }
    .n-card { --local: 2px; }
    @media (min-width: 9px) { :root[data-look="ink"] { --n-gap: 9px; } }
    """
    assert dm.extract_tokens(css) == {
        "base": {"--n-bg": "black", "--n-gap": "1px"},
        "variants": {
            "data-look=ink data-scheme=dark": {"--n-bg": "navy", "--n-font": '"A", serif', "--pad": "4px"},
            "data-look=ink data-scheme=light": {"--n-bg": "white", "--n-font": '"A", serif', "--pad": "4px"},
            "data-look=old": {"--pad": "4px"},
            "data-density=compact": {"--n-gap": "0"},
        },
        "conditional": {"@media (min-width: 9px)": {"data-look=ink": {"--n-gap": "9px"}}},
    }


@pytest.mark.parametrize("css", ["", "}", "{", ":is(:root { --a: b; }", ":root { --a", "@media x {"])
def test_a_broken_stylesheet_yields_nothing_rather_than_an_invention(css):
    assert dm.extract_tokens(css) == {"base": {}, "variants": {}, "conditional": {}}


def test_a_theme_file_that_is_gone_is_named(tmp_path):
    copied = tmp_path / "theme"
    shutil.copytree(repo_root / "frontend" / "src" / "theme", copied)
    (copied / "themes" / "ledger.css").unlink()
    error = dm.build_manifest(copied / "index.css")["error"]
    assert "ledger.css" in error


# ── T-0.53: the route/HUD surface over the manifest ─────────────────────────

def test_design_manifest_endpoint_returns_the_real_manifest():
    import asyncio

    from agents.core.routers.design_manifest import design_manifest as endpoint
    body = asyncio.run(endpoint())
    import json
    payload = json.loads(body.body)
    assert "error" not in payload
    assert payload["counts"]["components"] > 100
    assert "--accent" in payload["tokens"]["base"]
    # the look a fresh install shows, and both of its schemes, are in what the route serves
    look = payload["default_look"]
    assert look == "ledger"
    for scheme in ("dark", "light"):
        assert f"data-look={look} data-scheme={scheme}" in payload["tokens"]["variants"]


def test_design_manifest_route_is_registered_and_open():
    from agents.core.routers.design_manifest import router

    routes = {r.path: r for r in router.routes}
    assert "/api/design-manifest" in routes
    # Design tokens are not personal data and the route never mutates anything —
    # open like the sibling meters (/api/metrics/kernel, /api/metrics/capabilities).
    assert routes["/api/design-manifest"].dependant.dependencies == []


def test_design_manifest_http_roundtrip():
    from fastapi.testclient import TestClient

    from agents import web

    client = TestClient(web.app)
    r = client.get("/api/design-manifest")
    assert r.status_code == 200
    body = r.json()
    assert "error" not in body
    assert body["counts"]["components"] > 100
