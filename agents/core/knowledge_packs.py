"""knowledge_packs.py — 0.21 Offline Knowledge Packs (manifest / verify / install-plan).

Kiwix-style *packs* over the H12.2 drop-folder indexer (`local_docs.py`): a knowledge pack is a
folder of supported documents plus a **manifest** with per-file SHA-256 checksums, so a pack can
be shared/moved and verified before it touches memory.

* ``build_manifest`` — fingerprint a pack folder (supported files only, bounded).
* ``verify_pack`` — tamper/completeness check: ``missing`` / ``modified`` / ``unexpected`` are
  each surfaced (never silently passed).
* ``install_pack`` — verify **first**, then index through the injected ``LocalDocsIndexer``;
  a pack that fails verification is refused (nothing partial enters memory).

Honest by construction: no downloads (fetching a pack is an owner-gated step — this manages
packs already on disk), verification failures name every file, and installs report exactly what
the indexer did. Offline; hashing is content-addressed like the 0.37/0.47 provenance ledgers.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from agents.core.local_docs import SUPPORTED_EXTS

MANIFEST_NAME = "pack.json"
_MAX_FILES = 5000


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(65536), b""):
            h.update(block)
    return h.hexdigest()


def _pack_files(root: Path) -> list[Path]:
    files = [p for p in sorted(root.rglob("*"))
             if p.is_file() and p.suffix.lower() in SUPPORTED_EXTS]
    return files[:_MAX_FILES]


def build_manifest(folder: str | Path, *, name: str = "", version: str = "0.1.0") -> dict:
    """Fingerprint the pack folder into a manifest (supported files only, bounded).

    Each entry: ``{path, sha256, bytes}`` (paths relative to the pack root, POSIX-style so a
    manifest travels across OSes). Deterministic for identical content.
    """
    root = Path(folder).expanduser()
    if not root.is_dir():
        return {"error": f"not a folder: {folder}"}
    entries = [{
        "path": p.relative_to(root).as_posix(),
        "sha256": _sha256(p),
        "bytes": p.stat().st_size,
    } for p in _pack_files(root)]
    return {
        "name": str(name or root.name),
        "version": str(version),
        "files": entries,
        "count": len(entries),
        "total_bytes": sum(e["bytes"] for e in entries),
    }


def write_manifest(folder: str | Path, manifest: dict) -> Path:
    """Persist *manifest* as ``pack.json`` inside the pack folder. Returns the path."""
    root = Path(folder).expanduser()
    out = root / MANIFEST_NAME
    out.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    return out


def load_manifest(folder: str | Path) -> dict | None:
    """Read ``pack.json`` from the pack folder; None if absent/corrupt (caller decides)."""
    p = Path(folder).expanduser() / MANIFEST_NAME
    if not p.exists():
        return None
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else None
    except (ValueError, OSError):
        return None


def verify_pack(folder: str | Path, manifest: dict) -> dict:
    """Check the pack folder against *manifest*.

    Returns ``{ok, missing, modified, unexpected, checked}`` — every discrepancy is named:
    ``missing`` (in manifest, not on disk), ``modified`` (hash mismatch), ``unexpected``
    (supported file on disk that the manifest doesn't know). ``ok`` only when all three are empty.
    """
    root = Path(folder).expanduser()
    m = manifest if isinstance(manifest, dict) else {}
    wanted = {e.get("path"): e.get("sha256") for e in (m.get("files") or [])
              if isinstance(e, dict) and e.get("path")}
    missing: list[str] = []
    modified: list[str] = []
    for rel, digest in wanted.items():
        p = root / rel
        if not p.is_file():
            missing.append(rel)
        elif _sha256(p) != digest:
            modified.append(rel)
    on_disk = {p.relative_to(root).as_posix() for p in _pack_files(root)}
    unexpected = sorted(on_disk - set(wanted))
    return {"ok": not (missing or modified or unexpected),
            "missing": missing, "modified": modified,
            "unexpected": unexpected, "checked": len(wanted)}


async def install_pack(folder: str | Path, indexer, *, manifest: dict | None = None) -> dict:
    """Verify the pack, then index it into memory through *indexer* (a ``LocalDocsIndexer``).

    Refuses to index anything when verification fails (``installed: False`` + the named
    discrepancies) — a tampered or incomplete pack never partially enters memory. With no
    manifest on disk or passed in, refuses too (a pack without a manifest is just a folder —
    use the plain drop-folder indexer for that, deliberately).
    """
    m = manifest or load_manifest(folder)
    if not m:
        return {"installed": False, "reason": "no_manifest",
                "hint": "build_manifest()+write_manifest() first, or use the drop-folder indexer"}
    check = verify_pack(folder, m)
    if not check["ok"]:
        return {"installed": False, "reason": "verification_failed", "verify": check}
    result = await indexer.index(folder)
    return {"installed": "error" not in result, "pack": m.get("name"),
            "version": m.get("version"), "verify": check, "index": result}


CURATED_PACK_CATALOG: tuple[dict[str, object], ...] = (
    {
        "id": "python-stdlib-ref",
        "name": "Python 3.12 Standard Library Digest",
        "domain": "engineering",
        "format": "markdown",
        "offline_ready": True,
        "description": "Offline reference notes for core Python stdlib modules, asyncio, sqlite3, and pathlib.",
    },
    {
        "id": "owasp-agentic-security",
        "name": "OWASP Agentic & LLM Top-10 Playbook",
        "domain": "security",
        "format": "markdown",
        "offline_ready": True,
        "description": "Curated threat models, prompt-injection defenses, capability scoping, and SSRF controls.",
    },
    {
        "id": "nerva-ops-handbook",
        "name": "Nerva Local-First Operations Handbook",
        "domain": "operations",
        "format": "markdown",
        "offline_ready": True,
        "description": "Offline runbooks for backup/restore, H011 checkpoints, safe mode, and air-gapped recovery.",
    },
)


def list_curated_catalog() -> list[dict[str, object]]:
    """Return the built-in curated offline pack catalog (0.21)."""
    return [dict(item) for item in CURATED_PACK_CATALOG]


def list_installed_packs(packs_root: str | Path) -> list[dict[str, object]]:
    """Inspect all verified/unverified pack folders under *packs_root*."""
    root = Path(packs_root).expanduser()
    if not root.is_dir():
        return []
    out: list[dict[str, object]] = []
    for child in sorted(root.iterdir()):
        if not child.is_dir():
            continue
        manifest = load_manifest(child)
        if manifest is None:
            out.append({"name": child.name, "path": str(child), "verified": False, "reason": "no_manifest"})
            continue
        verdict = verify_pack(child, manifest)
        out.append({
            "name": str(manifest.get("name") or child.name),
            "version": str(manifest.get("version") or "0.1.0"),
            "path": str(child),
            "files": int(manifest.get("count") or len(manifest.get("files") or [])),
            "total_bytes": int(manifest.get("total_bytes") or 0),
            "verified": bool(verdict["ok"]),
            "verify": verdict,
        })
    return out


def stage_local_pack(
    source_folder: str | Path,
    packs_root: str | Path,
    *,
    owner_approved: bool = False,
) -> dict[str, object]:
    """Owner-gated offline pack staging: verifies SHA-256 manifest before copying into *packs_root*."""
    import re
    import shutil

    if not owner_approved:
        return {"staged": False, "reason": "owner_approval_required"}
    src = Path(source_folder).expanduser()
    manifest = load_manifest(src)
    if not manifest:
        return {"staged": False, "reason": "no_manifest"}
    check = verify_pack(src, manifest)
    if not check["ok"]:
        return {"staged": False, "reason": "verification_failed", "verify": check}
    slug = re.sub(r"[^a-z0-9._-]+", "-", str(manifest.get("name") or src.name).strip().lower()).strip("-")
    if not slug:
        return {"staged": False, "reason": "invalid_pack_name"}
    dest_root = Path(packs_root).expanduser()
    dest_root.mkdir(parents=True, exist_ok=True)
    dest = dest_root / slug
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(src, dest)
    recheck = verify_pack(dest, load_manifest(dest) or {})
    return {
        "staged": bool(recheck["ok"]),
        "pack": slug,
        "version": manifest.get("version", "0.1.0"),
        "destination": str(dest),
        "verify": recheck,
    }
