"""source_lock.py — the lock of each skill installed from a pinned source (H335).

A lockfile says where each installed skill came from: its source, the exact revision, the
path and the sha256 of every file. The hub writes that record into the skill's own folder
(``manifest.json``), where any program, the skill's own code included, can change it. The
lock is the copy that counts: the same record as the skill ledger (:mod:`.mutation_ledger`)
stored it when the hub placed the skill, on a line whose digest is in the hash-chained audit
log. There is no second file to keep in step, and an undo of an update takes the lock back
with the files, because the ledger recorded both.

:func:`check` compares the two. An update asks it before anything is fetched or written, and
one that fetches (``pinned_update``) again right before the folders are swapped:

* ``verified``: the folder's record is the one the hub wrote;
* ``mismatch``: it says something else. The update would go to a source, or replace files,
  that another program chose, so it is refused and nothing overrides that;
* ``not_locked``: the ledger has no record of placing this skill (it was installed before the
  ledger existed, or copied in by hand);
* ``unconfirmed``: there is a record that agrees, but the audit log does not confirm it (its
  row was dropped after ``retention.audit_ttl_days``, could not be written, or the line was
  added by someone else), and no confirmed record says otherwise: that is a ``mismatch``.

For the last two the owner can decide: the refusal names the source and takes ``force``.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .mutation_ledger import PLACING, SkillLedgerError, SkillMutationLedger, ledger

logger = logging.getLogger("jarvis.skills.source_lock")

VERIFIED, MISMATCH = "verified", "mismatch"
NOT_LOCKED, UNCONFIRMED = "not_locked", "unconfirmed"

#: What the lock holds of an install record: where the skill came from and what was written.
#: The install id too: the owner's opt-out and pin belong to it.
FIELDS = ("source", "source_catalog", "source_repository", "source_release_tag", "source_commit", "source_tree",
          "source_origin", "source_snapshot", "source_version", "source_path", "content_sha256", "skill_md_sha256",
          "source_files", "install_id")
_SHA40 = re.compile(r"[0-9a-f]{40}\Z")
_SHA64 = re.compile(r"[0-9a-f]{64}\Z")
#: Operations that bring back what an earlier entry held. Any other one that finds the folder
#: gone and leaves it there does the same (the curator, a folder moved back by hand).
_RETURNING = frozenset({"restore", "restore_undone", "undo_interrupted_update"})


def revision_of(record: Mapping) -> str:
    """The exact revision an install record names: a commit, or the digest of what a site or
    registry served (``site_sources``); "" when it names none."""
    commit, snapshot = record.get("source_commit"), record.get("source_snapshot")
    if isinstance(commit, str) and _SHA40.fullmatch(commit):
        return commit
    return snapshot if isinstance(snapshot, str) and _SHA64.fullmatch(snapshot) else ""


def source_of(record: Mapping) -> str:
    """The repository or address the record names ("" when none)."""
    where = record.get("source_repository") or record.get("source_origin")
    return where if isinstance(where, str) else ""


def _held(data: Any) -> dict | None:
    """The lock's part of an install record; None for a skill no pinned source placed."""
    if not isinstance(data, dict) or data.get("imported") is not True or not revision_of(data):
        return None
    return {key: data[key] for key in FIELDS if data.get(key) not in (None, "")}


