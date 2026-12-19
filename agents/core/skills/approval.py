"""Owner-controlled approval records for external skill source."""

from __future__ import annotations

import hashlib
import json
import os
import threading
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agents.core.paths import data_path
from agents.core.persistence import JsonStore
from agents.core.skills.signing import SkillSourceSnapshot, source_snapshot

_SCHEMA_VERSION = 1
_LOCKS_GUARD = threading.Lock()
_REGISTRY_LOCKS: dict[str, threading.RLock] = {}


class SkillApprovalStoreError(RuntimeError):
    """Approval state cannot be safely read or merged."""


def _registry_lock(path: Path) -> threading.RLock:
    key = str(path.resolve())
    with _LOCKS_GUARD:
        return _REGISTRY_LOCKS.setdefault(key, threading.RLock())


@contextmanager
def _process_registry_lock(path: Path):
    """Serialize registry readers/writers across Windows and POSIX processes."""
    # Registry-scoped, never per-skill: the name derives from the REGISTRY path
    # (`skill_approvals.json.lock`). Do NOT unlink it as part of revoking a skill
    # — POSIX flock lives on the inode, so removing it while another process
    # holds it lets the next process lock a fresh inode and write concurrently.
    lock_path = path.with_name(f"{path.name}.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+b") as handle:
        if os.name == "nt":
            import msvcrt

            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b"\0")
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


