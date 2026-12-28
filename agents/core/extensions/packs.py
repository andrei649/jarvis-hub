"""H571 — a reproducible set of extensions, pinned by exact content and installed one card each.

Hermes' plugin packs pin every plugin to an exact 40-character commit (tags and branches
refused), may seed non-secret config but never consent, run the per-plugin consent
flow on install (never bulk-granted) and are capped at 1 MiB
(acp-mcp-dev.plugin-packs). Nerva's pack is the same contract over what Nerva installs:

.. code-block:: json

    {"pack_version": 1,
     "extensions": [
       {"id": "boats", "version": "1.0.0", "directory": "boats",
        "declared_digest": "<sha256>", "descriptor_sha256": "<sha256>",
        "source_sha256": "<sha256>", "test_sha256": "<sha256>"},
       {"id": "tides", "version": "2.1.0", "distribution": "nerva-tides",
        "declared_digest": "<sha256>", "descriptor_sha256": "<sha256>",
        "source_sha256": "<sha256>", "test_sha256": "<sha256>"},
       {"id": "winds", "version": "0.3.0",
        "git": {"url": "https://github.com/acme/winds", "commit": "<40 hex>", "path": "ext"},
        "declared_digest": "<sha256>", "descriptor_sha256": "<sha256>",
        "source_sha256": "<sha256>", "test_sha256": "<sha256>"}
     ]}

* **Exact pins only.** Each entry names one exact version and the sha256 of its
  ``main.py``, its ``test_extension.py``, its canonical descriptor (``version`` and
  ``requires`` included) and its declared surface (the consent digest).
  There is no range, tag or "latest": a pin is 64 lowercase hex characters or the pack
  is refused. An entry's bytes come from a directory beside the pack, an installed
  distribution or, read by the hub, a Git repository at one exact 40-hex commit (H356; a
  branch or a tag is ``pin_not_exact``), and they must hash to the pins.
* **Nothing but pins.** Consent (``consent``, ``granted_capabilities``,
  ``capabilities_consent``) and config seeds are refused by name: a pack cannot carry an
  agreement, and Nerva extensions have no host configuration to seed.
* **One card each.** Installing a pack verifies every entry first (any mismatch refuses
  the whole pack before anything is submitted), then submits each extension separately
  in dependency order — one ``extensions.install`` card per extension, each accepted on
  its own, and each still needing its own consent and activation afterwards. ``nerva
  extensions pack activate`` asks for those member by member and has no yes for all.
* **Signed by its publisher, when he signs.** ``origin`` holds his public key and a signature over the
  rest of the pack (:mod:`.origin`). The owner names the key he was given, and the hub checks it again.
* **Bounded.** 1 MiB, at most 64 entries, unique ids, relative directories that stay
  inside the pack's folder and are not symlinks.
"""

from __future__ import annotations

import json
import re
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from .manifest import (
    ExtensionManifest,
    ManifestError,
    _unique_object,
    parse_manifest,
    validate_catalog,
)
from .origin import OriginError, publisher
from .origin import sign as sign_pack
from .submission import AuthoredExtension, SubmissionError, read_directory, read_installed

PACK_VERSION = 1
MAX_PACK_BYTES = 1024 * 1024
MAX_PACK_EXTENSIONS = 64
_PIN = re.compile(r"[0-9a-f]{64}")
_PIN_FIELDS = ("declared_digest", "descriptor_sha256", "source_sha256", "test_sha256")
_REFUSED_KEYS = frozenset({"consent", "granted_capabilities", "capabilities_consent", "config", "config_seed",
                           "config_seeds", "settings", "secrets", "env"})
_ENTRY_KEYS = frozenset({"id", "version", "directory", "distribution", "git", *_PIN_FIELDS})
_SOURCES = ("directory", "distribution", "git")
_DISTRIBUTION = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._-]{0,126}[A-Za-z0-9])?")


class PackError(ValueError):
    def __init__(self, reason: str, index: int | None = None):
        super().__init__(reason)
        self.reason = reason
        self.index = index


