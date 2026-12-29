"""H343: a skill from outside this release is scored again before it loads, whenever its bytes changed.

An approval and a signature cover the exact bytes they were given for. The loader asks here
before it registers a skill: the content it is about to load (the snapshot the trust checks
ran on, and the control files a snapshot leaves out, since a payload can be put in those
too) goes through the package scan (:mod:`agents.core.skills.package_scan`), whose reports
are kept by content hash. So the same bytes are scored once and one changed byte is a new
scan. A held skill is registered so that the owner can see and review it, and is otherwise
absent: no code is imported, nothing of it reaches a prompt or ``skill_view``.

A skill is loaded when the hub starts, reloads or installs, and an edit made after that is not
in memory; but a script the text names is run from the folder. So every turn begins with
:func:`refresh`: a skill whose folder changed since its load is loaded again, through the
same checks.

A scan can take seconds. A caller on the event loop never waits for one that needs a
process of its own: the skill is held as :data:`PENDING_SCAN` until a load off the loop
(the callers of ``discover`` run :meth:`SkillLoader.prescan` first).
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import package_scan, signing

logger = logging.getLogger("jarvis.skills.load_check")

#: Why a skill is held. ``CHANGED``: the owner approved other bytes at this place.
#: ``DOUBTFUL`` holds a project's skill only: nobody reviewed it when it arrived.
#: ``UNAPPROVED``: it carries a ``main.py`` that Nerva would run inside itself, and the owner never said yes.
#: ``SIGNATURE``: a signature with a key lies beside other bytes than the ones it was made for.
CHANGED, DANGEROUS, DOUBTFUL, UNAPPROVED = "changed", "dangerous", "doubtful", "unapproved"
SIGNATURE = "signature"
UNSCANNED, PENDING_SCAN = "unscanned", "pending_scan"

HOLD_TEXT = {
    CHANGED: "its files changed after you approved them: review them and approve again",
    DANGEROUS: "the package check found a dangerous line; it cannot be approved until that line is gone",
    DOUBTFUL: "the package check found lines that need your review before it can load",
    UNAPPROVED: "it has code of its own that you have not approved: review its files, then approve them",
    SIGNATURE: "its signature does not fit its files (they changed after it was signed, or another key signed "
               "it): review them and approve them",
    UNSCANNED: "the package check could not run, so it is not loaded: run /reload_skills to try again",
    PENDING_SCAN: "it is not checked yet: the next message goes on with it, or run /reload_skills",
}


@dataclass(frozen=True)
class LoadCheck:
    hold: str = ""
    #: The scan's report, or None when there is none (not scored).
    report: dict[str, Any] | None = None


def _control_files(path: Path) -> dict[str, bytes]:
    """The signature and the review markers, which a snapshot leaves out (it refuses links
    and special files, so these are plain files)."""
    controls = {name: Path(path) / name for name in sorted(signing._CONTROL_METADATA)}
    return {name: control.read_bytes() for name, control in controls.items() if control.is_file()}


def package_files(path: Path, snapshot: signing.SkillSourceSnapshot) -> list[package_scan.PackageFile]:
    """What would be loaded: the snapshot's bytes, and the control files beside them."""
    return package_scan.files_of({**{item.relative_path: item.content for item in snapshot.files},
                                  **_control_files(path)})


def _on_event_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


def _kept(content_sha256: str) -> package_scan.PackageScan | None:
    """The report the package scan kept for these bytes, if it has one."""
    try:
        return package_scan.ScanStore().attestation(content_sha256)
    except Exception:
        logger.warning("the kept skill scans could not be read", exc_info=True)
        return None


def report_for(path: Path, snapshot: signing.SkillSourceSnapshot) -> dict[str, Any] | None:
    """The scan's report for these bytes; None when they are not scored yet and this caller
    may not wait for it. A failed scan raises."""
    return _report(package_files(path, snapshot))


def _report(files: list[package_scan.PackageFile]) -> dict[str, Any] | None:
    digest = package_scan.package_sha256(files)
    scan = _kept(digest)
    if scan is None:
        large = sum(size for _, size, _ in files) > package_scan.IN_PROCESS_BYTES
        if large and _on_event_loop() and digest not in package_scan._CUT_SHORT:
            return None
        scan = package_scan.attested_scan(files)
    return package_scan.with_reviews(scan).as_dict()


def check(path: Path, snapshot: signing.SkillSourceSnapshot, *, vouched: bool, approved_before: bool,
          project: bool, signed_before: bool = False) -> LoadCheck:
    """Whether the skill at ``path`` may load with these bytes.

    ``vouched``: the owner approved exactly these bytes, or signed them with the owner's
    key. They load, and the report is kept with the skill. (The hub gives neither to a
    package the scan calls dangerous.) The control files are in neither, so those are judged
    also then. ``approved_before``: an approval of other bytes exists for this place.
    ``signed_before``: the folder has a signature with a key that does not fit these bytes."""
    if vouched:
        return _vouched(path, snapshot)
    try:
        report = report_for(path, snapshot)
    except Exception:
        logger.warning("skill at %s could not be scored before loading", path, exc_info=True)
        return LoadCheck(UNSCANNED)
    if report is None:
        return LoadCheck(PENDING_SCAN)
    if report["verdict"] == package_scan.DANGEROUS:
        return LoadCheck(DANGEROUS, report)
    if approved_before:
        return LoadCheck(CHANGED, report)
    if signed_before:
        return LoadCheck(SIGNATURE, report)
    if project and report["verdict"] != package_scan.SAFE:
        return LoadCheck(DOUBTFUL, report)
    return LoadCheck("", report)


