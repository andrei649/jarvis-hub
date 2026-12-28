# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec — builds the Nerva one-folder (onedir) executable.

Build (from the repo root, inside the project venv):

    pip install pyinstaller
    python scripts/build_exe.py          # wraps: pyinstaller packaging/nerva.spec

Output: dist/nerva/nerva(.exe on Windows) + dist/nerva/_internal/ (the
bundle). One-folder, not one-file: this app reads real files at runtime
(HUD assets, agents.yaml, SOUL templates, bundled skills) and onedir keeps
startup instant and paths debuggable.

Data files are collected at bundle paths mirroring the source layout
(agents/web, agents/_system, agents/<id>/*.md, skills/, .env.example), so
`agents.core.paths.app_root()` — which returns sys._MEIPASS when frozen —
anchors them exactly like the repo root does in a dev checkout. All personal
state (memory, .env, generated skills, soul overlays) lives OUTSIDE the
bundle, in ~/Documents/Nerva (see docs/PACKAGING.md).
"""

import glob
import json
import os
import sys

from PyInstaller.utils.hooks import collect_submodules

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))  # noqa: F821 — SPECPATH is a PyInstaller global

# The codebase imports its own modules under BOTH names (`agents.core.*` and the
# `core.*` alias via the agents/ sys.path entry) — make both resolvable for
# collect_submodules below.
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "agents"))

datas = [
    # HUD (v1 static + built v2 bundle) — served by agents/web.py.
    (os.path.join(ROOT, "agents", "web"), os.path.join("agents", "web")),
    # Canonical agent registry + system config.
    (os.path.join(ROOT, "agents", "_system"), os.path.join("agents", "_system")),
    # Bundled skill packs (read-only shipped content; user skills live in Documents/Nerva).
    (os.path.join(ROOT, "skills"), "skills"),
    # Exact-commit, per-file upstream allowlist used by the Hermes importer.
    (os.path.join(ROOT, "agents", "core", "skills", "hermes_pin_v2.json"),
     os.path.join("agents", "core", "skills")),
    # H332: the shipped skill files whose critical scan findings were reviewed.
    (os.path.join(ROOT, "agents", "core", "skills", "builtin_scan_reviews.json"),
     os.path.join("agents", "core", "skills")),
    # H359: the model list that a hub without a network resolves names with.
    (os.path.join(ROOT, "agents", "core", "llm", "model_catalog.json"),
     os.path.join("agents", "core", "llm")),
    # H533: the wake word model, the list of the one that can be set up, and their notice and licence.
    (os.path.join(ROOT, "agents", "core", "voice", "wake_models"),
     os.path.join("agents", "core", "voice", "wake_models")),
    (os.path.join(ROOT, "LICENSES", "micro-wake-word-models-Apache-2.0.txt"), "LICENSES"),
    # First-run template copied to Documents/Nerva/.env by ensure_user_home().
    (os.path.join(ROOT, ".env.example"), "."),
    # Hermes donor pin/license/catalog and standalone bridge entrypoints. The
    # actual upstream environment is provisioned into the owner's data root.
    (os.path.join(ROOT, "runtime", "hermes"), os.path.join("runtime", "hermes")),
    (os.path.join(ROOT, "agents", "core", "hermes_runtime", "worker.py"),
     os.path.join("agents", "core", "hermes_runtime")),
    (os.path.join(ROOT, "agents", "core", "hermes_runtime", "bridge.py"),
     os.path.join("agents", "core", "hermes_runtime")),
    # The standalone managed interpreter loads this stdlib leaf by file, without
    # importing the frozen Hub or shadowing upstream Hermes packages.
    (os.path.join(ROOT, "agents", "core", "env_config.py"),
     os.path.join("agents", "core")),
]

# The hub loads Galaxy's Python files by path. Keep local configuration out of the bundle.
galaxy = os.path.join("apps", "jarvis-os")
for source in ("public", "server.py", "local_map.py", "vault_fs.py", "vault_index.py",
               "vault_projects.py", "vault_search.py", "workshop_projects.py"):
    destination = os.path.join(galaxy, source) if source == "public" else galaxy
    datas.append((os.path.join(ROOT, galaxy, source), destination))

# H264: the variables that `nerva config env` and the documentation tell about.
datas.append((os.path.join(ROOT, "agents", "core", "env_registry.json"), os.path.join("agents", "core")))
datas.append((os.path.join(ROOT, "agents", "core", "appearance_bases.json"), os.path.join("agents", "core")))

# H575: the pages that the app shows as its documentation, and nothing else of docs/.
documentation = "docs/public-docs.json"
with open(os.path.join(ROOT, documentation), encoding="utf-8") as listed:
    for path in (documentation, *(page["path"] for page in json.load(listed)["pages"])):
        datas.append((os.path.join(ROOT, path), os.path.dirname(path)))

# H696: ship only the seven curated optional skill sources. A directory-wide
# PyInstaller data entry would also package local __pycache__ and other generated
# files from a development checkout.
for skill_name in (
    "calendar", "content", "email_triage", "family_store", "health", "spotify", "web_research",
):
    for source_name in ("SKILL.md", "main.py"):
        datas.append((os.path.join(ROOT, "optional-skills", skill_name, source_name),
                      os.path.join("optional-skills", skill_name)))

# Agent SOUL/HEARTBEAT templates: agents/<id>/*.md (generic templates only —
# *.local.md overlays are gitignored personal files and are deliberately NOT
# globbed here; a stray local overlay in the build checkout must never ship).
for md in glob.glob(os.path.join(ROOT, "agents", "*", "*.md")):
    if md.endswith(".local.md"):
        continue
    rel_dir = os.path.join("agents", os.path.basename(os.path.dirname(md)))
    datas.append((md, rel_dir))

hiddenimports = (
    # uvicorn selects loop/protocol/logging implementations dynamically.
    collect_submodules("uvicorn")
    # apscheduler trigger classes are resolved by name at add_job time.
    + collect_submodules("apscheduler")
    # Force-collect the app's own tree under BOTH import names — static
    # analysis misses lazily-imported `core.*` modules (routers import at
    # request time, channels/plugins conditionally), and a missing one is a
    # boot-time ModuleNotFoundError in the frozen app.
    + collect_submodules("agents")
    + collect_submodules("core")
    + ["dotenv"]
)

a = Analysis(
    [os.path.join(ROOT, "serve.py")],
    # Both roots — the codebase imports as `agents.core.*` AND `core.*`.
    pathex=[ROOT, os.path.join(ROOT, "agents")],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # Dev/test-only trees that must never ship.
    excludes=["pytest", "tests", "mobile", "frontend"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="nerva",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,   # server app: the console shows the startup banner + URL
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="nerva",
)