class SkillApprovalStore(JsonStore):
    """Atomic path-and-source-bound owner approvals outside skill trees."""

    def __init__(self, path: str | Path | None = None) -> None:
        registry_path = Path(path or data_path("security", "skill_approvals.json"))
        shared_lock = _registry_lock(registry_path)
        super().__init__(registry_path)
        self._registry_lock = shared_lock

    def _deserialize(self, raw: Any) -> None:
        records = (
            raw.get("approvals", {})
            if isinstance(raw, dict) and raw.get("version") == _SCHEMA_VERSION
            else {}
        )
        self._records = records if isinstance(records, dict) else {}

    def _serialize(self) -> dict[str, Any]:
        return {"version": _SCHEMA_VERSION, "approvals": self._records}

    def _reload_locked(self) -> bool:
        """Refresh from disk; malformed or unknown state clears authority."""
        if self.path is None or not self.path.exists():
            self._records = {}
            return True
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            self._records = {}
            return False
        if not isinstance(raw, dict) or raw.get("version") != _SCHEMA_VERSION:
            self._records = {}
            return False
        records = raw.get("approvals")
        if not isinstance(records, dict):
            self._records = {}
            return False
        self._records = records
        return True

    @staticmethod
    def _canonical_path(path: Path) -> str:
        return str(Path(path).resolve())

    @staticmethod
    def _key(canonical_path: str) -> str:
        return hashlib.sha256(canonical_path.encode("utf-8")).hexdigest()

    def approve(self, path: Path, *, snapshot: SkillSourceSnapshot | None = None) -> dict[str, str]:
        """Record the owner's approval of ``path``'s bytes: ``snapshot``'s when given (the
        bytes a caller verified), else a fresh read."""
        canonical = self._canonical_path(path)
        with self._registry_lock, _process_registry_lock(self.path):
            if not self._reload_locked():
                raise SkillApprovalStoreError(
                    "cannot merge a corrupt or unknown skill approval registry"
                )
            snapshot = snapshot if snapshot is not None else source_snapshot(path)
            record = {
                "canonical_path": canonical,
                "source_fingerprint": snapshot.fingerprint,
                "approved_at": datetime.now(UTC).isoformat(),
            }
            self._records[self._key(canonical)] = record
            self._save()
        return record

    def revoke(self, path: Path) -> bool:
        """Drop the approval row for ``path``. Returns whether a row was removed.

        DRA-54 — ``approve()`` had no inverse, so an uninstalled skill left its
        row behind and a byte-identical re-creation at the same path inherited
        the old owner decision (``source_snapshot`` excludes the signature and
        marker sidecars, so the fingerprint matches again). Fails closed on a
        corrupt registry exactly like ``approve()``: a bad file is never
        rewritten as an empty-but-valid one (that would be a silent mass-revoke
        and would destroy the owner's record).
        """
        canonical = self._canonical_path(path)
        with self._registry_lock, _process_registry_lock(self.path):
            if not self._reload_locked():
                raise SkillApprovalStoreError(
                    "cannot revoke against a corrupt or unknown skill approval registry"
                )
            removed = self._records.pop(self._key(canonical), None)
            if removed is None:
                return False
            self._save()
        return True

    def prune_missing(self) -> list[str]:
        """Drop rows whose approved path is gone (or unreadable). Returns them.

        Covers deletions that never reach :meth:`revoke` — a skill directory
        removed by hand, or by any future deleter. Only rows whose
        ``canonical_path`` no longer exists on disk are dropped: a still-present
        path with drifted bytes MUST keep its row so ``tracks_path`` keeps
        classifying it as external (see that method's docstring).
        """
        dropped: list[str] = []
        with self._registry_lock, _process_registry_lock(self.path):
            if not self._reload_locked():
                raise SkillApprovalStoreError(
                    "cannot prune a corrupt or unknown skill approval registry"
                )
            kept: dict[str, Any] = {}
            for key, record in self._records.items():
                canonical = record.get("canonical_path") if isinstance(record, dict) else None
                if not isinstance(canonical, str) or key != self._key(canonical):
                    # Malformed / mis-keyed row: it can never authorize anything,
                    # so it is dead weight rather than a decision worth keeping.
                    dropped.append(canonical if isinstance(canonical, str) else key)
                    continue
                try:
                    exists = Path(canonical).exists()
                except OSError:
                    exists = False
                if exists:
                    kept[key] = record
                else:
                    dropped.append(canonical)
            if dropped:
                self._records = kept
                self._save()
        return dropped

    def approved_snapshot(
        self,
        path: Path,
        *,
        snapshot: SkillSourceSnapshot | None = None,
    ) -> SkillSourceSnapshot | None:
        """Return the exact approved bytes, or ``None`` on any state failure."""
        canonical = self._canonical_path(path)
        with self._registry_lock, _process_registry_lock(self.path):
            if not self._reload_locked():
                return None
            record = self._records.get(self._key(canonical))
            if not isinstance(record, dict) or record.get("canonical_path") != canonical:
                return None
            try:
                current = snapshot or source_snapshot(path)
            except OSError:
                return None
            if record.get("source_fingerprint") != current.fingerprint:
                return None
            return current

    def changed_since_approval(self, path: Path, *, snapshot: SkillSourceSnapshot) -> bool | None:
        """H343 — whether the owner approved ``path`` and its bytes (``snapshot``) are not the
        ones approved: a row for the path whose fingerprint differs. A path with no row was
        never reviewed, so it has not changed since a review (False). ``None`` when the
        registry cannot be read: it cannot say what was approved or what changed, so the
        caller treats the bytes as changed and scores them again rather than trusting them.
        It holds nothing by itself."""
        canonical = self._canonical_path(path)
        with self._registry_lock, _process_registry_lock(self.path):
            if not self._reload_locked():
                return None
            record = self._records.get(self._key(canonical))
            if not isinstance(record, dict) or record.get("canonical_path") != canonical:
                return False
            return record.get("source_fingerprint") != snapshot.fingerprint

    def tracks_path(self, path: Path) -> bool:
        """Return whether private control state identifies this as external.

        Source drift is intentionally ignored here. A stale approval must keep
        the path on the external-code path; otherwise deleting an in-tree
        provenance sidecar could make changed bytes inherit bundled trust.
        """
        canonical = self._canonical_path(path)
        with self._registry_lock, _process_registry_lock(self.path):
            if not self._reload_locked():
                return False
            record = self._records.get(self._key(canonical))
            return bool(isinstance(record, dict) and record.get("canonical_path") == canonical)

    def is_approved(self, path: Path) -> bool:
        return self.approved_snapshot(path) is not None

    def approved_times(self, paths) -> dict[str, str]:
        """When the owner last approved each of ``paths`` (its row's ``approved_at``), keyed
        by the path as given, from one read of the registry; a path with no row is left out
        and an unreadable registry answers ``{}``. Only for dating what was learned (H046):
        it does not check the bytes, so it never says a skill is approved
        (``approved_snapshot`` does)."""
        wanted = {str(path): self._canonical_path(Path(path)) for path in paths}
        with self._registry_lock, _process_registry_lock(self.path):
            if not self._reload_locked():
                return {}
            out: dict[str, str] = {}
            for given, canonical in wanted.items():
                record = self._records.get(self._key(canonical))
                if (isinstance(record, dict) and record.get("canonical_path") == canonical
                        and isinstance(record.get("approved_at"), str)):
                    out[given] = record["approved_at"]
            return out
