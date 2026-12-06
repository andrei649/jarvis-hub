#!/usr/bin/env python3
"""
Creates a clean, self-contained Windows/cross-platform export zip:
  Andrei-OS-JARVIS-Windows-Bundle.zip
Includes:
  - App code (`server.py`, `START.bat`, `GEMINI.md`, `README.md`, `config.example.json`, `public/`)
  - Portable copy of `~/Documents/Andrei OS Obsidian` under `vault/Andrei OS Obsidian/`
    (skipped when that folder does not exist on this machine)
Excludes:
  - `config.json` (never exports API keys or secrets)
"""

import importlib.util
import os
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VAULT_SRC = Path.home() / "Documents" / "Andrei OS Obsidian"
OUT_ZIP = ROOT / "Andrei-OS-JARVIS-Windows-Bundle.zip"

APP_FILES = [
    "server.py",
    "vault_fs.py",
    "local_map.py",
    "vault_search.py",
    "vault_projects.py",
    "vault_index.py",
    "workshop_projects.py",
    "START.bat",
    "GEMINI.md",
    "README.md",
    "config.example.json",
    "export_for_windows.py",
]

_MAX_VAULT_EXPORT_FILE_BYTES = 32 * 1024 * 1024


def _load_vault_fs():
    qualified = "jarvis_os_export_vault_fs"
    if qualified in sys.modules:
        return sys.modules[qualified]
    spec = importlib.util.spec_from_file_location(qualified, ROOT / "vault_fs.py")
    if spec is None or spec.loader is None:
        raise FileNotFoundError(ROOT / "vault_fs.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[qualified] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(qualified, None)
        raise
    return module


def _allow_vault_export_file(parts: tuple[str, ...]) -> bool:
    name = parts[-1]
    lower = name.lower()
    return not (name == ".DS_Store" or lower == "config.json" or lower.endswith(".local.md"))


def build_bundle(out_zip: Path = OUT_ZIP, vault_src: Path | None = VAULT_SRC) -> Path:
    vault_fs = _load_vault_fs()
    out_zip = Path(out_zip)
    out_zip.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel in APP_FILES:
            p = ROOT / rel
            if not p.exists():
                if rel.endswith(".py"):
                    raise FileNotFoundError(f"Required Galaxy module missing from bundle: {p}")
                continue
            if p.is_symlink():
                continue
            zf.write(p, f"Andrei-OS-JARVIS/{rel}")

        pub = ROOT / "public"
        for root, dirs, files in os.walk(pub, followlinks=False):
            dirs[:] = [
                d for d in dirs
                if not d.startswith(".") and not (Path(root) / d).is_symlink()
            ]
            for fn in sorted(files):
                if fn.startswith("."):
                    continue
                fp = Path(root) / fn
                if fp.is_symlink():
                    continue
                arc = "Andrei-OS-JARVIS/" + str(fp.relative_to(ROOT)).replace("\\", "/")
                zf.write(fp, arc)

        if vault_src is not None and Path(vault_src).is_dir() and not Path(vault_src).is_symlink():
            with vault_fs.VaultFs(Path(vault_src)) as vfs:
                for parts, entry, data in vfs.walk(
                    want=lambda _name: True,
                    cap=lambda _name: _MAX_VAULT_EXPORT_FILE_BYTES + 1,
                    allow_dir=lambda parts: not any(p.startswith(".") for p in parts),
                    allow_file=_allow_vault_export_file,
                ):
                    if entry.dataless or len(data) > _MAX_VAULT_EXPORT_FILE_BYTES:
                        continue
                    arc = "Andrei-OS-JARVIS/vault/Andrei OS Obsidian/" + "/".join(parts)
                    info = zipfile.ZipInfo(arc, date_time=(2020, 1, 1, 0, 0, 0))
                    info.compress_type = zipfile.ZIP_DEFLATED
                    info.external_attr = 0o644 << 16
                    zf.writestr(info, data)
        else:
            print(f"Vault not found at {vault_src} - bundling the app only (no vault/).")

    return out_zip


if __name__ == "__main__":
    out = build_bundle()
    size_kb = out.stat().st_size / 1024
    print(f"Created portable bundle: {out} ({size_kb:.1f} KB)")