def _vouched(path: Path, snapshot: signing.SkillSourceSnapshot) -> LoadCheck:
    try:
        controls = _control_files(path)
        if controls:
            beside = _report(package_scan.files_of(controls))
            if beside is None:
                return LoadCheck(PENDING_SCAN)
            if beside["verdict"] == package_scan.DANGEROUS:
                return LoadCheck(DANGEROUS, beside)
    except Exception:
        logger.warning("the files beside the approved ones at %s could not be scored", path, exc_info=True)
        return LoadCheck(UNSCANNED)
    try:
        return LoadCheck("", report_for(path, snapshot))
    except Exception:
        logger.warning("approved skill at %s loads without a new score", path, exc_info=True)
        return LoadCheck()


# ── an edit after the load ───────────────────────────────────────────────────

#: How long one turn may spend on loading changed skills again; the rest is held until the next.
REFRESH_SECONDS = 20.0
_REFRESH = threading.Lock()


def disk_stamp(path: Path) -> tuple:
    """What the file system says of every entry of a skill folder: another stamp means that a file
    may have changed. The change time is in it because a file's own time can be set back.
    A folder that cannot be listed has a stamp of its own (its snapshot is refused as well)."""
    out, pending = [], [str(path)]
    try:
        while pending:
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    info = os.lstat(entry.path)
                    out.append((entry.path, info.st_mode, info.st_ino, info.st_size, info.st_mtime_ns,
                                info.st_ctime_ns))
                    if entry.is_dir(follow_symlinks=False):
                        pending.append(entry.path)
    except OSError:
        return ("unreadable",)
    return tuple(sorted(out))


def _set_aside(skill: Any, hold: str) -> None:
    """Hold a loaded skill: what it offered is taken from it."""
    skill.hold, skill.sandboxed = hold, True
    skill.module, skill.commands, skill.view_files = None, {}, {}


def refresh(loader: Any) -> list[str]:
    """Load again, through the checks, every skill of ``loader`` whose folder changed since it
    was loaded, and return their names. Called when a turn begins, off the event loop.
    A folder that is gone is left to the next discovery. Never raises."""
    from .loader import SkillLoader

    if not isinstance(loader, SkillLoader):
        return []
    changed: list[str] = []
    with _REFRESH:
        deadline = time.monotonic() + REFRESH_SECONDS
        for name, skill in list(loader.skills.items()):
            known, folder = getattr(skill, "disk_stamp", None), Path(getattr(skill, "path", ""))
            if known is None:
                continue
            now = disk_stamp(folder)
            if not folder.is_dir() or (now == known and skill.hold != PENDING_SCAN):
                continue
            if time.monotonic() > deadline:
                _set_aside(skill, PENDING_SCAN)
                continue
            try:
                fresh = _loaded_again(loader, folder)
            except Exception:
                logger.warning("skill '%s' changed on disk and could not be read again: it is held", name,
                               exc_info=True)
                _set_aside(skill, UNSCANNED)
                skill.disk_stamp = now                     # tried once for this content
                continue
            if loader.skills.get(name) is not skill:
                continue                                   # an install or an approval was quicker
            changed.append(name)
            _replace(loader, name, skill, fresh)
    return changed


def _loaded_again(loader: Any, folder: Path) -> Any:
    """The skill in ``folder`` as a load of its present bytes gives it; None when it holds none
    any more. Read apart, so that no other skill's place in the registry is touched."""
    from .loader import SkillLoader

    reader = SkillLoader(approval_store=loader._approval_store)
    reader._staging_discovery = True
    reader._load_skill(folder, discovery_root=folder.parent)
    return next(iter(reader.skills.values()), None)


def _replace(loader: Any, name: str, old: Any, fresh: Any) -> None:
    if fresh is not None:
        fresh.usage_hook = old.usage_hook
        if fresh.name == name:
            loader._register(name, fresh)
            return
    # Its SKILL.md is gone, your load set leaves it out, or it calls itself something else now.
    rest = {known: skill for known, skill in loader.skills.items() if skill is not old}
    if fresh is not None and fresh.name in rest:
        logger.warning("skill '%s' now calls itself '%s', which another skill has: it is left out", name, fresh.name)
        fresh = None
    loader.skills = {**rest, **({fresh.name: fresh} if fresh is not None else {})}


__all__ = ["CHANGED", "DANGEROUS", "DOUBTFUL", "HOLD_TEXT", "PENDING_SCAN", "SIGNATURE", "UNSCANNED", "LoadCheck", "check",
           "disk_stamp", "package_files", "refresh", "report_for"]