def _digest(held: dict) -> str:
    return hashlib.sha256(json.dumps(held, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _recorded(book: SkillMutationLedger, state: dict | None) -> dict | None:
    raw = book.recorded_file(state, "manifest.json")
    try:
        return _held(json.loads(raw)) if raw is not None else None
    except ValueError:
        return None


@dataclass(frozen=True)
class Lock:
    """How one skill folder stands against its lock."""

    state: str
    #: What the hub locked; empty when it holds no lock of this skill.
    held: Mapping = ()
    #: The fields in which the folder's own record differs from it.
    differs: tuple[str, ...] = ()
    #: The ledger entry that placed the skill, and when.
    entry: str = ""
    at: str = ""

    def as_dict(self) -> dict:
        return {"state": self.state, "differs": list(self.differs), "entry": self.entry, "at": self.at}


def _follow(book: SkillMutationLedger, trail: list[tuple[dict, bool]]) -> tuple[tuple[dict, dict] | None, list[dict]]:
    """``(lock, loose)`` after a folder's recorded changes: the record the hub placed last with
    its entry, and the records that only an unconfirmed or unfinished entry speaks for."""
    lock: tuple[dict, dict] | None = None
    known: dict[str, tuple[dict, dict]] = {}
    loose: list[dict] = []
    doubted: list[dict] = []

    def read(state: dict | None) -> dict | None:
        try:
            return _recorded(book, state)
        except SkillLedgerError:
            logger.warning("a recorded install could not be read back from the skill ledger", exc_info=True)
            return None

    for entry, confirmed in trail:
        status, places = entry["status"], entry["operation"] in PLACING
        if status == "unchanged":
            continue
        if not confirmed or status == "unfinished":
            if places and (found := read(entry["after"])) is not None:
                (loose if confirmed else doubted).append(found)
            continue
        if places and status == "applied":
            for state in (entry["before"], entry["after"]):         # an update starts from a record it checked
                if (found := read(state)) is not None:
                    known.setdefault(_digest(found), (found, entry))
            now = read(entry["after"])
            lock = (now, entry) if now is not None else None
        elif entry["after"] is None:
            lock = None
        elif places or entry["before"] is None or entry["operation"] in _RETURNING:
            now = read(entry["after"])
            # A placing that failed or was cut short vouches for nothing new.
            lock = known.get(_digest(now)) if now is not None else None
    # A line anyone could have added counts only where no confirmed record contradicts it.
    return lock, loose if lock is not None else loose + doubted


def _judge(record: Mapping, lock: tuple[dict, dict] | None, loose: list[dict]) -> Lock:
    now = _held(dict(record)) or {}
    if lock is not None and lock[0] == now:
        return Lock(VERIFIED, lock[0], entry=lock[1]["id"], at=str(lock[1].get("at") or ""))
    if now in loose:
        return Lock(UNCONFIRMED, now)
    if lock is None:
        return Lock(NOT_LOCKED)
    differs = tuple(key for key in FIELDS if lock[0].get(key) != now.get(key))
    return Lock(MISMATCH, lock[0], differs, entry=lock[1]["id"], at=str(lock[1].get("at") or ""))


def check(target: str | Path, record: Mapping) -> Lock:
    """How the install record ``record`` of the skill folder ``target`` stands against its lock.
    Reads files; run it in a thread. Raises :class:`SkillLedgerError` when the ledger cannot be read."""
    target, book = Path(target), ledger()
    return _judge(record, *_follow(book, book.trail(target.parent).get(target.name, [])))


def listing(skills_dir: str | Path) -> list[dict]:
    """The lockfile as the owner reads it: every skill from a pinned source, or locked as one,
    with what is locked and how its folder stands."""
    from .importer import _is_plain_dir, _is_plain_file

    root, book = Path(skills_dir), ledger()
    trails, rows = book.trail(root), []
    records: dict[str, dict] = {}
    for folder in sorted(root.iterdir()) if root.is_dir() else []:
        sidecar = folder / "manifest.json"
        if folder.name.startswith(".") or not _is_plain_dir(folder):
            continue
        try:                        # a record that is gone or damaged differs from the lock as well
            data = json.loads(sidecar.read_text(encoding="utf-8")) if _is_plain_file(sidecar) else None
        except (OSError, ValueError):
            data = None
        records[folder.name] = data if isinstance(data, dict) else {}
    for name, record in records.items():
        lock, loose = _follow(book, trails.get(name, []))
        if lock is None and _held(record) is None:
            continue
        found = _judge(record, lock, loose)
        held = found.held or _held(record) or {}
        rows.append({"skill": name, **found.as_dict(), "source": str(held.get("source") or ""), "from": source_of(held),
                     "revision": revision_of(held), "path": str(held.get("source_path") or ""),
                     # A catalog install lists its SKILL.md with the other files, and calls the digest ``sha256``.
                     "files": [{"path": "SKILL.md", "sha256": str(held.get("skill_md_sha256") or held.get("content_sha256") or "")},
                               *({"path": str(item.get("path") or ""),
                                  "sha256": str(item.get("content_sha256") or item.get("sha256") or "")}
                                 for item in held.get("source_files") or []
                                 if isinstance(item, dict) and item.get("path") != "SKILL.md")]})
    return rows


def refusal(target: str | Path, record: Mapping, *, force: bool) -> tuple[str, str] | None:
    """Why the skill in ``target``, whose folder says ``record``, may not be moved to another
    revision: ``(reason, sentence for the owner)``, or None when it may."""
    slug = Path(target).name
    try:
        lock = check(target, record)
    except SkillLedgerError as exc:
        return "lock_unavailable", f"the hub's record of where '{slug}' came from could not be read ({exc}); nothing was changed"
    if lock.state == VERIFIED:
        return None
    if lock.state == MISMATCH:
        held = f"{source_of(lock.held)} @{revision_of(lock.held)[:8]}"
        return "lock_mismatch", (
            f"another program changed the install record of '{slug}' ({', '.join(lock.differs)}): it no longer says what "
            f"the hub recorded when it installed it from {held}. It was left as it is, and --force does not change that. "
            "To move it, remove the skill and install it again")
    if force:
        return None
    where = f"{source_of(record) or 'an unnamed source'} @{revision_of(record)[:8]}"
    why = ("the hub has no record of its own of installing it" if lock.state == NOT_LOCKED else
           "the audit log does not confirm the hub's record of installing it")
    return lock.state, (f"the folder of '{slug}' says it came from {where}, and {why}. If that is right, --force updates "
                        "it from there, keeps a copy of the whole folder and records it from then on")


__all__ = ["FIELDS", "MISMATCH", "NOT_LOCKED", "UNCONFIRMED", "VERIFIED", "Lock", "check", "listing", "refusal",
           "revision_of", "source_of"]
