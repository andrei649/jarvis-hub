"""Compare a catalog package with the local tree without installing or running it.

The comparison says which files change and what the package may do or needs, before and after
(:func:`privileges`, H647), so an update that starts to carry code or to ask for a key is seen
before it is installed.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import stat
import tempfile
from pathlib import Path

from agents.core import archive_safe

from . import signing
from .validate import declared_name, require_valid

logger = logging.getLogger("jarvis.skills.install_preview")

#: The folder the Mac's Finder adds beside the one it compresses.
_MAC_EXTRAS = "__MACOSX"
#: Names listed per kind; a package can declare more (``more`` counts them).
MAX_LISTED = 50


def _is_program(root: Path, name: str) -> bool:
    """A file somebody can run: by its name, or by the ``#!`` it starts with."""
    from .hermes_catalog import is_executable_file

    if is_executable_file(name):
        return True
    with (root / name).open("rb") as stream:
        return stream.read(2) == b"#!"


def privileges(root: Path, *, manifest_at: tuple[str, ...] = ("SKILL.md",)) -> dict[str, list[str]]:
    """What the skill in the folder *root* may do or needs, as names; nothing of it runs.

    ``code`` (its ``main.py``, which Nerva runs inside itself once the owner approved the skill) and
    ``programs`` (files a model can run with its own tools) are read from the files, so a package
    cannot keep quiet about them. The rest is what its SKILL.md declares, its own word: the values
    it wants (``secrets``; ``refused_secrets`` are names Nerva never hands to a skill), the
    ``credential_files``, the ``packages``, ``apps`` and ``tools`` it expects, the ``agents`` it is
    offered to (``*`` for all) and the ``commands`` it answers when a message starts with one.
    """
    from .loader import SkillLoader
    from .skill_secrets import passable

    folder = root.joinpath(*manifest_at[:-1])
    found = SkillLoader.__new__(SkillLoader)._parse_manifest(folder / manifest_at[-1])
    names = [path.relative_to(folder).as_posix() for path in sorted(folder.rglob("*"))
             if path.is_file() and not signing._is_link_like(path)]
    hermes = found.get("hermes") or {}
    wanted = [entry["name"] for entry in found.get("required_environment_variables") or []]
    agents = [agent for agent in found.get("agents") or [] if agent.strip()]
    asked = {
        "code": [name for name in names if name == "main.py"],
        "programs": [name for name in names if name != "main.py" and name not in signing._CONTROL_METADATA
                     and _is_program(folder, name)],
        "secrets": [name for name in wanted if passable(name)],
        "refused_secrets": [name for name in wanted if not passable(name)],
        "credential_files": [entry["path"] for entry in found.get("required_credential_files") or []],
        "packages": found.get("dependencies") or [],
        "apps": found.get("requires_apps") or [],
        "tools": [*(found.get("requires") or []), *(hermes.get("requires_tools") or []),
                  *(hermes.get("requires_toolsets") or [])],
        "agents": ["*"] if not agents or "all" in agents else agents,
        "commands": [entry["command"] for entry in found.get("commands") or [] if entry.get("command")],
    }
    return {kind: list(dict.fromkeys(str(item) for item in items)) for kind, items in asked.items()}


def _shown(asked: dict[str, list[str]]) -> dict:
    """*asked* without the empty kinds and with at most :data:`MAX_LISTED` names in each."""
    shown: dict = {kind: items[:MAX_LISTED] for kind, items in asked.items() if items}
    more = {kind: len(items) - MAX_LISTED for kind, items in asked.items() if len(items) > MAX_LISTED}
    return {**shown, "more": more} if more else shown


def shown_privileges(root: Path) -> dict | None:
    """:func:`privileges` of an installed or held folder for a reply; None when it cannot be read."""
    try:
        return _shown(privileges(root))
    except Exception:
        logger.warning("what skill %s asks for could not be read", root.name, exc_info=True)
        return None


def _more_than(asked: dict[str, list[str]], before: dict[str, list[str]]) -> dict:
    """What *asked* holds and *before* does not. Being offered to every agent covers each of them."""
    new = {kind: [item for item in items if item not in before.get(kind, ())] for kind, items in asked.items()}
    if "*" in before.get("agents", ()):
        new["agents"] = []
    return _shown(new)


def unpack(zip_bytes: bytes, package: Path) -> tuple[tuple[str, ...], bytes, str]:
    """Use exactly the same extraction limits, manifest and name for preview and install.

    A folder around the whole skill (what a file manager puts in a ZIP of a folder) is taken off:
    the loader reads only a SKILL.md at the top. ``_find_manifest`` has made sure that nothing lies
    beside that folder, so no file is lost. The one exception is ``__MACOSX``, in which the Mac keeps
    icons and tags of those files: beside such a folder it is left out."""
    from .marketplace import SKILL_PACKAGE_LIMITS, SkillMarketplace

    written = archive_safe.extract_zip_bytes(zip_bytes, package, limits=SKILL_PACKAGE_LIMITS)
    if not any(len(name) == 1 for name in written) and any(name[0] != _MAC_EXTRAS for name in written):
        written = [name for name in written if name[0] != _MAC_EXTRAS]
    parts = SkillMarketplace._find_manifest(written)
    if len(parts) > 1:
        wrapped = package.with_name(package.name + ".wrapped")
        os.replace(package, wrapped)
        os.replace(wrapped.joinpath(*parts[:-1]), package)
        shutil.rmtree(wrapped, ignore_errors=True)
        # What is at the top now has to be named as strictly as what came at the top.
        parts = SkillMarketplace._find_manifest([name[len(parts) - 1:] for name in written])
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


def preview(marketplace, name: str | None, zip_data: bytes) -> dict:
    """What installing *zip_data* would change. *name* is the catalog's; None takes the package's own."""
    with tempfile.TemporaryDirectory(prefix="nerva-compare-") as tmp:
        package = Path(tmp) / "package"
        parts, _, declared = unpack(zip_data, package)
        if name is not None and declared != name:
            raise ValueError("Package name differs from the catalog")
        name = declared
        _, incoming, _ = _inventory(package)
        valid, reason = signing.verify_skill(package.joinpath(*parts[:-1]))
        check = {"signed": "verified", "integrity-only": "integrity_only"}.get(reason) if valid else None
        asked = privileges(package, manifest_at=parts)
    folder = target(marketplace, name)
    revision, local, installed = _inventory(folder)
    before: dict[str, list[str]] = {}
    if installed:
        try:
            before = privileges(folder)
        except Exception:          # an unreadable local SKILL.md: then everything the package asks for is new
            logger.warning("what the installed skill %s asks for could not be read", name, exc_info=True)
    shared = incoming.keys() & local.keys()
    changed = sorted(key for key in shared if incoming[key] != local[key])
    return {
        "name": name,
        "source_revision": revision,
        "signature_check": check or "unverified",
        "installed": installed,
        "added": sorted(incoming.keys() - local.keys()),
        "removed": sorted(local.keys() - incoming.keys()),
        "changed": changed,
        "unchanged": len(shared) - len(changed),
        # H647: what the package may do or needs, what of it the installed copy did not, and the
        # code both have but not with the same bytes.
        "privileges": _shown(asked),
        "added_privileges": _more_than(asked, before) if installed else {},
        "changed_code": [name for name in changed if name in {*asked["code"], *asked["programs"]}][:MAX_LISTED],
    }