def descriptor_sha256(manifest: ExtensionManifest) -> str:
    """SHA-256 of the canonical descriptor — what the card and the package hash bind,
    including ``version`` and ``requires``, which the consent digest leaves out."""
    import hashlib

    from .submission import canonical_descriptor

    canonical = json.dumps(canonical_descriptor(manifest), sort_keys=True, separators=(",", ":"),
                           ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def pins(manifest: ExtensionManifest, source_sha256: str, test_sha256: str) -> dict:
    from .consent import declared_digest

    return {"declared_digest": declared_digest(manifest), "descriptor_sha256": descriptor_sha256(manifest),
            "source_sha256": source_sha256, "test_sha256": test_sha256}


def _pins(authored: AuthoredExtension) -> dict:
    return pins(authored.manifest, authored.source_sha256, authored.test_sha256)


@dataclass(frozen=True, slots=True)
class RemoteExtension:
    """A member that the hub reads itself: this commit, and these pins."""

    manifest: ExtensionManifest
    git: dict
    pins: dict


def _check_git(git: object, index: int) -> None:
    from .git_read import COMMIT, GitRefused
    from .git_source import Address, parse_address, valid_path

    if not isinstance(git, dict) or not {"url", "commit"} <= set(git) <= {"url", "commit", "path"} or any(
            not isinstance(value, str) for value in git.values()):
        raise PackError("invalid_entry", index)
    if COMMIT.fullmatch(git["commit"]) is None:
        raise PackError("pin_not_exact", index)
    try:
        if parse_address(git["url"]) != Address(git["url"]) or not valid_path(git.get("path", "")):
            raise PackError("invalid_git_address", index)
    except GitRefused:
        raise PackError("invalid_git_address", index) from None


def parse_pack(raw: bytes) -> list[dict]:
    """Validate a pack's shape and its signature, if it has one. Returns its entries; reads no extension."""
    return parse_signed(raw)[0]


def parse_signed(raw: bytes) -> tuple[list[dict], str | None]:
    """The entries of a pack, and the key of the publisher who signed it."""
    if len(raw) > MAX_PACK_BYTES:
        raise PackError("pack_too_large")
    try:
        value = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique_object)
    except ManifestError:
        raise PackError("duplicate_json_key") from None
    except (ValueError, RecursionError):
        raise PackError("pack_unreadable") from None
    if not isinstance(value, dict):
        raise PackError("pack_unreadable")
    if set(value) & _REFUSED_KEYS:
        raise PackError("pack_carries_consent_or_config")
    if set(value) - {"origin"} != {"pack_version", "extensions"}:
        raise PackError("invalid_pack_fields")
    if type(value["pack_version"]) is not int or value["pack_version"] != PACK_VERSION:
        raise PackError("unsupported_pack_version")
    entries = value["extensions"]
    if not isinstance(entries, list) or not 1 <= len(entries) <= MAX_PACK_EXTENSIONS:
        raise PackError("pack_capacity")
    seen = set()
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            raise PackError("invalid_entry", index)
        if set(entry) & _REFUSED_KEYS:
            raise PackError("pack_carries_consent_or_config", index)
        if set(entry) - _ENTRY_KEYS or not {"id", "version", *_PIN_FIELDS} <= set(entry):
            raise PackError("invalid_entry_fields", index)
        if sum(name in entry for name in _SOURCES) != 1:
            raise PackError("entry_needs_one_source", index)
        if any(not isinstance(entry[name], str) or _PIN.fullmatch(entry[name]) is None for name in _PIN_FIELDS):
            raise PackError("pin_not_exact", index)
        if not isinstance(entry["id"], str) or not isinstance(entry["version"], str):
            raise PackError("invalid_entry", index)
        if entry["id"] in seen:
            raise PackError("extension_collision", index)
        seen.add(entry["id"])
        if "directory" in entry:
            directory = entry["directory"]
            if (not isinstance(directory, str) or not directory or "\\" in directory
                    or PurePosixPath(directory).is_absolute() or ".." in PurePosixPath(directory).parts):
                raise PackError("directory_outside_pack", index)
        elif "git" in entry:
            _check_git(entry["git"], index)
        elif not isinstance(entry["distribution"], str) or _DISTRIBUTION.fullmatch(entry["distribution"]) is None:
            raise PackError("invalid_entry", index)
    try:
        return entries, publisher(value)
    except OriginError as exc:
        raise PackError(exc.reason) from None


