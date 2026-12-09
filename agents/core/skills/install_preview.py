"""Compare a catalog package with the local tree without installing or running it."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import tempfile
from pathlib import Path

from agents.core import archive_safe

from . import signing
from .validate import declared_name, require_valid


def unpack(zip_bytes: bytes, package: Path) -> tuple[tuple[str, ...], bytes, str]:
    """Use exactly the same extraction limits, manifest and name for preview and install."""
    from .marketplace import SKILL_PACKAGE_LIMITS, SkillMarketplace

    written = archive_safe.extract_zip_bytes(zip_bytes, package, limits=SKILL_PACKAGE_LIMITS)
    parts = SkillMarketplace._find_manifest(written)
    manifest = package.joinpath(*parts).read_bytes()
    require_valid(manifest)
    return parts, manifest, declared_name(manifest) or ""


def _inventory(root: Path) -> tuple[str, dict[str, str], bool]:
    """Bind all files, including approval markers. Return only content names for display."""
    from .marketplace import SKILL_PACKAGE_LIMITS

    try:
        try:
            root.lstat()
        except FileNotFoundError:
            return hashlib.sha256(b"absent").hexdigest(), {}, False
        if signing._is_link_like(root) or not root.is_dir():
            raise ValueError("Cannot compare this skill folder")
        entries = {}
        remaining = SKILL_PACKAGE_LIMITS.max_bytes
        pending = [root]
        while pending:
            for path in pending.pop().iterdir():
                name = path.relative_to(root).as_posix()
                if signing._is_link_like(path):
                    raise ValueError("Linked skill files cannot be compared")
                before = path.lstat()
                if stat.S_ISDIR(before.st_mode):
                    pending.append(path)
                    continue
                if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
                    raise ValueError("Only ordinary skill files can be compared")
                remaining -= before.st_size
                if remaining < 0 or len(entries) >= SKILL_PACKAGE_LIMITS.max_members:
                    raise ValueError("Skill exceeds the comparison limits")
                with path.open("rb") as stream:
                    entries[name] = hashlib.file_digest(stream, "sha256").hexdigest()
                after = path.lstat()
                if not os.path.samestat(before, after) or (before.st_size, before.st_mtime_ns) != (
                    after.st_size, after.st_mtime_ns
                ):
                    raise ValueError("Skill changed during comparison")
    except OSError as exc:
        raise ValueError("Could not read the complete skill folder") from exc

    encoded = json.dumps([root.name, entries], sort_keys=True).encode()
    for control in signing._CONTROL_METADATA:
        entries.pop(control, None)
    return hashlib.sha256(encoded).hexdigest(), entries, True


def source_revision(target_dir: Path) -> str:
    return _inventory(target_dir)[0]


def target(marketplace, name: str) -> Path:
    resolved = marketplace._safe_skill_dir(name)
    direct = marketplace.skills_dir.resolve() / name.lower().replace(" ", "_").strip()
    if resolved != direct or (direct.exists() and signing._is_link_like(direct)):
        raise ValueError("Review requires a direct skill folder")
    return resolved


def preview(marketplace, name: str, zip_data: bytes) -> dict:
    with tempfile.TemporaryDirectory(prefix="nerva-compare-") as tmp:
        package = Path(tmp) / "package"
        parts, _, declared = unpack(zip_data, package)
        if declared != name:
            raise ValueError("Package name differs from the catalog")
        _, incoming, _ = _inventory(package)
        valid, reason = signing.verify_skill(package.joinpath(*parts[:-1]))
        check = {"signed": "verified", "integrity-only": "integrity_only"}.get(reason) if valid else None
    revision, local, installed = _inventory(target(marketplace, name))
    shared = incoming.keys() & local.keys()
    changed = sorted(key for key in shared if incoming[key] != local[key])
    return {
        "source_revision": revision,
        "signature_check": check or "unverified",
        "installed": installed,
        "added": sorted(incoming.keys() - local.keys()),
        "removed": sorted(local.keys() - incoming.keys()),
        "changed": changed,
        "unchanged": len(shared) - len(changed),
    }
