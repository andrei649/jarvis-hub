"""What an installed extension declares and where it came from, kept beside its package (H028).

The signed manifest of a package holds one hash over both (``plan_hash``), not the words, so
nothing could show an owner what an installed extension asked for unless he still had the
author's folder. The words are kept here, one file per package hash, and are read back only when
they hash to what this hub signed: an edited file is no descriptor.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .manifest import MAX_MANIFEST_BYTES, ExtensionManifest, ManifestError, parse_manifest

_HASH = re.compile(r"[0-9a-f]{64}")
MAX_KEPT_BYTES = MAX_MANIFEST_BYTES * 2


@dataclass(frozen=True, slots=True)
class Kept:
    manifest: ExtensionManifest
    descriptor: dict
    provenance: dict


def _folder() -> Path:
    from ..paths import data_path

    return data_path("extensions", "descriptors")


def members(manifest: ExtensionManifest, provenance: dict) -> dict:
    """What the ``plan_hash`` of an extension's package covers."""
    from .consent import declared_digest
    from .submission import canonical_descriptor

    return {"descriptor": canonical_descriptor(manifest), "declared_digest": declared_digest(manifest),
            "provenance": provenance}


def keep(package_hash: str, value: dict) -> None:
    folder = _folder()
    folder.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=folder, suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            json.dump(value, out, ensure_ascii=False, sort_keys=True)
        os.replace(temporary, folder / f"{package_hash}.json")
    except Exception:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise


def read(signed: dict) -> Kept | None:
    """The words behind the signed manifest of a package, or None when they are not kept (a
    package from before they were) or do not hash to what was signed."""
    from agents.core.acquisition.generator import _canonical_hash

    package_hash = str(signed.get("package_hash") or "")
    if _HASH.fullmatch(package_hash) is None:
        return None
    path = _folder() / f"{package_hash}.json"
    try:
        if path.is_symlink():
            return None
        with path.open("rb") as handle:
            raw = handle.read(MAX_KEPT_BYTES + 1)
        value = json.loads(raw) if len(raw) <= MAX_KEPT_BYTES else None
        if not isinstance(value, dict) or _canonical_hash(value) != signed.get("plan_hash"):
            return None
        return Kept(parse_manifest(value["descriptor"]), value["descriptor"], dict(value["provenance"]))
    except (OSError, ValueError, KeyError, TypeError, RecursionError, ManifestError):
        return None


def sweep(wanted: set[str]) -> None:
    """Delete what belongs to no installed package and no waiting card."""
    with contextlib.suppress(OSError):
        for path in _folder().iterdir():
            if path.suffix in {".json", ".tmp"} and path.stem not in wanted:
                with contextlib.suppress(OSError):
                    path.unlink()


__all__ = ["Kept", "keep", "members", "read", "sweep"]