def _read_entry(entry: dict, base: Path, index: int, distributions=None, remote=None) -> AuthoredExtension | RemoteExtension:
    if "git" in entry:
        if remote is None:
            raise PackError("entry_needs_the_hub", index)
        return _remote_entry(entry, remote(entry["git"]), index)
    try:
        if "directory" in entry:
            target = base / PurePosixPath(entry["directory"])
            resolved = target.resolve()
            if (target.is_symlink() or resolved == base.resolve()
                    or base.resolve() not in resolved.parents):
                raise PackError("directory_outside_pack", index)
            authored = read_directory(target)
            authored = AuthoredExtension(authored.manifest, authored.code, authored.test_code, {"kind": "pack"})
        else:
            authored = read_installed(entry["id"], distributions=distributions)
            if re.sub(r"[-_.]+", "-", authored.provenance.get("distribution", "")).lower() != re.sub(
                    r"[-_.]+", "-", entry["distribution"]).lower():
                raise PackError("distribution_mismatch", index)
    except SubmissionError as exc:
        raise PackError(exc.reason, index) from None
    if authored.manifest.id != entry["id"] or authored.manifest.version != entry["version"]:
        raise PackError("version_mismatch", index)
    if _pins(authored) != {name: entry[name] for name in _PIN_FIELDS}:
        raise PackError("pin_mismatch", index)
    return authored


def _remote_entry(entry: dict, seen: object, index: int) -> RemoteExtension:
    """What the hub read at the pinned commit, held against the pins like a folder from the disk."""
    try:
        manifest = parse_manifest(seen["descriptor"])
        served, digests = seen["commit"], seen["pins"]
    except (ManifestError, KeyError, TypeError):
        raise PackError("malformed_response", index) from None
    if served != entry["git"]["commit"]:
        raise PackError("pin_mismatch", index)
    if manifest.id != entry["id"] or manifest.version != entry["version"]:
        raise PackError("version_mismatch", index)
    wanted = {name: entry[name] for name in _PIN_FIELDS}
    if digests != wanted or descriptor_sha256(manifest) != entry["descriptor_sha256"]:
        raise PackError("pin_mismatch", index)
    return RemoteExtension(manifest, {"path": "", **entry["git"]}, wanted)


def read_pack(path: str | Path) -> list[dict]:
    """The entries of a pack file, checked in shape. Reads no extension."""
    return parse_pack(read_bytes(path))


def read_bytes(path: str | Path) -> bytes:
    """A pack file as it is on the disk, at most one byte more than a pack may have."""
    pack = Path(path)
    if pack.is_symlink() or not pack.is_file():
        raise PackError("pack_unreadable")
    try:
        with pack.open("rb") as handle:
            return handle.read(MAX_PACK_BYTES + 1)
    except OSError:
        raise PackError("pack_unreadable") from None


def load_pack(path: str | Path, *, distributions=None, remote: Callable[[dict], object] | None = None,
              entries: list[dict] | None = None) -> list[AuthoredExtension | RemoteExtension]:
    """Every pinned extension, verified against its pins, in dependency order.

    Any entry that does not match refuses the whole pack: nothing is submitted for a
    pack that is not exactly what it says. *remote* asks the hub to read a Git entry. *entries* are
    the ones of this file when the caller has read it already.
    """
    entries, base = read_pack(path) if entries is None else entries, Path(path).parent
    authored = [_read_entry(entry, base, index, distributions, remote) for index, entry in enumerate(entries)]
    try:
        catalog = validate_catalog([item.manifest for item in authored])
    except ManifestError as exc:
        raise PackError(str(exc)) from None
    if catalog["issues"]:
        raise PackError(catalog["issues"][0]["reason"])
    by_id = {item.manifest.id: item for item in authored}
    return [by_id[name] for name in catalog["order"]]


