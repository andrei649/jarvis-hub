"""catalog_package.py — the catalog's skills that carry code (H336).

The vendored catalog (:mod:`.hermes_catalog`) holds the bytes of the instruction-only skills.
For a skill with scripts it holds the path, size and sha256 of every file, at the same upstream
commit. This module turns that row into the exact pin the one remote import takes, so a package
with code crosses everything a skill from a source crosses, and then some:

* **Pinned.** :class:`PackagePin` names each file by the digest this release ships. Nobody passes
  a digest in: the owner names the skill, and a file that is not that file refuses the install.
* **Governed.** ``skill.install`` before and after the fetch, ``plugin.egress`` for every file.
* **Scanned.** The whole package is scored before it is placed (H332). A dangerous one is not
  written, and no option of the route changes that.
* **Approved.** It lands with ``PENDING_REVIEW``: no model is offered it and none of its files
  runs until the owner approves the fingerprint of the files they read. A package whose review
  could not show every file whole (:func:`offered`) is not installed at all.
* **Never in the hub.** No package may hold a top-level ``main.py``, which is the one file the
  loader imports. Its Python files under ``scripts/`` run in the closed container
  (:mod:`.isolated_run`), its other programs not at all.

:class:`PackagePlan` moves an installed package to the catalog's commit, or puts its files back:
the whole folder is swapped, the old one is kept, and the new one waits for review again.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import hermes_catalog, readable, source_lock
from .hermes_catalog import Catalog, InstallRefusal
from .pinned_update import UpdatePlan, UpdateRefused, refuse_opted_out
from .remote_pin import RemoteImportRefused, RemoteSkillPin

#: What a review shows, less the install record it shows beside the skill's own files.
MAX_FILES = readable.MAX_FILES - 1
MAX_FILE_BYTES = readable.FILE_CHARS
MAX_PACKAGE_BYTES = readable.TOTAL_CHARS - 16 * 1024


@dataclass(frozen=True, slots=True)
class PackagePin:
    """The exact files of one catalog skill, for the one remote import (``importer``)."""

    repo: str
    commit: str
    entry_path: str
    content_sha256: str
    #: ``(path in the repository, sha256)`` of every file but the SKILL.md.
    references: tuple[tuple[str, str], ...]
    kind: str = hermes_catalog.INSTALL_SOURCE

    def __post_init__(self) -> None:
        RemoteSkillPin(self.repo, self.commit, self.entry_path, self.content_sha256)
        seen = {"skill.md"}
        for path, digest in self.references:
            rel = path.removeprefix(f"{self.folder}/")
            if (rel == path or not hermes_catalog.safe_package_path(rel) or rel.casefold() in seen
                    or not source_lock._SHA64.fullmatch(digest)):
                raise RemoteImportRefused("invalid_pin")
            seen.add(rel.casefold())

    def accept(self, files: dict[str, bytes]) -> None:
        """Refuse a package that holds a file its review could not show as text."""
        for data in files.values():
            try:
                text = data.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise RemoteImportRefused("invalid_skill") from exc
            if "\0" in text:
                raise RemoteImportRefused("invalid_skill")

    @property
    def folder(self) -> str:
        return self.entry_path.rsplit("/", 1)[0]

    def url_of(self, path: str) -> str:
        return f"https://raw.githubusercontent.com/{self.repo}/{self.commit}/{path}"

    def identity(self) -> dict[str, str]:
        return {"source_repository": self.repo, "source_commit": self.commit,
                "source_catalog": hermes_catalog.PACKAGE}

    def recorded_files(self) -> list[dict[str, str]]:
        """Every file as a catalog install records it, so repair, diff and lock read one format."""
        prefix = f"{self.folder}/"
        return [{"path": path.removeprefix(prefix), "sha256": digest}
                for path, digest in ((self.entry_path, self.content_sha256), *self.references)]


def carries_code(entry: dict | None) -> bool:
    return (entry or {}).get("kind") == hermes_catalog.KIND_UPSTREAM_ONLY


def _too_large(files: list[dict]) -> str:
    """Why the owner's review could not show all of these files whole, or ""."""
    big = [str(f["path"]) for f in files if int(f["bytes"]) > MAX_FILE_BYTES]
    if len(files) > MAX_FILES:
        return f"it has {len(files)} files, and a review shows {MAX_FILES}"
    if big:
        return f"{big[0]} is larger than the {MAX_FILE_BYTES // 1024} KiB of a file that a review shows"
    if sum(int(f["bytes"]) for f in files) > MAX_PACKAGE_BYTES:
        return f"it is larger than the {MAX_PACKAGE_BYTES // 1024} KiB that a review shows"
    return ""