def _installed_entry(found: dict) -> dict:
    """A pack entry out of what the hub says of an installed extension, by where it came from."""
    source, digests = found.get("provenance") or {}, found.get("pins")
    if not isinstance(digests, dict):
        raise PackError("descriptor_not_kept")
    if source.get("kind") in {"git", "catalog"}:
        where = {"git": {"url": source["url"], "commit": source["commit"], **({"path": source["path"]} if source.get("path") else {})}}
    elif source.get("kind") == "distribution":
        where = {"distribution": source.get("distribution")}
    else:
        raise PackError("installed_from_a_folder")
    return {"id": found["id"], "version": found["version"], **where, **digests}


def write_copy(found: dict, base: Path) -> Path:
    """The files of an installed extension, as the hub gives them out, in a new folder of its name
    beside the pack. The set can then be installed again without a network."""
    folder = Path(base) / str(found["id"])
    texts = {"extension.json": json.dumps(found["descriptor"], indent=2, sort_keys=True) + "\n",
             "main.py": found["source"], "test_extension.py": found["test"]}
    try:
        folder.mkdir()
        for name, text in texts.items():
            (folder / name).write_bytes(text.encode("utf-8"))
    except FileExistsError:
        raise PackError("folder_exists") from None
    except OSError:
        shutil.rmtree(folder, ignore_errors=True)       # not there before, or the first branch had answered
        raise PackError("folder_unwritable") from None
    return folder


def vouched_by(raw: bytes, named: str, extension: str, version: str, digests: dict) -> str:
    """The key of the publisher when his pack *raw* pins exactly this extension and the owner named him.
    The hub asks this of what it was sent, whatever the program that sent it had checked."""
    from .origin import require

    entries, signed_by = parse_signed(raw)
    try:
        require(signed_by, named)
    except OriginError as exc:
        raise PackError(exc.reason) from None
    entry = next((row for row in entries if row["id"] == extension), None)
    if entry is None or entry["version"] != version or {name: entry[name] for name in _PIN_FIELDS} != digests:
        raise PackError("not_what_the_publisher_signed")
    return signed_by


def export_pack(directories, out: str | Path, *, installed=(), key_file: str | Path | None = None) -> dict:
    """Pin author directories into a pack file next to them (relative paths only), and
    *installed* extensions, as the hub describes them, by the commit they came from. With *key_file*
    the publisher signs it."""
    out = Path(out)
    base = out.parent.resolve()
    entries = []
    for directory in directories:
        target = Path(directory)
        try:
            authored = read_directory(target)
        except SubmissionError as exc:
            raise PackError(exc.reason) from None
        resolved = target.resolve()
        if base not in resolved.parents:
            raise PackError("directory_outside_pack")
        entries.append({"id": authored.manifest.id, "version": authored.manifest.version,
                        "directory": resolved.relative_to(base).as_posix(), **_pins(authored)})
    entries += [_installed_entry(found) for found in installed]
    pack = {"pack_version": PACK_VERSION, "extensions": entries}
    if key_file is not None:
        try:
            pack = sign_pack(pack, key_file)
        except OriginError as exc:
            raise PackError(exc.reason) from None
    raw = (json.dumps(pack, indent=2, sort_keys=True) + "\n").encode("utf-8")
    parse_pack(raw)
    out.write_bytes(raw)
    return pack


__all__ = ["MAX_PACK_BYTES", "MAX_PACK_EXTENSIONS", "PACK_VERSION", "PackError", "RemoteExtension", "export_pack",
           "load_pack", "parse_pack", "parse_signed", "pins", "read_bytes", "read_pack", "vouched_by", "write_copy"]