def offered(catalog: Catalog, entry: dict, *, held: bool = False) -> tuple[PackagePin | None, InstallRefusal | None]:
    """The pin of a skill with code when it may be installed. ``held``: it is installed already,
    and a decision made later to leave it out does not take its repair away."""
    decided, why = hermes_catalog.decision(str(entry.get("slug") or ""))
    files = entry.get("files") or []
    code = tuple(f["path"] for f in files if f.get("executable"))
    if decided == hermes_catalog.EXCLUDED and not held:
        return None, InstallRefusal("excluded", why, code)
    large = _too_large(files)
    if large:
        return None, InstallRefusal("package_too_large", large, code)
    digests = {f["path"]: str(f["sha256"]) for f in files}
    folder = str(entry.get("path") or "")
    try:
        return PackagePin(str(catalog.index.get("repository") or ""), catalog.commit, f"{folder}/SKILL.md",
                          digests.pop("SKILL.md", ""),
                          tuple((f"{folder}/{rel}", digest) for rel, digest in sorted(digests.items()))), None
    except RemoteImportRefused:
        return None, InstallRefusal("package_unsafe", "the catalog's list of its files is not one Nerva accepts", code)


def locate(ident: str) -> tuple[Catalog, dict | None]:
    """The catalog and the row ``ident`` names; :class:`hermes_catalog.CatalogError` when unreadable."""
    catalog = hermes_catalog.load()
    return catalog, hermes_catalog.resolve(catalog, ident)


@dataclass
class PackagePlan(UpdatePlan):
    """One checked replacement of an installed package by the catalog's. The swap, the kept copy
    and the ledger entry are :class:`.pinned_update.UpdatePlan`'s; what may be replaced is judged
    by the record a catalog install writes."""

    entry: dict = field(default_factory=dict)
    #: The owner asked for the newer version: a file they deleted is their edit, not damage.
    update: bool = False
    restored: tuple[str, ...] = ()

    @property
    def intact(self) -> bool:
        return self.current and not self.replaced and not self.restored

    def verify(self) -> None:
        slug = self.target.name
        if not self.target.exists() and not self.target.is_symlink():
            raise UpdateRefused("not_installed", "this catalog skill is not installed", 404)
        record = hermes_catalog.catalog_record(self.target, self.entry)
        if record is None:
            raise UpdateRefused("not_from_catalog", "this folder was not written by a catalog install of this skill")
        if source_lock.revision_of(record) != self.previous_commit:
            raise UpdateRefused("changed_since_check", f"'{slug}' was changed meanwhile; try again")
        if not self.current:
            refuse_opted_out(self.target)
        refused = source_lock.refusal(self.target, record, force=self.force or self.current)
        if refused is not None:
            raise UpdateRefused(*refused, 503 if refused[0] == "lock_unavailable" else 409)
        try:
            state = hermes_catalog.file_state(self.target, record)
            own = [*state["edited"], *hermes_catalog.added_files(self.target, record)]
        except OSError as exc:
            raise UpdateRefused("unreadable", f"the folder of '{slug}' could not be read; nothing was changed", 503) from exc
        edits = tuple(sorted({*own, *(state["missing"] if self.update else [])}))
        if edits and not self.force:
            raise UpdateRefused("local_edits", "the installed files were edited", files=edits)
        self.replaced, self.restored = tuple(sorted(own)), tuple(state["missing"])


def plan(skills_dir: Path, pin: PackagePin, entry: dict, *, force: bool, update: bool) -> PackagePlan:
    """The checked plan for the installed copy, or :class:`UpdateRefused`. Reads only."""
    target = Path(skills_dir) / entry["slug"]
    record: Any = hermes_catalog.catalog_record(target, entry) or {}
    ready = PackagePlan(target=target, repo=pin.repo, commit=pin.commit,
                        previous_commit=source_lock.revision_of(record), folder=pin.folder, force=force,
                        entry=entry, update=update)
    ready.verify()
    return ready


__all__ = ["PackagePin", "PackagePlan", "carries_code", "locate", "offered", "plan"]
